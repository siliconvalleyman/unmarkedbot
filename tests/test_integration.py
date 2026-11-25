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
        assert isinstance(method, SendMessage) and tr("ru", "start") in (method.text or "")
        assert await repo.referral_stats(700) == (1, 0)
        count = calls.await_count
        await dp.feed_update(bot, update(2, 701, "/admin", "uz"))
        assert calls.await_count == count
        await dp.feed_update(bot, update(3, 909, "/admin", "en"))
        method = calls.call_args.args[1]
        assert isinstance(method, SendMessage) and method.reply_markup
    finally:
        await bot.session.close()


@pytest.fixture
async def telegram_ui(services, monkeypatch):
    from itertools import count
    from types import SimpleNamespace

    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import (
        AnswerCallbackQuery,
        CreateInvoiceLink,
        DeleteMessage,
        EditMessageCaption,
        EditMessageMedia,
        EditMessageText,
        GetMe,
        SendAudio,
        SendMessage,
        SendPhoto,
        SendVideo,
    )
    from aiogram.types import Message, Update, User

    from unmarked.bot import admin_router, dispatcher, router
    from unmarked.telegram_io import bot_for

    repo, queue = services
    bot = bot_for(Config(_env_file=None, bot_token="123456:local-ci-placeholder"))
    for routes in (admin_router, router):
        monkeypatch.setattr(routes, "_parent_router", None)
    dp = dispatcher(repo.config, repo, queue, bot)
    calls, messages = [], {}
    events, outgoing = count(1), count(100)
    options = SimpleNamespace(reject_poster=False)

    def chat(user):
        return {"id": user, "type": "private"}

    def account(user):
        return {"id": user, "is_bot": False, "first_name": "Test", "language_code": "uz"}

    async def api(bot, method, timeout=None):
        calls.append(method)
        if isinstance(method, GetMe):
            return User(id=bot.id, is_bot=True, first_name="Unmarked Robot", username="fixture_bot")
        if isinstance(method, CreateInvoiceLink):
            return "https://t.me/$test-invoice"
        if isinstance(method, AnswerCallbackQuery):
            return True
        if isinstance(method, DeleteMessage):
            messages.pop((method.chat_id, method.message_id), None)
            return True
        editing = isinstance(method, (EditMessageCaption, EditMessageMedia, EditMessageText))
        message_id = method.message_id if editing else next(outgoing)
        key = method.chat_id, message_id
        previous = messages.get(key, {})
        record = {"message_id": message_id, "date": int(now().timestamp()), "chat": chat(method.chat_id)}
        if getattr(method, "reply_markup", None):
            record["reply_markup"] = method.reply_markup.model_dump(exclude_none=True)
        if isinstance(method, (SendMessage, EditMessageText)):
            if "photo" in previous:
                raise TelegramBadRequest(method=method, message="there is no text in the message to edit")
            record["text"] = method.text
        elif isinstance(method, EditMessageCaption):
            record.update(photo=previous["photo"], caption=method.caption)
        elif isinstance(method, (SendPhoto, EditMessageMedia)):
            if isinstance(method, EditMessageMedia) and options.reject_poster:
                raise TelegramBadRequest(method=method, message="photo invalid")
            record["photo"] = [{"file_id": "photo-id", "file_unique_id": "photo", "width": 10, "height": 10}]
            record["caption"] = (
                method.media.caption if isinstance(method, EditMessageMedia) else method.caption
            )
        elif isinstance(method, (SendVideo, SendAudio)):
            name = "video" if isinstance(method, SendVideo) else "audio"
            record[name] = {
                "file_id": f"{name}-id",
                "file_unique_id": name,
                "duration": 3,
                **({"width": 640, "height": 360} if name == "video" else {}),
            }
            record["caption"] = method.caption
        else:
            raise AssertionError(f"Unexpected Bot API method {type(method).__name__}")
        messages[key] = record
        return Message.model_validate(record, context={"bot": bot})

    async def feed(user, text=None, *, data=None, message_id=None):
        index = next(events)
        if data is None:
            payload = {
                "message": {
                    "message_id": index,
                    "chat": chat(user),
                    "from": account(user),
                    "date": int(now().timestamp()),
                    "text": text,
                }
            }
        else:
            payload = {
                "callback_query": {
                    "id": str(index),
                    "from": account(user),
                    "data": data,
                    "chat_instance": str(user),
                    "message": messages[user, message_id],
                }
            }
        await dp.feed_update(
            bot, Update.model_validate({"update_id": index, **payload}, context={"bot": bot})
        )
        return next((mid for owner, mid in reversed(messages) if owner == user), None)

    def buttons(user, message_id):
        rows = messages[user, message_id].get("reply_markup", {}).get("inline_keyboard", [])
        return {item.get("callback_data", item.get("url")): item["text"] for row in rows for item in row}

    monkeypatch.setattr(bot.session, "make_request", api)
    try:
        yield SimpleNamespace(
            bot=bot,
            calls=calls,
            dp=dp,
            feed=feed,
            messages=messages,
            buttons=buttons,
            options=options,
        )
    finally:
        await bot.session.close()


async def test_russian_navigation_and_admin_panels_edit_in_place(services, telegram_ui):
    from aiogram.methods import AnswerCallbackQuery, SendMessage

    repo, _ = services
    ui = telegram_ui
    user = 810
    mid = await ui.feed(user, "/start")
    assert ui.messages[user, mid]["text"].startswith("<b>Unmarked Robot</b>")
    sections = {
        "n:help": "Как пользоваться",
        "n:terms": "Условия",
        "n:privacy": "Конфиденциальность",
        "n:profile": "Мой профиль",
        "n:settings": "Настройки",
        "n:language": "Язык интерфейса",
        "n:referral": "Пригласить друга",
        "n:support": "Поддержка",
        "n:paysupport": "Помощь с оплатой",
        "n:premium": "Premium",
        "p:history": "История платежей",
        "p:buy": "Купить Premium",
    }
    for data, heading in sections.items():
        assert await ui.feed(user, data=data, message_id=mid) == mid
        assert ui.messages[user, mid]["text"].startswith(f"<b>{heading}")
        assert "n:home" in ui.buttons(user, mid)
    assert "https://t.me/$test-invoice" in ui.buttons(user, mid)
    await ui.feed(user, data="l:en", message_id=mid)
    assert await repo.language(user) == "en"
    await ui.feed(user, data="n:home", message_id=mid)
    assert "Send a link" in ui.messages[user, mid]["text"]
    await ui.feed(user, data="l:ru", message_id=mid)
    assert "Русский ✓" == ui.buttons(user, mid)["l:ru"]
    await ui.feed(user, data="invalid", message_id=mid)
    assert isinstance(ui.calls[-1], AnswerCallbackQuery) and ui.calls[-1].show_alert
    assert sum(isinstance(call, SendMessage) for call in ui.calls) == 1

    admin = await ui.feed(909, "/admin")
    for name in ("stats", "errors", "platforms", "server", "find", "limits", "ad", "broadcast", "refund"):
        assert await ui.feed(909, data=f"a:{name}", message_id=admin) == admin
        assert "a:home" in ui.buttons(909, admin)
    await ui.feed(909, data="a:maintenance", message_id=admin)
    confirmation = next(key for key in ui.buttons(909, admin) if key.startswith("a:confirm:"))
    await ui.feed(909, data="a:abort", message_id=admin)
    await ui.feed(909, data=confirmation, message_id=admin)
    assert not await repo.get_setting("maintenance")
    await ui.feed(909, data="a:maintenance", message_id=admin)
    confirmation = next(key for key in ui.buttons(909, admin) if key.startswith("a:confirm:"))
    await ui.feed(909, data=confirmation, message_id=admin)
    assert await repo.get_setting("maintenance")
    await ui.feed(909, data="a:exit", message_id=admin)
    assert ui.messages[909, admin]["text"].startswith("<b>Unmarked Robot</b>")


async def test_youtube_preview_video_audio_cache_and_cancellation(services, telegram_ui, monkeypatch):
    from aiogram.methods import (
        AnswerCallbackQuery,
        EditMessageCaption,
        EditMessageMedia,
        SendAudio,
        SendVideo,
    )
    from aiohttp import ClientSession

    from unmarked.worker import Worker

    repo, queue = services
    repo.config.free_daily = 2
    ui = telegram_ui
    inspect = {
        "media_id": "youtube-fixture",
        "title": "<Video & audio>",
        "duration": 3661,
        "poster": "poster.jpg",
        "choices": [
            {"key": "360", "size": 1_000_000},
            {"key": "720", "size": 2_000_000},
            {"key": "mp3", "size": 300_000},
            {"key": "m4a", "size": 301_000},
        ],
    }

    async def extract(endpoint, folder, job, lang):
        if job.output == "inspect":
            return inspect
        kind = "video" if job.output.isdecimal() else "audio"
        return {
            "media_id": "youtube-fixture",
            "files": [{"kind": kind, "path": "media-0.mp4", "size": 100, "has_audio": kind == "video"}],
        }

    async with ClientSession() as session:
        monkeypatch.setattr(session, "delete", MagicMock())
        worker = Worker(repo.config, repo, queue, ui.bot, session)
        processor = AsyncMock(side_effect=extract)
        monkeypatch.setattr(worker, "request", processor)
        first = await ui.feed(820, FIRST)
        token = next(iter(ui.buttons(820, first)))[2:]
        assert (await repo.job(token)).output == "inspect"
        assert await queue.next(False) == token
        await worker.run_one(token)
        assert getattr(ui.calls[-1], "message_id") == first and isinstance(ui.calls[-1], EditMessageMedia)
        assert "&lt;Video &amp; audio&gt;" in ui.messages[820, first]["caption"]
        assert "1:01:01" in ui.messages[820, first]["caption"]
        assert {"360", "720", "mp3", "m4a"} == {
            key.rsplit(":", 1)[-1] for key in ui.buttons(820, first) if key.startswith("f:")
        }
        await ui.feed(820, data=f"f:{token}:1080", message_id=first)
        assert isinstance(ui.calls[-1], AnswerCallbackQuery) and ui.calls[-1].show_alert
        assert (await repo.job(token)).state == "waiting"
        await ui.feed(820, data=f"f:{token}:360", message_id=first)
        assert isinstance(ui.calls[-1], EditMessageCaption)
        assert await queue.next(False) == token
        await worker.run_one(token)
        assert (820, first) not in ui.messages
        sent = next(call for call in ui.calls if isinstance(call, SendVideo))
        assert sent.caption == "Файл готов" and not isinstance(sent.video, str)

        warm = await ui.feed(821, FIRST)
        second = await queue.next(False)
        await worker.run_one(second)
        await ui.feed(821, data=f"f:{second}:360", message_id=warm)
        assert await queue.next(False) == second
        await worker.run_one(second)
        assert (821, warm) not in ui.messages and processor.await_count == 2
        assert [call.video for call in ui.calls if isinstance(call, SendVideo)][-1] == "video-id"

        audio = await ui.feed(822, FIRST)
        third = await queue.next(False)
        ui.options.reject_poster = True
        await worker.run_one(third)
        assert "text" in ui.messages[822, audio]
        await ui.feed(822, data=f"f:{third}:m4a", message_id=audio)
        assert await queue.next(False) == third
        await worker.run_one(third)
        assert any(isinstance(call, SendAudio) and call.caption == "Файл готов" for call in ui.calls)
        assert (822, audio) not in ui.messages

        cancelled = await ui.feed(823, FIRST)
        fourth = await queue.next(False)
        await ui.feed(823, data=f"c:{fourth}", message_id=cancelled)
        assert "Загрузка отменена" in ui.messages[823, cancelled]["text"]
        assert (await repo.job(fourth)).state == "cancelled"
        await worker.run_one(fourth)
        assert processor.await_count == 3

        back = await ui.feed(824, FIRST)
        last = await queue.next(False)
        await worker.run_one(last)
        await ui.feed(824, data=f"h:{last}", message_id=back)
        assert "<b>Unmarked Robot</b>" in ui.messages[824, back]["text"]
        assert (await repo.job(last)).state == "cancelled"

        video_message = next(
            mid for (owner, mid), value in ui.messages.items() if owner == 820 and "video" in value
        )
        assert f"m:{token}" in ui.buttons(820, video_message)
        conversion = await ui.feed(820, data=f"m:{token}", message_id=video_message)
        convert_job = await queue.next(False)
        assert (await repo.job(convert_job)).output == "mp3"
        await ui.feed(820, "/cancel")
        assert (await repo.job(convert_job)).state == "cancelled"
        assert "Загрузка отменена" in ui.messages[820, conversion]["text"]


@pytest.mark.parametrize(
    "url",
    [
        OTHER,
        "https://www.tiktok.com/@test/video/1234",
        "https://www.facebook.com/watch/?v=1234",
        "https://www.pinterest.com/pin/1234/",
    ],
)
async def test_automatic_platform_delivery_has_no_format_confirmation(
    services, telegram_ui, monkeypatch, url
):
    from aiogram.methods import EditMessageMedia, SendMessage, SendPhoto
    from aiohttp import ClientSession

    from unmarked.worker import Worker

    repo, queue = services
    ui = telegram_ui
    user = 830
    message_id = await ui.feed(user, url)
    token = await queue.next(False)
    assert (await repo.job(token)).output == "auto"
    async with ClientSession() as session:
        monkeypatch.setattr(session, "delete", MagicMock())
        worker = Worker(repo.config, repo, queue, ui.bot, session)
        monkeypatch.setattr(
            worker,
            "request",
            AsyncMock(
                return_value={
                    "media_id": "fixture",
                    "files": [{"kind": "photo", "path": "media-0.jpg", "size": 100}],
                }
            ),
        )
        await worker.run_one(token)
    assert (user, message_id) not in ui.messages
    assert (await repo.job(token)).state == "success"
    assert sum(isinstance(call, SendMessage) for call in ui.calls) == 1
    assert any(isinstance(call, SendPhoto) and call.caption == "Файл готов" for call in ui.calls)
    assert not any(isinstance(call, EditMessageMedia) for call in ui.calls)


async def test_failure_feedback_retry_and_lower_quality_reuse_the_status(services, telegram_ui, monkeypatch):
    from aiogram.methods import AnswerCallbackQuery
    from aiohttp import ClientSession

    from unmarked.worker import Worker

    repo, queue = services
    ui = telegram_ui
    repo.config.max_attempts = 1
    async with ClientSession() as session:
        monkeypatch.setattr(session, "delete", MagicMock())
        worker = Worker(repo.config, repo, queue, ui.bot, session)
        request = AsyncMock(side_effect=Failure(Code.NETWORK))
        monkeypatch.setattr(worker, "request", request)
        user = 840
        mid = await ui.feed(user, "https://unknown.example/item")
        assert "Эта платформа не поддерживается" in ui.messages[user, mid]["text"]
        assert "n:help" in ui.buttons(user, mid)
        mid = await ui.feed(user, OTHER)
        first = await queue.next(False)
        await worker.run_one(first)
        assert f"r:{first}" in ui.buttons(user, mid)
        assert "Источник не ответил" in ui.messages[user, mid]["text"]
        stranger = await ui.feed(841, "/start")
        await ui.feed(841, data=f"r:{first}", message_id=stranger)
        assert isinstance(ui.calls[-1], AnswerCallbackQuery) and ui.calls[-1].show_alert
        await ui.feed(user, data=f"r:{first}", message_id=mid)
        repeated = await queue.next(False)
        assert repeated != first and (await repo.job(repeated)).status_message == mid
        request.side_effect = Failure(Code.UNAVAILABLE)
        await worker.run_one(repeated)
        assert "Публикация недоступна" in ui.messages[user, mid]["text"]
        assert all(not key.startswith("r:") for key in ui.buttons(user, mid))

        user = 842
        mid = await ui.feed(user, FIRST)
        token = await queue.next(False)
        request.side_effect = None
        request.return_value = {
            "media_id": "fixture",
            "duration": 12,
            "choices": [{"key": "360", "size": 20}, {"key": "m4a", "size": 12}],
        }
        await worker.run_one(token)
        await ui.feed(user, data=f"f:{token}:360", message_id=mid)
        assert await queue.next(False) == token
        request.side_effect = Failure(Code.SIZE)
        await worker.run_one(token)
        assert "Лимит для одного файла" in ui.messages[user, mid]["text"]
        assert f"q:{token}" in ui.buttons(user, mid)
        await ui.feed(user, data=f"q:{token}", message_id=mid)
        fresh = await queue.next(False)
        chosen = await repo.job(fresh)
        assert chosen.output == "inspect" and chosen.status_message == mid
        request.side_effect = None
        await worker.run_one(fresh)
        keys = ui.buttons(user, mid)
        assert f"f:{fresh}:m4a" in keys and f"f:{fresh}:360" not in keys


async def test_real_measured_progress_is_throttled_and_transitions_to_preparation(
    services, telegram_ui, monkeypatch, tmp_path
):
    import asyncio

    from aiogram.methods import EditMessageText
    from aiohttp import ClientSession, web
    from aiohttp.test_utils import TestServer

    from unmarked import worker as worker_module

    repo, queue = services
    ui = telegram_ui
    user = 850
    message_id = await ui.feed(user, OTHER)
    token = await queue.next(False)
    job = await repo.job(token)
    monkeypatch.setattr(worker_module, "PROGRESS_INTERVAL", 0.015)

    async def process(request):
        for value in (21, 23, 55, -1, -1):
            (tmp_path / "progress").write_text(str(value), encoding="ascii")
            await asyncio.sleep(0.06)
        return web.json_response({"media_id": "fixture", "timings": {"download": 0.15}})

    app = web.Application()
    app.router.add_post("/attempt", process)
    async with TestServer(app) as server, ClientSession() as session:
        worker = worker_module.Worker(repo.config, repo, queue, ui.bot, session)
        result = await worker.request(str(server.make_url("/attempt")), tmp_path, job, "ru")

    assert result["media_id"] == "fixture"
    edits = [call for call in ui.calls if isinstance(call, EditMessageText)]
    assert len(edits) == 3 and all(call.message_id == message_id for call in edits)
    assert "Скачано 21%" in edits[0].text and "Скачано 55%" in edits[1].text
    assert "Подготавливаю файл" in edits[2].text
    assert ui.buttons(user, message_id) == {f"c:{token}": "Отменить"}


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
