"""Flag-gated HTTP routes for external ATS / Gupy applications.

The endpoints expose the safe two-phase flow from :mod:`application_channels`
through :class:`personal_ats.AtsOps`:

* ``POST /api/personal/ats/prepare`` opens and fills the form, stopping before
  submit.  A one-time ``confirmation_token`` is returned only for a
  ``preview_ready`` result.
* ``POST /api/personal/ats/submit`` consumes that token and submits at most
  once.  The token is never echoed back or logged.

Auth mirrors :mod:`personal_api`: ``PERSONAL_OPS_ENABLED`` must be truthy,
``PERSONAL_OPS_TOKEN`` must be configured, and the request must carry the
matching ``Authorization: Bearer`` header.  A missing/incorrect configuration
fails closed (``503``/``401``).  The ATS-specific flag
``PERSONAL_OPS_ATS_ENABLED`` is enforced inside :mod:`personal_ats`; when it is
off, prepare/submit return ``409 needs_human`` with ``channels_disabled`` and
never touch the browser.

The module imports no browser driver: the real adapter is only built on the
first enabled request via :func:`personal_linkedin.build_apply_browser_from_env`.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import threading
from typing import Any, Mapping, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

import personal_ats

log = logging.getLogger("backup_drive.application_api")

router = APIRouter(prefix="/api/personal/ats", tags=["personal-ats"])

MAX_BODY_BYTES = 1_000_000

_STATUS_PREVIEW_READY = "preview_ready"
_STATUS_SUBMITTED = "submitted"
_STATUS_NEEDS_HUMAN = "needs_human"

#: Result fields that are safe to return.  Tokens and artifacts are handled
#: explicitly and arbitrary provider text is never copied through.
_SAFE_FIELDS = (
    "status",
    "channel",
    "job_url",
    "reason",
    "filled_fields",
    "unknown_fields",
    "steps",
    "confirmation_required",
    "submitted",
)

_ats_ops: Optional[personal_ats.AtsOps] = None
_ats_ops_lock = threading.Lock()


# --------------------------------------------------------------------------- #
# Auth / config
# --------------------------------------------------------------------------- #
def _truthy(value: object) -> bool:
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on", "y", "t"}


def _enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    source = os.environ if env is None else env
    return _truthy(source.get("PERSONAL_OPS_ENABLED"))


def _token(env: Optional[Mapping[str, str]] = None) -> str:
    source = os.environ if env is None else env
    return (source.get("PERSONAL_OPS_TOKEN") or "").strip()


def _token_matches(provided: str, expected: str) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def _error(
    status_code: int,
    code: str,
    *,
    headers: Optional[Mapping[str, str]] = None,
) -> JSONResponse:
    merged = {"Cache-Control": "no-store"}
    if headers:
        merged.update(headers)
    return JSONResponse(status_code=status_code, content={"error": code}, headers=merged)


def _guard(request: Request) -> Optional[Response]:
    if not _enabled():
        return _error(503, "personal_ops_disabled")

    expected = _token()
    if not expected:
        return _error(503, "not_configured")

    header = request.headers.get("authorization") or ""
    if not header.lower().startswith("bearer "):
        return _error(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})
    provided = header.split(None, 1)[1].strip()
    if not _token_matches(provided, expected):
        return _error(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})
    return None


# --------------------------------------------------------------------------- #
# Orchestration singleton
# --------------------------------------------------------------------------- #
def build_ats_ops(env: Optional[Mapping[str, str]] = None) -> personal_ats.AtsOps:
    """Build the orchestration object; the browser adapter stays lazy."""

    return personal_ats.AtsOps(env=env)


def get_ats_ops() -> personal_ats.AtsOps:
    """Return the process-wide orchestration singleton.

    The singleton is required because ``prepare`` and ``submit`` must share the
    same in-memory attempt and its one-time token.
    """

    global _ats_ops
    if _ats_ops is None:
        with _ats_ops_lock:
            if _ats_ops is None:
                _ats_ops = build_ats_ops()
    return _ats_ops


def reset_ats_ops() -> None:
    """Drop the singleton (tests and config reloads only)."""

    global _ats_ops
    with _ats_ops_lock:
        _ats_ops = None


# --------------------------------------------------------------------------- #
# Request / response helpers
# --------------------------------------------------------------------------- #
async def _read_json(
    request: Request,
    *,
    allow_empty: bool = False,
) -> Optional[Mapping[str, Any]]:
    try:
        raw = await request.body()
    except Exception:  # noqa: BLE001 - request boundary
        return None
    if len(raw) > MAX_BODY_BYTES:
        return None
    if not raw.strip():
        return {} if allow_empty else None
    try:
        parsed = json.loads(raw)
    except Exception:  # noqa: BLE001 - malformed JSON is a client error
        return None
    if not isinstance(parsed, Mapping):
        return None
    return parsed


def _shape(result: object, *, include_token: bool) -> Optional[dict[str, Any]]:
    data: object = result
    to_dict = getattr(result, "to_dict", None)
    if callable(to_dict):
        try:
            data = to_dict(include_confirmation_token=include_token)
        except TypeError:
            data = to_dict()
    if not isinstance(data, Mapping):
        return None

    payload: dict[str, Any] = {}
    for key in _SAFE_FIELDS:
        if key not in data:
            continue
        value = data[key]
        if key in {"filled_fields", "unknown_fields"}:
            value = [str(item) for item in (value or [])][:50]
        payload[key] = value

    if include_token and payload.get("status") == _STATUS_PREVIEW_READY:
        token = data.get("confirmation_token")
        if isinstance(token, str) and token:
            payload["confirmation_token"] = token
    return payload


def _response(result: object, *, include_token: bool) -> Response:
    payload = _shape(result, include_token=include_token)
    if not payload or "status" not in payload:
        return _error(502, "ats_error")

    status = str(payload.get("status") or "")
    headers = {"Cache-Control": "no-store"}
    if status in {_STATUS_PREVIEW_READY, _STATUS_SUBMITTED}:
        return JSONResponse(status_code=200, content=payload, headers=headers)
    if status == _STATUS_NEEDS_HUMAN:
        payload["error"] = "needs_human"
        return JSONResponse(status_code=409, content=payload, headers=headers)
    # ``uncertain`` and any unknown state must never look like success.
    payload["error"] = "uncertain"
    return JSONResponse(status_code=503, content=payload, headers=headers)


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@router.post("/prepare", tags=["personal-ats"])
async def ats_prepare(request: Request) -> Response:
    guard = _guard(request)
    if guard is not None:
        return guard

    body = await _read_json(request)
    if body is None:
        return _error(400, "invalid_body")

    job_url = body.get("job_url", body.get("url"))
    if not isinstance(job_url, str) or not job_url.strip():
        return _error(400, "invalid_job_url")

    channel = body.get("channel", "")
    if channel is None:
        channel = ""
    if not isinstance(channel, str):
        return _error(400, "invalid_channel")

    profile = body.get("profile", {})
    if profile is None:
        profile = {}
    if not isinstance(profile, Mapping):
        return _error(400, "invalid_profile")

    cv_ref = body.get("cv_ref")
    if cv_ref is not None and not isinstance(cv_ref, str):
        return _error(400, "invalid_cv_ref")

    try:
        result = await run_in_threadpool(
            get_ats_ops().prepare,
            job_url.strip(),
            channel.strip(),
            dict(profile),
            cv_ref.strip() if isinstance(cv_ref, str) else None,
        )
    except personal_ats.AtsOpsUnavailable:
        return _error(503, "ats_unavailable")
    except (TypeError, ValueError):
        return _error(400, "invalid_request")
    except Exception:  # noqa: BLE001 - never leak a traceback or config
        log.warning("personal ats prepare failed")
        return _error(503, "ats_unavailable")

    return _response(result, include_token=True)


@router.post("/browser", tags=["personal-ats"])
async def ats_browser(request: Request) -> Response:
    """One granular browser action for the conversational agent."""

    guard = _guard(request)
    if guard is not None:
        return guard

    body = await _read_json(request)
    if body is None:
        return _error(400, "invalid_body")

    action = body.get("action")
    if not isinstance(action, str) or not action.strip():
        return _error(400, "invalid_action")
    selector = body.get("selector", "")
    if selector is None:
        selector = ""
    if not isinstance(selector, str):
        return _error(400, "invalid_selector")
    value = body.get("value", "")
    if value is None:
        value = ""
    if not isinstance(value, str):
        return _error(400, "invalid_value")
    allow_submit = _truthy(body.get("allow_submit", False))

    try:
        result = await run_in_threadpool(
            get_ats_ops().browser_action,
            action.strip(),
            selector.strip(),
            value,
            allow_submit=allow_submit,
        )
    except personal_ats.AtsOpsUnavailable:
        return _error(503, "ats_unavailable")
    except (TypeError, ValueError):
        return _error(400, "invalid_request")
    except Exception:  # noqa: BLE001 - never leak a traceback or config
        log.warning("personal ats browser action failed")
        return _error(503, "ats_unavailable")

    return JSONResponse(
        status_code=200,
        content=result,
        headers={"Cache-Control": "no-store"},
    )


@router.post("/submit", tags=["personal-ats"])
async def ats_submit(request: Request) -> Response:
    guard = _guard(request)
    if guard is not None:
        return guard

    body = await _read_json(request)
    if body is None:
        return _error(400, "invalid_body")

    token = body.get("confirmation_token", body.get("token", ""))
    if token is None:
        token = ""
    if not isinstance(token, str):
        return _error(400, "invalid_confirmation")

    try:
        result = await run_in_threadpool(get_ats_ops().submit, token)
    except personal_ats.AtsOpsUnavailable:
        return _error(503, "ats_unavailable")
    except (TypeError, ValueError):
        return _error(400, "invalid_confirmation")
    except Exception:  # noqa: BLE001 - never leak a traceback or config
        log.warning("personal ats submit failed")
        return _error(503, "ats_unavailable")

    # The token is never echoed back, regardless of the state machine result.
    return _response(result, include_token=False)
