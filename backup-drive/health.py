"""Minimal standalone health server on :8080 (Railway-friendly).

    python -m health        # or python health.py

Endpoints:
  GET /health  -> 200 {"ok": true} (public, liveness only)
  GET /ready   -> Bearer API_TOKEN required; 200 if providers reachable,
                  else 503 (401 missing/wrong token, header only)

This is independent of the FastAPI app; the API also exposes /health + /ready.
No secrets are returned.
"""

from __future__ import annotations

import json
import os
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Mapping, Optional
from urllib.parse import urlparse

PORT = int(os.environ.get("HEALTH_PORT", "8080"))


def is_authorized(headers: Optional[Mapping[str, str]]) -> bool:
    """Header-only Bearer check against API_TOKEN (fail closed if unset)."""
    expected = os.environ.get("API_TOKEN") or ""
    if not expected or not headers:
        return False
    auth = headers.get("Authorization") or ""
    if not auth.lower().startswith("bearer "):
        return False
    return secrets.compare_digest(auth.split(None, 1)[1], expected)


def readiness() -> tuple[bool, dict]:
    checks: dict[str, bool] = {}
    try:
        import registry

        checks["queue"] = registry.get_queue_provider(os.environ).healthcheck()
    except Exception:  # noqa: BLE001
        checks["queue"] = False
    try:
        import registry

        checks["source"] = registry.get_source_provider(os.environ).healthcheck()
    except Exception:  # noqa: BLE001
        checks["source"] = False
    try:
        import registry

        checks["destination"] = registry.get_destination_provider(os.environ).healthcheck()
    except Exception:  # noqa: BLE001
        checks["destination"] = False
    return all(checks.values()), checks


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in ("/health", "/healthz", "/"):
            self._send(200, {"ok": True, "service": "backup-drive"})
        elif path in ("/ready", "/readyz"):
            if not os.environ.get("API_TOKEN"):
                self._send(503, {"error": "not configured"})
            elif not is_authorized(self.headers):
                self._send(401, {"error": "unauthorized"})
            else:
                ready, checks = readiness()
                self._send(200 if ready else 503, {"ready": ready, "checks": checks})
        else:
            self._send(404, {"error": "not found"})

    def log_message(self, *args) -> None:  # silence access log (may contain query secrets)
        return


def main() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"health listening on :{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
