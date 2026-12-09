"""Optional gateway bridges.

Importing this package performs no I/O and starts no service.  P0 ships:

* :class:`~gateway.bridges.base.BaseBridge` / ``NullBridge`` — contract and
  safe default;
* :class:`~gateway.bridges.telegram.TelegramBridge` — a thin, in-memory
  renderer/sender that never performs HTTP.

Telegram long polling and the production bot wiring are P1 work and stay
behind ``GATEWAY_ENABLED`` (plus the bot's own flag).
"""

from __future__ import annotations

from .base import (
    ALL_CAPABILITIES,
    DEFAULT_MESSAGE_LIMIT,
    EXECUTE_CAPABILITIES,
    EXECUTE_SCOPES,
    KNOWN_SCOPES,
    READ_ONLY_CAPABILITIES,
    READ_SCOPES,
    BaseBridge,
    Bridge,
    NullBridge,
    RenderedMessage,
    clip_text,
    is_execute_scope,
    is_known_scope,
    is_read_scope,
    normalize_scope,
)
from .telegram import TelegramBridge

__all__ = [
    "ALL_CAPABILITIES",
    "BaseBridge",
    "Bridge",
    "DEFAULT_MESSAGE_LIMIT",
    "EXECUTE_CAPABILITIES",
    "EXECUTE_SCOPES",
    "KNOWN_SCOPES",
    "NullBridge",
    "READ_ONLY_CAPABILITIES",
    "READ_SCOPES",
    "RenderedMessage",
    "TelegramBridge",
    "clip_text",
    "is_execute_scope",
    "is_known_scope",
    "is_read_scope",
    "normalize_scope",
]
