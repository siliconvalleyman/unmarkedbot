"""Measure the number of encoding passes needed to fit a synthetic VP9 video."""

import json
import statistics
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from unmarked import transcode


def main():
    limit = 230_000
    with TemporaryDirectory() as directory:
        root = Path(directory)
        source = root / "source.webm"
        output = root / "output.mp4"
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
                "testsrc2=size=480x270:rate=30:duration=8",
                "-c:v",
                "libvpx-vp9",
                "-b:v",
                "0",
                "-crf",
                "24",
                "-deadline",
                "realtime",
                "-cpu-used",
                "6",
                "-threads",
                "2",
                str(source),
            ],
            check=True,
        )
        original = transcode.execute
        passes = 0

        def count(arguments):
            nonlocal passes
            passes += int("libx264" in arguments)
            return original(arguments)

        transcode.execute = count
        times = []
        for _ in range(5):
            started = perf_counter()
            details = transcode.video_file(source, None, output, limit, True)
            times.append(perf_counter() - started)
            assert 0 < output.stat().st_size <= limit
            assert details["width"] == 480 and details["height"] == 270
        print(
            json.dumps(
                {
                    "runs": len(times),
                    "encoding_passes": passes,
                    "median_ms": round(statistics.median(times) * 1000, 2),
                    "size": output.stat().st_size,
                    "limit": limit,
                }
            )
        )


if __name__ == "__main__":
    main()
