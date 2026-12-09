"""WAHA webhook API: flag off, secret/HMAC, group-only, commands, idempotency."""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402
import observability  # noqa: E402
from tests.observability_fakes import FAKE_GROUP, FakeRedis  # noqa: E402

SECRET = "test-webhook-secret"


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(observability, "get_redis", lambda env=None: fake)
    return fake


@pytest.fixture
def client(monkeypatch, redis):
    monkeypatch.setenv("WAHA_ENABLED", "1")
    monkeypatch.setenv("WAHA_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("WAHA_GROUP_ID", FAKE_GROUP)
    monkeypatch.delenv("WAHA_WEBHOOK_HMAC_KEY", raising=False)
    monkeypatch.setenv("API_TOKEN", "test-api-token")
    return TestClient(api.app)


def event(**payload_overrides):
    payload = {
        "id": "evt-1",
        "from": FAKE_GROUP,
        "fromMe": False,
        "body": "mensagem",
        "timestamp": 1764700000,
    }
    payload.update(payload_overrides)
    return {"event": "message", "session": "default", "payload": payload}


def post(client, body, headers=None):
    return client.post("/api/waha/webhook", json=body, headers=headers or {"X-Webhook-Secret": SECRET})


def test_flag_off_returns_200_disabled(monkeypatch):
    monkeypatch.setenv("WAHA_ENABLED", "0")
    monkeypatch.delenv("WAHA_WEBHOOK_SECRET", raising=False)
    response = TestClient(api.app).post("/api/waha/webhook", json=event())
    assert response.status_code == 200
    assert response.json()["reason"] == "disabled"


def test_enabled_without_secret_does_not_process(monkeypatch):
    monkeypatch.setenv("WAHA_ENABLED", "1")
    monkeypatch.delenv("WAHA_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("WAHA_WEBHOOK_HMAC_KEY", raising=False)
    response = TestClient(api.app).post("/api/waha/webhook", json=event())
    assert response.status_code == 200
    assert response.json()["reason"] == "webhook_not_configured"


def test_invalid_secret_is_401(client):
    response = post(client, event(), {"X-Webhook-Secret": "wrong"})
    assert response.status_code == 401
    assert response.json()["reason"] == "invalid_signature"


def test_missing_secret_is_401(client):
    response = client.post("/api/waha/webhook", json=event())
    assert response.status_code == 401


def test_valid_group_message_recorded(client):
    response = post(client, event())
    assert response.status_code == 200
    data = response.json()
    assert data["action"] == "recorded"
    assert data["event_id"] == "evt-1"


def test_duplicate_event_is_idempotent(client):
    assert post(client, event()).status_code == 200
    second = post(client, event())
    assert second.status_code == 200
    assert second.json()["action"] == "duplicate"


def test_private_chat_is_ignored(client):
    response = post(client, event(**{"from": "operator@example.com"}))
    assert response.status_code == 200
    assert response.json()["reason"] == "not_group"


def test_own_message_is_ignored(client):
    response = post(client, event(**{"fromMe": True}))
    assert response.status_code == 200
    assert response.json()["reason"] == "from_me"


def test_non_message_event_is_ignored(client):
    body = {"event": "session.status", "payload": {"status": "WORKING"}}
    response = post(client, body)
    assert response.status_code == 200
    assert response.json()["reason"] == "event"


def test_command_is_never_executed(client):
    response = post(client, event(**{"body": "/status"}))
    assert response.status_code == 200
    assert response.json()["reason"] == "command_disabled"


def test_other_group_is_ignored(client, monkeypatch):
    monkeypatch.setenv("WAHA_GROUP_ID", "operator@example.com")
    response = post(client, event())
    assert response.status_code == 200
    assert response.json()["reason"] == "other_group"


def test_invalid_json_is_400_but_not_5xx(client):
    response = client.post(
        "/api/waha/webhook",
        content=b"{not-json",
        headers={"X-Webhook-Secret": SECRET, "Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert response.json()["reason"] == "invalid_json"


def test_invalid_payload_is_400(client):
    response = post(client, {"event": "message"})
    assert response.status_code == 400
    assert response.json()["reason"] == "invalid_payload"


def test_hmac_authentication(client, monkeypatch):
    monkeypatch.delenv("WAHA_WEBHOOK_SECRET", raising=False)
    monkeypatch.setenv("WAHA_WEBHOOK_HMAC_KEY", "hmac-key-test")
    body = json.dumps(event()).encode()
    signature = hmac.new(b"hmac-key-test", body, hashlib.sha512).hexdigest()
    response = client.post(
        "/api/waha/webhook",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Webhook-Hmac": signature,
            "X-Webhook-Hmac-Algorithm": "sha512",
        },
    )
    assert response.status_code == 200
    assert response.json()["action"] == "recorded"


def test_hmac_wrong_is_401(client, monkeypatch):
    monkeypatch.delenv("WAHA_WEBHOOK_SECRET", raising=False)
    monkeypatch.setenv("WAHA_WEBHOOK_HMAC_KEY", "hmac-key-test")
    response = client.post(
        "/api/waha/webhook",
        content=json.dumps(event()).encode(),
        headers={"Content-Type": "application/json", "X-Webhook-Hmac": "deadbeef"},
    )
    assert response.status_code == 401


def test_internal_error_never_returns_5xx(client, monkeypatch):
    def boom(_payload):
        raise RuntimeError("boom")

    monkeypatch.setattr(observability, "classify_webhook_event", boom)
    response = post(client, event())
    assert response.status_code == 200
    assert response.json()["reason"] == "internal_error"
