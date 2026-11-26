import os
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from unmarked.config import Config
from unmarked.errors import Code, Failure
from unmarked.models import Job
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
        admin_user_id=909,
    )
    repo = Repository(config)
    queue = Queue(redis_url)
    async with repo.engine.begin() as db:
        from sqlalchemy import text

        await db.execute(
            text(
                "TRUNCATE users, media_cache, media_aliases, application_settings, "
                "platform_configuration, broadcasts, admin_audit_logs, download_daily RESTART IDENTITY CASCADE"
            )
        )
    await queue.redis.flushdb()
    try:
        yield repo, queue
    finally:
        await queue.redis.aclose()
        await repo.engine.dispose()


async def test_shared_queue_resume_and_cache(services):
    repo, queue = services
    await repo.touch(100, None, "en")
    job = await repo.submit(100, normalize(FIRST), 1)
    assert job.output == "inspect"
    with pytest.raises(Failure) as duplicate:
        await repo.submit(100, normalize(FIRST), 1)
    assert duplicate.value.code == Code.DUPE
    await repo.touch(101, None, "ru")
    next_job = await repo.submit(101, normalize(OTHER), 1)
    await queue.publish(next_job.id, next_job.available_at.timestamp())
    await queue.publish(job.id, job.available_at.timestamp())
    assert await queue.next() == job.id
    assert await queue.next() == next_job.id
    await repo.cancel(101, next_job.id)
    claimed = await repo.claim(job.id, "owner")
    assert claimed and claimed.attempt == 1
    assert await repo.claim(job.id, "racer") is None
    await repo.wait_for_selection(job.id, "owner", {"choices": [{"key": "4320", "size": 400_000_000}]}, 2)
    with pytest.raises(Failure):
        await repo.choose(job.id, 200, "4320", 3)
    assert (await repo.choose(job.id, 100, "4320", 3)).output == "4320"
    assert await repo.claim(job.id, "downloader")
    async with repo.sessions.begin() as db:
        job = await db.get_one(Job, job.id)
        job.lease_until = now() - timedelta(seconds=1)
    assert list(await repo.active_jobs()) == [job.id]
    assert await repo.claim(job.id, "replacement")
    await repo.finish(job.id, "replacement", Code.NETWORK)
    await repo.store_cache("key", [{"id": "bot-file-id", "kind": "video", "size": 123}])
    assert await repo.cache("key")
    await repo.invalidate_cache("key")
    assert await repo.cache("key") is None


async def test_repeat_downloads_without_cooldown_and_admin_abuse_controls(services):
    from unmarked.admin import apply_change

    repo, _ = services
    await repo.touch(200, None, "ru")
    await repo.touch(201, None, "ru")
    await repo.set_language(201, "uz")
    assert await repo.touch(201, None, "en") == "uz"
    for _ in range(55):
        job = await repo.submit(201, normalize(SHORT), 1)
        assert await repo.claim(job.id, "worker")
        await repo.finish(job.id, "worker", media_id="same")
    with pytest.raises(Failure):
        await apply_change(repo, 201, "ban", 200)
    await apply_change(repo, 909, "ban", 201)
    with pytest.raises(Failure) as blocked:
        await repo.submit(201, normalize(OTHER), 1)
    assert blocked.value.code == Code.BANNED
    queued = await repo.submit(200, normalize(OTHER), 1)
    assert (await repo.cancel(200, queued.id))[0].state == "cancelled"


async def test_exclusive_lock(services):
    _, queue = services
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
    await repo.touch(306, None, "en")
    job = await repo.submit(306, normalize(SHORT), None)
    claimed = await repo.claim(job.id, "fixture")
    assert claimed and claimed.attempt == 1
    due = await repo.retry(job.id, "fixture", 10, deferred=True)
    assert due
    await queue.schedule(job.id, time() - 1)
    await queue.promote_due()
    assert await queue.next() == job.id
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
    await repo.touch(307, None, "uz")
    await repo.touch(308, None, "en")
    expired = await repo.submit(307, normalize(SHORT), None)
    waiting = await repo.submit(308, normalize(SHORT), None)
    await queue.publish(waiting.id)
    await queue.schedule(expired.id, time() - 1)
    async with repo.sessions.begin() as db:
        row = await db.get_one(Job, expired.id)
        row.deadline_at = now() - timedelta(seconds=1)
        row.available_at = now() + timedelta(seconds=30)
    timed_out = await repo.expire_queued_jobs()
    assert [(job.id, lang, job.state) for job, lang in timed_out] == [(expired.id, "uz", "failed")]
    await queue.discard([job.id for job, _ in timed_out])
    await queue.promote_due()
    assert await queue.next() == waiting.id
    assert await queue.counts() == 0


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
        await repo.touch(user, None, "en")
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


async def test_dispatcher_welcome_legacy_start_and_admin_access(services, monkeypatch):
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
    await repo.touch(700, None, "en")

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
        AnswerPreCheckoutQuery,
        DeleteMessage,
        EditMessageCaption,
        EditMessageMedia,
        EditMessageText,
        GetMe,
        SendAudio,
        SendDocument,
        SendMediaGroup,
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

    def chat(user):
        return {"id": user, "type": "private"}

    def account(user):
        return {"id": user, "is_bot": False, "first_name": "Test", "language_code": "uz"}

    async def api(bot, method, timeout=None):
        calls.append(method)
        if isinstance(method, GetMe):
            return User(id=bot.id, is_bot=True, first_name="Unmarked Robot", username="fixture_bot")
        if isinstance(method, (AnswerCallbackQuery, AnswerPreCheckoutQuery)):
            return True
        if isinstance(method, DeleteMessage):
            messages.pop((method.chat_id, method.message_id), None)
            return True
        if isinstance(method, SendMediaGroup):
            album = []
            for index, item in enumerate(method.media):
                kind = item.type.value
                message_id = next(outgoing)
                record = {
                    "message_id": message_id,
                    "media_group_id": "album",
                    "date": int(now().timestamp()),
                    "chat": chat(method.chat_id),
                }
                media = {"file_id": f"album-{index}-{kind}", "file_unique_id": f"{index}-{kind}"}
                if kind in ("photo", "video"):
                    media.update(width=640, height=360)
                if kind in ("audio", "video"):
                    media["duration"] = 3
                record[kind] = [media] if kind == "photo" else media
                messages[method.chat_id, message_id] = record
                album.append(Message.model_validate(record, context={"bot": bot}))
            return album
        editing = isinstance(method, (EditMessageCaption, EditMessageMedia, EditMessageText))
        message_id = method.message_id if editing else next(outgoing)
        key = method.chat_id, message_id
        previous = messages.get(key, {})
        record = {
            "message_id": message_id,
            "date": int(now().timestamp()),
            "chat": chat(method.chat_id),
            "from": {"id": bot.id, "is_bot": True, "first_name": "Unmarked Robot"},
        }
        if getattr(method, "reply_markup", None):
            record["reply_markup"] = method.reply_markup.model_dump(exclude_none=True)
        if isinstance(method, (SendMessage, EditMessageText)):
            if "photo" in previous:
                raise TelegramBadRequest(method=method, message="there is no text in the message to edit")
            record["text"] = method.text
        elif isinstance(method, EditMessageCaption):
            record.update(photo=previous["photo"], caption=method.caption)
        elif isinstance(method, (SendPhoto, EditMessageMedia)):
            record["photo"] = [{"file_id": "photo-id", "file_unique_id": "photo", "width": 10, "height": 10}]
            record["caption"] = (
                method.media.caption if isinstance(method, EditMessageMedia) else method.caption
            )
        elif isinstance(method, SendDocument):
            record["document"] = {
                "file_id": "report",
                "file_unique_id": "report",
                "file_name": method.document.filename,
            }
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
        )
    finally:
        await bot.session.close()


async def test_multilink_aliases_keep_one_album_and_reuse_telegram_files(services, telegram_ui, monkeypatch):
    import asyncio

    from aiogram.methods import SendMediaGroup
    from aiohttp import ClientSession

    from unmarked.worker import Worker

    repo, queue = services
    ui = telegram_ui
    pin = "https://www.pinterest.com/pin/42/"
    user = 809
    urls = f"One https://pin.it/demo, invalid https://example.org/page, duplicate {pin} and {OTHER}"
    pin_media = [
        {"kind": "photo", "path": "media-0.jpg", "size": 12},
        {"kind": "video", "path": "media-1.mp4", "size": 15},
        {"kind": "photo", "path": "media-2.png", "size": 30},
    ]

    async def extract(_endpoint, _folder, job, _lang):
        if job.url != pin:
            raise Failure(Code.UNAVAILABLE)
        return {"media_id": "pinterest-42", "files": pin_media}

    async with ClientSession() as http:
        monkeypatch.setattr(http, "delete", MagicMock())
        worker = Worker(repo.config, repo, queue, ui.bot, http)
        processor = AsyncMock(side_effect=extract)
        monkeypatch.setattr(worker, "request", processor)
        monkeypatch.setattr(worker, "resolve", AsyncMock(return_value=normalize(pin)))
        await ui.feed(user, urls)
        submitted = [await queue.next() for _ in range(3)]
        assert [(await repo.job(job_id)).url for job_id in submitted] == ["https://pin.it/demo", pin, OTHER]
        await asyncio.gather(*(worker.run_one(job_id) for job_id in submitted))
        jobs = [await repo.job(job_id) for job_id in submitted]
        assert sorted(job.state for job in jobs) == ["failed", "failed", "success"]
        assert processor.await_count == 2
        first = [call for call in ui.calls if isinstance(call, SendMediaGroup)]
        assert len(first) == 1
        assert [media.type for media in first[0].media] == ["photo", "video", "photo"]
        assert all(not isinstance(media.media, str) for media in first[0].media)
        assert all((user, job.status_message) not in ui.messages for job in jobs[:2])

        await ui.feed(user + 1, pin)
        cached = await queue.next()
        await worker.run_one(cached)
        assert (await repo.job(cached)).state == "success" and processor.await_count == 2
        sends = [call for call in ui.calls if isinstance(call, SendMediaGroup)]
        assert [media.media for media in sends[-1].media] == [
            "album-0-photo",
            "album-1-video",
            "album-2-photo",
        ]


async def test_russian_navigation_and_admin_panels_edit_in_place(services, telegram_ui):
    from aiogram.methods import AnswerCallbackQuery, SendMessage

    repo, _ = services
    ui = telegram_ui
    user = 810
    mid = await ui.feed(user, "/start")
    assert ui.messages[user, mid]["text"].startswith("<b>Unmarked Robot</b>")
    assert not ui.buttons(user, mid)
    sections = {
        "n:help": "Как скачать",
        "n:terms": "Условия",
        "n:privacy": "Конфиденциальность",
        "n:profile": "О загрузках",
        "n:settings": "Язык",
        "n:language": "Язык",
        "n:support": "Поддержка",
    }
    for data, heading in sections.items():
        assert await ui.feed(user, data=data, message_id=mid) == mid
        assert ui.messages[user, mid]["text"].startswith(f"<b>{heading}")
        assert "n:home" not in ui.buttons(user, mid)
        if data == "n:help":
            assert set(ui.buttons(user, mid)) == {"n:support"}
        if data in ("n:settings", "n:language"):
            assert set(ui.buttons(user, mid)) == {"l:ru", "l:en", "l:uz"}
    await ui.feed(user, data="l:en", message_id=mid)
    assert await repo.language(user) == "en"
    await ui.feed(user, data="n:home", message_id=mid)
    assert "Send a public link" in ui.messages[user, mid]["text"]
    await ui.feed(user, data="l:ru", message_id=mid)
    assert "Русский ✓" == ui.buttons(user, mid)["l:ru"]
    before = len(ui.calls)
    await ui.feed(user, data="l:ru", message_id=mid)
    assert len(ui.calls) == before + 1 and isinstance(ui.calls[-1], AnswerCallbackQuery)
    await ui.feed(user, data="invalid", message_id=mid)
    assert isinstance(ui.calls[-1], AnswerCallbackQuery) and ui.calls[-1].show_alert
    assert sum(isinstance(call, SendMessage) for call in ui.calls) == 1

    admin = await ui.feed(909, "/admin")
    for name in ("stats", "errors", "platforms", "server", "users", "service"):
        assert await ui.feed(909, data=f"a:{name}", message_id=admin) == admin
        assert "a:home" in ui.buttons(909, admin)
        await ui.feed(909, data="a:home", message_id=admin)
    await ui.feed(909, data="a:service", message_id=admin)
    await ui.feed(909, data="a:maintenance", message_id=admin)
    confirmation = next(key for key in ui.buttons(909, admin) if key.startswith("a:confirm:"))
    await ui.feed(909, data="a:abort", message_id=admin)
    await ui.feed(909, data=confirmation, message_id=admin)
    assert not await repo.get_setting("maintenance")
    await ui.feed(909, data="a:service", message_id=admin)
    await ui.feed(909, data="a:maintenance", message_id=admin)
    confirmation = next(key for key in ui.buttons(909, admin) if key.startswith("a:confirm:"))
    await ui.feed(909, data=confirmation, message_id=admin)
    assert await repo.get_setting("maintenance")
    await ui.feed(909, data="a:home", message_id=admin)
    assert ui.messages[909, admin]["text"].startswith("<b>Управление Unmarked Robot</b>")


async def test_information_commands_and_cancel_without_an_active_job(telegram_ui):
    ui = telegram_ui
    user = 815
    headings = {
        "/help": "Как скачать",
        "/profile": "О загрузках",
        "/language": "Язык",
        "/settings": "Язык",
        "/support": "Поддержка",
        "/terms": "Условия использования",
        "/privacy": "Конфиденциальность",
        "/cancel": "Активных загрузок нет.",
    }
    for command, heading in headings.items():
        mid = await ui.feed(user, command)
        assert ui.messages[user, mid]["text"].startswith(f"<b>{heading}</b>")
        assert "n:home" not in ui.buttons(user, mid)
    mid = await ui.feed(user, "Привет")
    assert ui.messages[user, mid]["text"] == "Отправьте ссылку на открытую публикацию."
    assert set(ui.buttons(user, mid)) == {"n:help"}


async def test_new_chat_can_send_a_burst_and_legacy_invoices_are_declined(services, telegram_ui):
    from aiogram.methods import AnswerPreCheckoutQuery
    from aiogram.types import Update

    from unmarked.models import User

    repo, queue = services
    ui = telegram_ui
    for index in range(12):
        mid = await ui.feed(813, f"https://www.instagram.com/p/Example_{index}/")
        assert next(iter(ui.buttons(813, mid))).startswith("c:")
    assert await queue.counts() == 12
    update = Update.model_validate(
        {
            "update_id": 999,
            "pre_checkout_query": {
                "id": "old-invoice",
                "from": {"id": 814, "is_bot": False, "first_name": "Fixture"},
                "currency": "XTR",
                "total_amount": 150,
                "invoice_payload": "old-invoice",
            },
        },
        context={"bot": ui.bot},
    )
    await ui.dp.feed_update(ui.bot, update)
    reply = ui.calls[-1]
    assert isinstance(reply, AnswerPreCheckoutQuery) and not reply.ok
    assert "бесплатны" in reply.error_message
    async with repo.sessions() as db:
        assert await db.get(User, 814) is None


async def test_youtube_text_selector_video_audio_cache_and_cancellation(services, telegram_ui, monkeypatch):
    from aiogram.methods import (
        AnswerCallbackQuery,
        EditMessageMedia,
        EditMessageText,
        SendAudio,
        SendVideo,
    )
    from aiohttp import ClientSession

    from unmarked.worker import Worker

    repo, queue = services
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
            "files": [
                {
                    "kind": kind,
                    "path": "media-0.mp4",
                    "size": 100,
                    "has_audio": kind == "video",
                    "width": 640,
                    "height": 360,
                }
            ],
        }

    async with ClientSession() as session:
        monkeypatch.setattr(session, "delete", MagicMock())
        worker = Worker(repo.config, repo, queue, ui.bot, session)
        processor = AsyncMock(side_effect=extract)
        monkeypatch.setattr(worker, "request", processor)
        first = await ui.feed(820, FIRST)
        token = next(iter(ui.buttons(820, first)))[2:]
        assert (await repo.job(token)).output == "inspect"
        assert await queue.next() == token
        await worker.run_one(token)
        assert getattr(ui.calls[-1], "message_id") == first and isinstance(ui.calls[-1], EditMessageText)
        assert "&lt;Video &amp; audio&gt;" in ui.messages[820, first]["text"]
        assert "1:01:01" in ui.messages[820, first]["text"]
        assert f"h:{token}" not in ui.buttons(820, first)
        assert {"360", "720", "mp3", "m4a"} == {
            key.rsplit(":", 1)[-1] for key in ui.buttons(820, first) if key.startswith("f:")
        }
        await ui.feed(820, data=f"f:{token}:1080", message_id=first)
        assert isinstance(ui.calls[-1], AnswerCallbackQuery) and ui.calls[-1].show_alert
        assert (await repo.job(token)).state == "waiting"
        await ui.feed(820, data=f"f:{token}:360", message_id=first)
        assert isinstance(ui.calls[-1], EditMessageText)
        assert await queue.next() == token
        await worker.run_one(token)
        assert (820, first) not in ui.messages
        sent = next(call for call in ui.calls if isinstance(call, SendVideo))
        assert sent.caption == "Видео · 360p" and not isinstance(sent.video, str)

        warm = await ui.feed(821, FIRST)
        second = await queue.next()
        await worker.run_one(second)
        await ui.feed(821, data=f"f:{second}:360", message_id=warm)
        assert await queue.next() == second
        await worker.run_one(second)
        assert (821, warm) not in ui.messages and processor.await_count == 2
        assert [call.video for call in ui.calls if isinstance(call, SendVideo)][-1] == "video-id"

        audio = await ui.feed(822, FIRST)
        third = await queue.next()
        await worker.run_one(third)
        assert "text" in ui.messages[822, audio]
        await ui.feed(822, data=f"f:{third}:m4a", message_id=audio)
        assert await queue.next() == third
        await worker.run_one(third)
        assert any(isinstance(call, SendAudio) and call.caption == "Аудио · M4A" for call in ui.calls)
        assert not any(isinstance(call, EditMessageMedia) for call in ui.calls)
        assert (822, audio) not in ui.messages

        cancelled = await ui.feed(823, FIRST)
        fourth = await queue.next()
        await ui.feed(823, data=f"c:{fourth}", message_id=cancelled)
        assert "Загрузка отменена" in ui.messages[823, cancelled]["text"]
        assert (await repo.job(fourth)).state == "cancelled"
        await worker.run_one(fourth)
        assert processor.await_count == 3

        back = await ui.feed(824, FIRST)
        last = await queue.next()
        await worker.run_one(last)
        await ui.feed(824, data=f"h:{last}", message_id=back)
        assert "<b>Unmarked Robot</b>" in ui.messages[824, back]["text"]
        assert (await repo.job(last)).state == "cancelled"

        video_message = next(
            mid for (owner, mid), value in ui.messages.items() if owner == 820 and "video" in value
        )
        assert f"m:{token}" in ui.buttons(820, video_message)
        conversion = await ui.feed(820, data=f"m:{token}", message_id=video_message)
        convert_job = await queue.next()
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
    from aiogram.methods import DeleteMessage, EditMessageMedia, EditMessageText, SendMessage, SendPhoto
    from aiohttp import ClientSession

    from unmarked.worker import Worker

    repo, queue = services
    ui = telegram_ui
    user = 830
    message_id = await ui.feed(user, url)
    token = await queue.next()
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
    photo = next(call for call in ui.calls if isinstance(call, SendPhoto))
    assert photo.caption == "Фото"
    assert not any(isinstance(call, EditMessageMedia) for call in ui.calls)
    edits = [call for call in ui.calls if isinstance(call, EditMessageText)]
    assert len(edits) <= 1 and all(call.message_id == message_id for call in edits)
    deleted = next(call for call in ui.calls if isinstance(call, DeleteMessage))
    assert deleted.message_id == message_id and ui.calls.index(photo) < ui.calls.index(deleted)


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
        first = await queue.next()
        await worker.run_one(first)
        assert f"r:{first}" in ui.buttons(user, mid)
        assert "Источник не ответил" in ui.messages[user, mid]["text"]
        stranger = await ui.feed(841, "/start")
        await ui.feed(841, data=f"r:{first}", message_id=stranger)
        assert isinstance(ui.calls[-1], AnswerCallbackQuery) and ui.calls[-1].show_alert
        await ui.feed(user, data=f"r:{first}", message_id=mid)
        repeated = await queue.next()
        assert repeated != first and (await repo.job(repeated)).status_message == mid
        request.side_effect = Failure(Code.UNAVAILABLE)
        await worker.run_one(repeated)
        assert "Публикация недоступна" in ui.messages[user, mid]["text"]
        assert all(not key.startswith("r:") for key in ui.buttons(user, mid))

        user = 842
        mid = await ui.feed(user, FIRST)
        token = await queue.next()
        request.side_effect = None
        request.return_value = {
            "media_id": "fixture",
            "duration": 12,
            "choices": [{"key": "360", "size": 20}, {"key": "m4a", "size": 12}],
        }
        await worker.run_one(token)
        await ui.feed(user, data=f"f:{token}:360", message_id=mid)
        assert await queue.next() == token
        request.side_effect = Failure(Code.SIZE)
        await worker.run_one(token)
        assert "Файл слишком большой для Telegram." in ui.messages[user, mid]["text"]
        assert f"q:{token}" in ui.buttons(user, mid)
        await ui.feed(user, data=f"q:{token}", message_id=mid)
        fresh = await queue.next()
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
    token = await queue.next()
    job = await repo.job(token)
    monkeypatch.setattr(worker_module, "PROGRESS_INTERVAL", 0.015)

    async def process(request):
        for value in ("21 1200000", "23 1250000", "55 1900000", "- 850000", "-1", "-1"):
            (tmp_path / "progress").write_text(value, encoding="ascii")
            await asyncio.sleep(0.06)
        return web.json_response({"media_id": "fixture", "timings": {"download": 0.15}})

    app = web.Application()
    app.router.add_post("/attempt", process)
    async with TestServer(app) as server, ClientSession() as session:
        worker = worker_module.Worker(repo.config, repo, queue, ui.bot, session)
        result = await worker.request(str(server.make_url("/attempt")), tmp_path, job, "ru")

    assert result["media_id"] == "fixture"
    edits = [call for call in ui.calls if isinstance(call, EditMessageText)]
    assert len(edits) == 4 and all(call.message_id == message_id for call in edits)
    assert "21% · 1,2 МБ/с" in edits[0].text and "55% · 1,9 МБ/с" in edits[1].text
    assert "850 КБ/с" in edits[2].text and "%" not in edits[2].text
    assert "Готовлю файл" in edits[3].text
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
        assert denied.value.code == Code.BUSY
    async with queue.admission(1):
        await queue.publish("queued-fixture")
    with pytest.raises(Failure):
        async with queue.admission(1):
            pass
    assert await queue.next() == "queued-fixture"
    await repo.touch(711, None, "en")
    job = await repo.submit(711, normalize(SHORT), None)
    cache = DeliveryCache(queue.redis, repo)
    files = [{"id": "telegram-file", "kind": "video", "size": 700}]
    await repo.store_cache(cache.file_key(job, "id"), files)
    assert not await cache.lookup(job)
    await repo.remember_media(job.url, "id")
    assert await cache.lookup(job) == ("id", files)
    await repo.touch(712, None, "en")
    under_review = await repo.submit(712, normalize(OTHER), None)
    assert not await cache.lookup(under_review)
    await queue.redis.delete(cache.request_key(job))
    async with repo.sessions.begin() as db:
        row = await db.get_one(Alias, digest(job.url))
        row.verified_until = now() - timedelta(seconds=1)
    assert not await cache.lookup(job)


async def test_admin_control_center_navigation_confirmation_and_csv(services, telegram_ui):
    from aiogram.methods import SendDocument
    from sqlalchemy import select

    from unmarked.models import Audit

    repo, _ = services
    ui = telegram_ui
    mid = await ui.feed(909, "/admin")
    regular = await ui.feed(810, "/start")
    before = ui.messages[810, regular].copy()
    calls = len(ui.calls)
    await ui.feed(810, data="a:control:pause_queue", message_id=regular)
    assert len(ui.calls) == calls
    assert ui.messages[810, regular] == before
    assert not await repo.get_setting("queue_pause")
    assert len(ui.buttons(909, mid)) == 11
    for section in (
        "stats",
        "users",
        "downloads",
        "platforms",
        "performance",
        "queue",
        "cache",
        "errors",
        "server",
        "alerts",
        "service",
    ):
        await ui.feed(909, data=f"a:{section}", message_id=mid)
        assert "a:home" in ui.buttons(909, mid)
        await ui.feed(909, data="a:home", message_id=mid)
    await ui.feed(909, data="a:downloads", message_id=mid)
    for period in ("today", "yesterday", "week", "month", "all"):
        await ui.feed(909, data=f"a:period:{period}", message_id=mid)
        assert f"a:csv:{period}" in ui.buttons(909, mid)
    await ui.feed(909, data="a:csv:all", message_id=mid)
    assert isinstance(ui.calls[-1], SendDocument)
    assert ui.calls[-1].document.filename == "unmarked-all.csv"
    other = await ui.feed(909, "/start")
    await ui.feed(909, data="a:home", message_id=mid)
    await ui.feed(909, data="a:queue", message_id=mid)
    await ui.feed(909, data="a:control:pause_queue", message_id=mid)
    nonce = next(key for key in ui.buttons(909, mid) if key.startswith("a:confirm:"))
    # Even an old valid markup snapshot cannot move a confirmation to another message.
    ui.messages[909, other]["reply_markup"] = ui.messages[909, mid]["reply_markup"]
    await ui.feed(909, data=nonce, message_id=other)
    assert not await repo.get_setting("queue_pause")
    confirmed = ui.messages[909, mid].copy()
    await ui.feed(909, data=nonce, message_id=mid)
    ui.messages[909, mid] = confirmed
    await ui.feed(909, data=nonce, message_id=mid)
    assert await repo.get_setting("queue_pause")
    async with repo.sessions() as db:
        assert list(await db.scalars(select(Audit.action).order_by(Audit.id))) == [
            "open_admin",
            "download_csv",
            "pause_queue",
        ]


async def test_owner_controls_preserve_leases_valid_cache_and_analytics(services):
    import asyncio

    from sqlalchemy import select, update

    from unmarked.admin_controls import cache_state, control
    from unmarked.analytics import counts, csv_report, report
    from unmarked.models import Cache, History

    repo, queue = services
    for user in (1, 2, 3):
        await repo.touch(user, None, "ru")
    first, second, third = await asyncio.gather(
        repo.submit(1, normalize(FIRST), None),
        repo.submit(2, normalize(FIRST), None),
        repo.submit(3, normalize(FIRST), None),
    )
    assert await repo.claim(first.id, "live")
    with pytest.raises(Failure, match="banned"):
        await control(repo, queue, 1, "pause_queue", None)
    await control(repo, queue, 909, "pause_queue", None)
    assert await repo.claim(second.id, "pending") is None
    assert await repo.heartbeat(first.id, "live")
    with pytest.raises(Failure, match="expired"):
        await control(repo, queue, 909, "cancel_job", first.id)
    await asyncio.sleep(0.02)
    await repo.finish(first.id, "live", diagnostics={"timings": {"total": 4}, "media": "video"})
    await control(repo, queue, 909, "resume_queue", None)
    assert (await repo.job(second.id)).deadline_at > second.deadline_at
    assert await repo.claim(second.id, "stalled")
    async with repo.sessions.begin() as db:
        await db.execute(
            update(Job).where(Job.id == second.id).values(lease_until=now() - timedelta(seconds=1))
        )
    await control(repo, queue, 909, "cancel_job", second.id)
    assert (await repo.job(second.id)).state == "cancelled"
    assert await repo.claim(third.id, "failure")
    await repo.finish(third.id, "failure", Code.NETWORK, diagnostics={"stage": "metadata"})
    async with repo.sessions.begin() as db:
        db.add(Cache(key="invalid", files=[{"kind": "video"}], expires_at=now() + timedelta(days=1)))
        db.add(
            Cache(
                key="expired", files=[{"kind": "video", "id": "valid"}], expires_at=now() - timedelta(days=1)
            )
        )
        db.add(
            Cache(key="valid", files=[{"kind": "video", "id": "valid"}], expires_at=now() + timedelta(days=1))
        )
        await db.execute(
            update(Job).where(Job.id == first.id).values(finished_at=now() - timedelta(days=100))
        )
    assert (await cache_state(repo))[0].invalid == 1
    await control(repo, queue, 909, "purge_cache", None)
    await control(repo, queue, 909, "invalid_cache", None)
    before, growth = await report(repo, "all")
    assert counts(before, "outcome") == {"success": 1, "failed": 1, "cancelled": 1}
    await repo.housekeeping()
    after, growth = await report(repo, "all")
    assert csv_report(before, growth) == csv_report(after, growth)
    async with repo.sessions() as db:
        assert list(await db.scalars(select(Cache.key))) == ["valid"]
        assert await db.get(History, first.id) is None


async def test_admin_retry_is_single_delivery_and_maintenance_drains(services):
    import json

    from sqlalchemy import select

    from unmarked.admin import apply_change
    from unmarked.admin_controls import control
    from unmarked.models import Audit

    repo, queue = services
    await repo.touch(101, None, "ru")
    await repo.touch(102, None, "ru")
    prior = await repo.submit(101, normalize(OTHER), None)
    assert await repo.claim(prior.id, "lease")
    await apply_change(repo, 909, "maintenance", True)
    assert await repo.worker_access(101, prior.platform) == ("ru", None)
    with pytest.raises(Failure, match="maintenance"):
        await repo.submit(102, normalize(OTHER), None)
    await repo.finish(prior.id, "lease", Code.NETWORK, diagnostics={"stage": "metadata"})
    await queue.redis.set(
        f"unmarked:retry:{prior.id}",
        json.dumps({"retry": True, "source": OTHER, "output": prior.output, "user": 101}),
        ex=60,
    )
    with pytest.raises(Failure, match="maintenance"):
        await control(repo, queue, 909, "retry_job", prior.id)
    await apply_change(repo, 909, "maintenance", False)
    await control(repo, queue, 909, "retry_job", prior.id)
    async with repo.sessions() as db:
        jobs = list(await db.scalars(select(Job).where(Job.state == "queued")))
        assert len(jobs) == 1 and jobs[0].user_id == 101
        replay = jobs[0].id
    assert await repo.claim(replay, "retry")
    await repo.finish(replay, "retry")
    with pytest.raises(Failure, match="expired"):
        await control(repo, queue, 909, "retry_job", prior.id)
    async with repo.sessions() as db:
        assert list(await db.scalars(select(Audit.target).where(Audit.action == "retry_job"))) == [prior.id]


async def test_command_scopes_rotate_and_retired_broadcasts_are_not_claimed(services):
    import asyncio
    from types import SimpleNamespace

    from aiogram.enums import BotCommandScopeType

    from unmarked.admin import apply_change
    from unmarked.bot import register
    from unmarked.broadcast import Broadcaster, create_draft

    repo, queue = services
    bot = SimpleNamespace(id=123456, set_my_commands=AsyncMock(), delete_my_commands=AsyncMock())
    draft = await create_draft(repo, 909, "Pending message")
    await apply_change(repo, 909, "broadcast", draft)
    with pytest.raises(Failure, match="banned"):
        await create_draft(repo, 910, "Unauthorized")
    await register(bot, repo.config, repo)
    for call in bot.set_my_commands.await_args_list:
        scope = call.kwargs.get("scope")
        assert ("admin" in {item.command for item in call.args[0]}) == (scope is not None)
        if scope is not None:
            assert scope.type == BotCommandScopeType.CHAT and scope.chat_id == 909
    bot.set_my_commands.reset_mock()
    rotated = Config(_env_file=None, admin_user_id=910)
    await register(bot, rotated, repo)
    assert {call.kwargs["scope"].chat_id for call in bot.delete_my_commands.await_args_list} == {909}
    assert {
        call.kwargs["scope"].chat_id for call in bot.set_my_commands.await_args_list if "scope" in call.kwargs
    } == {910}
    assert await Broadcaster(rotated, repo, queue, bot, asyncio.Event()).claim("worker") is None

    bot.delete_my_commands.reset_mock()
    bot.set_my_commands.reset_mock()
    disabled = Config(_env_file=None, admin_user_id=None)
    await register(bot, disabled, repo)
    assert {call.kwargs["scope"].chat_id for call in bot.delete_my_commands.await_args_list} == {910}
    assert all("scope" not in call.kwargs for call in bot.set_my_commands.await_args_list)


async def test_instant_file_id_delivery_respects_access_and_recovers_a_stale_hit(
    services, telegram_ui, monkeypatch
):
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import SendMessage, SendPhoto
    from aiohttp import ClientSession
    from sqlalchemy import select

    from unmarked.admin import apply_change
    from unmarked.models import History
    from unmarked.worker import Worker

    repo, queue = services
    ui = telegram_ui
    async with ClientSession() as http:
        monkeypatch.setattr(http, "delete", MagicMock())
        worker = Worker(repo.config, repo, queue, ui.bot, http)
        extraction = AsyncMock(
            return_value={
                "media_id": "canonical-media",
                "files": [{"kind": "photo", "path": "media-0.jpg", "size": 100}],
            }
        )
        monkeypatch.setattr(worker, "request", extraction)
        await ui.feed(920, OTHER)
        await worker.run_one(await queue.next())
        assert extraction.await_count == 1

        ui.calls.clear()
        await ui.feed(921, OTHER)
        warm = await queue.next()
        assert (await repo.job(warm)).status_message is None
        await worker.run_one(warm)
        assert [type(call) for call in ui.calls] == [SendPhoto]
        assert isinstance(ui.calls[0].photo, str)
        async with repo.sessions() as db:
            history = await db.scalar(select(History).where(History.job_id == warm))
            assert history.cache_hit and history.diagnostics["timings"]["delivery_e2e"] > 0

        await apply_change(repo, 909, "maintenance", True)
        ui.calls.clear()
        await ui.feed(922, OTHER)
        assert len(ui.calls) == 1 and isinstance(ui.calls[0], SendMessage)
        assert "обслуживан" in ui.calls[0].text.lower()
        assert await queue.counts() == 0
        await apply_change(repo, 909, "maintenance", False)

        real_send = ui.bot.send_photo

        async def reject_stale_once(chat, media, **kwargs):
            if isinstance(media, str):
                raise TelegramBadRequest(
                    method=SendPhoto(chat_id=chat, photo=media), message="wrong file identifier"
                )
            return await real_send(chat, media, **kwargs)

        monkeypatch.setattr(ui.bot, "send_photo", reject_stale_once)
        ui.calls.clear()
        await ui.feed(923, OTHER)
        stale = await queue.next()
        assert (await repo.job(stale)).status_message is None
        await worker.run_one(stale)
        recovered = await repo.job(stale)
        assert recovered.state == "success" and recovered.status_message is not None
        assert any(isinstance(call, SendMessage) for call in ui.calls)
        assert extraction.await_count == 2

        async def telegram_unavailable(chat, media, **kwargs):
            raise Failure(Code.UPLOAD)

        monkeypatch.setattr(ui.bot, "send_photo", telegram_unavailable)
        repo.config.max_attempts = 1
        await ui.feed(924, OTHER)
        failed = await queue.next()
        await worker.run_one(failed)
        failed_job = await repo.job(failed)
        assert failed_job.state == "failed" and failed_job.status_message is not None
        retry_button = f"r:{failed}"
        assert retry_button in ui.buttons(924, failed_job.status_message)
        await ui.feed(924, data=retry_button, message_id=failed_job.status_message)
        retry = await queue.next()
        replay = await repo.job(retry)
        assert replay.user_id == 924 and replay.status_message == failed_job.status_message


async def test_access_bearing_links_ignore_preexisting_shared_file_ids(services, telegram_ui, monkeypatch):
    from time import time

    from aiogram.methods import SendPhoto
    from aiohttp import ClientSession

    from unmarked.worker import Worker

    repo, queue = services
    ui = telegram_ui
    url = OTHER + "?signature=fixture"
    original_id = "canonical-media"
    async with ClientSession() as http:
        monkeypatch.setattr(http, "delete", MagicMock())
        worker = Worker(repo.config, repo, queue, ui.bot, http)
        extraction = AsyncMock(
            return_value={
                "media_id": original_id,
                "files": [{"kind": "photo", "path": "media-0.jpg", "size": 100}],
            }
        )
        monkeypatch.setattr(worker, "request", extraction)
        await ui.feed(930, url)
        first = await queue.next()
        job = await repo.job(first)
        legacy = [{"id": "legacy-file-id", "kind": "photo", "size": 100}]
        key = worker.cache.file_key(job, original_id)
        await repo.remember_media(job.url, original_id)
        await repo.store_cache(key, legacy)
        await worker.cache.remember(job, original_id, legacy, time() + 60)
        await worker.run_one(first)

        await ui.feed(931, url)
        second = await queue.next()
        assert (await repo.job(second)).status_message is not None
        await worker.run_one(second)

        assert extraction.await_count == 2
        assert await repo.cache(key) == legacy
        assert (await repo.job(second)).state == "success"
        photos = [call.photo for call in ui.calls if isinstance(call, SendPhoto)]
        assert len(photos) == 2 and all(not isinstance(photo, str) for photo in photos)


async def test_expired_callback_answer_does_not_delay_a_selected_download(services, telegram_ui, monkeypatch):
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import AnswerCallbackQuery

    repo, queue = services
    ui = telegram_ui
    user = 932
    menu_id = await ui.feed(user, FIRST)
    job_id = await queue.next()
    await repo.claim(job_id, "inspector")
    await repo.wait_for_selection(job_id, "inspector", {"choices": [{"key": "720"}]}, menu_id)
    api = ui.bot.session.make_request

    async def reject_callback(bot, method, timeout=None):
        if isinstance(method, AnswerCallbackQuery):
            raise TelegramBadRequest(method=method, message="query is too old")
        return await api(bot, method, timeout)

    monkeypatch.setattr(ui.bot.session, "make_request", reject_callback)
    await ui.feed(user, data=f"f:{job_id}:720", message_id=menu_id)
    assert await queue.counts() == 1
    assert await queue.next() == job_id
    selected = await repo.job(job_id)
    assert selected.state == "queued" and selected.output == "720"
