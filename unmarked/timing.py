from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter

from unmarked.errors import Failure

TIMINGS: ContextVar[dict[str, float] | None] = ContextVar("timings", default=None)
ENGINES: ContextVar[list[str] | None] = ContextVar("engines", default=None)
FALLBACKS: ContextVar[list[dict] | None] = ContextVar("fallbacks", default=None)
ENGINE_NAMES = frozenset(
    {
        "native_http",
        "gallery_dl",
        "instagram_embed",
        "threads_metadata",
        "yt_dlp",
        "yt_dlp_snapshot",
        "vimeo_oembed",
    }
)


def engine(name: str) -> None:
    if (attempts := ENGINES.get()) is not None and name in ENGINE_NAMES and len(attempts) < 8:
        attempts.append(name)


def fallback(failure: Failure) -> None:
    if (attempts := FALLBACKS.get()) is not None and len(attempts) < 8:
        attempts.append({"error": failure.code.value, "http_status": failure.http_status})


@contextmanager
def phase(name: str):
    start = perf_counter()
    try:
        yield
    except Exception as exc:
        if not hasattr(exc, "download_stage"):
            setattr(exc, "download_stage", name)
        raise
    finally:
        if (timings := TIMINGS.get()) is not None:
            timings[name] = timings.get(name, 0) + perf_counter() - start
