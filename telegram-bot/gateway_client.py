"""Small, read-only HTTP client for the backup-drive gateway (P1a).

The client speaks only ``/api/gateway/*`` over HTTPS/HTTP with a Bearer token.
It never logs, never follows redirects and never reads environment proxies.  No
network connection is opened at import time or in ``__init__``: ``httpx`` is
imported lazily and a client can be injected for tests (``MockTransport``).

The API is intentionally consumed loosely: every successful response must be a
JSON object with a non-empty ``schema_version`` string, but the exact version
and the remaining fields are not enforced here.  Errors are translated into
:class:`GatewayError` carrying only a stable ``kind`` and the HTTP status; the
response body, URL and token are never copied into the exception.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional
from urllib.parse import quote

DEFAULT_TIMEOUT = 5.0
FRONTS_TIMEOUT = 2.0
MAX_RESPONSE_BYTES = 1_048_576
DEFAULT_ACTOR = "telegram:operator"


class GatewayError(Exception):
    """Sanitized gateway failure (no URL, token or response body)."""

    def __init__(self, kind: str, status: Optional[int] = None) -> None:
        self.kind = str(kind or "error")
        self.status = int(status) if status is not None else None
        message = f"gateway_{self.kind}"
        if self.status is not None:
            message = f"{message}:http_{self.status}"
        super().__init__(message)

    @property
    def status_code(self) -> Optional[int]:
        """Alias used by callers that think in HTTP status codes."""
        return self.status

    def __repr__(self) -> str:  # noqa: D105 - body/token are never stored
        return f"GatewayError(kind={self.kind!r}, status={self.status!r})"


def _is_timeout(exc: BaseException) -> bool:
    try:
        import httpx

        return isinstance(exc, httpx.TimeoutException)
    except Exception:  # noqa: BLE001 - httpx is optional at import time
        return "timeout" in type(exc).__name__.lower()


def _status_error(status: int) -> GatewayError:
    if status == 401:
        kind = "unauthorized"
    elif status == 403:
        kind = "forbidden"
    elif status == 404:
        kind = "not_found"
    elif status == 409:
        kind = "conflict"
    elif status == 410:
        kind = "expired"
    elif status in (400, 413, 422):
        kind = "invalid_request"
    elif status in (408, 504):
        kind = "timeout"
    elif status == 429:
        kind = "rate_limit"
    elif status == 503:
        kind = "unavailable"
    elif 500 <= status < 600:
        kind = "server"
    else:
        kind = f"http_{status}"
    return GatewayError(kind, status)


def _clamp_int(value: Any, minimum: int, maximum: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(minimum, min(maximum, number))


def _segment(value: Any, *, safe: str = "") -> str:
    text = str(value or "").strip()
    if not text:
        raise GatewayError("invalid_request")
    return quote(text, safe=safe)


class GatewayClient:
    """Read-only client for ``GET /api/gateway/*`` plus explicit approvals."""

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
        self._fronts_cache: Optional[list[dict[str, Any]]] = None

    def __repr__(self) -> str:  # noqa: D105 - neither token nor URL is rendered
        return (
            f"GatewayClient(configured={bool(self._base_url)!r}, "
            f"timeout={self._timeout!r})"
        )

    __str__ = __repr__

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            try:
                self._client.close()
            finally:
                self._client = None

    # -- transport ------------------------------------------------------- #
    def _get_client(self) -> Any:
        if self._client is None:
            import httpx

            self._client = httpx.Client(
                timeout=httpx.Timeout(self._timeout, connect=min(3.0, self._timeout)),
                follow_redirects=False,
                trust_env=False,
            )
        return self._client

    def _url(self, path: str) -> str:
        if self._base_url.endswith("/api/gateway"):
            return f"{self._base_url}{path}"
        return f"{self._base_url}/api/gateway{path}"

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Mapping[str, Any]] = None,
        json_body: Optional[Mapping[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        effective_timeout = self._timeout if timeout is None else max(0.1, float(timeout))
        if not self._base_url:
            raise GatewayError("not_configured")
        headers = {
            "Accept": "application/json",
            "User-Agent": "assistant-gateway/1.0",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        client = self._get_client()
        try:
            if method == "GET":
                response = client.get(
                    self._url(path),
                    params=params,
                    headers=headers,
                    timeout=effective_timeout,
                )
            else:
                response = client.post(
                    self._url(path),
                    json=json_body,
                    headers=headers,
                    timeout=effective_timeout,
                )
        except Exception as exc:  # noqa: BLE001 - never leak transport details
            if _is_timeout(exc):
                raise GatewayError("timeout") from None
            raise GatewayError("network") from None

        status = int(getattr(response, "status_code", 0) or 0)
        if not 200 <= status < 300:
            raise _status_error(status)
        return self._parse_json(response, status)

    @staticmethod
    def _parse_json(response: Any, status: int) -> dict[str, Any]:
        try:
            content = response.content
            if content is not None and len(content) > MAX_RESPONSE_BYTES:
                raise GatewayError("invalid_response", status)
        except GatewayError:
            raise
        except Exception:  # noqa: BLE001 - size check is best-effort
            pass
        try:
            body = response.json()
        except Exception:  # noqa: BLE001 - provider body is not echoed
            raise GatewayError("invalid_response", status) from None
        if not isinstance(body, Mapping):
            raise GatewayError("invalid_response", status)
        version = body.get("schema_version")
        if not isinstance(version, str) or not version.strip():
            raise GatewayError("invalid_response", status)
        return dict(body)

    @staticmethod
    def _list(body: Mapping[str, Any], keys: tuple[str, ...]) -> list[dict[str, Any]]:
        for key in keys:
            value = body.get(key)
            if isinstance(value, list):
                return [dict(item) for item in value if isinstance(item, Mapping)]
        return []

    @staticmethod
    def _one(body: Mapping[str, Any], keys: tuple[str, ...]) -> Optional[dict[str, Any]]:
        for key in keys:
            value = body.get(key)
            if isinstance(value, Mapping):
                return dict(value)
        data = {key: value for key, value in body.items() if key != "schema_version"}
        return data or None

    # -- reads ----------------------------------------------------------- #
    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health")

    def status(self) -> dict[str, Any]:
        """Authenticated counters/queue status (present in the P1 contract)."""
        return self._request("GET", "/status")

    def fronts(self) -> list[dict[str, Any]]:
        """Public front registry (no secrets), cached in memory after success.

        Boot-time identity resolution is best-effort, so the timeout is capped
        at ``FRONTS_TIMEOUT`` even when the client was configured longer.
        A copy is returned so callers cannot mutate the cache.
        """
        if self._fronts_cache is not None:
            return [dict(item) for item in self._fronts_cache]
        body = self._request(
            "GET", "/fronts", timeout=min(self._timeout, FRONTS_TIMEOUT)
        )
        result = self._list(body, ("fronts", "items"))
        self._fronts_cache = result
        return [dict(item) for item in result]

    def list_projects(self) -> list[dict[str, Any]]:
        body = self._request("GET", "/projects")
        return self._list(body, ("projects", "items"))

    def project(self, project_id: str) -> Optional[dict[str, Any]]:
        segment = _segment(project_id, safe="/")
        body = self._request("GET", f"/projects/{segment}")
        return self._one(body, ("project",))

    def project_status(self, project_id: str) -> Optional[dict[str, Any]]:
        segment = _segment(project_id, safe="/")
        body = self._request("GET", f"/projects/{segment}/status")
        return self._one(body, ("status", "project_status"))

    def list_sessions(self, project_id: Optional[str] = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if project_id not in (None, ""):
            params["project_id"] = str(project_id)
        body = self._request("GET", "/sessions", params=params or None)
        return self._list(body, ("sessions", "items"))

    def session(self, session_id: str) -> Optional[dict[str, Any]]:
        segment = _segment(session_id)
        body = self._request("GET", f"/sessions/{segment}")
        return self._one(body, ("session",))

    def handoff(self, session_id: str) -> Optional[dict[str, Any]]:
        segment = _segment(session_id)
        body = self._request("GET", f"/sessions/{segment}/handoff")
        return self._one(body, ("handoff",))

    def list_jobs(self, limit: int = 20, status: Optional[str] = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": _clamp_int(limit, 1, 100, 20)}
        if status not in (None, ""):
            params["status"] = str(status)
        body = self._request("GET", "/jobs", params=params)
        return self._list(body, ("jobs", "items"))

    def job(self, job_id: str) -> Optional[dict[str, Any]]:
        segment = _segment(job_id)
        body = self._request("GET", f"/jobs/{segment}")
        return self._one(body, ("job",))

    def list_events(self, since: int = 0, limit: int = 50) -> list[dict[str, Any]]:
        params = {
            "since": max(0, _clamp_int(since, 0, 2_147_483_647, 0)),
            "limit": _clamp_int(limit, 1, 200, 50),
        }
        body = self._request("GET", "/events", params=params)
        return self._list(body, ("events", "items"))

    # -- approvals (explicit nonce; never used by the orchestrator) ------ #
    def request_approval(
        self,
        scope: str,
        project_id: str,
        session_id: Optional[str] = None,
        params: Optional[Mapping[str, Any]] = None,
        requested_by: str = DEFAULT_ACTOR,
        ttl_seconds: int = 300,
    ) -> dict[str, Any]:
        scope_text = str(scope or "").strip()
        project_text = str(project_id or "").strip()
        if not scope_text or not project_text:
            raise GatewayError("invalid_request")
        if params is not None and not isinstance(params, Mapping):
            raise GatewayError("invalid_request")
        payload = {
            "scope": scope_text,
            "project_id": project_text,
            "session_id": str(session_id).strip() if session_id not in (None, "") else None,
            "params": dict(params or {}),
            "requested_by": str(requested_by or DEFAULT_ACTOR).strip() or DEFAULT_ACTOR,
            "ttl_seconds": _clamp_int(ttl_seconds, 30, 3600, 300),
        }
        return self._request("POST", "/approvals", json_body=payload)

    def approve(
        self,
        approval_id: str,
        nonce: str,
        approver: str = DEFAULT_ACTOR,
    ) -> Optional[dict[str, Any]]:
        return self._decide(approval_id, nonce, approver, "approve")

    def deny(
        self,
        approval_id: str,
        nonce: str,
        approver: str = DEFAULT_ACTOR,
    ) -> Optional[dict[str, Any]]:
        return self._decide(approval_id, nonce, approver, "deny")

    def _decide(
        self,
        approval_id: str,
        nonce: str,
        approver: str,
        action: str,
    ) -> Optional[dict[str, Any]]:
        segment = _segment(approval_id)
        nonce_text = str(nonce or "")
        if not nonce_text:
            raise GatewayError("invalid_request")
        payload = {
            "nonce": nonce_text,
            "approver": str(approver or DEFAULT_ACTOR).strip() or DEFAULT_ACTOR,
        }
        body = self._request("POST", f"/approvals/{segment}/{action}", json_body=payload)
        return self._one(body, ("approval",))


__all__ = ["FRONTS_TIMEOUT", "GatewayClient", "GatewayError"]
