import asyncio
from types import SimpleNamespace

import pytest

from unmarked.bot import PollWindow
from unmarked.config import Config
from unmarked.media_child import snapshot
from unmarked.resources import Resources, headroom


def test_snapshot_keeps_only_anonymous_selected_transport_fields():
    entry = {
        "id": "123",
        "duration": 20,
        "formats": [
            {
                "format_id": "360",
                "url": "https://cdn.example/test.mp4",
                "protocol": "https",
                "vcodec": "h264",
                "acodec": "mp4a",
                "width": 640,
                "height": 360,
                "filesize": 800_000,
                "http_headers": {"User-Agent": "fixture", "X-Unrelated": "remove"},
            }
        ],
    }
    saved = snapshot(entry, "media", 25_000_000)
    assert saved and saved["entry"]["formats"][0]["http_headers"] == {"User-Agent": "fixture"}
    entry["formats"][0]["http_headers"]["Cookie"] = "private"
    assert not snapshot(entry, "media", 25_000_000)


def test_long_form_selection_reuses_the_inspection(monkeypatch, tmp_path):
    from unmarked import media_child
    from unmarked.config import Config

    class Extractor:
        calls = 0

        def __init__(self, params):
            self.params = params

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def extract_info(self, url, download):
            Extractor.calls += 1
            return {
                "id": "aqz-KE-bpKQ",
                "title": "Fixture",
                "duration": 20,
                "thumbnail": "https://cdn.example/preview.jpg",
                "availability": "public",
                "extractor": "youtube",
                "formats": [
                    {
                        "format_id": "18",
                        "url": "https://cdn.example/test.mp4",
                        "protocol": "m3u8_native",
                        "vcodec": "h264",
                        "acodec": "mp4a",
                        "width": 640,
                        "height": 360,
                        "filesize": 800_000,
                    }
                ],
            }

    def download(downloader, info, mode, work, index, limit, budget):
        assert mode == "360"
        assert info["formats"][0]["format_id"] == "18"
        return {"kind": "video"}

    monkeypatch.setattr(media_child, "youtube_dl", Extractor)
    monkeypatch.setattr(media_child, "download", download)
    monkeypatch.setattr(
        media_child, "fetch", lambda *args, **kwargs: pytest.fail("inspection fetched a preview")
    )
    request = {
        "url": "https://youtu.be/aqz-KE-bpKQ",
        "output": "inspect",
        "limit": 25_000_000,
        "budget": 100_000_000,
    }
    inspected = media_child.process(request, tmp_path, Config())
    selected = media_child.process(
        {**request, "output": "360", "snapshot": inspected["_snapshot"]}, tmp_path, Config()
    )
    assert Extractor.calls == 1
    assert selected["media_id"] == inspected["media_id"]
    assert "poster" not in inspected


def test_direct_transfer_reports_measured_speed_without_a_content_length(monkeypatch, tmp_path):
    from unmarked import media_child
    from unmarked.progress import TransferProgress

    class Response:
        url = "https://cdn.example/media.mp4"
        status_code = 200
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def iter_content(self, _):
            yield b"a" * 1000
            yield b"b" * 5000

    clock = iter((0.0, 0.5, 2.0))
    monkeypatch.setattr(media_child.time, "monotonic", lambda: next(clock))
    session = SimpleNamespace(get=lambda *args, **kwargs: Response())
    progress = tmp_path / "progress"
    media_child.fetch(session, Response.url, tmp_path / "media", 100_000, progress=progress)
    assert TransferProgress.decode(progress.read_bytes()) == TransferProgress(bytes_per_second=3000)
    assert TransferProgress.decode(b"21") == TransferProgress(percent=21)
    assert TransferProgress.decode(b"-1").preparing
    assert not progress.with_suffix(".tmp").exists()


async def test_polling_preserves_chat_order_and_retries_only_unfinished_updates():
    events = []
    failed_once = False

    async def feed(bot, update):
        nonlocal failed_once
        events.append(update.update_id)
        if update.update_id == 2 and not failed_once:
            failed_once = True
            raise OSError("one temporary failure")

    def update(id_, chat):
        return SimpleNamespace(update_id=id_, message=SimpleNamespace(chat=SimpleNamespace(id=chat)))

    class Dispatcher:
        feed_update = staticmethod(feed)

        def __getitem__(self, key):
            return Config(_env_file=None, update_concurrency=4)

    window = PollWindow(Dispatcher(), None)
    updates = [update(1, 1), update(2, 2), update(3, 1), update(4, 2)]
    window.add(updates)
    await asyncio.gather(*(task for _, task in window.pending.values()))
    with pytest.raises(OSError):
        await window.acknowledge()
    assert window.offset == 2 and set(window.pending) == {3}
    await window.acknowledge()
    assert window.offset == 2
    assert events.index(1) < events.index(3) and 4 not in events
    window.add(updates[1:])
    await asyncio.gather(*(task for _, task in window.pending.values()))
    await window.acknowledge()
    assert window.offset == 5 and not window.pending
    assert events.count(3) == 1 and events.index(2) < events.index(4)


async def test_active_attempt_deleted_after_cancellation(monkeypatch, tmp_path):
    from aiohttp.test_utils import TestClient, TestServer

    from unmarked import processor

    ready, resume = asyncio.Event(), asyncio.Event()
    attempt = "a" * 32

    async def child(request, path, config):
        (path / "media-0.mp4").write_bytes(b"fixture")
        ready.set()
        await resume.wait()
        return {"files": [{"path": "media-0.mp4"}]}

    monkeypatch.setattr(processor, "run_child", child)
    app = processor.make_app(
        Config(
            _env_file=None,
            spool=tmp_path,
            disk_reserve_mb=0,
            spool_budget_mb=128,
            processor_concurrency=1,
        )
    )
    async with TestClient(TestServer(app)) as client:
        endpoint = f"/attempt/{attempt}"
        post = asyncio.create_task(
            client.post(
                endpoint,
                json={"url": "https://youtu.be/aqz-KE-bpKQ", "output": "auto", "limit": 25_000_000},
            )
        )
        await asyncio.wait_for(ready.wait(), timeout=3)
        async with client.delete(endpoint) as response:
            assert response.status == 204
        assert (tmp_path / attempt).is_dir()
        resume.set()
        response = await asyncio.wait_for(post, timeout=3)
        assert response.status == 200
        assert not (tmp_path / attempt).exists()


@pytest.mark.parametrize(
    "url",
    [
        "https://www.instagram.com/p/fixture/",
        "https://www.tiktok.com/@name/photo/123456789",
        "https://www.facebook.com/users/videos/123456789",
        "https://www.pinterest.com/pin/123456789/",
    ],
)
def test_public_gallery_can_deliver_renditions_without_second_extraction(monkeypatch, tmp_path, url):
    from unmarked import media_child
    from unmarked.gallery import Attachment

    def reject(*args, **kwargs):
        pytest.fail("A gallery rendition should avoid secondary extraction")

    items = [Attachment("https://cdn.example/public.mp4", "video")]
    monkeypatch.setattr(media_child, "gallery_for", lambda *args: items)
    monkeypatch.setattr(media_child, "youtube_dl", reject)
    monkeypatch.setattr(media_child, "fetch", lambda *args, **kwargs: "video/mp4")
    monkeypatch.setattr(media_child, "convert", lambda *args: {"kind": args[2]})
    result = media_child.process(
        {
            "url": url,
            "output": "auto",
            "limit": 25_000_000,
            "budget": 128_000_000,
        },
        tmp_path,
        Config(_env_file=None),
    )
    assert result["files"] == [{"kind": "video"}]


@pytest.mark.parametrize("status", [401, 403, 429])
def test_gallery_preserves_provider_access_and_rate_limit_failures(monkeypatch, status):
    from gallery_dl import exception, extractor

    from unmarked import gallery
    from unmarked.errors import Code, Failure
    from unmarked.urls import normalize

    class Rejected:
        subcategory = "post"

        def __iter__(self):
            response = SimpleNamespace(status_code=status)
            raise exception.HttpError("provider response", response)

    monkeypatch.setattr(extractor, "find", lambda _: Rejected())
    with pytest.raises(Failure) as rejected:
        gallery.gallery_items(normalize("https://www.instagram.com/p/fixture/"), "http://proxy.test", 1)
    assert rejected.value.code == {401: Code.AUTH, 403: Code.SOURCE_FORBIDDEN, 429: Code.RATE}[status]
    assert rejected.value.http_status == status


def test_tiktok_single_rendition_can_follow_a_native_format_failure(monkeypatch, tmp_path):
    from unmarked import media_child
    from unmarked.errors import Code, Failure
    from unmarked.gallery import Attachment

    attempts = []

    def native(_):
        attempts.append("native")
        raise Failure(Code.FORMAT)

    def gallery(*_):
        attempts.append("gallery")
        return [Attachment("https://cdn.example/public.mp4", "video")]

    monkeypatch.setattr(media_child, "youtube_dl", native)
    monkeypatch.setattr(media_child, "gallery_for", gallery)
    monkeypatch.setattr(media_child, "fetch", lambda *args, **kwargs: "video/mp4")
    monkeypatch.setattr(media_child, "convert", lambda *args: {"kind": args[2]})
    result = media_child.process(
        {"url": "https://www.tiktok.com/@name/video/123456789", "output": "auto", "limit": 5, "budget": 10},
        tmp_path,
        Config(_env_file=None),
    )
    assert result["files"] == [{"kind": "video"}]
    assert attempts == ["native", "gallery"]


def test_resource_ceiling_reduces_admission_when_constrained():
    previous = Resources(2, 100_000_000, 300_000_000, 0, 10)
    current = Resources(2, 280_000_000, 300_000_000, 3_900_000, 12)
    assert headroom(previous, current, 4, 2) == 1
    assert headroom(None, previous, 4, 2) == 3
    initial = Resources(2, None, None, None, 10, 0)
    busy = Resources(2, None, None, None, 12, 1_990_000)
    assert headroom(initial, busy, 4, 3, bandwidth=1_000_000) == 2


async def test_egress_shares_dns_and_staggers_failed_address(monkeypatch):
    import socket

    from unmarked import egress

    resolutions = 0
    entered = asyncio.Event()
    released = asyncio.Event()

    async def resolve(host, port):
        nonlocal resolutions
        resolutions += 1
        entered.set()
        await released.wait()
        return [(socket.AF_INET6, "2606:4700::1111"), (socket.AF_INET, "1.1.1.1")]

    cancelled = asyncio.Event()

    async def open_connection(address, port, *, family):
        if family == socket.AF_INET6:
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        return address, SimpleNamespace(close=lambda: None)

    monkeypatch.setattr(egress, "resolve_public", resolve)
    monkeypatch.setattr(asyncio, "open_connection", open_connection)
    cache = egress.DNSCache()
    first = asyncio.create_task(cache.get("fixture.example", 443))
    await entered.wait()
    second = asyncio.create_task(cache.get("fixture.example", 443))
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    released.set()
    assert len(await second) == 2
    async with asyncio.timeout(1):
        address, _ = await egress.connect_public("fixture.example", 443, cache)
    assert address == "1.1.1.1" and cancelled.is_set()
    assert resolutions == 1 and cache.hits == 1


async def test_egress_never_caches_mixed_public_and_private_dns_answers(monkeypatch):
    import socket

    from unmarked.egress import DNSCache

    calls = 0

    async def resolve(*args, **kwargs):
        nonlocal calls
        calls += 1
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))
            for address in ("1.1.1.1", "127.0.0.1")
        ]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    cache = DNSCache()
    for _ in range(2):
        with pytest.raises(ValueError, match="destination refused"):
            await cache.get("fixture.example", 443)
    assert calls == 2 and not cache.entries


def test_direct_muxed_rendition_and_single_transport_fallback(monkeypatch, tmp_path):
    from unmarked import media_child
    from unmarked.errors import Code, Failure
    from unmarked.formats import choices

    video = {"vcodec": "h264", "acodec": "mp4a", "height": 360, "width": 640, "fps": 30}
    entry = {
        "formats": [
            {**video, "format_id": "segmented", "protocol": "m3u8_native", "tbr": 500},
            {**video, "format_id": "direct", "protocol": "https", "tbr": 450},
        ]
    }
    assert choices(entry)[0].video == "direct"
    attempts = []

    def fetch(ydl, info, formats, option, *args):
        attempts.append(option.video)
        if option.video == "direct":
            raise Failure(Code.NETWORK)

    monkeypatch.setattr(media_child, "get_stream", fetch)
    monkeypatch.setattr(media_child, "convert", lambda *args: {"kind": "video"})
    assert media_child.download(None, entry, "360", tmp_path, 0, 50_000_000, 100_000_000)["kind"] == "video"
    assert attempts == ["direct", "segmented"]
