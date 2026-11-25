import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from aiohttp import ClientSession, ClientTimeout

from unmarked.config import Config
from unmarked.telegram_io import bot_for, send_item

pytestmark = pytest.mark.live


async def test_live_media_and_optional_telegram_delivery():
    endpoint = os.getenv("LIVE_PROCESSOR_URL")
    raw = os.getenv("LIVE_CASES")
    if not endpoint or not raw:
        pytest.skip("Set LIVE_PROCESSOR_URL and LIVE_CASES to authorized live fixtures")
    cases = json.loads(raw)
    assert cases, "At least one live fixture is required"
    spool = Path(os.getenv("LIVE_SPOOL", "spool")).resolve()
    chat = os.getenv("LIVE_TELEGRAM_CHAT_ID")
    bot = bot_for(Config()) if chat else None
    try:
        async with ClientSession(timeout=ClientTimeout(total=400)) as http:
            for case in cases:
                output = case.get("output", "auto")
                limit = case.get("limit", 25_000_000)
                attempts = []

                async def process(selection):
                    attempt = uuid4().hex
                    url = f"{endpoint.rstrip('/')}/attempt/{attempt}"
                    attempts.append(url)
                    async with http.post(
                        url, json={"url": case["url"], "output": selection, "limit": limit}
                    ) as r:
                        result = await r.json()
                        assert r.status == 200 and "error" not in result, result.get("error")
                        assert result["media_id"]
                        return result, spool / attempt

                try:
                    result, folder = await process(output)
                    if output == "inspect":
                        assert result["title"] and result["duration"] > 0 and result["choices"]
                        follow = case.get("follow")
                        if not follow:
                            continue
                        options = [item["key"] for item in result["choices"]]
                        selection = next(
                            (key for key in ("360", "480", "720", "1080") if key in options), None
                        )
                        if follow != "video":
                            selection = follow if follow in options else None
                        assert selection, f"Requested follow-up format unavailable in {options}"
                        result, folder = await process(selection)
                    assert result["files"]
                    for item in result["files"]:
                        assert (folder / item["path"]).stat().st_size == item["size"]
                        if case.get("kind"):
                            assert item["kind"] == case["kind"]
                        if case.get("height"):
                            assert item["height"] == case["height"]
                        if case.get("min_bytes"):
                            assert item["size"] >= case["min_bytes"]
                        if chat and bot:
                            _, uploaded = await send_item(bot, int(chat), item, folder, limit)
                            _, reused = await send_item(bot, int(chat), uploaded, None, limit)
                            assert uploaded["id"] and reused["id"]
                finally:
                    for url in attempts:
                        async with http.delete(url):
                            pass
    finally:
        if bot:
            await bot.session.close()
