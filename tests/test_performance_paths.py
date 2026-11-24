from types import SimpleNamespace

from unmarked.bot import process_updates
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
                "availability": "public",
                "extractor": "youtube",
                "formats": [
                    {
                        "format_id": "18",
                        "url": "https://cdn.example/test.mp4",
                        "protocol": "https",
                        "vcodec": "h264",
                        "acodec": "mp4a",
                        "width": 640,
                        "height": 360,
                        "filesize": 800_000,
                    }
                ],
            }

    def download(downloader, info, mode, work, index, limit):
        assert mode == "360"
        assert info["formats"][0]["format_id"] == "18"
        return {"kind": "video"}

    monkeypatch.setattr(media_child, "YoutubeDL", Extractor)
    monkeypatch.setattr(media_child, "download", download)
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

    dp = SimpleNamespace(feed_update=feed)
    completed: set[int] = set()
    updates = [update(1, 1), update(2, 2), update(3, 1), update(4, 2)]
    offset, error = await process_updates(dp, None, updates, completed, 4)
    assert offset == 2 and isinstance(error, OSError) and completed == {3}
    assert events.index(1) < events.index(3) and 4 not in events
    assert await process_updates(dp, None, updates[1:], completed, 4) == (5, None)
    assert events.count(3) == 1 and events.index(2) < events.index(4)


def test_resource_ceiling_reduces_admission_when_constrained():
    previous = Resources(2, 100_000_000, 300_000_000, 0, 10)
    current = Resources(2, 280_000_000, 300_000_000, 3_900_000, 12)
    assert headroom(previous, current, 4, 2) == 1
    assert headroom(None, previous, 4, 2) == 3
    initial = Resources(2, None, None, None, 10, 0)
    busy = Resources(2, None, None, None, 12, 1_990_000)
    assert headroom(initial, busy, 4, 3, bandwidth=1_000_000) == 2
