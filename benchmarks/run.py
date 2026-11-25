"""Run controlled ingress and delivery workloads against isolated PostgreSQL and Redis."""

import argparse
import asyncio
import ctypes
import json
import os
import time
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from aiogram.methods import SendMessage, SendPhoto
from aiogram.types import Update
from aiohttp import ClientSession, web
from sqlalchemy import event, select, text

from unmarked.bot import dispatcher
from unmarked.config import Config
from unmarked.models import Job
from unmarked.queue import Queue
from unmarked.repository import Repository, digest, now
from unmarked.telegram_io import bot_for
from unmarked.worker import Worker


def rss_mb():
    if os.name == "nt":
        fields = (ctypes.c_size_t * 9)()
        fields[0] = ctypes.sizeof(fields)
        handle = ctypes.c_void_p(-1)
        if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(fields), ctypes.sizeof(fields)):
            return fields[2] / 1_000_000
        return 0
    with open("/proc/self/statm", encoding="ascii") as statm:
        return int(statm.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1_000_000


def quantiles(samples):
    values = sorted(samples)
    return {f"p{p}_ms": round(values[(len(values) - 1) * p // 100] * 1000, 2) for p in (50, 95, 99)}


class Fixtures:
    def __init__(self, spool, ack_ms=0):
        self.spool = spool
        self.ack_delay = ack_ms / 1000
        self.started = {}
        self.acks = {}
        self.delivered = {}
        self.stats = Counter()
        self.active = 0

    async def processor(self, request):
        payload = await request.json()
        self.stats["processor_requests"] += 1
        self.active += 1
        self.stats["peak_processor"] = max(self.stats["peak_processor"], self.active)
        try:
            await asyncio.sleep(0.035)
            folder = self.spool / request.match_info["attempt"]
            folder.mkdir(exist_ok=True)
            (folder / "media-0.jpg").write_bytes(b"fixture" * 1024)
            return web.json_response(
                {
                    "media_id": digest(payload["url"]),
                    "files": [{"kind": "photo", "path": "media-0.jpg", "size": 7168}],
                }
            )
        finally:
            self.active -= 1

    async def telegram(self, bot, method, timeout=None):
        self.stats["telegram_requests"] += 1
        await asyncio.sleep(0.003 + (self.ack_delay if isinstance(method, SendMessage) else 0))
        chat = getattr(method, "chat_id", None)
        if isinstance(method, SendMessage) and chat in self.started:
            self.acks.setdefault(chat, time.perf_counter() - self.started[chat])
        result = {
            "message_id": self.stats["telegram_requests"],
            "date": int(now().timestamp()),
            "chat": {"id": chat or 1, "type": "private"},
            "text": getattr(method, "text", None),
        }
        if isinstance(method, SendPhoto):
            self.delivered[chat] = time.perf_counter() - self.started[chat]
            self.stats["file_id_sends" if isinstance(method.photo, str) else "uploads"] += 1
            result["photo"] = [
                {"file_id": "fixture-id", "file_unique_id": "fixture", "width": 10, "height": 10}
            ]
        from aiogram.types import Message

        return Message.model_validate(result, context={"bot": bot})


async def measure(repo, dp, bot, fixtures, query_count, count, mode):
    start = time.perf_counter()
    cpu = time.process_time()
    peak = rss_mb()
    offset = query_count[0]
    fixtures.stats.clear()
    fixtures.started.clear()
    fixtures.acks.clear()
    fixtures.delivered.clear()
    namespace = {"cold": 1, "warm": 1, "shared": 2}[mode]
    base = {"cold": 10_000, "warm": 20_000, "shared": 30_000}[mode] + count * 100

    ingress_limit = asyncio.Semaphore(48)

    async def submit(index):
        user = base + index
        source = f"https://fixture.example/{namespace}/{count}/{0 if mode == 'shared' else index}.jpg"
        fixtures.started[user] = time.perf_counter()
        update = Update.model_validate(
            {
                "update_id": user,
                "message": {
                    "message_id": user,
                    "date": int(now().timestamp()),
                    "chat": {"id": user, "type": "private"},
                    "from": {"id": user, "is_bot": False, "first_name": "Fixture", "language_code": "en"},
                    "text": source,
                },
            },
            context={"bot": bot},
        )
        async with ingress_limit:
            await dp.feed_update(bot, update)

    ingress = asyncio.gather(*(submit(index) for index in range(count)))
    try:
        async with asyncio.timeout(150):
            while True:
                peak = max(peak, rss_mb())
                if ingress.done():
                    ingress.result()
                    async with repo.sessions() as db:
                        states = Counter(
                            await db.scalars(
                                select(Job.state).where(
                                    Job.user_id >= base,
                                    Job.user_id < base + count,
                                )
                            )
                        )
                    if states["success"] + states["failed"] + states["cancelled"] >= count:
                        break
                await asyncio.sleep(0.1)
    finally:
        if not ingress.done():
            ingress.cancel()
            await asyncio.gather(ingress, return_exceptions=True)
    elapsed = time.perf_counter() - start
    if states["success"] != count or len(fixtures.delivered) != count:
        raise RuntimeError(f"Incomplete {mode}/{count} workload: {states}")
    return {
        "users": count,
        "mode": mode,
        "ack": quantiles(fixtures.acks.values()) if fixtures.acks else None,
        "acknowledgements": len(fixtures.acks),
        "delivery": quantiles(fixtures.delivered.values()),
        "seconds": round(elapsed, 3),
        "jobs_per_second": round(count / elapsed, 1),
        "python_cpu_seconds": round(time.process_time() - cpu, 3),
        "python_peak_rss_mb": round(peak, 1),
        "sql_statements": query_count[0] - offset,
        **fixtures.stats,
    }


async def main(args):
    database, redis = os.environ["TEST_DATABASE_URL"], os.environ["TEST_REDIS_URL"]
    if not urlsplit(database).path.endswith("_test") or urlsplit(redis).path != "/15":
        raise SystemExit(
            "Use disposable PostgreSQL and Redis services with database suffix _test and Redis DB 15."
        )
    with TemporaryDirectory() as temp:
        fixtures = Fixtures(Path(temp), args.ack_ms)
        app = web.Application()
        app.router.add_post("/attempt/{attempt}", fixtures.processor)

        async def remove(request):
            import shutil

            shutil.rmtree(fixtures.spool / request.match_info["attempt"], ignore_errors=True)
            return web.Response(status=204)

        app.router.add_delete("/attempt/{attempt}", remove)
        server = web.AppRunner(app)
        await server.setup()
        await web.TCPSite(server, "127.0.0.1", args.port).start()
        config = Config(
            _env_file=None,
            database_url=database,
            redis_url=redis,
            bot_token="12345:benchmark-only",
            generic_hosts="fixture.example",
            spool=fixtures.spool,
            processor_url=f"http://127.0.0.1:{args.port}",
            worker_concurrency=3,
            media_sends_per_second=1000,
        )
        repo, queue, bot = Repository(config), Queue(redis), bot_for(config)
        bot.session.make_request = fixtures.telegram
        dp = dispatcher(config, repo, queue, bot)
        query_count = [0]

        @event.listens_for(repo.engine.sync_engine, "before_cursor_execute")
        def count_sql(*_):
            query_count[0] += 1

        try:
            async with repo.engine.begin() as db:
                await db.execute(text("TRUNCATE users, media_cache, media_aliases CASCADE"))
            await queue.redis.flushdb()
            async with ClientSession() as http:
                worker = Worker(config, repo, queue, bot, http)
                runner = asyncio.create_task(worker.run())
                try:
                    for count in args.users:
                        samples = [
                            await measure(repo, dp, bot, fixtures, query_count, count, mode)
                            for mode in ("cold", "warm")
                        ]
                        for sample in samples:
                            print(json.dumps(sample), flush=True)
                    if args.shared:
                        print(
                            json.dumps(await measure(repo, dp, bot, fixtures, query_count, 100, "shared")),
                            flush=True,
                        )
                finally:
                    worker.stop.set()
                    await runner
        finally:
            await server.cleanup()
            await bot.session.close()
            await queue.redis.aclose()
            await repo.engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--users", nargs="+", type=int, default=[10, 50, 100, 500])
    parser.add_argument("--port", type=int, default=18093)
    parser.add_argument("--ack-ms", type=float, default=0)
    parser.add_argument("--shared", action="store_true")
    asyncio.run(main(parser.parse_args()))
