"""Reproduce head-of-line stalls with a local database, queue, and controlled I/O."""

import argparse
import asyncio
import contextlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace
from urllib.parse import urlsplit

from aiogram.methods import EditMessageText, SendPhoto
from aiogram.types import Update
from aiohttp import ClientSession, web
from sqlalchemy import func, select, text

from benchmarks.run import Fixtures
from unmarked.bot import dispatcher, poll
from unmarked.config import Config
from unmarked.i18n import tr
from unmarked.models import Job
from unmarked.queue import Queue
from unmarked.repository import Repository, now
from unmarked.telegram_io import bot_for
from unmarked.worker import Worker


class SlowFixtures(Fixtures):
    def __init__(self, spool):
        super().__init__(spool)
        self.first_cold = asyncio.Event()
        self.slow_status = False
        self.delayed_edits = set()
        self.file_id_chats = set()

    async def processor(self, request):
        payload = await request.json()
        if "/slow/" in payload["url"]:
            self.first_cold.set()
            await asyncio.sleep(1.5)
        return await super().processor(request)

    async def telegram(self, bot, method, timeout=None):
        if self.slow_status and isinstance(method, EditMessageText) and tr("ru", "uploading") in method.text:
            self.delayed_edits.add(method.chat_id)
            await asyncio.sleep(1.25)
        if isinstance(method, SendPhoto) and isinstance(method.photo, str):
            self.file_id_chats.add(method.chat_id)
        return await super().telegram(bot, method, timeout)


def milliseconds(seconds):
    return round(seconds * 1000, 2)


async def delivery_cases(config, report):
    with TemporaryDirectory() as directory:
        config.spool = Path(directory)
        fixtures = SlowFixtures(config.spool)
        app = web.Application()
        app.router.add_post("/attempt/{attempt}", fixtures.processor)

        async def remove(request):
            return web.Response(status=204)

        app.router.add_delete("/attempt/{attempt}", remove)
        server = web.AppRunner(app)
        await server.setup()
        await web.TCPSite(server, "127.0.0.1", int(urlsplit(config.processor_url).port or 0)).start()

        repo, queue, bot = Repository(config), Queue(config.redis_url), bot_for(config)
        bot.session.make_request = fixtures.telegram
        dp = dispatcher(config, repo, queue, bot)
        seed = "https://fixture.example/warm/item.jpg"

        async def submit(user: int, url: str):
            fixtures.started[user] = perf_counter()
            await dp.feed_update(
                bot,
                Update.model_validate(
                    {
                        "update_id": user,
                        "message": {
                            "message_id": user,
                            "date": int(now().timestamp()),
                            "chat": {"id": user, "type": "private"},
                            "from": {
                                "id": user,
                                "is_bot": False,
                                "first_name": "Fixture",
                                "language_code": "en",
                            },
                            "text": url,
                        },
                    },
                    context={"bot": bot},
                ),
            )

        async def wait_for_completion(users: list[int]):
            async with asyncio.timeout(45):
                while True:
                    async with repo.sessions() as db:
                        result = await db.scalar(
                            select(func.count())
                            .select_from(Job)
                            .where(Job.user_id.in_(users), Job.state == "success")
                        )
                    if result == len(users):
                        break
                    await asyncio.sleep(0.05)

        def record(name, user):
            report(
                {
                    "case": name,
                    "ack_ms": milliseconds(fixtures.acks[user]),
                    "delivery_ms": milliseconds(fixtures.delivered[user]),
                    "file_id": user in fixtures.file_id_chats,
                    "delayed_edit": user in fixtures.delayed_edits,
                }
            )

        try:
            async with repo.engine.begin() as db:
                await db.execute(text("TRUNCATE users, media_cache, media_aliases CASCADE"))
            await queue.redis.flushdb()
            async with ClientSession() as http:
                worker = Worker(config, repo, queue, bot, http)
                runner = asyncio.create_task(worker.run())
                try:
                    await submit(101, seed)
                    await wait_for_completion([101])
                    cold = [102, 103, 104, 105]
                    await asyncio.gather(
                        *(submit(user, f"https://fixture.example/slow/{user}.jpg") for user in cold)
                    )
                    await asyncio.wait_for(fixtures.first_cold.wait(), timeout=3)
                    await asyncio.sleep(0.15)
                    await submit(106, seed)
                    await wait_for_completion([106, *cold])
                    record("warm_behind_four_cold", 106)
                    fixtures.slow_status = True
                    await submit(107, seed)
                    await wait_for_completion([107])
                    record("warm_with_slow_status_edit", 107)
                    await submit(108, "https://fixture.example/cold/new.jpg")
                    await wait_for_completion([108])
                    record("cold_with_slow_status_edit", 108)
                    fixtures.slow_status = False
                    fixtures.first_cold.clear()
                    shared = [109, 110, 111]
                    await asyncio.gather(
                        *(submit(user, "https://fixture.example/slow/shared.jpg") for user in shared)
                    )
                    await asyncio.wait_for(fixtures.first_cold.wait(), timeout=3)
                    await asyncio.sleep(0.15)
                    await submit(112, "https://fixture.example/cold/unrelated.jpg")
                    await wait_for_completion([112, *shared])
                    record("cold_behind_three_same_url", 112)
                finally:
                    worker.stop.set()
                    await runner
        finally:
            await server.cleanup()
            await bot.session.close()
            await queue.redis.aclose()
            await repo.engine.dispose()


async def polling_case(report):
    start = perf_counter()
    fast_received = asyncio.Event()
    updates = [
        SimpleNamespace(update_id=1, message=SimpleNamespace(chat=SimpleNamespace(id=1))),
        SimpleNamespace(update_id=2, message=SimpleNamespace(chat=SimpleNamespace(id=2))),
    ]
    calls = 0
    result = 0.0

    class Telegram:
        async def delete_webhook(self, **kwargs):
            pass

        async def __call__(self, method, request_timeout):
            nonlocal calls
            calls += 1
            offset = method.offset or 0
            if offset > 2:
                await asyncio.Future()
            available = updates[:1] if perf_counter() - start < 0.125 else updates
            if not any(update.update_id >= offset for update in available):
                await asyncio.sleep(0.125)
                available = updates
            return [update for update in available if update.update_id >= offset]

    class Dispatcher:
        def resolve_used_update_types(self):
            return ["message"]

        def __getitem__(self, name):
            return Config(update_concurrency=4)

        async def feed_update(self, bot, update):
            nonlocal result
            if update.update_id == 1:
                await asyncio.sleep(1.5)
            else:
                result = perf_counter() - start - 0.125
                fast_received.set()

    task = asyncio.create_task(poll(Dispatcher(), Telegram()))
    try:
        await asyncio.wait_for(fast_received.wait(), timeout=8)
        report(
            {
                "case": "poll_new_chat_behind_slow_chat",
                "delivery_ms": milliseconds(result),
                "poll_calls": calls,
            }
        )
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def main(port):
    db, redis = os.environ["TEST_DATABASE_URL"], os.environ["TEST_REDIS_URL"]
    if not urlsplit(db).path.endswith("_test") or urlsplit(redis).path != "/15":
        raise SystemExit("Use a disposable test database and Redis DB 15")
    config = Config(
        _env_file=None,
        database_url=db,
        redis_url=redis,
        bot_token="12345:benchmark-only",
        generic_hosts="fixture.example",
        processor_url=f"http://127.0.0.1:{port}",
        worker_concurrency=2,
        delivery_concurrency=4,
        update_concurrency=4,
        media_sends_per_second=1000,
    )

    def report(result):
        print(json.dumps(result), flush=True)

    await polling_case(report)
    await delivery_cases(config, report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18094)
    asyncio.run(main(parser.parse_args().port))
