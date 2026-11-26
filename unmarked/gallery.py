import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import requests

from unmarked.errors import Code, Failure, extract_failure, provider_rate, source_http_failure
from unmarked.urls import Link, host_matches, http_parts, media_kind, needs_resolution, redirect_target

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
    headers: tuple[tuple[str, str], ...] = ()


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
            if failure := source_http_failure(response.status_code, response.headers):
                raise failure
            break
    if not needs_resolution(link):
        return link
    raise Failure(Code.UNAVAILABLE)


def attachment(url: str, extension: str = "", headers: tuple[tuple[str, str], ...] = ()) -> Attachment | None:
    try:
        http_parts(url)
    except Failure:
        return None
    kind = media_kind(urlsplit(url).path, extension)
    return Attachment(url, kind, headers) if kind else None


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
    gallery_config.set(("extractor", "instagram"), "videos", "merged")
    gallery_config.set(("extractor", "reddit"), "comments", 0)
    selected = extractor.find(link.url)
    if not selected or selected.subcategory not in POST_EXTRACTORS[link.platform]:
        return []
    results: list[Attachment] = []
    try:
        for message, url, data in selected:
            if message == Message.Url and isinstance(url, str):
                supplied = data.get("_http_headers") or {}
                # Do not forward credentials, cookies, or page URLs to media hosts.
                headers = tuple(
                    ("User-Agent", value)
                    for key, value in supplied.items()
                    if key.lower() == "user-agent"
                    and isinstance(value, str)
                    and value.isascii()
                    and value.isprintable()
                    and len(value) <= 512
                )
                extension = data.get("extension", "")
                item = attachment(url, extension, headers)
                if not item and url.startswith("ytdl:"):
                    for candidate in data.get("_fallback") or ():
                        if isinstance(candidate, str) and (item := attachment(candidate, extension, headers)):
                            break
                if item and item not in results:
                    results.append(item)
                if len(results) >= count:
                    break
    except exception.ChallengeError as exc:
        raise Failure(Code.SOURCE_CHALLENGE, http_status=exc.status or None) from exc
    except exception.HttpError as exc:
        raise extract_failure(str(exc), exc) from exc
    except (exception.AuthenticationError, exception.AuthRequired) as exc:
        raise Failure(Code.AUTH) from exc
    except exception.AuthorizationError as exc:
        failure = extract_failure(str(exc), exc)
        if failure.code == Code.EXTRACTOR:
            failure = Failure(Code.RESTRICTED)
        raise failure from exc
    except exception.NotFoundError as exc:
        raise Failure(Code.NOT_FOUND) from exc
    except requests.Timeout as exc:
        raise Failure(Code.TIMEOUT) from exc
    except requests.RequestException as exc:
        raise Failure(Code.NETWORK) from exc
    except (exception.GalleryDLException, KeyError, ValueError) as exc:
        raise Failure(Code.EXTRACTOR) from exc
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


def public_body(response: requests.Response, limit: int) -> bytearray | None:
    contents = bytearray()
    for chunk in response.iter_content(8192):
        contents.extend(chunk)
        if len(contents) > limit:
            return None
    return contents


INSTAGRAM_POST = re.compile(r"/(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)/?")


class InstagramEmbed(HTMLParser):
    def __init__(self):
        super().__init__()
        self.posts: list[tuple[str, str]] = []
        self.images: list[str] = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        classes = (values.get("class") or "").split()
        if tag == "div" and "Embed" in classes:
            self.posts.append((values.get("data-media-type") or "", values.get("data-permalink") or ""))
        if tag == "img" and "EmbeddedMediaImage" in classes and (image := values.get("src")):
            self.images.append(image)


def instagram_public_photo(link: Link, session: requests.Session) -> Attachment | None:
    parts = urlsplit(link.url)
    code = INSTAGRAM_POST.fullmatch(parts.path)
    if not code or parts.query:
        return None
    # Use the HTTP client's identity for the public embed endpoint.
    user_agent = requests.utils.default_user_agent()
    with session.get(
        f"https://www.instagram.com/p/{code[1]}/embed/",
        stream=True,
        allow_redirects=False,
        timeout=(4, 6),
        headers={"User-Agent": user_agent},
    ) as response:
        if (failure := source_http_failure(response.status_code, response.headers)) and failure.code in (
            Code.RATE,
            Code.SOURCE_CHALLENGE,
        ):
            raise failure
        if response.status_code != 200 or not (contents := public_body(response, 1_000_000)):
            return None
    page = InstagramEmbed()
    page.feed(contents.decode("utf-8", errors="replace"))
    if len(page.posts) != 1 or len(page.images) != 1:
        return None
    kind, permalink = page.posts[0]
    try:
        post, host = http_parts(permalink)
        same_post = INSTAGRAM_POST.fullmatch(post.path)
        image, cdn = http_parts(page.images[0])
    except Failure:
        return None
    if (
        kind != "GraphImage"
        or post.scheme != "https"
        or not host_matches(host, ("instagram.com",))
        or not same_post
        or same_post[1] != code[1]
        or image.scheme != "https"
        or not host_matches(cdn, ("cdninstagram.com", "fbcdn.net"))
    ):
        return None
    return Attachment(page.images[0], "photo", (("User-Agent", user_agent),))


class VimeoEmbed(HTMLParser):
    def __init__(self):
        super().__init__()
        self.source = ""

    def handle_starttag(self, tag, attrs):
        if tag == "iframe" and not self.source:
            self.source = dict(attrs).get("src") or ""


def vimeo_public_player(link: Link, session: requests.Session) -> str | None:
    parts = urlsplit(link.url)
    video = re.fullmatch(r"/(\d+)/?", parts.path)
    if parts.hostname not in ("vimeo.com", "www.vimeo.com") or not video or parts.query:
        return None
    with session.get(
        "https://vimeo.com/api/oembed.json",
        params={"url": link.url},
        stream=True,
        allow_redirects=False,
        timeout=(4, 6),
    ) as response:
        if response.status_code == 429:
            raise provider_rate(response.headers.get("Retry-After", ""))
        if response.status_code != 200 or not (contents := public_body(response, 65536)):
            return None
    try:
        metadata = json.loads(contents)
        if (
            not isinstance(metadata, dict)
            or metadata.get("type") != "video"
            or not metadata.get("title")
            or not isinstance(metadata.get("html"), str)
        ):
            return None
        parser = VimeoEmbed()
        parser.feed(metadata["html"])
        player, host = http_parts(parser.source)
    except (ValueError, Failure):
        return None
    if player.scheme == "https" and host == "player.vimeo.com" and player.path == f"/video/{video[1]}":
        if not player.query or all(part.partition("=")[0] == "app_id" for part in player.query.split("&")):
            return f"https://player.vimeo.com{player.path}"
    return None


def threads_items(link: Link, session: requests.Session, count: int) -> list[Attachment]:
    match = re.search(r"/post/([\w-]+)", urlsplit(link.url).path)
    if not match:
        return []
    with session.get(link.url, stream=True, allow_redirects=False, timeout=12) as response:
        if failure := source_http_failure(response.status_code, response.headers):
            raise failure
        if response.status_code != 200 or not (buf := public_body(response, 5_000_000)):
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
            if match[1] == (value.get("code") or value.get("shortcode")):
                if value.get("is_private"):
                    raise Failure(Code.PRIVATE)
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
