from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer
from typing import Any, Iterator, Optional

import pytest

from config import Config
from health import MAX_NOTIFY_BODY, HealthState, Notifier, _Handler

TOKEN = "test-notify-token-not-real"
CHAT_ID = "-1001234567890"


class FakeSend:
    def __init__(self, error: Optional[Exception] = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.error = error

    def __call__(self, chat_id: str, text: str) -> str:
        if self.error:
            raise self.error
        self.calls.append((chat_id, text))
        return "1"


@pytest.fixture
def serve() -> Iterator[Any]:
    servers: list[ThreadingHTTPServer] = []

    def start(notifier: Optional[Notifier]) -> int:
        handler = type(
            "TestHandler", (_Handler,), {"state": HealthState(), "notifier": notifier}
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return int(server.server_port)

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def post(
    port: int,
    body: Any,
    *,
    token: Optional[str] = TOKEN,
    raw: Optional[bytes] = None,
) -> tuple[int, dict[str, Any]]:
    payload = raw if raw is not None else json.dumps(body).encode()
    headers = {"content-type": "application/json"}
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("POST", "/notify", body=payload, headers=headers)
        response = conn.getresponse()
        data = response.read()
        return response.status, json.loads(data)
    finally:
        conn.close()


def notifier(send: FakeSend, **overrides: Any) -> Notifier:
    values: dict[str, Any] = {
        "token": TOKEN,
        "chat_id": CHAT_ID,
        "send": send,
        "max_chars": 32,
        "dedupe_seconds": 300,
        "rate_limit": 10,
        "rate_window_seconds": 60,
    }
    values.update(overrides)
    return Notifier(**values)


def test_disabled_returns_503_and_never_sends(serve: Any) -> None:
    send = FakeSend()
    port = serve(None)
    status, body = post(port, {"text": "hello"})
    assert status == 503
    assert body["error"] == "notify_disabled"
    assert send.calls == []


def test_auth_is_required(serve: Any) -> None:
    send = FakeSend()
    port = serve(notifier(send))
    assert post(port, {"text": "hello"}, token=None)[0] == 401
    assert post(port, {"text": "hello"}, token="wrong")[0] == 401
    assert post(port, {"text": "hello"}, token="")[0] == 401
    assert send.calls == []


def test_sends_to_configured_group(serve: Any) -> None:
    send = FakeSend()
    port = serve(notifier(send))
    status, body = post(port, {"text": " handoff waiting "})
    assert status == 202
    assert body["status"] == "sent"
    assert send.calls == [(CHAT_ID, "handoff waiting")]


def test_dedupe_suppresses_repeat(serve: Any) -> None:
    send = FakeSend()
    port = serve(notifier(send))
    first, _ = post(port, {"text": "handoff", "dedupe_key": "k1"})
    second, body = post(port, {"text": "handoff", "dedupe_key": "k1"})
    assert first == 202
    assert second == 200
    assert body["status"] == "duplicate"
    assert len(send.calls) == 1
    assert post(port, {"text": "other", "dedupe_key": "k2"})[0] == 202
    assert len(send.calls) == 2


def test_dedupe_expires() -> None:
    now = [1000.0]
    send = FakeSend()
    bridge = notifier(send, dedupe_seconds=10, clock=lambda: now[0])
    assert bridge.publish("a", "k")[0] == 202
    assert bridge.publish("a", "k")[0] == 200
    now[0] += 11
    assert bridge.publish("a", "k")[0] == 202
    assert len(send.calls) == 2


def test_length_limit_rejects_without_send(serve: Any) -> None:
    send = FakeSend()
    port = serve(notifier(send, max_chars=8))
    status, body = post(port, {"text": "x" * 9})
    assert status == 400
    assert body["error"] == "text_too_long"
    assert send.calls == []


def test_rate_limit(serve: Any) -> None:
    send = FakeSend()
    port = serve(notifier(send, rate_limit=2))
    assert post(port, {"text": "one"})[0] == 202
    assert post(port, {"text": "two"})[0] == 202
    status, body = post(port, {"text": "three"})
    assert status == 429
    assert body["error"] == "rate_limited"
    assert len(send.calls) == 2


def test_send_failure_returns_503_and_releases_dedupe() -> None:
    send = FakeSend(error=RuntimeError("boom"))
    bridge = notifier(send)
    status, body = bridge.publish("a", "k")
    assert status == 503
    assert body["error"] == "send_failed"
    send.error = None
    assert bridge.publish("a", "k")[0] == 202


def test_rejects_bad_json_and_large_body(serve: Any) -> None:
    send = FakeSend()
    port = serve(notifier(send))
    assert post(port, None, raw=b"{not json")[0] == 400
    big = b'{"text":"' + b"x" * MAX_NOTIFY_BODY + b'"}'
    assert post(port, None, raw=big)[0] == 413
    assert send.calls == []


def test_config_flags_default_off_and_validate() -> None:
    assert Config.from_env({}).notify_enabled is False
    enabled = Config.from_env(
        {
            "NOTIFY_ENABLED": "1",
            "NOTIFY_TOKEN": "x",
            "HEALTH_PORT": "8080",
        }
    )
    assert enabled.notify_enabled is True
    assert enabled.notify_token == "x"
    assert "NOTIFY_TOKEN" not in enabled.validate()
    missing = Config.from_env({"NOTIFY_ENABLED": "1", "HEALTH_PORT": "8080"})
    assert "NOTIFY_TOKEN" in missing.validate()
