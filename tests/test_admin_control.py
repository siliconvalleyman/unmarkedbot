"""Unit tests for the safety and reporting invariants of the owner dashboard."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from unmarked.admin_views import diagnostic, sample_status
from unmarked.config import Config
from unmarked.diagnostics import Trace
from unmarked.monitor import Monitor, utilization
from unmarked.repository import now
from unmarked.resources import Resources
from unmarked.timing import phase


def test_missing_admin_id_ignores_legacy_environment(monkeypatch):
    monkeypatch.delenv("ADMIN_USER_ID", raising=False)
    monkeypatch.setenv("ADMIN_IDS", "22")
    monkeypatch.setenv("OWNER_TELEGRAM_ID", "23")
    assert Config(_env_file=None).admin_user_id is None


def test_trace_and_error_view_allowlist_diagnostics():
    secret = "https://private.example/?token=secret"
    trace = Trace(stage=secret, media=secret)
    trace.add(secret, 40)
    trace.add("download", float("inf"))
    trace.add("upload", 1.25)
    try:
        with phase("download"), phase("metadata"):
            raise RuntimeError(secret)
    except RuntimeError as error:
        assert getattr(error, "download_stage") == "metadata"
    view = diagnostic(
        SimpleNamespace(
            diagnostics=trace.document(),
            error="network",
            platform="instagram",
            job_id="a" * 32,
            created_at=now(),
        )
    )
    assert secret not in repr(trace.document())
    assert secret not in view
    assert "1.250" in view


async def test_incident_deduplication_and_recovery():
    config = Config(_env_file=None, admin_user_id=99)
    bot = AsyncMock()
    redis = AsyncMock()
    monitor = Monitor(config, None, SimpleNamespace(redis=redis), bot)
    for _ in range(6):
        await monitor.notify("Очередь", True, "Ожидает 100 задач.")
    await monitor.notify("Очередь", None, "")
    await monitor.notify("Очередь", False, "")
    await monitor.notify("Очередь", False, "")
    await monitor.notify("Очередь", True, "")
    await monitor.notify("Очередь", True, "")
    calls = bot.send_message.await_args_list
    assert len(calls) == 2
    assert calls[0].args[0] == 99
    assert "Инцидент" in calls[0].args[1]
    assert "Восстановление" in calls[1].args[1]


def test_platform_thresholds_and_resource_sampling():
    config = Config(_env_file=None, admin_alert_min_samples=10, admin_alert_failure_percent=30)
    assert sample_status(SimpleNamespace(samples=9, failed=9, delivery=3), config) == "мало данных"
    assert sample_status(SimpleNamespace(samples=10, failed=3, delivery=3), config) == "сбои"
    assert sample_status(SimpleNamespace(samples=10, failed=2, delivery=3), config) == "в норме"
    old = Resources(2, 10, 20, 2_000_000, 1, 1_000)
    current = Resources(2, 15, 20, 4_000_000, 3, 9_000)
    assert utilization(None, old) == (None, 50, None)
    assert utilization(old, current) == (50, 75, 4_000)


@pytest.mark.parametrize(
    "value", ["", "alice", "@alice", "12,34", "12 34", "-1", "+1", "0", "1.0", "²", "9223372036854775808"]
)
def test_invalid_admin_setting_disables_access_without_breaking_startup(monkeypatch, value):
    monkeypatch.setenv("ADMIN_USER_ID", value)
    assert Config(_env_file=None).admin_user_id is None


async def test_admin_middleware_checks_actor_chat_origin_and_callback_markup():
    from aiogram.types import Update

    from unmarked.admin_auth import AdminAuthorization

    guard = AdminAuthorization()
    actor = {"id": 99, "first_name": "Owner", "username": "owner", "is_bot": False}
    bot = {"id": 22, "first_name": "Bot", "is_bot": True}
    message = {
        "message_id": 1,
        "date": 1,
        "chat": {"id": 99, "type": "private"},
        "from": bot,
        "reply_markup": {"inline_keyboard": [[{"text": "Overview", "callback_data": "a:stats"}]]},
    }
    owner = Config(_env_file=None, admin_user_id=99)

    async def allowed(payload, config=owner):
        handler = AsyncMock()
        update = Update.model_validate({"update_id": 1, **payload})
        await guard(handler, update, {"config": config, "bot": SimpleNamespace(id=22)})
        return bool(handler.await_count)

    request = {**message, "text": "/ADMIN", "from": actor}
    assert await allowed({"message": request})
    assert not await allowed({"message": request}, Config(_env_file=None, admin_user_id="bad"))
    assert not await allowed({"message": {**request, "from": {**actor, "id": 100}}})
    assert not await allowed(
        {"message": {**request, "chat": {"id": 99, "type": "supergroup", "title": "Group"}}}
    )
    assert not await allowed({"message": {**request, "chat": {"id": 100, "type": "private"}}})
    assert not await allowed({"message": {**request, "from": {**actor, "is_bot": True}}})

    callback = {"id": "1", "chat_instance": "chat", "from": actor, "data": "a:stats", "message": message}
    assert await allowed({"callback_query": callback})
    assert not await allowed({"callback_query": {**callback, "data": "a:maintenance"}})
    assert not await allowed({"callback_query": {**callback, "from": {**actor, "id": 100}}})
    assert not await allowed({"callback_query": {**callback, "message": {**message, "from": actor}}})
    assert not await allowed(
        {"callback_query": {**callback, "message": {**message, "from": {**bot, "id": 23}}}}
    )
    assert not await allowed({"callback_query": {**callback, "message": {**message, "date": 0}}})
    assert not await allowed({"callback_query": {**callback, "message": None, "inline_message_id": "inline"}})
