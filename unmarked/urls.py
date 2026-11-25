import ipaddress
import re
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from hashlib import sha256
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from unmarked.errors import Code, Failure


class Mode(StrEnum):
    AUTO = "auto"
    FORMATS = "formats"
    AUDIO = "m4a"


@dataclass(frozen=True, slots=True)
class Adapter:
    name: str
    domains: tuple[str, ...]
    mode: Mode = Mode.AUTO
    gallery: bool = False


ADAPTERS = (
    Adapter("instagram", ("instagram.com", "instagr.am"), gallery=True),
    Adapter("tiktok", ("tiktok.com",), gallery=True),
    Adapter("youtube", ("youtube.com", "youtu.be"), Mode.FORMATS),
    Adapter(
        "pinterest",
        (
            "pin.it",
            "pinterest.com",
            "pinterest.co.uk",
            "pinterest.ca",
            "pinterest.com.au",
            "pinterest.de",
            "pinterest.fr",
            "pinterest.es",
            "pinterest.it",
            "pinterest.jp",
        ),
        gallery=True,
    ),
    Adapter("facebook", ("facebook.com", "fb.watch", "fb.com"), gallery=True),
    Adapter("x", ("x.com", "twitter.com", "t.co"), gallery=True),
    Adapter("threads", ("threads.net", "threads.com"), gallery=True),
    Adapter("reddit", ("reddit.com", "redd.it"), gallery=True),
    Adapter("vk", ("vk.com", "vk.ru", "vkvideo.ru"), gallery=True),
    Adapter("vimeo", ("vimeo.com",), Mode.FORMATS),
    Adapter("dailymotion", ("dailymotion.com", "dai.ly"), Mode.FORMATS),
    Adapter("soundcloud", ("soundcloud.com", "snd.sc"), Mode.AUDIO),
    Adapter("rutube", ("rutube.ru",), Mode.FORMATS),
)

ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
HOST = re.compile(
    r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)
LINK = re.compile(r"(?i)(?<![\w@])(?:https?://|www\.)[^\s<>\u0000-\u001f]+")
SCHEME = re.compile(r"^[a-z][a-z0-9+.\-]*:", re.IGNORECASE)
TRACKING = frozenset(
    {
        "si",
        "igshid",
        "igsh",
        "fbclid",
        "gclid",
        "feature",
        "app",
        "ref_src",
        "ref_url",
        "share_app_id",
        "share_link_id",
        "tt_from",
        "is_from_webapp",
        "sender_device",
    }
)


@dataclass(frozen=True, slots=True)
class Link:
    url: str
    platform: str
    mode: Mode


def digest(*parts: str) -> str:
    return sha256("\x00".join(parts).encode()).hexdigest()


def host_matches(host: str, domains: tuple[str, ...]) -> bool:
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def adapter_for(host: str, extra: tuple[str, ...]) -> Adapter:
    for adapter in ADAPTERS:
        if host_matches(host, adapter.domains):
            return adapter
    if host_matches(host, extra):
        return Adapter("generic", extra)
    raise Failure(Code.PLATFORM)


def public_address(value: str) -> bool:
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped:
            return public_address(str(addr.ipv4_mapped))
        if addr not in ipaddress.IPv6Network("2000::/3") or addr.sixtofour or addr.teredo:
            return False
    return addr.is_global and not (addr.is_multicast or addr.is_reserved)


def http_parts(url: str):
    if len(url) > 8192 or re.search(r"[\\\x00-\x20\x7f]", url):
        raise Failure(Code.URL)
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").encode("idna").decode().lower().rstrip(".")
        port = parts.port
    except (ValueError, UnicodeError) as exc:
        raise Failure(Code.URL) from exc
    if (
        parts.scheme not in ("http", "https")
        or not (HOST.fullmatch(host) or public_address(host))
        or parts.username is not None
        or parts.password is not None
        or port not in (None, 443 if parts.scheme == "https" else 80)
    ):
        raise Failure(Code.URL)
    return parts, host


@lru_cache(maxsize=2048)
def normalize(raw: str, extra: tuple[str, ...] = ()) -> Link:
    value = raw.strip()
    if not SCHEME.match(value):
        value = "https://" + value
    parts, host = http_parts(value)
    adapter = adapter_for(host, extra)
    path = parts.path or "/"
    scheme = parts.scheme if adapter.name == "generic" else "https"
    if adapter.name == "generic":
        return Link(urlunsplit((scheme, parts.netloc, path, parts.query, "")), adapter.name, adapter.mode)
    query = [
        (key, val)
        for key, val in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in TRACKING
    ]
    mode = adapter.mode
    if adapter.name == "youtube":
        segments = path.strip("/").split("/")
        kind = segments[0]
        video_id = (
            segments[0]
            if host_matches(host, ("youtu.be",))
            else segments[1]
            if kind in ("shorts", "live", "embed") and len(segments) > 1
            else dict(query).get("v", "")
        )
        if not ID.fullmatch(video_id):
            raise Failure(Code.URL)
        host = "www.youtube.com"
        if kind == "shorts":
            path, query, mode = f"/shorts/{video_id}", [], Mode.AUTO
        else:
            path, query = "/watch", [("v", video_id)]
    elif adapter.name == "instagram":
        match = re.match(r"^/(?:p|reels?|tv)/([\w-]+)", path)
        if match:
            host, path, query = "www.instagram.com", f"/p/{match[1]}/", []
    elif adapter.name == "tiktok":
        if match := re.match(r"^/@([\w.]+)/(video|photo)/(\d+)", path):
            host, path, query = "www.tiktok.com", f"/@{match[1]}/{match[2]}/{match[3]}", []
    elif adapter.name == "x":
        if match := re.match(r"^/(?:i/web|[\w]+)/status/(\d+)", path):
            host, path, query = "x.com", f"/i/web/status/{match[1]}", []
    elif adapter.name == "pinterest":
        if match := re.match(r"^/pin/(?:[^/]*--)?(\d+)", path):
            host, path, query = "www.pinterest.com", f"/pin/{match[1]}/", []
    elif adapter.name == "threads":
        if match := re.match(r"^/(@[\w.]+/post/[\w-]+)", path):
            host, path, query = "www.threads.com", f"/{match[1]}", []
    elif adapter.name == "dailymotion":
        if host == "dai.ly" and re.fullmatch(r"/[A-Za-z0-9]+/?", path):
            host, path, query = "www.dailymotion.com", "/video" + path.rstrip("/"), []
    netloc = f"[{host}]" if ":" in host else host
    return Link(urlunsplit((scheme, netloc, path, urlencode(query), "")), adapter.name, mode)


def find_links(text: str, entities: list[str], limit: int) -> list[str]:
    candidates = [*entities, *(match[0].rstrip(".,!?)];") for match in LINK.finditer(text))]
    return list(dict.fromkeys(candidates))[:limit]
