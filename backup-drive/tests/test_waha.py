"""WAHA client contract: flag off, retries, redaction, HMAC."""

from __future__ import annotations

import hashlib
import hmac

import httpx
import pytest

import waha
from tests.observability_fakes import (
    FAKE_GROUP,
    SYNTHETIC_PHONE,
    TEST_API_KEY,
    FakeWahaClient,
)


def make_config(**overrides):
    values = dict(
        enabled=True,
        base_url="http://waha.mock.local",
        api_key=TEST_API_KEY,
        session="default",
        group_id=FAKE_GROUP,
        timeout=0.5,
        max_attempts=3,
        retry_backoff=0.0,
    )
    values.update(overrides)
    return waha.WahaConfig(**values)


def test_config_repr_redacts_secrets():
    cfg = make_config()
    text = repr(cfg)
    assert TEST_API_KEY not in text
    assert FAKE_GROUP not in text
    assert waha.REDACTED in text
    assert "enabled=True" in text


def test_flag_off_is_noop():
    client = FakeWahaClient()
    cfg = make_config(enabled=False)
    result = waha.send_text("hello", config=cfg, client=client)
    assert result.ok is True
    assert result.skipped is True
    assert result.reason == "flag_off"
    assert client.calls == []


def test_send_text_payload_and_header():
    client = FakeWahaClient([201])
    result = waha.send_text("alerta", config=make_config(), client=client)
    assert result.ok is True
    assert result.attempts == 1
    assert result.status_code == 201
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["url"].endswith("/api/sendText")
    assert call["headers"]["X-Api-Key"] == TEST_API_KEY
    assert call["json"]["chatId"] == FAKE_GROUP
    assert call["json"]["session"] == "default"
    assert call["json"]["text"] == "alerta"
    assert call["timeout"] == 0.5


def test_send_text_redacts_phone_before_http():
    client = FakeWahaClient([201])
    waha.send_text(f"contato {SYNTHETIC_PHONE} caiu", config=make_config(), client=client)
    sent = client.calls[0]["json"]["text"]
    assert SYNTHETIC_PHONE not in sent
    assert "<PHONE_E164>" in sent


def test_retry_on_500_then_success():
    client = FakeWahaClient([500, 201])
    result = waha.send_text("x", config=make_config(), client=client)
    assert result.ok is True
    assert result.attempts == 2
    assert len(client.calls) == 2


def test_retry_on_429_then_success():
    client = FakeWahaClient([429, 201])
    result = waha.send_text("x", config=make_config(), client=client)
    assert result.ok is True
    assert result.attempts == 2


def test_401_is_not_retried():
    client = FakeWahaClient([401])
    result = waha.send_text("x", config=make_config(), client=client, sleep=lambda _s: None)
    assert result.ok is False
    assert result.attempts == 1
    assert result.status_code == 401
    assert result.error == "http_401"
    assert len(client.calls) == 1
    assert TEST_API_KEY not in repr(result)


def test_timeout_is_bounded():
    responses = [httpx.ReadTimeout("t1"), httpx.ReadTimeout("t2"), httpx.ReadTimeout("t3")]
    client = FakeWahaClient(responses)
    sleeps: list[float] = []
    result = waha.send_text("x", config=make_config(retry_backoff=0.01), client=client, sleep=sleeps.append)
    assert result.ok is False
    assert result.attempts == 3
    assert result.error == "timeout"
    assert len(client.calls) == 3
    assert len(sleeps) == 2


def test_missing_config_does_no_io():
    client = FakeWahaClient()
    cfg = make_config(api_key="", group_id="")
    result = waha.send_text("x", config=cfg, client=client)
    assert result.ok is False
    assert result.reason == "config_error"
    assert "WAHA_API_KEY" in result.error and "WAHA_GROUP_ID" in result.error
    assert client.calls == []


def test_render_alert_redacts_details_and_keeps_timestamp():
    from datetime import datetime, timezone

    checks = [{"name": "opencode", "ok": False, "detail": f"contato {SYNTHETIC_PHONE}", "latency_ms": 3.0}]
    now = datetime(2026, 12, 2, 19, 40, tzinfo=timezone.utc)
    text = waha.render_alert("failure", checks, ["opencode"], now=now)
    assert "[OBS] FALHA" in text
    assert "2026-12-02T19:40:00Z" in text
    assert "<PHONE_E164>" in text
    assert SYNTHETIC_PHONE not in text
    assert FAKE_GROUP not in text  # group ids are internal identifiers
    # recovery wording is distinct
    assert "[OBS] OK" in waha.render_alert("recovery", [], [])


def test_hmac_sha512_contract():
    body = b'{"event":"message","payload":{"id":"evt-1"}}'
    secret = "test-hook-secret"
    signature = hmac.new(secret.encode(), body, hashlib.sha512).hexdigest()
    assert waha.verify_webhook_hmac(body, signature, secret) is True
    assert waha.verify_webhook_hmac(body, signature.upper(), secret) is True
    assert waha.verify_webhook_hmac(body, signature, "wrong") is False
    assert waha.verify_webhook_hmac(body, None, secret) is False
    assert waha.verify_webhook_hmac(body, "sha512=" + signature, secret) is True
    assert waha.verify_webhook_hmac(body, signature, secret, "sha256") is False


def test_hmac_sha256_and_invalid_algorithm():
    body = b"raw"
    secret = "s"
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert waha.verify_webhook_hmac(body, signature, secret, "sha256") is True
    with pytest.raises(waha.WahaError):
        waha.webhook_signature(body, secret, "md5x")


def test_core_redact_headers_group_and_phone(monkeypatch):
    from core.redact import redact

    monkeypatch.delenv("WAHA_GROUP_ID", raising=False)
    assert "abc123" not in redact("X-Api-Key: abc123")
    assert "abc123" not in redact("X-CDP-Token=abc123")
    # Group ids are preserved as identifiers (not mistaken for phones)...
    assert redact(FAKE_GROUP) == FAKE_GROUP
    # ...but the exact configured secret is scrubbed through the env list.
    monkeypatch.setenv("WAHA_GROUP_ID", FAKE_GROUP)
    assert FAKE_GROUP not in redact(FAKE_GROUP)
    monkeypatch.delenv("WAHA_GROUP_ID", raising=False)
    assert "<PHONE_E164>" in redact(f"telefone {SYNTHETIC_PHONE}")
    # Plain numbers/timestamps are not treated as phones without context.
    assert redact("timestamp 1764700000000") == "timestamp 1764700000000"


def test_core_redact_env_secret(monkeypatch):
    from core.redact import redact

    monkeypatch.setenv("WAHA_API_KEY", "super-waha-secret")
    monkeypatch.setenv("PANEL_PASSWORD", "super-panel-secret")
    out = redact("super-waha-secret and super-panel-secret")
    assert "super-waha-secret" not in out
    assert "super-panel-secret" not in out
