import ipaddress
import re
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from hashlib import sha256
from urllib.parse import parse_qsl, unquote, unquote_plus, urlencode, urlsplit, urlunsplit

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
LINK = re.compile(r"(?i)(?<![\w@/])(?:https?://|www\.)[^\s<>\u0000-\u001f]+")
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
        "mibextid",
    }
)
SIGNED = {"sig", "signature", "token", "access_token", "auth_token", "oauth_token", "policy", "key-pair-id"}
ACCESS_QUERY = SIGNED | {"access", "access_token", "auth", "auth_token", "oauth_token", "key", "secret"}
MEDIA_SUFFIXES = {
    **dict.fromkeys(("jpg", "jpeg", "png", "webp", "avif", "gif", "bmp"), "photo"),
    **dict.fromkeys(("mp4", "webm", "mov", "m4v", "mkv"), "video"),
    **dict.fromkeys(("mp3", "m4a", "aac", "ogg", "opus", "wav", "flac", "mka"), "audio"),
}
SHORTENERS = {"t.co", "bit.ly", "tinyurl.com", "is.gd"}
PLATFORM_SHORT_HOSTS = {
    "pin.it",
    "fb.watch",
    "fb.com",
    "redd.it",
    "vm.tiktok.com",
    "vt.tiktok.com",
    "on.soundcloud.com",
    "snd.sc",
    "instagr.am",
}
SHORT_PATHS = {"facebook": ("/share/", "/share.php"), "instagram": ("/share/",), "tiktok": ("/t/",)}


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
    if host in SHORTENERS:
        return Adapter("redirect", ())
    for adapter in ADAPTERS:
        if host_matches(host, adapter.domains):
            return adapter
    if host_matches(host, extra):
        return Adapter("generic", extra)
    raise Failure(Code.PLATFORM)


def media_kind(path: str, extension: str = "") -> str | None:
    return MEDIA_SUFFIXES.get((extension.lstrip(".") or unquote(path).rpartition(".")[2]).lower())


def needs_resolution(link: Link) -> bool:
    parts = urlsplit(link.url)
    return (
        link.platform == "redirect"
        or parts.hostname in PLATFORM_SHORT_HOSTS
        or parts.path.startswith(SHORT_PATHS.get(link.platform, ()))
        or (link.platform == "reddit" and parts.path.startswith("/r/") and "/s/" in parts.path)
    )


def redirect_target(source: Link, target: str, extra: tuple[str, ...]) -> Link:
    parts, _ = http_parts(target)
    link = normalize(target, extra)
    if (urlsplit(source.url).scheme == "https" and parts.scheme != "https") or (
        source.platform != "redirect" and source.platform != link.platform
    ):
        raise Failure(Code.URL)
    return link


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
    path = parts.path or "/"
    try:
        adapter = adapter_for(host, extra)
    except Failure:
        if media_kind(path):
            return Link(urlunsplit((parts.scheme, parts.netloc, path, parts.query, "")), "direct", Mode.AUTO)
        raise
    scheme = parts.scheme if adapter.name in ("generic", "redirect") else "https"
    if (
        adapter.name in ("generic", "redirect")
        or host in PLATFORM_SHORT_HOSTS
        or path.startswith(SHORT_PATHS.get(adapter.name, ()))
    ):
        return Link(urlunsplit((scheme, parts.netloc, path, parts.query, "")), adapter.name, adapter.mode)
    retained = [
        part
        for part in parts.query.split("&")
        if part
        and not ((key := unquote_plus(part.partition("=")[0]).lower()).startswith("utm_") or key in TRACKING)
    ]
    query = [
        (key, val)
        for key, val in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in TRACKING
    ]
    mode = adapter.mode
    canonical_query = None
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
        canonical_query = urlencode(query)
    elif adapter.name == "instagram":
        match = re.fullmatch(r"/(?:p|reels?|tv)/([\w-]+)/?", path)
        if match:
            host, path, canonical_query = "www.instagram.com", f"/p/{match[1]}/", ""
    elif adapter.name == "tiktok":
        if match := re.match(r"^/@([\w.-]+)/(video|photo)/(\d+)", path):
            host, path, canonical_query = "www.tiktok.com", f"/@{match[1]}/{match[2]}/{match[3]}", ""
    elif adapter.name == "x":
        if match := re.match(r"^/(?:i/web|[\w]+)/status/(\d+)", path):
            host, path, canonical_query = "x.com", f"/i/web/status/{match[1]}", ""
    elif adapter.name == "pinterest":
        if match := re.match(r"^/pin/(?:[^/]*--)?(\d+)", path):
            host, path, canonical_query = "www.pinterest.com", f"/pin/{match[1]}/", ""
    elif adapter.name == "facebook":
        if match := re.fullmatch(r"/reels?/(\d+)/?", path):
            host, path, canonical_query = "www.facebook.com", f"/reel/{match[1]}/", ""
        else:
            match = re.search(r"/videos/(?:[^/]+/)?(\d+)/?$", path)
            video_id = (
                match[1]
                if match
                else dict(query).get("v", "")
                if path.rstrip("/") in ("/watch", "/video.php")
                else ""
            )
            if video_id.isascii() and video_id.isdecimal():
                host, path, canonical_query = "www.facebook.com", "/watch/", f"v={video_id}"
    elif adapter.name == "threads":
        if match := re.match(r"^/(@[\w.]+/post/[\w-]+)", path):
            host, path, canonical_query = "www.threads.com", f"/{match[1]}", ""
    elif adapter.name == "dailymotion":
        if host == "dai.ly" and re.fullmatch(r"/[A-Za-z0-9]+/?", path):
            host, path, canonical_query = "www.dailymotion.com", "/video" + path.rstrip("/"), ""
    netloc = f"[{host}]" if ":" in host else host
    if canonical_query is not None:
        if any(
            key.lower() in SIGNED or key.lower().startswith(("x-amz-", "x-goog-"))
            for key, _ in parse_qsl(parts.query, keep_blank_values=True)
        ):
            return Link(
                urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, "")), adapter.name, mode
            )
        ignored = {"v"} if adapter.name in ("youtube", "facebook") else set()
        if adapter.name == "youtube":
            ignored.update(("list", "index", "t", "start"))
        retained = [item for item in retained if unquote_plus(item.partition("=")[0]).lower() not in ignored]
        if canonical_query:
            retained.insert(0, canonical_query)
    return Link(urlunsplit((scheme, netloc, path, "&".join(retained), "")), adapter.name, mode)


def find_links(text: str, entities: list[tuple[int, int, str]], limit: int) -> list[str]:
    candidates = [(offset, url) for offset, _, url in entities]
    ranges = iter(sorted(entities, key=lambda entity: entity[0]))
    entity = next(ranges, None)
    covered_until = 0
    previous = offset = 0
    for match in LINK.finditer(text):
        start = match.start()
        if entities:
            # Telegram entity positions count UTF-16 units. Scan each segment once.
            offset += len(text[previous:start].encode("utf-16-le")) // 2
            previous = start
            while entity is not None and entity[0] <= offset:
                covered_until = max(covered_until, entity[0] + entity[1])
                entity = next(ranges, None)
            if offset < covered_until:
                continue
        else:
            offset = start
        url = match[0].rstrip(".,!;")
        for left, right in (("(", ")"), ("[", "]")):
            if url.endswith(right):
                excess = min(url.count(right) - url.count(left), len(url) - len(url.rstrip(right)))
                if excess > 0:
                    url = url[:-excess]
        candidates.append((offset, url))
    return list(dict.fromkeys(url for _, url in sorted(candidates, key=lambda item: item[0])))[:limit]


def shared_cache_allowed(url: str, platform: str) -> bool:
    query = url.partition("?")[2]
    if not query:
        return True
    if platform in ("direct", "generic", "redirect"):
        return False
    keys = (unquote_plus(part.partition("=")[0]).lower() for part in query.split("&"))
    return not any(
        key in ACCESS_QUERY or key.startswith(("x-amz-", "x-goog-")) or (key == "h" and platform == "vimeo")
        for key in keys
    )
