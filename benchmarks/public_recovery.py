"""Probe a running isolated processor with anonymized, openly licensed fixtures."""

import argparse
import asyncio
import json
from contextlib import suppress
from time import perf_counter
from uuid import uuid4

from aiohttp import ClientError, ClientSession, ClientTimeout

FIXTURES = (
    ("mdn-cc0", "https://interactive-examples.mdn.mozilla.net/media/cc0-videos/flower.mp4", "auto"),
    ("blender-youtube", "https://www.youtube.com/watch?v=YE7VzlLtp-4", "inspect"),
    ("blender-vimeo", "https://vimeo.com/1084537", "inspect"),
    ("nasa-messier-2", "https://www.instagram.com/p/Bv4z-61lpON/", "auto"),
)


async def run(endpoint: str, follow: bool, only: str | None) -> None:
    async with ClientSession(timeout=ClientTimeout(total=120)) as http:
        for case, source, initial in FIXTURES:
            if only is not None and case != only:
                continue
            mode = initial
            for step in range(2 if follow and initial == "inspect" else 1):
                url = f"{endpoint.rstrip('/')}/attempt/{uuid4().hex}"
                clock = perf_counter()
                try:
                    async with http.post(
                        url, json={"url": source, "output": mode, "limit": 50_000_000}
                    ) as response:
                        response.raise_for_status()
                        result = await response.json()
                    files = result.get("files", [])
                    record = {
                        "case": case,
                        "output": mode,
                        "seconds": round(perf_counter() - clock, 3),
                        "error": result.get("error"),
                        "stage": result.get("stage"),
                        "http_status": result.get("http_status"),
                        "engines": result.get("engines", []),
                        "fallbacks": result.get("fallbacks", []),
                        "timings": result.get("timings", {}),
                        "files": [
                            {key: item.get(key) for key in ("kind", "size", "width", "height")}
                            for item in files
                        ],
                        "choices": [item["key"] for item in result.get("choices", [])],
                    }
                    print(json.dumps(record), flush=True)
                    if step == 0 and mode == "inspect" and not result.get("error"):
                        mode = next(
                            (
                                quality
                                for quality in ("360", "480", "720", "video")
                                if quality in record["choices"]
                            ),
                            "",
                        )
                        if mode:
                            continue
                    break
                except (ClientError, TimeoutError) as exc:
                    print(
                        json.dumps(
                            {
                                "case": case,
                                "output": mode,
                                "error": type(exc).__name__,
                                "seconds": round(perf_counter() - clock, 3),
                            }
                        ),
                        flush=True,
                    )
                    break
                finally:
                    with suppress(ClientError, TimeoutError):
                        async with http.delete(url, timeout=ClientTimeout(total=6)):
                            pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("endpoint", help="URL of an isolated local processor")
    parser.add_argument(
        "--follow", action="store_true", help="Download one available rendition after inspection"
    )
    parser.add_argument("--case", choices=[case for case, _, _ in FIXTURES], help="Run only one fixture")
    args = parser.parse_args()
    asyncio.run(run(args.endpoint, args.follow, args.case))
