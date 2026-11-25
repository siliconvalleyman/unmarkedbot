import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import requests

from unmarked.errors import Code, Failure, provider_rate
from unmarked.urls import Link, http_parts, media_kind, needs_resolution, redirect_target

POST_EXTRACTORS = {
    "instagram": {"post"},
    "tiktok": {"post", "vmpost"},
    "pinterest": {"pin"},
    "facebook": {"photo", "video"},
    "x": {"tweet", "image"},
    "reddit": {"submission", "image"},
    "vk": {"wall-post"},
}


@dataclass(frozen=True, slots=True)
class Attachment:
    url: str
    kind: str


def anonymous_http(proxy: str) -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    session.proxies = {"https": proxy, "http": proxy}
    session.max_redirects = 8
    session.headers["User-Agent"] = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/139.0 Safari/537.36"
    )
    return session


def resolve_link(source: Link, session: requests.Session, extra: tuple[str, ...]) -> Link:
    visited = set()
    link = source
    for _ in range(8):
        if not needs_resolution(link):
            return link
        if link.url in visited:
            break
        visited.add(link.url)
        with session.get(link.url, stream=True, allow_redirects=False, timeout=(4, 6)) as response:
            location = response.headers.get("Location")
            if response.is_redirect and location:
                link = redirect_target(link, urljoin(link.url, location), extra)
                continue
            if response.status_code == 429:
                raise provider_rate(response.headers.get("Retry-After", ""))
            if response.status_code in (401, 403):
                raise Failure(Code.RESTRICTED)
            if response.status_code >= 500:
                raise Failure(Code.NETWORK)
            break
    if not needs_resolution(link):
        return link
    raise Failure(Code.UNAVAILABLE)


def attachment(url: str, extension: str = "") -> Attachment | None:
    try:
        http_parts(url)
    except Failure:
        return None
    kind = media_kind(urlsplit(url).path, extension)
    return Attachment(url, kind) if kind else None


def gallery_items(link: Link, proxy: str, count: int) -> list[Attachment]:
    if link.platform not in POST_EXTRACTORS:
        return []
    from gallery_dl import config as gallery_config
    from gallery_dl import exception, extractor
    from gallery_dl.extractor.message import Message

    gallery_config.clear()
    for key, value in {
        "proxy": {"http": proxy, "https": proxy},
        "proxy-env": False,
        "timeout": 12,
        "retries": 0,
        "videos": True,
        "retweets": False,
        "quoted": False,
    }.items():
        gallery_config.set(("extractor",), key, value)
    gallery_config.set(("extractor", "instagram"), "include", "posts")
    gallery_config.set(("extractor", "reddit"), "comments", 0)
    selected = extractor.find(link.url)
    if not selected or selected.subcategory not in POST_EXTRACTORS[link.platform]:
        return []
    results: list[Attachment] = []
    try:
        for message, url, data in selected:
            if message == Message.Url and isinstance(url, str):
                item = attachment(url, data.get("extension", ""))
                if item and item not in results:
                    results.append(item)
                if len(results) >= count:
                    break
    except exception.HttpError as exc:
        if exc.status == 429:
            raise provider_rate(getattr(exc.response, "headers", {}).get("Retry-After", "")) from exc
        if exc.status in (401, 403) or isinstance(exc, exception.ChallengeError):
            raise Failure(Code.RESTRICTED) from exc
        return []
    except (exception.AuthenticationError, exception.AuthorizationError) as exc:
        raise Failure(Code.RESTRICTED) from exc
    except (exception.GalleryDLException, requests.RequestException, KeyError, ValueError):
        return []
    return results


class ThreadsPage(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.metadata: dict[str, str] = {}
        self.scripts: list[str] = []
        self.read_json = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "meta" and values.get("property") and values.get("content"):
            self.metadata[values["property"]] = values["content"]
        if tag == "script":
            self.read_json = values.get("type") == "application/json"

    def handle_endtag(self, tag):
        if tag == "script":
            self.read_json = False

    def handle_data(self, data):
        if self.read_json:
            self.scripts.append(data)


def threads_items(link: Link, session: requests.Session, count: int) -> list[Attachment]:
    match = re.search(r"/post/([\w-]+)", urlsplit(link.url).path)
    if not match:
        return []
    with session.get(link.url, stream=True, allow_redirects=False, timeout=12) as response:
        if response.status_code == 429:
            raise provider_rate(response.headers.get("Retry-After", ""))
        if response.status_code != 200:
            return []
        buf = bytearray()
        for chunk in response.iter_content(65536):
            buf.extend(chunk)
            if len(buf) > 5_000_000:
                return []
    page = ThreadsPage()
    page.feed(buf.decode("utf-8", errors="replace"))
    for script in page.scripts:
        try:
            pending = [json.loads(script)]
        except (ValueError, RecursionError):
            continue
        while pending:
            value = pending.pop()
            if isinstance(value, list):
                pending.extend(value)
            if not isinstance(value, dict):
                continue
            if match[1] == (value.get("code") or value.get("shortcode")) and not value.get("is_private"):
                result = []
                for item in (value.get("carousel_media") or [value])[:count]:
                    videos = item.get("video_versions") or []
                    images = (item.get("image_versions2") or {}).get("candidates") or []
                    candidates = videos or images
                    if candidates and isinstance(candidates[0].get("url"), str):
                        found = attachment(candidates[0]["url"], "mp4" if videos else "jpg")
                        if found:
                            result.append(found)
                if result:
                    return result
            pending.extend(value.values())
    if "/post/" + match[1] in page.metadata.get("og:url", ""):
        video = page.metadata.get("og:video:secure_url") or page.metadata.get("og:video")
        if video and (item := attachment(video, "mp4")):
            return [item]
    return []
