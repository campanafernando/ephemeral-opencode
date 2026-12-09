"""Gateway P1a API: additive, flag-gated and fake-backed."""

from __future__ import annotations

import json

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402
import gateway_store  # noqa: E402
import registry  # noqa: E402
from tests.fakes import FakeQueueProvider  # noqa: E402

TOKEN = "gateway-test-token"
JOB = {
    "kind": "repo_read",
    "project_id": "personal/alpha",
    "scope": "repo:read",
    "params": {"include_status": True, "include_diff": False},
    "idempotency_key": "idem:test:0000000000000001",
    "requested_by": "telegram:user:abc",
}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("GATEWAY_ENABLED", "1")
    monkeypatch.setenv("API_TOKEN", TOKEN)
    monkeypatch.setenv("BACKUP_TOKEN", "a-different-backup-token")
    monkeypatch.setenv("GATEWAY_PROJECTS", "personal/alpha")
    monkeypatch.setenv("GATEWAY_STORE", "memory")
    gateway_store.reset_store()
    queue = FakeQueueProvider()
    monkeypatch.setattr(registry, "get_queue_provider", lambda *a, **k: queue)
    test_client = TestClient(api.app)
    test_client.queue = queue  # type: ignore[attr-defined]
    test_client.store = gateway_store.get_store()  # type: ignore[attr-defined]
    yield test_client
    gateway_store.reset_store()


def _headers(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_flag_off_returns_503(monkeypatch):
    monkeypatch.setenv("GATEWAY_ENABLED", "0")
    monkeypatch.setenv("API_TOKEN", TOKEN)
    gateway_store.reset_store()
    c = TestClient(api.app)
    assert c.post("/api/gateway/jobs", headers=_headers(), json=JOB).status_code == 503
    health = c.get("/api/gateway/health")
    assert health.status_code == 200
    assert health.json()["gateway"]["enabled"] is False


def test_auth_and_backup_token_rejected(client):
    assert client.post("/api/gateway/jobs", json=JOB).status_code == 401
    assert client.post("/api/gateway/jobs", headers=_headers("wrong"), json=JOB).status_code == 401
    assert client.post(
        "/api/gateway/jobs",
        headers=_headers("a-different-backup-token"),
        json=JOB,
    ).status_code == 401
    assert client.queue.enqueued == []


def test_create_job_is_idempotent_and_enqueues(client):
    first = client.post("/api/gateway/jobs", headers=_headers(), json=JOB)
    assert first.status_code == 202, first.text
    body = first.json()
    assert body["status"] == "queued"
    assert body["job_id"].startswith("job_")
    assert len(client.queue.enqueued) == 1
    enqueued = client.queue.enqueued[0]
    assert enqueued["task"] == "gateway.repo_read"
    assert enqueued["queue"] == "gateway"
    assert enqueued["payload"]["job_id"] == body["job_id"]

    replay = client.post("/api/gateway/jobs", headers=_headers(), json=JOB)
    assert replay.status_code == 200
    assert replay.json()["deduplicated"] is True
    assert replay.json()["job_id"] == body["job_id"]
    assert len(client.queue.enqueued) == 1

    changed = dict(JOB, params={"include_status": False})
    conflict = client.post("/api/gateway/jobs", headers=_headers(), json=changed)
    assert conflict.status_code == 409


def test_job_scope_and_project_validation(client):
    exec_job = dict(JOB, scope="session:prompt")
    assert client.post("/api/gateway/jobs", headers=_headers(), json=exec_job).status_code == 403
    missing = dict(JOB, project_id="personal/other")
    assert client.post("/api/gateway/jobs", headers=_headers(), json=missing).status_code == 404
    traversal = dict(JOB, project_id="../etc")
    assert client.post("/api/gateway/jobs", headers=_headers(), json=traversal).status_code == 404
    assert client.queue.enqueued == []


def test_get_and_list_jobs_and_events(client):
    created = client.post("/api/gateway/jobs", headers=_headers(), json=JOB).json()
    job = client.get(f"/api/gateway/jobs/{created['job_id']}", headers=_headers())
    assert job.status_code == 200
    assert job.json()["job"]["job_id"] == created["job_id"]
    assert "idempotency_key_hash" not in job.text

    listing = client.get("/api/gateway/jobs", headers=_headers())
    assert listing.status_code == 200
    assert listing.json()["items"][0]["job_id"] == created["job_id"]

    events = client.get("/api/gateway/events", headers=_headers())
    assert events.status_code == 200
    assert events.json()["events"][0]["type"] == "job.queued"
    assert events.json()["next_since"] == "1"


def test_approval_nonce_is_returned_once_and_not_in_get(client):
    body = {
        "scope": "session:prompt",
        "project_id": "personal/alpha",
        "session_id": "ses_abc123",
        "params": {"prompt_sha256": "sha256:abc"},
        "requested_by": "telegram:user:abc",
    }
    created = client.post("/api/gateway/approvals", headers=_headers(), json=body)
    assert created.status_code == 201, created.text
    data = created.json()
    nonce = data["nonce"]
    assert nonce and "nonce_hash" not in data
    approval_id = data["approval_id"]

    fetched = client.get(f"/api/gateway/approvals/{approval_id}", headers=_headers())
    assert fetched.status_code == 200
    assert "nonce" not in fetched.text
    assert "nonce_hash" not in fetched.text

    wrong = client.post(
        f"/api/gateway/approvals/{approval_id}/approve",
        headers=_headers(),
        json={"nonce": "wrong"},
    )
    assert wrong.status_code == 403
    approved = client.post(
        f"/api/gateway/approvals/{approval_id}/approve",
        headers=_headers(),
        json={"nonce": nonce, "approver": "operator"},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["approval"]["status"] == "approved"
    again = client.post(
        f"/api/gateway/approvals/{approval_id}/deny",
        headers=_headers(),
        json={"nonce": nonce, "approver": "operator"},
    )
    assert again.status_code == 409
    events = client.get("/api/gateway/events", headers=_headers()).json()["events"]
    assert any(event["type"] == "approval.approved" for event in events)
    assert nonce not in json.dumps(events)


def test_approval_requires_execute_scope_and_allowlisted_project(client):
    bad_scope = {
        "scope": "repo:read",
        "project_id": "personal/alpha",
        "requested_by": "telegram:user:abc",
    }
    assert client.post("/api/gateway/approvals", headers=_headers(), json=bad_scope).status_code == 422
    bad_project = dict(bad_scope, scope="session:prompt", project_id="personal/other")
    assert client.post("/api/gateway/approvals", headers=_headers(), json=bad_project).status_code == 404


def test_health_reports_gateway_without_secrets(client):
    response = client.get("/api/gateway/health")
    assert response.status_code == 200
    text = response.text
    assert TOKEN not in text
    assert response.json()["gateway"]["enabled"] is True
    assert response.json()["gateway"]["store"] == "ok"
