"""Read-only personal monitor task body (framework-agnostic).

This module is the only bridge between Celery and
:mod:`personal_monitor`.  It is deliberately boring:

* :func:`run_monitor` is a pure function over an injected
  :class:`personal_monitor.ProviderRegistry`; it never performs network or
  browser **writes**, never calls provider healthchecks and never instantiates
  a provider that is not enabled.
* :func:`monitor_enabled` reads the ``PERSONAL_OPS_MONITOR_ENABLED`` flag
  (default **off**).
* :func:`run_monitor_from_payload` validates an untrusted Celery payload,
  resolves the budget and calls :func:`run_monitor`.

With no registered providers the whole thing is a no-op that returns an empty
summary.  Summaries contain only normalized, secret-free job metadata; error
text is passed through :func:`core.redact.redact` before it is returned.

Nothing here imports ``celery``, ``fastapi``, ``httpx`` or performs I/O.
"""

from __future__ import annotations

import os
from dataclasses import replace
from typing import Any, Mapping, Optional

from core.redact import redact

import personal_monitor as pm
import personal_notify
import personal_providers

__all__ = [
    "FLAG_ENV",
    "TASK_SCHEMA",
    "TASK_NAME",
    "DEFAULT_MAX_ITEMS",
    "monitor_enabled",
    "clean_payload",
    "run_monitor",
    "run_monitor_from_payload",
]

#: Celery task name registered in ``celery_app.py``.
TASK_NAME = "personal.monitor_run"
#: Summary schema identifier (stable, versioned).
TASK_SCHEMA = "personal/monitor/v1"
#: Feature flag; OFF unless explicitly enabled.
FLAG_ENV = "PERSONAL_OPS_MONITOR_ENABLED"
#: Hard cap on summary items per run, independent of provider page sizes.
DEFAULT_MAX_ITEMS = 100
#: Longest accepted profile / text field.
_MAX_PROFILE = 64
_MAX_TEXT = 200

_TRUTHY = frozenset({"1", "true", "yes", "on", "y", "t"})
_INT_KEYS = ("limit", "per_day", "per_run")
_TEXT_KEYS = ("keywords", "location")


# --------------------------------------------------------------------------- #
# flag + payload validation
# --------------------------------------------------------------------------- #
def monitor_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """True only when ``PERSONAL_OPS_MONITOR_ENABLED`` is truthy."""

    source = os.environ if env is None else env
    raw = source.get(FLAG_ENV)
    return str(raw).strip().lower() in _TRUTHY if raw is not None else False


def _as_int(value: object) -> Optional[int]:
    """Return an int for ints/numeric strings; ``None`` means invalid input."""

    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.lstrip("-").isdigit():
            return int(text)
    return None


def _clean_query_fields(payload: Mapping[str, Any], out: dict[str, Any]) -> bool:
    for key in _TEXT_KEYS:
        value = payload.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            return False
        out[key] = value.strip()[:_MAX_TEXT]

    remote = payload.get("remote_only")
    if remote is not None:
        if not isinstance(remote, bool):
            return False
        out["remote_only"] = remote

    limit = payload.get("limit")
    if limit is not None:
        parsed = _as_int(limit)
        if parsed is None:
            return False
        out["limit"] = max(0, min(parsed, DEFAULT_MAX_ITEMS))
    return True


def clean_payload(payload: object) -> Optional[dict[str, Any]]:
    """Validate an untrusted task payload.

    Returns a normalized mapping, or ``None`` when the payload is malformed.
    Unknown keys are ignored so the task stays forward-compatible.  A nested
    ``query`` mapping is flattened over the equivalent top-level keys.
    """

    if payload is None:
        return {}
    if not isinstance(payload, Mapping):
        return None

    out: dict[str, Any] = {}

    profile = payload.get("profile")
    if profile is not None:
        if not isinstance(profile, str):
            return None
        profile = profile.strip()
        if len(profile) > _MAX_PROFILE:
            return None
        out["profile"] = profile

    mode = payload.get("mode")
    if mode is not None:
        if not isinstance(mode, str):
            return None
        out["mode"] = mode.strip()[:32]

    for key in ("per_day", "per_run"):
        value = payload.get(key)
        if value is None:
            continue
        parsed = _as_int(value)
        if parsed is None:
            return None
        out[key] = parsed

    if not _clean_query_fields(payload, out):
        return None

    query = payload.get("query")
    if query is not None:
        if not isinstance(query, Mapping):
            return None
        if not _clean_query_fields(query, out):
            return None
    return out


# --------------------------------------------------------------------------- #
# pure monitor run
# --------------------------------------------------------------------------- #
def _notification_status(reason: str) -> dict[str, Any]:
    """Safe placeholder when a digest was not attempted (never a secret)."""

    return {
        "ok": True,
        "sent": False,
        "skipped": True,
        "reason": reason,
        "provider": "",
        "tag": "",
    }


def _empty_summary() -> dict[str, Any]:
    return {
        "ok": True,
        "task": TASK_NAME,
        "schema": TASK_SCHEMA,
        "profile": "",
        "providers_total": 0,
        "providers_enabled": 0,
        "providers_run": 0,
        "providers_skipped": 0,
        "postings": 0,
        "unique": 0,
        "duplicates": 0,
        "items": [],
        "errors": [],
        "budget": None,
    }


def _posting_item(posting: pm.JobPosting, key: str) -> dict[str, Any]:
    """Small, secret-free projection of a posting (no description/salary)."""

    return {
        "dedupe_key": key,
        "source": redact(posting.source)[:80],
        "source_job_id": redact(posting.source_job_id)[:120],
        "title": redact(posting.title)[:_MAX_TEXT],
        "company": redact(posting.company)[:_MAX_TEXT],
        "location": redact(posting.location)[:_MAX_TEXT],
        "url": redact(posting.url)[:500],
        "remote": posting.remote,
    }


def _coerce_query(query: object) -> Optional[pm.SearchQuery]:
    if query is None:
        return pm.SearchQuery()
    if isinstance(query, pm.SearchQuery):
        return query
    if not isinstance(query, Mapping):
        return None

    limit = query.get("limit")
    parsed_limit = _as_int(limit) if limit is not None else None
    if limit is not None and parsed_limit is None:
        return None
    page = query.get("page")
    parsed_page = _as_int(page) if page is not None else 0
    if page is not None and parsed_page is None:
        return None

    extra = query.get("extra")
    if extra is not None and not isinstance(extra, Mapping):
        return None

    return pm.SearchQuery(
        keywords=str(query.get("keywords") or "")[:_MAX_TEXT],
        location=str(query.get("location") or "")[:_MAX_TEXT],
        remote_only=bool(query.get("remote_only")),
        limit=50 if parsed_limit is None else max(0, min(parsed_limit, DEFAULT_MAX_ITEMS)),
        page=max(0, int(parsed_page or 0)),
        extra=dict(extra or {}),
    )


def run_monitor(
    registry: Optional[pm.ProviderRegistry] = None,
    *,
    query: Optional[pm.SearchQuery | Mapping[str, Any]] = None,
    profile: str = "",
    budget: Optional[pm.Budget] = None,
    limit: Optional[int] = None,
) -> dict[str, Any]:
    """Read enabled providers and return a secret-free summary.

    The function is read-only: it only calls ``provider.search``.  It does not
    call ``fetch_detail``, ``healthcheck`` or any browser/network writer.  When
    ``registry`` is ``None`` or empty (or every provider is disabled) it
    returns an empty, successful summary instead of raising.
    """

    summary = _empty_summary()
    summary["profile"] = redact(profile)[:_MAX_PROFILE]

    base_query = _coerce_query(query)
    if base_query is None:
        summary.update({"ok": False, "reason": "invalid_query"})
        return summary

    if budget is not None:
        summary["budget"] = budget.to_dict()
        if budget.per_run <= 0:
            summary.update({"skipped": True, "reason": "budget_exhausted"})
            return summary

    names = registry.names() if registry is not None else ()
    summary["providers_total"] = len(names)
    enabled = [name for name in names if registry.is_enabled(name)]  # type: ignore[union-attr]
    summary["providers_enabled"] = len(enabled)

    if not enabled:
        summary.update({"skipped": True, "reason": "no_providers"})
        return summary

    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    postings_seen = 0
    duplicates = 0
    providers_run = 0
    providers_skipped = 0

    cap = DEFAULT_MAX_ITEMS if limit is None else max(0, min(int(limit), DEFAULT_MAX_ITEMS))
    if budget is not None:
        cap = min(cap, budget.per_run)

    for name in enabled:
        if cap <= 0:
            providers_skipped += 1
            continue

        try:
            capabilities = registry.capabilities(name)  # type: ignore[union-attr]
            page_size = max(0, int(capabilities.max_page_size))
            provider_cap = min(cap, page_size, max(0, int(base_query.limit)))
            if provider_cap <= 0:
                providers_skipped += 1
                continue

            provider = registry.get(name)  # type: ignore[union-attr]
            provider_query = replace(base_query, limit=provider_cap)
            found = provider.search(provider_query)
            providers_run += 1
        except Exception as exc:  # noqa: BLE001 - one provider must not stop the run
            providers_skipped += 1
            errors.append(
                {
                    "provider": redact(name)[:80],
                    "error": redact(f"{type(exc).__name__}: {exc}")[:300],
                }
            )
            continue

        for posting in found or ():
            if postings_seen >= provider_cap:
                break
            postings_seen += 1
            if not isinstance(posting, pm.JobPosting):
                errors.append({"provider": redact(name)[:80], "error": "invalid_posting"})
                continue

            key = pm.dedupe_key(posting, profile=profile or None)
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            if len(items) < cap:
                items.append(_posting_item(posting, key))

    summary.update(
        {
            "providers_run": providers_run,
            "providers_skipped": providers_skipped,
            "postings": postings_seen,
            "unique": len(seen),
            "duplicates": duplicates,
            "items": items,
            "errors": errors,
            "degraded": bool(errors),
        }
    )
    if not providers_run and errors:
        summary["ok"] = False
    return summary


# --------------------------------------------------------------------------- #
# payload -> run (used by the Celery wrapper)
# --------------------------------------------------------------------------- #
def run_monitor_from_payload(
    payload: object = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    registry: Optional[pm.ProviderRegistry] = None,
) -> dict[str, Any]:
    """Flag-gated, payload-safe adapter around :func:`run_monitor`.

    * Flag OFF -> ``monitor_disabled`` (fail closed, no provider is touched).
    * Malformed payload -> ``invalid_payload``.
    * No registered providers -> ``no_providers`` no-op.

    The default registry is intentionally empty: providers must be registered
    explicitly (tests, or a future provider bootstrap).  This keeps the wiring
    inert until a provider is actually available.
    """

    source = os.environ if env is None else env
    if not monitor_enabled(source):
        return {
            "ok": False,
            "task": TASK_NAME,
            "schema": TASK_SCHEMA,
            "skipped": True,
            "reason": "monitor_disabled",
            "items": [],
            "notification": _notification_status("monitor_disabled"),
        }

    clean = clean_payload(payload)
    if clean is None:
        return {
            "ok": False,
            "task": TASK_NAME,
            "schema": TASK_SCHEMA,
            "reason": "invalid_payload",
            "items": [],
            "notification": _notification_status("invalid_payload"),
        }

    if registry is None:
        registry = personal_providers.build_registry_from_env(source)

    mode = clean.get("mode")
    budget = (
        pm.resolve_budget(
            mode,
            per_day=clean.get("per_day"),
            per_run=clean.get("per_run"),
        )
        if mode is not None or "per_day" in clean or "per_run" in clean
        else None
    )

    query = {
        key: clean[key]
        for key in ("keywords", "location", "remote_only", "limit")
        if key in clean
    }

    result = run_monitor(
        registry,
        query=query,
        profile=clean.get("profile", ""),
        budget=budget,
        limit=clean.get("limit"),
    )
    result.setdefault("ok", True)

    # A digest is only attempted after a run that actually reached a provider.
    # ``send_monitor_digest`` is itself flag-gated, so the default stays inert.
    if result.get("ok") and not result.get("skipped"):
        result["notification"] = personal_notify.send_monitor_digest(
            result, env=source
        )
    else:
        result["notification"] = _notification_status("run_skipped")
    return result
