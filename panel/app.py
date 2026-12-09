"""Painel web para o registry de links do OpenCode.

FastAPI de arquivo único, HTML inline (sem Jinja), pensado para mobile.
Todas as chamadas ao helper e ao serviço de backup acontecem no servidor;
nenhum token é enviado ao navegador.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import html
import io
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

import httpx
import qrcode
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

# ---------------------------------------------------------------------------
# Configuração (somente via ambiente)
# ---------------------------------------------------------------------------

PANEL_CPF = os.getenv("PANEL_CPF", "").strip()
PANEL_PASSWORD = os.getenv("PANEL_PASSWORD", "")
PANEL_SECRET = os.getenv("PANEL_SECRET", "")

BACKUP_TOKEN = os.getenv("BACKUP_TOKEN", "").strip()
SALES_API_URL = (
    os.getenv("SALES_API_URL") or "http://backup-drive:8080"
).rstrip("/")
SALES_API_TOKEN = os.getenv("SALES_API_TOKEN", "").strip() or BACKUP_TOKEN
# Neutral defaults use bare Docker service names; the Railway reference profile sets
# explicit private-network URLs via env (see docs/deploy.md).
BACKUP_URL = os.getenv("BACKUP_URL", "http://opencode-backup:8080").rstrip("/")
HELPER_URL = os.getenv("HELPER_URL", "http://opencode:8787").rstrip("/")
HELPER_PUBLIC_URL = os.getenv("HELPER_PUBLIC_URL", "").strip().rstrip("/")

BROWSER_CDP_URL = (
    os.getenv("BROWSER_CDP_URL", "http://browser:9223").strip().rstrip("/")
)
# External, user-facing URL: the example default is intentionally not an internal host.
DEFAULT_BROWSER_PUBLIC_URL = "https://browser.example.com"
BROWSER_PUBLIC_URL = (
    os.getenv("BROWSER_PUBLIC_URL", DEFAULT_BROWSER_PUBLIC_URL)
    .strip()
    .rstrip("/")
)
DEFAULT_BROWSER_USER = "opencode"
BROWSER_USER = os.getenv("BROWSER_USER", DEFAULT_BROWSER_USER).strip() or DEFAULT_BROWSER_USER
# Server-side only; never rendered in HTML/JS (SEC1 P0). The dashboard shows
# only "configurada no Railway"; retrieve it from the Railway console if needed.
BROWSER_PASSWORD = os.getenv("BROWSER_PASSWORD", "").strip()
# CDP token sent as X-CDP-Token to the private browser CDP proxy (:9223); never logged/rendered.
# Production uses BROWSER_CDP_TOKEN; CDP_TOKEN is kept as the portable name.
CDP_TOKEN = (os.getenv("CDP_TOKEN", "").strip() or os.getenv("BROWSER_CDP_TOKEN", "").strip())

PORT = int(os.getenv("PORT", "8080"))

SESSION_COOKIE = "panel_session"
SESSION_TTL = 7 * 24 * 60 * 60  # 7 dias

# Login limiter (SEC1 P0): in-memory, per-process (single worker assumed).
# Per-IP and global buckets share 5/min and 20/h; exceeding either window or
# 5 consecutive per-IP failures locks that bucket for 15 min. Failure
# responses apply a progressive delay (base * 2**(n-1), capped) and always
# return the same uniform 401 body; Retry-After is sent when limited/locked.
LOGIN_PER_MINUTE_LIMIT = 5
LOGIN_PER_HOUR_LIMIT = 20
LOGIN_LOCKOUT_SECONDS = 15 * 60
LOGIN_LOCKOUT_CONSECUTIVE = 5
LOGIN_DELAY_BASE_SECONDS = 0.5
LOGIN_DELAY_MAX_SECONDS = 4.0
HTTP_TIMEOUT = httpx.Timeout(10.0, connect=4.0)
BROWSER_TIMEOUT = httpx.Timeout(2.5, connect=1.5)
RENDER_TIMEOUT = 4.0

PANEL_CPF_DIGITS = re.sub(r"\D", "", PANEL_CPF)
CONFIGURED = bool(PANEL_CPF and PANEL_PASSWORD and PANEL_SECRET)

BAD_HEALTH_STATES = {"error", "down", "unhealthy", "failed", "fail", "degraded", "offline"}
GOOD_HEALTH_STATES = {"", "ok", "healthy", "up", "operational", "online"}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("panel")

app = FastAPI(title="Painel OpenCode", docs_url=None, redoc_url=None, openapi_url=None)


class UpstreamError(Exception):
    """Falha controlada ao falar com helper/backup (sem detalhes sensíveis)."""


# ---------------------------------------------------------------------------
# Sessão assinada (HMAC-SHA256, stdlib)
# ---------------------------------------------------------------------------


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _session_cpf() -> str:
    return PANEL_CPF_DIGITS or PANEL_CPF


def sign_session(cpf: str, issued_at: int | None = None, nonce: str | None = None) -> str:
    issued = int(time.time()) if issued_at is None else int(issued_at)
    # Per-login nonce: each login rotates the session; logout revokes it
    # server-side (in-memory set, lost on restart -- see revoke_session).
    nonce = nonce or secrets.token_urlsafe(12)
    body = _b64encode(f"{cpf}|{issued}|{nonce}".encode("utf-8"))
    signature = hmac.new(PANEL_SECRET.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64encode(signature)}"


# Nonces revoked at logout. In-memory only: a restart forgets revocations,
# but pre-restart cookies then live at most until their 7d expiry; rotating
# PANEL_SECRET invalidates all sessions immediately. No DB by design.
_REVOKED_NONCES: set[str] = set()
_REVOKED_LOCK = threading.Lock()


def _session_nonce(token: str) -> str:
    try:
        body = token.rsplit(".", 1)[0]
        raw = _b64decode(body).decode("utf-8")
        parts = raw.split("|")
        return parts[2] if len(parts) == 3 else ""
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return ""


def revoke_session(token: str | None) -> bool:
    """Revoke a valid session nonce (logout). Invalid tokens revoke nothing."""
    if not token or not verify_session(token):
        return False
    nonce = _session_nonce(token)
    if not nonce:
        return False
    with _REVOKED_LOCK:
        _REVOKED_NONCES.add(nonce)
    return True


def verify_session(token: str | None) -> bool:
    if not token or not PANEL_SECRET or "." not in token:
        return False
    try:
        body, signature = token.rsplit(".", 1)
        expected = hmac.new(PANEL_SECRET.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(_b64decode(signature), expected):
            return False
        raw = _b64decode(body).decode("utf-8")
        parts = raw.split("|")
        if len(parts) == 3:  # cpf|issued|nonce (current)
            cpf, issued_raw, nonce = parts
        elif len(parts) == 2:  # cpf|issued (pre-hardening tokens, until expiry)
            cpf, issued_raw = parts
            nonce = ""
        else:
            return False
        issued = int(issued_raw)
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return False

    if nonce:
        with _REVOKED_LOCK:
            if nonce in _REVOKED_NONCES:
                return False
    now = time.time()
    if issued > now + 300:  # tolera pequeno skew de relógio
        return False
    if now - issued > SESSION_TTL:
        return False
    return hmac.compare_digest(cpf, _session_cpf())


def credentials_ok(cpf: str, password: str) -> bool:
    if not CONFIGURED:
        return False
    informed_digits = re.sub(r"\D", "", cpf or "")
    if PANEL_CPF_DIGITS:
        cpf_ok = hmac.compare_digest(informed_digits, PANEL_CPF_DIGITS) or hmac.compare_digest(
            informed_digits.zfill(11), PANEL_CPF_DIGITS.zfill(11)
        )
    else:
        cpf_ok = hmac.compare_digest((cpf or "").strip().encode("utf-8"), PANEL_CPF.encode("utf-8"))
    password_ok = hmac.compare_digest((password or "").encode("utf-8"), PANEL_PASSWORD.encode("utf-8"))
    # Avalia os dois sempre para não vazar qual campo falhou pelo tempo.
    return bool(cpf_ok and password_ok)


class LoginLimiter:
    """Thread-safe in-memory per-IP + global login failure limiter.

    Success clears only that IP's bucket (failures + consecutive count);
    global history is kept so one success cannot reset a distributed
    attack. Blocked attempts are not recorded, so a lockout never extends.
    State is per-process: multiple workers would each keep their own.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._per_ip: dict[str, dict[str, Any]] = {}
        self._global: deque[float] = deque()
        self._global_locked_until = 0.0

    @staticmethod
    def _window(failures: deque[float], now: float, span: float) -> list[float]:
        return [t for t in failures if now - t < span]

    def _retry_locked(self, entry: dict[str, Any] | None, now: float) -> int:
        retry = 0
        buckets = [(self._global, self._global_locked_until)]
        if entry is not None:
            buckets.append((entry["failures"], entry["locked_until"]))
        for failures, locked_until in buckets:
            if locked_until > now:
                retry = max(retry, math.ceil(locked_until - now))
            for span, limit in (
                (60.0, LOGIN_PER_MINUTE_LIMIT),
                (3600.0, LOGIN_PER_HOUR_LIMIT),
            ):
                in_window = self._window(failures, now, span)
                if len(in_window) >= limit:
                    retry = max(retry, math.ceil(min(in_window) + span - now))
        return retry

    def check(self, ip: str, now: float | None = None) -> tuple[bool, int]:
        """Return (blocked, retry_after_seconds) without recording anything."""
        now = time.time() if now is None else float(now)
        with self._lock:
            entry = self._per_ip.get(ip)
            if entry is not None:
                entry["failures"] = deque(
                    t for t in entry["failures"] if now - t < 3600.0
                )
            self._global = deque(t for t in self._global if now - t < 3600.0)
            retry = self._retry_locked(entry, now)
            return retry > 0, retry

    def record_failure(self, ip: str, now: float | None = None) -> tuple[int, float]:
        """Record one failed attempt; return (retry_after, progressive_delay)."""
        now = time.time() if now is None else float(now)
        with self._lock:
            entry = self._per_ip.setdefault(
                ip, {"failures": deque(), "consecutive": 0, "locked_until": 0.0}
            )
            entry["failures"] = deque(
                t for t in entry["failures"] if now - t < 3600.0
            )
            self._global = deque(t for t in self._global if now - t < 3600.0)
            entry["failures"].append(now)
            self._global.append(now)
            entry["consecutive"] += 1

            def _over_limit(failures: deque[float]) -> bool:
                return (
                    len(self._window(failures, now, 60.0)) >= LOGIN_PER_MINUTE_LIMIT
                    or len(self._window(failures, now, 3600.0)) >= LOGIN_PER_HOUR_LIMIT
                )

            if entry["consecutive"] >= LOGIN_LOCKOUT_CONSECUTIVE or _over_limit(
                entry["failures"]
            ):
                entry["locked_until"] = now + LOGIN_LOCKOUT_SECONDS
            if _over_limit(self._global):
                self._global_locked_until = now + LOGIN_LOCKOUT_SECONDS

            retry = self._retry_locked(entry, now)
            delay = min(
                LOGIN_DELAY_MAX_SECONDS,
                LOGIN_DELAY_BASE_SECONDS * (2 ** (entry["consecutive"] - 1)),
            )
            return retry, delay

    def record_success(self, ip: str) -> None:
        """Clear only this IP's bucket; the global bucket is intentionally kept."""
        with self._lock:
            self._per_ip.pop(ip, None)

    def reset(self) -> None:
        with self._lock:
            self._per_ip.clear()
            self._global.clear()
            self._global_locked_until = 0.0


login_limiter = LoginLimiter()


def _client_ip(request: Request) -> str:
    # X-Forwarded-For is spoofable; trust it only when explicitly opted in
    # behind a known proxy (e.g. Railway edge). Default: socket peer.
    if os.getenv("PANEL_TRUST_X_FORWARDED_FOR") == "1":
        forwarded = (request.headers.get("x-forwarded-for") or "").split(",")
        if forwarded and forwarded[0].strip():
            return forwarded[0].strip()
    return request.client.host if request.client else "unknown"


def _audit_login(result: str, ip: str) -> None:
    """Audit line: timestamp, result, keyed IP hash. Never CPF/password/IP."""
    key = (PANEL_SECRET or "panel-login-audit").encode("utf-8")
    ip_hash = hmac.new(key, ip.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
    logger.info(
        "login_audit ts=%s result=%s ip_hash=%s",
        datetime.now(timezone.utc).isoformat(),
        result,
        ip_hash,
    )


def require_api(request: Request) -> None:
    if not verify_session(request.cookies.get(SESSION_COOKIE)):
        raise HTTPException(status_code=401, detail="Não autenticado.")


def _safe_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=SESSION_TTL,
        path="/",
        httponly=True,
        samesite="lax",
        secure=True,
    )


# ---------------------------------------------------------------------------
# Helpers de dados / formatação
# ---------------------------------------------------------------------------


def _valid_url(url: Any) -> bool:
    if not isinstance(url, str):
        return False
    candidate = url.strip()
    if not candidate or len(candidate) > 2048:
        return False
    if not candidate.startswith(("http://", "https://")):
        return False
    try:
        parsed = urlparse(candidate)
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _as_int(value: Any) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off"):
            return False
    return None


def _base_from_pairing(url: str | None) -> str | None:
    if not isinstance(url, str):
        return None
    base, separator, _ = url.partition("/auth/connect/")
    if separator and _valid_url(base):
        return base
    return None


def fmt_ts(value: Any) -> str:
    if value is None or value == "":
        return "—"
    try:
        if isinstance(value, bool):
            raise ValueError("bool")
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
            number = float(value)
            if number > 1e12:  # epoch em milissegundos
                number /= 1000.0
            dt = datetime.fromtimestamp(number, tz=timezone.utc)
        else:
            text = str(value).strip()
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%d/%m/%Y %H:%M")
    except (ValueError, TypeError, OverflowError, OSError):
        return str(value)


URL_KEYS = (
    "url",
    "link",
    "new_url",
    "newUrl",
    "short_url",
    "shortUrl",
    "public_url",
    "publicUrl",
    "target",
    "value",
)
UPDATED_KEYS = (
    "updated_at",
    "updatedAt",
    "generated_at",
    "generatedAt",
    "timestamp",
    "last_updated",
    "lastUpdated",
)
CREATED_KEYS = ("created_at", "createdAt", "generated_at", "generatedAt")
EXPIRES_IN_KEYS = ("expires_in", "expiresIn", "ttl", "ttl_seconds", "expires_in_seconds")
EXPIRES_AT_KEYS = ("expires_at", "expiresAt", "expiration", "expires", "valid_until", "validUntil")


def _find_url(payload: Any, depth: int = 0) -> str | None:
    if depth > 6:
        return None
    if isinstance(payload, str):
        return payload.strip() if _valid_url(payload) else None
    if isinstance(payload, dict):
        for key in URL_KEYS:
            value = payload.get(key)
            if _valid_url(value):
                return value.strip()
        for value in payload.values():
            found = _find_url(value, depth + 1)
            if found:
                return found
        return None
    if isinstance(payload, list):
        for value in payload:
            found = _find_url(value, depth + 1)
            if found:
                return found
    return None


def _first_value(payload: Any, keys: tuple[str, ...]) -> Any:
    if not isinstance(payload, dict):
        return None
    for key in keys:
        if key in payload and payload[key] not in (None, ""):
            return payload[key]
    nested = payload.get("data")
    if isinstance(nested, dict):
        for key in keys:
            if key in nested and nested[key] not in (None, ""):
                return nested[key]
    return None


def parse_link_payload(payload: Any, text: str = "") -> dict[str, Any]:
    if payload is None and text:
        try:
            payload = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            payload = None

    url = _find_url(payload) if payload is not None else None
    if not url and text:
        match = re.search(r"https?://[^\s\"'<>]+", text)
        if match:
            candidate = match.group(0).rstrip(").,;")
            if _valid_url(candidate):
                url = candidate

    result = {
        "url": url,
        "created_at": _first_value(payload, CREATED_KEYS),
        "updated_at": _first_value(payload, UPDATED_KEYS),
        "expires_in": _as_int(_first_value(payload, EXPIRES_IN_KEYS)),
        "expires_at": _first_value(payload, EXPIRES_AT_KEYS),
    }

    raw_kind = _first_value(payload, ("kind", "type"))
    raw_one_time = _as_bool(_first_value(payload, ("one_time", "oneTime")))
    raw_base = _first_value(payload, ("base_url", "baseUrl"))
    pairing_base = _base_from_pairing(url)

    kind = raw_kind.strip().lower() if isinstance(raw_kind, str) else ""
    if kind not in ("server", "pairing"):
        kind = "pairing" if pairing_base else "server"
    if pairing_base:
        # A URL under /auth/connect/ is always a one-time pairing credential.
        kind = "pairing"
    one_time = raw_one_time if raw_one_time is not None else kind == "pairing"
    if pairing_base:
        one_time = True

    base_url = raw_base if _valid_url(raw_base) else pairing_base
    if not base_url and kind == "server":
        base_url = url

    result.update(
        {
            "kind": kind,
            "one_time": one_time,
            "base_url": base_url,
        }
    )
    return result


def normalize_current(parsed: dict[str, Any]) -> dict[str, Any]:
    """Garante que /api/current exponha o endereço durável, nunca um código efêmero."""
    base = parsed.get("base_url") or _base_from_pairing(parsed.get("url"))
    if _valid_url(base) and (parsed.get("kind") == "pairing" or parsed.get("one_time")):
        parsed["url"] = base
        parsed["base_url"] = base
        parsed["kind"] = "server"
        parsed["one_time"] = False
        parsed["derived_from_pairing"] = True
        parsed["expires_in"] = None
        parsed["expires_at"] = None
    elif _valid_url(parsed.get("url")) and "/auth/connect/" not in str(parsed.get("url")):
        # Defensive: metadata may claim pairing/one_time for a durable base URL.
        parsed["kind"] = "server"
        parsed["one_time"] = False
        parsed["expires_in"] = None
        parsed["expires_at"] = None

    if not _valid_url(parsed.get("url")) and _valid_url(parsed.get("base_url")):
        parsed["url"] = parsed["base_url"]
    if not _valid_url(parsed.get("url")):
        parsed["url"] = None
    return parsed


def _json_or_none(response: httpx.Response) -> Any:
    try:
        return response.json()
    except (json.JSONDecodeError, ValueError):
        return None


def _auth_headers() -> dict[str, str]:
    headers = {"Accept": "application/json"}
    if BACKUP_TOKEN:
        headers["Authorization"] = f"Bearer {BACKUP_TOKEN}"
    return headers


def _count_snapshots(health: dict[str, Any]) -> str:
    for key in ("snapshots", "snapshot_count", "snapshotCount", "count", "total_snapshots"):
        value = health.get(key)
        if isinstance(value, list):
            return str(len(value))
        if isinstance(value, dict):
            for inner in ("count", "total", "length"):
                if isinstance(value.get(inner), (int, float)):
                    return str(int(value[inner]))
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(int(value))
        if isinstance(value, str) and value.strip().isdigit():
            return value.strip()
    return "—"


def _last_snapshot(health: dict[str, Any]) -> str:
    for key in (
        "last_snapshot",
        "latest_snapshot",
        "last_snapshot_at",
        "last_backup",
        "last_backup_at",
        "latest_backup",
        "last_snapshot_time",
    ):
        value = health.get(key)
        if value not in (None, ""):
            return fmt_ts(value)
    snapshots = health.get("snapshots")
    if isinstance(snapshots, list) and snapshots:
        last = snapshots[-1]
        if isinstance(last, dict):
            for key in ("created_at", "timestamp", "date", "time", "at"):
                if last.get(key) not in (None, ""):
                    return fmt_ts(last[key])
    return "—"


def backup_view(health: dict[str, Any]) -> dict[str, str]:
    if not isinstance(health, dict):
        health = {}
    reachable = health.get("reachable", True) is not False
    status_raw = str(health.get("status") or health.get("state") or "").strip()
    status_lower = status_raw.lower()
    ok_flag = health.get("ok", health.get("healthy"))
    healthy = reachable and ok_flag is not False and status_lower not in BAD_HEALTH_STATES

    if not reachable:
        label, dot = "Indisponível", "bad"
    elif healthy:
        label = "Operacional" if status_lower in GOOD_HEALTH_STATES else status_raw
        dot = "ok"
    else:
        label = status_raw or "Degradado"
        dot = "bad"

    try:
        raw = json.dumps(health, ensure_ascii=False, indent=2, default=str)
    except (TypeError, ValueError):
        raw = str(health)
    if len(raw) > 4000:
        raw = raw[:4000] + "\n…"

    return {
        "state": label,
        "dot": dot,
        "snapshots": _count_snapshots(health),
        "last": _last_snapshot(health),
        "raw": raw,
    }


# ---------------------------------------------------------------------------
# Integrações server-side
# ---------------------------------------------------------------------------


async def fetch_current() -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        response = await client.get(f"{BACKUP_URL}/link", headers=_auth_headers())
    if not 200 <= response.status_code < 300:
        raise UpstreamError(f"backup /link HTTP {response.status_code}")
    parsed = parse_link_payload(_json_or_none(response), response.text)
    parsed["fetched_at"] = int(time.time())
    return normalize_current(parsed)


async def fetch_sales_summary() -> dict[str, Any] | None:
    """Read the sales aggregate from backup-drive (shared volume is per service)."""
    headers = (
        {"Authorization": f"Bearer {SALES_API_TOKEN}"} if SALES_API_TOKEN else {}
    )
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
            response = await client.get(f"{SALES_API_URL}/api/sales/summary", headers=headers)
    except httpx.HTTPError as exc:
        logger.warning("sales api indisponível: %s", type(exc).__name__)
        return None
    if not 200 <= response.status_code < 300:
        logger.warning("sales api HTTP %s", response.status_code)
        return None
    payload = _json_or_none(response)
    return payload if isinstance(payload, dict) else None


async def fetch_health() -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
            response = await client.get(f"{BACKUP_URL}/health", headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        logger.warning("backup /health indisponível: %s", type(exc).__name__)
        return {"reachable": False, "fetched_at": int(time.time())}

    now = int(time.time())
    if not 200 <= response.status_code < 300:
        return {"reachable": False, "http_status": response.status_code, "fetched_at": now}

    payload = _json_or_none(response)
    if isinstance(payload, dict):
        data = dict(payload)
        data["reachable"] = True
        data.setdefault("fetched_at", now)
        return data
    return {"reachable": True, "raw": (response.text or "")[:2000], "fetched_at": now}


async def fetch_browser_status() -> dict[str, Any]:
    """Consulta o CDP privado sem expor a URL interna na resposta."""
    if not _valid_url(BROWSER_CDP_URL):
        return {"ok": False, "error": "CDP não configurado"}

    try:
        async with httpx.AsyncClient(timeout=BROWSER_TIMEOUT) as client:
            response = await client.get(
                f"{BROWSER_CDP_URL}/json/version",
                headers={"Accept": "application/json", "X-CDP-Token": CDP_TOKEN},
            )
    except httpx.TimeoutException:
        logger.warning("browser CDP: timeout")
        return {"ok": False, "error": "timeout ao consultar o CDP"}
    except httpx.HTTPError as exc:
        logger.warning("browser CDP indisponível: %s", type(exc).__name__)
        return {"ok": False, "error": "CDP indisponível"}

    if not 200 <= response.status_code < 300:
        logger.warning("browser CDP respondeu HTTP %s", response.status_code)
        return {"ok": False, "error": f"CDP respondeu HTTP {response.status_code}"}

    payload = _json_or_none(response)
    if not isinstance(payload, dict):
        return {"ok": False, "error": "resposta inválida do CDP"}

    raw_browser = payload.get("Browser") or payload.get("browser")
    browser = str(raw_browser).strip()[:160] if raw_browser else "Chromium"
    result: dict[str, Any] = {"ok": True, "browser": browser}

    websocket = payload.get("webSocketDebuggerUrl")
    if isinstance(websocket, str) and websocket.startswith(("ws://", "wss://")):
        result["webSocketDebuggerUrl"] = websocket[:512]
    return result


async def _safe_browser() -> dict[str, Any]:
    try:
        return await asyncio.wait_for(fetch_browser_status(), timeout=RENDER_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - página deve renderizar mesmo sem browser
        logger.warning("browser indisponível na renderização: %s", type(exc).__name__)
        return {"ok": False, "error": "CDP indisponível"}


async def _safe_current() -> dict[str, Any]:
    try:
        return await asyncio.wait_for(fetch_current(), timeout=RENDER_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - página deve renderizar mesmo sem upstream
        logger.warning("link atual indisponível na renderização: %s", type(exc).__name__)
        return {"url": None, "error": "unavailable", "fetched_at": int(time.time())}


async def _safe_health() -> dict[str, Any]:
    try:
        return await asyncio.wait_for(fetch_health(), timeout=RENDER_TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        logger.warning("health indisponível na renderização: %s", type(exc).__name__)
        return {"reachable": False, "fetched_at": int(time.time())}


async def request_helper_new_link() -> dict[str, Any]:
    bases: list[str] = []
    for base in (HELPER_URL, HELPER_PUBLIC_URL):
        cleaned = (base or "").rstrip("/")
        if cleaned and cleaned not in bases:
            bases.append(cleaned)
    if not bases:
        raise UpstreamError("helper não configurado")

    last_reason = "falha de conexão"
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        for base in bases:
            host = urlparse(base).netloc or base
            try:
                response = await client.post(f"{base}/new-link", headers=_auth_headers())
            except httpx.HTTPError as exc:
                last_reason = type(exc).__name__
                logger.warning("helper %s indisponível: %s", host, type(exc).__name__)
                continue

            if not 200 <= response.status_code < 300:
                last_reason = f"HTTP {response.status_code}"
                logger.warning("helper %s respondeu HTTP %s", host, response.status_code)
                continue

            parsed = parse_link_payload(_json_or_none(response), response.text)
            pairing_base = _base_from_pairing(parsed.get("url"))
            if _valid_url(parsed.get("url")) and pairing_base:
                parsed["base_url"] = parsed.get("base_url") or pairing_base
                parsed["kind"] = "pairing"
                parsed["one_time"] = True
                if not parsed.get("created_at"):
                    parsed["created_at"] = datetime.now(timezone.utc).isoformat()
                return parsed

            last_reason = "resposta sem código de pareamento"
            logger.warning("helper %s não retornou código de pareamento", host)

    raise UpstreamError(last_reason)


def qr_png_bytes(url: str) -> bytes:
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)
    image = qr.make_image(fill_color="#0c0c0c", back_color="white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# HTML / CSS / JS (inline, sem Jinja)
# ---------------------------------------------------------------------------

FAVICON = (
    "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E"
    "%3Crect width='64' height='64' rx='12' fill='%230c0c0c'/%3E"
    "%3Cg transform='translate(16 12) scale(.13333)'%3E"
    "%3Cpath d='M180 240H60V120H180V240Z' fill='%234b4b4b'/%3E"
    "%3Cpath d='M180 60H60V240H180V60ZM240 300H0V0H240V300Z' fill='%23fbfbfb'/%3E"
    "%3C/g%3E%3C/svg%3E"
)

BASE_CSS = """
:root{
  --bg:#0c0c0c;--bg-2:#111111;--card:#101010;--ink:#0a0a0a;
  --stroke:#242424;--stroke-2:#333333;--line-strong:#4b4b4b;
  --text:#fbfbfb;--muted:#aeaeae;--dim:#8f8f8f;
  --accent:#6b8fff;--accent-hover:#8aa6ff;--accent-soft:rgba(107,143,255,.12);
  --danger:#ff6b6b;--warn:#e7c65a;--ok:#62d394;
  --radius:10px;--radius-sm:7px;
  --sans:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,system-ui,sans-serif;
  --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace;
}
*,*::before,*::after{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;color-scheme:dark}
body{
  margin:0;min-height:100vh;color:var(--text);
  font-family:var(--sans);font-size:16px;line-height:1.5;
  -webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility;
  background-color:var(--bg);
  background-image:
    radial-gradient(circle at 0 0,rgba(255,255,255,.05) .6px,transparent .7px),
    linear-gradient(rgba(255,255,255,.018) 1px,transparent 1px),
    linear-gradient(90deg,rgba(255,255,255,.018) 1px,transparent 1px);
  background-size:4px 4px,72px 72px,72px 72px;
  background-attachment:fixed;
}
a{color:var(--accent);text-decoration:none}
button{font:inherit}
.hidden{display:none!important}
:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
::selection{background:rgba(107,143,255,.32);color:#fff}

/* marca */
.brand-mark{
  width:48px;height:58px;border:1px solid var(--stroke-2);border-radius:var(--radius-sm);
  display:grid;place-items:center;flex:none;background:var(--bg-2);color:var(--text);
}
.brand-mark svg{width:23px;height:29px;display:block}
.brand-mark .logo-inner{fill:#4b4b4b}
.brand-mark .logo-code{fill:var(--text)}
.brand-mark.small{width:38px;height:46px}
.brand-mark.small svg{width:18px;height:23px}

/* login */
.login-body{min-height:100dvh;display:flex;align-items:center;justify-content:center;padding:22px 16px calc(22px + env(safe-area-inset-bottom))}
.login-wrap{width:100%;max-width:400px}
.login-card{
  position:relative;width:100%;padding:22px 20px 18px;border-radius:12px;
  background:linear-gradient(180deg,#121212,#0e0e0e);
  border:1px solid var(--stroke);box-shadow:0 22px 60px rgba(0,0,0,.45);
  animation:rise .32s ease both;
}
.login-card::before{
  content:"";position:absolute;left:20px;right:20px;top:-1px;height:1px;
  background:var(--accent);opacity:.85;
}
@keyframes rise{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
.login-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;margin-bottom:18px}
.tag{
  display:inline-flex;align-items:center;padding:4px 7px;border:1px solid var(--stroke);
  border-radius:4px;background:rgba(255,255,255,.02);
  font-family:var(--mono);font-size:10px;letter-spacing:.1em;text-transform:uppercase;color:var(--muted);
}
.login-card h1{font-size:26px;line-height:1.15;letter-spacing:-.035em;margin:0 0 7px;font-weight:600}
.sub{margin:0 0 20px;color:var(--muted);font-size:14px;line-height:1.55}
.alert{
  background:rgba(255,107,107,.08);border:1px solid rgba(255,107,107,.38);
  color:#ffb8b8;padding:10px 12px;border-radius:6px;
  font-family:var(--mono);font-size:11.5px;line-height:1.5;margin-bottom:15px;
}
.field{display:flex;flex-direction:column;gap:7px;margin-bottom:14px}
.field label{
  font-family:var(--mono);font-size:10px;color:var(--muted);
  font-weight:600;letter-spacing:.12em;text-transform:uppercase;
}
.field input{
  width:100%;min-height:50px;padding:12px 14px;border-radius:6px;font-size:16px;
  border:1px solid var(--stroke-2);background:var(--ink);color:var(--text);
  outline:none;transition:border-color .18s,box-shadow .18s,background .18s;
}
.field input::placeholder{color:var(--dim)}
.field input:focus{
  border-color:var(--accent);background:#0c0c0c;
  box-shadow:0 0 0 3px rgba(107,143,255,.16);
}
.login-card .btn{margin-top:6px}
.foot{
  text-align:center;color:var(--dim);font-family:var(--mono);font-size:10px;
  letter-spacing:.07em;text-transform:uppercase;margin:17px 0 0;line-height:1.6;
}

/* botões */
.btn{
  display:inline-flex;align-items:center;justify-content:center;gap:8px;
  width:100%;min-height:52px;padding:13px 16px;border-radius:6px;
  border:1px solid transparent;cursor:pointer;text-align:center;
  font-family:var(--mono);font-size:11.5px;font-weight:700;
  letter-spacing:.1em;text-transform:uppercase;
  transition:background .16s,border-color .16s,color .16s,transform .1s,opacity .16s;
}
.btn:active:not(:disabled){transform:translateY(1px)}
.btn:disabled{opacity:.5;cursor:not-allowed}
.btn svg{width:16px;height:16px;flex:none}
.btn-glyph{font-size:15px;line-height:1;font-weight:700;margin-top:-1px}
.btn-primary{background:var(--accent);border-color:var(--accent);color:#08101f}
.btn-primary:hover:not(:disabled){background:var(--accent-hover);border-color:var(--accent-hover)}
.btn-secondary{background:transparent;border-color:var(--stroke-2);color:var(--text)}
.btn-secondary:hover:not(:disabled){border-color:var(--accent);color:var(--accent);background:var(--accent-soft)}
.btn-quiet{
  background:transparent;border-color:var(--stroke);color:var(--muted);
  min-height:46px;margin-top:13px;font-size:10.5px;
}
.btn-quiet:hover:not(:disabled){color:var(--text);border-color:var(--accent);background:var(--accent-soft)}

/* dashboard */
.dash-body{padding:18px 14px calc(28px + env(safe-area-inset-bottom))}
.wrap{width:100%;max-width:720px;margin:0 auto}
.topbar{
  display:flex;justify-content:space-between;align-items:center;gap:12px;
  padding:2px 2px 14px;margin-bottom:12px;border-bottom:1px solid var(--stroke);
}
.brand{display:flex;align-items:center;gap:11px;min-width:0}
.brand-copy{min-width:0}
.eyebrow{
  margin:0 0 2px;font-family:var(--mono);font-size:10px;letter-spacing:.14em;
  text-transform:uppercase;color:var(--muted);font-weight:600;
}
.topbar h1{margin:0;font-size:22px;line-height:1.1;letter-spacing:-.035em;font-weight:600}
.ghost-btn{
  display:inline-flex;align-items:center;justify-content:center;flex:none;
  min-height:40px;padding:8px 11px;border-radius:5px;border:1px solid var(--stroke-2);
  color:var(--muted);font-family:var(--mono);font-size:10px;font-weight:600;
  letter-spacing:.1em;text-transform:uppercase;background:transparent;
  transition:color .16s,border-color .16s,background .16s;
}
.ghost-btn:hover{color:var(--accent);border-color:var(--accent);background:var(--accent-soft)}
.session-line{
  display:flex;justify-content:space-between;align-items:center;gap:12px;
  margin:0 2px 15px;font-family:var(--mono);font-size:10px;
  letter-spacing:.08em;text-transform:uppercase;color:var(--dim);
}
.session-line .ok{color:var(--ok)}
.stack{display:grid;gap:12px}
.card{
  position:relative;padding:15px 14px 14px;border-radius:var(--radius);
  border:1px solid var(--stroke);background:var(--card);
  box-shadow:0 1px 0 rgba(255,255,255,.03) inset;
}
.card-head{
  display:flex;justify-content:space-between;align-items:center;gap:10px;
  margin-bottom:13px;padding-bottom:11px;border-bottom:1px solid var(--stroke);
}
.card-head h2{
  display:flex;align-items:center;gap:8px;margin:0;
  font-family:var(--mono);font-size:11.5px;font-weight:600;
  letter-spacing:.11em;text-transform:uppercase;color:var(--text);
}
.card-index{color:var(--accent);font-weight:700}
.link-box{
  background:var(--ink);border:1px solid var(--stroke);
  border-radius:6px;padding:11px 12px;min-height:78px;
  display:flex;flex-direction:column;gap:7px;
}
.box-label{
  font-family:var(--mono);font-size:9.5px;letter-spacing:.13em;
  text-transform:uppercase;color:var(--dim);
}
.link-text{
  font-family:var(--mono);font-size:13px;line-height:1.55;font-weight:500;
  color:var(--accent);word-break:break-all;overflow-wrap:anywhere;
}
.link-text:hover{text-decoration:underline;text-underline-offset:3px}
.link-text.placeholder{color:var(--muted);font-weight:400}
.meta{
  margin:0;font-family:var(--mono);font-size:10.5px;color:var(--dim);
  line-height:1.5;letter-spacing:.02em;
}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:9px;min-height:0}
.hint{
  margin:9px 0 0;color:var(--dim);font-family:var(--mono);
  font-size:10px;line-height:1.55;letter-spacing:.02em;
}
.pairing-box{
  display:flex;flex-direction:column;gap:7px;
  margin-top:12px;padding:11px 12px;border-radius:6px;
  border:1px solid var(--stroke);background:var(--bg-2);
}
.pairing-head{
  display:flex;justify-content:space-between;align-items:center;
  gap:8px;flex-wrap:wrap;
}
.pairing-box .actions{margin-top:4px}
.pairing-box .open-link{margin-top:0}
code.link-text{display:block;background:none;border:0;padding:0}
.chip.expired{
  color:var(--danger);background:rgba(255,107,107,.08);
  border-color:rgba(255,107,107,.32);
}
.chip{
  display:inline-flex;align-items:center;gap:6px;padding:4px 8px;border-radius:4px;
  font-family:var(--mono);font-size:10px;font-weight:600;letter-spacing:.06em;
  text-transform:uppercase;color:var(--warn);
  background:rgba(231,198,90,.08);border:1px solid rgba(231,198,90,.32);
}
.actions{display:grid;grid-template-columns:1fr;gap:8px;margin-top:13px}
.open-link{
  display:flex;justify-content:space-between;align-items:center;gap:10px;
  min-height:44px;margin-top:9px;padding:10px 12px;border-radius:6px;
  border:1px solid var(--stroke);background:var(--bg-2);
  font-family:var(--mono);font-size:10.5px;font-weight:600;
  letter-spacing:.08em;text-transform:uppercase;color:var(--muted);
  transition:color .16s,border-color .16s,background .16s;
}
.open-link span:last-child{color:var(--accent);font-size:14px;line-height:1}
.open-link:hover{border-color:var(--accent);color:var(--text);background:var(--accent-soft)}
.open-link.is-disabled{opacity:.4;pointer-events:none}
.qr-wrap{
  margin:13px auto 0;padding:10px;width:min(216px,66vw);
  background:#fbfbfb;border:1px solid var(--stroke);border-radius:6px;
  display:flex;flex-direction:column;align-items:center;gap:7px;
  box-shadow:0 8px 24px rgba(0,0,0,.35);
}
.qr-wrap img{display:block;width:100%;height:auto;border-radius:2px}
.qr-hint{
  margin:0;font-family:var(--mono);font-size:9.5px;font-weight:600;
  color:#3a3a3a;text-align:center;letter-spacing:.06em;text-transform:uppercase;
}
.browser-note{
  margin:0 0 10px;color:var(--muted);font-size:13px;line-height:1.55;
}
.browser-detail{
  display:flex;align-items:center;justify-content:space-between;gap:10px;
  padding:10px 11px;border-radius:6px;border:1px solid var(--stroke);
  background:var(--ink);font-family:var(--mono);font-size:10.5px;color:var(--dim);
}
.browser-detail strong{
  font-weight:600;color:var(--text);text-align:right;overflow-wrap:anywhere;
}
.browser-creds{
  margin-top:10px;padding:10px 11px;border-radius:6px;
  border:1px solid var(--stroke);background:var(--bg-2);
}
.browser-creds p{
  margin:6px 0 0;color:var(--muted);font-size:12px;line-height:1.55;
}
.browser-creds code{
  font-family:var(--mono);font-size:11px;color:var(--accent);
  background:var(--accent-soft);border:1px solid rgba(107,143,255,.3);
  border-radius:4px;padding:1px 5px;
}
.browser-creds a{text-decoration:underline;text-underline-offset:3px}

.dot{width:6px;height:6px;border-radius:50%;background:var(--dim);display:inline-block;flex:none}
.dot.ok{background:var(--ok);box-shadow:0 0 0 3px rgba(98,211,148,.14)}
.dot.bad{background:var(--danger);box-shadow:0 0 0 3px rgba(255,107,107,.14)}
.dot.warn{background:var(--warn);box-shadow:0 0 0 3px rgba(231,198,90,.14)}
.pill{
  display:inline-flex;align-items:center;gap:7px;max-width:55%;
  padding:4px 8px;border-radius:4px;border:1px solid var(--stroke);
  background:var(--ink);font-family:var(--mono);font-size:10px;
  letter-spacing:.06em;text-transform:uppercase;color:var(--muted);
}
.pill span:last-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.metrics{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.metric{
  display:flex;flex-direction:column;gap:4px;min-width:0;
  padding:10px 11px;border-radius:6px;border:1px solid var(--stroke);
  background:var(--ink);
}
.metric-label{
  font-family:var(--mono);font-size:9.5px;color:var(--dim);
  font-weight:600;letter-spacing:.11em;text-transform:uppercase;
}
.metric strong{
  font-family:var(--mono);font-size:14.5px;font-weight:600;
  letter-spacing:-.01em;color:var(--text);overflow-wrap:anywhere;
}
.details{margin-top:10px;padding-top:10px;border-top:1px solid var(--stroke)}
.details summary{
  list-style:none;cursor:pointer;display:flex;align-items:center;gap:7px;
  font-family:var(--mono);font-size:10px;color:var(--muted);
  font-weight:600;letter-spacing:.09em;text-transform:uppercase;
}
.details summary::-webkit-details-marker{display:none}
.details summary::before{content:"+";color:var(--accent);font-size:13px;line-height:1}
.details[open] summary::before{content:"−"}
.details pre{
  margin:8px 0 0;padding:10px;border-radius:5px;max-height:240px;overflow:auto;
  background:#080808;border:1px solid var(--stroke);
  font-family:var(--mono);font-size:10px;line-height:1.55;color:#b9c6dd;
}
.foot-note{
  text-align:center;color:var(--dim);font-family:var(--mono);font-size:9.5px;
  letter-spacing:.07em;text-transform:uppercase;margin:4px 0 0;line-height:1.6;
}
.toast{
  position:fixed;left:50%;bottom:calc(20px + env(safe-area-inset-bottom));
  transform:translate(-50%,14px);z-index:50;max-width:calc(100% - 28px);
  padding:11px 14px;border-radius:6px;border:1px solid var(--stroke-2);
  background:#161616;color:var(--text);font-family:var(--mono);font-size:11px;
  font-weight:600;letter-spacing:.04em;line-height:1.45;
  box-shadow:0 16px 40px rgba(0,0,0,.5);text-align:center;
  opacity:0;pointer-events:none;transition:opacity .18s,transform .18s;
}
.toast.show{opacity:1;transform:translate(-50%,0)}
.toast.ok{border-color:rgba(98,211,148,.5)}
.toast.err{border-color:rgba(255,107,107,.55)}
.toast.warn{border-color:rgba(231,198,90,.5)}

@media (min-width:460px){
  .actions{grid-template-columns:1.25fr 1fr}
}
@media (prefers-reduced-motion:reduce){
  *,*::before,*::after{animation:none!important;transition:none!important}
}
"""

LOGIN_PAGE = """<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#0c0c0c">
<meta name="robots" content="noindex, nofollow">
<title>Entrar · Painel OpenCode</title>
<link rel="icon" href="__FAVICON__">
<style>__BASE_CSS__</style>
</head>
<body class="login-body">
<main class="login-wrap">
  <section class="login-card" aria-labelledby="login-title">
    <div class="login-head">
      <div class="brand-mark" aria-hidden="true">
        <svg viewBox="0 0 240 300" xmlns="http://www.w3.org/2000/svg">
          <path class="logo-inner" d="M180 240H60V120H180V240Z"/>
          <path class="logo-code" d="M180 60H60V240H180V60ZM240 300H0V0H240V300Z"/>
        </svg>
      </div>
      <span class="tag">[AUTH]</span>
    </div>
    <h1 id="login-title">Acesse o painel</h1>
    <p class="sub">Gerencie o acesso e acompanhe o backup do OpenCode.</p>
    __ALERT__
    <form method="post" action="/login" autocomplete="on">
      <div class="field">
        <label for="cpf">CPF</label>
        <input id="cpf" name="cpf" type="text" inputmode="numeric" autocomplete="username"
               placeholder="000.000.000-00" value="__CPF__" required autofocus>
      </div>
      <div class="field">
        <label for="password">Senha</label>
        <input id="password" name="password" type="password" autocomplete="current-password"
               placeholder="Sua senha" required>
      </div>
      <button class="btn btn-primary" type="submit">Entrar</button>
    </form>
    <p class="foot">[SECURE] Sessão protegida · expira em 7 dias</p>
  </section>
</main>
</body>
</html>
"""

DASHBOARD_JS = """
'use strict';
const $ = (id) => document.getElementById(id);
const linkText = $('linkText');
let currentUrl = linkText.dataset.url || '';
let pairingUrl = '';
let pairingExpiresAt = '';
let pairingServerOffset = 0;
let pairingTimer = null;
let statusTimer = null;
let statusLoading = false;
let browserLoading = false;
let toastTimer = null;

function fmtTs(value) {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'string' && /^\\d{9,}$/.test(value.trim())) value = Number(value);
  if (typeof value === 'number') {
    let n = value;
    if (n > 1e12) n = n / 1000;
    const d = new Date(n * 1000);
    if (!isNaN(d.getTime())) return formatDate(d);
  }
  if (typeof value === 'string') {
    const d = new Date(value);
    if (!isNaN(d.getTime()) && !/^\\d+$/.test(value)) return formatDate(d);
  }
  return String(value);
}
function formatDate(d) {
  try {
    return d.toLocaleString('pt-BR', {day:'2-digit', month:'2-digit', year:'numeric', hour:'2-digit', minute:'2-digit'});
  } catch (_) {
    return d.toISOString();
  }
}
function formatCountdown(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  return String(minutes).padStart(2, '0') + ':' + String(rest).padStart(2, '0');
}
function toast(message, kind) {
  const el = $('toast');
  el.textContent = message;
  el.className = 'toast show ' + (kind || '');
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = 'toast ' + (kind || ''); }, 3800);
}
function setPairingChip(text, expired) {
  const chip = $('pairingChip');
  if (!chip) return;
  chip.textContent = text || '';
  chip.className = 'chip' + (text ? '' : ' hidden') + (expired ? ' expired' : '');
}
function stopPairingCountdown() {
  if (pairingTimer) {
    clearInterval(pairingTimer);
    pairingTimer = null;
  }
}
function startPairingCountdown() {
  stopPairingCountdown();
  const tick = () => {
    const text = $('pairingText');
    const meta = $('pairingMeta');
    if (!pairingExpiresAt) {
      setPairingChip('Uso único');
      return;
    }
    const target = new Date(pairingExpiresAt).getTime();
    if (isNaN(target)) {
      setPairingChip('Uso único');
      return;
    }
    const remaining = Math.round((target - (Date.now() + pairingServerOffset)) / 1000);
    if (remaining <= 0) {
      stopPairingCountdown();
      pairingUrl = '';
      setPairingChip('Expirado · gere outro', true);
      if (text) {
        text.textContent = 'Código expirado · gere outro para este dispositivo.';
        text.classList.add('placeholder');
      }
      if (meta) meta.textContent = 'Este código não pode mais ser usado.';
      $('qrWrap').classList.add('hidden');
      $('copyPairingBtn').disabled = true;
      return;
    }
    setPairingChip('Expira em ' + formatCountdown(remaining));
    if (meta) meta.textContent = 'Uso único · não desconecta dispositivos já pareados.';
  };
  tick();
  pairingTimer = setInterval(tick, 1000);
}
function setServer(url, opts) {
  const options = opts || {};
  const copyBtn = $('copyBtn');
  currentUrl = url || '';
  linkText.dataset.url = currentUrl;
  if (currentUrl) {
    linkText.textContent = currentUrl;
    linkText.href = currentUrl;
    linkText.classList.remove('placeholder');
    $('openLink').href = currentUrl;
    $('openLink').classList.remove('is-disabled');
    copyBtn.disabled = false;
    $('linkState').className = 'dot ok';
    if (options.derivedBase) {
      $('linkMeta').textContent = 'Endereço durável derivado de um código antigo · o código não é exibido';
    } else {
      $('linkMeta').textContent = options.createdAt
        ? 'Endereço durável · publicado em ' + fmtTs(options.createdAt)
        : 'Endereço durável do servidor';
    }
  } else {
    linkText.textContent = 'Nenhum endereço disponível';
    linkText.removeAttribute('href');
    linkText.classList.add('placeholder');
    $('openLink').href = '#';
    $('openLink').classList.add('is-disabled');
    copyBtn.disabled = true;
    $('linkState').className = 'dot bad';
    $('linkMeta').textContent = 'Não foi possível consultar o backup.';
  }
}
function showPairing(data) {
  const options = data || {};
  const url = options.url ? String(options.url) : '';
  pairingUrl = url;
  pairingExpiresAt = options.expires_at ? String(options.expires_at) : '';
  pairingServerOffset = (Number(options.server_time) || 0) * 1000 - Date.now();
  const box = $('pairingBox');
  const text = $('pairingText');
  const meta = $('pairingMeta');
  box.classList.remove('hidden');
  text.textContent = url || 'Código indisponível';
  text.classList.toggle('placeholder', !url);
  $('copyPairingBtn').disabled = !url;
  if (url && options.qr) {
    $('qrImg').src = options.qr;
    $('qrWrap').classList.remove('hidden');
  } else {
    // Nunca usar /api/qr?url=<code>: o código iria para query/logs.
    $('qrWrap').classList.add('hidden');
  }
  if (url) {
    startPairingCountdown();
  } else {
    stopPairingCountdown();
    setPairingChip('', false);
    if (meta) meta.textContent = 'Não foi possível gerar o código agora.';
  }
}
async function api(path, options) {
  const opts = options || {};
  const headers = Object.assign({'X-Requested-With': 'panel'}, opts.headers || {});
  const response = await fetch(path, Object.assign({}, opts, {headers: headers, credentials: 'same-origin'}));
  if (response.status === 401) {
    window.location.href = '/login';
    const err = new Error('Sessão expirada.');
    err.status = 401;
    throw err;
  }
  let data = null;
  const contentType = response.headers.get('content-type') || '';
  if (contentType.indexOf('application/json') !== -1) {
    try { data = await response.json(); } catch (_) { data = null; }
  } else {
    const text = await response.text();
    data = {detail: text};
  }
  if (!response.ok) {
    const err = new Error((data && data.detail) ? String(data.detail) : 'Erro inesperado.');
    err.status = response.status;
    throw err;
  }
  return data;
}
function pick(obj, keys) {
  if (!obj || typeof obj !== 'object') return undefined;
  for (const key of keys) {
    if (obj[key] !== undefined && obj[key] !== null && obj[key] !== '') return obj[key];
  }
  return undefined;
}
function snapshotCount(data) {
  const value = pick(data, ['snapshots', 'snapshot_count', 'snapshotCount', 'count', 'total_snapshots']);
  if (Array.isArray(value)) return String(value.length);
  if (typeof value === 'number') return String(Math.trunc(value));
  if (value && typeof value === 'object') {
    const inner = pick(value, ['count', 'total', 'length']);
    if (typeof inner === 'number') return String(Math.trunc(inner));
  }
  if (typeof value === 'string' && /^\\d+$/.test(value.trim())) return value.trim();
  return '—';
}
function lastSnapshot(data) {
  const value = pick(data, ['last_snapshot', 'latest_snapshot', 'last_snapshot_at', 'last_backup', 'last_backup_at', 'latest_backup', 'last_snapshot_time']);
  if (value !== undefined) return fmtTs(value);
  if (Array.isArray(data.snapshots) && data.snapshots.length) {
    const last = data.snapshots[data.snapshots.length - 1];
    if (last && typeof last === 'object') {
      const inner = pick(last, ['created_at', 'timestamp', 'date', 'time', 'at']);
      if (inner !== undefined) return fmtTs(inner);
    }
  }
  return '—';
}
function renderStatus(data) {
  const reachable = data.reachable !== false;
  const status = String(pick(data, ['status', 'state']) || '');
  const statusLower = status.toLowerCase();
  const badStates = ['error', 'down', 'unhealthy', 'failed', 'fail', 'degraded', 'offline'];
  let healthy = reachable;
  if (data.ok === false || data.healthy === false) healthy = false;
  if (badStates.indexOf(statusLower) !== -1) healthy = false;

  let label = status || 'Operacional';
  if (['', 'ok', 'healthy', 'up', 'operational', 'online'].indexOf(statusLower) !== -1) label = 'Operacional';
  if (!reachable) label = 'Indisponível';

  $('backupState').textContent = label;
  $('backupDot').className = 'dot ' + (healthy ? 'ok' : 'bad');
  $('snapCount').textContent = snapshotCount(data);
  $('lastSnap').textContent = lastSnapshot(data);
  try {
    $('statusRaw').textContent = JSON.stringify(data, null, 2);
  } catch (_) {
    $('statusRaw').textContent = String(data);
  }
  const linkDot = $('linkState');
  if (linkDot && !currentUrl) linkDot.className = 'dot bad';
}
async function loadCurrent() {
  try {
    const data = await api('/api/current');
    setServer(data.url, {
      createdAt: data.created_at || data.updated_at || data.fetched_at,
      derivedBase: Boolean(data.derived_from_pairing)
    });
  } catch (err) {
    if (err.status === 401) return;
    if (currentUrl) {
      $('linkMeta').textContent = 'Falha ao atualizar · exibindo o último valor carregado.';
    } else {
      $('linkState').className = 'dot bad';
      $('linkMeta').textContent = 'Não foi possível consultar o backup agora.';
    }
  }
}
async function loadStatus() {
  if (statusLoading) return;
  statusLoading = true;
  const button = $('refreshStatus');
  button.disabled = true;
  try {
    const data = await api('/api/status');
    renderStatus(data || {});
  } catch (err) {
    if (err.status !== 401) {
      $('backupState').textContent = 'Indisponível';
      $('backupDot').className = 'dot bad';
      $('snapCount').textContent = '—';
      $('lastSnap').textContent = '—';
      $('statusRaw').textContent = 'Não foi possível consultar o serviço de backup.';
    }
  } finally {
    statusLoading = false;
    button.disabled = false;
  }
}
function renderBrowser(data) {
  const online = Boolean(data && data.ok === true);
  const version = online && data.browser ? String(data.browser) : 'CDP não disponível';
  $('browserState').textContent = online ? 'Online' : 'Offline';
  $('browserDot').className = 'dot ' + (online ? 'ok' : 'bad');
  $('browserVersion').textContent = version;
}
async function loadBrowser() {
  if (browserLoading) return;
  browserLoading = true;
  try {
    const data = await api('/api/browser');
    renderBrowser(data || {});
  } catch (err) {
    if (err.status !== 401) renderBrowser({ok: false});
  } finally {
    browserLoading = false;
  }
}
async function refreshAll() {
  await Promise.allSettled([loadStatus(), loadBrowser()]);
}
async function generateLink() {
  const button = $('newLinkBtn');
  if (button.disabled) return;
  const label = button.querySelector('.btn-label');
  const original = label ? label.textContent : button.textContent;
  button.disabled = true;
  if (label) label.textContent = 'Gerando…';
  try {
    const data = await api('/api/new-link', {method: 'POST'});
    showPairing(data);
    toast('Código gerado · uso único · válido por 5 min.', 'ok');
    refreshAll();
  } catch (err) {
    if (err.status !== 401) toast(err.message || 'Não foi possível gerar o link.', 'err');
  } finally {
    button.disabled = false;
    if (label) label.textContent = original;
  }
}
async function copyText(value) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(value);
    return;
  }
  const area = document.createElement('textarea');
  area.value = value;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.opacity = '0';
  document.body.appendChild(area);
  area.select();
  document.execCommand('copy');
  document.body.removeChild(area);
}
async function copyLink() {
  if (!currentUrl) return;
  try {
    await copyText(currentUrl);
    toast('Endereço copiado.', 'ok');
  } catch (_) {
    toast('Não foi possível copiar o endereço.', 'err');
  }
}
async function copyPairing() {
  if (!pairingUrl) return;
  try {
    await copyText(pairingUrl);
    toast('Código copiado.', 'ok');
  } catch (_) {
    toast('Não foi possível copiar o código.', 'err');
  }
}
function init() {
  if (linkText.dataset.url) {
    setServer(linkText.dataset.url, {
      createdAt: linkText.dataset.updated || ''
    });
  }
  $('newLinkBtn').addEventListener('click', generateLink);
  $('copyBtn').addEventListener('click', copyLink);
  const copyPairingBtn = $('copyPairingBtn');
  if (copyPairingBtn) copyPairingBtn.addEventListener('click', copyPairing);
  $('refreshStatus').addEventListener('click', refreshAll);
  $('openLink').addEventListener('click', (event) => {
    if (!currentUrl) event.preventDefault();
  });
  linkText.addEventListener('click', (event) => {
    if (!currentUrl) event.preventDefault();
  });
  loadCurrent();
  refreshAll();
  statusTimer = setInterval(() => {
    if (!document.hidden) refreshAll();
  }, 60000);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refreshAll();
  });
}
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
"""

DASHBOARD_PAGE = """<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#0c0c0c">
<meta name="robots" content="noindex, nofollow">
<title>Painel OpenCode</title>
<link rel="icon" href="__FAVICON__">
<style>__BASE_CSS__</style>
</head>
<body class="dash-body">
<div class="wrap">
  <header class="topbar">
    <div class="brand">
      <div class="brand-mark small" aria-hidden="true">
        <svg viewBox="0 0 240 300" xmlns="http://www.w3.org/2000/svg">
          <path class="logo-inner" d="M180 240H60V120H180V240Z"/>
          <path class="logo-code" d="M180 60H60V240H180V60ZM240 300H0V0H240V300Z"/>
        </svg>
      </div>
      <div class="brand-copy">
        <p class="eyebrow">Opencode / Painel</p>
        <h1>Console</h1>
      </div>
    </div>
    <a class="ghost-btn" href="/logout">[ Sair ]</a>
  </header>

  <p class="session-line"><span><span class="ok">●</span> Sessão autenticada</span><span>[SESSION 7D]</span></p>

  <main class="stack">
    <section class="card" aria-labelledby="link-title">
      <div class="card-head">
        <h2 id="link-title"><span class="card-index">[01]</span> Conexão</h2>
        <span id="linkState" class="dot __LINK_DOT__" aria-label="Estado do endereço do servidor"></span>
      </div>
      <div class="link-box">
        <span class="box-label">[ENDEREÇO DO SERVIDOR]</span>
        <a id="linkText" class="link-text__LINK_CLASS__" href="__LINK_HREF__"
           data-url="__LINK_URL__" data-updated="__LINK_UPDATED__"
           target="_blank" rel="noopener noreferrer">__LINK_TEXT__</a>
        <p id="linkMeta" class="meta">__LINK_META__</p>
      </div>
      <div class="actions">
        <button id="newLinkBtn" class="btn btn-primary" type="button">
          <span class="btn-glyph" aria-hidden="true">+</span>
          <span class="btn-label">Gerar código para novo dispositivo</span>
        </button>
        <button id="copyBtn" class="btn btn-secondary" type="button" __COPY_DISABLED__>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="square" aria-hidden="true"><rect x="9" y="9" width="12" height="12"/><path d="M5 15H3V3h12v2"/></svg>
          <span>Copiar endereço</span>
        </button>
      </div>
      <p class="hint">Código de pareamento: uso único · válido por 5 min · não desconecta dispositivos já pareados.</p>
      <div id="pairingBox" class="pairing-box hidden">
        <div class="pairing-head">
          <span class="box-label">[CÓDIGO PARA NOVO DISPOSITIVO]</span>
          <span id="pairingChip" class="chip hidden"></span>
        </div>
        <code id="pairingText" class="link-text placeholder">Nenhum código gerado</code>
        <p id="pairingMeta" class="meta">Gere um código imediatamente antes de escanear no novo dispositivo.</p>
        <div id="qrWrap" class="qr-wrap hidden">
          <img id="qrImg" alt="QR code do código de pareamento" width="200" height="200">
          <p class="qr-hint">Escaneie ou aponte a câmera</p>
        </div>
        <div class="actions">
          <button id="copyPairingBtn" class="btn btn-secondary" type="button" disabled>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="square" aria-hidden="true"><rect x="9" y="9" width="12" height="12"/><path d="M5 15H3V3h12v2"/></svg>
            <span>Copiar código</span>
          </button>
        </div>
      </div>
      <a id="openLink" class="open-link__OPEN_CLASS__" href="__LINK_HREF__" target="_blank" rel="noopener noreferrer">
        <span>Abrir endereço do servidor</span><span aria-hidden="true">↗</span>
      </a>
    </section>

    <section class="card" aria-labelledby="backup-title">
      <div class="card-head">
        <h2 id="backup-title"><span class="card-index">[02]</span> Backup</h2>
        <span class="pill"><span id="backupDot" class="dot __BACKUP_DOT__"></span><span id="backupState">__BACKUP_STATE__</span></span>
      </div>
      <div class="metrics">
        <div class="metric">
          <span class="metric-label">[SNAPSHOTS]</span>
          <strong id="snapCount">__SNAP_COUNT__</strong>
        </div>
        <div class="metric">
          <span class="metric-label">[ÚLTIMO SNAPSHOT]</span>
          <strong id="lastSnap">__LAST_SNAPSHOT__</strong>
        </div>
      </div>
      <details class="details">
        <summary>[RAW] Detalhes do serviço</summary>
        <pre id="statusRaw">__STATUS_RAW__</pre>
      </details>
      <button id="refreshStatus" class="btn btn-quiet" type="button">Atualizar status</button>
    </section>

    <section class="card" aria-labelledby="browser-title">
      <div class="card-head">
        <h2 id="browser-title"><span class="card-index">[03]</span> Browser</h2>
        <span class="pill"><span id="browserDot" class="dot __BROWSER_DOT__"></span><span id="browserState">__BROWSER_STATE__</span></span>
      </div>
      <p class="browser-note">Use o browser para login/captcha; o agente continua na mesma sessão via CDP.</p>
      <div class="browser-detail">
        <span>[CDP]</span>
        <strong id="browserVersion">__BROWSER_VERSION__</strong>
      </div>
      <a id="browserOpen" class="open-link" href="__BROWSER_HREF__" target="_blank" rel="noopener noreferrer">
        <span>Abrir browser</span><span aria-hidden="true">↗</span>
      </a>
      <div class="browser-creds">
        <span class="box-label">[ACESSO]</span>
        <p>Usuário <code>__BROWSER_USER__</code> · Senha: configurada no Railway (não exibida)</p>
        <p>Use o browser para login/captcha; o agente continua na mesma sessão via CDP.</p>
      </div>
    </section>

    <p class="foot-note">[SECURE] Credenciais e tokens ficam apenas no servidor.</p>
  </main>
</div>
<div id="toast" class="toast" role="status" aria-live="polite"></div>
<script>__DASHBOARD_JS__</script>
</body>
</html>
"""


def render_login(error: str = "", cpf: str = "") -> str:
    alert = f'<div class="alert" role="alert">{_esc(error)}</div>' if error else ""
    return (
        LOGIN_PAGE.replace("__FAVICON__", FAVICON)
        .replace("__BASE_CSS__", BASE_CSS)
        .replace("__ALERT__", alert)
        .replace("__CPF__", _esc(cpf))
    )


def render_dashboard(
    current: dict[str, Any],
    health: dict[str, Any],
    browser: dict[str, Any] | None = None,
) -> str:
    url = current.get("url") if _valid_url(current.get("url")) else ""
    href = url or "#"
    link_meta = "Não foi possível carregar o endereço agora."
    created = current.get("created_at") or current.get("updated_at")
    if url:
        if current.get("derived_from_pairing"):
            link_meta = "Endereço durável derivado de um código antigo · o código não é exibido"
        elif created not in (None, ""):
            link_meta = f"Endereço durável · publicado em {fmt_ts(created)}"
        else:
            link_meta = "Endereço durável do servidor"

    backup = backup_view(health)
    browser = browser or {}
    browser_online = browser.get("ok") is True
    browser_public = (
        BROWSER_PUBLIC_URL
        if _valid_url(BROWSER_PUBLIC_URL)
        else DEFAULT_BROWSER_PUBLIC_URL
    )
    if browser_online:
        browser_version = str(browser.get("browser") or "Chromium")[:160]
    else:
        browser_version = str(browser.get("error") or "CDP indisponível")[:160]

    replacements = {
        "__FAVICON__": FAVICON,
        "__BASE_CSS__": BASE_CSS,
        "__DASHBOARD_JS__": DASHBOARD_JS,
        "__LINK_TEXT__": _esc(url or "Nenhum endereço disponível"),
        "__LINK_HREF__": _esc(href),
        "__LINK_URL__": _esc(url),
        "__LINK_UPDATED__": _esc(created or ""),
        "__LINK_CLASS__": "" if url else " placeholder",
        "__LINK_DOT__": "ok" if url else "bad",
        "__LINK_META__": _esc(link_meta),
        "__OPEN_CLASS__": "" if url else " is-disabled",
        "__COPY_DISABLED__": "" if url else "disabled",
        "__BACKUP_DOT__": backup["dot"],
        "__BACKUP_STATE__": _esc(backup["state"]),
        "__SNAP_COUNT__": _esc(backup["snapshots"]),
        "__LAST_SNAPSHOT__": _esc(backup["last"]),
        "__STATUS_RAW__": _esc(backup["raw"]),
        "__BROWSER_DOT__": "ok" if browser_online else "bad",
        "__BROWSER_STATE__": "Online" if browser_online else "Offline",
        "__BROWSER_VERSION__": _esc(browser_version),
        "__BROWSER_HREF__": _esc(browser_public),
        "__BROWSER_USER__": _esc(BROWSER_USER),
    }
    page = DASHBOARD_PAGE
    for placeholder, value in replacements.items():
        page = page.replace(placeholder, value)
    return page


# ---------------------------------------------------------------------------
# Rotas
# ---------------------------------------------------------------------------


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    headers = response.headers
    headers["X-Content-Type-Options"] = "nosniff"
    headers["X-Frame-Options"] = "DENY"
    headers["Referrer-Policy"] = "no-referrer"
    headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    headers["Strict-Transport-Security"] = "max-age=31536000"
    headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; "
        "connect-src 'self'; "
        "base-uri 'none'; "
        "form-action 'self'; "
        "frame-ancestors 'none'"
    )
    headers["Cache-Control"] = "no-store"
    return response


@app.get("/health")
async def health():
    return JSONResponse({"ok": True, "service": "opencode-panel"})


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    if verify_session(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse("/", status_code=303)
    return HTMLResponse(render_login())


@app.post("/login", response_class=HTMLResponse)
async def login_submit(request: Request, cpf: str = Form(""), password: str = Form("")):
    # Uniform failure: wrong CPF, wrong password and locked-out all return
    # the same 401 body ("CPF ou senha inválidos."); only Retry-After (when
    # limited) and response timing differ. Reset policy: a success clears
    # that IP's bucket only -- global failure history is retained.
    ip = _client_ip(request)
    if not CONFIGURED:
        _audit_login("unconfigured", ip)
        return HTMLResponse(
            render_login("Painel não configurado. Defina PANEL_CPF, PANEL_PASSWORD e PANEL_SECRET.", cpf),
            status_code=503,
        )
    blocked, retry_after = login_limiter.check(ip)
    if blocked:
        credentials_ok(cpf, password)  # keep credential timing; result discarded
        _audit_login("locked", ip)
        response = HTMLResponse(render_login("CPF ou senha inválidos.", cpf), status_code=401)
        response.headers["Retry-After"] = str(retry_after)
        return response
    if credentials_ok(cpf, password):
        login_limiter.record_success(ip)
        _audit_login("success", ip)
        response = RedirectResponse("/", status_code=303)
        _safe_cookie(response, sign_session(_session_cpf()))
        return response

    retry_after, delay = login_limiter.record_failure(ip)
    _audit_login("failure", ip)
    if delay > 0:
        await asyncio.sleep(delay)
    response = HTMLResponse(render_login("CPF ou senha inválidos.", cpf), status_code=401)
    if retry_after:
        response.headers["Retry-After"] = str(retry_after)
    return response


@app.get("/logout")
async def logout(request: Request):
    revoke_session(request.cookies.get(SESSION_COOKIE))
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(
        SESSION_COOKIE,
        path="/",
        httponly=True,
        samesite="lax",
        secure=True,
    )
    return response


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    if not verify_session(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse("/login", status_code=303)
    if not CONFIGURED:
        return HTMLResponse(
            render_login("Painel não configurado. Defina PANEL_CPF, PANEL_PASSWORD e PANEL_SECRET."),
            status_code=503,
        )
    current, health, browser = await asyncio.gather(
        _safe_current(), _safe_health(), _safe_browser()
    )
    return HTMLResponse(render_dashboard(current, health, browser))


@app.get("/api/current")
async def api_current(request: Request):
    require_api(request)
    try:
        data = await fetch_current()
    except UpstreamError as exc:
        logger.warning("api/current: %s", exc)
        raise HTTPException(status_code=502, detail="Não foi possível consultar o link atual.") from None
    except Exception as exc:  # noqa: BLE001
        logger.warning("api/current falhou: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Não foi possível consultar o link atual.") from None
    if not data.get("url"):
        raise HTTPException(status_code=502, detail="Nenhum link disponível no momento.")
    return JSONResponse(data)


@app.post("/api/new-link")
async def api_new_link(request: Request):
    require_api(request)
    if request.headers.get("x-requested-with") != "panel":
        raise HTTPException(status_code=403, detail="Requisição inválida.")

    try:
        generated = await request_helper_new_link()
    except UpstreamError as exc:
        logger.warning("api/new-link: %s", exc)
        raise HTTPException(status_code=502, detail="Não foi possível gerar um novo link agora.") from None
    except Exception as exc:  # noqa: BLE001
        logger.warning("api/new-link falhou: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Não foi possível gerar um novo link agora.") from None

    url = generated["url"]
    expires_in = _as_int(generated.get("expires_in")) or 300
    if expires_in < 30 or expires_in > 900:
        expires_in = 300
    expires_at = generated.get("expires_at")
    if not expires_at:
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
    base_url = generated.get("base_url") or _base_from_pairing(url)
    if not _valid_url(base_url):
        logger.warning("api/new-link: helper sem base válida")
        raise HTTPException(status_code=502, detail="Helper não retornou a base do servidor.")
    created_at = generated.get("created_at")
    if not isinstance(created_at, str) or not created_at:
        created_at = datetime.now(timezone.utc).isoformat()

    try:
        png = await run_in_threadpool(qr_png_bytes, url)
        qr_data = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
    except Exception as exc:  # noqa: BLE001
        logger.warning("qr generation falhou: %s", type(exc).__name__)
        qr_data = None

    # The pairing code is ephemeral and one-time. It must never replace the
    # durable server address stored in the registry.
    logger.info("api/new-link: pairing code generated (expires_in=%ss)", expires_in)
    return JSONResponse(
        {
            "url": url,
            "base_url": base_url,
            "kind": "pairing",
            "one_time": True,
            "expires_in": expires_in,
            "expires_at": expires_at,
            "created_at": created_at,
            "server_time": int(time.time()),
            "qr": qr_data,
        }
    )


@app.get("/api/status")
async def api_status(request: Request):
    require_api(request)
    return JSONResponse(await fetch_health())


@app.get("/api/browser")
async def api_browser(request: Request):
    require_api(request)
    try:
        data = await asyncio.wait_for(fetch_browser_status(), timeout=RENDER_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - status nunca deve derrubar o painel
        logger.warning("api/browser falhou: %s", type(exc).__name__)
        data = {"ok": False, "error": "CDP indisponível"}
    return JSONResponse(data)


@app.get("/api/sales/summary")
async def api_sales_summary(request: Request):
    """Resumo de vendas (hoje/total por plataforma e status), sem PII.

    Lê ``SALES_DB_PATH`` a cada chamada; sem DB/tabela retorna zeros (200).
    Receita soma ``amount_cents`` exceto status refunded/refused/cancelled/pending.
    """
    require_api(request)

    def _section(count, revenue, platform_rows, status_rows):
        by_platform = {
            str(name): {"count": int(n), "revenue_cents": int(rev), "amount_cents": int(rev)}
            for name, n, rev in platform_rows
        }
        by_status = {
            str(name): {"count": int(n), "revenue_cents": int(rev), "amount_cents": int(rev)}
            for name, n, rev in status_rows
        }
        return {
            "count": int(count),
            "revenue_cents": int(revenue),
            "amount_cents": int(revenue),
            "by_platform": by_platform,
            "by_status": by_status,
            "platforms": [
                {"platform": str(name), "count": int(n), "revenue_cents": int(rev), "amount_cents": int(rev)}
                for name, n, rev in platform_rows
            ],
            "statuses": [
                {"status": str(name), "count": int(n), "revenue_cents": int(rev), "amount_cents": int(rev)}
                for name, n, rev in status_rows
            ],
        }

    def _empty():
        today = _section(0, 0, [], [])
        total = _section(0, 0, [], [])
        return {"today": today, "total": total, "by_platform": [], "by_status": []}

    db_path = os.getenv("SALES_DB_PATH", "/data/sales.db")
    if not db_path or db_path == ":memory:" or not os.path.exists(db_path):
        # Production topology: the ledger volume belongs to the backup-drive
        # service; this panel cannot mount it, so proxy the aggregate.
        proxied = await fetch_sales_summary()
        if proxied is not None:
            return JSONResponse({**proxied, "reachable": True})
        return JSONResponse({**_empty(), "reachable": False})

    def _query():
        from urllib.request import pathname2url

        revenue = (
            "COALESCE(SUM(CASE WHEN status NOT IN ('refunded','refused','cancelled','pending') "
            "THEN COALESCE(amount_cents, 0) ELSE 0 END), 0)"
        )

        def _from(conn, where):
            total_row = conn.execute(
                f"SELECT COUNT(*), {revenue} FROM sales_events {where}"
            ).fetchone()
            platforms = conn.execute(
                f"SELECT platform, COUNT(*), {revenue} FROM sales_events {where} "
                "GROUP BY platform ORDER BY platform"
            ).fetchall()
            statuses = conn.execute(
                f"SELECT status, COUNT(*), {revenue} FROM sales_events {where} "
                "GROUP BY status ORDER BY status"
            ).fetchall()
            return _section(total_row[0], total_row[1], platforms, statuses)

        conn = sqlite3.connect(f"file:{pathname2url(db_path)}?mode=ro", uri=True, timeout=5.0)
        try:
            today = _from(conn, "WHERE date(created_at) = date('now')")
            total = _from(conn, "")
        finally:
            conn.close()
        return {
            "today": today,
            "total": total,
            "by_platform": total["platforms"],
            "by_status": total["statuses"],
        }

    try:
        data = await run_in_threadpool(_query)
    except Exception as exc:  # noqa: BLE001 - summary nunca deve derrubar o painel
        logger.warning("api/sales/summary falhou: %s", type(exc).__name__)
        return JSONResponse(_empty())
    return JSONResponse({**data, "reachable": True})


@app.get("/api/qr")
async def api_qr(request: Request, url: str = ""):
    require_api(request)
    target = (url or "").strip()
    if not _valid_url(target):
        raise HTTPException(status_code=400, detail="URL inválida.")
    try:
        png = await run_in_threadpool(qr_png_bytes, target)
    except Exception as exc:  # noqa: BLE001
        logger.warning("qr generation falhou: %s", type(exc).__name__)
        raise HTTPException(status_code=500, detail="Não foi possível gerar o QR code.") from None
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": "no-store", "Content-Disposition": "inline; filename=link-qr.png"},
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="0.0.0.0", port=PORT)
