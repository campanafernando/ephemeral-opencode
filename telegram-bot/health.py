"""Optional HTTP health endpoint for Railway/Docker checks.

Long polling does not need an inbound port.  Set ``HEALTH_PORT`` (for example
``8080``) to expose ``/health`` and ``/ready`` on the container's internal
network.  With ``HEALTH_PORT=0`` the bot is supervised by logs/process state
only.  No secrets or chat data are returned.

``POST /notify`` is off unless ``NOTIFY_ENABLED=1`` and a ``NOTIFY_TOKEN`` is
set.  It forwards a short text to ``TELEGRAM_GROUP_ID`` through the bot's
existing Telegram client with a constant-time bearer check, a dedupe TTL and a
per-process rate limit.  Request text and chat ids are never logged.
"""

from __future__ import annotations

import hmac
import json
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Optional, Tuple

LOGGER = logging.getLogger("telegram_bot.notify")
MAX_NOTIFY_BODY = 8 * 1024
MAX_DEDUPE_KEY_CHARS = 200


@dataclass
class HealthState:
    started_at: float = field(default_factory=time.time)
    last_poll_ok_at: float = 0.0
    last_update_at: float = 0.0
    polling: bool = False
    stopping: bool = False
    fatal: str = ""

    def ready(self, max_age_seconds: float = 120.0) -> bool:
        if self.stopping or self.fatal:
            return False
        if not self.polling and self.last_poll_ok_at == 0.0:
            return False
        return (time.time() - self.last_poll_ok_at) <= max(30.0, max_age_seconds)

    def safe_body(self) -> dict[str, Any]:
        now = time.time()
        return {
            "ok": not self.fatal and not self.stopping,
            "service": "telegram-bot",
            "uptime_seconds": int(max(0, now - self.started_at)),
            "polling": self.polling,
            "last_poll_age_seconds": (
                int(max(0, now - self.last_poll_ok_at)) if self.last_poll_ok_at else None
            ),
            "last_update_age_seconds": (
                int(max(0, now - self.last_update_at)) if self.last_update_at else None
            ),
        }


class Notifier:
    """Guarded, deduped and rate-limited bridge to one Telegram chat.

    ``send`` is ``TelegramClient.send_text`` in production; tests inject a
    callable.  Request text is never logged.  Dedupe keys are reserved before
    the blocking send and released if the send fails, so a retry can resend.
    """

    def __init__(
        self,
        *,
        token: str,
        chat_id: str,
        send: Callable[[str, str], Any],
        max_chars: int = 1024,
        dedupe_seconds: int = 300,
        rate_limit: int = 10,
        rate_window_seconds: int = 60,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._token = str(token or "").encode("utf-8")
        self._chat_id = str(chat_id)
        self._send = send
        self.max_chars = max(1, min(4096, int(max_chars)))
        self._dedupe_seconds = max(0, int(dedupe_seconds))
        self._rate_limit = max(1, int(rate_limit))
        self._rate_window = max(1, int(rate_window_seconds))
        self._clock = clock
        self._seen: dict[str, float] = {}
        self._events: deque[float] = deque()
        self._lock = threading.Lock()

    def authorized(self, header: str) -> bool:
        prefix = "Bearer "
        if not self._token or not header or not header.startswith(prefix):
            return False
        provided = header[len(prefix) :].strip().encode("utf-8")
        return hmac.compare_digest(provided, self._token)

    def _prune(self, now: float) -> None:
        if len(self._seen) > 2048:
            self._seen = {k: exp for k, exp in self._seen.items() if exp > now}
        expiry = now - self._rate_window
        while self._events and self._events[0] <= expiry:
            self._events.popleft()

    def publish(self, text: str, dedupe_key: str = "") -> tuple[int, dict[str, Any]]:
        now = self._clock()
        with self._lock:
            self._prune(now)
            if dedupe_key and self._seen.get(dedupe_key, 0.0) > now:
                return 200, {"ok": True, "status": "duplicate"}
            if len(self._events) >= self._rate_limit:
                return 429, {"ok": False, "error": "rate_limited"}
            self._events.append(now)
            if dedupe_key:
                self._seen[dedupe_key] = now + self._dedupe_seconds
        try:
            self._send(self._chat_id, text)
        except Exception as exc:  # noqa: BLE001 - never expose chat/text
            if dedupe_key:
                with self._lock:
                    self._seen.pop(dedupe_key, None)
            LOGGER.warning(
                "notify send failed kind=%s", str(getattr(exc, "kind", "error") or "error")
            )
            return 503, {"ok": False, "error": "send_failed"}
        return 202, {"ok": True, "status": "sent"}


class _Handler(BaseHTTPRequestHandler):
    state: HealthState
    notifier: Optional[Notifier] = None

    def _send(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path in ("/health", "/healthz", "/"):
            self._send(200 if not self.state.fatal else 503, self.state.safe_body())
        elif self.path in ("/ready", "/readyz"):
            ready = self.state.ready()
            body = self.state.safe_body()
            body["ready"] = ready
            self._send(200 if ready else 503, body)
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path.split("?", 1)[0] != "/notify":
            self._send(404, {"error": "not found"})
            return
        notifier = self.notifier
        if notifier is None:
            self._send(503, {"ok": False, "error": "notify_disabled"})
            return
        if not notifier.authorized(self.headers.get("Authorization", "")):
            self._send(401, {"ok": False, "error": "unauthorized"})
            return
        try:
            length = int(self.headers.get("Content-Length", "") or 0)
        except (TypeError, ValueError):
            length = -1
        if length <= 0:
            self._send(400, {"ok": False, "error": "empty_body"})
            return
        if length > MAX_NOTIFY_BODY:
            self._send(413, {"ok": False, "error": "body_too_large"})
            return
        try:
            payload = json.loads(self.rfile.read(length))
        except Exception:  # noqa: BLE001 - malformed input is a client error
            self._send(400, {"ok": False, "error": "invalid_json"})
            return
        if not isinstance(payload, dict):
            self._send(400, {"ok": False, "error": "invalid_json"})
            return
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            self._send(400, {"ok": False, "error": "invalid_text"})
            return
        text = text.strip()
        if len(text) > notifier.max_chars:
            self._send(400, {"ok": False, "error": "text_too_long"})
            return
        dedupe_key = payload.get("dedupe_key") or ""
        if not isinstance(dedupe_key, str) or len(dedupe_key) > MAX_DEDUPE_KEY_CHARS:
            self._send(400, {"ok": False, "error": "invalid_dedupe_key"})
            return
        status, body = notifier.publish(text, dedupe_key)
        self._send(status, body)

    def log_message(self, *args) -> None:  # silence access logs
        return


def start_health_server(
    port: int,
    state: HealthState,
    notifier: Optional[Notifier] = None,
) -> Optional[Tuple[ThreadingHTTPServer, threading.Thread]]:
    if not port:
        return None
    handler = type(
        "BoundHealthHandler", (_Handler,), {"state": state, "notifier": notifier}
    )
    server = ThreadingHTTPServer(("0.0.0.0", int(port)), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, name="health", daemon=True)
    thread.start()
    return server, thread


def stop_health_server(server: Optional[ThreadingHTTPServer]) -> None:
    if server is None:
        return
    try:
        server.shutdown()
    finally:
        server.server_close()


__all__ = ["HealthState", "Notifier", "start_health_server", "stop_health_server"]
