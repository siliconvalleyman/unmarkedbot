from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter

TIMINGS: ContextVar[dict[str, float] | None] = ContextVar("timings", default=None)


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
