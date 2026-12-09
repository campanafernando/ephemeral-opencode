"""Celery wrappers are thin: same names, providers resolved at call time, tasks pure."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

celery = pytest.importorskip("celery")

import celery_app  # noqa: E402
import registry  # noqa: E402
import tasks  # noqa: E402
from tests.fakes import FakeDestinationProvider, FakeSourceProvider  # noqa: E402


def test_celery_tasks_registered_with_required_names():
    registered = celery_app.app.tasks
    assert tasks.TASK_SYNC_LATEST in registered
    assert tasks.TASK_ARCHIVE_OLD in registered


def test_celery_wrapper_calls_pure_task_with_providers(monkeypatch):
    src = FakeSourceProvider(latest_bytes=b"hello")
    dst = FakeDestinationProvider()
    monkeypatch.setattr(registry, "get_source_provider", lambda *a, **k: src)
    monkeypatch.setattr(registry, "get_destination_provider", lambda *a, **k: dst)

    out = celery_app.sync_latest_state_to_drive.apply(kwargs={"payload": {}}).get()
    assert out["ok"] is True
    assert out["task"] == tasks.TASK_SYNC_LATEST
    assert out["data"]["verified"] is True


def test_celery_archive_wrapper_applies_env_defaults(monkeypatch):
    from datetime import timedelta
    from tests.fakes import make_snapshot, utc

    now = utc(2026, 6, 1)
    snaps = [make_snapshot("1", now - timedelta(days=10)), make_snapshot("2", now)]
    src = FakeSourceProvider(snaps, bodies={"1": b"a", "2": b"b"})
    dst = FakeDestinationProvider()
    monkeypatch.setattr(registry, "get_source_provider", lambda *a, **k: src)
    monkeypatch.setattr(registry, "get_destination_provider", lambda *a, **k: dst)
    monkeypatch.setenv("WORKSPACE_MAX_AGE_DAYS", "7")
    monkeypatch.setenv("WORKSPACE_RETENTION", "14")

    out = celery_app.archive_old_workspace_state.apply(kwargs={"payload": {}}).get()
    assert out["ok"] is True
    assert out["data"]["max_age_days"] == 7.0
    assert out["data"]["retention"] == 14


def test_celery_app_json_serialization():
    assert celery_app.app.conf.task_serializer == "json"
    assert celery_app.app.conf.accept_content == ["json"]


def test_celery_registers_legacy_and_provider_neutral_tasks():
    assert "send_waha_alert" in celery_app.app.tasks
    assert "send_alert" in celery_app.app.tasks
    routes = celery_app.app.conf.task_routes
    assert routes["send_waha_alert"]["queue"] == "observability"
    assert routes["send_alert"]["queue"] == "observability"


def test_send_waha_alert_task_delivers_through_provider(monkeypatch):
    import observability

    calls = []

    def fake_process(payload, *, env=None):
        calls.append(dict(payload or {}))
        return {"ok": True, "skipped": False, "reason": "sent", "provider": "telegram"}

    monkeypatch.setattr(observability, "process_alert", fake_process)
    out = celery_app.send_waha_alert.apply(kwargs={"payload": {"alert_id": "a-1"}}).get()
    assert out["ok"] is True
    assert out["provider"] == "telegram"
    assert calls == [{"alert_id": "a-1"}]


class FakeTaskSelf:
    def __init__(self, *, retries: int = 0, max_retries: int = 3) -> None:
        self.request = SimpleNamespace(retries=retries)
        self.max_retries = max_retries
        self.retry_calls: list[dict] = []

    def retry(self, **kwargs):
        self.retry_calls.append(kwargs)
        raise RuntimeError("celery retry")


def test_notify_task_retry_settings_prefer_notify_env(monkeypatch):
    env = {
        "NOTIFY_TASK_MAX_RETRIES": "5",
        "NOTIFY_TASK_RETRY_BACKOFF": "7.5",
        "WAHA_TASK_MAX_RETRIES": "1",
        "WAHA_TASK_RETRY_BACKOFF": "1",
    }
    assert celery_app.notify_task_max_retries(env) == 5
    assert celery_app.notify_task_retry_backoff(env) == 7.5

    fallback = {"WAHA_TASK_MAX_RETRIES": "4", "WAHA_TASK_RETRY_BACKOFF": "2"}
    assert celery_app.notify_task_max_retries(fallback) == 4
    assert celery_app.notify_task_retry_backoff(fallback) == 2.0

    invalid = {"NOTIFY_TASK_MAX_RETRIES": "x", "NOTIFY_TASK_RETRY_BACKOFF": "y"}
    assert celery_app.notify_task_max_retries(invalid) == 3
    assert celery_app.notify_task_retry_backoff(invalid) == 60.0


def test_delivery_tasks_align_decorator_retry_budget():
    expected = celery_app.notify_task_max_retries()
    assert celery_app.send_waha_alert.max_retries == expected
    assert celery_app.send_alert.max_retries == expected


@pytest.mark.parametrize("reason", ["config_error", "invalid_payload"])
def test_permanent_delivery_errors_are_not_retried(monkeypatch, reason):
    import observability

    def fake_process(payload, *, env=None):
        return {"ok": False, "skipped": False, "reason": reason}

    monkeypatch.setattr(observability, "process_alert", fake_process)
    task = FakeTaskSelf()
    result = celery_app._deliver_alert(task, {"alert_id": "a-1"}, "send_alert")
    assert result["reason"] == reason
    assert task.retry_calls == []


def test_transient_delivery_errors_use_bounded_retry(monkeypatch):
    import observability

    monkeypatch.setenv("NOTIFY_TASK_MAX_RETRIES", "2")
    monkeypatch.setenv("NOTIFY_TASK_RETRY_BACKOFF", "5")

    def fake_process(payload, *, env=None):
        return {"ok": False, "skipped": False, "reason": "send_failed"}

    monkeypatch.setattr(observability, "process_alert", fake_process)
    task = FakeTaskSelf(retries=0)
    with pytest.raises(RuntimeError, match="celery retry"):
        celery_app._deliver_alert(task, {"alert_id": "a-1"}, "send_alert")
    assert task.retry_calls == [
        {"countdown": 5.0, "kwargs": {"payload": {"alert_id": "a-1"}}}
    ]
