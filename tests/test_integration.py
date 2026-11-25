import os
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.types import SuccessfulPayment
from sqlalchemy import select

from unmarked.config import Config
from unmarked.errors import Code, Failure
from unmarked.models import Job, Referral, Subscription
from unmarked.payments import Payments
from unmarked.queue import Queue
from unmarked.repository import Repository, now
from unmarked.urls import normalize

pytestmark = pytest.mark.integration

FIRST = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
SHORT = "https://www.youtube.com/shorts/aqz-KE-bpKQ"
OTHER = "https://www.instagram.com/p/XYZ/"


@pytest.fixture
async def services():
    database = os.getenv("TEST_DATABASE_URL")
    redis_url = os.getenv("TEST_REDIS_URL")
    if not database or not redis_url:
        pytest.skip("Set TEST_DATABASE_URL and TEST_REDIS_URL to isolated, migrated test services")
    if not database.split("?")[0].endswith("_test") or not redis_url.rstrip("/").endswith("/15"):
        pytest.fail("Integration tests require a database ending in _test and Redis database 15")
    config = Config(
        database_url=database,
        redis_url=redis_url,
        free_daily=1,
        premium_daily=10,
        referral_downloads=2,
        referral_credits=3,
        admin_ids="909",
    )
    repo = Repository(config)
    queue = Queue(redis_url)
    async with repo.engine.begin() as db:
        from sqlalchemy import text

        await db.execute(
            text(
                "TRUNCATE users, media_cache, media_aliases, application_settings, advertisements, "
                "platform_configuration, broadcasts, admin_audit_logs RESTART IDENTITY CASCADE"
            )
        )
    await queue.redis.flushdb()
    try:
        yield repo, queue
    finally:
        await queue.redis.aclose()
        await repo.engine.dispose()


async def test_queue_limits_resume_and_cache(services):
    repo, queue = services
    await repo.touch(100, None, "en", None)
    free = await repo.submit(100, normalize(FIRST), 1)
    assert free.output == "inspect"
    with pytest.raises(Failure) as duplicate:
        await repo.submit(100, normalize(FIRST), 1)
    assert duplicate.value.code == Code.DUPE
    with pytest.raises(Failure) as limit:
        await repo.submit(100, normalize(OTHER), 1)
    assert limit.value.code == Code.LIMIT
    await queue.publish(free.id, False)
    await queue.publish("premium", True)
    assert await queue.next(True) == "premium"
    assert await queue.next(True) == free.id
    claimed = await repo.claim(free.id, "owner")
    assert claimed and claimed.attempt == 1
    assert await repo.claim(free.id, "racer") is None
    await repo.wait_for_selection(free.id, "owner", {"choices": [{"key": "720", "size": 4_000_000}]}, 2)
    with pytest.raises(Failure):
        await repo.choose(free.id, 200, "720", 3)
    await repo.choose(free.id, 100, "720", 3)
    assert await repo.claim(free.id, "downloader")
    async with repo.sessions.begin() as db:
        job = await db.get_one(Job, free.id)
        job.lease_until = now() - timedelta(seconds=1)
    assert (await repo.active_jobs()) == [(free.id, False)]
    assert await repo.claim(free.id, "replacement")
    await repo.finish(free.id, "replacement", Code.NETWORK)
    assert (await repo.profile(100))[1] == 0
    await repo.store_cache("key", [{"id": "bot-file-id", "kind": "video", "size": 123}])
    assert await repo.cache("key", 999)
    assert not await repo.cache("key", 100)
    await repo.invalidate_cache("key")
    assert await repo.cache("key", 999) is None


async def test_distinct_referrals_admin_authorization_and_cancellation(services):
    from unmarked.admin import apply_change

    repo, _ = services
    await repo.touch(200, None, "ru", 200)
    await repo.touch(201, None, "ru", 200)
    await repo.touch(201, None, "en", None)
    await repo.set_language(201, "uz")
    assert await repo.touch(201, None, "en", None) == "uz"
    for _ in range(2):
        job = await repo.submit(201, normalize(SHORT), 1)
        await repo.claim(job.id, "worker")
        await repo.finish(job.id, "worker", media_id="same")
        async with repo.sessions.begin() as db:
            from sqlalchemy import update

            from unmarked.models import Usage

            await db.execute(update(Usage).values(used=0).where(Usage.user_id == 201))
    assert await repo.referral_stats(200) == (1, 0)
    job = await repo.submit(201, normalize(OTHER), 1)
    await repo.claim(job.id, "worker")
    await repo.finish(job.id, "worker", media_id="different")
    assert await repo.referral_stats(200) == (1, 1)
    assert (await repo.profile(200))[-1] == 3
    async with repo.sessions() as db:
        assert await db.get(Referral, 200) is None
    with pytest.raises(Failure):
        await apply_change(repo, None, 201, "ban", 200)
    await apply_change(repo, None, 909, "ban", 201)
    with pytest.raises(Failure) as blocked:
        await repo.submit(201, normalize(OTHER), 1)
    assert blocked.value.code == Code.BANNED
    queued = await repo.submit(200, normalize(OTHER), 1)
    assert (await repo.cancel(200, queued.id))[0].state == "cancelled"
    assert (await repo.profile(200))[1] == 0


async def test_star_payment_verification_renewal_refund_and_expiration(services):
    repo, _ = services
    await repo.touch(300, None, "en", None)
    await repo.touch(301, None, "en", None)
    bot = AsyncMock()
    payments = Payments(repo, bot)
    await payments.invoice(300, "en")
    payload = bot.create_invoice_link.call_args.kwargs["payload"]
    price = repo.config.premium_stars
    assert not await payments.approve(301, payload, "XTR", price, "checkout")
    assert not await payments.approve(300, payload, "USD", price, "checkout")
    assert not await payments.approve(300, payload, "XTR", price + 1, "checkout")
    assert await payments.approve(300, payload, "XTR", price, "checkout")
    assert await payments.approve(300, payload, "XTR", price, "checkout")
    assert not await payments.approve(300, payload, "XTR", price, "new-checkout")
    assert (await repo.profile(300))[0] is None
    paid = now()
    data = SuccessfulPayment(
        currency="XTR",
        total_amount=price,
        invoice_payload=payload,
        is_recurring=True,
        is_first_recurring=True,
        telegram_payment_charge_id="initial",
        provider_payment_charge_id="",
        subscription_expiration_date=int((paid + timedelta(days=30)).timestamp()),
    )
    assert await payments.accept(300, data, paid)
    assert not await payments.accept(300, data, paid)
    assert (await repo.profile(300))[0] is not None
    next_charge = data.model_copy(
        update={
            "is_first_recurring": False,
            "telegram_payment_charge_id": "renewal",
            "subscription_expiration_date": int((paid + timedelta(days=60)).timestamp()),
        }
    )
    assert await payments.accept(300, next_charge, paid + timedelta(days=30))
    await payments.refund(909, "renewal")
    assert len(await payments.history(300)) == 2
    assert (await repo.profile(300))[0] < paid + timedelta(days=31)
    async with repo.sessions.begin() as db:
        current = await db.scalar(select(Subscription))
        current.expires_at = now() - timedelta(seconds=1)
    assert (await repo.profile(300))[0] is None


async def test_rate_limit_and_exclusive_lock(services):
    _, queue = services
    await queue.rate("bucket", 1)
    with pytest.raises(Failure) as limited:
        await queue.rate("bucket", 1)
    assert limited.value.code == Code.RATE
    async with queue.lock("same", 5) as first:
        async with queue.lock("same", 5) as second:
            assert first and not second
    async with queue.lock("same", 5) as free:
        assert free


async def test_deferred_capacity_keeps_attempt_and_expired_jobs_stop(services, monkeypatch):
    from time import time

    from aiohttp import ClientSession

    from unmarked.models import History
    from unmarked.worker import Worker

    repo, queue = services
    await repo.touch(306, None, "en", None)
    job = await repo.submit(306, normalize(SHORT), None)
    claimed = await repo.claim(job.id, "fixture")
    assert claimed and claimed.attempt == 1
    due = await repo.retry(job.id, "fixture", 10, deferred=True)
    assert due
    await queue.schedule(job.id, False, time() - 1)
    await queue.promote_due()
    assert await queue.next(False) == job.id
    async with repo.sessions.begin() as db:
        pending = await db.get_one(Job, job.id)
        assert pending.attempt == 0
        pending.available_at = now() - timedelta(seconds=1)
        pending.deadline_at = pending.available_at
    async with ClientSession() as http:
        worker = Worker(repo.config, repo, queue, AsyncMock(), http)
        media = AsyncMock()
        monkeypatch.setattr(worker, "work", media)
        await worker.run_one(job.id)
        media.assert_not_awaited()
    async with repo.sessions() as db:
        history = await db.get_one(History, job.id)
        assert history.outcome == "failed" and history.error == Code.TIMEOUT


async def test_deadline_sweep_expires_unstarted_jobs_and_leaves_active_jobs(services):
    from time import time

    repo, queue = services
    await repo.touch(307, None, "uz", None)
    await repo.touch(308, None, "en", None)
    expired = await repo.submit(307, normalize(SHORT), None)
    waiting = await repo.submit(308, normalize(SHORT), None)
    await queue.publish(waiting.id, False)
    await queue.schedule(expired.id, False, time() - 1)
    async with repo.sessions.begin() as db:
        row = await db.get_one(Job, expired.id)
        row.deadline_at = now() - timedelta(seconds=1)
        row.available_at = now() + timedelta(seconds=30)
    timed_out = await repo.expire_queued_jobs()
    assert [(job.id, lang, job.state) for job, lang in timed_out] == [(expired.id, "uz", "failed")]
    await queue.discard([job.id for job, _ in timed_out])
    await queue.promote_due()
    assert await queue.next(False) == waiting.id
    assert await queue.counts() == (0, 0)


async def test_worker_reuses_file_id_and_recovers_stale_cache(services, monkeypatch):
    from types import SimpleNamespace

    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import SendVideo
    from aiohttp import ClientSession

    from unmarked.models import History
    from unmarked.worker import Worker

    repo, queue = services
    bot = AsyncMock()
    bot.send_video.return_value = SimpleNamespace(
        photo=None, video=SimpleNamespace(file_id="telegram-video"), message_id=44
    )
    link = normalize(SHORT)
    for user in (301, 302, 303):
        await repo.touch(user, None, "en", None)
    async with ClientSession() as http:
        monkeypatch.setattr(http, "delete", MagicMock())
        worker = Worker(repo.config, repo, queue, bot, http)
        processor = AsyncMock(
            return_value={
                "media_id": "canonical",
                "files": [{"kind": "video", "path": "media-0.mp4", "size": 100}],
            }
        )
        monkeypatch.setattr(worker, "request", processor)
        job1 = await repo.submit(301, link, None)
        await worker.run_one(job1.id)
        job2 = await repo.submit(302, link, None)
        await worker.run_one(job2.id)
        assert processor.await_count == 1
        assert bot.send_video.call_args.args[1] == "telegram-video"
        bot.send_video.side_effect = [
            TelegramBadRequest(
                method=SendVideo(chat_id=303, video="telegram-video"), message="wrong file identifier"
            ),
            bot.send_video.return_value,
        ]
        job3 = await repo.submit(303, link, None)
        await worker.run_one(job3.id)
        assert processor.await_count == 2
    async with repo.sessions() as db:
        assert (await db.get_one(History, job1.id)).outcome == "success"
        assert (await db.get_one(History, job2.id)).cache_hit
        assert (await db.get_one(History, job3.id)).outcome == "success"


async def test_dispatcher_welcome_referral_and_admin_access(services, monkeypatch):
    from aiogram import Bot
    from aiogram.methods import SendMessage
    from aiogram.types import Update

    from unmarked.bot import dispatcher
    from unmarked.i18n import tr

    repo, queue = services
    bot = Bot("123456:local-ci-placeholder")
    calls = AsyncMock(return_value=None)
    monkeypatch.setattr(bot.session, "make_request", calls)
    dp = dispatcher(repo.config, repo, queue, bot)
    await repo.touch(700, None, "en", None)

    def update(update_id, user, command, code):
        return Update.model_validate(
            {
                "update_id": update_id,
                "message": {
                    "message_id": update_id,
                    "date": int(now().timestamp()),
                    "text": command,
                    "chat": {"id": user, "type": "private"},
                    "from": {"id": user, "is_bot": False, "first_name": "Test", "language_code": code},
                },
            },
            context={"bot": bot},
        )

    try:
        await dp.feed_update(bot, update(1, 701, "/start r_700", "uz"))
        method = calls.call_args.args[1]
        assert isinstance(method, SendMessage) and method.text == tr("uz", "start")
        assert await repo.referral_stats(700) == (1, 0)
        count = calls.await_count
        await dp.feed_update(bot, update(2, 701, "/admin", "uz"))
        assert calls.await_count == count
        await dp.feed_update(bot, update(3, 909, "/admin", "en"))
        method = calls.call_args.args[1]
        assert isinstance(method, SendMessage) and method.reply_markup
    finally:
        await bot.session.close()


async def test_admission_and_cache_require_a_recent_check_for_the_same_source(services):
    from unmarked.delivery_cache import DeliveryCache
    from unmarked.models import Alias
    from unmarked.repository import digest

    repo, queue = services
    async with queue.admission(1):
        with pytest.raises(Failure) as denied:
            async with queue.admission(1):
                pass
        assert denied.value.code == Code.RATE
    async with queue.admission(1):
        await queue.publish("queued-fixture", False)
    with pytest.raises(Failure):
        async with queue.admission(1):
            pass
    assert await queue.next(True) == "queued-fixture"
    await repo.touch(711, None, "en", None)
    job = await repo.submit(711, normalize(SHORT), None)
    cache = DeliveryCache(queue.redis, repo)
    files = [{"id": "telegram-file", "kind": "video", "size": 700}]
    await repo.store_cache(cache.file_key(job, "id"), files)
    assert not await cache.lookup(job)
    await repo.remember_media(job.url, "id")
    assert await cache.lookup(job) == ("id", files)
    await repo.touch(712, None, "en", None)
    under_review = await repo.submit(712, normalize(OTHER), None)
    assert not await cache.lookup(under_review)
    await queue.redis.delete(cache.request_key(job))
    async with repo.sessions.begin() as db:
        row = await db.get_one(Alias, digest(job.url))
        row.verified_until = now() - timedelta(seconds=1)
    assert not await cache.lookup(job)
