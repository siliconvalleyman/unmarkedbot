"""Compare native HTTP, yt-dlp and optional aria2 on the same public MP4."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import requests
from yt_dlp import YoutubeDL

from benchmarks.telegram_transport import SOURCE


def native_http(session, path):
    started = perf_counter()
    with session.get(SOURCE, stream=True, timeout=(10, 30)) as response, path.open("wb") as target:
        response.raise_for_status()
        first = None
        for chunk in response.iter_content(262_144):
            if first is None:
                first = perf_counter() - started
            target.write(chunk)
    return {"first_chunk_seconds": first}


def ytdlp(path):
    with YoutubeDL({"quiet": True, "noprogress": True, "outtmpl": str(path), "noplaylist": True}) as client:
        client.extract_info(SOURCE, download=True)
    return {}


def aria(ariac, path):
    subprocess.run(
        [
            ariac,
            "--no-conf=true",
            "--console-log-level=error",
            "--summary-interval=0",
            "--split=1",
            "--max-connection-per-server=1",
            "--allow-overwrite=false",
            "--dir",
            str(path.parent),
            "--out",
            path.name,
            SOURCE,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=60,
    )
    return {}


def main(runs, aria2):
    with requests.Session() as session, TemporaryDirectory() as folder:
        methods = [
            ("native-http", lambda path: native_http(session, path)),
            ("yt-dlp", ytdlp),
        ]
        if aria2:
            methods.append(("aria2", lambda path: aria(aria2, path)))
        expected = None
        for run in range(runs):
            for name, download in methods[run % len(methods) :] + methods[: run % len(methods)]:
                path = Path(folder) / f"{run}-{name}.mp4"
                started = perf_counter()
                extra = download(path)
                elapsed = perf_counter() - started
                digest = hashlib.sha256(path.read_bytes()).digest()
                if expected is None:
                    expected = digest
                if digest != expected:
                    raise RuntimeError("The downloaders returned different payloads.")
                size = path.stat().st_size
                print(
                    json.dumps(
                        {
                            "method": name,
                            "bytes": size,
                            "seconds": elapsed,
                            "mb_per_second": size / elapsed / 1e6,
                            **extra,
                        }
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, choices=range(1, 6), default=3)
    parser.add_argument("--aria2")
    args = parser.parse_args()
    main(args.runs, args.aria2)
