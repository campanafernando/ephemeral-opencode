"""Opaque, URL-safe, time-sortable-enough identifiers.

P0 does not need ULID precision; a random suffix plus a short time prefix keeps
IDs opaque and avoids collisions without external dependencies.
"""

from __future__ import annotations

import re
import secrets
import time

_PREFIX = re.compile(r"^[a-z][a-z0-9_]{0,15}$")


def new_id(prefix: str) -> str:
    """Return ``<prefix>_<time36><random>``; never contains user input."""
    if not _PREFIX.match(prefix):
        raise ValueError("invalid id prefix")
    stamp = format(int(time.time() * 1000), "x")
    return f"{prefix}_{stamp}{secrets.token_hex(8)}"


def is_id(value: str, prefix: str | None = None) -> bool:
    if not isinstance(value, str) or not value or len(value) > 80:
        return False
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        return False
    return prefix is None or value.startswith(f"{prefix}_")


__all__ = ["is_id", "new_id"]
