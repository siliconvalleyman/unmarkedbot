"""Repeatable platform routing, disk and subprocess timings with controlled provider I/O."""

import argparse
import asyncio
import json
import shutil
import socket
import subprocess
import sys
from collections import defaultdict
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter, sleep
from unittest.mock import patch
from urllib.parse import urlsplit

import requests

from unmarked import egress, media_child, transcode
from unmarked.config import Config
from unmarked.gallery import Attachment

PLATFORMS = {
    "instagram": "https://www.instagram.com/p/fixture/",
    "tiktok": "https://www.tiktok.com/@fixture/video/1234567",
    "youtube": "https://www.youtube.com/watch?v=GJVwbyAY4Sk",
    "facebook": "https://www.facebook.com/watch/?v=1234567",
    "pinterest": "https://www.pinterest.com/pin/1234567/",
}


def report(name, samples, **facts):
    def quantiles(values):
        ordered = sorted(values)
        return {f"p{p}_ms": round(ordered[(len(ordered) - 1) * p // 100] * 1000, 2) for p in (50, 95, 99)}

    print(
        json.dumps(
            {"case": name, **facts, **{stage: quantiles(values) for stage, values in samples.items()}}
        ),
        flush=True,
    )


def session(*_):
    result = requests.Session()
    result.trust_env = False
    return result


def platform_cases(root, runs):
    class QuietHandler(SimpleHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

    fixture = root / "fixture.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=30:duration=4",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=4",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(fixture),
        ],
        check=True,
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(root)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}/{fixture.name}"
    execute = transcode.execute
    open_file = Path.open

    class Extractor:
        def __init__(self, params):
            self.params = params
            self.http = session()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.http.close()

        def extract_info(self, url, download):
            counters["metadata_calls"] += 1
            sleep(0.025)
            return {
                "id": "fixture",
                "extractor": "fixture",
                "duration": 4,
                "title": "Fixture",
                "availability": "public",
                "formats": [
                    {
                        "format_id": "f1",
                        "url": endpoint,
                        "protocol": "http",
                        "width": 640,
                        "height": 360,
                        "vcodec": "h264",
                        "acodec": "mp4a",
                        "filesize": fixture.stat().st_size,
                    }
                ],
            }

        def dl(self, target, info):
            with (
                self.http.get(info["url"], stream=True, timeout=3) as response,
                Path(target).open("wb") as output,
            ):
                response.raise_for_status()
                shutil.copyfileobj(response.raw, output)
            return True, True

    def gallery(*_):
        counters["metadata_calls"] += 1
        sleep(0.025)
        return [Attachment(endpoint, "video")]

    def timed_execute(arguments):
        counters[arguments[0]] += 1
        start = perf_counter()
        try:
            return execute(arguments)
        finally:
            timings[arguments[0]] += perf_counter() - start

    class TimedFile:
        def __init__(self, file):
            self.file = file

        def __enter__(self):
            return self

        def write(self, data):
            start = perf_counter()
            try:
                return self.file.write(data)
            finally:
                timings["disk_write"] += perf_counter() - start

        def __exit__(self, *_):
            self.file.close()

    def timed_open(path, mode="r", *args, **kwargs):
        opened = open_file(path, mode, *args, **kwargs)
        return TimedFile(opened) if mode == "wb" and path.name.startswith(("source", "stream")) else opened

    try:
        factory = "youtube_dl" if hasattr(media_child, "youtube_dl") else "YoutubeDL"
        with (
            patch.object(media_child, factory, Extractor),
            patch.object(media_child, "gallery_items", gallery),
            patch.object(media_child, "anonymous_http", session),
            patch.object(transcode, "execute", timed_execute),
            patch.object(media_child, "http_parts", lambda url: (urlsplit(url), "127.0.0.1")),
            patch.object(Path, "open", timed_open),
        ):
            for name, url in PLATFORMS.items():
                observations = defaultdict(list)
                counters = defaultdict(int)
                for _ in range(runs):
                    timings = defaultdict(float)
                    token = media_child.TIMINGS.set(timings)
                    try:
                        request = {"url": url, "output": "auto", "limit": 50_000_000, "budget": 128_000_000}
                        config = Config(_env_file=None)
                        with TemporaryDirectory(dir=root) as path:
                            clock = perf_counter()
                            if name == "youtube":
                                inspection = media_child.process(
                                    {**request, "output": "inspect"}, Path(path), config
                                )
                                request.update(output="360", snapshot=inspection.get("_snapshot"))
                            result = media_child.process(request, Path(path), config)
                            observations["total"].append(perf_counter() - clock)
                            assert result["files"][0]["kind"] == "video"
                    finally:
                        media_child.TIMINGS.reset(token)
                    for stage in ("metadata", "download", "processing", "ffmpeg", "ffprobe", "disk_write"):
                        observations[stage].append(timings[stage])
                report(name, observations, runs=runs, process_counts=dict(counters))
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


async def network_cases(runs):
    calls = 0

    async def resolve(host, port):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.03)
        result = [(socket.AF_INET, "1.1.1.1")]
        return [(socket.AF_INET6, "2606:4700:4700::1111"), *result] if host == "fallback.example" else result

    class Writer:
        def close(self):
            pass

    async def connect(address, port, *, family):
        await asyncio.sleep(5 if family == socket.AF_INET6 else 0.005)
        return None, Writer()

    samples, wanted = [], []
    with patch.object(egress, "resolve_public", resolve), patch.object(asyncio, "open_connection", connect):
        for _ in range(runs):
            start = perf_counter()
            await egress.connect_public("positive.example", 443)
            samples.append(perf_counter() - start)
        report("same_host_dns_tcp", {"cold": samples[:1], "warm": samples[1:]}, dns_calls=calls)
        start = perf_counter()
        await egress.connect_public("fallback.example", 443)
        wanted.append(perf_counter() - start)
    report("unreachable_first_address", {"connect": wanted}, runs=1)


def main(runs):
    cold_start = []
    for _ in range(5):
        start = perf_counter()
        subprocess.run([sys.executable, "-c", "import unmarked.media_child"], check=True)
        cold_start.append(perf_counter() - start)
    report("media_child_import", {"spawn_and_import": cold_start}, runs=len(cold_start))
    with TemporaryDirectory() as directory:
        platform_cases(Path(directory), runs)
    asyncio.run(network_cases(runs))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=12)
    main(parser.parse_args().runs)
