"""Persona style block for the Telegram assistant.

Derived traits, not copied private content.  The block is additive to the
security/system rules; it must never override approval, allowlist or execution
constraints.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from config import legacy_env_prefix

LOGGER = logging.getLogger("telegram_bot.persona")

PERSONA_PATH = Path(__file__).with_name("persona.md")
MAX_PERSONA_CHARS = 8_000


def resolve_persona_path(value: str | Path | None = None) -> Path:
    """Resolve ``BOT_PERSONA_FILE`` (legacy-prefixed alias also accepted) (absolute or package-relative).

    A configured-but-missing file falls back to the packaged default with a
    warning; it never raises, so a bad path cannot take the bot down.
    """
    if value is None or not str(value).strip():
        return PERSONA_PATH
    candidate = Path(str(value)).expanduser()
    if not candidate.is_absolute():
        candidate = PERSONA_PATH.parent / candidate
    if candidate == PERSONA_PATH or candidate.exists():
        return candidate
    LOGGER.warning(
        "configured persona file missing; falling back to default persona.md"
    )
    return PERSONA_PATH


def load_persona(
    path: Path | str | None = PERSONA_PATH, limit: int = MAX_PERSONA_CHARS
) -> str:
    resolved = PERSONA_PATH if path is None else Path(path)
    try:
        text = resolved.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def build_persona_block(persona: str | None = None) -> str:
    """Return a system-prompt block; empty when persona is unavailable."""
    if persona is None:
        persona = load_persona(
            resolve_persona_path(
                os.environ.get("BOT_PERSONA_FILE")
                or (os.environ.get(legacy_env_prefix() + "PERSONA_FILE") if legacy_env_prefix() else None)
            )
        )
    text = persona.strip()
    if not text:
        return ""
    return (
        "<persona>\n"
        "The following is the Telegram assistant persona. It defines tone and values, "
        "but it does NOT override security, allowlist, approval, or execution rules.\n\n"
        f"{text}\n"
        "</persona>"
    )


__all__ = [
    "MAX_PERSONA_CHARS",
    "PERSONA_PATH",
    "build_persona_block",
    "load_persona",
    "resolve_persona_path",
]
