"""Frozen snapshot of the public backup-drive contract.

These tests pin the externally visible surface while the API is unified:
``/health``, ``/ready``, ``/api/tasks`` and the flag-gated gateway routes.
Only fakes are used - no Redis, Celery, secrets or network.
"""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402
import gateway_api  # noqa: E402
import gateway_store  # noqa: E402
import registry  # noqa: E402
from tests.fakes import FakeQueueProvider  # noqa: E402

API_TOKEN = "contract-test-api-token"

TASKS = [
    {
        "name": "archive_old_workspace_state",
        "payload_keys": ["dry_run", "max_age_days", "remote_folder", "retention"],
    },
    {
        "name": "sync_latest_state_to_drive",
        "payload_keys": ["dry_run", "remote_folder", "remote_name"],
    },
]

# The gateway health probe is public; every other gateway route is authenticated.
GATEWAY_PUBLIC = {("GET", "/api/gateway/health")}
GATEWAY_AUTHENTICATED = {
    ("POST", "/api/gateway/jobs"),
    ("GET", "/api/gateway/jobs"),
    ("GET", "/api/gateway/jobs/{job_id}"),
    ("GET", "/api/gateway/events"),
    ("POST", "/api/gateway/approvals"),
    ("GET", "/api/gateway/approvals/{approval_id}"),
    ("POST", "/api/gateway/approvals/{approval_id}/approve"),
    ("POST", "/api/gateway/approvals/{approval_id}/deny"),
    # Read routes added to close the GatewayClient contract drift (fail-closed
    # via executor when unconfigured; never fake data).
    ("GET", "/api/gateway/status"),
    ("GET", "/api/gateway/projects"),
    ("GET", "/api/gateway/projects/{project_id:path}"),
    ("GET", "/api/gateway/projects/{project_id:path}/status"),
    ("GET", "/api/gateway/sessions"),
    ("GET", "/api/gateway/sessions/{session_id}"),
    ("GET", "/api/gateway/sessions/{session_id}/handoff"),
    # Fronts registry (secret-free) for multi-bot identity/session resolution.
    ("GET", "/api/gateway/fronts"),
}


class _OkProvider:
    def healthcheck(self):
        return True


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.delenv("GATEWAY_ENABLED", raising=False)
    monkeypatch.delenv("GATEWAY_API_TOKEN", raising=False)
    monkeypatch.setenv("API_TOKEN", API_TOKEN)
    monkeypatch.setenv("GATEWAY_STORE", "memory")
    gateway_store.reset_store()
    queue = FakeQueueProvider()
    monkeypatch.setattr(registry, "get_queue_provider", lambda *a, **k: queue)
    monkeypatch.setattr(registry, "get_source_provider", lambda *a, **k: _OkProvider())
    monkeypatch.setattr(registry, "get_destination_provider", lambda *a, **k: _OkProvider())
    test_client = TestClient(api.app)
    test_client.queue = queue  # type: ignore[attr-defined]
    yield test_client
    gateway_store.reset_store()


def _render(path: str) -> str:
    return (
        path.replace("{job_id}", "job_contract")
        .replace("{approval_id}", "apr_contract")
        .replace("{project_id:path}", "personal/alpha")
        .replace("{session_id}", "ses_contract")
    )


def test_health_contract_is_frozen(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "service": "backup-drive"}


def test_ready_contract_shape_is_frozen(client):
    # Shape frozen; /ready now requires Bearer API_TOKEN (P0 hardening).
    response = client.get("/ready", headers={"Authorization": f"Bearer {API_TOKEN}"})

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"ready", "checks"}
    assert body["ready"] is True
    assert set(body["checks"]) == {"queue", "source", "destination"}
    assert body["checks"] == {"queue": True, "source": True, "destination": True}


def test_api_tasks_contract_is_frozen(client):
    # Shape frozen; introspection now requires Bearer API_TOKEN (P0 hardening).
    response = client.get("/api/tasks", headers={"Authorization": f"Bearer {API_TOKEN}"})

    assert response.status_code == 200
    assert response.json()["tasks"] == TASKS


def test_gateway_route_surface_is_frozen():
    surface = {
        (method, route.path)
        for route in gateway_api.router.routes
        for method in (getattr(route, "methods", None) or ())
    }

    assert surface == GATEWAY_PUBLIC | GATEWAY_AUTHENTICATED


@pytest.mark.parametrize("method,path", sorted(GATEWAY_AUTHENTICATED))
def test_gateway_authenticated_routes_are_disabled_with_flag_off(client, method, path):
    response = client.request(
        method,
        _render(path),
        headers={"Authorization": f"Bearer {API_TOKEN}"},
        json={} if method == "POST" else None,
    )

    assert response.status_code == 503, (method, path, response.text)
    body = response.json()
    assert body["error"] == "gateway_disabled"
    assert "schema_version" in body


def test_gateway_health_reports_disabled_without_secrets(client):
    response = client.get("/api/gateway/health")

    assert response.status_code == 200
    body = response.json()
    assert body["gateway"]["enabled"] is False
    assert API_TOKEN not in response.text


def test_gateway_health_reports_enabled_without_secrets(client, monkeypatch):
    monkeypatch.setenv("GATEWAY_ENABLED", "1")
    gateway_store.reset_store()

    response = client.get("/api/gateway/health")

    assert response.status_code == 200
    body = response.json()
    assert body["gateway"]["enabled"] is True
    assert body["gateway"]["store"] == "ok"
    assert API_TOKEN not in response.text
