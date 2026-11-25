"""Measure album delivery with a fixed round-trip time and simulated Bot API."""

import argparse
import asyncio
import json
from statistics import median
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.methods import SendMediaGroup, SendPhoto, SendVideo
from aiogram.types import Message

from unmarked.config import Config
from unmarked.telegram_io import bot_for
from unmarked.worker import Worker


async def measure(runs: int, round_trip_ms: float):
    config = Config(_env_file=None, bot_token="123456:local-album-benchmark")
    repo = SimpleNamespace(
        config=config, heartbeat=AsyncMock(return_value=True), media_checkpoint=AsyncMock()
    )
    queue = SimpleNamespace(redis=None, pace_media=AsyncMock())
    bot = bot_for(config)
    count = 0

    def receipt(kind: str, index: int):
        info = {"file_id": f"file-{index}", "file_unique_id": f"unique-{index}", "width": 640, "height": 360}
        media = {"photo": [info]} if kind == "photo" else {"video": {**info, "duration": 2}}
        return Message.model_validate(
            {"chat": {"id": 1, "type": "private"}, "message_id": index, "date": 1, **media}
        )

    async def api(_, method, timeout=None):
        nonlocal count
        count += 1
        await asyncio.sleep(round_trip_ms / 1000)
        if isinstance(method, SendMediaGroup):
            return [receipt(str(item.type), int(item.media)) for item in method.media]
        if isinstance(method, SendPhoto):
            return receipt("photo", int(method.photo))
        if isinstance(method, SendVideo):
            return receipt("video", int(method.video))
        raise AssertionError(type(method))

    bot.session.make_request = api
    try:
        worker = Worker(config, repo, queue, bot, None)
        items = [
            {"kind": kind, "size": 1, "id": str(index)}
            for index, kind in enumerate(["photo", "video"] * 5, 1)
        ]
        times = []
        for _ in range(runs):
            job = SimpleNamespace(id="album", user_id=1, output="auto", delivered=[])
            start = perf_counter()
            await worker.deliver_items(job, "owner", items, None, "ru")
            times.append((perf_counter() - start) * 1000)
            assert [entry["message_id"] for entry in job.delivered] == list(range(1, len(items) + 1))
        times.sort()
        print(
            json.dumps(
                {
                    "runs": runs,
                    "round_trip_ms": round_trip_ms,
                    "api_requests_per_album": count // runs,
                    "checkpoints_per_album": repo.media_checkpoint.await_count // runs,
                    "p50_ms": round(median(times), 2),
                    "p95_ms": round(times[(runs - 1) * 95 // 100], 2),
                    "p99_ms": round(times[(runs - 1) * 99 // 100], 2),
                }
            )
        )
    finally:
        await bot.session.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=30)
    parser.add_argument("--round-trip-ms", type=float, default=25)
    args = parser.parse_args()
    asyncio.run(measure(args.runs, args.round_trip_ms))
