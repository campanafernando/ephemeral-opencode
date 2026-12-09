"""Read-only client for the OpenCode session bridge sidecar (P1b).

The sidecar runs in the opencode container and exposes only session metadata
and redacted message text.  This client never sends prompts, creates sessions
or calls shell; errors carry only a stable kind and status.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional
from urllib.parse import quote

DEFAULT_TIMEOUT = 5.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class SessionBridgeError(Exception):
    def __init__(self, kind: str, status: Optional[int] = None) -> None:
        self.kind = str(kind or "error")
        self.status = int(status) if status is not None else None
        super().__init__(f"session_bridge_{self.kind}")

    def __repr__(self) -> str:  # noqa: D105 - no token/payload
        return f"SessionBridgeError(kind={self.kind!r}, status={self.status!r})"


def _status_error(status: int) -> SessionBridgeError:
    if status == 401:
        kind = "unauthorized"
    elif status == 403:
        kind = "read_only"
    elif status == 404:
        kind = "not_found"
    elif status == 503:
        kind = "unavailable"
    elif status == 429:
        kind = "rate_limit"
    elif 500 <= status < 600:
        kind = "server"
    else:
        kind = f"http_{status}"
    return SessionBridgeError(kind, status)


def _is_timeout(exc: BaseException) -> bool:
    try:
        import httpx

        return isinstance(exc, httpx.TimeoutException)
    except Exception:  # noqa: BLE001
        return "timeout" in type(exc).__name__.lower()


class SessionBridgeClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        client: Any = None,
    ) -> None:
        self._base_url = str(base_url or "").strip().rstrip("/")
        self._token = str(token or "").strip()
        self._timeout = max(0.1, float(timeout))
        self._client = client
        self._owns_client = client is None

    def __repr__(self) -> str:  # noqa: D105
        return f"SessionBridgeClient(configured={bool(self._base_url)!r})"

    __str__ = __repr__

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            try:
                self._client.close()
            finally:
                self._client = None

    def _get_client(self) -> Any:
        if self._client is None:
            import httpx

            self._client = httpx.Client(
                timeout=httpx.Timeout(self._timeout, connect=min(3.0, self._timeout)),
                follow_redirects=False,
                trust_env=False,
            )
        return self._client

    def _get(self, path: str, *, params: Mapping[str, Any] | None = None) -> Any:
        if not self._base_url:
            raise SessionBridgeError("not_configured")
        headers = {"Accept": "application/json", "User-Agent": "assistant-session/1.0"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            response = self._get_client().get(
                f"{self._base_url}{path}",
                params=params,
                headers=headers,
                timeout=self._timeout,
            )
        except Exception as exc:  # noqa: BLE001
            raise SessionBridgeError("timeout" if _is_timeout(exc) else "network") from None
        status = int(getattr(response, "status_code", 0) or 0)
        if not 200 <= status < 300:
            raise _status_error(status)
        try:
            content = response.content
            if content is not None and len(content) > MAX_RESPONSE_BYTES:
                raise SessionBridgeError("invalid_response", status)
            body = response.json()
        except SessionBridgeError:
            raise
        except Exception:  # noqa: BLE001
            raise SessionBridgeError("invalid_response", status) from None
        if not isinstance(body, Mapping):
            raise SessionBridgeError("invalid_response", status)
        return dict(body)

    def health(self) -> dict[str, Any]:
        return self._get("/health")

    def list_sessions(self, project_id: str | None = None) -> list[dict[str, Any]]:
        params = {"project_id": project_id} if project_id else None
        body = self._get("/v1/sessions", params=params)
        data = body.get("data")
        return [dict(item) for item in data if isinstance(item, Mapping)] if isinstance(data, list) else []

    def session(self, session_id: str) -> dict[str, Any] | None:
        body = self._get(f"/v1/sessions/{quote(str(session_id), safe='')}")
        return dict(body) if body else None

    def messages(self, session_id: str, limit: int = 20) -> list[dict[str, Any]]:
        body = self._get(
            f"/v1/sessions/{quote(str(session_id), safe='')}/messages",
            params={"limit": max(1, min(100, int(limit)))},
        )
        data = body.get("data")
        return [dict(item) for item in data if isinstance(item, Mapping)] if isinstance(data, list) else []

    def handoff(self, session_id: str) -> dict[str, Any] | None:
        return self._get(f"/v1/sessions/{quote(str(session_id), safe='')}/handoff") or None


__all__ = ["SessionBridgeClient", "SessionBridgeError"]
