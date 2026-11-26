import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import requests
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from requests.structures import CaseInsensitiveDict

from unmarked.config import Config
from unmarked.errors import Code, Failure
from unmarked.media_child import fetch
from unmarked.processor import make_app
from unmarked.transcode import deliver_image


async def test_tunnel_stays_open_during_one_way_download_and_reaps_idle_connections(monkeypatch):
    from unmarked import egress

    monkeypatch.setattr(egress, "IDLE_SECONDS", 0.25)
    client = asyncio.StreamReader()
    origin = asyncio.StreamReader()
    output = []
    writer = SimpleNamespace(write=output.append, drain=AsyncMock(), can_write_eof=lambda: False)
    peer = SimpleNamespace(write=lambda _: None, drain=AsyncMock(), can_write_eof=lambda: False)

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(egress.tunnel(client, writer, origin, peer))
        for _ in range(8):
            origin.feed_data(b"chunk")
            await asyncio.sleep(0.05)
        client.feed_eof()
        origin.feed_eof()
    assert b"".join(output) == b"chunk" * 8

    with pytest.raises(ExceptionGroup) as idle:
        await egress.tunnel(asyncio.StreamReader(), writer, asyncio.StreamReader(), peer)
    assert idle.value.subgroup(TimeoutError) is not None


@pytest.mark.parametrize("valid_range", [True, False])
def test_direct_transfer_resumes_only_with_matching_range_and_validator(tmp_path, valid_range):
    url = "https://media.example.org/video.mp4"
    calls = []

    class Response:
        def __init__(self, resume):
            self.url = url
            self.status_code = 206 if resume else 200
            self.headers = CaseInsensitiveDict(
                {
                    "Content-Type": "video/mp4",
                    "Content-Length": "3" if resume else "6",
                    "Accept-Ranges": "bytes",
                    "ETag": '"original"',
                }
            )
            if resume:
                self.headers["Content-Range"] = "bytes 3-5/6" if valid_range else "bytes 2-5/6"

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def iter_content(self, _):
            if self.status_code == 200:
                yield b"abc"
                raise requests.exceptions.ChunkedEncodingError()
            yield b"def"

    def request(target, *, headers, allow_redirects, **_):
        assert target == url and not allow_redirects
        calls.append(headers)
        return Response(len(calls) == 2)

    raw = tmp_path / "raw"
    if valid_range:
        assert fetch(SimpleNamespace(get=request), url, raw, 6) == "video/mp4"
        assert raw.read_bytes() == b"abcdef"
    else:
        with pytest.raises(Failure) as error:
            fetch(SimpleNamespace(get=request), url, raw, 6)
        assert error.value.code == Code.NETWORK
        assert raw.read_bytes() == b"abc"
    assert calls == [
        {"Accept-Encoding": "identity"},
        {"Accept-Encoding": "identity", "Range": "bytes=3-", "If-Range": '"original"'},
    ]


def test_original_image_quality_and_document_fallback(tmp_path):
    from PIL import Image

    png = tmp_path / "raw-png"
    Image.new("RGB", (2700, 3)).save(png, format="PNG")
    original = png.read_bytes()
    kind, path, details = deliver_image(png, tmp_path, 0, 50_000_000)
    assert kind == "document" and path.name == "media-0.png"
    assert path.read_bytes() == original and details["width"] == 2700

    jpg = tmp_path / "raw-jpg"
    Image.new("RGB", (2700, 600)).save(jpg, format="JPEG")
    original = jpg.read_bytes()
    kind, path, details = deliver_image(jpg, tmp_path, 1, 50_000_000)
    assert kind == "photo" and path.name == "media-1.jpg"
    assert path.read_bytes() == original and not jpg.exists()
    assert details == {"width": 2700, "height": 600}


def test_expired_carousel_rendition_refreshes_once_and_cleans_previous_files(monkeypatch, tmp_path):
    from PIL import Image

    from unmarked import media_child
    from unmarked.gallery import Attachment

    old_urls = ["https://cdn.example.org/first.jpg?key=old", "https://cdn.example.org/second.jpg?key=old"]
    new_urls = [url.replace("key=old", "key=new") for url in old_urls]
    renditions = iter([[Attachment(url, "photo") for url in urls] for urls in (old_urls, new_urls)])
    calls = []

    def download(_session, url, raw, _ceiling, **_):
        calls.append(url)
        if url == old_urls[1]:
            raise media_child.ExpiredRendition()
        if url == new_urls[0]:
            assert not (tmp_path / "media-0.jpg").exists()
        Image.new("RGB", (640, 480)).save(raw, "JPEG")
        return "image/jpeg"

    monkeypatch.setattr(media_child, "gallery_for", lambda *_: next(renditions))
    monkeypatch.setattr(media_child, "fetch", download)
    result = media_child.process(
        {"url": "https://instagram.com/p/case/", "output": "auto", "limit": 1_000_000, "budget": 8_000_000},
        tmp_path,
        Config(_env_file=None),
    )
    assert calls == [*old_urls, *new_urls]
    assert [item["path"] for item in result["files"]] == ["media-0.jpg", "media-1.jpg"]


async def test_redirect_resolver_validates_every_hop_and_keeps_provider_retry_after(tmp_path):
    calls = []

    async def proxy(request):
        calls.append(request.raw_path)
        path = request.rel_url.path
        if path.endswith("/initial"):
            raise web.HTTPFound("http://bit.ly/second")
        if path.endswith("/second"):
            raise web.HTTPFound("https://youtu.be/aqz-KE-bpKQ?si=tracking")
        if path.endswith("/unsafe"):
            raise web.HTTPFound("http://127.0.0.1/private.mp4")
        if path.endswith("/busy"):
            return web.Response(status=429, headers={"Retry-After": "27"})
        raise web.HTTPFound("http://bit.ly/loop")

    proxy_app = web.Application()
    proxy_app.router.add_get("/{path:.*}", proxy)
    async with TestServer(proxy_app) as upstream:
        config = Config(_env_file=None, spool=tmp_path, proxy_url=str(upstream.make_url("/")))
        async with TestClient(TestServer(make_app(config))) as client:
            for suffix, expected in (
                ("initial", {"url": "https://www.youtube.com/watch?v=aqz-KE-bpKQ"}),
                ("unsafe", {"error": "url", "retry_after": 0}),
                ("busy", {"error": "rate", "retry_after": 27, "http_status": 429}),
                ("loop", {"error": "unavailable", "retry_after": 0}),
            ):
                response = await client.post("/resolve", json={"url": f"http://bit.ly/{suffix}"})
                assert response.status == 200
                assert await response.json() == expected
            response = await client.post("/resolve", json=[])
            assert response.status == 400
    assert [path.rsplit("/", 1)[-1] for path in calls] == ["initial", "second", "unsafe", "busy", "loop"]


async def test_group_delivery_chunks_preserves_order_and_falls_back_only_on_rejection(monkeypatch):
    from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
    from aiogram.methods import SendMediaGroup

    from unmarked import worker

    method = SendMediaGroup(chat_id=1, media=[])
    items = [
        {"kind": kind, "size": 4, "id": str(i)}
        for i, kind in enumerate(["photo", "video"] * 6 + ["audio", "audio", "document"])
    ]
    job = SimpleNamespace(id="job", user_id=1, output="auto", delivered=[])
    config = Config(_env_file=None)
    repo = SimpleNamespace(
        config=config, heartbeat=AsyncMock(return_value=True), media_checkpoint=AsyncMock()
    )
    queue = SimpleNamespace(redis=None, pace_media=AsyncMock())
    test_worker = worker.Worker(config, repo, queue, None, None)
    batches = []

    async def grouped(_bot, _chat, batch, *_):
        batches.append([item["id"] for item in batch])
        if batch[0]["kind"] == "audio":
            raise TelegramBadRequest(method=method, message="unsupported media group")
        return batch

    async def single(_bot, _chat, item, *_, **__):
        batches.append([item["id"]])
        return None, item

    monkeypatch.setattr(worker, "send_group", grouped)
    monkeypatch.setattr(worker, "send_item", single)
    await test_worker.deliver_items(job, "owner", items, None, "ru")
    assert job.delivered == items
    assert [len(batch) for batch in batches] == [10, 2, 2, 1, 1, 1]
    assert repo.media_checkpoint.await_count == 4
    assert [call.args[-1] for call in queue.pace_media.await_args_list] == [10, 2, 2, 1, 1, 1]

    lost = TelegramNetworkError(method=method, message="connection lost")
    monkeypatch.setattr(worker, "send_group", AsyncMock(side_effect=lost))
    job.delivered = []
    batches.clear()
    with pytest.raises(TelegramNetworkError):
        await test_worker.deliver_items(job, "owner", items, None, "ru")
    assert not job.delivered and not batches
