"""Read-only browser health watchdog + action alert.

The watchdog answers one question: *is the existing remote browser usable right
now?*  It never launches, restarts, clears cookies or closes the browser.  The
CDP probe is a fixed ``GET /json/version`` with ``X-CDP-Token``; the optional
page probe reuses the already-running CDP context and opens **one** page, which
is closed again in a ``finally`` block.

Statuses
--------

``ok``          CDP answered and (when enabled) the LinkedIn page looks healthy.
``stale``       CDP timed out; the browser is reachable but not responding.
``down``        connection refused / non-2xx / CDP auth failure.
``login``       LinkedIn redirected to an auth wall.
``captcha``     a CAPTCHA / human-verification challenge is visible.
``checkpoint``  LinkedIn asked for a security checkpoint.
``unknown``     unexpected response or probe error.

The alert path is flagged by ``PERSONAL_OPS_BROWSER_HEALTH_ENABLED`` (default
**off**) and deduplicated by status signature + cooldown
(``PERSONAL_OPS_BROWSER_ALERT_COOLDOWN_SECONDS``, default 1800).  Only the
Celery wrapper in :mod:`celery_app` is allowed to call this module with the
real environment.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urlsplit

from core.redact import redact

#: Celery task name registered in ``celery_app.py``.
TASK_NAME = "personal.browser_health"
#: Stable result schema identifier.
TASK_SCHEMA = "personal/browser_health/v1"
#: Feature flag; OFF unless explicitly enabled.
FLAG_ENV = "PERSONAL_OPS_BROWSER_HEALTH_ENABLED"
#: Re-alert interval for an unchanged failure, in seconds.
COOLDOWN_ENV = "PERSONAL_OPS_BROWSER_ALERT_COOLDOWN_SECONDS"
#: Optional page probe (off by default: it opens a real page).
PAGE_PROBE_ENV = "PERSONAL_OPS_BROWSER_HEALTH_PAGE_PROBE"
#: HTTP timeout for the CDP probe.
TIMEOUT_ENV = "PERSONAL_OPS_BROWSER_HEALTH_TIMEOUT"
#: Short Playwright attach timeout used by the page probe (default 8s).
ATTACH_TIMEOUT_ENV = "PERSONAL_OPS_BROWSER_HEALTH_ATTACH_TIMEOUT_MS"
#: Attach attempts for the read-only probe (default 1: keep the watchdog cheap).
ATTACH_ATTEMPTS_ENV = "PERSONAL_OPS_BROWSER_HEALTH_ATTACH_ATTEMPTS"
#: Read-only ``/json/list`` target-pressure check (default on: cheap HTTP GET).
TARGET_PROBE_ENV = "PERSONAL_OPS_BROWSER_HEALTH_TARGET_PROBE"
#: Page-count threshold that flags ``stale:target_pressure`` (default 12).
TARGET_LIMIT_ENV = "PERSONAL_OPS_BROWSER_HEALTH_TARGET_LIMIT"
#: Duplicate URL threshold that flags pressure; >N copies triggers (default 2).
TARGET_DUPLICATE_ENV = "PERSONAL_OPS_BROWSER_HEALTH_TARGET_DUPLICATE_LIMIT"
#: LinkedIn page used by the optional page probe.
PROBE_URL_ENV = "PERSONAL_OPS_BROWSER_HEALTH_PROBE_URL"
#: Beat interval override; the default is five minutes.
INTERVAL_ENV = "PERSONAL_OPS_BROWSER_HEALTH_INTERVAL_SECONDS"

QUEUE = "observability"
SCHEDULE_NAME = "personal-browser-health-5min"
DEFAULT_INTERVAL_SECONDS = 300.0
DEFAULT_COOLDOWN_SECONDS = 1800
DEFAULT_TIMEOUT_SECONDS = 3.0
DEFAULT_CDP_URL = "http://browser:9223"
DEFAULT_PROBE_URL = "https://www.linkedin.com/feed/"

STATE_KEY = "personal:browser_health:state"
STATE_TTL_SECONDS = 7 * 24 * 60 * 60

STATUS_OK = "ok"
STATUS_STALE = "stale"
STATUS_DOWN = "down"
STATUS_LOGIN = "login"
STATUS_CAPTCHA = "captcha"
STATUS_CHECKPOINT = "checkpoint"
STATUS_UNKNOWN = "unknown"

STATUSES = frozenset(
    {
        STATUS_OK,
        STATUS_STALE,
        STATUS_DOWN,
        STATUS_LOGIN,
        STATUS_CAPTCHA,
        STATUS_CHECKPOINT,
        STATUS_UNKNOWN,
    }
)

_TRUTHY = frozenset({"1", "true", "yes", "on", "y", "t"})
_SAFE_RE = re.compile(r"[^a-z0-9_.:-]+")
_MAX_REASON = 120


# --------------------------------------------------------------------------- #
# env helpers
# --------------------------------------------------------------------------- #
def _env_value(env: Mapping[str, str], name: str) -> Optional[str]:
    value = env.get(name)
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


def _env_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = _env_value(env, name)
    if raw is None:
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _env_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = _env_value(env, name)
    if raw is None:
        return default
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return default


def _truthy(value: Optional[str]) -> bool:
    if value is None:
        return False
    return str(value).strip().lower() in _TRUTHY


def _env_bool(
    env: Mapping[str, str], name: str, default: bool
) -> bool:
    raw = _env_value(env, name)
    if raw is None:
        return default
    return _truthy(raw)


def browser_health_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """True only when ``PERSONAL_OPS_BROWSER_HEALTH_ENABLED`` is truthy."""

    source = os.environ if env is None else env
    return _truthy(source.get(FLAG_ENV))


def cooldown_seconds(env: Optional[Mapping[str, str]] = None) -> float:
    """Seconds before an unchanged failure is repeated (default 1800)."""

    source = os.environ if env is None else env
    return max(0.0, _env_float(source, COOLDOWN_ENV, DEFAULT_COOLDOWN_SECONDS))


def interval_seconds(env: Optional[Mapping[str, str]] = None) -> float:
    """Beat interval for the watchdog (default 300s)."""

    source = os.environ if env is None else env
    return max(30.0, _env_float(source, INTERVAL_ENV, DEFAULT_INTERVAL_SECONDS))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Optional[datetime]) -> datetime:
    if value is None:
        return _utcnow()
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_dt(value: object) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return _as_utc(parsed)


# --------------------------------------------------------------------------- #
# config
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class BrowserHealthConfig:
    """Runtime configuration, normally built with :meth:`from_env`."""

    cdp_url: str = DEFAULT_CDP_URL
    cdp_token: str = ""
    timeout: float = DEFAULT_TIMEOUT_SECONDS
    page_probe: bool = False
    probe_url: str = DEFAULT_PROBE_URL
    navigation_timeout_ms: int = 15_000
    selector_timeout_ms: int = 8_000
    #: Short Playwright attach timeout; the real browser attaches in ~5s when
    #: healthy and never responds when a page is stuck.
    attach_timeout_ms: int = 8_000
    #: One attempt keeps the 5-minute watchdog cheap.
    attach_attempts: int = 1
    #: Cheap, read-only ``/json/list`` target-pressure check (default on).
    target_probe: bool = True
    #: More pages than this → ``stale:target_pressure``.
    target_limit: int = 12
    #: More than this many copies of one URL → ``stale:target_pressure``.
    target_duplicate_limit: int = 2

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "BrowserHealthConfig":
        source: Mapping[str, str] = os.environ if env is None else env
        cdp_url = (
            _env_value(source, "BROWSER_CDP_URL") or DEFAULT_CDP_URL
        ).rstrip("/")
        token = _env_value(source, "BROWSER_CDP_TOKEN") or _env_value(
            source, "CDP_TOKEN"
        ) or ""
        return cls(
            cdp_url=cdp_url,
            cdp_token=token,
            timeout=max(0.2, _env_float(source, TIMEOUT_ENV, DEFAULT_TIMEOUT_SECONDS)),
            page_probe=_truthy(source.get(PAGE_PROBE_ENV)),
            probe_url=_env_value(source, PROBE_URL_ENV) or DEFAULT_PROBE_URL,
            navigation_timeout_ms=max(
                1_000, _env_int(source, "BROWSER_NAVIGATION_TIMEOUT_MS", 15_000)
            ),
            selector_timeout_ms=max(
                500, _env_int(source, "BROWSER_SELECTOR_TIMEOUT_MS", 8_000)
            ),
            attach_timeout_ms=max(
                1_000,
                _env_int(
                    source,
                    ATTACH_TIMEOUT_ENV,
                    _env_int(source, "BROWSER_CONNECT_TIMEOUT_MS", 8_000),
                ),
            ),
            attach_attempts=max(
                1, _env_int(source, ATTACH_ATTEMPTS_ENV, 1)
            ),
            target_probe=_env_bool(source, TARGET_PROBE_ENV, True),
            target_limit=max(1, _env_int(source, TARGET_LIMIT_ENV, 12)),
            target_duplicate_limit=max(
                1, _env_int(source, TARGET_DUPLICATE_ENV, 2)
            ),
        )


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
def _safe_reason(value: object) -> str:
    text = " ".join(str(value or "").split())
    text = re.sub(r"(?i)\b(?:https?://|www\.)\S+", " ", redact(text))
    text = _SAFE_RE.sub("_", text.lower()).strip("_")
    return text[:_MAX_REASON] or STATUS_UNKNOWN


def signature(status: str, reason: str = "") -> str:
    """Stable, safe signature used for dedupe/transition decisions."""

    return _safe_reason(f"{status}:{reason}")


def _attach_failure(exc: BaseException) -> tuple[str, str]:
    """Classify a Playwright attach/renderer failure.

    The CDP endpoint already answered, so an attach failure is *stale* (the
    browser is up but unusable), never ``unknown``.  Only the typed exception
    reason/type is inspected, never its message, so URLs/tokens cannot leak.
    """

    reason = str(getattr(exc, "reason", "") or "")
    name = type(exc).__name__.lower()
    cause_type = str(getattr(exc, "cause_type", "") or "").lower()
    if reason == "renderer_unavailable":
        return STATUS_STALE, "renderer_unavailable"
    if reason == "attach_timeout":
        return STATUS_STALE, "cdp_attach_timeout"
    if reason == "connect_error":
        return STATUS_STALE, "cdp_attach_error"
    if "timeout" in name or "timeout" in cause_type:
        return STATUS_STALE, "cdp_attach_timeout"
    if "renderer" in name or "renderer" in reason:
        return STATUS_STALE, "renderer_unavailable"
    return STATUS_STALE, "cdp_attach_error"


def _classify_exception(exc: BaseException) -> tuple[str, str]:
    name = type(exc).__name__
    lowered = name.lower()
    reason = str(getattr(exc, "reason", "") or "")
    cause_type = str(getattr(exc, "cause_type", "") or "").lower()
    if reason in {"attach_timeout", "connect_error", "renderer_unavailable"}:
        return _attach_failure(exc)
    if "timeout" in lowered or "timeout" in cause_type:
        return STATUS_STALE, "timeout"
    if "browserrunnererror" in lowered or "browserattacherror" in lowered:
        # Endpoint was reachable; an opaque Playwright failure means attach.
        return _attach_failure(exc)
    if "connect" in lowered or "connection" in lowered:
        return STATUS_DOWN, "connect_error"
    return STATUS_UNKNOWN, f"probe_error:{name}"


def _is_linkedin_url(url: object) -> bool:
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return parts.scheme in {"http", "https"} and (
        host == "linkedin.com" or host.endswith(".linkedin.com")
    )


def _selector_count(page: Any, selector: str) -> int:
    if page is None:
        return 0
    try:
        return int(page.locator(selector).count())
    except Exception:  # noqa: BLE001 - a fake/old locator is simply absent
        return 0


# --------------------------------------------------------------------------- #
# CDP probe
# --------------------------------------------------------------------------- #
def probe_cdp(
    config: Optional[BrowserHealthConfig] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    client_factory: Optional[Callable[[], Any]] = None,
) -> dict[str, Any]:
    """Probe ``GET {cdp_url}/json/version`` with the CDP token.

    Returns ``{"status", "reason", "http_status"}``.  Any failure is classified
    as ``stale`` (timeout), ``down`` (unreachable/non-2xx) or ``unknown``; the
    exception *message* is never returned so a token/URL cannot leak.
    """

    config = config or BrowserHealthConfig.from_env(env)
    url = f"{config.cdp_url.rstrip('/')}/json/version"
    headers: dict[str, str] = {"Accept": "application/json"}
    if config.cdp_token:
        headers["X-CDP-Token"] = config.cdp_token

    client = None
    owned = False
    http_status: Optional[int] = None
    try:
        if client_factory is None:
            import httpx

            client = httpx.Client(
                timeout=httpx.Timeout(config.timeout, connect=min(1.0, config.timeout)),
                follow_redirects=False,
            )
            owned = True
        else:
            client = client_factory()

        response = client.get(url, headers=headers, timeout=config.timeout)
        http_status = int(getattr(response, "status_code", 0) or 0)
        if not 200 <= http_status < 300:
            return {
                "status": STATUS_DOWN,
                "reason": f"http_{http_status}",
                "http_status": http_status,
            }
        try:
            body = response.json()
        except Exception:  # noqa: BLE001
            return {
                "status": STATUS_UNKNOWN,
                "reason": "invalid_json",
                "http_status": http_status,
            }
        if not isinstance(body, Mapping) or not body:
            return {
                "status": STATUS_UNKNOWN,
                "reason": "empty_version",
                "http_status": http_status,
            }
        return {"status": STATUS_OK, "reason": "cdp_ok", "http_status": http_status}
    except Exception as exc:  # noqa: BLE001
        status, reason = _classify_exception(exc)
        return {"status": status, "reason": reason, "http_status": http_status}
    finally:
        if owned and client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------------------- #
# target pressure (/json/list) — read-only, never closes anything
# --------------------------------------------------------------------------- #
def _http_json(
    config: BrowserHealthConfig,
    path: str,
    *,
    client_factory: Optional[Callable[[], Any]] = None,
) -> tuple[Optional[Any], Optional[int], Optional[BaseException], Any, bool]:
    """GET ``{cdp_url}{path}`` and return ``(body, status, error, client, owned)``.

    The caller owns closing ``client`` when ``owned`` is True.
    """

    url = f"{config.cdp_url.rstrip('/')}{path}"
    headers: dict[str, str] = {"Accept": "application/json"}
    if config.cdp_token:
        headers["X-CDP-Token"] = config.cdp_token
    client = None
    owned = False
    http_status: Optional[int] = None
    try:
        if client_factory is None:
            import httpx

            client = httpx.Client(
                timeout=httpx.Timeout(config.timeout, connect=min(1.0, config.timeout)),
                follow_redirects=False,
            )
            owned = True
        else:
            client = client_factory()
        response = client.get(url, headers=headers, timeout=config.timeout)
        http_status = int(getattr(response, "status_code", 0) or 0)
        if not 200 <= http_status < 300:
            return None, http_status, None, client, owned
        try:
            return response.json(), http_status, None, client, owned
        except Exception as exc:  # noqa: BLE001
            return None, http_status, exc, client, owned
    except Exception as exc:  # noqa: BLE001
        return None, http_status, exc, client, owned


def _close_if_owned(client: Any, owned: bool) -> None:
    if owned and client is not None:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass


def _canonical_target_path(target: Mapping[str, Any]) -> str:
    """Path-only key for duplicate detection (never returned/logged)."""

    raw = str(target.get("url") or "")
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    return parts.path.rstrip("/")


def probe_targets(
    config: Optional[BrowserHealthConfig] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    client_factory: Optional[Callable[[], Any]] = None,
) -> dict[str, Any]:
    """Read ``/json/list`` and flag page/target pressure.

    Only counts are returned; URLs/titles from the target list are never
    surfaced.  This probe never opens, navigates or closes a page.
    """

    config = config or BrowserHealthConfig.from_env(env)
    body, http_status, error, client, owned = _http_json(
        config, "/json/list", client_factory=client_factory
    )
    try:
        if error is not None:
            status, reason = _classify_exception(error)
            return {"status": status, "reason": reason, "http_status": http_status}
        if http_status is not None and not 200 <= http_status < 300:
            return {
                "status": STATUS_DOWN,
                "reason": f"http_{http_status}",
                "http_status": http_status,
            }
        if not isinstance(body, list):
            return {
                "status": STATUS_UNKNOWN,
                "reason": "invalid_targets",
                "http_status": http_status,
            }
        pages = [
            target
            for target in body
            if isinstance(target, Mapping)
            and str(target.get("type") or "") == "page"
        ]
        page_count = len(pages)
        counts: dict[str, int] = {}
        for target in pages:
            path = _canonical_target_path(target)
            if not path:
                continue
            counts[path] = counts.get(path, 0) + 1
        duplicate_peak = max(counts.values(), default=0)
        pressure = (
            page_count > config.target_limit
            or duplicate_peak > config.target_duplicate_limit
        )
        return {
            "status": STATUS_STALE if pressure else STATUS_OK,
            "reason": "target_pressure" if pressure else "targets_ok",
            "http_status": http_status,
            "page_count": page_count,
            "target_count": len(body),
            "duplicate_peak": duplicate_peak,
        }
    finally:
        _close_if_owned(client, owned)


# --------------------------------------------------------------------------- #
# Playwright attach probe (no page creation, no navigation)
# --------------------------------------------------------------------------- #
def probe_attach(
    config: Optional[BrowserHealthConfig] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    session: Any = None,
    session_factory: Optional[Callable[[], Any]] = None,
) -> dict[str, Any]:
    """Attach Playwright to the existing CDP browser without touching pages.

    This never calls ``new_page``/``new_context``/``clear_cookies`` and never
    closes the browser.  A renderer crash while attaching is reported as
    ``stale`` with a safe reason (``cdp_attach_timeout`` /
    ``cdp_attach_error`` / ``renderer_unavailable``), never ``unknown``.
    """

    config = config or BrowserHealthConfig.from_env(env)
    owned = session is None
    try:
        from browser_runner import (  # noqa: F401 - lazy, keeps module importable
            BrowserRunnerConfig,
            CdpBrowserSession,
        )
    except Exception:  # noqa: BLE001
        return {"status": STATUS_UNKNOWN, "reason": "browser_runner_unavailable"}

    try:
        if session is None:
            if session_factory is not None:
                session = session_factory()
            else:
                session = CdpBrowserSession(
                    BrowserRunnerConfig(
                        cdp_url=config.cdp_url.rstrip("/"),
                        cdp_token=config.cdp_token,
                        connect_timeout_ms=config.attach_timeout_ms,
                        connect_attempts=config.attach_attempts,
                    )
                )
        browser = session.browser
        contexts = list(getattr(browser, "contexts", []) or [])
        if not contexts:
            return {"status": STATUS_STALE, "reason": "no_context"}
        return {"status": STATUS_OK, "reason": "attach_ok"}
    except Exception as exc:  # noqa: BLE001
        status, reason = _attach_failure(exc)
        return {"status": status, "reason": reason}
    finally:
        if owned and session is not None:
            try:
                session.disconnect()
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------------------- #
# optional page probe (existing page only; never creates/navigates)
# --------------------------------------------------------------------------- #
def _session_pages(session: Any) -> list[Any]:
    """Return the pages of a session's context without creating anything."""

    context = getattr(session, "context", None)
    if callable(context):
        try:
            context = context()
        except Exception:  # noqa: BLE001
            return []
    if context is None:
        return []
    pages = getattr(context, "pages", None)
    if callable(pages):
        try:
            pages = pages()
        except Exception:  # noqa: BLE001
            return []
    try:
        return list(pages or [])
    except Exception:  # noqa: BLE001
        return []


def _inspect_page_wall_url(url: str) -> Optional[str]:
    from browser_runner import detect_needs_human  # lazy import

    return detect_needs_human(url, "")


def _inspect_page_wall(page: Any) -> Optional[str]:
    from browser_runner import (  # lazy, imported by probe_page already
        CAPTCHA_SELECTOR,
        CHECKPOINT_SELECTOR,
        LOGIN_SELECTOR,
        detect_needs_human,
    )

    return detect_needs_human(
        str(getattr(page, "url", "") or ""),
        "",
        has_captcha=_selector_count(page, CAPTCHA_SELECTOR) > 0,
        has_checkpoint=_selector_count(page, CHECKPOINT_SELECTOR) > 0,
        has_login=_selector_count(page, LOGIN_SELECTOR) > 0,
    )


def probe_page(
    *,
    page: Any = None,
    session: Any = None,
    config: Optional[BrowserHealthConfig] = None,
    env: Optional[Mapping[str, str]] = None,
    session_factory: Optional[Callable[[], Any]] = None,
) -> dict[str, Any]:
    """Inspect an **existing** page for login/challenge walls.

    This probe never calls ``new_page`` and never navigates: creating a
    renderer is broken on the current browser (``Target crashed``), so opening
    a page would make the watchdog itself fail.  It attaches, inspects existing
    tabs in place and reports ``stale:renderer_unavailable`` when no page is
    available.  The injected ``session``/``page`` are never closed or
    disconnected; ``browser.close``, ``new_context`` and ``clear_cookies`` are
    never called.
    """

    config = config or BrowserHealthConfig.from_env(env)
    owned_session = False
    current_page = page
    current_session = session

    # Import lazily: importing this module must work without Playwright and
    # without a browser.
    try:
        from browser_runner import (
            BrowserRunnerConfig,
            CdpBrowserSession,
        )
    except Exception:  # noqa: BLE001 - keep the watchdog importable in isolation
        return {"status": STATUS_UNKNOWN, "reason": "browser_runner_unavailable"}

    try:
        if current_page is not None:
            # An injected page belongs to the caller; inspect it in place.
            reason = _inspect_page_wall(current_page)
            if reason:
                return {"status": reason, "reason": reason}
            url = str(getattr(current_page, "url", "") or "")
            if not _is_linkedin_url(url):
                return {"status": STATUS_UNKNOWN, "reason": "unexpected_url"}
            return {"status": STATUS_OK, "reason": "linkedin_ok"}

        if current_session is None:
            if session_factory is not None:
                current_session = session_factory()
            else:
                current_session = CdpBrowserSession(
                    BrowserRunnerConfig(
                        cdp_url=config.cdp_url.rstrip("/"),
                        cdp_token=config.cdp_token,
                        connect_timeout_ms=config.attach_timeout_ms,
                        connect_attempts=config.attach_attempts,
                        navigation_timeout_ms=config.navigation_timeout_ms,
                        selector_timeout_ms=config.selector_timeout_ms,
                    )
                )
            owned_session = True

        # Attach explicitly; a failure here must be stale, never unknown.
        try:
            current_session.browser
        except Exception as exc:  # noqa: BLE001
            status, reason = _attach_failure(exc)
            return {"status": status, "reason": reason}

        pages = _session_pages(current_session)
        if not pages:
            return {"status": STATUS_STALE, "reason": "renderer_unavailable"}

        linkedin_seen = False
        for candidate in pages:
            url = str(getattr(candidate, "url", "") or "")
            # URL-only checks never touch the DOM (safe for Telegram tabs).
            url_reason = _inspect_page_wall_url(url)
            if url_reason:
                return {"status": url_reason, "reason": url_reason}
            if _is_linkedin_url(url):
                linkedin_seen = True
                # Only LinkedIn tabs are inspected for CAPTCHA/checkpoint UI;
                # other tabs (Telegram, etc.) must not be touched.
                reason = _inspect_page_wall(candidate)
                if reason:
                    return {"status": reason, "reason": reason}
        if linkedin_seen:
            return {"status": STATUS_OK, "reason": "linkedin_ok"}
        # Browser responds and has pages, but none is a LinkedIn tab; the
        # watchdog cannot judge the LinkedIn session without navigating.
        return {"status": STATUS_OK, "reason": "existing_page_ok"}
    except Exception as exc:  # noqa: BLE001
        status, reason = _classify_exception(exc)
        return {"status": status, "reason": reason}
    finally:
        if owned_session and current_session is not None:
            try:
                current_session.disconnect()
            except Exception:  # noqa: BLE001
                pass


def check_browser_health(
    config: Optional[BrowserHealthConfig] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    client_factory: Optional[Callable[[], Any]] = None,
    page_probe: Optional[Callable[[], Any]] = None,
) -> dict[str, Any]:
    """Run the CDP probe, the cheap target check and the optional page probe."""

    config = config or BrowserHealthConfig.from_env(env)
    result = probe_cdp(config, env=env, client_factory=client_factory)
    if result["status"] != STATUS_OK:
        return result

    # Target pressure is read-only and never opens a page.  It overrides an
    # otherwise-OK endpoint so the operator is asked to clean up duplicate tabs.
    if config.target_probe:
        targets = probe_targets(config, env=env, client_factory=client_factory)
        if targets.get("reason") == "target_pressure":
            return targets

    if not config.page_probe:
        return result

    probe = None
    try:
        if page_probe is not None:
            probe = page_probe()
        else:
            probe = probe_page(config=config, env=env)
    except Exception as exc:  # noqa: BLE001 - page probe is best-effort
        status, reason = _classify_exception(exc)
        return {"status": status, "reason": reason}

    if not isinstance(probe, Mapping):
        return {"status": STATUS_UNKNOWN, "reason": "invalid_page_probe"}
    status = str(probe.get("status") or STATUS_UNKNOWN)
    if status not in STATUSES:
        status = STATUS_UNKNOWN
    reason = _safe_reason(probe.get("reason") or status)
    return {"status": status, "reason": reason}


# --------------------------------------------------------------------------- #
# alert rendering
# --------------------------------------------------------------------------- #
_INSTRUCTIONS = {
    STATUS_DOWN: "Verifique se o navegador remoto está ligado/acessível.",
    STATUS_STALE: "O navegador não respondeu a tempo; verifique-o.",
    STATUS_LOGIN: "Faça login no LinkedIn no navegador remoto.",
    STATUS_CAPTCHA: "Resolva o CAPTCHA no navegador remoto.",
    STATUS_CHECKPOINT: "Conclua a verificação de segurança (checkpoint) no navegador remoto.",
    STATUS_UNKNOWN: "Verifique o navegador remoto.",
}
_DEFAULT_INSTRUCTION = "Verifique o navegador remoto."


def render_health_alert(status: str, reason: str = "") -> str:
    """Render the Telegram-ready ``[ACTION]`` message for one health problem."""

    safe_status = status if status in STATUSES else STATUS_UNKNOWN
    safe_reason = _safe_reason(reason or safe_status)
    instruction = _INSTRUCTIONS.get(safe_status, _DEFAULT_INSTRUCTION)
    return (
        f"[ACTION] 🧩 Navegador precisa de atenção\n"
        f"Status: {safe_status}\n"
        f"Motivo: {safe_reason}\n"
        f"{instruction} Responda `feito` quando concluir."
    )


# --------------------------------------------------------------------------- #
# state (transition + cooldown dedupe)
# --------------------------------------------------------------------------- #
@dataclass
class HealthState:
    status: str = STATUS_UNKNOWN
    signature: str = ""
    alerted_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "HealthState":
        status = str(data.get("status") or STATUS_UNKNOWN)
        if status not in STATUSES:
            status = STATUS_UNKNOWN
        return cls(
            status=status,
            signature=str(data.get("signature") or ""),
            alerted_at=str(data.get("alerted_at") or ""),
        )


class HealthStateStore:
    """Redis-backed health state with an in-process fallback."""

    def __init__(
        self,
        redis: Any = None,
        *,
        key: str = STATE_KEY,
        ttl: int = STATE_TTL_SECONDS,
    ) -> None:
        self.redis = redis
        self.key = key
        self.ttl = max(1, int(ttl))
        self.degraded = False
        self._fallback: Optional[HealthState] = None

    def load(self, now: Optional[datetime] = None) -> Optional[HealthState]:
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
            return HealthState.from_dict(data)
        except Exception:  # noqa: BLE001
            return self._fallback

    def save(self, state: HealthState, now: Optional[datetime] = None) -> None:
        _ = _as_utc(now)
        self._fallback = state
        if self.redis is None:
            return
        try:
            self.redis.set(
                self.key,
                json.dumps(state.to_dict(), ensure_ascii=False),
                ex=self.ttl,
            )
            self.degraded = False
        except Exception:  # noqa: BLE001
            self.degraded = True


def should_notify(
    previous: Optional[HealthState],
    status: str,
    current_signature: str,
    *,
    now: Optional[datetime] = None,
    cooldown: float = DEFAULT_COOLDOWN_SECONDS,
) -> bool:
    """True on a transition, or after the cooldown for the same failure.

    Healthy runs and the first healthy run are silent.  An unchanged failure is
    repeated only when ``cooldown`` seconds elapsed since the last alert.
    """

    if status == STATUS_OK:
        return False
    if previous is None:
        return True
    if previous.status == STATUS_OK:
        return True
    if previous.signature != current_signature:
        return True
    last = _parse_dt(previous.alerted_at)
    if last is None:
        return True
    moment = _as_utc(now)
    return (moment - last).total_seconds() >= max(0.0, cooldown)


# --------------------------------------------------------------------------- #
# notifier
# --------------------------------------------------------------------------- #
def _deliver(notifier: Any, text: str) -> tuple[bool, bool, str]:
    """Deliver ``text``; return ``(ok, skipped, reason)`` and never raise."""

    if notifier is None:
        return False, True, "notifier_unavailable"
    if getattr(notifier, "enabled", None) is False:
        return False, True, "provider_disabled"
    try:
        outcome = notifier(text) if callable(notifier) else notifier.send_alert(text)
    except Exception as exc:  # noqa: BLE001 - one failed alert must not break the task
        return False, False, _safe_reason(f"send_error:{type(exc).__name__}")

    if outcome is None:
        return True, False, "sent"
    if isinstance(outcome, Mapping):
        ok = bool(outcome.get("ok", False))
        skipped = bool(outcome.get("skipped", False))
        reason = str(outcome.get("reason") or ("sent" if ok else "send_failed"))
        return ok, skipped, _safe_reason(reason)
    ok = bool(getattr(outcome, "ok", False))
    skipped = bool(getattr(outcome, "skipped", False))
    reason = str(getattr(outcome, "reason", "") or ("sent" if ok else "send_failed"))
    return ok, skipped, _safe_reason(reason)


def _default_notifier(env: Mapping[str, str]) -> Any:
    try:
        from notifications import build_provider

        return build_provider(env)
    except Exception:  # noqa: BLE001 - a missing provider must not break the task
        return None


def _get_redis(env: Mapping[str, str]) -> Any:
    try:
        import observability

        return observability.get_redis(env)
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------- #
# orchestration
# --------------------------------------------------------------------------- #
def _base_result() -> dict[str, Any]:
    return {
        "ok": True,
        "task": TASK_NAME,
        "schema": TASK_SCHEMA,
        "status": STATUS_UNKNOWN,
        "signature": "",
        "notified": False,
        "skipped": False,
        "reason": "",
        "provider": "none",
        "alert": "",
        "degraded": False,
    }


def run_browser_health(
    payload: object = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    config: Optional[BrowserHealthConfig] = None,
    client_factory: Optional[Callable[[], Any]] = None,
    page_probe: Optional[Callable[[], Any]] = None,
    notifier: Any = None,
    store: Optional[HealthStateStore] = None,
    redis: Any = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Flag-gated health check + transition/cooldown action alert.

    With the flag OFF nothing is probed, no provider is built and no state is
    read.  ``payload`` is accepted for Celery parity and intentionally unused:
    the CDP URL is fixed by configuration, never supplied by the broker.
    """

    _ = payload
    source = os.environ if env is None else env
    result = _base_result()

    if not browser_health_enabled(source):
        result.update(
            {
                "ok": False,
                "skipped": True,
                "reason": "browser_health_disabled",
            }
        )
        return result

    moment = _as_utc(now)
    config = config or BrowserHealthConfig.from_env(source)
    health = check_browser_health(
        config, env=source, client_factory=client_factory, page_probe=page_probe
    )
    status = str(health.get("status") or STATUS_UNKNOWN)
    if status not in STATUSES:
        status = STATUS_UNKNOWN
    reason = _safe_reason(health.get("reason") or status)
    current_signature = signature(status, reason)
    result.update({"status": status, "signature": current_signature})

    if store is None:
        if redis is None:
            redis = _get_redis(source)
        store = HealthStateStore(redis)

    previous = store.load(moment)
    cooldown = cooldown_seconds(source)
    notify = should_notify(
        previous,
        status,
        current_signature,
        now=moment,
        cooldown=cooldown,
    )

    notified = False
    skipped = False
    notify_reason = ""
    alert_text = ""

    if notify:
        alert_text = render_health_alert(status, reason)
        result["alert"] = alert_text
        active_notifier = notifier if notifier is not None else _default_notifier(source)
        result["provider"] = str(getattr(active_notifier, "name", "") or "none")
        ok, skipped, notify_reason = _deliver(active_notifier, alert_text)
        notified = bool(ok and not skipped)
        result["notified"] = notified
        if not notified:
            result["reason"] = notify_reason
    else:
        result["reason"] = "no_change" if status != STATUS_OK else "ok"

    # Persist the current condition.  ``alerted_at`` only advances when a
    # message was actually delivered, so a failed/skipped send retries next run.
    if status == STATUS_OK:
        new_state = HealthState(status=status, signature=current_signature, alerted_at="")
    else:
        previous_alerted = previous.alerted_at if previous is not None else ""
        if previous is not None and previous.status == STATUS_OK:
            previous_alerted = ""
        new_state = HealthState(
            status=status,
            signature=current_signature,
            alerted_at=moment.isoformat() if notified else previous_alerted,
        )
    store.save(new_state, moment)
    if getattr(store, "degraded", False):
        result["degraded"] = True

    result["ok"] = status == STATUS_OK or notified or skipped or not notify
    if status != STATUS_OK and notify and not notified and not skipped:
        result["ok"] = False
    return result


# --------------------------------------------------------------------------- #
# schedule helper (consumed by clocks.py when the flag is on)
# --------------------------------------------------------------------------- #
def browser_health_schedule(env: Optional[Mapping[str, str]] = None) -> Optional[Any]:
    """Return the additive 5-minute beat schedule, or ``None`` when disabled."""

    source = os.environ if env is None else env
    if not browser_health_enabled(source):
        return None
    from core.models import Schedule

    return Schedule(
        name=SCHEDULE_NAME,
        task=TASK_NAME,
        interval_seconds=interval_seconds(source),
        payload={},
        timezone=source.get("TZ") or source.get("BACKUP_TZ") or "UTC",
        enabled=True,
        description=(
            "Every 5 min: read-only browser CDP health check; enqueue an "
            "[ACTION] alert on transitions/cooldown."
        ),
        queue=QUEUE,
    )


__all__ = [
    "TASK_NAME",
    "TASK_SCHEMA",
    "FLAG_ENV",
    "COOLDOWN_ENV",
    "PAGE_PROBE_ENV",
    "ATTACH_TIMEOUT_ENV",
    "ATTACH_ATTEMPTS_ENV",
    "TARGET_PROBE_ENV",
    "TARGET_LIMIT_ENV",
    "TARGET_DUPLICATE_ENV",
    "QUEUE",
    "SCHEDULE_NAME",
    "DEFAULT_INTERVAL_SECONDS",
    "DEFAULT_COOLDOWN_SECONDS",
    "STATUS_OK",
    "STATUS_STALE",
    "STATUS_DOWN",
    "STATUS_LOGIN",
    "STATUS_CAPTCHA",
    "STATUS_CHECKPOINT",
    "STATUS_UNKNOWN",
    "STATUSES",
    "BrowserHealthConfig",
    "HealthState",
    "HealthStateStore",
    "browser_health_enabled",
    "cooldown_seconds",
    "interval_seconds",
    "signature",
    "probe_cdp",
    "probe_targets",
    "probe_attach",
    "probe_page",
    "check_browser_health",
    "render_health_alert",
    "should_notify",
    "run_browser_health",
    "browser_health_schedule",
]
