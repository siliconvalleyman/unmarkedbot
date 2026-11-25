"""Collect bounded, allowlisted diagnostics within one worker attempt."""

import math
from contextvars import ContextVar
from dataclasses import dataclass, field

from unmarked.i18n import METRIC_LABELS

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

    def add(self, stage: str, elapsed: float):
        if stage in STAGES and type(elapsed) in (float, int) and math.isfinite(elapsed):
            self.timings[stage] = self.timings.get(stage, 0) + max(0, elapsed)

    def document(self) -> dict:
        return {
            "stage": self.stage if self.stage in STAGES else "processor_rpc",
            "timings": {key: round(value, 4) for key, value in self.timings.items()},
            "media": self.media if self.media in MEDIA else None,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "saved_bytes": self.saved_bytes,
        }


CURRENT: ContextVar[Trace | None] = ContextVar("download_trace", default=None)


def mark(stage: str):
    if (trace := CURRENT.get()) is not None:
        trace.stage = stage
