"""Common contracts for pluggable notification providers.

A provider is a small object with four attributes:

* ``name`` - stable identifier (``telegram``, ``waha`` or ``none``);
* ``enabled`` - whether the selected channel is switched on;
* ``validate()`` - list of missing/invalid configuration names (never values);
* ``send_alert(payload)`` - deliver one message and return a
  :class:`DeliveryResult`.  Operational failures never raise.

``payload`` may be a plain string or a mapping with ``text`` (the normal path).
Mappings without ``text`` fall back to :func:`waha.render_alert`, so queued
jobs produced before providers were introduced remain deliverable.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Mapping, Optional, Protocol, runtime_checkable

from core.redact import redact

#: Telegram's documented maximum message length (UTF-16 code units).
MAX_MESSAGE_LENGTH = 4096
TRUNCATION_SUFFIX = "..."


def env_bool(value: Optional[str], default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_float(value: Optional[str], default: float) -> float:
    if value is None or value.strip() == "":
        return default
    try:
        return float(value)
    except ValueError:
        return default


def env_int(value: Optional[str], default: int) -> int:
    if value is None or value.strip() == "":
        return default
    try:
        return int(value)
    except ValueError:
        return default


def utf16_length(text: str) -> int:
    """Return the length in UTF-16 code units (Telegram's counting unit)."""
    return len(str(text or "").encode("utf-16-le", "surrogatepass")) // 2


def _slice_utf16(text: str, limit: int) -> str:
    """Longest prefix of ``text`` that fits in ``limit`` UTF-16 code units."""
    if limit <= 0:
        return ""
    units = 0
    for index, char in enumerate(text):
        units += 2 if ord(char) > 0xFFFF else 1
        if units > limit:
            return text[:index]
    return text


def truncate_text(text: str, limit: int = MAX_MESSAGE_LENGTH) -> str:
    """Hard-truncate ``text`` to ``limit`` UTF-16 code units (marker included).

    Python slices by code point, so astral characters (emoji) are never split;
    the budget is measured the way the Telegram Bot API measures text.
    """
    value = str(text or "")
    if limit <= 0:
        return ""
    if utf16_length(value) <= limit:
        return value
    suffix_units = utf16_length(TRUNCATION_SUFFIX)
    if limit <= suffix_units:
        return _slice_utf16(value, limit)
    return _slice_utf16(value, limit - suffix_units) + TRUNCATION_SUFFIX


def prepare_text(text: Any, limit: Optional[int] = None) -> str:
    """Redact and (optionally) truncate text before it leaves the process."""
    value = redact(text)
    if limit is None:
        return value
    return truncate_text(value, limit)


def alert_text(payload: Any, *, limit: Optional[int] = None) -> str:
    """Normalize a provider payload into redacted message text.

    Plain strings are used verbatim.  Mappings prefer ``text``; if it is
    absent they render ``kind``/``checks``/``failing`` through the legacy
    renderer (imported lazily to avoid a module-level cycle).
    """
    if isinstance(payload, Mapping):
        value = payload.get("text")
        if value is None or str(value) == "":
            kind = payload.get("kind") or "failure"
            checks = payload.get("checks") if isinstance(payload.get("checks"), list) else []
            failing = payload.get("failing") if isinstance(payload.get("failing"), list) else []
            try:
                from waha import render_alert

                value = render_alert(kind, checks, failing)
            except Exception:  # noqa: BLE001 - rendering must never break delivery
                value = f"[OBS] {str(kind).upper()}"
    elif payload is None:
        value = ""
    else:
        value = str(payload)
    return prepare_text(value, limit)


@dataclass
class DeliveryResult:
    """Outcome of one delivery attempt.  Safe to log/serialize."""

    ok: bool
    skipped: bool = False
    reason: str = ""
    attempts: int = 0
    status_code: Optional[int] = None
    message_id: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@runtime_checkable
class NotificationProvider(Protocol):
    """Structural contract implemented by every provider."""

    name: str
    enabled: bool

    def validate(self) -> list[str]:
        """Return missing/invalid configuration names (no values)."""

    def send_alert(self, payload: Any) -> DeliveryResult:
        """Deliver one alert; operational errors are returned, not raised."""


class NullNotificationProvider:
    """No-op provider used when ``NOTIFY_PROVIDER=none`` or nothing is set."""

    name = "none"
    enabled = False

    def __init__(self, reason: str = "provider_none") -> None:
        self.reason = str(reason or "provider_none")

    def validate(self) -> list[str]:
        return []

    def send_alert(self, payload: Any) -> DeliveryResult:
        return DeliveryResult(ok=True, skipped=True, reason=self.reason)

    def __repr__(self) -> str:
        return f"NullNotificationProvider(name={self.name!r}, enabled=False, reason={self.reason!r})"

    __str__ = __repr__


def sleep_quietly(sleep: Any, seconds: float) -> None:
    """Pace retries without ever letting the sleep hook break delivery."""
    try:
        if seconds > 0:
            sleep(seconds)
    except Exception:  # noqa: BLE001
        pass


def transport_error(exc: BaseException) -> str:
    """Classify transport failures without echoing URLs/headers/body."""
    name = type(exc).__name__
    if "Timeout" in name:
        return "timeout"
    if "Connect" in name:
        return "connect_error"
    return name or "request_error"


__all__ = [
    "DeliveryResult",
    "MAX_MESSAGE_LENGTH",
    "NotificationProvider",
    "NullNotificationProvider",
    "TRUNCATION_SUFFIX",
    "alert_text",
    "env_bool",
    "env_float",
    "env_int",
    "prepare_text",
    "sleep_quietly",
    "transport_error",
    "truncate_text",
    "utf16_length",
]
