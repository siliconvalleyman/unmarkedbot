from unittest.mock import AsyncMock

import pytest

from unmarked.egress import parse_request, resolve_public
from unmarked.errors import Code, Failure, extract_failure
from unmarked.formats import choices
from unmarked.i18n import LANGUAGES, MESSAGES, language, tr
from unmarked.urls import (
    Mode,
    find_links,
    needs_resolution,
    normalize,
    public_address,
    redirect_target,
    shared_cache_allowed,
)


@pytest.mark.parametrize(
    ("source", "platform", "mode"),
    [
        ("https://youtu.be/aqz-KE-bpKQ?si=abc", "youtube", Mode.FORMATS),
        ("https://m.youtube.com/shorts/aqz-KE-bpKQ", "youtube", Mode.AUTO),
        ("https://www.instagram.com/reels/ABCdef1/?igsh=abc", "instagram", Mode.AUTO),
        ("https://vm.tiktok.com/ZM00000/", "tiktok", Mode.AUTO),
        ("https://www.tiktok.com/@handle/photo/1234", "tiktok", Mode.AUTO),
        ("https://pin.it/example", "pinterest", Mode.AUTO),
        ("https://fb.watch/example/", "facebook", Mode.AUTO),
        ("https://twitter.com/name/status/42?s=20", "x", Mode.AUTO),
        ("https://www.threads.net/@example/post/ABC", "threads", Mode.AUTO),
        ("https://redd.it/abc", "reddit", Mode.AUTO),
        ("https://vkvideo.ru/video-12_345", "vk", Mode.AUTO),
        ("https://vimeo.com/1084537", "vimeo", Mode.FORMATS),
        ("https://dai.ly/x0123", "dailymotion", Mode.FORMATS),
        ("https://snd.sc/short", "soundcloud", Mode.AUDIO),
        ("https://rutube.ru/video/xyz/", "rutube", Mode.FORMATS),
    ],
)
def test_routing(source, platform, mode):
    result = normalize(source)
    assert (result.platform, result.mode) == (platform, mode)


def test_aliases_and_tracking():
    assert normalize("https://youtu.be/aqz-KE-bpKQ?si=0") == normalize(
        "https://www.youtube.com/watch?v=aqz-KE-bpKQ&list=PL"
    )
    assert normalize("https://instagram.com/reel/ABC/?igsh=aaaa") == normalize(
        "https://www.instagram.com/p/ABC/"
    )
    assert normalize("twitter.com/user/status/123?utm_content=test") == normalize("x.com/i/web/status/123")
    assert normalize("https://vimeo.com/1084537?h=access&ref_src=test").url.endswith("?h=access")
    assert normalize("https://media.example.org/a.mp4?sig=x%2By", ("example.org",)).url.endswith("?sig=x%2By")
    assert len(find_links("https://x.com/i/web/status/123, https://pinterest.com/pin/42.", [], 5)) == 2


def test_recognizes_entities_in_display_order_and_keeps_access_parameters():
    first = "https://m.facebook.com/watch/?v=42&fbclid=tracker&access=Ab%2bz"
    disguised = "https://unrelated.example"
    target = "https://cdn.example.org/demo%2Emp4?utm_term=keep&signature=Ab%2bz&plus=+"
    prefix = f"🎬 ({first}) "
    offset = len(prefix.encode("utf-16-le")) // 2
    urls = find_links(prefix + disguised + " and https://pin.it/abcd", [(offset, len(disguised), target)], 5)
    assert urls == [first, target, "https://pin.it/abcd"]
    assert normalize(first) == normalize("https://www.facebook.com/artist/videos/42?access=Ab%2bz")
    assert normalize(target).platform == "direct"
    assert normalize(target).url == target
    assert find_links("ftp://www.instagram.com/p/not-http", [], 5) == []
    signed = "https://m.facebook.com/artist/videos/42?utm_term=required&signature=Ab%2bz"
    assert normalize(signed).url == signed


def test_link_scan_preserves_utf16_order_overlapping_entities_and_balanced_punctuation():
    first = "https://example.org/path_(one)"
    label = "https://example.org/hidden"
    last = "https://example.org/file[one]"
    target = "https://example.org/target"
    prefix = f"🎬 ({first}) 🎭 "
    offset = len(prefix.encode("utf-16-le")) // 2
    text = f"{prefix}{label} [{last}]]. {first}"
    entities = [(offset + 1, 2, target), (offset, len(label), target)]
    assert find_links(text, entities, 10) == [first, target, last]
    assert find_links(text, [], 2) == [first, label]


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://www.youtube.com/watch?v=aqz-KE-bpKQ", True),
        ("https://example.org/file.mp4", True),
        ("https://example.org/file.mp4?download=1", False),
        ("https://vimeo.com/1084537?h=fixture", False),
        ("https://www.instagram.com/p/XYZ/?%73ignature=fixture", False),
        ("https://www.youtube.com/watch?v=aqz-KE-bpKQ&X-Amz-Signature=fixture", False),
    ],
)
def test_shared_cache_avoids_access_parameters(url, allowed):
    link = normalize(url)
    assert shared_cache_allowed(link.url, link.platform) is allowed


def test_redirects_preserve_share_query_and_cannot_change_provider_or_downgrade_tls():
    share = normalize("https://m.facebook.com/share/v/abcd/?mibextid=keep&key=secret")
    assert needs_resolution(share)
    assert share.url.endswith("?mibextid=keep&key=secret")
    assert redirect_target(share, "https://www.facebook.com/reel/42", ()).platform == "facebook"
    neutral = normalize("https://bit.ly/abcd")
    assert needs_resolution(neutral)
    assert redirect_target(neutral, "https://youtu.be/aqz-KE-bpKQ", ()).mode == Mode.FORMATS
    for target in (
        "https://youtube.com/watch?v=aqz-KE-bpKQ",
        "http://facebook.com/reel/42",
        "https://127.0.0.1/private.mp4",
        "file:///tmp/video.mp4",
    ):
        with pytest.raises(Failure):
            redirect_target(share, target, ())


def test_provider_forbidden_is_not_evidence_of_private_media():
    failure = extract_failure("Unable to download webpage: HTTP Error 403: Forbidden")
    assert failure.code == Code.SOURCE_FORBIDDEN and failure.http_status == 403


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://youtube.com/stuff",
        "https://user:pw@instagram.com/p/abc",
        "https://instagram.com.evil.test/p/abc",
        "https://instagram.com:444/p/abc",
        "https://instagram.com\\@localhost/",
        "https://169.254.169.254/",
        "https://127.0.0.1/",
        "https://[::1]/",
        "https://www.youtube.com/playlist?list=foo",
    ],
)
def test_rejects_invalid_or_unsupported(url):
    with pytest.raises(Failure):
        normalize(url)


@pytest.mark.parametrize(
    "host",
    [
        "100.64.0.1",
        "127.0.0.1",
        "10.1.1.1",
        "192.168.1.1",
        "172.16.0.1",
        "169.254.169.254",
        "::",
        "::1",
        "::ffff:127.0.0.1",
        "64:ff9b::7f00:1",
        "2002:7f00:1::",
        "ff02::1",
    ],
)
def test_private_ranges(host):
    assert not public_address(host)


async def test_proxy_rejects_a_mixed_dns_answer(monkeypatch):
    import asyncio
    import socket

    resolver = AsyncMock(
        return_value=[
            (socket.AF_INET, 1, 0, "", ("93.184.215.14", 443)),
            (socket.AF_INET, 1, 0, "", ("127.0.0.1", 443)),
        ]
    )
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolver)
    with pytest.raises(ValueError, match="refused"):
        await resolve_public("cdn.example.org", 443)


def test_request_filters_hop_headers_and_restricts_connect():
    assert parse_request(b"CONNECT cdn.example.org:443 HTTP/1.1\r\n\r\n")[1:3] == ("cdn.example.org", 443)
    with pytest.raises(Failure):
        parse_request(b"CONNECT localhost:443 HTTP/1.1\r\n\r\n")
    with pytest.raises(Failure):
        parse_request(b"CONNECT cdn.example.org:80 HTTP/1.1\r\n\r\n")
    with pytest.raises(ValueError):
        parse_request(b"GET http://cdn.example.org/x HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n")
    _, _, _, forwarded = parse_request(
        b"GET http://cdn.example.org/x HTTP/1.1\r\nHost: localhost\r\n"
        b"Connection: Secret\r\nSecret: x\r\nRange: bytes=0-15\r\n\r\n"
    )
    assert forwarded and b"localhost" not in forwarded and b"secret" not in forwarded.lower()
    assert b"range: bytes=0-15" in forwarded


def test_formats_offer_all_public_resolutions_without_filtering_by_estimated_size():
    info = {
        "duration": 40,
        "formats": [
            {
                "format_id": "8k",
                "height": 4320,
                "width": 7680,
                "vcodec": "vp9",
                "acodec": "none",
            },
            {
                "format_id": "4k",
                "height": 2160,
                "width": 3840,
                "filesize": 70_000_000,
                "vcodec": "vp9",
                "acodec": "none",
            },
            {
                "format_id": "high",
                "height": 1080,
                "width": 1920,
                "filesize": 20_000_000,
                "vcodec": "avc1",
                "acodec": "none",
            },
            {
                "format_id": "mobile",
                "height": 1280,
                "width": 720,
                "filesize": 8_000_000,
                "vcodec": "avc1",
                "acodec": "mp4a",
            },
            {
                "format_id": "small",
                "height": 144,
                "width": 256,
                "vcodec": "avc1",
                "acodec": "mp4a",
            },
            {
                "format_id": "protected",
                "height": 480,
                "width": 854,
                "filesize": 5000,
                "vcodec": "avc1",
                "acodec": "none",
                "has_drm": True,
            },
            {"format_id": "sound", "filesize": 1_000_000, "vcodec": "none", "acodec": "mp4a", "abr": 192},
            {"format_id": "opus", "vcodec": "none", "acodec": "opus", "abr": 128},
        ],
    }
    items = choices(info)
    assert [item.key for item in items] == [
        "4320",
        "2160",
        "1080",
        "720",
        "144",
        "mp3",
        "m4a",
        "original",
        "a-opus",
    ]
    assert items[0].audio == "sound"
    assert items[3].audio is None


def test_localization_and_errors():
    from unmarked.errors import provider_rate

    assert language("uz-UZ") == "uz" and language("it") == "ru"
    assert all(len(items) == len(LANGUAGES) for items in MESSAGES.values())
    assert tr("en", Code.TIMEOUT) != tr("ru", Code.TIMEOUT)
    assert extract_failure("ERROR: sign in to confirm").code == Code.AUTH
    assert extract_failure("The web client only works when logged-in").code == Code.EXTRACTOR
    assert extract_failure("HTTP Error 429").code == Code.RATE
    assert provider_rate("30").retry_after == 30
    assert provider_rate("bad-header").retry_after == 0
