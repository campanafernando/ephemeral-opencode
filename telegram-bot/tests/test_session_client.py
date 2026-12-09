from __future__ import annotations

import json

import httpx
import pytest

from session_client import SessionBridgeClient, SessionBridgeError

BASE = "http://opencode.internal:8788"
TOKEN = "test-session-token"


def client(handler):
    return SessionBridgeClient(
        BASE,
        TOKEN,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_session_client_reads_and_sends_bearer():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request):
        seen.append(request)
        if request.url.path == "/health":
            return httpx.Response(200, json={"ok": True, "read_only": True})
        if request.url.path == "/v1/sessions":
            return httpx.Response(200, json={"data": [{"id": "ses_1", "title": "Work"}]})
        if request.url.path == "/v1/sessions/ses_1":
            return httpx.Response(200, json={"id": "ses_1", "title": "Work"})
        if request.url.path == "/v1/sessions/ses_1/handoff":
            return httpx.Response(200, json={"session_id": "ses_1", "summary": "done"})
        return httpx.Response(404, json={"error": "not_found"})

    bridge = client(handler)
    assert bridge.health()["ok"] is True
    assert bridge.list_sessions()[0]["id"] == "ses_1"
    assert bridge.session("ses_1")["title"] == "Work"
    assert bridge.handoff("ses_1")["summary"] == "done"
    assert seen and all(request.headers["authorization"] == f"Bearer {TOKEN}" for request in seen)
    assert all(TOKEN not in str(request.url) for request in seen)


def test_session_client_errors_are_sanitized():
    def handler(request: httpx.Request):
        return httpx.Response(503, json={"error": "upstream_unavailable", "secret": "x"})

    bridge = client(handler)
    with pytest.raises(SessionBridgeError) as exc:
        bridge.list_sessions()
    assert exc.value.kind == "unavailable"
    assert "secret" not in str(exc.value)
    assert TOKEN not in repr(exc.value)


def test_session_client_requires_configuration():
    bridge = SessionBridgeClient("", TOKEN)
    with pytest.raises(SessionBridgeError) as exc:
        bridge.health()
    assert exc.value.kind == "not_configured"


def test_session_client_timeout_is_kind():
    def handler(request: httpx.Request):
        raise httpx.ReadTimeout("timeout", request=request)

    bridge = client(handler)
    with pytest.raises(SessionBridgeError) as exc:
        bridge.list_sessions()
    assert exc.value.kind == "timeout"
