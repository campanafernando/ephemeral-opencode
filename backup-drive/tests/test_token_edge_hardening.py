"""P0 token/edge hardening: docs off, /ready auth, minimal public /health."""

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
    monkeypatch.setattr(registry, "get_source_provider", lambda *a, **k: _Ok())
    monkeypatch.setattr(registry, "get_destination_provider", lambda *a, **k: _Ok())
    monkeypatch.setenv("API_TOKEN", "test-api-token")
    return TestClient(api.app)


class _Ok:
    def healthcheck(self):
        return True


def test_docs_and_openapi_disabled(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404, path
    assert api.app.docs_url is None
    assert api.app.openapi_url is None
    assert api.app.redoc_url is None


def test_health_public_and_minimal(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "service": "backup-drive"}


def test_ready_requires_bearer_header(client):
    assert client.get("/ready").status_code == 401
    assert client.get("/ready", headers={"Authorization": "Bearer wrong"}).status_code == 401
    r = client.get("/ready", headers={"Authorization": "Bearer test-api-token"})
    assert r.status_code == 200
    assert r.json()["ready"] is True


def test_ready_rejects_query_token(client):
    assert client.get("/ready?token=test-api-token").status_code == 401


INTROSPECTION = ("/api/providers", "/api/schedules", "/api/tasks")


@pytest.mark.parametrize("path", INTROSPECTION)
def test_introspection_requires_bearer(client, path):
    assert client.get(path).status_code == 401, path
    assert client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401, path
    assert client.get(path, params={"token": "test-api-token"}).status_code == 401, path


@pytest.mark.parametrize("path", INTROSPECTION)
def test_introspection_works_with_bearer(client, path):
    r = client.get(path, headers={"Authorization": "Bearer test-api-token"})
    assert r.status_code == 200, (path, r.text)


def test_introspection_no_token_configured_is_503(client, monkeypatch):
    monkeypatch.delenv("API_TOKEN", raising=False)
    for path in INTROSPECTION:
        assert client.get(path, headers={"Authorization": "Bearer x"}).status_code == 503, path


def test_standalone_health_ready_requires_bearer(monkeypatch):
    import health as health_mod

    monkeypatch.setenv("API_TOKEN", "test-api-token")
    assert health_mod.is_authorized(None) is False
    assert health_mod.is_authorized({}) is False
    assert health_mod.is_authorized({"Authorization": "Bearer wrong"}) is False
    assert health_mod.is_authorized({"Authorization": "test-api-token"}) is False
    assert health_mod.is_authorized({"Authorization": "Bearer test-api-token"}) is True
    monkeypatch.delenv("API_TOKEN", raising=False)
    assert health_mod.is_authorized({"Authorization": "Bearer test-api-token"}) is False


def test_production_forces_docs_off(monkeypatch):
    for k in ("ENVIRONMENT", "APP_ENV", "NODE_ENV"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("BACKUP_DRIVE_ENABLE_DOCS", "1")
    assert api._is_production() is True
    assert api._docs_enabled() is False  # production wins over the local flag
    monkeypatch.setenv("ENVIRONMENT", "development")
    assert api._is_production() is False
    assert api._docs_enabled() is True  # local opt-in still works off-prod
