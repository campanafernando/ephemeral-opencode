"""Real-router contract: every route the telegram gateway client calls must exist.

This mounts the actual FastAPI app/router (no HTTP mocks) and asserts the
client-expected routes are present. Honest answers like 503 (disabled /
executor_not_configured), 401 (auth), or 200 are acceptable; a 404 "route
missing" is the bug this test prevents (fake-green contract drift).
"""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402
import gateway_store  # noqa: E402
import registry  # noqa: E402
from tests.fakes import FakeQueueProvider  # noqa: E402

TOKEN = "contract-token"
PROJECT = "personal/alpha"
SESSION = "ses_contract123"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("GATEWAY_ENABLED", "1")
    monkeypatch.setenv("API_TOKEN", TOKEN)
    monkeypatch.setenv("GATEWAY_PROJECTS", PROJECT)
    monkeypatch.setenv("GATEWAY_STORE", "memory")
    monkeypatch.delenv("GATEWAY_EXECUTOR_URL", raising=False)
    monkeypatch.delenv("GATEWAY_EXECUTOR_TOKEN", raising=False)
    gateway_store.reset_store()
    queue = FakeQueueProvider()
    monkeypatch.setattr(registry, "get_queue_provider", lambda *a, **k: queue)
    test_client = TestClient(api.app)
    yield test_client
    gateway_store.reset_store()


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


def _assert_route_exists(response, *, method: str, path: str) -> None:
    if response.status_code == 404:
        body = {}
        try:
            body = response.json()
        except Exception:
            pass
        if body.get("detail") == "Not Found" or (
            "error" not in body and "schema_version" not in body
        ):
            raise AssertionError(
                f"route missing (router 404): {method} {path} -> {response.status_code} {body}"
            )
    assert response.status_code != 405, f"method not allowed: {method} {path}"


def test_health_route_exists(client):
    r = client.get("/api/gateway/health")
    _assert_route_exists(r, method="GET", path="/api/gateway/health")
    assert r.status_code == 200


def test_status_route_exists(client):
    r = client.get("/api/gateway/status", headers=_auth())
    _assert_route_exists(r, method="GET", path="/api/gateway/status")
    assert r.status_code in (200, 503)


def test_projects_route_exists(client):
    r = client.get("/api/gateway/projects", headers=_auth())
    _assert_route_exists(r, method="GET", path="/api/gateway/projects")
    assert r.status_code in (200, 503)


def test_project_route_exists(client):
    r = client.get(f"/api/gateway/projects/{PROJECT}", headers=_auth())
    _assert_route_exists(r, method="GET", path="/api/gateway/projects/{id}")
    assert r.status_code in (200, 403, 404, 503)


def test_project_status_route_exists(client):
    r = client.get(f"/api/gateway/projects/{PROJECT}/status", headers=_auth())
    _assert_route_exists(r, method="GET", path="/api/gateway/projects/{id}/status")
    assert r.status_code in (200, 403, 404, 503)


def test_sessions_route_exists(client):
    r = client.get("/api/gateway/sessions", headers=_auth())
    _assert_route_exists(r, method="GET", path="/api/gateway/sessions")
    assert r.status_code in (200, 503)


def test_session_route_exists(client):
    r = client.get(f"/api/gateway/sessions/{SESSION}", headers=_auth())
    _assert_route_exists(r, method="GET", path="/api/gateway/sessions/{id}")
    assert r.status_code in (200, 404, 503)


def test_session_handoff_route_exists(client):
    r = client.get(f"/api/gateway/sessions/{SESSION}/handoff", headers=_auth())
    _assert_route_exists(r, method="GET", path="/api/gateway/sessions/{id}/handoff")
    assert r.status_code in (200, 404, 503)


def test_jobs_routes_exist(client):
    r = client.get("/api/gateway/jobs", headers=_auth())
    _assert_route_exists(r, method="GET", path="/api/gateway/jobs")
    assert r.status_code == 200
    r2 = client.get("/api/gateway/jobs/job_missing", headers=_auth())
    _assert_route_exists(r2, method="GET", path="/api/gateway/jobs/{id}")
    assert r2.status_code in (200, 404)


def test_events_route_exists(client):
    r = client.get("/api/gateway/events", headers=_auth())
    _assert_route_exists(r, method="GET", path="/api/gateway/events")
    assert r.status_code == 200


def test_approvals_routes_exist(client):
    body = {
        "scope": "session:prompt",
        "project_id": PROJECT,
        "session_id": SESSION,
        "requested_by": "telegram:user:abc",
    }
    r = client.post("/api/gateway/approvals", headers=_auth(), json=body)
    _assert_route_exists(r, method="POST", path="/api/gateway/approvals")
    assert r.status_code in (201, 503)

    r2 = client.post(
        "/api/gateway/approvals/apr_missing/approve",
        headers=_auth(),
        json={"nonce": "x"},
    )
    _assert_route_exists(r2, method="POST", path="/api/gateway/approvals/{id}/approve")
    assert r2.status_code in (200, 403, 404, 409, 410)

    r3 = client.post(
        "/api/gateway/approvals/apr_missing/deny",
        headers=_auth(),
        json={"nonce": "x"},
    )
    _assert_route_exists(r3, method="POST", path="/api/gateway/approvals/{id}/deny")
    assert r3.status_code in (200, 403, 404, 409, 410)


def test_status_requires_auth(client):
    r = client.get("/api/gateway/status")
    _assert_route_exists(r, method="GET", path="/api/gateway/status")
    assert r.status_code == 401


def test_read_routes_disabled_when_flag_off(monkeypatch):
    monkeypatch.setenv("GATEWAY_ENABLED", "0")
    monkeypatch.setenv("API_TOKEN", TOKEN)
    monkeypatch.setenv("GATEWAY_STORE", "memory")
    gateway_store.reset_store()
    c = TestClient(api.app)
    for path in [
        "/api/gateway/status",
        "/api/gateway/projects",
        f"/api/gateway/projects/{PROJECT}/status",
        f"/api/gateway/sessions",
        f"/api/gateway/sessions/{SESSION}/handoff",
    ]:
        r = c.get(path, headers=_auth())
        assert r.status_code == 503, (path, r.status_code, r.text)
        assert r.json().get("error") == "gateway_disabled"
