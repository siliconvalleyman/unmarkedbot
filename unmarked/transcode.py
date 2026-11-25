import json
import os
import shutil
import subprocess
import warnings
from pathlib import Path

from unmarked.errors import Code, Failure
from unmarked.timing import phase

LOCAL_PROTOCOLS = "file"
LOCAL_FORMATS = "mov,matroska,webm,mp3,aac,ogg,wav,flac,mpegts,avi,mpeg,asf,flv"
THREADS = str(max(1, min(4, int(os.getenv("UNMARKED_FFMPEG_THREADS", "2")))))
TOOL_TIMEOUT = int(os.getenv("UNMARKED_MEDIA_TOOL_TIMEOUT", "150"))
FFMPEG = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-filter_threads", THREADS]


def execute(args: list[str]) -> bytes:
    try:
        timeout = min(20, TOOL_TIMEOUT) if args[0] == "ffprobe" else TOOL_TIMEOUT
        with phase(f"{args[0]}_subprocess"):
            return subprocess.run(
                args, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout
            ).stdout
    except subprocess.TimeoutExpired as exc:
        raise Failure(Code.TIMEOUT) from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        raise Failure(Code.PROCESS) from exc


def probe(path: Path) -> dict:
    data = execute(
        [
            "ffprobe",
            "-v",
            "error",
            "-protocol_whitelist",
            LOCAL_PROTOCOLS,
            "-format_whitelist",
            LOCAL_FORMATS,
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(path),
        ]
    )
    return json.loads(data)


def image_file(source: Path, output: Path, maximum: int = 2560, budget: int = 9_000_000) -> dict:
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = 40_000_000
    try:
        with warnings.catch_warnings(), Image.open(source) as original:
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            if (
                original.format == "JPEG"
                and original.mode == "RGB"
                and not original.getexif()
                and max(original.size) <= maximum
                and source.stat().st_size <= budget
            ):
                original.verify()
                shutil.copyfile(source, output)
                return {"width": original.width, "height": original.height}
            photo = ImageOps.exif_transpose(original).convert("RGB")
            photo.thumbnail((maximum, maximum))
            for quality in (92, 83, 72, 60):
                photo.save(output, "JPEG", quality=quality, optimize=True)
                if output.stat().st_size <= budget:
                    return {"width": photo.width, "height": photo.height}
    except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise Failure(Code.PROCESS) from exc
    raise Failure(Code.SIZE)


def deliver_image(source: Path, work: Path, index: int, limit: int) -> tuple[str, Path, dict]:
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = 40_000_000
    formats = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "GIF": "gif", "AVIF": "avif", "BMP": "bmp"}
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(source) as original:
                ext = formats.get(original.format or "")
                width, height = original.size
                size = source.stat().st_size
                animated = getattr(original, "is_animated", False)
                photo = (
                    ext in ("jpg", "png")
                    and original.mode in ("RGB", "RGBA", "L")
                    and not animated
                    and not original.info.get("exif")
                    and width + height <= 10_000
                    and max(width, height) <= 20 * min(width, height)
                    and size <= min(limit, 10_000_000)
                )
                original.verify()
        if (
            ext
            and size <= limit
            and (
                photo
                or animated
                or width + height > 10_000
                or max(width, height) > 20 * min(width, height)
                or size > 10_000_000
            )
        ):
            output = work / f"media-{index}.{ext}"
            with phase("disk_move"):
                source.replace(output)
            return "photo" if photo else "document", output, {"width": width, "height": height}
        if animated:
            raise Failure(Code.SIZE)
    except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise Failure(Code.PROCESS) from exc
    output = work / f"media-{index}.jpg"
    details = image_file(source, output, maximum=5000, budget=min(limit, 10_000_000))
    return "photo", output, details


def audio_file(source: Path, output: Path, kind: str, limit: int) -> None:
    details = probe(source)
    streams = details["streams"]
    audio = next((item for item in streams if item["codec_type"] == "audio"), None)
    if audio is None:
        raise Failure(Code.FORMAT)
    input_codec, encoder, standard_rate = ("aac", "aac", 160) if kind == "m4a" else ("mp3", "libmp3lame", 192)
    common = [
        *FFMPEG,
        "-protocol_whitelist",
        LOCAL_PROTOCOLS,
        "-format_whitelist",
        LOCAL_FORMATS,
        "-i",
        str(source),
        "-map",
        "0:a:0",
        "-map_metadata",
        "-1",
    ]
    if kind == "original":
        execute([*common, "-c:a", "copy", str(output)])
        return
    if audio["codec_name"] == input_codec:
        execute([*common, "-c:a", "copy", str(output)])
        if output.stat().st_size <= limit:
            return
    duration = float(details.get("format", {}).get("duration") or 0)
    bitrate = min(standard_rate, int(limit * 8 * 0.95 / duration / 1000)) if duration else standard_rate
    if bitrate < 48:
        raise Failure(Code.SIZE)
    execute([*common, "-c:a", encoder, "-b:a", f"{bitrate}k", str(output)])


def faststart_mp4(source: Path, length: int) -> bool:
    position = 0
    movie = data = False
    with source.open("rb") as file:
        for _ in range(64):
            if position == length:
                return movie and data
            file.seek(position)
            header = file.read(8)
            kind = header[4:]
            if len(header) != 8 or (position == 0 and kind != b"ftyp"):
                return False
            size = int.from_bytes(header[:4], "big")
            minimum = 8
            if size == 1:
                size = int.from_bytes(file.read(8), "big")
                minimum = 16
            elif size == 0:
                size = length - position
            if not minimum <= size <= length - position:
                return False
            if kind == b"moov":
                if data or movie:
                    return False
                movie = True
            elif kind == b"mdat":
                if not movie:
                    return False
                data = True
            elif kind not in (b"ftyp", b"free", b"skip", b"wide"):
                return False
            position += size
    return False


def video_details(video: dict, duration: float, track: dict | None) -> dict:
    rotation = next(
        (entry.get("rotation", 0) for entry in video.get("side_data_list", []) if "rotation" in entry), 0
    )
    width, height = video.get("width", 0), video.get("height", 0)
    if rotation % 180:
        width, height = height, width
    return {"width": width, "height": height, "duration": int(duration), "has_audio": track is not None}


def video_file(
    source: Path,
    audio: Path | None,
    output: Path,
    limit: int,
    optimize: bool,
    *,
    consume_source: bool = False,
) -> dict:
    details = probe(source)
    streams = details.get("streams", [])
    video = next((item for item in streams if item["codec_type"] == "video"), None)
    if video is None:
        raise Failure(Code.FORMAT)
    audio_streams = probe(audio)["streams"] if audio else streams
    track = next((item for item in audio_streams if item["codec_type"] == "audio"), None)
    paths = ["-protocol_whitelist", LOCAL_PROTOCOLS, "-format_whitelist", LOCAL_FORMATS, "-i", str(source)]
    if audio:
        paths += [
            "-protocol_whitelist",
            LOCAL_PROTOCOLS,
            "-format_whitelist",
            LOCAL_FORMATS,
            "-i",
            str(audio),
        ]
    mapping = ["-map", "0:v:0", "-map", "1:a:0?" if audio else "0:a:0?"]
    duration = float(details.get("format", {}).get("duration") or 0)
    can_copy = video["codec_name"] == "h264" and video.get("pix_fmt") in ("yuv420p", "yuvj420p")
    tags = details.get("format", {}).get("tags", {})
    if (
        consume_source
        and not audio
        and can_copy
        and len(streams) == (2 if track else 1)
        and (not track or track["codec_name"] == "aac")
        and tags.keys() <= {"major_brand", "minor_version", "compatible_brands", "encoder"}
        and (video.get("width") or 0) > 0
        and (video.get("height") or 0) > 0
        and (length := source.stat().st_size) <= limit
        and faststart_mp4(source, length)
    ):
        with phase("disk_move"):
            source.replace(output)
        return video_details(video, duration, track)
    video_codec = ["-c:v", "copy"] if can_copy else h264()
    audio_codec = (
        ["-c:a", "copy"] if track and track["codec_name"] == "aac" else ["-c:a", "aac", "-b:a", "128k"]
    )
    fit = optimize and duration > 0
    available_rate = int(limit * 8 * 0.93 / duration) if fit else 0
    if not can_copy and fit:
        audio_rate = 0
        if track:
            audio_rate = 128_000
            if track["codec_name"] == "aac":
                audio_rate = max(audio_rate, int(track.get("bit_rate") or audio_rate))
                if audio and not track.get("bit_rate"):
                    audio_rate = max(audio_rate, int(audio.stat().st_size * 8 / duration))
        video_rate = available_rate - audio_rate
        if video_rate > 90_000:
            # Keep quality-based encoding while preventing a full oversized first pass.
            video_codec.extend(["-maxrate", str(video_rate), "-bufsize", str(video_rate)])
    common = [*FFMPEG, *paths, *mapping, "-map_metadata", "-1", "-movflags", "+faststart"]
    with phase("merge" if audio else "processing"):
        execute([*common, *video_codec, *audio_codec, str(output)])
    encoded = not can_copy
    if output.stat().st_size > limit and fit:
        video_rate = available_rate - (100_000 if track else 0)
        if video_rate > 90_000:
            encoded = True
            execute(
                [
                    *common,
                    *h264(quality=False),
                    "-b:v",
                    str(video_rate),
                    "-maxrate",
                    str(video_rate),
                    "-bufsize",
                    str(video_rate),
                    "-c:a",
                    "aac",
                    "-b:a",
                    "96k",
                    str(output),
                ]
            )
    if output.stat().st_size > limit:
        raise Failure(Code.SIZE)
    if encoded:
        video = next(item for item in probe(output)["streams"] if item["codec_type"] == "video")
    return video_details(video, duration, track)


def h264(quality: bool = True) -> list[str]:
    return [
        "-c:v",
        "libx264",
        "-threads",
        THREADS,
        "-preset",
        "veryfast",
        *(["-crf", "20"] if quality else []),
        "-pix_fmt",
        "yuv420p",
        "-vf",
        "pad=ceil(iw/2)*2:ceil(ih/2)*2",
    ]


def thumbnail(source: Path, folder: Path, index: int) -> str | None:
    raw = folder / f"frame-{index}.jpg"
    output = folder / f"thumb-{index}.jpg"
    try:
        execute(
            [
                *FFMPEG,
                "-protocol_whitelist",
                LOCAL_PROTOCOLS,
                "-format_whitelist",
                LOCAL_FORMATS,
                "-i",
                str(source),
                "-frames:v",
                "1",
                "-vf",
                "scale=320:320:force_original_aspect_ratio=decrease",
                str(output),
            ]
        )
        if output.stat().st_size > 190_000:
            output.replace(raw)
            image_file(raw, output, 320, 190_000)
        return output.name
    except Failure:
        return None
    finally:
        raw.unlink(missing_ok=True)
