import json
import logging
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum


class Code(StrEnum):
    URL = "url"
    PLATFORM = "platform"
    DISABLED = "disabled"
    MAINTENANCE = "maintenance"
    BANNED = "banned"
    RATE = "rate"
    BUSY = "busy"
    DUPE = "dupe"
    UNAVAILABLE = "unavailable"
    RESTRICTED = "restricted"
    PRIVATE = "private_content"
    AUTH = "auth_required"
    SOURCE_FORBIDDEN = "source_forbidden"
    SOURCE_CHALLENGE = "source_challenge"
    SOURCE_UNAVAILABLE = "source_unavailable"
    NOT_FOUND = "media_not_found"
    DELETED = "media_deleted"
    MEDIA_EXPIRED = "media_url_expired"
    EXTRACTOR = "extractor_failed"
    EXTRACTOR_OUTDATED = "extractor_outdated"
    DOWNLOAD = "download_failed"
    FORMAT = "format"
    NETWORK = "network"
    TIMEOUT = "timeout"
    SIZE = "size"
    PROCESS = "process"
    UPLOAD = "upload"
    DISK = "disk"
    SERVICE = "service"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


RETRYABLE = {
    Code.NETWORK,
    Code.TIMEOUT,
    Code.RATE,
    Code.BUSY,
    Code.SERVICE,
    Code.UPLOAD,
    Code.DISK,
    Code.SOURCE_UNAVAILABLE,
}


class Failure(Exception):
    download_stage: str

    def __init__(self, code: Code, *, retry_after: float = 0, http_status: int | None = None):
        self.code = code
        self.retry_after = retry_after
        self.http_status = http_status
        super().__init__(code.value)

    def response(self) -> dict:
        result = {"error": self.code.value, "retry_after": self.retry_after}
        if self.http_status is not None:
            result["http_status"] = self.http_status
        return result

    @classmethod
    def from_response(cls, result: dict) -> "Failure":
        return cls(
            Code(result["error"]),
            retry_after=result.get("retry_after", 0),
            http_status=result.get("http_status"),
        )


def retry_delay(retry_after: str) -> float:
    try:
        if retry_after.isascii() and retry_after.isdecimal():
            delay = float(int(retry_after))
        else:
            when = parsedate_to_datetime(retry_after)
            delay = (when.astimezone(UTC) - datetime.now(UTC)).total_seconds()
    except (ValueError, OverflowError):
        delay = 0
    return max(0, delay)


def provider_rate(retry_after: str = "") -> Failure:
    return Failure(Code.RATE, retry_after=retry_delay(retry_after), http_status=429)


def source_http_failure(status: int, headers=None, *, rendition: bool = False) -> Failure | None:
    if not 400 <= status < 600:
        return None
    if status == 429:
        return provider_rate((headers or {}).get("Retry-After", ""))
    if status in (403, 503) and (headers or {}).get("cf-mitigated", "").lower() == "challenge":
        return Failure(Code.SOURCE_CHALLENGE, http_status=status)
    codes = {
        401: Code.AUTH,
        403: Code.SOURCE_FORBIDDEN,
        404: Code.NOT_FOUND,
        408: Code.TIMEOUT,
        410: Code.MEDIA_EXPIRED if rendition else Code.DELETED,
        451: Code.RESTRICTED,
    }
    fallback = Code.SOURCE_UNAVAILABLE if status >= 500 else Code.DOWNLOAD
    delay = retry_delay((headers or {}).get("Retry-After", "")) if status == 503 else 0
    return Failure(codes.get(status, fallback), retry_after=delay, http_status=status)


HTTP_STATUS = re.compile(r"\bhttp(?:\s+error|\s+status(?:\s+code)?|/\d(?:\.\d)?)?\s*[:=]?\s*([45]\d\d)\b")
EXTRACTOR_CODES = (
    (("too many requests", "rate limit exceeded", "exceeded the rate-limit"), Code.RATE),
    (
        (
            "anti-bot challenge",
            "blocked due to its tls fingerprint",
            "captcha",
            "verify you are human",
            "confirm you’re not a bot",
            "confirm you're not a bot",
        ),
        Code.SOURCE_CHALLENGE,
    ),
    (
        (
            "this video is private",
            "private video",
            "private account",
            "account is private",
            "post is private",
            "private content",
        ),
        Code.PRIVATE,
    ),
    (
        (
            "drm protected",
            "drm-protected",
            "copyright claim",
            "geo-restricted",
            "not available in your country",
            "paywall",
        ),
        Code.RESTRICTED,
    ),
    (("has been deleted", "has been removed", "removed by the uploader"), Code.DELETED),
    (("empty media response", "the web client only works when logged-in"), Code.EXTRACTOR),
    (
        (
            "sign in to confirm",
            "login required",
            "log in to",
            "logged-in",
            "logged in to",
            "authentication required",
            "age-restricted",
            "members-only",
        ),
        Code.AUTH,
    ),
    (("yt-dlp is outdated", "unsupported version of yt-dlp"), Code.EXTRACTOR_OUTDATED),
    (("timed out", "timeout"), Code.TIMEOUT),
    (("max-filesize", "file too large"), Code.SIZE),
    (("no space left",), Code.DISK),
    (("requested format", "no video formats"), Code.FORMAT),
    (("ffmpeg", "ffprobe", "postprocess"), Code.PROCESS),
    (("connection", "network", "name resolution", "certificate verify failed", "ssl error"), Code.NETWORK),
    (("video not found", "post not found", "video unavailable", "content is not available"), Code.NOT_FOUND),
)


def extract_failure(message: str, exc: BaseException | None = None, *, rendition: bool = False) -> Failure:
    value = re.sub(r"https?://\S+", "", message.lower())
    status = None
    headers = None
    pending = [exc] if exc is not None else []
    visited: set[int] = set()
    while pending and len(visited) < 8:
        current = pending.pop(0)
        if id(current) in visited:
            continue
        visited.add(id(current))
        response = getattr(current, "response", None)
        candidate = getattr(current, "status", None) or getattr(response, "status_code", None)
        if type(candidate) is int and 400 <= candidate < 600:
            status, headers = candidate, getattr(response, "headers", None)
            break
        original = getattr(current, "exc_info", None)
        if isinstance(original, tuple) and len(original) > 1 and isinstance(original[1], BaseException):
            pending.append(original[1])
        for cause in (getattr(current, "cause", None), current.__cause__):
            if isinstance(cause, BaseException):
                pending.append(cause)
    if status is None and (match := HTTP_STATUS.search(value)):
        status = int(match[1])
    http = source_http_failure(status, headers, rendition=rendition) if status else None
    if http and http.code in (Code.RATE, Code.SOURCE_CHALLENGE):
        return http
    for terms, code in EXTRACTOR_CODES:
        if any(term in value for term in terms):
            if http and code not in (Code.PRIVATE, Code.AUTH, Code.SOURCE_CHALLENGE, Code.RESTRICTED):
                return http
            return Failure(code, http_status=status)
    return http or Failure(Code.DOWNLOAD if rendition else Code.EXTRACTOR)


def configure_logging(level: str) -> None:
    class Formatter(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            # Third-party exception strings can include access tokens and signed media URLs.
            event = record.getMessage() if record.name == "unmarked" else "library_event"
            data = {
                "time": datetime.now(UTC).isoformat(),
                "level": record.levelname,
                "source": record.name,
                "event": event,
            }
            if event == "download_result" and hasattr(record, "download"):
                data["download"] = record.download
            return json.dumps(data, ensure_ascii=False)

    handler = logging.StreamHandler()
    handler.setFormatter(Formatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)


log = logging.getLogger("unmarked")
