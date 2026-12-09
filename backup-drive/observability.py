"""Health checks + transition alerts for the notification channel.

Design rules (non-negotiable):

* **never raise** for an operational failure - every entrypoint returns a
  structured, serializable dict;
* ``run_observability_check`` **never sends a notification**: it only enqueues
  a ``send_waha_alert`` job (legacy name) on the ``observability`` queue;
* Redis is used for alert state, transition dedupe and job idempotency, with a
  best-effort in-process fallback when Redis is unavailable;
* a provider/observability failure can never touch backup tasks (different
  queue, different code path);
* no phone number, bot token, chat id, API key or group id is written to
  alerts, state or logs.

The OpenCode server itself listens on a random loopback port inside its
container and is not reachable from the private network.  The stable endpoint
is the link-helper (``:8787/health``); the ``opencode`` check therefore probes
the helper and cannot prove the server process itself is healthy.

The HTTP checks are intentionally boring: GET a health endpoint, require a 2xx
and, where it matters, a small JSON marker.  Only status/exception *class* is
reported - never URLs, headers or response bodies.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional

from core.models import Schedule
from core.redact import redact
from notifications import (
    NotificationProvider,
    WahaNotificationProvider,
    build_provider,
    notifications_enabled,
)
from waha import WahaConfig, render_alert

TASK_OBSERVABILITY_CHECK = "observability_check"
TASK_SEND_WAHA_ALERT = "send_waha_alert"
OBSERVABILITY_QUEUE = "observability"

STATE_KEY = "obs:state"
DEDUPE_PREFIX = "obs:dedupe"
SENT_PREFIX = "obs:sent"
WEBHOOK_PREFIX = "obs:webhook"
SCHEDULE_NAME = "observability-check-5min"
DEFAULT_INTERVAL_SECONDS = 300.0
DEFAULT_WEBHOOK_EVENT_TTL = 24 * 60 * 60
# Bare-service DNS fallbacks; the reference profile sets HELPER_URL,
# BACKUP_URL and BROWSER_CDP_URL explicitly (PANEL_URL is not in the profile).
DEFAULT_OPENCODE_HELPER_URL = "http://opencode:8787"
DEFAULT_OPENCODE_BACKUP_URL = "http://opencode-backup:8080"
DEFAULT_PANEL_URL = "http://opencode-panel:8080"
DEFAULT_BROWSER_CDP_URL = "http://browser:9223"

#: Stable check names used by dashboards/tests.
CHECK_OPENCODE = "opencode"
CHECK_OPENCODE_BACKUP = "opencode-backup"
CHECK_OPENCODE_PANEL = "opencode-panel"
CHECK_BROWSER = "browser"
CHECK_BACKUP_DRIVE = "backup-drive"


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Optional[datetime]) -> datetime:
    if value is None:
        return _utcnow()
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _safe_error(exc: BaseException) -> str:
    return redact(f"{type(exc).__name__}: {exc}")[:300]


def _json_safe(value: Any) -> Any:
    """Best-effort conversion to JSON-serializable primitives."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    if hasattr(value, "to_dict"):
        try:
            return _json_safe(value.to_dict())
        except Exception:  # noqa: BLE001
            pass
    return str(value)


# --------------------------------------------------------------------------- #
# data models
# --------------------------------------------------------------------------- #
@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str = ""
    latency_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AlertState:
    status: str  # "ok" | "fail"
    failing: list[str] = field(default_factory=list)
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AlertState":
        return cls(
            status=str(data.get("status") or "ok"),
            failing=[str(x) for x in (data.get("failing") or [])],
            updated_at=str(data.get("updated_at") or ""),
        )


@dataclass
class Transition:
    kind: str  # "failure" | "recovery"
    signature: str
    failing: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# --------------------------------------------------------------------------- #
# checks
# --------------------------------------------------------------------------- #
def run_checks(checks: Mapping[str, Callable[[], Any]]) -> list[CheckResult]:
    """Run every check; an exception becomes a failed check (never raises)."""
    results: list[CheckResult] = []
    for name, check in checks.items():
        started = time.perf_counter()
        detail = ""
        try:
            value = check()
            if isinstance(value, Mapping):
                ok = bool(value.get("ok"))
                detail = str(value.get("detail") or "")
            elif hasattr(value, "ok"):
                ok = bool(getattr(value, "ok"))
                detail = str(getattr(value, "detail", "") or "")
            else:
                ok = bool(value)
                detail = "" if ok else "check returned false"
        except Exception as exc:  # noqa: BLE001 - contract: never propagate
            ok = False
            detail = type(exc).__name__
        results.append(
            CheckResult(
                name=str(name),
                ok=ok,
                detail=redact(detail)[:200],
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
            )
        )
    return results


def _http_detail(exc: Exception) -> str:
    name = type(exc).__name__
    if "Timeout" in name:
        return "timeout"
    if "Connect" in name:
        return "connect_error"
    return name or "http_error"


def _run_http(
    url: str,
    *,
    headers: Optional[Mapping[str, str]] = None,
    auth: Any = None,
    timeout: float = 3.0,
    client_factory: Optional[Callable[[], Any]] = None,
    validator: Optional[Callable[[Any], bool]] = None,
) -> dict[str, Any]:
    client = None
    owned = False
    try:
        if client_factory is None:
            import httpx

            client = httpx.Client(
                timeout=httpx.Timeout(timeout, connect=min(2.0, timeout)),
                follow_redirects=False,
            )
            owned = True
        else:
            client = client_factory()
        kwargs: dict[str, Any] = {"headers": dict(headers or {}), "timeout": timeout}
        if auth is not None:
            kwargs["auth"] = auth
        response = client.get(url, **kwargs)
        status = int(getattr(response, "status_code", 0) or 0)
        if not 200 <= status < 300:
            return {"ok": False, "detail": f"http_{status}"}
        if validator is not None:
            try:
                body = response.json()
            except Exception:  # noqa: BLE001
                return {"ok": False, "detail": "invalid_json"}
            if not validator(body):
                return {"ok": False, "detail": "unhealthy"}
        return {"ok": True, "detail": "ok"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": _http_detail(exc)}
    finally:
        if owned and client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass


def _truthy_marker(body: Any) -> bool:
    if not isinstance(body, Mapping):
        return False
    for key in ("ok", "healthy", "ready", "success"):
        if key in body and body.get(key) is False:
            return False
    for key in ("status", "state"):
        value = str(body.get(key) or "").strip().lower()
        if value in {"error", "down", "unhealthy", "failed", "fail", "degraded", "offline"}:
            return False
    return True


def build_checks(
    env: Optional[Mapping[str, str]] = None,
    *,
    client_factory: Optional[Callable[[], Any]] = None,
    timeout: Optional[float] = None,
) -> dict[str, Callable[[], Any]]:
    """Build the default health checks from environment.

    All URLs have private-network defaults.  Nothing here is contacted until a
    check runs; with no notification provider selected the orchestrator never
    runs them.

    The OpenCode server listens on a random loopback port inside its container
    and is **not reachable** over the private network.  The only stable private
    endpoint is the link-helper (``opencode:8787/health``), so
    the ``opencode`` check probes the helper.  This proves the helper (and the
    opencode service process group) is up, **not** that the OpenCode server
    itself is healthy; use the panel/watchdog for that.
    """

    source = os.environ if env is None else env
    if timeout is None:
        try:
            timeout = float(source.get("OBSERVABILITY_HTTP_TIMEOUT") or "3.0")
        except ValueError:
            timeout = 3.0
    timeout = max(0.2, timeout)

    helper_url = (
        source.get("OPENCODE_HELPER_URL")
        or source.get("HELPER_URL")
        or DEFAULT_OPENCODE_HELPER_URL
    ).rstrip("/")
    backup_url = (
        source.get("OPENCODE_BACKUP_URL")
        or source.get("BACKUP_URL")
        or DEFAULT_OPENCODE_BACKUP_URL
    ).rstrip("/")
    panel_url = (
        source.get("PANEL_URL")
        or source.get("OPENCODE_PANEL_URL")
        or DEFAULT_PANEL_URL
    ).rstrip("/")
    browser_url = (source.get("BROWSER_CDP_URL") or DEFAULT_BROWSER_CDP_URL).rstrip("/")
    drive_url = (source.get("BACKUP_DRIVE_URL") or "http://127.0.0.1:8080").rstrip("/")
    cdp_token = source.get("CDP_TOKEN") or source.get("BROWSER_CDP_TOKEN") or ""

    def check_opencode() -> dict[str, Any]:
        # Only the helper is network-reachable; the OpenCode server itself uses
        # a random loopback port inside the container.
        return _run_http(
            f"{helper_url}/health",
            timeout=timeout,
            client_factory=client_factory,
            validator=_truthy_marker,
        )

    def check_backup() -> dict[str, Any]:
        return _run_http(
            f"{backup_url}/health",
            timeout=timeout,
            client_factory=client_factory,
            validator=_truthy_marker,
        )

    def check_panel() -> dict[str, Any]:
        return _run_http(
            f"{panel_url}/health",
            timeout=timeout,
            client_factory=client_factory,
            validator=_truthy_marker,
        )

    def check_browser() -> dict[str, Any]:
        return _run_http(
            f"{browser_url}/json/version",
            headers={"Accept": "application/json", "X-CDP-Token": cdp_token},
            timeout=timeout,
            client_factory=client_factory,
            validator=_truthy_marker,
        )

    def check_drive() -> dict[str, Any]:
        # /ready requires Bearer API_TOKEN (header only); probe with it if set.
        drive_token = source.get("API_TOKEN") or ""
        headers = (
            {"Accept": "application/json", "Authorization": f"Bearer {drive_token}"}
            if drive_token
            else None
        )
        return _run_http(
            f"{drive_url}/ready",
            headers=headers,
            timeout=timeout,
            client_factory=client_factory,
            validator=_truthy_marker,
        )

    return {
        CHECK_OPENCODE: check_opencode,
        CHECK_OPENCODE_BACKUP: check_backup,
        CHECK_OPENCODE_PANEL: check_panel,
        CHECK_BROWSER: check_browser,
        CHECK_BACKUP_DRIVE: check_drive,
    }


# --------------------------------------------------------------------------- #
# Redis helpers (fail-open)
# --------------------------------------------------------------------------- #
def get_redis(env: Optional[Mapping[str, str]] = None) -> Any:
    """Return a Redis client, or ``None`` if not configured/available.

    No connection is opened here; commands are lazy.  Import/configuration
    failures degrade to the in-process fallback instead of breaking checks.
    """

    source = os.environ if env is None else env
    url = source.get("REDIS_URL") or source.get("BROKER_URL")
    if not url:
        return None
    try:
        import redis

        return redis.Redis.from_url(
            url,
            socket_timeout=float(source.get("OBSERVABILITY_REDIS_TIMEOUT") or "2"),
            socket_connect_timeout=float(source.get("OBSERVABILITY_REDIS_TIMEOUT") or "2"),
            decode_responses=False,
        )
    except Exception:  # noqa: BLE001
        return None


def try_acquire(redis: Any, key: str, ttl: int) -> tuple[bool, bool]:
    """``SET NX EX`` with fail-open semantics.

    Returns ``(acquired, degraded)``.  When Redis is missing or errors, the
    caller is allowed to proceed and ``degraded`` is True.
    """

    if redis is None:
        return True, False
    try:
        acquired = bool(redis.set(key, "1", nx=True, ex=max(1, int(ttl))))
        return acquired, False
    except Exception:  # noqa: BLE001
        return True, True


def release_key(redis: Any, key: str) -> tuple[bool, bool]:
    """Best-effort delete.  Returns ``(released, degraded)``."""
    if redis is None:
        return False, False
    try:
        redis.delete(key)
        return True, False
    except Exception:  # noqa: BLE001
        return False, True


class StateStore:
    """Redis-backed alert state with an in-process fallback."""

    def __init__(self, redis: Any = None, *, key: str = STATE_KEY, ttl: int = 7 * 24 * 60 * 60):
        self.redis = redis
        self.key = key
        self.ttl = max(1, int(ttl))
        self.degraded = False
        self._fallback: Optional[AlertState] = None

    def load(self, now: Optional[datetime] = None) -> Optional[AlertState]:
        _ = _as_utc(now)
        if self.redis is None:
            return self._fallback
        try:
            raw = self.redis.get(self.key)
        except Exception:  # noqa: BLE001
            self.degraded = True
            return self._fallback
        self.degraded = False
        if raw is None:
            return self._fallback
        try:
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            data = json.loads(raw)
            if not isinstance(data, Mapping):
                return self._fallback
            return AlertState.from_dict(data)
        except Exception:  # noqa: BLE001
            return self._fallback

    def save(self, state: AlertState, now: Optional[datetime] = None) -> None:
        _ = _as_utc(now)
        self._fallback = state
        if self.redis is None:
            return
        try:
            self.redis.set(self.key, json.dumps(state.to_dict(), ensure_ascii=False), ex=self.ttl)
            self.degraded = False
        except Exception:  # noqa: BLE001
            self.degraded = True


# --------------------------------------------------------------------------- #
# transitions
# --------------------------------------------------------------------------- #
def compute_transition(
    previous: Optional[AlertState], failing: Any
) -> Optional[Transition]:
    """Return a notification only on an aggregate state transition.

    * first healthy run: silent (no startup spam);
    * first failed run: ``failure``;
    * failure -> failure: silent, even if the failing set changes;
    * failure -> healthy: exactly one ``recovery``;
    * healthy -> healthy: silent.
    """

    if isinstance(failing, AlertState):
        failing = failing.failing
    failing_sorted = sorted({str(name) for name in failing if str(name)})
    if previous is None:
        if failing_sorted:
            return Transition("failure", ",".join(failing_sorted), failing_sorted)
        return None
    if previous.status == "ok":
        if failing_sorted:
            return Transition("failure", ",".join(failing_sorted), failing_sorted)
        return None
    if failing_sorted:
        return None
    return Transition("recovery", "recovered", [])


# --------------------------------------------------------------------------- #
# orchestration: checks -> state -> enqueue only
# --------------------------------------------------------------------------- #
def _alert_id(kind: str, signature: str, moment: datetime) -> str:
    raw = f"{kind}|{signature}|{moment.isoformat()}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def run_observability_check(
    *,
    checks: Optional[Mapping[str, Callable[[], Any]]] = None,
    redis: Any = None,
    queue: Any = None,
    config: Optional[WahaConfig] = None,
    env: Optional[Mapping[str, str]] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Run checks and enqueue at most one alert per transition.

    This function *never* sends a notification message and never raises.  The
    returned dict is JSON-serializable for Celery/logs.  ``redis``, ``queue``,
    ``checks``, ``config`` and ``now`` are injectable for tests.
    """

    started = time.perf_counter()
    moment = _as_utc(now)
    source = os.environ if env is None else env
    cfg = config or WahaConfig.from_env(source)
    provider: NotificationProvider
    if config is not None:
        # Backwards-compatible path used by the WAHA tests/callers.
        provider = WahaNotificationProvider(config=cfg)
    else:
        provider = build_provider(source)
    provider_name = str(getattr(provider, "name", "") or "none")
    degraded: list[str] = []
    results: list[CheckResult] = []
    transition: Optional[Transition] = None
    job_id = ""
    acquired = False
    dedupe_key = ""
    redis_client = redis

    def finish(**kwargs: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": True,
            "enabled": bool(provider.enabled),
            "provider": provider_name,
            "skipped": False,
            "reason": "",
            "checks": [item.to_dict() for item in results],
            "transition": transition.to_dict() if transition else None,
            "job_id": job_id,
            "degraded": sorted(set(degraded)),
            "error": "",
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
        }
        payload.update(kwargs)
        return _json_safe(payload)

    if not provider.enabled:
        return finish(ok=True, enabled=False, skipped=True, reason="flag_off")

    try:
        problems = provider.validate()
        if problems:
            return finish(
                ok=False,
                skipped=True,
                reason="config_error",
                error="missing:" + ",".join(problems),
            )

        checks_map = checks if checks is not None else build_checks(source)
        if not isinstance(checks_map, Mapping):
            raise TypeError("checks must be a mapping of name -> callable")
        results = run_checks(checks_map)
        failing = [item.name for item in results if not item.ok]

        if redis_client is None:
            redis_client = get_redis(source)
        store = StateStore(redis_client, key=cfg.state_key, ttl=cfg.state_ttl)
        previous = store.load(moment)
        if store.degraded:
            degraded.append("state")

        current = AlertState(
            status="fail" if failing else "ok",
            failing=sorted(failing),
            updated_at=moment.isoformat(),
        )
        transition = compute_transition(previous, failing)

        if transition is None:
            store.save(current, moment)
            if store.degraded:
                degraded.append("state")
            return finish(reason="no_change")

        if transition.kind == "recovery":
            # Recovery is a state transition, not a recurring alert: never let a
            # stale failure/recovery dedupe key hide a "voltou" message.  Retries
            # of the same alert are still deduped by alert_id in process_alert.
            dedupe_key = ""
        else:
            dedupe_key = f"{DEDUPE_PREFIX}:{transition.kind}:{transition.signature}"
            acquired, dedupe_degraded = try_acquire(redis_client, dedupe_key, cfg.dedupe_ttl)
            if dedupe_degraded:
                degraded.append("dedupe")
            if not acquired:
                # Another worker already alerted in this window.  Advancing state
                # is safe: the aggregate condition has been reported.
                store.save(current, moment)
                if store.degraded:
                    degraded.append("state")
                return finish(reason="dedupe")

        text = render_alert(transition.kind, results, transition.failing, now=moment)
        alert_id = _alert_id(transition.kind, transition.signature, moment)
        job_payload = {
            "alert_id": alert_id,
            "kind": transition.kind,
            "signature": transition.signature,
            "failing": list(transition.failing),
            "checks": [item.to_dict() for item in results],
            "text": text,
            "created_at": moment.isoformat(),
            "provider": provider_name,
        }

        if queue is None:
            import registry

            queue = registry.get_queue_provider(source)
        job_id = str(queue.enqueue(TASK_SEND_WAHA_ALERT, job_payload, queue=OBSERVABILITY_QUEUE) or "")

        # State advances only after the job was durably enqueued.  If enqueue
        # fails, the next cycle retries the same transition.
        store.save(current, moment)
        if store.degraded:
            degraded.append("state")
        return finish(reason=transition.kind)
    except Exception as exc:  # noqa: BLE001 - contract: never propagate
        if acquired and dedupe_key:
            _, release_degraded = release_key(redis_client, dedupe_key)
            if release_degraded:
                degraded.append("dedupe_release")
        return finish(ok=False, reason="internal_error", error=_safe_error(exc))


# --------------------------------------------------------------------------- #
# worker: send one alert, idempotently
# --------------------------------------------------------------------------- #
def process_alert(
    payload: Optional[Mapping[str, Any]] = None,
    *,
    redis: Any = None,
    provider: Optional[NotificationProvider] = None,
    config: Optional[WahaConfig] = None,
    env: Optional[Mapping[str, str]] = None,
    send_fn: Optional[Callable[[str], Any]] = None,
    now: Optional[datetime] = None,
    sleep: Callable[[float], Any] = time.sleep,
) -> dict[str, Any]:
    """Deliver one queued alert exactly once through the selected provider.

    ``provider`` is injectable for tests; when omitted the factory picks
    ``telegram``/``waha``/``none`` from the environment.  The legacy ``config``
    argument forces the WAHA provider, preserving existing callers/tests.
    ``send_fn`` bypasses provider delivery (tests only) and receives the final
    text.  Failures release the idempotency key so the bounded Celery retry can
    try again.
    """

    source = os.environ if env is None else env
    cfg = config or WahaConfig.from_env(source)
    if provider is None:
        if config is not None:
            provider = WahaNotificationProvider(config=cfg, sleep=sleep)
        else:
            provider = build_provider(source, sleep=sleep)
    provider_name = str(getattr(provider, "name", "") or "none")

    if not provider.enabled:
        reason = "provider_none" if provider_name == "none" else "flag_off"
        return {
            "ok": True,
            "skipped": True,
            "reason": reason,
            "attempts": 0,
            "provider": provider_name,
        }

    data = payload or {}
    if not isinstance(data, Mapping):
        return {
            "ok": False,
            "skipped": False,
            "reason": "invalid_payload",
            "error": "payload_not_mapping",
            "provider": provider_name,
        }
    data = dict(data)

    problems = provider.validate()
    if problems:
        return {
            "ok": False,
            "skipped": False,
            "reason": "config_error",
            "error": "missing:" + ",".join(problems),
            "attempts": 0,
            "provider": provider_name,
        }

    try:
        moment = _as_utc(now)
        kind = str(data.get("kind") or "failure")
        checks = data.get("checks") if isinstance(data.get("checks"), list) else []
        failing = [str(x) for x in (data.get("failing") or [])]
        text = str(data.get("text") or "") or render_alert(kind, checks, failing, now=moment)
        text = redact(text)
        alert_id = str(data.get("alert_id") or _alert_id(kind, ",".join(sorted(failing)), moment))
        sent_key = f"{SENT_PREFIX}:{alert_id}"

        if redis is None:
            redis = get_redis(source)
        acquired, degraded = try_acquire(redis, sent_key, cfg.dedupe_ttl)
        if not acquired:
            return {
                "ok": True,
                "skipped": True,
                "reason": "duplicate",
                "alert_id": alert_id,
                "attempts": 0,
                "provider": provider_name,
                "degraded": ["dedupe"] if degraded else [],
            }

        try:
            if send_fn is not None:
                result = send_fn(text)
            else:
                result = provider.send_alert(
                    {
                        "text": text,
                        "kind": kind,
                        "failing": failing,
                        "checks": checks,
                    }
                )
        except Exception:  # noqa: BLE001 - release so a retry can resend
            release_key(redis, sent_key)
            raise
        normalized = _normalize_send_result(result)

        if normalized["skipped"]:
            # Nothing was delivered (e.g. provider flag turned off); release
            # the key so a later retry remains possible.
            release_key(redis, sent_key)
            return {
                "ok": True,
                "skipped": True,
                "reason": normalized.get("reason") or "skipped",
                "alert_id": alert_id,
                "attempts": normalized["attempts"],
                "provider": provider_name,
                "degraded": ["dedupe"] if degraded else [],
            }

        if not normalized["ok"]:
            release_key(redis, sent_key)
            return {
                "ok": False,
                "skipped": False,
                "reason": "send_failed",
                "alert_id": alert_id,
                "attempts": normalized["attempts"],
                "status_code": normalized.get("status_code"),
                "error": redact(normalized.get("error") or "send_failed")[:200],
                "provider": provider_name,
                "degraded": ["dedupe"] if degraded else [],
            }

        return {
            "ok": True,
            "skipped": False,
            "reason": "sent",
            "alert_id": alert_id,
            "attempts": normalized["attempts"],
            "status_code": normalized.get("status_code"),
            "message_id": normalized.get("message_id", ""),
            "provider": provider_name,
            "degraded": ["dedupe"] if degraded else [],
        }
    except Exception as exc:  # noqa: BLE001 - contract: never propagate
        return {
            "ok": False,
            "skipped": False,
            "reason": "internal_error",
            "error": _safe_error(exc),
            "provider": provider_name,
        }


def process_waha_alert(
    payload: Optional[Mapping[str, Any]] = None,
    *,
    redis: Any = None,
    provider: Optional[NotificationProvider] = None,
    config: Optional[WahaConfig] = None,
    env: Optional[Mapping[str, str]] = None,
    send_fn: Optional[Callable[[str], Any]] = None,
    now: Optional[datetime] = None,
    sleep: Callable[[float], Any] = time.sleep,
) -> dict[str, Any]:
    """Backwards-compatible alias for :func:`process_alert` (legacy task name)."""
    return process_alert(
        payload,
        redis=redis,
        provider=provider,
        config=config,
        env=env,
        send_fn=send_fn,
        now=now,
        sleep=sleep,
    )


def _normalize_send_result(result: Any) -> dict[str, Any]:
    if isinstance(result, Mapping):
        data = dict(result)
    elif hasattr(result, "to_dict"):
        try:
            raw = result.to_dict()
            data = dict(raw) if isinstance(raw, Mapping) else {"ok": bool(raw)}
        except Exception:  # noqa: BLE001
            data = {"ok": bool(getattr(result, "ok", False))}
    elif hasattr(result, "ok"):
        data = {
            "ok": bool(getattr(result, "ok")),
            "skipped": bool(getattr(result, "skipped", False)),
            "reason": str(getattr(result, "reason", "") or ""),
            "attempts": int(getattr(result, "attempts", 0) or 0),
            "status_code": getattr(result, "status_code", None),
            "error": str(getattr(result, "error", "") or ""),
            "message_id": str(getattr(result, "message_id", "") or ""),
        }
    else:
        data = {"ok": bool(result), "attempts": 0, "error": "" if result else "send_failed"}
    return {
        "ok": bool(data.get("ok")),
        "skipped": bool(data.get("skipped", False)),
        "reason": str(data.get("reason") or ""),
        "attempts": int(data.get("attempts") or 0),
        "status_code": data.get("status_code"),
        "error": str(data.get("error") or ""),
        "message_id": str(data.get("message_id") or ""),
    }


# --------------------------------------------------------------------------- #
# schedule helper (consumed by clocks.py when a provider is enabled)
# --------------------------------------------------------------------------- #
def observability_schedule(env: Optional[Mapping[str, str]] = None) -> Schedule:
    source = os.environ if env is None else env
    try:
        interval = float(source.get("OBSERVABILITY_INTERVAL_SECONDS") or DEFAULT_INTERVAL_SECONDS)
    except ValueError:
        interval = DEFAULT_INTERVAL_SECONDS
    enabled = notifications_enabled(source)
    disabled = (source.get("DISABLE_OBSERVABILITY") or "").strip().lower() in {"1", "true", "yes", "on"}
    return Schedule(
        name=SCHEDULE_NAME,
        task=TASK_OBSERVABILITY_CHECK,
        interval_seconds=max(30.0, interval),
        payload={},
        timezone=source.get("TZ") or source.get("BACKUP_TZ") or "UTC",
        enabled=enabled and not disabled,
        description="Every 5 min: check opencode/panel/backup/browser and enqueue provider alerts on transitions.",
        queue=OBSERVABILITY_QUEUE,
    )


# --------------------------------------------------------------------------- #
# webhook event classification (pure; used by api.py)
# --------------------------------------------------------------------------- #
def classify_webhook_event(payload: Any) -> tuple[str, dict[str, Any]]:
    """Classify a WAHA webhook body without side effects.

    Returns ``(kind, info)`` where kind is one of ``invalid``,
    ``ignored_event``, ``ignored_from_me``, ``ignored_not_group``,
    ``ignored_empty``, ``command`` or ``group_message``.
    """

    if not isinstance(payload, Mapping):
        return "invalid", {}
    body = payload.get("payload")
    if not isinstance(body, Mapping):
        return "invalid", {}
    event = str(payload.get("event") or "")
    if event not in {"message", "message.any"}:
        return "ignored_event", {"event": event}
    if body.get("fromMe") is True:
        return "ignored_from_me", {}
    chat = str(body.get("from") or body.get("chatId") or body.get("to") or "")
    if not chat.endswith("@g.us"):
        return "ignored_not_group", {"chat": chat}
    text = str(body.get("body") or "").strip()
    if not text:
        return "ignored_empty", {}
    if text.startswith("/"):
        return "command", {"command": text.split()[0].lower()}
    return "group_message", {"chat": chat, "text": text}


def event_id_for(payload: Mapping[str, Any], raw_body: bytes = b"") -> str:
    body = payload.get("payload") if isinstance(payload, Mapping) else None
    event_id = str((body or {}).get("id") or "") if isinstance(body, Mapping) else ""
    if event_id:
        return event_id[:128]
    return hashlib.sha256(raw_body or b"").hexdigest()[:24]
