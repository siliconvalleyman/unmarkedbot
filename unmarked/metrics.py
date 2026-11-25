import asyncio
import contextlib
import math
from bisect import bisect_left
from collections import Counter
from itertools import accumulate
from time import time

from redis.exceptions import RedisError

from unmarked.diagnostics import CURRENT
from unmarked.i18n import METRIC_LABELS, admin_text

BOUNDS = (10, 25, 50, 100, 200, 300, 500, 750, 1000, 2000, 5000, 10000, 30000, 60000, 300000)


def metrics_key(hour: int) -> str:
    return f"unmarked:metrics:{hour}"


class Metrics:
    def __init__(self, redis):
        self.redis = redis
        self.pending: Counter[str] = Counter()

    def count(self, label: str) -> None:
        self.pending[f"count:{label}"] += 1

    def observe(self, stage: str, seconds: float) -> None:
        if (trace := CURRENT.get()) is not None:
            trace.add(stage, seconds)
        if stage in METRIC_LABELS and math.isfinite(seconds):
            bucket = bisect_left(BOUNDS, max(0, seconds) * 1000)
            self.pending[f"time:{stage}:{bucket}"] += 1

    def transfer(self, lane: str, size, seconds) -> None:
        if (
            type(size) in (int, float)
            and 0 < size < 10**12
            and type(seconds) in (int, float)
            and 0 < seconds < 86400
        ):
            self.pending[f"bytes:{lane}"] += int(size)
            self.pending[f"usec:{lane}"] += max(1, int(seconds * 1_000_000))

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
        loop = asyncio.get_running_loop()
        try:
            while True:
                wake = loop.time() + 2
                await asyncio.sleep(2)
                self.observe("loop_lag", loop.time() - wake)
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
    lines = [admin_text("perf_header"), admin_text("perf_units")]
    for stage, label in METRIC_LABELS.items():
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
    for lane, title in (("cdn", "HTTP-источник"), ("telegram", "Multipart в Telegram")):
        if duration := merged[f"usec:{lane}"]:
            lines.append(f"{title} · {merged[f'bytes:{lane}'] / duration:.2f} МБ/с")
    hit, miss = merged["cache:hit"], merged["cache:miss"]
    if hit + miss:
        lines.append(admin_text("perf_cache", hit=hit, total=hit + miss, ratio=hit / (hit + miss)))
    if merged["count:cold_deferred"]:
        lines.append(admin_text("perf_deferred", count=merged["count:cold_deferred"]))
    if merged["count:coalesced"]:
        lines.append(admin_text("perf_coalesced", count=merged["count:coalesced"]))
    for name in sorted({field.split(":")[1] for field in merged if field.startswith("platform:")}):
        ok, failed = merged[f"platform:{name}:ok"], merged[f"platform:{name}:failed"]
        lines.append(
            admin_text(
                "perf_failures", platform=name, failed=failed, total=ok + failed, ratio=failed / (ok + failed)
            )
        )
    return "\n".join(lines)
