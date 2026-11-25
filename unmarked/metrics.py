import asyncio
import contextlib
import math
from bisect import bisect_left
from collections import Counter
from itertools import accumulate
from time import time

from redis.exceptions import RedisError

BOUNDS = (10, 25, 50, 100, 200, 300, 500, 750, 1000, 2000, 5000, 10000, 30000, 60000, 300000)
STAGES = {
    "ack": "Link acknowledgement",
    "queue": "Queue wait",
    "processor_wait": "Processor slot wait",
    "processor_rpc": "Processor request",
    "metadata": "Metadata extraction",
    "download": "Media download",
    "processing": "Media processing",
    "upload": "Telegram delivery",
    "upload_wait": "Telegram pacing wait",
    "total": "Total delivery",
}


def metrics_key(hour: int) -> str:
    return f"unmarked:metrics:{hour}"


class Metrics:
    def __init__(self, redis):
        self.redis = redis
        self.pending: Counter[str] = Counter()

    def count(self, label: str) -> None:
        self.pending[f"count:{label}"] += 1

    def observe(self, stage: str, seconds: float) -> None:
        if stage in STAGES and math.isfinite(seconds):
            bucket = bisect_left(BOUNDS, max(0, seconds) * 1000)
            self.pending[f"time:{stage}:{bucket}"] += 1

    def outcome(self, platform: str, success: bool, cached: bool = False) -> None:
        self.pending[f"platform:{platform}:{'ok' if success else 'failed'}"] += 1
        if success:
            self.pending[f"cache:{'hit' if cached else 'miss'}"] += 1

    async def flush(self) -> None:
        if not self.pending:
            return
        pending, self.pending = self.pending, Counter()
        key = metrics_key(int(time()) // 3600)
        # Metrics are expendable when Redis is down and never grow an offline backlog.
        with contextlib.suppress(RedisError, OSError, TimeoutError):
            async with asyncio.timeout(1), self.redis.pipeline(transaction=False) as pipe:
                for field, value in pending.items():
                    pipe.hincrby(key, field, value)
                pipe.expire(key, 7200)
                await pipe.execute()

    async def run(self) -> None:
        try:
            while True:
                await asyncio.sleep(2)
                await self.flush()
        finally:
            await self.flush()


async def performance_summary(redis) -> str:
    hour = int(time()) // 3600
    merged: Counter[str] = Counter()
    for values in await asyncio.gather(*(redis.hgetall(metrics_key(index)) for index in (hour - 1, hour))):
        merged.update({str(key): int(value) for key, value in values.items()})
    if not merged:
        return ""
    lines = ["Performance · current and previous hour", "Approximate P50 / P95 / P99 (ms)"]
    for stage, label in STAGES.items():
        counts = [merged[f"time:{stage}:{index}"] for index in range(len(BOUNDS) + 1)]
        count = sum(counts)
        if not count:
            continue
        levels = []
        for percentile in (0.5, 0.95, 0.99):
            target = math.ceil(percentile * count)
            for index, total in enumerate(accumulate(counts)):
                if total >= target:
                    levels.append(str(BOUNDS[index]) if index < len(BOUNDS) else f">{BOUNDS[-1]}")
                    break
        lines.append(f"{label}  {' / '.join(levels)} · {count}")
    hit, miss = merged["cache:hit"], merged["cache:miss"]
    if hit + miss:
        lines.append(f"File-ID cache  {hit} / {hit + miss} · {hit / (hit + miss):.1%}")
    if merged["count:cold_deferred"]:
        lines.append(f"Cold lane deferrals  {merged['count:cold_deferred']}")
    if merged["count:coalesced"]:
        lines.append(f"Shared download waits  {merged['count:coalesced']}")
    for name in sorted({field.split(":")[1] for field in merged if field.startswith("platform:")}):
        ok, failed = merged[f"platform:{name}:ok"], merged[f"platform:{name}:failed"]
        lines.append(f"{name} failures  {failed} / {ok + failed} · {failed / (ok + failed):.1%}")
    return "\n".join(lines)
