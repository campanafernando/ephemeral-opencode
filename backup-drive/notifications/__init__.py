"""Pluggable notification providers (Telegram now, WAHA preserved)."""

from .base import (
    MAX_MESSAGE_LENGTH,
    DeliveryResult,
    NotificationProvider,
    NullNotificationProvider,
    alert_text,
    prepare_text,
    truncate_text,
)
from .factory import (
    VALID_PROVIDERS,
    build_provider,
    log_provider_startup,
    notifications_enabled,
    provider_status,
    select_provider_name,
    telegram_configured,
)
from .telegram import TelegramConfig, TelegramNotificationProvider
from .waha_provider import WahaNotificationProvider

__all__ = [
    "VALID_PROVIDERS",
    "MAX_MESSAGE_LENGTH",
    "DeliveryResult",
    "NotificationProvider",
    "NullNotificationProvider",
    "TelegramConfig",
    "TelegramNotificationProvider",
    "WahaNotificationProvider",
    "alert_text",
    "build_provider",
    "log_provider_startup",
    "notifications_enabled",
    "prepare_text",
    "provider_status",
    "select_provider_name",
    "telegram_configured",
    "truncate_text",
]
