import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from unmarked import gallery, media_child
from unmarked.config import Config
from unmarked.diagnostics import Trace
from unmarked.errors import Code, Failure, extract_failure, source_http_failure
from unmarked.urls import normalize


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, Code.AUTH),
        (403, Code.SOURCE_FORBIDDEN),
        (404, Code.NOT_FOUND),
        (408, Code.TIMEOUT),
        (410, Code.DELETED),
        (429, Code.RATE),
        (451, Code.RESTRICTED),
        (503, Code.SOURCE_UNAVAILABLE),
    ],
)
def test_wrapped_extractor_http_status_is_preserved(status, code):
    class ProviderError(Exception):
        response = SimpleNamespace(status_code=status, headers={"Retry-After": "17"})

    cause = ProviderError()
    outer = RuntimeError("Extractor failed for https://example.org/private-video/secret")
    outer.__cause__ = cause
    failure = extract_failure(str(outer), outer)
    assert failure.code == code and failure.http_status == status
    assert failure.retry_after == (17 if status in (429, 503) else 0)
    assert "secret" not in repr(failure.response())


def test_distinguishes_challenge_private_expiry_and_ambiguous_login_hint():
    assert source_http_failure(503, {"cf-mitigated": "challenge"}).code == Code.SOURCE_CHALLENGE
    assert source_http_failure(410, rendition=True).code == Code.MEDIA_EXPIRED
    assert extract_failure("This video is private").code == Code.PRIVATE
    assert (
        extract_failure("Instagram sent an empty media response. Check if the browser is logged-in.").code
        == Code.EXTRACTOR
    )
    assert (
        extract_failure("You have exceeded the rate-limit for accessing posts anonymously").code == Code.RATE
    )


def test_download_diagnostics_keep_bounded_codes_and_drop_extractor_text():
    trace = Trace()
    trace.capture(
        {
            "http_status": 401,
            "engines": ["gallery_dl", "https://example.org/private"],
            "fallbacks": [
                {"error": "source_forbidden", "http_status": 403},
                {"error": "https://example.org/private", "http_status": 999},
            ],
        }
    )
    result = trace.document()
    assert result["http_status"] == 401 and result["engines"] == ["gallery_dl"]
    assert result["fallbacks"] == [{"error": "source_forbidden", "http_status": 403}]
    assert "https://" not in repr(result)


@pytest.mark.parametrize(
    "code",
    [
        Code.SOURCE_FORBIDDEN,
        Code.NOT_FOUND,
        Code.AUTH,
        Code.PRIVATE,
        Code.RATE,
        Code.SOURCE_CHALLENGE,
        Code.RESTRICTED,
    ],
)
def test_gallery_attempts_native_only_on_ordinary_source_failures(monkeypatch, tmp_path, code):
    calls = []

    def rejected(*_):
        calls.append("gallery")
        raise Failure(code)

    @contextmanager
    def native(_):
        calls.append("native")
        yield SimpleNamespace(extract_info=lambda *_, **__: {"id": "record", "availability": "public"})

    monkeypatch.setattr(media_child, "gallery_for", rejected)
    monkeypatch.setattr(media_child, "youtube_dl", native)
    monkeypatch.setattr(media_child, "download", lambda *_: {"kind": "video"})
    request = {"url": "https://www.instagram.com/reel/Fixture/", "output": "auto", "limit": 10, "budget": 20}
    if code in (Code.SOURCE_FORBIDDEN, Code.NOT_FOUND):
        assert media_child.process(request, tmp_path, Config(_env_file=None))["files"] == [{"kind": "video"}]
        assert calls == ["gallery", "native"]
    else:
        with pytest.raises(Failure) as error:
            media_child.process(request, tmp_path, Config(_env_file=None))
        assert error.value.code == code and calls == ["gallery"]


def test_gallery_uses_public_http_rendition_and_safe_media_headers(monkeypatch):
    from gallery_dl import config, extractor
    from gallery_dl.extractor.message import Message

    class PublicPost:
        subcategory = "post"

        def __iter__(self):
            yield (
                Message.Url,
                "ytdl:https://www.instagram.com/p/Fixture/",
                {
                    "extension": "mp4",
                    "_fallback": ("https://cdn.example.org/fixture.mp4",),
                    "_http_headers": {
                        "User-Agent": "Mozilla/5.0",
                        "Cookie": "discard",
                        "Authorization": "discard",
                    },
                },
            )

    monkeypatch.setattr(extractor, "find", lambda _: PublicPost())
    post = normalize("https://www.instagram.com/p/Fixture/")
    assert gallery.gallery_items(post, "http://proxy.example.org", 2) == [
        gallery.Attachment("https://cdn.example.org/fixture.mp4", "video", (("User-Agent", "Mozilla/5.0"),))
    ]
    assert config.get(("extractor", "instagram"), "videos") == "merged"


@pytest.mark.parametrize(
    ("kind", "post", "image", "accepted"),
    [
        ("GraphImage", "Fixture", "https://cdn.cdninstagram.com/image.jpg?token=fixture", True),
        ("GraphVideo", "Fixture", "https://cdn.cdninstagram.com/image.jpg", False),
        ("GraphSidecar", "Fixture", "https://cdn.cdninstagram.com/image.jpg", False),
        ("GraphImage", "Other", "https://cdn.cdninstagram.com/image.jpg", False),
        ("GraphImage", "Fixture", "https://cdninstagram.com.example.org/image.jpg", False),
    ],
)
def test_instagram_embed_validates_exact_single_photo_and_media_host(kind, post, image, accepted):
    @contextmanager
    def get(url, **kwargs):
        assert url == "https://www.instagram.com/p/Fixture/embed/"
        assert kwargs["allow_redirects"] is False
        assert kwargs["headers"]["User-Agent"].startswith("python-requests/")
        body = (
            f'<div class="Embed" data-media-type="{kind}" data-permalink="https://www.instagram.com/p/{post}/">'
            f'<img class="EmbeddedMediaImage" src="{image}"></div>'
        )
        yield SimpleNamespace(status_code=200, headers={}, iter_content=lambda _: [body.encode()])

    result = gallery.instagram_public_photo(
        normalize("https://instagram.com/p/Fixture/"), SimpleNamespace(get=get)
    )
    if accepted:
        assert result.url == image and result.kind == "photo"
        assert result.headers[0][0] == "User-Agent"
    else:
        assert result is None


def test_instagram_public_embed_recovers_gallery_api_401_without_using_private_contents(
    monkeypatch, tmp_path
):
    def rejection(*_):
        raise Failure(Code.AUTH, http_status=401)

    def reject_native(_):
        pytest.fail("The verified public photo already satisfies the request")

    calls = []
    public_photo = gallery.Attachment("https://cdn.cdninstagram.com/image.jpg", "photo")

    def public_page(*_):
        calls.append("embed")
        return public_photo

    monkeypatch.setattr(media_child, "gallery_items", rejection)
    monkeypatch.setattr(media_child, "instagram_public_photo", public_page)
    monkeypatch.setattr(media_child, "youtube_dl", reject_native)
    monkeypatch.setattr(media_child, "fetch", lambda *_, **__: "image/jpeg")
    monkeypatch.setattr(media_child, "convert", lambda *_: {"kind": "photo"})
    request = {"url": "https://instagram.com/p/Fixture/", "output": "auto", "limit": 10, "budget": 20}
    assert media_child.process(request, tmp_path, Config(_env_file=None))["files"] == [{"kind": "photo"}]
    assert calls == ["embed"]


@pytest.mark.parametrize(
    "iframe",
    [
        "https://player.vimeo.com/video/42?app_id=123",
        "https://player.vimeo.com/video/42?h=private",
        "https://player.vimeo.com/video/43",
        "https://example.org/video/42",
    ],
)
def test_vimeo_public_embed_only_accepts_the_same_public_video(iframe):
    @contextmanager
    def get(*_, **__):
        data = {"type": "video", "title": "Public fixture", "html": f'<iframe src="{iframe}"></iframe>'}
        yield SimpleNamespace(status_code=200, iter_content=lambda _: [json.dumps(data).encode()])

    player = gallery.vimeo_public_player(normalize("https://vimeo.com/42"), SimpleNamespace(get=get))
    assert player == ("https://player.vimeo.com/video/42" if "app_id" in iframe else None)


def test_vimeo_extractor_reuses_published_player_after_web_client_failure(monkeypatch, tmp_path):
    from yt_dlp.utils import ExtractorError

    requests = []

    def read(url, *, download):
        requests.append(url)
        if url == "https://vimeo.com/42":
            raise ExtractorError("The web client only works when logged-in")
        return {"id": "42", "title": "Published video", "availability": "public"}

    @contextmanager
    def native(_):
        yield SimpleNamespace(extract_info=read)

    monkeypatch.setattr(media_child, "youtube_dl", native)
    monkeypatch.setattr(media_child, "vimeo_public_player", lambda *_: "https://player.vimeo.com/video/42")
    monkeypatch.setattr(media_child, "inspect", lambda *_: {"choices": []})
    request = {"url": "https://vimeo.com/42", "output": "inspect", "limit": 10, "budget": 20}
    assert media_child.process(request, tmp_path, Config(_env_file=None))["choices"] == []
    assert requests == ["https://vimeo.com/42", "https://player.vimeo.com/video/42"]


def test_snapshot_403_rechecks_metadata_before_refreshing_media(monkeypatch, tmp_path):
    original = {"id": "fixture", "availability": "public", "variant": "fresh"}
    requests = []

    @contextmanager
    def native(_):
        def read(url, *, download):
            requests.append("metadata")
            return original

        yield SimpleNamespace(extract_info=read)

    def transfer(_, entry, *args):
        requests.append(entry["variant"])
        if entry["variant"] == "stale":
            raise Failure(Code.SOURCE_FORBIDDEN, http_status=403)
        return {"kind": "video"}

    monkeypatch.setattr(media_child, "youtube_dl", native)
    monkeypatch.setattr(media_child, "download", transfer)
    request = {
        "url": "https://www.youtube.com/watch?v=YE7VzlLtp-4",
        "output": "360",
        "limit": 10,
        "budget": 20,
        "snapshot": {"modes": ["360"], "limit": 10, "media_id": "old-file", "entry": {"variant": "stale"}},
    }
    assert media_child.process(request, tmp_path, Config(_env_file=None))["files"] == [{"kind": "video"}]
    assert requests == ["stale", "metadata", "fresh"]
