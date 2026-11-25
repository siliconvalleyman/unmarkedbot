"""Measure yt-dlp native HLS with a repeatable per-fragment response delay."""

import hashlib
import json
import statistics
import subprocess
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter, sleep
from urllib.parse import urlsplit

from yt_dlp import YoutubeDL


class Handler(SimpleHTTPRequestHandler):
    def do_GET(self):
        if urlsplit(self.path).path.endswith(".ts"):
            sleep(0.04)
        return super().do_GET()

    def log_message(self, *_):
        pass


def main():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=320x180:rate=25:duration=12",
                "-c:v",
                "libx264",
                "-threads",
                "2",
                "-g",
                "25",
                "-sc_threshold",
                "0",
                "-f",
                "hls",
                "-hls_list_size",
                "0",
                "-hls_time",
                "1",
                str(root / "sample.m3u8"),
            ],
            check=True,
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=directory))
        threading = Thread(target=server.serve_forever, daemon=True)
        threading.start()
        results = []
        checksums = set()
        try:
            for fragments in (1, 3, 6):
                samples = []
                for index in range(5):
                    output = root / f"result-{fragments}-{index}.ts"
                    with YoutubeDL(
                        {
                            "quiet": True,
                            "noprogress": True,
                            "proxy": "",
                            "ffmpeg_location": str(root / "no-external-downloader"),
                            "concurrent_fragment_downloads": fragments,
                            "skip_unavailable_fragments": False,
                            "hls_use_mpegts": True,
                        }
                    ) as ydl:
                        start = perf_counter()
                        ok, _ = ydl.dl(
                            str(output),
                            {
                                "url": f"http://127.0.0.1:{server.server_port}/sample.m3u8",
                                "protocol": "m3u8_native",
                                "ext": "mp4",
                                "id": "fixture",
                            },
                        )
                        samples.append(perf_counter() - start)
                        assert ok and output.is_file()
                    checksums.add(hashlib.sha256(output.read_bytes()).hexdigest())
                median = statistics.median(samples)
                results.append(
                    {
                        "fragments": fragments,
                        "median_ms": round(median * 1000, 2),
                        "megabytes_per_second": round(output.stat().st_size / 1_000_000 / median, 3),
                    }
                )
            assert len(checksums) == 1, "Concurrent fragments changed the media payload"
            print(json.dumps({"files_identical": True, "results": results}))
        finally:
            server.shutdown()
            server.server_close()
            threading.join()


if __name__ == "__main__":
    main()
