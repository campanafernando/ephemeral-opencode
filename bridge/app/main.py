"""Thin FastAPI canary: health/ready, notify, bots, session, prompt, sales.

Scope is intentionally small. No Telegram transport, memory, persona, wait/log,
SSE or panel cookie auth in this canary.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .auth import _bearer, require_internal, require_sales
from .config import Settings
from .db import PostgresStore
from .errors import ApiError
from .models import NotifyRequest, PromptRequest, SaleEventRequest, SessionResolveRequest
from .opencode import OpenCodeClient, UpstreamError, session_id_from
from .sales import (
    PLATFORMS,
    auth_ok,
    build_summary,
    empty_summary,
    normalize_payload,
    render_sale_alert,
)

log = logging.getLogger("bridge")

_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_MSG = re.compile(r"^msg_[A-Za-z0-9._:-]{1,90}$")
_DIR = re.compile(r"^/[A-Za-z0-9._/-]{1,499}$")
_CHAT_KEY = re.compile(r"^[0-9a-f]{40}$")
MAX_SALES_WEBHOOK_BYTES = 64 * 1024


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _store(request: Request) -> Any:
    return request.app.state.store


def _opencode(request: Request) -> Any:
    return request.app.state.opencode


def _bot_or_404(bot: dict[str, Any] | None) -> dict[str, Any]:
    if bot is None:
        raise ApiError(404, "bot_not_found", "bot not found")
    return bot


def _enabled(bot: dict[str, Any]) -> None:
    if not bot.get("enabled", False):
        raise ApiError(409, "bot_disabled", "bot is disabled")


def _public_bot(bot: dict[str, Any]) -> dict[str, Any]:
    fields = (
        "slug",
        "display_name",
        "domain",
        "emoji",
        "enabled",
        "telegram_username",
        "default_model",
        "default_agent",
        "directory",
        "current_session_id",
    )
    return {key: bot.get(key) for key in fields}


def _directory(value: str | None, fallback: str) -> str:
    path = (value or fallback or "").strip()
    if not _DIR.match(path) or ".." in path.split("/"):
        raise ApiError(400, "invalid_directory", "directory must be an absolute safe path")
    return path


def _fingerprint(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _deterministic_session_id(slug: str, epoch: int) -> str:
    digest = hashlib.sha256(("%s\x00%d" % (slug, epoch)).encode("utf-8")).hexdigest()
    return "ses_%s" % digest[:26]


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _require_admin(request: Request) -> None:
    settings = request.app.state.settings
    token = _bearer(request)
    expected = settings.admin_token or settings.internal_token
    if not token or not hmac.compare_digest(token, expected):
        raise ApiError(
            401,
            "unauthorized",
            "invalid or missing admin token",
            headers={"WWW-Authenticate": "Bearer"},
        )


async def _ingest_sale(store: Any, settings: Settings, normalized: dict[str, Any]) -> str:
    """Record one normalized sale; enqueue the sale alert on insert/update.

    The alert enqueue is best-effort (legacy behaviour: a failed alert
    never breaks ingestion) and deduped on
    ``sale:{platform}:{event_id}:{status}``, so a refund alerts once more
    while an exact replay alerts never. The normalized mapping carries
    no buyer/PII key by construction.
    """
    action = await store.record_sale(normalized)
    if action in ("inserted", "updated"):
        try:
            await store.notify(
                source="sales",
                severity="info",
                title=render_sale_alert(normalized),
                body="",
                dedupe_key="sale:%s:%s:%s"
                % (normalized["platform"], normalized["event_id"], normalized["status"]),
                bot_slug=settings.sales_notify_bot_slug,
                payload={
                    key: value
                    for key, value in normalized.items()
                    if key != "buyer_email"
                },
            )
        except Exception as exc:  # noqa: BLE001 - alert must never break ingestion
            log.warning("sale notify: %s", type(exc).__name__)
    return action


async def _handle_sales_webhook(
    platform: str, request: Request, settings: Settings, store: Any
) -> JSONResponse:
    """Legacy checkout webhook semantics, in legacy order. Never raises 5xx."""
    plat = str(platform or "").strip().lower()
    if plat not in PLATFORMS:
        return JSONResponse(status_code=404, content={"status": "unknown_platform"})

    if not settings.sales_webhook_enabled:
        return JSONResponse(status_code=200, content={"status": "not_configured"})

    raw = await request.body()
    if len(raw) > MAX_SALES_WEBHOOK_BYTES:
        return JSONResponse(status_code=413, content={"status": "too_large"})

    secret = settings.sales_webhook_secrets.get(plat.upper(), "")
    if not secret:
        return JSONResponse(status_code=403, content={"status": "not_configured"})
    if not auth_ok(request.headers, raw, secret):
        return JSONResponse(status_code=403, content={"status": "invalid_signature"})

    try:
        payload = json.loads(raw.decode("utf-8")) if raw else None
    except Exception:  # noqa: BLE001
        return JSONResponse(status_code=400, content={"status": "invalid_json"})
    if not isinstance(payload, dict):
        return JSONResponse(status_code=400, content={"status": "invalid_payload"})

    try:
        normalized = normalize_payload(plat, payload)
    except ValueError:
        return JSONResponse(status_code=400, content={"status": "invalid_payload"})

    action = await _ingest_sale(store, settings, normalized)
    log.info(
        "sales webhook platform=%s event_id=%s status=%s amount_cents=%s action=%s",
        plat,
        normalized.get("event_id"),
        normalized.get("status"),
        normalized.get("amount_cents"),
        action,
    )
    return JSONResponse(
        status_code=200,
        content={
            "status": "duplicate" if action == "duplicate" else "recorded",
            "action": action,
            "platform": plat,
            "event_id": normalized.get("event_id"),
        },
    )


# --------------------------------------------------------------------------- #
# lifespan
# --------------------------------------------------------------------------- #
def create_app(
    settings: Settings | None = None,
    *,
    store: Any | None = None,
    opencode: Any | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.store is None:
            if not settings.database_url:
                raise RuntimeError("DATABASE_URL is required when no store is injected")
            app.state.store = PostgresStore(
                settings.database_url,
                min_size=settings.pg_pool_min,
                max_size=settings.pg_pool_max,
            )
        if app.state.opencode is None:
            app.state.opencode = OpenCodeClient(
                settings.opencode_url,
                token=settings.opencode_token,
                password=settings.opencode_password,
                timeout=settings.opencode_timeout_s,
            )
        opener = getattr(app.state.store, "open", None)
        if opener is not None:
            await opener()
        try:
            yield
        finally:
            closer = getattr(app.state.store, "close", None)
            if closer is not None:
                await closer()
            aclose = getattr(app.state.opencode, "aclose", None)
            if aclose is not None:
                await aclose()

    app = FastAPI(
        title="opencode-thin-api",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.store = store
    app.state.opencode = opencode

    # ------------------------------------------------------------- errors
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status, content=exc.payload(), headers=exc.headers
        )

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, __: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "invalid_request",
                    "message": "invalid request body",
                    "retryable": False,
                }
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "not_found" if exc.status_code == 404 else "http_error"
        message = "not found" if exc.status_code == 404 else str(exc.detail)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": code,
                    "message": message,
                    "retryable": False,
                }
            },
        )

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
        log.error("unhandled error: %s", type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "internal_error",
                    "message": "internal error",
                    "retryable": False,
                }
            },
        )

    # ------------------------------------------------------------- health
    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "service": "opencode-thin-api"}

    @app.get("/ready")
    async def ready(request: Request) -> JSONResponse:
        pg_ok = False
        try:
            pg_ok = bool(await _store(request).ping())
        except Exception as exc:  # noqa: BLE001
            log.warning("ready pg: %s", type(exc).__name__)

        oc_ok = False
        try:
            await asyncio.wait_for(
                _opencode(request).info(), timeout=settings.opencode_timeout_s
            )
            oc_ok = True
        except Exception as exc:  # noqa: BLE001
            log.warning("ready opencode: %s", type(exc).__name__)

        checks = {
            "pg": "ok" if pg_ok else "error",
            "opencode": "ok" if oc_ok else "error",
            "telegram": "skipped",
        }
        ready_now = pg_ok and oc_ok
        return JSONResponse(
            status_code=200 if ready_now else 503,
            content={"ready": ready_now, "checks": checks},
        )

    # ------------------------------------------------------------- notify
    @app.post("/v1/notify", status_code=202)
    async def notify(
        body: NotifyRequest,
        request: Request,
        _: None = Depends(require_internal),
    ) -> dict[str, Any]:
        store = _store(request)
        if body.bot_slug:
            _bot_or_404(await store.get_bot(body.bot_slug))

        payload = dict(body.payload)
        if body.target:
            payload["target"] = body.target

        alert_id, deduped = await store.notify(
            source=body.source,
            severity=body.severity,
            title=body.title,
            body=body.body,
            dedupe_key=body.dedupe_key,
            bot_slug=body.bot_slug,
            payload=payload,
        )
        return {"alert_id": alert_id, "deduped": deduped}

    # --------------------------------------------------------------- bots
    @app.get("/v1/bots")
    async def list_bots(
        request: Request,
        _: None = Depends(require_internal),
    ) -> dict[str, Any]:
        bots = await _store(request).list_bots()
        return {"bots": [_public_bot(bot) for bot in bots]}

    @app.get("/v1/bots/{slug}")
    async def get_bot(
        slug: str,
        request: Request,
        _: None = Depends(require_internal),
    ) -> dict[str, Any]:
        if not _SLUG.match(slug):
            raise ApiError(404, "bot_not_found", "bot not found")
        bot = _bot_or_404(await _store(request).get_bot(slug))
        return {"bot": _public_bot(bot)}

    @app.post("/v1/bots/{slug}/session/resolve")
    async def resolve_session(
        slug: str,
        body: SessionResolveRequest,
        request: Request,
        _: None = Depends(require_internal),
    ) -> dict[str, Any]:
        store = _store(request)
        oc = _opencode(request)
        bot = _bot_or_404(await store.get_bot(slug))
        _enabled(bot)

        model = (body.model or bot.get("default_model") or "").strip()
        agent = (body.agent or bot.get("default_agent") or "").strip()
        directory = _directory(body.directory, bot.get("directory") or "")

        current = await store.current_session(slug)
        if current and not body.recycle:
            return {
                "session_id": current["opencode_session_id"],
                "created": False,
                "status": current["status"],
                "model": current["model"],
                "agent": current["agent"],
                "directory": current["directory"],
            }

        epoch = await store.session_count(slug) + 1
        session_id = _deterministic_session_id(slug, epoch)
        try:
            upstream = await oc.create_session(
                session_id=session_id,
                directory=directory,
                model=model,
                agent=agent,
                metadata={"bot_slug": slug, "epoch": epoch},
            )
        except UpstreamError as exc:
            log.warning("session create: upstream %s", exc.status)
            raise ApiError(
                503,
                "upstream_unavailable",
                "opencode unavailable",
                retryable=True,
            ) from None
        except Exception as exc:  # noqa: BLE001
            log.warning("session create: %s", type(exc).__name__)
            raise ApiError(
                503,
                "upstream_unavailable",
                "opencode unavailable",
                retryable=True,
            ) from None

        created_id = session_id_from(upstream) or session_id
        row = await store.save_session(
            slug, created_id, directory, model, agent
        )
        return {
            "session_id": row["opencode_session_id"],
            "created": True,
            "status": row["status"],
            "model": row["model"],
            "agent": row["agent"],
            "directory": row["directory"],
        }

    # ------------------------------------------------------------- prompt
    @app.post("/v1/bots/{slug}/prompt")
    async def prompt(
        slug: str,
        body: PromptRequest,
        request: Request,
        _: None = Depends(require_internal),
    ) -> dict[str, Any]:
        store = _store(request)
        oc = _opencode(request)
        bot = _bot_or_404(await store.get_bot(slug))
        _enabled(bot)

        current = await store.current_session(slug)
        if current is None:
            raise ApiError(
                409,
                "no_session",
                "resolve a session before prompting",
            )
        session_id = current["opencode_session_id"]

        if body.message_id is not None:
            if not _MSG.match(body.message_id):
                raise ApiError(
                    400,
                    "invalid_message_id",
                    "message_id must match ^msg_",
                )
            message_id = body.message_id
        else:
            message_id = "msg_%s" % uuid.uuid4().hex

        sha = _fingerprint(
            {
                "text": body.text,
                "delivery": body.delivery,
                "metadata": body.metadata,
                "session_id": session_id,
            }
        )
        scope = "prompt:%s" % slug

        if body.message_id is not None:
            cached = await store.idempotency_get(scope, message_id)
            if cached is not None:
                if not hmac.compare_digest(cached["sha"], sha):
                    raise ApiError(
                        409,
                        "idempotency_conflict",
                        "message_id reused with a different payload",
                    )
                return {**cached["response"], "deduped": True}

        try:
            await oc.prompt(
                session_id=session_id,
                message_id=message_id,
                text=body.text,
                delivery=body.delivery,
                metadata=body.metadata,
            )
            result = {
                "session_id": session_id,
                "message_id": message_id,
                "queued": True,
            }
        except UpstreamError as exc:
            if exc.status == 409:
                # OpenCode already admitted this msg_ id; do not blind retry.
                result = {
                    "session_id": session_id,
                    "message_id": message_id,
                    "queued": False,
                    "deduped": True,
                }
            else:
                log.warning("prompt: upstream %s", exc.status)
                raise ApiError(
                    503,
                    "upstream_unavailable",
                    "opencode unavailable",
                    retryable=True,
                ) from None
        except Exception as exc:  # noqa: BLE001
            log.warning("prompt: %s", type(exc).__name__)
            raise ApiError(
                503,
                "upstream_unavailable",
                "opencode unavailable",
                retryable=True,
            ) from None

        if body.message_id is not None:
            await store.idempotency_put(
                scope,
                message_id,
                sha,
                {
                    "session_id": result["session_id"],
                    "message_id": result["message_id"],
                    "queued": result["queued"],
                },
                settings.idempotency_ttl_hours,
            )
        return result

    # ------------------------------------------------------ prompt wait
    @app.get("/v1/bots/{slug}/prompt/wait")
    async def prompt_wait(
        slug: str,
        request: Request,
        message_id: str | None = None,
        timeout_s: float = 120.0,
        _: None = Depends(require_internal),
    ) -> dict[str, Any]:
        if not _SLUG.match(slug):
            raise ApiError(404, "bot_not_found", "bot not found")
        bot = _bot_or_404(await _store(request).get_bot(slug))
        _enabled(bot)
        if message_id is not None and not _MSG.match(message_id):
            raise ApiError(
                400,
                "invalid_message_id",
                "message_id must match ^msg_",
            )
        current = await _store(request).current_session(slug)
        if current is None:
            raise ApiError(409, "no_session", "resolve a session before waiting")
        timeout = min(max(float(timeout_s), 1.0), 300.0)
        try:
            text = await _opencode(request).wait_for_reply(
                session_id=current["opencode_session_id"],
                timeout_s=timeout,
                after_message_id=message_id,
            )
        except UpstreamError as exc:
            log.warning("prompt wait: upstream %s", exc.status)
            raise ApiError(
                503,
                "upstream_unavailable",
                "opencode unavailable",
                retryable=True,
            ) from None
        except Exception as exc:  # noqa: BLE001
            log.warning("prompt wait: %s", type(exc).__name__)
            raise ApiError(
                503,
                "upstream_unavailable",
                "opencode unavailable",
                retryable=True,
            ) from None
        return {
            "session_id": current["opencode_session_id"],
            "message_id": message_id,
            "replied": text is not None,
            "timed_out": text is None,
            "text": text or "",
        }

    # ----------------------------------------------------------- messages
    @app.get("/v1/bots/{slug}/messages")
    async def bot_messages(
        slug: str,
        request: Request,
        chat_key: str | None = None,
        limit: int = 20,
        _: None = Depends(require_internal),
    ) -> dict[str, Any]:
        if not _SLUG.match(slug):
            raise ApiError(404, "bot_not_found", "bot not found")
        _bot_or_404(await _store(request).get_bot(slug))
        if chat_key is not None and not _CHAT_KEY.match(chat_key):
            raise ApiError(400, "invalid_chat_key", "chat_key must be sha256 hex")
        rows = await _store(request).messages(
            slug, chat_key=chat_key, limit=max(1, min(int(limit), 100))
        )
        return {
            "messages": [
                {
                    "role": row.get("role"),
                    "content": row.get("content"),
                    "created_at": _iso(row.get("created_at")),
                }
                for row in rows
            ]
        }

    # --------------------------------------------------------------- admin
    @app.get("/v1/admin/status")
    async def admin_status(
        request: Request,
        _: None = Depends(_require_admin),
    ) -> dict[str, Any]:
        rows = await _store(request).list_pollers()
        pollers = []
        for row in rows:
            pollers.append(
                {
                    "slug": row.get("slug"),
                    "last_poll_ok_at": _iso(row.get("updated_at")),
                    "offset": int(row.get("offset") or 0),
                    "conflict": bool(row.get("conflict", False)),
                }
            )
        return {"pollers": pollers}

    # -------------------------------------------------------------- sales
    @app.post("/api/sales/webhook/{platform}")
    async def sales_webhook(platform: str, request: Request) -> JSONResponse:
        """Public checkout webhook. Never executes commands, never returns 5xx.

        Flag ``SALES_WEBHOOK_ENABLED`` OFF -> 200 ``{"status": "not_configured"}``.
        Flag ON + missing per-platform secret -> 403 ``not_configured``;
        flag ON + invalid secret/signature -> 403 ``invalid_signature``.
        """
        try:
            return await _handle_sales_webhook(
                platform, request, settings, _store(request)
            )
        except Exception as exc:  # noqa: BLE001 - webhook must never 5xx
            log.warning("sales webhook: %s", type(exc).__name__)
            return JSONResponse(status_code=200, content={"status": "internal_error"})

    @app.post("/v1/sales/events")
    async def sales_events(
        body: SaleEventRequest,
        request: Request,
        _: None = Depends(require_internal),
    ) -> dict[str, Any]:
        """Internal ingestion of a pre-normalized sale (trusted callers only).

        Same store semantics and alert enqueue as the public webhook, but
        the payload is already normalized (see ``SaleEventRequest``); this
        is the dual-write target. It is not gated by
        ``SALES_WEBHOOK_ENABLED`` — the Bearer token is the gate.
        """
        plat = body.platform.strip().lower()
        if plat not in PLATFORMS:
            raise ApiError(400, "unknown_platform", "unknown sales platform")
        currency = body.currency.strip().upper()
        if len(currency) != 3 or not currency.isalpha():
            currency = "USD" if plat in {"lemonsqueezy", "etsy", "gumroad"} else "BRL"
        normalized = {
            "platform": plat,
            "event_id": body.event_id.strip(),
            "product": " ".join(body.product.split())[:200],
            "amount_cents": body.amount_cents,
            "currency": currency,
            "status": body.status.strip().lower()[:40] or "approved",
            "utm": {
                str(key).lower(): str(value)[:200]
                for key, value in body.utm.items()
                if isinstance(value, (str, int, float)) and not isinstance(value, bool)
            },
        }
        action = await _ingest_sale(_store(request), settings, normalized)
        return {
            "status": "duplicate" if action == "duplicate" else "recorded",
            "action": action,
            "platform": plat,
            "event_id": normalized["event_id"],
        }

    @app.get("/api/sales/summary")
    async def sales_summary(
        request: Request,
        _: None = Depends(require_sales),
    ) -> JSONResponse:
        try:
            sections = await _store(request).sales_summary()
            data = build_summary(sections["today"], sections["total"])
        except Exception as exc:  # noqa: BLE001 - panel must never see 5xx
            log.warning("sales summary: %s", type(exc).__name__)
            data = empty_summary()
        return JSONResponse(content=data)

    return app


# `uvicorn app.main:app`: only built when configured, so importing the module
# for tests never requires INTERNAL_TOKEN or DATABASE_URL.
app = create_app() if os.environ.get("INTERNAL_TOKEN") else None
