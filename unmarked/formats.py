import math
import re
from dataclasses import asdict, dataclass
from typing import Any

AUDIO_OUTPUTS = ("mp3", "m4a", "original")
NATIVE_AUDIO = re.compile(r"a-[a-z0-9]{1,10}")
SAFE_PROTOCOLS = {"http", "https", "http_dash_segments", "m3u8_native", "mhtml"}
DIRECT_PROTOCOLS = {"http", "https"}


@dataclass(frozen=True, slots=True)
class Choice:
    key: str
    video: str | None
    audio: str | None
    size: int | None
    height: int | None = None
    codec: str | None = None

    def dict(self) -> dict:
        return asdict(self)


def positive(value: Any) -> float | None:
    if isinstance(value, (int, float)) and math.isfinite(value) and value > 0:
        return float(value)
    return None


def estimate(fmt: dict, duration: float | None) -> int | None:
    size = positive(fmt.get("filesize")) or positive(fmt.get("filesize_approx"))
    rate = positive(fmt.get("tbr")) or positive(fmt.get("abr"))
    if size:
        return math.ceil(size * 1.02)
    if duration and rate:
        return math.ceil(rate * duration * 125 * 1.1)
    return None


def compatible(fmt: dict) -> bool:
    protocol = fmt.get("protocol") or "https"
    return bool(
        not fmt.get("has_drm")
        and fmt.get("format_id")
        and protocol in SAFE_PROTOCOLS - {"mhtml"}
        and (fmt.get("vcodec") not in (None, "none") or fmt.get("acodec") not in (None, "none"))
    )


def is_audio_output(key: str) -> bool:
    return key in AUDIO_OUTPUTS or bool(NATIVE_AUDIO.fullmatch(key))


def audio_codec(fmt: dict) -> str:
    name = str(fmt["acodec"]).partition(".")[0].lower()
    return {"mp4a": "aac", "ec-3": "eac3", "ac-3": "ac3"}.get(name, name)


def choices(info: dict, *, include_alternatives: bool = False) -> list[Choice]:
    duration = positive(info.get("duration"))
    formats = [fmt for fmt in info.get("formats") or [info] if compatible(fmt)]
    videos = [fmt for fmt in formats if fmt.get("vcodec") not in (None, "none")]
    audio = [fmt for fmt in formats if fmt.get("acodec") not in (None, "none")]
    audio_only = [fmt for fmt in audio if fmt.get("vcodec") == "none"]

    def audio_rank(fmt: dict) -> tuple[float, bool]:
        return positive(fmt.get("abr")) or 0, str(fmt.get("acodec")).startswith("mp4a")

    audio_only.sort(key=audio_rank, reverse=True)
    results = []
    for video in videos:
        height = int(positive(video.get("height")) or 0)
        width = int(positive(video.get("width")) or height)
        resolution = min(height, width)
        partner = audio_only[0] if video not in audio and audio_only else None
        sizes = [estimate(fmt, duration) for fmt in (video, partner) if fmt is not None]
        size = sum(item or 0 for item in sizes) if all(item is not None for item in sizes) else None
        key = str(resolution) if resolution else "video"
        choice = Choice(
            key,
            str(video["format_id"]),
            str(partner["format_id"]) if partner else None,
            size,
            resolution or None,
        )
        h264 = str(video.get("vcodec")).startswith(("avc", "h264"))
        frame_rate = positive(video.get("fps")) or 0
        bitrate = positive(video.get("tbr")) or 0
        direct = (video.get("protocol") or "https") in DIRECT_PROTOCOLS
        muxed = partner is None and video in audio
        results.append(((resolution, h264, frame_rate, direct, muxed, bitrate), choice))
    results.sort(key=lambda result: result[0], reverse=True)
    resolutions: dict[str, Choice] = {}
    for _, choice in results:
        resolutions.setdefault(choice.key, choice)
    output = [choice for _, choice in results] if include_alternatives else list(resolutions.values())
    if audio:
        best = audio_only[0] if audio_only else max(audio, key=audio_rank)
        for key, bitrate in (("mp3", 192), ("m4a", 160)):
            size = math.ceil(duration * bitrate * 125 * 1.04) if duration else None
            output.append(Choice(key, str(best["format_id"]), None, size))
        best_codec = audio_codec(best)
        output.append(
            Choice(
                "original",
                str(best["format_id"]),
                None,
                estimate(best, duration) if best in audio_only else None,
                codec=best_codec,
            )
        )
        seen = {best_codec}
        for fmt in sorted(audio, key=lambda item: (item in audio_only, audio_rank(item)), reverse=True):
            codec = audio_codec(fmt)
            key = f"a-{codec}"
            if codec not in seen and NATIVE_AUDIO.fullmatch(key):
                size = estimate(fmt, duration) if fmt in audio_only else None
                output.append(Choice(key, str(fmt["format_id"]), None, size, codec=codec))
                seen.add(codec)
    return output
