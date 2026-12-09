"""FastAPI API.  **Enqueues only** - never executes backup work inline.

Auth: ``POST /api/tasks/{name}/trigger``, ``GET /ready`` and the introspection
endpoints (``/api/providers``, ``/api/schedules``, ``/api/tasks``) require
``Authorization: Bearer <API_TOKEN>`` (header only; ``?token=`` is never accepted).
``GET /health`` is public but minimal (liveness only).

Env: API_TOKEN, QUEUE_PROVIDER, ... (see README).  No secrets are returned.
Docs/OpenAPI are disabled by default and always in production
(``BACKUP_DRIVE_ENABLE_DOCS=1`` enables them locally/non-production only).
"""

from __future__ import annotations

import logging
import os
import secrets
from typing import Any, Optional

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

import clocks
import registry
import tasks as core_tasks
from application_api import router as application_router
from gateway_api import router as gateway_router
from personal_api import router as personal_router

log = logging.getLogger("backup_drive.api")

# Docs/OpenAPI off by default and always off in production: they enumerate the
# attack surface. Opt in explicitly for local debugging only.
def _is_production() -> bool:
    return any(
        (os.environ.get(k) or "").strip().lower() == "production"
        for k in ("ENVIRONMENT", "APP_ENV", "NODE_ENV")
    )


def _docs_enabled() -> bool:
    return not _is_production() and os.environ.get("BACKUP_DRIVE_ENABLE_DOCS") == "1"


_enable_docs = _docs_enabled()
app = FastAPI(
    title="backup-drive",
    version="1.0.0",
    description="Pluggable state-only backup microservice. API enqueues; worker/beat execute.",
    docs_url="/docs" if _enable_docs else None,
    redoc_url="/redoc" if _enable_docs else None,
    openapi_url="/openapi.json" if _enable_docs else None,
)
app.include_router(gateway_router)
app.include_router(personal_router)
app.include_router(application_router)

_bearer = HTTPBearer(auto_error=False)

# allowed payload keys per task (strictly validated; everything else ignored)
_TASK_PAYLOAD_KEYS: dict[str, set[str]] = {
    core_tasks.TASK_SYNC_LATEST: {"remote_folder", "remote_name", "dry_run"},
    core_tasks.TASK_ARCHIVE_OLD: {"max_age_days", "retention", "remote_folder", "dry_run"},
}


def _api_token() -> Optional[str]:
    return os.environ.get("API_TOKEN")


async def _check_bearer(credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer)) -> None:
    expected = _api_token()
    if not expected:
        raise HTTPException(status_code=503, detail="API_TOKEN not configured")
    provided = credentials.credentials if credentials else ""
    if not secrets.compare_digest(str(provided), str(expected)):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid or missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )


# --------------------------------------------------------------------------- #
# health
# --------------------------------------------------------------------------- #
@app.get("/health", tags=["health"])
def health() -> dict[str, Any]:
    return {"ok": True, "service": "backup-drive"}


@app.get("/ready", tags=["health"])
def ready(_: None = Depends(_check_bearer)) -> JSONResponse:
    checks: dict[str, bool] = {}
    try:
        checks["queue"] = registry.get_queue_provider().healthcheck()
    except Exception:  # noqa: BLE001
        checks["queue"] = False
    try:
        checks["source"] = registry.get_source_provider().healthcheck()
    except Exception:  # noqa: BLE001
        checks["source"] = False
    try:
        checks["destination"] = registry.get_destination_provider().healthcheck()
    except Exception:  # noqa: BLE001
        checks["destination"] = False
    is_ready = all(checks.values())
    return JSONResponse(status_code=200 if is_ready else 503, content={"ready": is_ready, "checks": checks})


# --------------------------------------------------------------------------- #
# introspection
# --------------------------------------------------------------------------- #
@app.get("/api/providers", tags=["introspection"])
def api_providers(_: None = Depends(_check_bearer)) -> dict[str, Any]:
    info: dict[str, Any] = {"registered": registry.registered()}
    import os

    env = os.environ
    active: dict[str, Any] = {}
    for kind, getter in (
        ("queue", registry.get_queue_provider),
        ("destination", registry.get_destination_provider),
        ("source", registry.get_source_provider),
        ("schedule", registry.get_schedule_provider),
    ):
        try:
            provider = getter(env)
            active[kind] = provider.describe().to_dict()
        except Exception as exc:  # noqa: BLE001
            active[kind] = {"kind": kind, "error": _safe_error(exc)}
    info["active"] = active
    info["selected"] = {
        "QUEUE_PROVIDER": env.get("QUEUE_PROVIDER", "celery"),
        "DESTINATION_PROVIDER": env.get("DESTINATION_PROVIDER", "gdrive"),
        "SOURCE_PROVIDER": env.get("SOURCE_PROVIDER", "opencode_backup"),
        "SCHEDULE_PROVIDER": env.get("SCHEDULE_PROVIDER", "static"),
    }
    return info


@app.get("/api/schedules", tags=["introspection"])
def api_schedules(_: None = Depends(_check_bearer)) -> dict[str, Any]:
    provider = registry.get_schedule_provider()
    schedules = [s.to_dict() for s in provider.schedules()]
    return {
        "provider": provider.describe().to_dict(),
        "schedules": schedules,
        "beat_schedule_keys": sorted(clocks.to_beat_schedule([s for s in provider.schedules() if s.enabled]).keys()),
    }


@app.get("/api/tasks", tags=["introspection"])
def api_tasks(_: None = Depends(_check_bearer)) -> dict[str, Any]:
    return {
        "tasks": [
            {"name": name, "payload_keys": sorted(keys)}
            for name, keys in sorted(_TASK_PAYLOAD_KEYS.items())
        ],
        "trigger": "POST /api/tasks/{name}/trigger  (Bearer API_TOKEN; JSON body optional payload)",
    }


# --------------------------------------------------------------------------- #
# trigger
# --------------------------------------------------------------------------- #
@app.post("/api/tasks/{name}/trigger", status_code=status.HTTP_202_ACCEPTED, tags=["tasks"])
async def trigger_task(
    name: str,
    request: Request,
    _: None = Depends(_check_bearer),
) -> dict[str, Any]:
    if name not in _TASK_PAYLOAD_KEYS:
        raise HTTPException(status_code=404, detail=f"unknown task {name!r}; known: {sorted(_TASK_PAYLOAD_KEYS)}")

    payload = await _json_body(request)
    allowed = _TASK_PAYLOAD_KEYS[name]
    clean = {k: v for k, v in payload.items() if k in allowed}
    ignored = sorted(set(payload) - allowed)

    queue = registry.get_queue_provider()
    job_id = queue.enqueue(name, clean)
    log.info("triggered task=%s job_id=%s ignored_keys=%s", name, job_id, ignored)
    return {"accepted": True, "task": name, "job_id": job_id, "payload": clean, "ignored_keys": ignored}


async def _json_body(request: Request) -> dict[str, Any]:
    if not (request.headers.get("content-length") or request.headers.get("transfer-encoding")):
        return {}
    try:
        body = await request.body()
    except Exception:  # noqa: BLE001
        return {}
    if not body:
        return {}
    import json

    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail=f"invalid JSON body: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="JSON body must be an object")
    return data


def _safe_error(exc: Exception) -> str:
    from core.redact import redact

    return redact(f"{type(exc).__name__}: {exc}")


# --------------------------------------------------------------------------- #
# WAHA webhook (additive, feature-flagged)
# --------------------------------------------------------------------------- #
MAX_WEBHOOK_BYTES = 64 * 1024


@app.post("/api/waha/webhook", tags=["webhooks"])
async def waha_webhook(request: Request) -> JSONResponse:
    """Receive WAHA group events.  Never executes commands and never returns 5xx."""
    try:
        return await _handle_waha_webhook(request)
    except Exception as exc:  # noqa: BLE001 - webhook must never 5xx
        log.warning("waha webhook internal error: %s", _safe_error(exc))
        return JSONResponse(status_code=200, content={"ok": False, "reason": "internal_error"})


async def _handle_waha_webhook(request: Request) -> JSONResponse:
    import hmac

    import observability
    import waha

    if not waha.waha_enabled():
        return JSONResponse(status_code=200, content={"ok": True, "skipped": True, "reason": "disabled"})

    raw = await request.body()
    if len(raw) > MAX_WEBHOOK_BYTES:
        return JSONResponse(status_code=413, content={"ok": False, "reason": "too_large"})

    import os

    static_secret = os.environ.get("WAHA_WEBHOOK_SECRET") or ""
    hmac_key = os.environ.get("WAHA_WEBHOOK_HMAC_KEY") or ""
    if not static_secret and not hmac_key:
        # Fail closed for processing, but do not make WAHA retry forever.
        return JSONResponse(status_code=200, content={"ok": False, "reason": "webhook_not_configured"})

    static_ok = False
    if static_secret:
        provided = (
            request.headers.get("X-Webhook-Secret")
            or request.headers.get("X-WAHA-Webhook-Secret")
            or ""
        )
        auth = request.headers.get("Authorization") or ""
        if auth.lower().startswith("bearer "):
            provided = provided or auth.split(None, 1)[1]
        static_ok = bool(provided) and hmac.compare_digest(str(provided), str(static_secret))

    hmac_ok = False
    if hmac_key:
        algorithm = request.headers.get("X-Webhook-Hmac-Algorithm") or "sha512"
        hmac_ok = waha.verify_webhook_hmac(raw, request.headers.get("X-Webhook-Hmac"), hmac_key, algorithm)

    if not (static_ok or hmac_ok):
        return JSONResponse(status_code=401, content={"ok": False, "reason": "invalid_signature"})

    import json

    try:
        payload = json.loads(raw.decode("utf-8")) if raw else None
    except Exception:  # noqa: BLE001
        return JSONResponse(status_code=400, content={"ok": False, "reason": "invalid_json"})

    kind, info = observability.classify_webhook_event(payload)
    if kind == "invalid":
        return JSONResponse(status_code=400, content={"ok": False, "reason": "invalid_payload"})
    if kind.startswith("ignored_") or kind == "command":
        reason = "command_disabled" if kind == "command" else kind.replace("ignored_", "")
        return JSONResponse(
            status_code=200,
            content={"ok": True, "action": "ignored", "reason": reason},
        )

    # Only the configured observability group is accepted when configured.
    configured_group = os.environ.get("WAHA_GROUP_ID") or ""
    if configured_group and info.get("chat") != configured_group:
        return JSONResponse(status_code=200, content={"ok": True, "action": "ignored", "reason": "other_group"})

    event_id = observability.event_id_for(payload if isinstance(payload, dict) else {}, raw)
    redis = observability.get_redis()
    acquired, degraded = observability.try_acquire(
        redis, f"{observability.WEBHOOK_PREFIX}:{event_id}", observability.DEFAULT_WEBHOOK_EVENT_TTL
    )
    if not acquired:
        return JSONResponse(
            status_code=200,
            content={"ok": True, "action": "duplicate", "reason": "event_already_processed"},
        )

    # P1 intentionally records nothing: the event is acknowledged and ignored.
    return JSONResponse(
        status_code=200,
        content={
            "ok": True,
            "action": "recorded",
            "reason": "group_message",
            "event_id": event_id,
            "degraded": ["dedupe"] if degraded else [],
        },
    )


# --------------------------------------------------------------------------- #
# Sales webhook (additive, feature-flagged; same never-5xx pattern as WAHA)
# --------------------------------------------------------------------------- #
@app.post("/api/sales/webhook/{platform}", tags=["webhooks"])
async def sales_webhook(platform: str, request: Request, background_tasks: BackgroundTasks) -> JSONResponse:
    """Receive checkout sale webhooks. Never executes commands, never returns 5xx.

    Flag ``SALES_WEBHOOK_ENABLED`` OFF -> 200 ``{"status": "not_configured"}``.
    Flag ON + missing per-platform secret -> 403 ``not_configured``;
    flag ON + invalid secret/signature -> 403 ``invalid_signature``.
    """
    try:
        return await _handle_sales_webhook(platform, request, background_tasks)
    except Exception as exc:  # noqa: BLE001 - webhook must never 5xx
        log.warning("sales webhook internal error: %s", _safe_error(exc))
        return JSONResponse(status_code=200, content={"status": "internal_error"})


@app.get("/api/sales/summary", tags=["sales"])
async def sales_summary_route(_: None = Depends(_check_bearer)) -> JSONResponse:
    """Aggregate revenue by platform/status (no PII). The panel proxies here."""
    import sales

    try:
        return JSONResponse(sales.sales_summary())
    except Exception as exc:  # noqa: BLE001 - summary never 5xx
        log.warning("sales summary failed: %s", _safe_error(exc))
        return JSONResponse(sales.empty_summary())


async def _handle_sales_webhook(
    platform: str, request: Request, background_tasks: BackgroundTasks
) -> JSONResponse:
    import json
    import os

    import sales

    plat = str(platform or "").strip().lower()
    if plat not in sales.PLATFORMS:
        return JSONResponse(status_code=404, content={"status": "unknown_platform"})

    if not sales.sales_enabled():
        return JSONResponse(status_code=200, content={"status": "not_configured"})

    raw = await request.body()
    if len(raw) > MAX_WEBHOOK_BYTES:
        return JSONResponse(status_code=413, content={"status": "too_large"})

    secret = os.environ.get(sales.secret_env_name(plat)) or ""
    if not secret:
        return JSONResponse(status_code=403, content={"status": "not_configured"})
    if not sales.auth_ok(request.headers, raw, secret):
        return JSONResponse(status_code=403, content={"status": "invalid_signature"})

    try:
        payload = json.loads(raw.decode("utf-8")) if raw else None
    except Exception:  # noqa: BLE001
        return JSONResponse(status_code=400, content={"status": "invalid_json"})
    if not isinstance(payload, dict):
        return JSONResponse(status_code=400, content={"status": "invalid_payload"})

    try:
        normalized = sales.normalize_payload(plat, payload)
    except ValueError:
        return JSONResponse(status_code=400, content={"status": "invalid_payload"})

    action = sales.record_sale(normalized)
    log.info(
        "sales webhook platform=%s event_id=%s status=%s amount_cents=%s action=%s",
        plat,
        normalized.get("event_id"),
        normalized.get("status"),
        normalized.get("amount_cents"),
        action,
    )
    if action in ("inserted", "updated"):
        # buyer_email is stripped before the alert path; rendering ignores it too.
        alert_payload = {k: v for k, v in normalized.items() if k != "buyer_email"}
        background_tasks.add_task(sales.send_sale_alert, alert_payload)
    return JSONResponse(
        status_code=200,
        content={
            "status": "duplicate" if action == "duplicate" else "recorded",
            "action": action,
            "platform": plat,
            "event_id": normalized.get("event_id"),
        },
    )
