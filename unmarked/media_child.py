import contextlib
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests

from unmarked.config import Config
from unmarked.errors import Code, Failure, extract_failure, provider_rate
from unmarked.formats import Choice, choices, compatible, is_audio_output, positive
from unmarked.gallery import (
    Attachment,
    anonymous_http,
    attachment,
    gallery_items,
    resolve_link,
    threads_items,
)
from unmarked.progress import TransferProgress
from unmarked.timing import TIMINGS as TIMINGS
from unmarked.timing import phase
from unmarked.transcode import audio_file, deliver_image, thumbnail, video_file
from unmarked.urls import ADAPTERS, Link, Mode, digest, http_parts, normalize

BANDWIDTH: ContextVar[int] = ContextVar("bandwidth", default=0)
FALLBACK_ERRORS = (Code.FORMAT, Code.UNAVAILABLE, Code.SIZE, Code.PROCESS)
DIRECT_GALLERIES = {"instagram", "tiktok", "facebook", "pinterest"}


class ExpiredRendition(Failure):
    def __init__(self):
        super().__init__(Code.UNAVAILABLE)


def youtube_dl(params):
    from yt_dlp import YoutubeDL

    return YoutubeDL(params)


class Quiet:
    last_error: str = ""

    def debug(self, message):
        pass

    def warning(self, message):
        pass

    def error(self, message):
        self.last_error = str(message)


@phase("download")
def fetch(session, url: str, target: Path, ceiling: int, *, progress: Path | None = None) -> str:
    count = 0
    validator = None
    original_total = 0
    for retry in range(2):
        try:
            with media_response(session, url, count if retry else 0, validator) as response:
                http_parts(response.url)
                length = response.headers.get("content-length", "")
                identity = response.headers.get("Content-Encoding", "identity").lower() == "identity"
                total = int(length) if identity and length.isdecimal() else 0
                etag = response.headers.get("ETag")
                if response.status_code == 206:
                    match = re.fullmatch(
                        r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", "")
                    )
                    if (
                        not retry
                        or not match
                        or int(match[1]) != count
                        or int(match[2]) + 1 != original_total
                        or int(match[3]) != original_total
                        or etag != validator
                        or not identity
                    ):
                        raise Failure(Code.NETWORK)
                    total = original_total
                else:
                    count = 0
                    original_total = total
                    validator = (
                        etag
                        if identity
                        and total
                        and etag
                        and not etag.startswith("W/")
                        and response.headers.get("Accept-Ranges", "").lower() == "bytes"
                        else None
                    )
                if total > ceiling:
                    raise Failure(Code.SIZE)
                with target.open("ab" if count else "wb") as output:
                    confirmed = count
                    rate = BANDWIDTH.get()
                    started = updated = time.monotonic()
                    sampled_bytes = count
                    for chunk in response.iter_content(262144):
                        if count + len(chunk) > ceiling:
                            raise Failure(Code.SIZE)
                        with phase("disk_write_io"):
                            output.write(chunk)
                        count += len(chunk)
                        current = time.monotonic()
                        if rate and (pause := (count - confirmed) / rate - (current - started)) > 0:
                            time.sleep(pause)
                            current = time.monotonic()
                        if progress and current - updated >= 1:
                            speed = int((count - sampled_bytes) / (current - updated)) or None
                            value = min(100, count * 100 // total) if total else None
                            write_progress(progress, TransferProgress(value, speed))
                            updated, sampled_bytes = current, count
                if not count or (total and count != total):
                    raise requests.exceptions.ChunkedEncodingError()
                if (timings := TIMINGS.get()) is not None:
                    timings["http_payload_bytes"] = timings.get("http_payload_bytes", 0) + count
                return response.headers.get("Content-Type", "").partition(";")[0].lower()
        except (
            requests.exceptions.ConnectionError,
            requests.exceptions.ChunkedEncodingError,
            requests.Timeout,
        ):
            if retry or not (validator and 0 < count < original_total):
                raise
    raise Failure(Code.NETWORK)


@contextmanager
def media_response(session, url: str, offset: int, validator: str | None):
    headers = {"Accept-Encoding": "identity"}
    if offset and validator:
        headers.update({"Range": f"bytes={offset}-", "If-Range": validator})
    for _ in range(8):
        parts, _ = http_parts(url)
        with phase("download_headers"):
            incoming = session.get(url, stream=True, timeout=(6, 14), allow_redirects=False, headers=headers)
        with incoming as response:
            location = response.headers.get("Location")
            if response.status_code in (301, 302, 303, 307, 308) and location:
                url = urljoin(url, location)
                target, _ = http_parts(url)
                if parts.scheme == "https" and target.scheme != "https":
                    raise Failure(Code.RESTRICTED)
                continue
            check_media_response(response)
            yield response
            return
    raise Failure(Code.UNAVAILABLE)


def check_media_response(response):
    if response.status_code == 429:
        raise provider_rate(response.headers.get("Retry-After", ""))
    if response.status_code in (401, 403):
        raise Failure(Code.RESTRICTED)
    if response.status_code >= 500:
        raise Failure(Code.NETWORK)
    if response.status_code == 410:
        raise ExpiredRendition()
    if response.status_code not in (200, 206) or response.headers.get("Content-Type", "").lower().startswith(
        "text/html"
    ):
        raise Failure(Code.UNAVAILABLE)


def write_progress(path: Path, value: TransferProgress) -> None:
    # Ignore a failed status write while the media transfer continues.
    with contextlib.suppress(OSError):
        pending = path.with_suffix(".tmp")
        pending.write_text(value.encode(), encoding="ascii")
        pending.replace(path)


def gallery_for(link: Link, session, config: Config) -> list[Attachment]:
    with phase("metadata"):
        if link.platform == "threads":
            return threads_items(link, session, config.max_attachments)
        return gallery_items(link, config.proxy_url, config.max_attachments)


def gallery_files(items: list[Attachment], session, work: Path, limit: int, budget: int) -> list[dict]:
    results = []
    try:
        for index, item in enumerate(items):
            remaining = budget - sum(path.stat().st_size for path in work.iterdir())
            if remaining <= 0:
                raise Failure(Code.DISK)
            ceiling = remaining if item.kind == "video" else min(limit, remaining)
            raw = work / f"source-{index}"
            try:
                mime = fetch(session, item.url, raw, ceiling, progress=work / "progress")
                kind = auto_kind(item.kind, mime, item.url)
                results.append(convert(raw, None, kind, work, index, limit, len(items) == 1))
            finally:
                raw.unlink(missing_ok=True)
    except ExpiredRendition:
        for result in results:
            for name in (result["path"], result.get("thumbnail")):
                if name:
                    (work / name).unlink(missing_ok=True)
        raise
    return results


def auto_kind(hint: str, mime: str, url: str) -> str:
    kind = {"audio": "audio", "image": "photo", "video": "video"}.get(mime.partition("/")[0], hint)
    if kind == "audio":
        return "mp3" if mime == "audio/mpeg" or urlsplit(url).path.lower().endswith(".mp3") else "m4a"
    return kind


def process(request: dict, work: Path, config: Config) -> dict:
    source = normalize(request["url"], config.extra_hosts)
    mode, limit = request["output"], request["limit"]
    budget = request["budget"]
    with anonymous_http(config.proxy_url) as session:
        with phase("resolve_link"):
            link = resolve_link(source, session, config.extra_hosts)
        if mode == "inspect" and link.mode != Mode.FORMATS:
            raise Failure(Code.FORMAT)
        media_id = digest(link.platform, link.url)
        adapter = next((a for a in ADAPTERS if a.name == link.platform), None)
        if link.platform in ("generic", "direct"):
            direct = attachment(link.url)
            direct_kind = direct.kind if direct else None
            if direct_kind and mode in ("auto", "mp3", "m4a"):
                if direct_kind == "photo" and mode != "auto":
                    raise Failure(Code.FORMAT)
                kind = direct_kind if mode == "auto" else mode
                raw = work / "source"
                detected = fetch(
                    session,
                    link.url,
                    raw,
                    budget,
                    progress=work / "progress",
                )
                if mode == "auto":
                    kind = auto_kind(kind, detected, link.url)
                return {"media_id": media_id, "files": [convert(raw, None, kind, work, 0, limit, True)]}
        gallery = []
        native_tiktok = link.platform == "tiktok" and "/video/" in urlsplit(link.url).path and mode == "auto"
        if not native_tiktok and mode in ("auto", "mp3") and adapter and adapter.gallery:
            gallery = gallery_for(link, session, config)
        if gallery and mode == "auto":
            direct_gallery = len(gallery) > 1 or gallery[0].kind in ("photo", "audio")
            if direct_gallery or link.platform in DIRECT_GALLERIES:
                try:
                    try:
                        files = gallery_files(gallery, session, work, limit, budget)
                    except ExpiredRendition:
                        refreshed = gallery_for(link, session, config)
                        if not refreshed:
                            raise
                        files = gallery_files(refreshed, session, work, limit, budget)
                    return {
                        "media_id": media_id,
                        "files": files,
                    }
                except Failure as exc:
                    if direct_gallery or exc.code not in FALLBACK_ERRORS:
                        raise
                    # This rendition is unusable. Try the extractor's other public formats once.
                    gallery = []
        if gallery and mode == "mp3":
            selected = next((entry for entry in gallery if entry.kind == "audio"), None)
            selected = selected or next((entry for entry in gallery if entry.kind == "video"), None)
            if selected is None:
                raise Failure(Code.FORMAT)
            raw = work / "source"
            fetch(session, selected.url, raw, budget, progress=work / "progress")
            return {"media_id": media_id, "files": [convert(raw, None, mode, work, 0, limit, False)]}

        last_progress = 0.0

        def progress(event):
            nonlocal last_progress
            if event.get("status") != "downloading":
                return
            total = positive(event.get("total_bytes"))
            downloaded = event.get("downloaded_bytes", 0)
            if downloaded > budget:
                raise Failure(Code.DISK)
            timestamp = time.monotonic()
            if timestamp - last_progress >= 1:
                last_progress = timestamp
                value = max(0, min(100, int(100 * downloaded / total))) if total else None
                speed = int(positive(event.get("speed")) or 0) or None
                write_progress(work / "progress", TransferProgress(value, speed))

        params = {
            "logger": Quiet(),
            "quiet": True,
            "no_warnings": True,
            "ignore_no_formats_error": True,
            "noplaylist": True,
            "playlistend": config.max_attachments,
            "proxy": config.proxy_url,
            "socket_timeout": 14,
            "retries": 0,
            "fragment_retries": 0,
            "extractor_retries": 0,
            "hls_prefer_native": True,
            "concurrent_fragment_downloads": request.get("fragments", 1),
            "buffersize": 64 * 1024,
            "unmarked_job_rate": request.get("rate") or 0,
            "ffmpeg_location": str(work / "no-external-downloader"),
            "enable_file_urls": False,
            "skip_unavailable_fragments": False,
            "progress_hooks": [progress],
            "cachedir": False,
            "continuedl": False,
            "overwrites": True,
            "default_search": "error",
            "allowed_extractors": ["default", "generic"],
        }
        with phase("extractor_boot"):
            from yt_dlp.utils import DownloadError, ExtractorError

        try:
            with phase("extractor_boot"):
                available = youtube_dl(params)
            with available as downloader:
                saved = request.get("snapshot")
                if saved and saved.get("limit") == limit and mode in saved.get("modes", ()):
                    try:
                        return {
                            "media_id": saved["media_id"],
                            "files": [download(downloader, saved["entry"], mode, work, 0, limit, budget)],
                        }
                    except (Failure, DownloadError, ExtractorError) as exc:
                        # Signed transport URLs may expire or be withdrawn before the menu does.
                        failure = exc if isinstance(exc, Failure) else extract_failure(str(exc))
                        if failure.code not in (Code.NETWORK, Code.UNAVAILABLE, Code.FORMAT):
                            raise
                with phase("metadata"):
                    info = downloader.extract_info(link.url, download=False)
                if not info or info.get("is_live"):
                    raise Failure(Code.UNAVAILABLE)
                entries = [entry for entry in info.get("entries", [info]) if entry][: config.max_attachments]
                if not entries:
                    raise Failure(Code.UNAVAILABLE)
                for entry in entries:
                    if entry.get("availability") in {
                        "private",
                        "premium_only",
                        "subscriber_only",
                        "needs_auth",
                    }:
                        raise Failure(Code.RESTRICTED)
                    if entry.get("has_drm"):
                        raise Failure(Code.RESTRICTED)
                extractor = str(info.get("extractor_key") or info.get("extractor") or "")
                identifier = info.get("id")
                public = all(item.get("availability") in (None, "public") for item in [info, *entries])
                if identifier and extractor.lower() != "generic" and public:
                    media_id = digest(link.platform, extractor.lower(), str(identifier))
                if mode == "inspect":
                    if len(entries) != 1:
                        raise Failure(Code.FORMAT)
                    result = inspect(entries[0], media_id)
                    if public and (saved := snapshot(entries[0], media_id, limit)):
                        result["_snapshot"] = saved
                    return result
                files = []
                for index, entry in enumerate(entries):
                    remaining = budget - sum(path.stat().st_size for path in work.iterdir())
                    if remaining <= 0:
                        raise Failure(Code.DISK)
                    files.append(download(downloader, entry, mode, work, index, limit, remaining))
                return {"media_id": media_id, "files": files}
        except (DownloadError, ExtractorError, Failure) as exc:
            failure = exc if isinstance(exc, Failure) else extract_failure(str(exc))
            if native_tiktok and failure.code in FALLBACK_ERRORS:
                gallery = gallery_for(link, session, config)
                if gallery:
                    return {
                        "media_id": media_id,
                        "files": gallery_files(gallery, session, work, limit, budget),
                    }
            if not gallery or mode != "auto" or failure.code not in FALLBACK_ERRORS:
                if failure is exc:
                    raise
                raise failure from exc
            raw = work / "source"
            fetch(session, gallery[0].url, raw, budget, progress=work / "progress")
            return {
                "media_id": media_id,
                "files": [convert(raw, None, gallery[0].kind, work, 0, limit, True)],
            }


def inspect(info: dict, media_id: str) -> dict:
    formats = choices(info)
    if not formats:
        raise Failure(Code.FORMAT)
    return {
        "media_id": media_id,
        "title": str(info.get("title") or "")[:180],
        "duration": int(positive(info.get("duration")) or 0),
        "choices": [option.dict() for option in formats],
    }


def snapshot(info: dict, media_id: str, limit: int) -> dict | None:
    formats = {str(fmt["format_id"]): fmt for fmt in info.get("formats", []) if compatible(fmt)}
    selected: dict[str, dict] = {}
    modes = []
    transport_fields = {
        "format_id",
        "url",
        "protocol",
        "ext",
        "vcodec",
        "acodec",
        "height",
        "width",
        "fps",
        "filesize",
        "filesize_approx",
        "tbr",
        "abr",
    }
    for choice in choices(info):
        ids = [key for key in (choice.video, choice.audio) if key]
        parts = [formats.get(key) for key in ids]
        if not parts or any(
            not fmt
            or fmt.get("protocol") not in ("https", "http", "m3u8_native")
            or any(name.lower() in ("authorization", "cookie") for name in fmt.get("http_headers", {}))
            for fmt in parts
        ):
            continue
        modes.append(choice.key)
        for key in ids:
            fmt = formats[key]
            selected[key] = {name: fmt[name] for name in transport_fields if name in fmt}
            selected[key]["http_headers"] = {
                name: value
                for name, value in fmt.get("http_headers", {}).items()
                if name.lower() in ("user-agent", "referer", "origin", "accept", "accept-language")
            }
    if not modes:
        return None
    return {
        "entry": {
            "id": str(info.get("id", "")),
            "duration": info.get("duration"),
            "formats": list(selected.values()),
        },
        "modes": modes,
        "media_id": media_id,
        "limit": limit,
    }


def download(ydl, entry: dict, mode: str, work: Path, index: int, limit: int, budget: int) -> dict:
    from yt_dlp.utils import DownloadError, ExtractorError

    explicit_video = mode not in ("auto",) and not is_audio_output(mode)
    options = choices(entry, include_alternatives=explicit_video)
    if mode != "auto":
        options = [option for option in options if option.key == mode]
        if explicit_video and len(options) > 1:
            by_id = {str(fmt["format_id"]): fmt for fmt in entry.get("formats") or [entry] if compatible(fmt)}
            primary = options[0]
            protocol = by_id[primary.video or ""].get("protocol")
            alternate = next(
                (item for item in options[1:] if by_id[item.video or ""].get("protocol") != protocol),
                options[1],
            )
            options = [primary, alternate]
    else:
        video = [option for option in options if not is_audio_output(option.key)]
        options = video or [option for option in options if option.key == "m4a"]
        options.sort(key=lambda option: bool(option.size and option.size > limit))
    if not options:
        raise Failure(Code.FORMAT)
    formats = {str(fmt["format_id"]): fmt for fmt in entry.get("formats") or [entry] if compatible(fmt)}
    last_error = Failure(Code.SIZE)
    for index_option, option in enumerate(options):
        main = work / f"stream-{index}-{index_option}-a"
        extra = work / f"stream-{index}-{index_option}-b"
        try:
            get_stream(ydl, entry, formats, option, main, extra, budget)
            kind = (
                option.key
                if option.key in ("mp3", "m4a")
                else "original"
                if is_audio_output(option.key)
                else "video"
            )
            return convert(
                main,
                extra if option.audio else None,
                kind,
                work,
                index,
                limit,
                mode != "auto" or index_option == len(options) - 1,
            )
        except (Failure, DownloadError, ExtractorError) as exc:
            failure = exc if isinstance(exc, Failure) else extract_failure(str(exc))
            auto_fallback = mode == "auto" and failure.code in (Code.SIZE, Code.PROCESS)
            transport_fallback = explicit_video and failure.code in (
                Code.NETWORK,
                Code.TIMEOUT,
                Code.UNAVAILABLE,
                Code.FORMAT,
            )
            if not (auto_fallback or transport_fallback):
                if failure is exc:
                    raise
                raise failure from exc
            last_error = failure
        finally:
            main.unlink(missing_ok=True)
            extra.unlink(missing_ok=True)
    raise last_error


@phase("download")
def get_stream(ydl, entry: dict, formats: dict, option: Choice, main: Path, extra: Path, budget: int) -> None:
    for format_id, target in ((option.video, main), (option.audio, extra)):
        if format_id is None:
            continue
        remaining = budget - (main.stat().st_size if target == extra else 0)
        if remaining <= 0:
            raise Failure(Code.DISK)
        ydl.params["max_filesize"] = remaining
        selected = {**entry, **formats[format_id]}
        selected.pop("requested_formats", None)
        selected.pop("requested_downloads", None)
        rate = ydl.params.get("unmarked_job_rate", 0)
        fragments = (
            ydl.params["concurrent_fragment_downloads"]
            if selected.get("protocol")
            in (
                "m3u8_native",
                "http_dash_segments",
            )
            else 1
        )
        ydl.params["ratelimit"] = max(1, rate // fragments) if rate else None
        url = selected.get("url")
        if not isinstance(url, str):
            raise Failure(Code.FORMAT)
        http_parts(url)
        ydl.params["logger"].last_error = ""
        ok, _ = ydl.dl(str(target), selected)
        if not ok or not target.is_file() or not target.stat().st_size:
            detail = ydl.params["logger"].last_error
            if detail:
                raise extract_failure(detail)
            raise Failure(Code.SIZE if not ok else Code.UNAVAILABLE)


@phase("processing")
def convert(raw: Path, audio: Path | None, kind: str, work: Path, index: int, limit: int, optimize: bool):
    write_progress(work / "progress", TransferProgress(preparing=True))
    ext = {"video": "mp4", "original": "mka"}.get(kind, kind)
    output = work / f"media-{index}.{ext}"
    details: dict = {}
    if kind == "photo":
        kind, output, details = deliver_image(raw, work, index, limit)
    elif kind == "video":
        details = video_file(raw, audio, output, limit, optimize, consume_source=True)
        if raw.exists():
            details["thumbnail"] = thumbnail(output, work, index)
    else:
        audio_file(raw, output, kind, limit)
        kind = "document" if kind == "original" else "audio"
    size = output.stat().st_size
    if not 0 < size <= limit:
        raise Failure(Code.SIZE)
    return {"kind": kind, "path": output.name, "size": size, **details}


def main():
    work = Path.cwd()
    timings: dict[str, float] = {}
    TIMINGS.set(timings)
    try:
        request = json.loads(sys.stdin.read(32768))
        BANDWIDTH.set(request.get("rate", 0))
        if isinstance(request.get("spawn_started"), (int, float)):
            timings["child_boot"] = max(0.0, time.perf_counter() - request["spawn_started"])
        if os.name != "nt":
            import resource

            resource.setrlimit(resource.RLIMIT_FSIZE, (request["budget"], request["budget"]))
        result = process(request, work, Config())
    except Failure as exc:
        result = {"error": exc.code.value, "stage": getattr(exc, "download_stage", "extractor")}
        if exc.retry_after:
            result["retry_after"] = exc.retry_after
    except requests.Timeout as exc:
        result = {"error": Code.TIMEOUT.value, "stage": getattr(exc, "download_stage", "extractor")}
    except requests.RequestException as exc:
        result = {"error": Code.NETWORK.value, "stage": getattr(exc, "download_stage", "extractor")}
    except OSError as exc:
        result = {
            "error": (Code.DISK if exc.errno == 28 else Code.PROCESS).value,
            "stage": getattr(exc, "download_stage", "processor_io"),
        }
    except Exception as exc:
        result = {
            "error": extract_failure(str(exc)).code.value,
            "stage": getattr(exc, "download_stage", "extractor"),
        }
    print(json.dumps({**result, "timings": timings}), flush=True)


if __name__ == "__main__":
    main()
