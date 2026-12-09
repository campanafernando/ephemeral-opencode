"""Gateway HTTP router mounted in the existing backup-drive FastAPI app.

P1a is additive and flag-gated: with ``GATEWAY_ENABLED=0`` every authenticated
route returns 503 ``gateway_disabled`` and the existing ``/health``, ``/ready``
and ``/api/tasks`` contracts are untouched.  No Celery/Redis connection is
opened at import time; the queue provider is resolved per request.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Mapping

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

import gateway_contract as contract
import gateway_fronts
import gateway_store
from gateway_executors import ExecutorResult, get_executor

router = APIRouter(prefix="/api/gateway", tags=["gateway"])


def _error(status_code: int, code: str, message: str, *, retryable: bool = False) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "schema_version": contract.GATEWAY_SCHEMA,
            "error": code,
            "message": contract.safe_error(message),
            "retryable": retryable,
            "request_id": contract.new_id("req"),
        },
        headers={"Cache-Control": "no-store"},
    )


def _disabled() -> JSONResponse | None:
    if contract.gateway_enabled():
        return None
    return _error(503, "gateway_disabled", "gateway is disabled")


def _executor_unavailable() -> JSONResponse:
    return _error(503, "executor_not_configured", "gateway read executor is not configured")


def _executor_configured() -> bool:
    return bool((os.environ.get("GATEWAY_EXECUTOR_URL") or "").strip())


def _store_status() -> str:
    try:
        return "ok" if gateway_store.get_store().healthcheck() else "down"
    except Exception:  # noqa: BLE001
        return "down"


def _map_executor_error(result: ExecutorResult) -> JSONResponse:
    code = str(result.error_code or "executor_error")
    message = result.message or "executor request failed"
    retryable = bool(result.retryable)
    if code in {"not_found", "project_not_found", "session_not_found"} or code == "executor_http_404":
        return _error(404, "not_found", message, retryable=retryable)
    if code == "executor_http_401":
        return _error(503, "executor_unauthorized", "gateway executor rejected credentials", retryable=False)
    if code == "executor_http_403":
        return _error(503, "executor_forbidden", "gateway executor denied the request", retryable=False)
    if code in {"executor_not_supported", "not_supported", "executor_http_405", "executor_http_501"}:
        return _error(503, "executor_not_supported", message, retryable=False)
    if code == "executor_unavailable" or retryable:
        return _error(503, "executor_unavailable", message, retryable=True)
    return _error(502, "executor_error", message, retryable=retryable)


def _read_via_executor(
    call: Callable[[Any], ExecutorResult],
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    executor = get_executor()
    if executor is None:
        return None, _executor_unavailable()
    try:
        result = call(executor)
    except Exception as exc:  # noqa: BLE001
        return None, _error(503, "executor_unavailable", contract.safe_error(exc), retryable=True)
    finally:
        close = getattr(executor, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass
    if not result.ok:
        return None, _map_executor_error(result)
    payload = result.result if isinstance(result.result, dict) else {}
    return payload, None


def _auth_error(request: Request) -> JSONResponse | None:
    expected = contract.gateway_api_token()
    if not expected:
        return _error(503, "not_configured", "gateway auth is not configured")
    header = request.headers.get("authorization") or ""
    if not header.lower().startswith("bearer "):
        return _error(401, "unauthorized", "missing bearer token")
    provided = header.split(None, 1)[1].strip()
    if not contract.token_matches(provided, expected):
        return _error(401, "unauthorized", "invalid bearer token")
    return None


async def _body(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    raw = await request.body()
    if len(raw) > contract.MAX_BODY_BYTES:
        return None, _error(413, "payload_too_large", "request body is too large")
    data = contract.safe_json_body(raw)
    if data is None:
        return None, _error(400, "invalid_request", "invalid JSON object")
    return data, None


def _public_job(job: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if job is None:
        return None
    allowed = (
        "job_id",
        "kind",
        "project_id",
        "session_id",
        "scope",
        "status",
        "requested_by",
        "approval_id",
        "attempts",
        "created_at",
        "updated_at",
        "started_at",
        "finished_at",
        "expires_at",
        "result",
        "error",
        "error_code",
        "version",
    )
    return {key: job.get(key) for key in allowed if key in job}


def _public_approval(approval: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if approval is None:
        return None
    return {key: value for key, value in approval.items() if key not in {"nonce_hash"}}


def _project_allowed(project_id: str) -> bool:
    return project_id in contract.allowed_projects()


def _valid_params(params: object) -> bool:
    if not isinstance(params, dict):
        return False
    if len(contract.canonical_json(params)) > contract.MAX_PARAMS_BYTES:
        return False
    if not any(key in params for key in ("paths", "include_status", "include_diff")):
        return False
    paths = params.get("paths", [])
    if paths is not None and not isinstance(paths, list):
        return False
    for path in paths or []:
        if not isinstance(path, str) or not path or len(path) > 512:
            return False
        if ".." in path or "\\" in path or path.startswith("/") or "\x00" in path:
            return False
    return True


EXECUTE_KINDS = frozenset({"session_prompt", "browser_job"})


def _truthy_env(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on", "y", "t"}


def _execute_allowed() -> bool:
    """Execute kinds require an explicit opt-in and writable gateway mode."""
    return _truthy_env("GATEWAY_ALLOW_EXECUTE", False) and not contract.gateway_read_only()


_DEFAULT_KIND_BY_SCOPE = {
    "session:prompt": "session_prompt",
    "session:create": "session_prompt",
    "browser:job": "browser_job",
}


def _valid_execute_params(params: object) -> bool:
    if not isinstance(params, dict):
        return False
    if len(contract.canonical_json(params)) > contract.MAX_PARAMS_BYTES:
        return False
    return contract.redact_payload(params) == params


def _approval_error(outcome: str) -> JSONResponse:
    if outcome == "used":
        return _error(409, "approval_used", "approval has already been used")
    if outcome == "scope_mismatch":
        return _error(403, "approval_scope_mismatch", "approval does not match this job")
    if outcome == "expired":
        return _error(410, "approval_expired", "approval has expired")
    return _error(403, "approval_invalid", "approval is not usable")


def _approval_kind(scope: str, value: object) -> str | None:
    if value in (None, ""):
        return _DEFAULT_KIND_BY_SCOPE.get(scope)
    kind = contract.validate_kind(value)
    if kind not in EXECUTE_KINDS:
        return None
    return kind


async def _create_execute_job(body: Mapping[str, Any], kind: str) -> JSONResponse:
    """Execute jobs (prompt/browser) require an approved, exact binding."""
    if not _execute_allowed():
        return _error(403, "execute_disabled", "execute kinds are disabled")
    if kind not in EXECUTE_KINDS:
        return _error(403, "not_supported", "job kind is not supported")
    scope = contract.validate_scope(body.get("scope"))
    if scope not in contract.EXECUTE_SCOPES:
        return _error(403, "policy_denied", "job scope is not an execute scope")
    project_id = contract.validate_project_id(body.get("project_id"))
    if project_id is None or not _project_allowed(project_id):
        return _error(404, "project_not_found", "project is not allowlisted")
    session_id = body.get("session_id")
    if session_id in (None, ""):
        session_id = None
    elif contract.validate_session_id(session_id) is None:
        return _error(422, "validation_error", "invalid session_id")
    params = body.get("params") or {}
    if not _valid_execute_params(params):
        return _error(422, "validation_error", "invalid execute params")
    input_data = body.get("input") or {}
    if not isinstance(input_data, dict):
        return _error(422, "validation_error", "invalid input")
    if contract.redact_payload(input_data) != input_data:
        return _error(422, "input_rejected", "input contains a detectable secret")
    idempotency_key = contract.validate_idempotency_key(body.get("idempotency_key"))
    if idempotency_key is None:
        return _error(422, "validation_error", "invalid idempotency_key")
    requested_by = contract.validate_actor(body.get("requested_by"))
    if requested_by is None:
        return _error(422, "validation_error", "invalid requested_by")

    approval_id = str(body.get("approval_id") or "").strip()
    approval_nonce = str(body.get("approval_nonce") or "").strip()
    if not approval_id or not approval_nonce:
        return _error(403, "approval_required", "execute job requires an approval")

    params_hash = contract.sha256_text(contract.canonical_json(params))
    input_sha = contract.sha256_text(contract.canonical_json(input_data))
    nonce_hash = contract.sha256_text(approval_nonce)
    store = gateway_store.get_store()
    try:
        approval = store.get_approval(approval_id)
    except Exception as exc:  # noqa: BLE001
        return _error(503, "store_unavailable", contract.safe_error(exc), retryable=True)
    outcome, _ = gateway_store.check_consume(
        approval,
        nonce_hash=nonce_hash,
        job_id="",
        kind=kind,
        project_id=project_id,
        session_id=session_id,
        scope=scope,
        params_hash=params_hash,
        input_sha256=input_sha,
    )
    if outcome != "ok":
        return _approval_error(outcome)

    idem_hash = contract.sha256_text(f"{requested_by}|{idempotency_key}")
    req_hash = contract.request_hash(
        {
            "kind": kind,
            "project_id": project_id,
            "session_id": session_id,
            "scope": scope,
            "params": params,
            "input_sha256": input_sha,
            "requested_by": requested_by,
            "approval_id": approval_id,
        }
    )
    now = contract.utcnow()
    try:
        queue_ttl = max(60, min(86_400, int(os.environ.get("GATEWAY_QUEUE_MAX_AGE_SECONDS", "3600"))))
    except ValueError:
        queue_ttl = 3600
    job = {
        "schema": contract.JOB_SCHEMA,
        "job_id": contract.new_id("job"),
        "kind": kind,
        "project_id": project_id,
        "session_id": session_id,
        "scope": scope,
        "params": params,
        "input_sha256": input_sha,
        "status": "queued",
        "requested_by": requested_by,
        "approval_id": approval_id,
        "idempotency_key_hash": idem_hash,
        "created_at": contract.to_iso(now),
        "updated_at": contract.to_iso(now),
        "expires_at": contract.iso_after(queue_ttl, now=now),
        "attempts": 0,
        "max_attempts": 1,
        "dispatched": False,
        "result": None,
        "error": None,
        "error_code": None,
        "version": 1,
    }
    try:
        result, stored = store.create_job(job, idempotency_key=idem_hash, request_hash=req_hash)
    except Exception as exc:  # noqa: BLE001
        return _error(503, "store_unavailable", contract.safe_error(exc), retryable=True)
    if result == "conflict":
        return _error(409, "idempotency_conflict", "idempotency key reused with another body")
    if result == "duplicate":
        return JSONResponse(
            status_code=200,
            content={
                "schema_version": contract.GATEWAY_SCHEMA,
                "job_id": stored.get("job_id"),
                "status": stored.get("status"),
                "deduplicated": True,
            },
            headers={"Idempotency-Replayed": "true", "Cache-Control": "no-store"},
        )

    try:
        consumed, _ = store.consume_approval(
            approval_id,
            nonce_hash=nonce_hash,
            job_id=job["job_id"],
            kind=kind,
            project_id=project_id,
            session_id=session_id,
            scope=scope,
            params_hash=params_hash,
            input_sha256=input_sha,
        )
    except Exception as exc:  # noqa: BLE001
        consumed = "error"
    if consumed != "ok":
        store.update_job(
            job["job_id"],
            status="failed",
            error="approval could not be consumed",
            error_code="approval_invalid",
            finished_at=contract.to_iso(),
        )
        return _approval_error(consumed)

    try:
        import registry

        registry.get_queue_provider().enqueue(
            f"gateway.{kind}",
            {"schema": contract.TASK_SCHEMA, "job_id": job["job_id"], "kind": kind},
            queue="gateway",
        )
    except Exception as exc:  # noqa: BLE001
        store.update_job(
            job["job_id"],
            status="failed",
            error=contract.safe_error(exc),
            error_code="queue_unavailable",
            finished_at=contract.to_iso(),
        )
        return _error(503, "queue_unavailable", "could not enqueue gateway job", retryable=True)

    try:
        store.append_event(
            event_type="job.queued",
            payload={"job_id": job["job_id"], "kind": kind},
            job_id=job["job_id"],
            project_id=project_id,
            session_id=session_id,
        )
    except Exception:  # noqa: BLE001 - job is already queued
        pass
    return JSONResponse(
        status_code=202,
        content={
            "schema_version": contract.GATEWAY_SCHEMA,
            "job_id": job["job_id"],
            "kind": kind,
            "project_id": project_id,
            "scope": scope,
            "status": "queued",
            "created_at": job["created_at"],
            "expires_at": job["expires_at"],
            "deduplicated": False,
            "poll_url": f"/api/gateway/jobs/{job['job_id']}",
            "events_url": f"/api/gateway/events?since=0&job_id={job['job_id']}",
        },
        headers={"Location": f"/api/gateway/jobs/{job['job_id']}", "Cache-Control": "no-store"},
    )


@router.get("/health")
def health() -> JSONResponse:
    enabled = contract.gateway_enabled()
    store_status = "disabled"
    if enabled:
        store_status = _store_status()
    healthy = (not enabled) or store_status == "ok"
    return JSONResponse(
        status_code=200 if healthy else 503,
        content={
            "schema_version": contract.GATEWAY_SCHEMA,
            "ok": healthy,
            "service": "backup-drive",
            "gateway": {
                "enabled": enabled,
                "queue": "gateway",
                "store": store_status,
                "executor_configured": _executor_configured(),
                "version": contract.GATEWAY_SCHEMA,
            },
        },
    )


def _read_guard(request: Request) -> JSONResponse | None:
    disabled = _disabled()
    if disabled is not None:
        return disabled
    return _auth_error(request)


def _ok(content: Mapping[str, Any]) -> JSONResponse:
    body: dict[str, Any] = {"schema_version": contract.GATEWAY_SCHEMA}
    body.update(dict(content))
    return JSONResponse(
        status_code=200, content=body, headers={"Cache-Control": "no-store"}
    )


def _extract_list(payload: Mapping[str, Any], *keys: str) -> list[Any]:
    for key in (*keys, "data", "items", "result"):
        value = payload.get(key)
        if isinstance(value, list):
            return value
    return []


def _extract_one(payload: Mapping[str, Any], *keys: str) -> dict[str, Any] | None:
    for key in (*keys, "data", "result"):
        value = payload.get(key)
        if isinstance(value, Mapping):
            return dict(value)
    cleaned = {k: v for k, v in payload.items() if k not in {"schema_version", "ok"}}
    return cleaned or None


def _project_item_id(item: Any) -> str | None:
    if not isinstance(item, Mapping):
        return None
    text = str(item.get("project_id") or item.get("id") or "").strip()
    return text or None


def _validated_project(raw: object) -> tuple[str | None, JSONResponse | None]:
    validated = contract.validate_project_id(raw)
    if validated is None:
        return None, _error(422, "validation_error", "invalid project_id")
    if not _project_allowed(validated):
        return None, _error(404, "project_not_found", "project is not allowlisted")
    return validated, None


def _guarded_project(request: Request, raw: object) -> tuple[str | None, JSONResponse | None]:
    guard = _read_guard(request)
    if guard is not None:
        return None, guard
    return _validated_project(raw)


def _guarded_session(request: Request, raw: object) -> tuple[str | None, JSONResponse | None]:
    guard = _read_guard(request)
    if guard is not None:
        return None, guard
    validated = contract.validate_session_id(raw)
    if validated is None:
        return None, _error(422, "validation_error", "invalid session_id")
    return validated, None


def _filter_allowed(items: list[Any], *, strict: bool) -> list[Any]:
    allowed = contract.allowed_projects()
    if not allowed:
        return items
    if strict:
        return [item for item in items if (_project_item_id(item) or "") in allowed]
    return [
        item
        for item in items
        if (item_project := _project_item_id(item)) is None or item_project in allowed
    ]


def _delegate_list(
    call: Callable[[Any], ExecutorResult], *keys: str, strict: bool = False
) -> tuple[list[Any] | None, JSONResponse | None]:
    payload, error = _read_via_executor(call)
    if error is not None:
        return None, error
    assert payload is not None
    items = _filter_allowed(_extract_list(payload, *keys), strict=strict)
    return [contract.redact_payload(item) for item in items], None


def _delegate_one(
    call: Callable[[Any], ExecutorResult], *keys: str, not_found: str
) -> tuple[Any | None, JSONResponse | None]:
    payload, error = _read_via_executor(call)
    if error is not None:
        return None, error
    assert payload is not None
    extracted = _extract_one(payload, *keys)
    if not extracted:
        return None, _error(404, "not_found", not_found)
    return contract.redact_payload(extracted), None


@router.get("/status")
def get_status(request: Request) -> JSONResponse:
    guard = _read_guard(request)
    if guard is not None:
        return guard
    projects = sorted(contract.allowed_projects())
    gateway = {
        "enabled": contract.gateway_enabled(),
        "read_only": contract.gateway_read_only(),
        "allow_execute": _execute_allowed(),
        "kinds": sorted(contract.allowed_kinds()),
        "projects": projects,
        "projects_count": len(projects),
        "executor_configured": _executor_configured(),
        "queue": "gateway",
        "store": _store_status(),
        "version": contract.GATEWAY_SCHEMA,
    }
    return _ok({**gateway, "service": "backup-drive", "gateway": gateway})


@router.get("/fronts")
def list_fronts_route(request: Request) -> JSONResponse:
    guard = _read_guard(request)
    if guard is not None:
        return guard
    fronts = gateway_fronts.public_fronts()
    return _ok({"fronts": fronts, "items": fronts})


@router.get("/projects")
def list_projects_route(request: Request) -> JSONResponse:
    guard = _read_guard(request)
    if guard is not None:
        return guard
    items, error = _delegate_list(
        lambda executor: executor.list_projects(), "projects", "items", strict=True
    )
    if error is not None:
        return error
    return _ok({"projects": items, "items": items})


@router.get("/projects/{project_id:path}/status")
def get_project_status_route(project_id: str, request: Request) -> JSONResponse:
    validated, error = _guarded_project(request, project_id)
    if error is not None:
        return error
    assert validated is not None
    status, error = _delegate_one(
        lambda executor: executor.get_project_status(project_id=validated),
        "status",
        "project_status",
        not_found="project not found",
    )
    if error is not None:
        return error
    return _ok({"status": status, "project_status": status})


@router.get("/projects/{project_id:path}")
def get_project_route(project_id: str, request: Request) -> JSONResponse:
    validated, error = _guarded_project(request, project_id)
    if error is not None:
        return error
    assert validated is not None
    project, error = _delegate_one(
        lambda executor: executor.get_project(project_id=validated),
        "project",
        not_found="project not found",
    )
    if error is not None:
        return error
    return _ok({"project": project})


@router.get("/sessions")
def list_sessions_route(request: Request) -> JSONResponse:
    guard = _read_guard(request)
    if guard is not None:
        return guard
    project_id: str | None = None
    raw_project = request.query_params.get("project_id") or None
    if raw_project:
        project_id, error = _validated_project(raw_project)
        if error is not None:
            return error
    items, error = _delegate_list(
        lambda executor: executor.list_sessions(project_id=project_id),
        "sessions",
        "items",
    )
    if error is not None:
        return error
    return _ok({"sessions": items, "items": items})


@router.get("/sessions/{session_id}/handoff")
def get_session_handoff_route(session_id: str, request: Request) -> JSONResponse:
    validated, error = _guarded_session(request, session_id)
    if error is not None:
        return error
    assert validated is not None
    handoff, error = _delegate_one(
        lambda executor: executor.get_session_handoff(session_id=validated),
        "handoff",
        not_found="session not found",
    )
    if error is not None:
        return error
    return _ok({"handoff": handoff})


@router.get("/sessions/{session_id}")
def get_session_route(session_id: str, request: Request) -> JSONResponse:
    validated, error = _guarded_session(request, session_id)
    if error is not None:
        return error
    assert validated is not None
    session, error = _delegate_one(
        lambda executor: executor.get_session(session_id=validated),
        "session",
        not_found="session not found",
    )
    if error is not None:
        return error
    return _ok({"session": session})


@router.post("/jobs")
async def create_job(request: Request) -> JSONResponse:
    disabled = _disabled()
    if disabled is not None:
        return disabled
    auth = _auth_error(request)
    if auth is not None:
        return auth
    body, error = await _body(request)
    if error is not None:
        return error
    assert body is not None

    kind = contract.validate_kind(body.get("kind"))
    if kind is None:
        return _error(403, "not_supported", "unknown job kind")
    if kind != "repo_read":
        return await _create_execute_job(body, kind)
    if kind not in contract.allowed_kinds():
        return _error(403, "not_supported", "job kind is disabled")
    scope = contract.validate_scope(body.get("scope"))
    if scope not in contract.READ_SCOPES:
        return _error(403, "policy_denied", "job scope is not read-only")
    project_id = contract.validate_project_id(body.get("project_id"))
    if project_id is None or not _project_allowed(project_id):
        return _error(404, "project_not_found", "project is not allowlisted")
    if body.get("session_id") not in (None, ""):
        return _error(422, "validation_error", "repo_read must not have a session_id")
    params = body.get("params") or {}
    if not _valid_params(params):
        return _error(422, "validation_error", "invalid repo_read params")
    if contract.redact_payload(params) != params:
        return _error(422, "input_rejected", "params contain a detectable secret")
    idempotency_key = contract.validate_idempotency_key(body.get("idempotency_key"))
    if idempotency_key is None:
        return _error(422, "validation_error", "invalid idempotency_key")
    requested_by = contract.validate_actor(body.get("requested_by"))
    if requested_by is None:
        return _error(422, "validation_error", "invalid requested_by")
    if body.get("input") not in (None, {}):
        return _error(422, "validation_error", "repo_read input must be empty")

    idem_hash = contract.sha256_text(f"{requested_by}|{idempotency_key}")
    req_hash = contract.request_hash(
        {
            "kind": kind,
            "project_id": project_id,
            "session_id": None,
            "scope": scope,
            "params": params,
            "requested_by": requested_by,
        }
    )
    now = contract.utcnow()
    try:
        queue_ttl = max(60, min(86_400, int(os.environ.get("GATEWAY_QUEUE_MAX_AGE_SECONDS", "3600"))))
    except ValueError:
        queue_ttl = 3600
    job = {
        "schema": contract.JOB_SCHEMA,
        "job_id": contract.new_id("job"),
        "kind": kind,
        "project_id": project_id,
        "session_id": None,
        "scope": scope,
        "params": params,
        "status": "queued",
        "requested_by": requested_by,
        "idempotency_key_hash": idem_hash,
        "created_at": contract.to_iso(now),
        "updated_at": contract.to_iso(now),
        "expires_at": contract.iso_after(queue_ttl, now=now),
        "attempts": 0,
        "max_attempts": 4,
        "result": None,
        "error": None,
        "error_code": None,
        "version": 1,
    }
    try:
        result, stored = gateway_store.get_store().create_job(
            job, idempotency_key=idem_hash, request_hash=req_hash
        )
    except Exception as exc:  # noqa: BLE001
        return _error(503, "store_unavailable", contract.safe_error(exc), retryable=True)
    if result == "conflict":
        return _error(409, "idempotency_conflict", "idempotency key reused with another body")
    if result == "duplicate":
        return JSONResponse(
            status_code=200,
            content={
                "schema_version": contract.GATEWAY_SCHEMA,
                "job_id": stored.get("job_id"),
                "status": stored.get("status"),
                "deduplicated": True,
            },
            headers={"Idempotency-Replayed": "true", "Cache-Control": "no-store"},
        )

    store = gateway_store.get_store()
    try:
        import registry

        registry.get_queue_provider().enqueue(
            "gateway.repo_read",
            {"schema": contract.TASK_SCHEMA, "job_id": job["job_id"], "kind": "repo_read"},
            queue="gateway",
        )
    except Exception as exc:  # noqa: BLE001
        store.update_job(
            job["job_id"],
            status="failed",
            error=contract.safe_error(exc),
            error_code="queue_unavailable",
            finished_at=contract.to_iso(),
        )
        try:
            store.append_event(
                event_type="job.failed",
                payload={"job_id": job["job_id"], "error_code": "queue_unavailable"},
                job_id=job["job_id"],
                project_id=project_id,
            )
        except Exception:  # noqa: BLE001 - event failure must not mask 503
            pass
        return _error(503, "queue_unavailable", "could not enqueue gateway job", retryable=True)

    try:
        store.append_event(
            event_type="job.queued",
            payload={"job_id": job["job_id"], "kind": kind},
            job_id=job["job_id"],
            project_id=project_id,
        )
    except Exception:  # noqa: BLE001 - job is already queued
        pass
    return JSONResponse(
        status_code=202,
        content={
            "schema_version": contract.GATEWAY_SCHEMA,
            "job_id": job["job_id"],
            "kind": kind,
            "project_id": project_id,
            "scope": scope,
            "status": "queued",
            "created_at": job["created_at"],
            "expires_at": job["expires_at"],
            "deduplicated": False,
            "poll_url": f"/api/gateway/jobs/{job['job_id']}",
            "events_url": f"/api/gateway/events?since=0&job_id={job['job_id']}",
        },
        headers={"Location": f"/api/gateway/jobs/{job['job_id']}", "Cache-Control": "no-store"},
    )


@router.get("/jobs/{job_id}")
def get_job(job_id: str, request: Request) -> JSONResponse:
    disabled = _disabled()
    if disabled is not None:
        return disabled
    auth = _auth_error(request)
    if auth is not None:
        return auth
    try:
        job = gateway_store.get_store().get_job(job_id)
    except Exception as exc:  # noqa: BLE001
        return _error(503, "store_unavailable", contract.safe_error(exc), retryable=True)
    if job is None:
        return _error(404, "job_not_found", "job not found")
    return JSONResponse(
        status_code=200,
        content={"schema_version": contract.GATEWAY_SCHEMA, "job": _public_job(job)},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/jobs")
def list_jobs(request: Request) -> JSONResponse:
    disabled = _disabled()
    if disabled is not None:
        return disabled
    auth = _auth_error(request)
    if auth is not None:
        return auth
    try:
        limit = max(1, min(100, int(request.query_params.get("limit", "20"))))
    except ValueError:
        return _error(422, "validation_error", "invalid limit")
    status = request.query_params.get("status") or None
    project_id = request.query_params.get("project_id") or None
    if status and status not in contract.JOB_STATUSES:
        return _error(422, "validation_error", "invalid status")
    if project_id and contract.validate_project_id(project_id) is None:
        return _error(422, "validation_error", "invalid project_id")
    try:
        jobs = gateway_store.get_store().list_jobs(
            limit=limit, status=status, project_id=project_id
        )
    except Exception as exc:  # noqa: BLE001
        return _error(503, "store_unavailable", contract.safe_error(exc), retryable=True)
    return JSONResponse(
        status_code=200,
        content={
            "schema_version": contract.GATEWAY_SCHEMA,
            "items": [_public_job(job) for job in jobs],
            "has_more": False,
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get("/events")
def list_events(request: Request) -> JSONResponse:
    disabled = _disabled()
    if disabled is not None:
        return disabled
    auth = _auth_error(request)
    if auth is not None:
        return auth
    try:
        since = max(0, int(request.query_params.get("since", "0")))
        limit = max(1, min(200, int(request.query_params.get("limit", "50"))))
    except ValueError:
        return _error(422, "validation_error", "invalid cursor or limit")
    job_id = request.query_params.get("job_id") or None
    try:
        events = gateway_store.get_store().list_events(since=since, limit=limit)
    except Exception as exc:  # noqa: BLE001
        return _error(503, "store_unavailable", contract.safe_error(exc), retryable=True)
    if job_id:
        events = [event for event in events if event.get("job_id") == job_id]
    next_since = max([int(event.get("sequence", 0)) for event in events], default=since)
    return JSONResponse(
        status_code=200,
        content={
            "schema_version": contract.GATEWAY_SCHEMA,
            "events": events,
            "next_since": str(next_since),
            "has_more": False,
            "truncated": False,
        },
        headers={"Cache-Control": "no-store"},
    )


@router.post("/approvals")
async def create_approval(request: Request) -> JSONResponse:
    disabled = _disabled()
    if disabled is not None:
        return disabled
    auth = _auth_error(request)
    if auth is not None:
        return auth
    body, error = await _body(request)
    if error is not None:
        return error
    assert body is not None
    scope = contract.validate_scope(body.get("scope"))
    if scope not in contract.EXECUTE_SCOPES:
        return _error(422, "validation_error", "approval scope must be an execute scope")
    project_id = contract.validate_project_id(body.get("project_id"))
    if project_id is None or not _project_allowed(project_id):
        return _error(404, "project_not_found", "project is not allowlisted")
    session_id = body.get("session_id")
    if scope.startswith("session:") and contract.validate_session_id(session_id) is None:
        return _error(422, "validation_error", "invalid session_id")
    if session_id not in (None, "") and contract.validate_session_id(session_id) is None:
        return _error(422, "validation_error", "invalid session_id")
    requested_by = contract.validate_actor(body.get("requested_by"))
    if requested_by is None:
        return _error(422, "validation_error", "invalid requested_by")
    kind = _approval_kind(scope, body.get("kind"))
    if kind is None:
        return _error(422, "validation_error", "invalid approval kind")
    try:
        ttl = max(30, min(3600, int(body.get("ttl_seconds", 300))))
    except (TypeError, ValueError):
        return _error(422, "validation_error", "invalid ttl_seconds")
    params = body.get("params") or {}
    if not isinstance(params, dict) or contract.redact_payload(params) != params:
        return _error(422, "input_rejected", "params contain a detectable secret")
    params_hash = contract.sha256_text(contract.canonical_json(params))
    input_sha = str(body.get("input_sha256") or "")[:80]
    nonce = os.urandom(32).hex()
    approval_id = contract.new_id("apr")
    now = contract.utcnow()
    approval = {
        "schema": contract.APPROVAL_SCHEMA,
        "approval_id": approval_id,
        "kind": kind,
        "scope": scope,
        "project_id": project_id,
        "session_id": session_id or None,
        "params_hash": params_hash,
        "input_sha256": input_sha,
        "status": "pending",
        "requested_by": requested_by,
        "nonce_hash": contract.sha256_text(nonce),
        "requested_at": contract.to_iso(now),
        "expires_at": contract.iso_after(ttl, now=now),
        "approved_by": None,
        "approved_at": None,
        "used_at": None,
        "used_by_job_id": None,
        "version": 1,
    }
    try:
        gateway_store.get_store().create_approval(approval)
    except Exception as exc:  # noqa: BLE001
        return _error(503, "store_unavailable", contract.safe_error(exc), retryable=True)
    return JSONResponse(
        status_code=201,
        content={
            "schema_version": contract.GATEWAY_SCHEMA,
            "approval_id": approval_id,
            "status": "pending",
            "nonce": nonce,
            "kind": kind,
            "scope": scope,
            "project_id": project_id,
            "session_id": session_id or None,
            "params_hash": params_hash,
            "input_sha256": input_sha,
            "requested_by": requested_by,
            "requested_at": approval["requested_at"],
            "expires_at": approval["expires_at"],
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get("/approvals/{approval_id}")
def get_approval(approval_id: str, request: Request) -> JSONResponse:
    disabled = _disabled()
    if disabled is not None:
        return disabled
    auth = _auth_error(request)
    if auth is not None:
        return auth
    try:
        approval = gateway_store.get_store().get_approval(approval_id)
    except Exception as exc:  # noqa: BLE001
        return _error(503, "store_unavailable", contract.safe_error(exc), retryable=True)
    if approval is None:
        return _error(404, "approval_not_found", "approval not found")
    return JSONResponse(
        status_code=200,
        content={"schema_version": contract.GATEWAY_SCHEMA, "approval": _public_approval(approval)},
        headers={"Cache-Control": "no-store"},
    )


async def _decide(approval_id: str, request: Request, *, decision: str) -> JSONResponse:
    disabled = _disabled()
    if disabled is not None:
        return disabled
    auth = _auth_error(request)
    if auth is not None:
        return auth
    body, error = await _body(request)
    if error is not None:
        return error
    assert body is not None
    nonce = str(body.get("nonce") or "")
    if not nonce:
        return _error(403, "approval_invalid", "nonce is required")
    actor = contract.validate_actor(body.get("approver") or body.get("actor") or "operator")
    if actor is None:
        return _error(422, "validation_error", "invalid approver")
    store = gateway_store.get_store()
    try:
        outcome, approval = store.decide_approval(
            approval_id,
            decision=decision,
            nonce_hash=contract.sha256_text(nonce),
            actor=actor,
        )
    except Exception as exc:  # noqa: BLE001
        return _error(503, "store_unavailable", contract.safe_error(exc), retryable=True)
    if outcome == "not_found":
        return _error(404, "approval_not_found", "approval not found")
    if outcome == "expired":
        return _error(410, "approval_expired", "approval has expired")
    if outcome == "invalid_nonce":
        return _error(403, "approval_invalid", "invalid nonce")
    if outcome != "ok":
        return _error(409, "approval_already_decided", "approval is not pending")
    assert approval is not None
    try:
        store.append_event(
            event_type=f"approval.{decision}",
            payload={"approval_id": approval_id, "actor": actor},
            approval_id=approval_id,
            project_id=approval.get("project_id"),
            session_id=approval.get("session_id"),
        )
    except Exception:  # noqa: BLE001 - decision is already persisted
        pass
    return JSONResponse(
        status_code=200,
        content={"schema_version": contract.GATEWAY_SCHEMA, "approval": _public_approval(approval)},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/approvals/{approval_id}/approve")
async def approve(approval_id: str, request: Request) -> JSONResponse:
    return await _decide(approval_id, request, decision="approved")


@router.post("/approvals/{approval_id}/deny")
async def deny(approval_id: str, request: Request) -> JSONResponse:
    return await _decide(approval_id, request, decision="denied")


__all__ = ["router"]
