"""Environment-only configuration. No secret values are ever logged."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Mapping

from .sales import PLATFORMS, flag_enabled, secret_env_name

MIN_TOKEN_LEN = 32


def parse_user_ids(raw: str | None) -> tuple[int, ...]:
    """Parse a CSV/space separated Telegram user allowlist."""
    values: list[int] = []
    for chunk in re.split(r"[\s,;]+", raw or ""):
        token = chunk.strip().lstrip("@")
        if not token:
            continue
        try:
            value = int(token)
        except ValueError:
            continue
        if value > 0 and value not in values:
            values.append(value)
    return tuple(values)


@dataclass(frozen=True)
class Settings:
    internal_token: str
    database_url: str | None = None
    sales_tokens: tuple[str, ...] = ()
    opencode_url: str = "http://opencode:4096"
    opencode_token: str | None = None
    opencode_password: str | None = None
    pg_pool_min: int = 1
    pg_pool_max: int = 5
    opencode_timeout_s: float = 3.0
    idempotency_ttl_hours: int = 24
    admin_token: str | None = None
    telegram_bot_token: str | None = None
    bot_slug: str | None = None
    telegram_group_id: str | None = None
    telegram_allowed_user_ids: tuple[int, ...] = ()
    telegram_api_base: str = "https://api.telegram.org"
    telegram_poll_timeout_s: int = 25
    bot_history_keep: int = 20
    bot_history_days: int = 7
    prompt_wait_timeout_s: float = 120.0
    sales_webhook_enabled: bool = False
    sales_webhook_secrets: dict[str, str] = field(default_factory=dict)
    sales_notify_bot_slug: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        internal = (env.get("INTERNAL_TOKEN") or "").strip()
        if len(internal) < MIN_TOKEN_LEN:
            raise RuntimeError(
                "INTERNAL_TOKEN must be set and at least %d characters" % MIN_TOKEN_LEN
            )

        tokens: list[str] = []

        def add(value: str | None) -> None:
            value = (value or "").strip()
            if value and value not in tokens:
                tokens.append(value)

        secrets: dict[str, str] = {}
        for platform in sorted(PLATFORMS):
            value = (env.get(secret_env_name(platform)) or "").strip()
            if value:
                secrets[platform.upper()] = value

        add(internal)
        add(env.get("SALES_API_TOKEN"))
        add(env.get("BACKUP_TOKEN"))
        add(env.get("PANEL_SALES_TOKEN"))

        return cls(
            internal_token=internal,
            database_url=(env.get("DATABASE_URL") or "").strip() or None,
            sales_tokens=tuple(tokens),
            opencode_url=(env.get("OPENCODE_URL") or "http://opencode:4096").rstrip("/"),
            opencode_token=(env.get("OPENCODE_TOKEN") or "").strip() or None,
            opencode_password=(env.get("OPENCODE_PASSWORD") or "").strip() or None,
            pg_pool_min=int(env.get("PG_POOL_MIN") or "1"),
            pg_pool_max=int(env.get("PG_POOL_MAX") or "5"),
            opencode_timeout_s=float(env.get("OPENCODE_TIMEOUT_S") or "3"),
            idempotency_ttl_hours=int(env.get("IDEMPOTENCY_TTL_HOURS") or "24"),
            admin_token=(env.get("ADMIN_TOKEN") or "").strip() or None,
            telegram_bot_token=(env.get("TELEGRAM_BOT_TOKEN") or "").strip() or None,
            bot_slug=(env.get("BOT_SLUG") or "").strip() or None,
            telegram_group_id=(env.get("TELEGRAM_GROUP_ID") or "").strip() or None,
            telegram_allowed_user_ids=parse_user_ids(
                env.get("TELEGRAM_ALLOWED_USER_IDS")
            ),
            telegram_api_base=(
                env.get("TELEGRAM_API_BASE") or "https://api.telegram.org"
            ).rstrip("/"),
            telegram_poll_timeout_s=int(env.get("TELEGRAM_POLL_TIMEOUT_S") or "25"),
            bot_history_keep=int(env.get("BOT_HISTORY_KEEP") or "20"),
            bot_history_days=int(env.get("BOT_HISTORY_DAYS") or "7"),
            prompt_wait_timeout_s=float(env.get("PROMPT_WAIT_TIMEOUT_S") or "120"),
            sales_webhook_enabled=flag_enabled(env.get("SALES_WEBHOOK_ENABLED")),
            sales_webhook_secrets=secrets,
            sales_notify_bot_slug=(env.get("SALES_NOTIFY_BOT_SLUG") or "").strip() or None,
        )
