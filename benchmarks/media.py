"""Time the lossless MP4 and thumbnail path using a locally generated fixture."""

import json
import statistics
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from unmarked import transcode


def main():
    with TemporaryDirectory() as directory:
        folder = Path(directory)
        fixture = folder / "fixture.mp4"
        output = folder / "output.mp4"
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
                "testsrc2=size=1280x720:rate=30:duration=5",
                "-f",
                "lavfi",
                "-i",
                "sine=duration=5",
                "-pix_fmt",
                "yuv420p",
                "-c:v",
                "libx264",
                "-threads",
                "2",
                "-c:a",
                "aac",
                str(fixture),
            ],
            check=True,
        )
        calls: list[str] = []
        execute = transcode.execute

        def count(args):
            calls.append(args[0])
            return execute(args)

        transcode.execute = count
        samples = []
        result = {}
        for index in range(12):
            start = perf_counter()
            result = transcode.video_file(fixture, None, output, 25_000_000, True)
            assert transcode.thumbnail(output, folder, index)
            samples.append(perf_counter() - start)
        assert result == {"width": 1280, "height": 720, "duration": 5, "has_audio": True}
        print(
            json.dumps(
                {
                    "runs": len(samples),
                    "median_ms": round(statistics.median(samples) * 1000, 2),
                    "ffprobe_processes": calls.count("ffprobe"),
                    "ffmpeg_processes": calls.count("ffmpeg"),
                    "mp4_bytes": output.stat().st_size,
                    "streams": result,
                }
            )
        )


if __name__ == "__main__":
    main()
