"""WAHA (WhatsApp HTTP API) client for observability alerts.

This module is deliberately small and defensive:

* it is **feature-flagged** (``WAHA_ENABLED=0`` is a pure no-op);
* it never raises for an operational failure - callers get a
  :class:`WahaResult` instead;
* retries are bounded and only for transient failures (429/5xx/transport);
* secrets are never included in results, logs or ``repr``.

The observability orchestration lives in :mod:`observability`; this module only
knows how to render an alert and deliver it to a group via ``POST /api/sendText``.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from core.redact import redact

log = logging.getLogger("backup_drive.waha")

REDACTED = "<REDACTED>"

DEFAULT_TIMEOUT = 5.0
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_RETRY_BACKOFF = 0.5
DEFAULT_DEDUPE_TTL = 6 * 60 * 60
DEFAULT_STATE_TTL = 7 * 24 * 60 * 60

#: HTTP statuses worth retrying.  401/403/400/404 are permanent for this call.
RETRY_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})


class WahaError(Exception):
    """Raised only for local configuration/programming errors.

    Network and HTTP failures are returned as :class:`WahaResult` instead.
    Messages never contain the API key, group id or response body.
    """


def _env_bool(value: Optional[str], default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _opt_float(value: Optional[str], default: float) -> float:
    if value is None or value.strip() == "":
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _opt_int(value: Optional[str], default: int) -> int:
    if value is None or value.strip() == "":
        return default
    try:
        return int(value)
    except ValueError:
        return default


def waha_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Return True only when ``WAHA_ENABLED`` is explicitly truthy."""
    source = os.environ if env is None else env
    return _env_bool(source.get("WAHA_ENABLED"), False)


@dataclass(frozen=True)
class WahaConfig:
    """Configuration for the WAHA client.  Defaults are inert (flag off)."""

    enabled: bool = False
    base_url: str = "http://127.0.0.1:3000"
    api_key: str = ""
    session: str = "default"
    group_id: str = ""
    timeout: float = DEFAULT_TIMEOUT
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    retry_backoff: float = DEFAULT_RETRY_BACKOFF
    dedupe_ttl: int = DEFAULT_DEDUPE_TTL
    state_ttl: int = DEFAULT_STATE_TTL
    state_key: str = "obs:state"

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "WahaConfig":
        source = os.environ if env is None else env
        return cls(
            enabled=_env_bool(source.get("WAHA_ENABLED"), False),
            base_url=(source.get("WAHA_URL") or "http://127.0.0.1:3000").rstrip("/"),
            api_key=source.get("WAHA_API_KEY") or "",
            session=source.get("WAHA_SESSION") or "default",
            group_id=source.get("WAHA_GROUP_ID") or "",
            timeout=max(0.1, _opt_float(source.get("WAHA_TIMEOUT"), DEFAULT_TIMEOUT)),
            max_attempts=max(1, _opt_int(source.get("WAHA_MAX_ATTEMPTS"), DEFAULT_MAX_ATTEMPTS)),
            retry_backoff=max(0.0, _opt_float(source.get("WAHA_RETRY_BACKOFF"), DEFAULT_RETRY_BACKOFF)),
            dedupe_ttl=max(1, _opt_int(source.get("WAHA_DEDUPE_TTL"), DEFAULT_DEDUPE_TTL)),
            state_ttl=max(1, _opt_int(source.get("WAHA_STATE_TTL"), DEFAULT_STATE_TTL)),
            state_key=source.get("WAHA_STATE_KEY") or "obs:state",
        )

    def validate(self) -> list[str]:
        """Return a list of missing/invalid fields (no values included)."""
        problems: list[str] = []
        if not self.enabled:
            return problems
        if not self.base_url or not re.match(r"^https?://", self.base_url):
            problems.append("WAHA_URL")
        if not self.api_key:
            problems.append("WAHA_API_KEY")
        if not self.group_id or not self.group_id.endswith("@g.us"):
            problems.append("WAHA_GROUP_ID")
        if not self.session:
            problems.append("WAHA_SESSION")
        return problems

    def __repr__(self) -> str:  # noqa: D105 - explicit redaction is the point
        return (
            "WahaConfig("
            f"enabled={self.enabled!r}, base_url={self.base_url!r}, "
            f"api_key={REDACTED!r}, session={self.session!r}, "
            f"group_id={REDACTED!r}, timeout={self.timeout!r}, "
            f"max_attempts={self.max_attempts!r}, retry_backoff={self.retry_backoff!r}, "
            f"dedupe_ttl={self.dedupe_ttl!r}, state_ttl={self.state_ttl!r}, "
            f"state_key={self.state_key!r})"
        )

    __str__ = __repr__


@dataclass
class WahaResult:
    """Outcome of a WAHA operation.  Safe to log/serialize."""

    ok: bool
    skipped: bool = False
    reason: str = ""
    attempts: int = 0
    status_code: Optional[int] = None
    error: str = ""
    message_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Optional[datetime]) -> datetime:
    if value is None:
        return _utcnow()
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _check_dict(check: Any) -> dict[str, Any]:
    if isinstance(check, Mapping):
        return dict(check)
    if hasattr(check, "to_dict"):
        try:
            return dict(check.to_dict())
        except Exception:  # noqa: BLE001
            pass
    return {
        "name": str(getattr(check, "name", "check")),
        "ok": bool(getattr(check, "ok", False)),
        "detail": str(getattr(check, "detail", "") or ""),
        "latency_ms": float(getattr(check, "latency_ms", 0.0) or 0.0),
    }


def render_alert(
    kind: Any,
    checks: Iterable[Any] = (),
    failing: Optional[Sequence[str]] = None,
    *,
    now: Optional[datetime] = None,
) -> str:
    """Render a short, PII-free alert message.

    ``kind`` is ``"failure"`` or ``"recovery"``.  Any secret-looking text in
    check details is scrubbed by :func:`core.redact.redact`.
    """

    moment = _as_utc(now)
    when = moment.strftime("%Y-%m-%dT%H:%M:%SZ")
    items = [_check_dict(item) for item in checks]
    if hasattr(kind, "kind"):
        if failing is None:
            failing = list(getattr(kind, "failing", []) or [])
        kind = getattr(kind, "kind")
    elif isinstance(kind, Mapping) and "kind" in kind:
        if failing is None:
            failing = list(kind.get("failing") or [])
        kind = kind.get("kind")
    kind = str(kind or "failure").lower()

    if kind == "recovery":
        header = "[OBS] OK - recuperado"
        detail = "Todos os servicos monitorados voltaram a responder."
        action = "Nenhuma acao necessaria; monitorar o proximo ciclo."
    else:
        header = "[OBS] FALHA"
        names = [str(name) for name in (failing or []) if str(name)]
        if not names:
            names = [str(item.get("name")) for item in items if not item.get("ok")]
        detail = "Servico(s) com falha: " + (", ".join(sorted(set(names))) or "desconhecido")
        action = "Verificar /health e logs; rollback se persistir."

    bits = []
    for item in items:
        name = str(item.get("name") or "check")
        state = "ok" if item.get("ok") else "fail"
        extra = str(item.get("detail") or "").strip()
        latency = item.get("latency_ms")
        suffix = f" ({extra})" if extra else ""
        if isinstance(latency, (int, float)):
            suffix += f" {latency:.0f}ms"
        bits.append(f"{name}={state}{suffix}")

    text = (
        f"{header}\n{detail}\nHorario: {when}\n"
        f"Checks: {'; '.join(bits) or 'n/a'}\nAcao: {action}"
    )
    return redact(text)[:4000]


def send_text(
    text: str,
    config: Optional[WahaConfig] = None,
    *,
    client: Any = None,
    sleep: Callable[[float], Any] = time.sleep,
) -> WahaResult:
    """Send ``text`` to the configured group.  Never raises.

    ``client`` is any object with an httpx-compatible ``post(url, json=...,
    headers=..., timeout=...)`` method.  When omitted, a short-lived
    ``httpx.Client`` is created.
    """

    cfg = config or WahaConfig.from_env()
    if not cfg.enabled:
        return WahaResult(ok=True, skipped=True, reason="flag_off")

    problems = cfg.validate()
    if problems:
        return WahaResult(ok=False, reason="config_error", error="missing:" + ",".join(problems))

    url = f"{cfg.base_url.rstrip('/')}/api/sendText"
    payload = {
        "session": cfg.session,
        "chatId": cfg.group_id,
        "text": redact(text)[:4000],
    }
    headers = {"X-Api-Key": cfg.api_key, "Accept": "application/json"}

    owns_client = client is None
    active_client = client
    attempts = 0
    last_status: Optional[int] = None
    last_error = "send_failed"

    try:
        if active_client is None:
            import httpx

            active_client = httpx.Client(
                timeout=httpx.Timeout(cfg.timeout, connect=min(2.0, cfg.timeout)),
                follow_redirects=False,
            )

        for attempt in range(1, max(1, int(cfg.max_attempts)) + 1):
            attempts = attempt
            try:
                response = active_client.post(url, json=payload, headers=headers, timeout=cfg.timeout)
                status = int(getattr(response, "status_code", 0) or 0)
                last_status = status
                if 200 <= status < 300:
                    message_id = ""
                    try:
                        body = response.json()
                        if isinstance(body, Mapping):
                            message_id = str(body.get("id") or body.get("messageId") or "")[:128]
                    except Exception:  # noqa: BLE001 - success does not depend on JSON
                        pass
                    return WahaResult(
                        ok=True,
                        reason="sent",
                        attempts=attempt,
                        status_code=status,
                        message_id=message_id,
                    )
                last_error = f"http_{status}"
                if status in RETRY_STATUSES and attempt < cfg.max_attempts:
                    _sleep(sleep, cfg.retry_backoff * attempt)
                    continue
                return WahaResult(ok=False, reason="send_failed", attempts=attempt, status_code=status, error=last_error)
            except Exception as exc:  # noqa: BLE001 - contract: never propagate
                last_error = _transport_error(exc)
                if attempt < cfg.max_attempts:
                    _sleep(sleep, cfg.retry_backoff * attempt)
                    continue
                return WahaResult(ok=False, reason="send_failed", attempts=attempt, status_code=last_status, error=last_error)
    except Exception as exc:  # noqa: BLE001 - client construction etc.
        return WahaResult(ok=False, reason="send_failed", attempts=attempts, status_code=last_status, error=_transport_error(exc))
    finally:
        if owns_client and active_client is not None:
            try:
                active_client.close()
            except Exception:  # noqa: BLE001
                pass

    return WahaResult(ok=False, reason="send_failed", attempts=attempts, status_code=last_status, error=last_error)


def send_alert(
    kind: Any,
    checks: Iterable[Any] = (),
    failing: Optional[Sequence[str]] = None,
    *,
    config: Optional[WahaConfig] = None,
    client: Any = None,
    now: Optional[datetime] = None,
    sleep: Callable[[float], Any] = time.sleep,
) -> WahaResult:
    """Render and send an alert (or send ``kind`` verbatim when it is plain text)."""
    try:
        if not checks and not failing and str(kind).lower() not in {"failure", "recovery"}:
            text = str(kind)
        else:
            text = render_alert(kind, checks, failing, now=now)
    except Exception as exc:  # noqa: BLE001
        return WahaResult(ok=False, reason="render_failed", error=type(exc).__name__)
    return send_text(text, config=config, client=client, sleep=sleep)


def _sleep(sleep: Callable[[float], Any], seconds: float) -> None:
    try:
        if seconds > 0:
            sleep(seconds)
    except Exception:  # noqa: BLE001 - retry pacing must never break the caller
        pass


def _transport_error(exc: Exception) -> str:
    """Classify transport failures without echoing URLs/headers/body."""
    name = type(exc).__name__
    if "Timeout" in name:
        return "timeout"
    if "Connect" in name:
        return "connect_error"
    return name or "request_error"


class WahaClient:
    """Small object wrapper around the module functions (easy to inject)."""

    def __init__(
        self,
        config: Optional[WahaConfig] = None,
        *,
        client: Any = None,
        sleep: Callable[[float], Any] = time.sleep,
    ) -> None:
        self.config = config or WahaConfig.from_env()
        self._client = client
        self._sleep = sleep

    def send_text(self, text: str) -> WahaResult:
        return send_text(text, config=self.config, client=self._client, sleep=self._sleep)

    def send_alert(
        self,
        kind: str,
        checks: Iterable[Any] = (),
        failing: Optional[Sequence[str]] = None,
        *,
        now: Optional[datetime] = None,
    ) -> WahaResult:
        return send_alert(
            kind,
            checks,
            failing,
            config=self.config,
            client=self._client,
            now=now,
            sleep=self._sleep,
        )


# --------------------------------------------------------------------------- #
# Webhook HMAC helpers (WAHA sends X-Webhook-Hmac / X-Webhook-Hmac-Algorithm)
# --------------------------------------------------------------------------- #
def webhook_signature(raw_body: bytes, secret: str, algorithm: str = "sha512") -> str:
    digest = getattr(hashlib, str(algorithm or "sha512").lower(), None)
    if digest is None:
        raise WahaError("unsupported HMAC algorithm")
    return hmac.new(secret.encode("utf-8"), raw_body, digest).hexdigest()


def verify_webhook_hmac(
    raw_body: bytes,
    provided: Optional[str],
    secret: str,
    algorithm: str = "sha512",
) -> bool:
    """Constant-time HMAC verification over the exact raw body bytes."""
    if not provided or not secret:
        return False
    value = str(provided).strip()
    if "=" in value:
        value = value.split("=", 1)[1]
    try:
        expected = webhook_signature(raw_body, secret, algorithm)
    except WahaError:
        return False
    return hmac.compare_digest(expected, value.lower())
