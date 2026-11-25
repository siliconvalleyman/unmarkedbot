"""Compare Telegram transports using the same public CC0 MP4 in the owner's private chat."""

import argparse
import asyncio
import contextlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter, time
from types import SimpleNamespace
from urllib.parse import urlsplit

from aiogram.exceptions import TelegramAPIError
from aiogram.methods import SendMessage, SendVideo
from aiogram.types import InputFile, Update
from aiohttp import ClientSession, ClientTimeout
from sqlalchemy import delete

from unmarked.config import Config
from unmarked.delivery_cache import DeliveryCache
from unmarked.models import Job
from unmarked.queue import Queue
from unmarked.repository import Repository
from unmarked.telegram_io import bot_for, send_item
from unmarked.urls import normalize

SOURCE = "https://interactive-examples.mdn.mozilla.net/media/cc0-videos/flower.mp4"
LIMIT = 20_000_000
CHUNK = 256 * 1024


class FixtureInput(InputFile):
    def __init__(self, http):
        super().__init__("flower.mp4", CHUNK)
        self.http = http
        self.size = 0
        self.first_byte = self.source_finished = 0.0

    async def read(self, bot):
        started = perf_counter()
        async with self.http.get(SOURCE, allow_redirects=False) as response:
            if response.status != 200 or response.content_type != "video/mp4":
                raise RuntimeError("Unexpected fixture response")
            async for chunk in response.content.iter_chunked(self.chunk_size):
                if not self.size:
                    self.first_byte = perf_counter() - started
                self.size += len(chunk)
                if self.size > LIMIT:
                    raise RuntimeError("Fixture exceeds its benchmark bound")
                yield chunk
        self.source_finished = perf_counter() - started


def report(name, started, **measurements):
    print(json.dumps({"transport": name, "seconds": perf_counter() - started, **measurements}), flush=True)


async def main(runs, app_cache=False):
    config = Config(_env_file=os.environ.get("BENCH_ENV_FILE", ".env"))
    owner = config.admin_user_id
    if owner is None:
        raise SystemExit("Set ADMIN_USER_ID to the consenting recipient of this private-chat test.")
    bot = bot_for(config)
    sent: list[int] = []
    try:
        # Warm the Bot API connection without modifying polling or webhook state.
        await bot.get_me()
        async with ClientSession(timeout=ClientTimeout(total=60), trust_env=False) as http:
            if app_cache:
                await measure_app_cache(config, bot, http, owner, sent, runs)
                return
            for _ in range(runs):
                with TemporaryDirectory() as root:
                    folder = Path(root)
                    started = perf_counter()
                    first = FixtureInput(http)
                    with (folder / "media-0.mp4").open("wb") as output:
                        async for chunk in first.read(bot):
                            output.write(chunk)
                    transfer = perf_counter() - started
                    upload_start = perf_counter()
                    item = {"kind": "video", "path": "media-0.mp4", "size": first.size}
                    message, receipt = await send_item(bot, owner, item, folder, LIMIT)
                    sent.append(message.message_id)
                    if not message.video:
                        raise RuntimeError("Telegram did not return the uploaded video")
                    report(
                        "temporary-file",
                        started,
                        source_ttfb=first.first_byte,
                        source_seconds=transfer,
                        upload_seconds=perf_counter() - upload_start,
                        bytes=first.size,
                    )

                    await asyncio.sleep(1.1)
                    started = perf_counter()
                    message, _ = await send_item(bot, owner, receipt, None, LIMIT)
                    sent.append(message.message_id)
                    if not message.video:
                        raise RuntimeError("Telegram did not return the cached video")
                    report("file-id", started)

                    await asyncio.sleep(1.1)
                    started = perf_counter()
                    try:
                        message = await bot.send_video(owner, SOURCE, supports_streaming=True)
                    except TelegramAPIError as exc:
                        report("telegram-url", started, error=type(exc).__name__)
                    else:
                        sent.append(message.message_id)
                        report("telegram-url", started, video_received=bool(message.video))

                    await asyncio.sleep(1.1)
                    started = perf_counter()
                    stream = FixtureInput(http)
                    try:
                        message = await bot.send_video(owner, stream, supports_streaming=True)
                    except (TelegramAPIError, OSError, TimeoutError) as exc:
                        report("streaming-multipart", started, error=type(exc).__name__)
                    else:
                        sent.append(message.message_id)
                        if stream.size != first.size or not message.video:
                            raise RuntimeError("Streaming did not deliver the complete fixture")
                        report(
                            "streaming-multipart",
                            started,
                            source_ttfb=stream.first_byte,
                            source_seconds=stream.source_finished,
                            bytes=stream.size,
                        )
                    await asyncio.sleep(1.1)
    finally:
        if sent:
            with contextlib.suppress(TelegramAPIError):
                await bot.delete_messages(owner, sent)
        await bot.session.close()


async def measure_app_cache(config, bot, http, owner, sent, runs):
    from unmarked.bot import dispatcher
    from unmarked.worker import Worker

    database, redis = os.environ["TEST_DATABASE_URL"], os.environ["TEST_REDIS_URL"]
    if not urlsplit(database).path.endswith("_test") or urlsplit(redis).path != "/15":
        raise SystemExit("Use an isolated test PostgreSQL database and Redis DB 15")
    config.database_url = database
    config.redis_url = redis
    config.generic_hosts = "interactive-examples.mdn.mozilla.net"
    config.media_sends_per_second = 1
    link = normalize(SOURCE, config.extra_hosts)

    seed = await bot.send_video(owner, SOURCE, supports_streaming=True)
    sent.append(seed.message_id)
    if not seed.video or not seed.video.file_size:
        raise RuntimeError("Cache seed was unavailable")
    job = SimpleNamespace(url=link.url, platform=link.platform, output="auto")
    media = [
        {
            "id": seed.video.file_id,
            "kind": "video",
            "size": seed.video.file_size,
            "width": seed.video.width,
            "height": seed.video.height,
            "duration": seed.video.duration,
        }
    ]

    repo, queue = Repository(config), Queue(redis)
    try:
        await queue.redis.flushdb()
        async with repo.sessions.begin() as db:
            await db.execute(delete(Job).where(Job.user_id == owner))
        await repo.touch(owner, None, "ru")
        cache = DeliveryCache(queue.redis, repo)
        await cache.remember(job, "benchmark-media", media, time() + 120)
        dp = dispatcher(config, repo, queue, bot)
        worker = Worker(config, repo, queue, bot, http)
        request = bot.session.make_request
        api = []

        async def measure(bot, method, timeout=None):
            result = await request(bot, method, timeout)
            if isinstance(method, (SendMessage, SendVideo)):
                if isinstance(method, SendVideo) and not result.video:
                    raise RuntimeError("Telegram did not return the cached video")
                api.append((type(method).__name__, perf_counter()))
                sent.append(result.message_id)
            return result

        bot.session.make_request = measure
        for index in range(runs):
            await asyncio.sleep(1.1)
            api.clear()
            update = Update.model_validate(
                {
                    "update_id": index + 1,
                    "message": {
                        "message_id": index + 1,
                        "date": int(time()),
                        "text": SOURCE,
                        "chat": {"id": owner, "type": "private"},
                        "from": {"id": owner, "is_bot": False, "first_name": "Benchmark fixture"},
                    },
                },
                context={"bot": bot},
            )
            start = perf_counter()
            await dp.feed_update(bot, update)
            request_id = await queue.next()
            if request_id is None:
                raise RuntimeError("Benchmark job did not reach the queue")
            await worker.run_one(request_id)
            if (await repo.job(request_id)).state != "success" or not api or api[-1][0] != "SendVideo":
                raise RuntimeError("Benchmark job did not deliver media")
            print(
                json.dumps(
                    {
                        "transport": "app-cache",
                        "seconds": api[-1][1] - start,
                        "acknowledgements": sum(call == "SendMessage" for call, _ in api),
                    }
                ),
                flush=True,
            )
    finally:
        await queue.redis.aclose()
        await repo.engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, choices=range(1, 6), default=1)
    parser.add_argument("--send-to-configured-owner", action="store_true", required=True)
    parser.add_argument(
        "--app-cache",
        action="store_true",
        help="Exercise dispatch and worker with a seeded cache and real Telegram.",
    )
    args = parser.parse_args()
    asyncio.run(main(args.runs, args.app_cache))
