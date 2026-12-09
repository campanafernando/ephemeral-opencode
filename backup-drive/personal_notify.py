"""Deterministic digest rendering and flag-gated delivery for the monitor.

The renderer follows ``docs/notification-taxonomy.md``:

* zero new postings -> a single ``[MON]`` summary;
* new postings      -> a ``[JOB]`` digest with numbered opportunities;
* the provider is named on the last line as ``#provider``.

Sending is **off by default**.  :func:`send_monitor_digest` only calls
``notifications.build_provider`` when ``PERSONAL_OPS_NOTIFY_ENABLED=1``; when
the flag is off it returns a skipped status and never touches a provider.
"""

from __future__ import annotations

import os
import re
from typing import Any, Mapping, Optional, Sequence

import notifications
from core.redact import redact

__all__ = [
    "NOTIFY_FLAG_ENV",
    "MAX_DIGEST_LINES",
    "render_monitor_digest",
    "send_monitor_digest",
]

#: Master switch for monitor digest delivery; OFF unless explicitly enabled.
NOTIFY_FLAG_ENV = "PERSONAL_OPS_NOTIFY_ENABLED"
#: Hard line ceiling for a digest (header + opportunities + provider line).
MAX_DIGEST_LINES = 10
#: Header is line 1 and the provider tag is the last line.
MAX_ITEM_LINES = MAX_DIGEST_LINES - 2
#: Longest accepted title/company/location field, in characters.
_MAX_FIELD = 120
_MAX_SOURCE = 3

_TRUTHY = frozenset({"1", "true", "yes", "on", "y", "t"})
_SAFE_TAG_RE = re.compile(r"[^a-z0-9._-]+")


def _as_int(value: object) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _text(value: object) -> str:
    return " ".join(str(value or "").split())


def _tag(text: object) -> str:
    token = _SAFE_TAG_RE.sub("_", _text(text).lower()).strip("_")
    return f"#{token or 'generic'}"


def _item_count(summary: Mapping[str, Any], items: Sequence[Mapping[str, Any]]) -> int:
    unique = _as_int(summary.get("unique"))
    if unique is None or unique < 0:
        unique = len(items)
    return max(unique, len(items))


def _provider_tags(
    summary: Mapping[str, Any], items: Sequence[Mapping[str, Any]]
) -> str:
    names: list[str] = []
    for item in items:
        name = _text(item.get("source"))
        if name and name not in names:
            names.append(name)
    for key in ("provider", "source", "provider_name"):
        name = _text(summary.get(key))
        if name and name not in names:
            names.append(name)
    providers = summary.get("providers")
    if isinstance(providers, Sequence) and not isinstance(providers, (str, bytes)):
        for entry in providers:
            name = _text(entry)
            if name and name not in names:
                names.append(name)

    tags = [_tag(name) for name in names[:_MAX_SOURCE]]
    return " ".join(tags) or "#generic"


def _format_item(index: int, item: Mapping[str, Any]) -> str:
    title = _text(item.get("title"))[:_MAX_FIELD] or "Vaga"
    company = _text(item.get("company"))[:_MAX_FIELD]
    location = _text(item.get("location"))[:_MAX_FIELD]
    parts = [part for part in (title, company, location) if part]
    return f"  {index}. {' — '.join(parts)}"


def render_monitor_digest(summary: object) -> str:
    """Render a deterministic, redacted monitor digest.

    The output is at most :data:`MAX_DIGEST_LINES` lines and never includes
    descriptions, URLs, credentials or raw provider payloads.
    """

    data: Mapping[str, Any] = summary if isinstance(summary, Mapping) else {}
    raw_items = data.get("items")
    items = (
        [item for item in raw_items if isinstance(item, Mapping)]
        if isinstance(raw_items, Sequence) and not isinstance(raw_items, (str, bytes))
        else []
    )
    count = _item_count(data, items)
    provider_line = _provider_tags(data, items)

    if count <= 0:
        lines = ["[MON] 📊 0 novas", provider_line]
        return redact("\n".join(lines))

    plural = "s" if count != 1 else ""
    lines = [f"[JOB] 💼 {count} vaga{plural} nova{plural}"]

    shown = items[:MAX_ITEM_LINES]
    overflow = count - len(shown)
    if overflow > 0 and len(shown) >= MAX_ITEM_LINES:
        # Keep room for the overflow marker inside the hard line budget.
        shown = shown[: MAX_ITEM_LINES - 1]
        overflow = count - len(shown)
    for index, item in enumerate(shown, start=1):
        lines.append(_format_item(index, item))
    if overflow > 0:
        lines.append(f"  … +{overflow} mais")

    lines.append(provider_line)
    return redact("\n".join(lines[:MAX_DIGEST_LINES]))


def _tag_for(summary: object) -> str:
    data: Mapping[str, Any] = summary if isinstance(summary, Mapping) else {}
    raw_items = data.get("items")
    items = (
        [item for item in raw_items if isinstance(item, Mapping)]
        if isinstance(raw_items, Sequence) and not isinstance(raw_items, (str, bytes))
        else []
    )
    return "[JOB]" if _item_count(data, items) > 0 else "[MON]"


def _is_enabled(env: Mapping[str, str]) -> bool:
    raw = env.get(NOTIFY_FLAG_ENV)
    return str(raw).strip().lower() in _TRUTHY if raw is not None else False


def _status(
    *,
    tag: str,
    ok: bool,
    sent: bool,
    skipped: bool,
    reason: str,
    provider: str = "",
    attempts: Optional[int] = None,
    status_code: Optional[int] = None,
    error: str = "",
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": bool(ok),
        "sent": bool(sent),
        "skipped": bool(skipped),
        "reason": _text(reason)[:80],
        "tag": tag,
        "provider": redact(provider)[:80],
    }
    if attempts is not None:
        result["attempts"] = int(attempts)
    if status_code is not None:
        result["status_code"] = int(status_code)
    if error:
        result["error"] = redact(error)[:300]
    return result


def send_monitor_digest(
    summary: object,
    env: Optional[Mapping[str, str]] = None,
    provider: Any = None,
) -> dict[str, Any]:
    """Send a monitor digest when explicitly enabled.

    The master flag is checked **before** any provider is built or touched, so
    an injected ``provider`` is never used while the flag is off.  Operational
    failures are returned as a safe status mapping and never raised.
    """

    source = os.environ if env is None else env
    tag = _tag_for(summary)

    if not _is_enabled(source):
        return _status(
            tag=tag,
            ok=True,
            sent=False,
            skipped=True,
            reason="notify_disabled",
        )

    digest = render_monitor_digest(summary)

    active = provider
    provider_name = ""
    try:
        if active is None:
            # Imported as a module attribute so callers/tests can patch
            # ``notifications.build_provider``; it is only reached when enabled.
            active = notifications.build_provider(source)
        provider_name = str(getattr(active, "name", "") or "")
        delivery = active.send_alert(digest)
    except Exception as exc:  # noqa: BLE001 - delivery must never break the run
        return _status(
            tag=tag,
            ok=False,
            sent=False,
            skipped=False,
            reason="send_error",
            provider=provider_name,
            error=f"{type(exc).__name__}: {exc}",
        )

    ok = bool(getattr(delivery, "ok", False))
    skipped = bool(getattr(delivery, "skipped", False))
    attempts = _as_int(getattr(delivery, "attempts", None))
    status_code = _as_int(getattr(delivery, "status_code", None))
    return _status(
        tag=tag,
        ok=ok,
        sent=ok and not skipped,
        skipped=skipped,
        reason=str(getattr(delivery, "reason", "") or ("" if ok else "send_failed")),
        provider=provider_name,
        attempts=attempts,
        status_code=status_code,
        error=str(getattr(delivery, "error", "") or ""),
    )
