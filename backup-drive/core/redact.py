"""Compatibility shim for the unified redaction superset.

All logic now lives in the top-level ``redaction`` module (stdlib-only, no
circular imports); this shim only re-exports the names existing callers
import from ``core.redact`` so they keep working unchanged.
"""

from __future__ import annotations

from redaction import CHAT_ID_PLACEHOLDER, PHONE_PLACEHOLDER, redact

__all__ = [
    "CHAT_ID_PLACEHOLDER",
    "PHONE_PLACEHOLDER",
    "redact",
]
