"""Gateway executor boundary.

The backup-drive service does not own the workspace.  P1a ships the protocol
and a fail-closed HTTP adapter; tests inject a fake.  P1b will point the URL at
a private sidecar in the opencode container (link-helper or equivalent).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Mapping, Protocol

from gateway_contract import safe_error


@dataclass(frozen=True)
class ExecutorResult:
    ok: bool
    result: Mapping[str, Any] | None = None
    error_code: str | None = None
    message: str = ""
    retryable: bool = False
    dispatched: bool = False


class GatewayExecutor(Protocol):
    def repo_read(
        self,
        *,
        job_id: str,
        project_id: str,
        scope: str,
        params: Mapping[str, Any],
    ) -> ExecutorResult: ...

    def session_prompt(
        self,
        *,
        job_id: str,
        project_id: str,
        session_id: str,
        prompt: str,
        max_output_tokens: int,
    ) -> ExecutorResult: ...

    def browser_job(
        self,
        *,
        job_id: str,
        project_id: str,
        scope: str,
        params: Mapping[str, Any],
        input_params: Mapping[str, Any],
    ) -> ExecutorResult: ...

    def list_projects(self) -> ExecutorResult: ...

    def get_project(self, *, project_id: str) -> ExecutorResult: ...

    def get_project_status(self, *, project_id: str) -> ExecutorResult: ...

    def list_sessions(self, *, project_id: str | None = None) -> ExecutorResult: ...

    def get_session(self, *, session_id: str) -> ExecutorResult: ...

    def get_session_handoff(self, *, session_id: str) -> ExecutorResult: ...


class HttpGatewayExecutor:
    """Small authenticated client for the P1b sidecar; no URL from jobs."""

    def __init__(
        self,
        base_url: str,
        *,
        token: str = "",
        timeout: float = 15.0,
        client: Any = None,
    ) -> None:
        self._base_url = str(base_url).rstrip("/")
        self._token = token
        self._timeout = max(0.5, float(timeout))
        self._client = client
        self._owns_client = client is None

    def _get_client(self) -> Any:
        if self._client is None:
            import httpx

            self._client = httpx.Client(
                timeout=httpx.Timeout(self._timeout, connect=min(5.0, self._timeout)),
                follow_redirects=False,
                trust_env=False,
            )
        return self._client

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> ExecutorResult:
        headers = {"Accept": "application/json"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            client = self._get_client()
            request = getattr(client, method.lower())
            kwargs: dict[str, Any] = {"headers": headers}
            if payload is not None:
                kwargs["json"] = dict(payload)
            if params is not None:
                kwargs["params"] = dict(params)
            response = request(f"{self._base_url}{path}", **kwargs)
        except Exception as exc:  # noqa: BLE001
            return ExecutorResult(
                ok=False,
                error_code="executor_unavailable",
                message=safe_error(exc),
                retryable=True,
                dispatched=False,
            )

        status = int(getattr(response, "status_code", 0) or 0)
        try:
            body = response.json()
        except Exception:  # noqa: BLE001
            body = None
        if not isinstance(body, dict):
            body = {}
        if 200 <= status < 300 and body.get("ok") is not False:
            # Read responses may use top-level keys instead of "result".
            if isinstance(body.get("result"), dict):
                result = body.get("result")
            else:
                result = {k: v for k, v in body.items() if k != "ok"}
            return ExecutorResult(
                ok=True,
                result=result,
                dispatched=bool(body.get("dispatched", False)),
            )
        retryable = status == 429 or status >= 500
        error_code = str(body.get("error_code") or body.get("error") or f"executor_http_{status}")[:80]
        return ExecutorResult(
            ok=False,
            error_code=error_code,
            message=safe_error(body.get("message") or f"HTTP {status}"),
            retryable=retryable,
            dispatched=bool(body.get("dispatched", False)),
        )

    def _post(self, path: str, payload: Mapping[str, Any]) -> ExecutorResult:
        return self._request("POST", path, payload=payload)

    def _get(self, path: str, *, params: Mapping[str, Any] | None = None) -> ExecutorResult:
        return self._request("GET", path, params=params)

    def repo_read(
        self,
        *,
        job_id: str,
        project_id: str,
        scope: str,
        params: Mapping[str, Any],
    ) -> ExecutorResult:
        return self._post(
            "/v1/repo/read",
            {
                "schema": "gateway/executor/v1",
                "job_id": job_id,
                "project_id": project_id,
                "scope": scope,
                "params": dict(params),
            },
        )

    def session_prompt(
        self,
        *,
        job_id: str,
        project_id: str,
        session_id: str,
        prompt: str,
        max_output_tokens: int,
    ) -> ExecutorResult:
        return ExecutorResult(
            ok=False,
            error_code="executor_not_supported",
            message="session prompt is P1b",
            retryable=False,
            dispatched=False,
        )

    def browser_job(
        self,
        *,
        job_id: str,
        project_id: str,
        scope: str,
        params: Mapping[str, Any],
        input_params: Mapping[str, Any],
    ) -> ExecutorResult:
        return ExecutorResult(
            ok=False,
            error_code="executor_not_supported",
            message="browser job is P2",
            retryable=False,
            dispatched=False,
        )

    def list_projects(self) -> ExecutorResult:
        return self._get("/v1/projects")

    def get_project(self, *, project_id: str) -> ExecutorResult:
        return self._get(f"/v1/projects/{project_id}")

    def get_project_status(self, *, project_id: str) -> ExecutorResult:
        return self._get(f"/v1/projects/{project_id}/status")

    def list_sessions(self, *, project_id: str | None = None) -> ExecutorResult:
        params = {"project_id": project_id} if project_id else None
        return self._get("/v1/sessions", params=params)

    def get_session(self, *, session_id: str) -> ExecutorResult:
        return self._get(f"/v1/sessions/{session_id}")

    def get_session_handoff(self, *, session_id: str) -> ExecutorResult:
        return self._get(f"/v1/sessions/{session_id}/handoff")

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            try:
                self._client.close()
            finally:
                self._client = None


def get_executor(env: Mapping[str, str] | None = None) -> GatewayExecutor | None:
    source = os.environ if env is None else env
    base_url = (source.get("GATEWAY_EXECUTOR_URL") or "").strip()
    if not base_url:
        return None
    return HttpGatewayExecutor(
        base_url,
        token=(source.get("GATEWAY_EXECUTOR_TOKEN") or "").strip(),
        timeout=float(source.get("GATEWAY_EXECUTOR_TIMEOUT", "15")),
    )


__all__ = [
    "ExecutorResult",
    "GatewayExecutor",
    "HttpGatewayExecutor",
    "get_executor",
]
