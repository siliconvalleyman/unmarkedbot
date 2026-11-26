"""Compare download decisions with controlled provider responses and no external traffic."""

import argparse
import json
import statistics
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from types import SimpleNamespace
from unittest.mock import patch

from unmarked import media_child
from unmarked.config import Config
from unmarked.errors import Failure
from unmarked.gallery import Attachment

CASES = ("healthy", "gallery_forbidden", "stale_rendition", "viewer_auth", "rate_limited")
REQUEST = {
    "url": "https://www.instagram.com/p/Fixture/",
    "output": "auto",
    "limit": 1_000_000,
    "budget": 8_000_000,
}


def measure(case: str, runs: int, work: Path) -> dict:
    attempts = 0
    recovered = 0
    restricted_public = 0
    gallery_calls = 0
    native_calls = 0
    outcomes: dict[str, int] = {}
    timings = []

    def reject(status: int) -> None:
        media_child.check_media_response(SimpleNamespace(status_code=status, headers={"Retry-After": "12"}))

    def metadata(*_):
        nonlocal gallery_calls
        gallery_calls += 1
        if case in ("gallery_forbidden", "viewer_auth", "rate_limited"):
            reject({"gallery_forbidden": 403, "viewer_auth": 401, "rate_limited": 429}[case])
        rendition = "stale" if case == "stale_rendition" and gallery_calls == 1 else "fresh"
        return [Attachment(f"https://cdn.example.org/{rendition}.mp4", "video")]

    def fetch(_, url, *args, **kwargs):
        if url.endswith("/stale.mp4"):
            reject(403)
        return "video/mp4"

    @contextmanager
    def native(_):
        nonlocal native_calls
        native_calls += 1
        yield SimpleNamespace(extract_info=lambda *_, **__: {"id": "fixture", "availability": "public"})

    config = Config(_env_file=None)
    with (
        patch.object(media_child, "gallery_for", metadata),
        patch.object(media_child, "fetch", fetch),
        patch.object(media_child, "youtube_dl", native),
        patch.object(media_child, "convert", return_value={"kind": "video"}),
        patch.object(media_child, "download", return_value={"kind": "video"}),
    ):
        native_total = 0
        for _ in range(runs):
            gallery_calls = native_calls = 0
            started = perf_counter_ns()
            try:
                result = media_child.process(REQUEST, work, config)
                assert result["files"] == [{"kind": "video"}]
                outcome = "success"
            except Failure as failure:
                outcome = failure.code.value
            timings.append((perf_counter_ns() - started) / 1000)
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
            if case in ("gallery_forbidden", "stale_rendition"):
                attempts += 1
                recovered += outcome == "success"
                restricted_public += outcome in ("restricted", "private_content", "auth_required")
            native_total += native_calls
    return {
        "case": case,
        "runs": runs,
        "outcomes": outcomes,
        "recoverable_public_failures": attempts,
        "recovered": recovered,
        "false_access_denied": restricted_public,
        "native_extractor_calls": native_total,
        "p50_us": round(statistics.median(timings), 2),
        "p95_us": round(statistics.quantiles(timings, n=100, method="inclusive")[94], 2),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=100)
    args = parser.parse_args()
    if args.runs < 2:
        parser.error("--runs must be at least 2")
    with TemporaryDirectory() as folder:
        for name in CASES:
            print(json.dumps(measure(name, args.runs, Path(folder))), flush=True)
