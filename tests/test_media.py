import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from unmarked.errors import Failure
from unmarked.telegram_io import SpoolInput
from unmarked.transcode import audio_file, image_file, probe, thumbnail, video_file


def test_photo_dimensions_and_spool_validation(tmp_path):
    source = tmp_path / "original.png"
    Image.new("RGBA", (600, 200), "violet").save(source)
    output = tmp_path / "media-0.jpg"
    assert image_file(source, output, maximum=300) == {"width": 300, "height": 100}
    assert output.read_bytes()[:2] == b"\xff\xd8"
    with pytest.raises(Failure):
        SpoolInput(tmp_path, "../.env", 1000)
    with SpoolInput(tmp_path, output.name, 100_000).open_checked() as stream:
        assert stream.read(2) == b"\xff\xd8"


def run_ffmpeg(*args: str | Path):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True, capture_output=True)


@pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg and FFprobe required"
)
def test_real_transcoding_merge_audio_and_thumbnail(tmp_path):
    raw = tmp_path / "original.webm"
    wave = tmp_path / "sound.wav"
    run_ffmpeg("-f", "lavfi", "-i", "color=s=320x180:r=10:d=1", "-c:v", "libvpx", raw)
    run_ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=1", wave)
    out = tmp_path / "media-0.mp4"
    details = video_file(raw, wave, out, 1_000_000, False)
    assert details["width"] == 320 and details["height"] == 180 and details["has_audio"]
    assert {stream["codec_name"] for stream in probe(out)["streams"]} == {"h264", "aac"}
    assert out.read_bytes().find(b"moov") < out.read_bytes().find(b"mdat")
    assert thumbnail(out, tmp_path, 0) == "thumb-0.jpg"
    for kind, codec in {"mp3": "mp3", "m4a": "aac"}.items():
        audio = tmp_path / f"media-1.{kind}"
        audio_file(out, audio, kind, 1_000_000)
        assert probe(audio)["streams"][0]["codec_name"] == codec


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg required")
def test_stream_copy_does_not_probe_the_output(tmp_path, monkeypatch):
    from unmarked import transcode

    source = tmp_path / "original.mp4"
    run_ffmpeg("-f", "lavfi", "-i", "color=s=320x180:r=10:d=1", "-c:v", "libx264", source)
    original_probe = transcode.probe
    seen = []

    def check(path):
        seen.append(path)
        return original_probe(path)

    monkeypatch.setattr(transcode, "probe", check)
    output = tmp_path / "media-0.mp4"
    details = transcode.video_file(source, None, output, 500_000, True)
    assert seen == [source]
    assert details == {"width": 320, "height": 180, "duration": 1, "has_audio": False}
    assert original_probe(output)["streams"][0]["codec_name"] == "h264"


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg required")
def test_already_streamable_mp4_is_moved_without_ffmpeg(tmp_path, monkeypatch):
    from unmarked import transcode

    source = tmp_path / "source"
    run_ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "color=s=320x180:r=10:d=1",
        "-c:v",
        "libx264",
        "-movflags",
        "+faststart",
        "-f",
        "mp4",
        source,
    )
    contents = source.read_bytes()
    output = tmp_path / "media-0.mp4"
    execute = transcode.execute

    def probe_only(arguments):
        assert arguments[0] == "ffprobe"
        return execute(arguments)

    monkeypatch.setattr(transcode, "execute", probe_only)
    assert video_file(source, None, output, 500_000, True, consume_source=True)["width"] == 320
    assert not source.exists() and output.read_bytes() == contents
