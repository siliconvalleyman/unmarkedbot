"""Collect bounded, allowlisted diagnostics within one worker attempt."""

import math
from contextvars import ContextVar
from dataclasses import dataclass, field

from unmarked.errors import Code, log
from unmarked.i18n import METRIC_LABELS
from unmarked.timing import ENGINE_NAMES

STAGES = frozenset(METRIC_LABELS) | {
    "admission",
    "normalization",
    "short_redirect",
    "coalescing",
    "processor_rpc",
    "processor_capacity",
    "processor_io",
    "selection",
    "finalization",
    "merge",
    "child_start",
    "extractor",
    "media_validation",
}
MEDIA = frozenset({"photo", "video", "audio", "document", "mixed"})


@dataclass
class Trace:
    stage: str = "admission"
    timings: dict[str, float] = field(default_factory=dict)
    media: str | None = None
    cache_hits: int = 0
    cache_misses: int = 0
    saved_bytes: int = 0
    http_status: int | None = None
    engines: list[str] = field(default_factory=list)
    fallbacks: list[dict] = field(default_factory=list)

    def add(self, stage: str, elapsed: float):
        if stage in STAGES and type(elapsed) in (float, int) and math.isfinite(elapsed):
            self.timings[stage] = self.timings.get(stage, 0) + max(0, elapsed)

    def capture(self, result: dict) -> None:
        if (status := result.get("http_status")) is not None and type(status) is int and 400 <= status < 600:
            self.http_status = status
        engines = result.get("engines", [])
        if isinstance(engines, list):
            self.engines.extend(
                name for name in engines[:8] if isinstance(name, str) and name in ENGINE_NAMES
            )
        fallbacks = result.get("fallbacks", [])
        if isinstance(fallbacks, list):
            for item in fallbacks[:8]:
                if (
                    not isinstance(item, dict)
                    or not isinstance(code := item.get("error"), str)
                    or code not in Code
                ):
                    continue
                status = item.get("http_status")
                self.fallbacks.append(
                    {
                        "error": code,
                        "http_status": status if type(status) is int and 400 <= status < 600 else None,
                    }
                )

    def document(self) -> dict:
        return {
            "stage": self.stage if self.stage in STAGES else "processor_rpc",
            "timings": {key: round(value, 4) for key, value in self.timings.items()},
            "media": self.media if self.media in MEDIA else None,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "saved_bytes": self.saved_bytes,
            "http_status": self.http_status,
            "engines": self.engines[:8],
            "fallbacks": self.fallbacks[:8],
        }

    def report(self, job, result: str, code: Code | None = None) -> None:
        log.info(
            "download_result",
            extra={
                "download": {
                    "request_id": job.id,
                    "platform": job.platform,
                    "attempt": job.attempt,
                    "result": result,
                    "error": code.value if code else None,
                    **self.document(),
                }
            },
        )


CURRENT: ContextVar[Trace | None] = ContextVar("download_trace", default=None)


def mark(stage: str):
    if (trace := CURRENT.get()) is not None:
        trace.stage = stage
