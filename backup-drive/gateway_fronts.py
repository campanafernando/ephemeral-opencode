"""Fronts (frentes) registry for the production gateway (plan B).

Single registry of slug/name/emoji/session/event prefixes plus the
per-front Telegram destination lookup. Defaults live in code; an optional
``GATEWAY_FRONTS_JSON`` env override replaces the whole registry when it
validates, and falls back to the defaults (with a warning) when it does
not. Nothing here returns a token through :func:`public_fronts`;
:func:`notify_target` is the internal lookup the alert path uses to
resolve ``TELEGRAM_<FRONT>_BOT_TOKEN``/``TELEGRAM_<FRONT>_CHAT_ID`` with
fallback to the global ``TELEGRAM_BOT_TOKEN``/``TELEGRAM_CHAT_ID``.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
from typing import Any, Mapping, Optional

log = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

_DEFAULT_FRONTS: tuple[dict[str, Any], ...] = (
    {
        "slug": "infra",
        "name": "Infra",
        "bot": "Assistant",
        "emoji": "📡",
        "session": "assistant-infra",
        "session_id": "assistant-infra",
        "event_prefixes": ["backup.", "gateway.", "approval."],
    },
    {
        "slug": "meta",
        "name": "Meta",
        "bot": "Meta Assistant",
        "emoji": "🎯",
        "session": "assistant-meta",
        "session_id": "assistant-meta",
        "event_prefixes": ["ad."],
    },
    {
        "slug": "finance",
        "name": "Finance",
        "bot": "Finance Assistant",
        "emoji": "💰",
        "session": "assistant-finance",
        "session_id": "assistant-finance",
        "event_prefixes": ["sale."],
    },
    {
        "slug": "loja",
        "name": "Loja",
        "bot": "Store Assistant",
        "emoji": "🛍️",
        "session": "assistant-store",
        "session_id": "assistant-store",
        "event_prefixes": ["product."],
    },
)

_PUBLIC_KEYS = ("slug", "name", "bot", "emoji", "session", "session_id", "event_prefixes")


def _source(env: Optional[Mapping[str, str]] = None) -> Mapping[str, str]:
    return os.environ if env is None else env


def _validate_override(raw: str) -> list[dict[str, Any]] | None:
    """Return validated fronts from ``raw`` or ``None`` when invalid."""
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if isinstance(parsed, Mapping):
        parsed = parsed.get("fronts")
    if not isinstance(parsed, list) or not parsed:
        return None
    fronts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in parsed:
        if not isinstance(item, Mapping):
            return None
        slug = str(item.get("slug") or "").strip().lower()
        name = str(item.get("name") or "").strip()
        emoji = str(item.get("emoji") or "").strip()
        session = str(item.get("session") or item.get("session_id") or "").strip()
        prefixes_raw = item.get("event_prefixes")
        if not slug or not _SLUG_RE.fullmatch(slug) or slug in seen:
            return None
        if not name or not emoji or not session:
            return None
        if not isinstance(prefixes_raw, (list, tuple)) or not prefixes_raw:
            return None
        prefixes = [str(p).strip().lower() for p in prefixes_raw]
        if any(not p or len(p) > 120 for p in prefixes):
            return None
        seen.add(slug)
        front: dict[str, Any] = {
            "slug": slug,
            "name": name[:120],
            "emoji": emoji[:16],
            "session": session[:128],
            "session_id": session[:128],
            "event_prefixes": prefixes,
        }
        bot = str(item.get("bot") or "").strip()
        if bot:
            front["bot"] = bot[:120]
        fronts.append(front)
    return fronts or None


def list_fronts(env: Optional[Mapping[str, str]] = None) -> list[dict[str, Any]]:
    """Return the registry (deep copies); invalid override -> defaults."""
    raw = str(_source(env).get("GATEWAY_FRONTS_JSON") or "").strip()
    if raw:
        validated = _validate_override(raw)
        if validated is not None:
            return copy.deepcopy(validated)
        log.warning("invalid GATEWAY_FRONTS_JSON; falling back to default fronts")
    return copy.deepcopy(list(_DEFAULT_FRONTS))


def get_front(slug: Any, env: Optional[Mapping[str, str]] = None) -> dict[str, Any] | None:
    wanted = str(slug or "").strip().lower()
    if not wanted:
        return None
    for front in list_fronts(env):
        if front.get("slug") == wanted:
            return front
    return None


def front_for_event(
    event_type: Any, env: Optional[Mapping[str, str]] = None
) -> dict[str, Any] | None:
    """First front whose ``event_prefixes`` match ``event_type`` (longest prefix wins)."""
    text = str(event_type or "").strip().lower()
    if not text:
        return None
    best: dict[str, Any] | None = None
    best_len = -1
    for front in list_fronts(env):
        for prefix in front.get("event_prefixes") or []:
            needle = str(prefix).strip().lower()
            if needle and text.startswith(needle) and len(needle) > best_len:
                best = front
                best_len = len(needle)
    return copy.deepcopy(best) if best is not None else None


def public_fronts(env: Optional[Mapping[str, str]] = None) -> list[dict[str, Any]]:
    """Secret-free registry view safe to expose over HTTP."""
    return [
        {key: copy.deepcopy(front[key]) for key in _PUBLIC_KEYS if key in front}
        for front in list_fronts(env)
    ]


def notify_target(
    front: Any, env: Optional[Mapping[str, str]] = None
) -> dict[str, str]:
    """Resolve the Telegram destination for a front (slug or front mapping).

    Reads ``TELEGRAM_<FRONT>_BOT_TOKEN``/``TELEGRAM_<FRONT>_CHAT_ID`` and
    falls back per-field to the global ``TELEGRAM_BOT_TOKEN`` /
    ``TELEGRAM_CHAT_ID``. Internal only: callers must not expose the
    returned token over HTTP or in logs.
    """
    source = _source(env)
    if isinstance(front, Mapping):
        slug = str(front.get("slug") or "").strip().lower()
    else:
        slug = str(front or "").strip().lower()
    prefix = f"TELEGRAM_{slug.upper()}_" if slug and _SLUG_RE.fullmatch(slug) else ""
    token = ""
    chat_id = ""
    if prefix:
        token = str(source.get(prefix + "BOT_TOKEN") or "").strip()
        chat_id = str(source.get(prefix + "CHAT_ID") or "").strip()
    if not token:
        token = str(source.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not chat_id:
        chat_id = str(source.get("TELEGRAM_CHAT_ID") or "").strip()
    return {
        "front": slug,
        "slug": slug,
        "bot_token": token,
        "token": token,
        "chat_id": chat_id,
    }


__all__ = [
    "front_for_event",
    "get_front",
    "list_fronts",
    "notify_target",
    "public_fronts",
]
