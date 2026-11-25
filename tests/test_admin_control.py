"""Unit tests for the safety and reporting invariants of the owner dashboard."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from unmarked.admin_views import diagnostic, sample_status
from unmarked.config import Config
from unmarked.diagnostics import Trace
from unmarked.monitor import Monitor, utilization
from unmarked.repository import now
from unmarked.resources import Resources
from unmarked.timing import phase


def test_owner_is_single_numeric_id_even_with_legacy_configuration():
    assert Config(_env_file=None, owner_telegram_id=21, admin_ids="22, 23").admins == {21}
    assert Config(_env_file=None, admin_ids="22, 23").admins == set()
    assert Config(_env_file=None, admin_ids="22").admins == {22}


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
    config = Config(_env_file=None, owner_telegram_id=99)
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
