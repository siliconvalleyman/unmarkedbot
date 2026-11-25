import json
import logging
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


RETRYABLE = {Code.NETWORK, Code.TIMEOUT, Code.RATE, Code.BUSY, Code.SERVICE, Code.UPLOAD, Code.DISK}


class Failure(Exception):
    def __init__(self, code: Code, *, retry_after: float = 0):
        self.code = code
        self.retry_after = retry_after
        super().__init__(code.value)


def provider_rate(retry_after: str = "") -> Failure:
    try:
        if retry_after.isascii() and retry_after.isdecimal():
            delay = float(int(retry_after))
        else:
            when = parsedate_to_datetime(retry_after)
            delay = (when.astimezone(UTC) - datetime.now(UTC)).total_seconds()
    except (ValueError, OverflowError):
        delay = 0
    return Failure(Code.RATE, retry_after=max(0, delay))


def extract_failure(message: str) -> Failure:
    value = message.lower()
    for terms, code in (
        (
            (
                "private",
                "drm",
                "login",
                "logged-in",
                "logged in",
                "sign in",
                "age-restricted",
                "copyright",
                "geo-restricted",
                "not available in your country",
                "authentication",
                "paywall",
                "http error 401",
                "http error 403",
            ),
            Code.RESTRICTED,
        ),
        (("429", "too many requests"), Code.RATE),
        (("timed out", "timeout"), Code.TIMEOUT),
        (("max-filesize", "file too large"), Code.SIZE),
        (("no space left",), Code.DISK),
        (("requested format", "no video formats"), Code.FORMAT),
        (("ffmpeg", "ffprobe", "postprocess"), Code.PROCESS),
        (("temporarily", "connection", "503", "502", "network", "unable to download webpage"), Code.NETWORK),
    ):
        if any(term in value for term in terms):
            return Failure(code)
    return Failure(Code.UNAVAILABLE)


def configure_logging(level: str) -> None:
    class Formatter(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            # Third-party exception strings can include access tokens and signed media URLs.
            event = record.getMessage() if record.name == "unmarked" else "library_event"
            return json.dumps(
                {
                    "time": datetime.now(UTC).isoformat(),
                    "level": record.levelname,
                    "source": record.name,
                    "event": event,
                },
                ensure_ascii=False,
            )

    handler = logging.StreamHandler()
    handler.setFormatter(Formatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)


log = logging.getLogger("unmarked")
