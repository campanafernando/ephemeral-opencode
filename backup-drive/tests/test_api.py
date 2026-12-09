"""FastAPI API: enqueues only, Bearer auth, secret-free introspection."""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402
import registry  # noqa: E402
from tests.fakes import FakeQueueProvider  # noqa: E402


@pytest.fixture
def client(monkeypatch):
    queue = FakeQueueProvider()
    monkeypatch.setattr(registry, "get_queue_provider", lambda *a, **k: queue)
    monkeypatch.setenv("API_TOKEN", "test-api-token")
    c = TestClient(api.app)
    c.queue = queue  # type: ignore[attr-defined]
    return c


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["ok"] is True


def test_ready_structure(client, monkeypatch):
    # patch source/destination health to True; queue fake is True
    monkeypatch.setattr(registry, "get_source_provider", lambda *a, **k: _OkProvider())
    monkeypatch.setattr(registry, "get_destination_provider", lambda *a, **k: _OkProvider())
    r = client.get("/ready", headers={"Authorization": "Bearer test-api-token"})
    assert r.status_code == 200
    assert r.json()["ready"] is True
    assert set(r.json()["checks"]) == {"queue", "source", "destination"}


class _OkProvider:
    def healthcheck(self):
        return True

    def describe(self):
        from core.models import ProviderInfo
        return ProviderInfo(kind="x", name="ok")


def test_api_providers_no_secrets(client, monkeypatch):
    monkeypatch.setenv("BACKUP_TOKEN", "super-secret-backup")
    monkeypatch.setenv("API_TOKEN", "test-api-token")
    r = client.get("/api/providers", headers={"Authorization": "Bearer test-api-token"})
    assert r.status_code == 200
    body = r.text
    assert "super-secret-backup" not in body
    assert "test-api-token" not in body
    data = r.json()
    assert data["selected"]["QUEUE_PROVIDER"] == "celery"
    assert data["selected"]["DESTINATION_PROVIDER"] == "gdrive"
    assert "registered" in data


def test_api_schedules(client):
    r = client.get("/api/schedules", headers={"Authorization": "Bearer test-api-token"})
    assert r.status_code == 200
    names = {s["name"] for s in r.json()["schedules"]}
    assert "sync-latest-state-daily" in names and "archive-old-workspace-daily" in names


def test_api_tasks(client):
    r = client.get("/api/tasks", headers={"Authorization": "Bearer test-api-token"})
    assert r.status_code == 200
    names = {t["name"] for t in r.json()["tasks"]}
    assert names == {"sync_latest_state_to_drive", "archive_old_workspace_state"}


def test_trigger_requires_bearer(client):
    r = client.post("/api/tasks/sync_latest_state_to_drive/trigger")
    assert r.status_code == 401
    r = client.post("/api/tasks/sync_latest_state_to_drive/trigger", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401
    assert client.queue.enqueued == []


def test_trigger_enqueues_only_and_filters_payload(client):
    r = client.post(
        "/api/tasks/archive_old_workspace_state/trigger",
        headers={"Authorization": "Bearer test-api-token"},
        json={"max_age_days": 7, "retention": 14, "dry_run": True, "evil": "x", "DELETE": "all"},
    )
    assert r.status_code == 202, r.text
    data = r.json()
    assert data["accepted"] is True
    assert data["task"] == "archive_old_workspace_state"
    assert data["job_id"]
    assert data["payload"] == {"max_age_days": 7, "retention": 14, "dry_run": True}
    assert "evil" in data["ignored_keys"] and "DELETE" in data["ignored_keys"]
    # exactly one job enqueued; nothing executed inline
    assert len(client.queue.enqueued) == 1
    job = client.queue.enqueued[0]
    assert job["task"] == "archive_old_workspace_state"
    assert job["payload"] == {"max_age_days": 7, "retention": 14, "dry_run": True}


def test_trigger_unknown_task(client):
    r = client.post("/api/tasks/rm_rf/trigger", headers={"Authorization": "Bearer test-api-token"})
    assert r.status_code == 404


def test_trigger_no_api_token_configured(client, monkeypatch):
    monkeypatch.delenv("API_TOKEN", raising=False)
    r = client.post("/api/tasks/sync_latest_state_to_drive/trigger", headers={"Authorization": "Bearer x"})
    assert r.status_code == 503


def test_trigger_sync_latest(client):
    r = client.post("/api/tasks/sync_latest_state_to_drive/trigger", headers={"Authorization": "Bearer test-api-token"}, json={})
    assert r.status_code == 202
    assert client.queue.enqueued[0]["task"] == "sync_latest_state_to_drive"
