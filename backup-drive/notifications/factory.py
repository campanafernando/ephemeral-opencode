"""Provider selection.

``NOTIFY_PROVIDER`` accepts ``telegram``, ``waha`` or ``none``.  When it is
absent/empty the factory auto-selects:

1. ``telegram`` when ``TELEGRAM_BOT_TOKEN`` and ``TELEGRAM_CHAT_ID`` are set;
2. ``waha`` when ``WAHA_ENABLED`` is truthy;
3. ``none`` (inert no-op).

An unknown explicit value degrades to ``none`` instead of raising: a typo in an
environment variable must never break the worker or the backup tasks.
"""

from __future__ import annotations

import os
import time
from typing import Any, Callable, Mapping, Optional

from waha import WahaConfig, waha_enabled

from .base import NullNotificationProvider, NotificationProvider
from .telegram import TelegramConfig, TelegramNotificationProvider
from .waha_provider import WahaNotificationProvider

VALID_PROVIDERS = frozenset({"telegram", "waha", "none"})


def telegram_configured(env: Optional[Mapping[str, str]] = None) -> bool:
    source = os.environ if env is None else env
    token = str(source.get("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = str(source.get("TELEGRAM_CHAT_ID") or "").strip()
    return bool(token and chat_id)


def select_provider_name(env: Optional[Mapping[str, str]] = None) -> str:
    """Resolve ``NOTIFY_PROVIDER`` without constructing a provider."""
    source = os.environ if env is None else env
    explicit = str(source.get("NOTIFY_PROVIDER") or "").strip().lower()
    if explicit:
        return explicit if explicit in VALID_PROVIDERS else "none"
    if telegram_configured(source):
        return "telegram"
    if waha_enabled(source):
        return "waha"
    return "none"


def build_provider(
    env: Optional[Mapping[str, str]] = None,
    *,
    telegram_config: Optional[TelegramConfig] = None,
    waha_config: Optional[WahaConfig] = None,
    telegram_client: Any = None,
    waha_client: Any = None,
    sleep: Callable[[float], Any] = time.sleep,
) -> NotificationProvider:
    """Build the selected provider.

    All dependencies are injectable for tests.  Construction performs no I/O
    and never reads secret values into logs.
    """
    source = os.environ if env is None else env
    choice = select_provider_name(source)

    if choice == "telegram":
        cfg = telegram_config or TelegramConfig.from_env(source)
        return TelegramNotificationProvider(cfg, client=telegram_client, sleep=sleep)
    if choice == "waha":
        cfg = waha_config or WahaConfig.from_env(source)
        return WahaNotificationProvider(cfg, client=waha_client, sleep=sleep)
    return NullNotificationProvider()


def notifications_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """True when the selected provider is switched on.

    Used by the observability schedule gate; a misconfigured explicit provider
    still counts as enabled so ``validate()`` can surface the missing names.
    """
    try:
        return bool(build_provider(env).enabled)
    except Exception:  # noqa: BLE001 - gating must never break beat startup
        return False


def provider_status(env: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """Describe the selected provider without exposing configuration values."""
    try:
        provider = build_provider(env)
        problems = [str(item) for item in provider.validate()]
        return {
            "name": str(getattr(provider, "name", "") or "none"),
            "enabled": bool(getattr(provider, "enabled", False)),
            "problems": problems,
        }
    except Exception:  # noqa: BLE001 - status must never break startup
        return {"name": "none", "enabled": False, "problems": ["build_error"]}


def log_provider_startup(logger: Any, env: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """Log the selected provider and ``validate()`` result once at startup.

    Only configuration *names* are logged.  Per-alert paths do not call this,
    so a misconfiguration produces one warning instead of one line per check.
    """
    status = provider_status(env)
    if status["problems"]:
        logger.warning(
            "notification provider selected: name=%s enabled=%s config_problems=%s",
            status["name"],
            status["enabled"],
            ",".join(status["problems"]),
        )
    else:
        logger.info(
            "notification provider selected: name=%s enabled=%s config=ok",
            status["name"],
            status["enabled"],
        )
    return status


__all__ = [
    "VALID_PROVIDERS",
    "build_provider",
    "log_provider_startup",
    "notifications_enabled",
    "provider_status",
    "select_provider_name",
    "telegram_configured",
]
