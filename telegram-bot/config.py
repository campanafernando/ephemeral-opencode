"""Environment configuration for the Telegram bot.

The dataclass contains secrets, so ``repr`` is intentionally redacted.  Never
log the object, the token, the API key, the group id or user ids.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional

from freelancer_monitor import (
    DEFAULT_EXCLUDE as FREELANCER_DEFAULT_EXCLUDE,
    DEFAULT_KEYWORDS as FREELANCER_DEFAULT_KEYWORDS,
    DEFAULT_QUERIES as FREELANCER_DEFAULT_QUERIES,
)

DEFAULT_TELEGRAM_API_BASE = "https://api.telegram.org"
DEFAULT_OPENCODE_API_BASE = "https://opencode.ai/inference/go/openai/v1"
DEFAULT_OPENCODE_MODEL = "deepseek-v4.1-flash"
DEFAULT_BACKUP_URL = "http://opencode-backup:8080"
DEFAULT_GATEWAY_URL = "http://backup-drive:8080"
DEFAULT_SESSION_BRIDGE_URL = "http://opencode:8788"
DEFAULT_STATUS_URLS = (
    "opencode-backup=http://opencode-backup:8080/health,"
    "backup-drive=http://backup-drive:8080/health,"
    "panel=http://opencode-panel:8080/health"
)
GROUP_ID_RE = re.compile(r"^-\d{6,}$")
BOT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
# Legacy instance-branded env prefix: empty by default (no brand literal in
# the public tree). A deployment that still sets old-prefixed env names opts
# in by setting BOT_LEGACY_ENV_PREFIX=<legacy prefix> (e.g. in Railway);
# see docs/restructure-2026-12-09/whitelabel-plan.md.
LEGACY_ENV_PREFIX = ""


def legacy_env_prefix(env=None) -> str:
    """Return the opt-in legacy prefix from BOT_LEGACY_ENV_PREFIX (or "")."""
    source = os.environ if env is None else env
    try:
        value = source.get("BOT_LEGACY_ENV_PREFIX")
    except AttributeError:
        return LEGACY_ENV_PREFIX
    return str(value).strip() if value else LEGACY_ENV_PREFIX


def with_legacy_env_aliases(env):
    """Copy legacy-prefixed vars to their BOT_* key when BOT_* is unset.

    No-op (plain copy) when no legacy prefix is configured.
    """
    merged = dict(env)
    prefix = legacy_env_prefix(env)
    if not prefix:
        return merged
    for key, value in env.items():
        if key.startswith(prefix):
            merged.setdefault("BOT_" + key[len(prefix):].removeprefix("BOT_"), value)
    return merged
# Multi-bot identity defaults (one service per group/bot).  Generic by
# default; set BOT_NAME (preferred) or its legacy instance-prefixed
# alias to restore a branded display name without code changes.
DEFAULT_BOT_NAME = "Assistant"
DEFAULT_PERSONA_FILE = "persona.md"
DEFAULT_KNOWLEDGE_FILE = "knowledge.md"
DEFAULT_SESSION_ID = "telegram-bot"
# Embedded fallback for BOT_FRONT (legacy instance-prefixed alias also
# accepted via with_legacy_env_aliases).  The gateway
# registry wins over this map at boot; explicit envs win over both.  Values
# are generic placeholders — set BOT_NAME/BOT_SESSION_ID per deployment.
LOCAL_FRONTS: dict[str, dict[str, str]] = {
    "infra": {"emoji": "📡", "bot_name": "Assistant", "session_id": "assistant-infra"},
    "meta": {"emoji": "🎯", "bot_name": "Meta Assistant", "session_id": "assistant-meta"},
    "finance": {"emoji": "💰", "bot_name": "Finance Assistant", "session_id": "assistant-finance"},
    "loja": {"emoji": "🛍️", "bot_name": "Store Assistant", "session_id": "assistant-store"},
}


def local_front(slug: str) -> Optional[dict[str, str]]:
    """Return a copy of the embedded front entry for ``slug``, or ``None``."""
    entry = LOCAL_FRONTS.get(str(slug or "").strip().lower())
    return dict(entry) if entry else None


def front_display_name(entry: Mapping[str, str]) -> str:
    """Compose ``<emoji> <bot_name>`` without duplicating the emoji."""
    name = str(entry.get("bot_name") or "").strip()
    emoji = str(entry.get("emoji") or "").strip()
    if emoji and name and not name.startswith(emoji):
        return f"{emoji} {name}"
    return name


def _text(env: Mapping[str, str], name: str, default: str = "") -> str:
    value = env.get(name)
    if value is None:
        return default
    return str(value).strip()


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = _text(env, name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = _text(env, name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _bool(env: Mapping[str, str], name: str, default: bool = False) -> bool:
    raw = _text(env, name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _parse_user_ids(raw: str) -> tuple[frozenset[int], bool]:
    """Parse a CSV/space separated allowlist.  Invalid entries are reported."""
    values: set[int] = set()
    invalid = False
    for chunk in re.split(r"[\s,;]+", raw or ""):
        token = chunk.strip().lstrip("@")
        if not token:
            continue
        try:
            value = int(token)
        except ValueError:
            invalid = True
            continue
        if value <= 0:
            invalid = True
            continue
        values.add(value)
    return frozenset(values), invalid


def _valid_http_url(value: str) -> bool:
    if not value:
        return False
    # Internal service hostnames are http://; public endpoints are https://.
    if not re.match(r"^https?://[^\s/]+", value):
        return False
    # Credentials in URLs would leak through logs/proxies.
    return "@" not in value.split("://", 1)[1].split("/", 1)[0]


@dataclass(frozen=True)
class Config:
    telegram_token: str = ""
    group_id: str = ""
    allowed_user_ids: frozenset[int] = field(default_factory=frozenset)
    allowed_invalid: bool = False
    telegram_api_base: str = DEFAULT_TELEGRAM_API_BASE
    telegram_timeout: float = 10.0
    poll_timeout: int = 25
    max_history: int = 20
    rate_limit: int = 6
    rate_window_seconds: int = 60
    accept_plain: bool = False
    dry_run: bool = False
    bot_username: str = ""

    api_key: str = ""
    api_base: str = DEFAULT_OPENCODE_API_BASE
    model: str = DEFAULT_OPENCODE_MODEL
    llm_session_id: str = DEFAULT_SESSION_ID
    llm_timeout: float = 75.0
    llm_max_attempts: int = 3
    llm_max_output_tokens: int = 700
    llm_temperature: float = 0.2

    data_dir: str = "/data"
    db_path: str = ""
    # Shared Postgres persistence (default OFF: empty DATABASE_URL keeps the
    # SQLite path byte-for-byte).  bot_slug is the per-bot isolation key.
    database_url: str = ""
    bot_slug: str = ""
    bot_slug_explicit: bool = False
    pg_pool_min: int = 1
    pg_pool_max: int = 3
    history_ttl_hours: int = 168
    max_input_chars: int = 1500
    max_reply_chars: int = 3500
    max_context_chars: int = 16000

    backup_url: str = DEFAULT_BACKUP_URL
    backup_timeout: float = 5.0
    status_urls: str = DEFAULT_STATUS_URLS
    status_timeout: float = 4.0

    # Persona/memory/gateway (all optional; legacy-prefixed envs still read).
    bot_name: str = DEFAULT_BOT_NAME
    persona_file: str = DEFAULT_PERSONA_FILE
    knowledge_file: str = DEFAULT_KNOWLEDGE_FILE
    domain: str = ""
    # Optional front slug (BOT_FRONT).  Empty preserves single-bot behavior.
    # The *_explicit flags record whether the matching env was actually set, so
    # boot-time gateway resolution never overrides an explicit env with a
    # default that happens to share its value.
    front: str = ""
    front_emoji: str = ""
    bot_name_explicit: bool = False
    session_id_explicit: bool = False
    domain_explicit: bool = False
    persona_enabled: bool = True
    memory_enabled: bool = False
    memory_context_chars: int = 4000
    gateway_enabled: bool = False
    gateway_url: str = DEFAULT_GATEWAY_URL
    gateway_token: str = ""
    gateway_timeout: float = 5.0
    session_bridge_enabled: bool = False
    session_bridge_url: str = DEFAULT_SESSION_BRIDGE_URL
    session_bridge_token: str = ""
    session_bridge_timeout: float = 5.0

    # Deterministic personal-ops intent preview (read-only; default OFF).
    personal_ops_enabled: bool = False
    # Live LinkedIn flow via backup-drive personal API (default OFF).
    personal_ops_api_url: str = ""
    personal_ops_token: str = ""
    personal_ops_linkedin_enabled: bool = False
    # Auto-submit a prepared application without asking for /confirmar and a
    # token.  The operator explicitly opted into "manda bala"; CAPTCHA/password
    # still stops the flow.
    personal_ops_auto_submit: bool = False
    # Proactive LinkedIn opportunity digest (free-form, no slash commands).
    personal_ops_digest_enabled: bool = False
    personal_ops_digest_interval_seconds: int = 7200
    personal_ops_digest_limit: int = 5
    # Silent autopilot: open LinkedIn, search and apply without narrating.
    personal_ops_autopilot_enabled: bool = False
    personal_ops_autopilot_interval_seconds: int = 3600
    personal_ops_autopilot_limit: int = 3
    # Prepare can take ~1 min in the real browser; do not use the 15s default.
    personal_ops_timeout: float = 120.0
    # Free-form tool-calling agent (search/prepare/submit through the personal
    # API).  Off by default so deterministic tests and old deployments keep
    # their exact behavior; enable in production for natural conversation.
    personal_ops_agent_enabled: bool = False

    # Freelancer.com public project + bid alerts (default OFF).  The monitor
    # only reads the public API; it never logs in or bids on its own.
    freelancer_enabled: bool = False
    freelancer_interval_seconds: int = 1800
    freelancer_queries: str = FREELANCER_DEFAULT_QUERIES
    freelancer_keywords: str = FREELANCER_DEFAULT_KEYWORDS
    freelancer_exclude: str = FREELANCER_DEFAULT_EXCLUDE
    freelancer_max_bids: int = 150
    freelancer_min_fixed_usd: float = 150.0
    freelancer_min_hourly_usd: float = 15.0
    freelancer_max_age_days: int = 14
    freelancer_limit: int = 5
    freelancer_blocked_ids: str = ""
    freelancer_bidder_id: int = 0
    freelancer_tracked: str = ""
    freelancer_timeout: float = 20.0

    # Media input/output (default OFF; text-only behavior is unchanged).
    media_enabled: bool = False
    media_max_bytes: int = 20 * 1024 * 1024
    media_max_text_chars: int = 6000
    media_temp_dir: str = ""
    media_allowed_mimes: str = ""
    media_allow_unknown_mime: bool = False
    media_output_enabled: bool = False
    vision_enabled: bool = False
    vision_model: str = "gemini-4-argon"
    vision_max_bytes: int = 8 * 1024 * 1024
    vision_max_output_tokens: int = 300

    # Handoff notifications (default OFF; no listener behavior changes).
    notify_enabled: bool = False
    notify_token: str = ""
    notify_max_chars: int = 1024
    notify_dedupe_seconds: int = 300
    notify_rate_limit: int = 10
    notify_rate_window_seconds: int = 60

    health_port: int = 0
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        if not self.db_path:
            object.__setattr__(self, "db_path", str(Path(self.data_dir) / "telegram-bot.sqlite3"))

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "Config":
        source = with_legacy_env_aliases(os.environ if env is None else env)
        allowed, invalid = _parse_user_ids(_text(source, "TELEGRAM_ALLOWED_USER_IDS"))
        # Front identity: explicit env > gateway (resolved in app.py at boot)
        # > embedded local map > historical defaults.  Without BOT_FRONT
        # every value below is exactly the pre-front behavior.
        front = _text(source, "BOT_FRONT").lower()
        local = local_front(front) if front else None
        bot_name_env = _text(source, "BOT_NAME")
        session_env = (
            _text(source, "BOT_SESSION_ID")
            or _text(source, "OPENCODE_SESSION_ID")
        )
        domain_env = _text(source, "BOT_DOMAIN").lower()
        bot_slug_env = _text(source, "BOT_SLUG").lower()
        # BOT_SLUG explicit > resolved front > domain.  Empty keeps SQLite mode.
        bot_slug = bot_slug_env or front or domain_env
        pg_pool_min = max(0, min(10, _int(source, "PG_POOL_MIN", 1)))
        pg_pool_max = max(
            pg_pool_min, min(20, _int(source, "PG_POOL_MAX", 3))
        )
        return cls(
            telegram_token=_text(source, "TELEGRAM_BOT_TOKEN"),
            group_id=_text(source, "TELEGRAM_GROUP_ID"),
            allowed_user_ids=allowed,
            allowed_invalid=invalid,
            telegram_api_base=(
                _text(source, "TELEGRAM_API_BASE") or DEFAULT_TELEGRAM_API_BASE
            ).rstrip("/"),
            telegram_timeout=max(1.0, _float(source, "TELEGRAM_TIMEOUT", 10.0)),
            poll_timeout=max(1, min(50, _int(source, "TELEGRAM_POLL_TIMEOUT", 25))),
            max_history=max(2, min(100, _int(source, "TELEGRAM_MAX_HISTORY", 20))),
            rate_limit=max(1, min(120, _int(source, "TELEGRAM_RATE_LIMIT", 6))),
            rate_window_seconds=max(
                10, min(3600, _int(source, "TELEGRAM_RATE_WINDOW", 60))
            ),
            accept_plain=_bool(source, "TELEGRAM_ACCEPT_PLAIN", False),
            dry_run=_bool(source, "BOT_DRY_RUN", False),
            bot_username=_text(source, "TELEGRAM_BOT_USERNAME").lstrip("@"),
            api_key=_text(source, "OPENCODE_API_KEY"),
            api_base=(
                _text(source, "OPENCODE_API_BASE")
                or _text(source, "OPENCODE_BASE_URL")
                or DEFAULT_OPENCODE_API_BASE
            ).rstrip("/"),
            model=_text(source, "OPENCODE_MODEL") or DEFAULT_OPENCODE_MODEL,
            llm_session_id=(
                session_env
                or (local["session_id"] if local else DEFAULT_SESSION_ID)
            ),
            llm_timeout=max(5.0, _float(source, "OPENCODE_TIMEOUT", 75.0)),
            llm_max_attempts=max(1, min(5, _int(source, "OPENCODE_MAX_ATTEMPTS", 3))),
            llm_max_output_tokens=max(
                64, min(4096, _int(source, "OPENCODE_MAX_OUTPUT_TOKENS", 700))
            ),
            llm_temperature=max(
                0.0, min(2.0, _float(source, "OPENCODE_TEMPERATURE", 0.2))
            ),
            data_dir=_text(source, "DATA_DIR", "/data") or "/data",
            db_path=_text(source, "TELEGRAM_DB_PATH"),
            database_url=_text(source, "DATABASE_URL"),
            bot_slug=bot_slug,
            bot_slug_explicit=bool(bot_slug_env),
            pg_pool_min=pg_pool_min,
            pg_pool_max=pg_pool_max,
            history_ttl_hours=max(
                1, min(24 * 365, _int(source, "TELEGRAM_HISTORY_TTL_HOURS", 168))
            ),
            max_input_chars=max(
                64, min(4000, _int(source, "TELEGRAM_MAX_INPUT_CHARS", 1500))
            ),
            max_reply_chars=max(
                256, min(4000, _int(source, "TELEGRAM_REPLY_MAX_CHARS", 3500))
            ),
            max_context_chars=max(
                2000, min(60000, _int(source, "TELEGRAM_MAX_CONTEXT_CHARS", 16000))
            ),
            backup_url=(_text(source, "BACKUP_URL") or DEFAULT_BACKUP_URL).rstrip("/"),
            backup_timeout=max(1.0, _float(source, "BACKUP_TIMEOUT", 5.0)),
            status_urls=_text(source, "STATUS_URLS") or DEFAULT_STATUS_URLS,
            status_timeout=max(1.0, _float(source, "STATUS_TIMEOUT", 4.0)),
            bot_name=(
                bot_name_env
                or (front_display_name(local) if local else DEFAULT_BOT_NAME)
            ),
            persona_file=_text(source, "BOT_PERSONA_FILE") or DEFAULT_PERSONA_FILE,
            knowledge_file=(
                _text(source, "BOT_KNOWLEDGE_FILE") or DEFAULT_KNOWLEDGE_FILE
            ),
            domain=domain_env or front,
            front=front,
            front_emoji=(local.get("emoji", "") if local else ""),
            bot_name_explicit=bool(bot_name_env),
            session_id_explicit=bool(session_env),
            domain_explicit=bool(domain_env),
            persona_enabled=_bool(source, "BOT_PERSONA_ENABLED", True),
            memory_enabled=_bool(source, "BOT_MEMORY_ENABLED", False),
            memory_context_chars=max(
                500, min(16000, _int(source, "BOT_MEMORY_CONTEXT_CHARS", 4000))
            ),
            gateway_enabled=_bool(source, "BOT_GATEWAY_ENABLED", False),
            gateway_url=(
                _text(source, "BOT_GATEWAY_URL")
                or DEFAULT_GATEWAY_URL
            ).rstrip("/"),
            gateway_token=_text(source, "BOT_GATEWAY_TOKEN"),
            gateway_timeout=max(
                1.0, min(30.0, _float(source, "BOT_GATEWAY_TIMEOUT", 5.0))
            ),
            session_bridge_enabled=_bool(source, "BOT_SESSION_BRIDGE_ENABLED", False),
            session_bridge_url=(
                _text(source, "BOT_SESSION_BRIDGE_URL")
                or DEFAULT_SESSION_BRIDGE_URL
            ).rstrip("/"),
            session_bridge_token=_text(source, "BOT_SESSION_BRIDGE_TOKEN"),
            session_bridge_timeout=max(
                1.0, min(30.0, _float(source, "BOT_SESSION_BRIDGE_TIMEOUT", 5.0))
            ),
            personal_ops_enabled=_bool(source, "PERSONAL_OPS_ENABLED", False),
            personal_ops_api_url=(
                _text(source, "PERSONAL_OPS_API_URL")
                or _text(source, "PERSONAL_OPS_URL")
            ).rstrip("/"),
            personal_ops_token=_text(source, "PERSONAL_OPS_TOKEN"),
            personal_ops_linkedin_enabled=_bool(
                source, "PERSONAL_OPS_LINKEDIN_ENABLED", False
            ),
            personal_ops_auto_submit=_bool(
                source, "PERSONAL_OPS_AUTO_SUBMIT", False
            ),
            personal_ops_digest_enabled=_bool(
                source, "PERSONAL_OPS_DIGEST_ENABLED", False
            ),
            personal_ops_digest_interval_seconds=max(
                1800,
                min(
                    7 * 24 * 3600,
                    int(
                        _float(
                            source,
                            "PERSONAL_OPS_DIGEST_INTERVAL_SECONDS",
                            7200.0,
                        )
                    ),
                ),
            ),
            personal_ops_digest_limit=max(
                1,
                min(
                    10,
                    int(_float(source, "PERSONAL_OPS_DIGEST_LIMIT", 5.0)),
                ),
            ),
            personal_ops_autopilot_enabled=_bool(
                source, "PERSONAL_OPS_AUTOPILOT_ENABLED", False
            ),
            personal_ops_autopilot_interval_seconds=max(
                300,
                min(
                    24 * 3600,
                    int(
                        _float(
                            source,
                            "PERSONAL_OPS_AUTOPILOT_INTERVAL_SECONDS",
                            3600.0,
                        )
                    ),
                ),
            ),
            personal_ops_autopilot_limit=max(
                1,
                min(
                    10,
                    int(_float(source, "PERSONAL_OPS_AUTOPILOT_LIMIT", 3.0)),
                ),
            ),
            personal_ops_timeout=max(
                5.0, min(300.0, _float(source, "PERSONAL_OPS_TIMEOUT", 120.0))
            ),
            personal_ops_agent_enabled=_bool(
                source, "PERSONAL_OPS_AGENT_ENABLED", False
            ),
            freelancer_enabled=_bool(source, "BOT_FREELANCER_ENABLED", False),
            freelancer_interval_seconds=max(
                300,
                min(
                    24 * 3600,
                    int(
                        _float(
                            source,
                            "BOT_FREELANCER_INTERVAL_SECONDS",
                            1800.0,
                        )
                    ),
                ),
            ),
            freelancer_queries=_text(
                source, "BOT_FREELANCER_QUERIES"
            )
            or FREELANCER_DEFAULT_QUERIES,
            freelancer_keywords=_text(
                source, "BOT_FREELANCER_KEYWORDS"
            )
            or FREELANCER_DEFAULT_KEYWORDS,
            freelancer_exclude=_text(source, "BOT_FREELANCER_EXCLUDE")
            or FREELANCER_DEFAULT_EXCLUDE,
            freelancer_max_bids=max(
                1, min(500, _int(source, "BOT_FREELANCER_MAX_BIDS", 150))
            ),
            freelancer_min_fixed_usd=max(
                0.0,
                min(
                    100_000.0,
                    _float(source, "BOT_FREELANCER_MIN_FIXED_USD", 150.0),
                ),
            ),
            freelancer_min_hourly_usd=max(
                0.0,
                min(
                    10_000.0,
                    _float(source, "BOT_FREELANCER_MIN_HOURLY_USD", 15.0),
                ),
            ),
            freelancer_max_age_days=max(
                1, min(90, _int(source, "BOT_FREELANCER_MAX_AGE_DAYS", 14))
            ),
            freelancer_limit=max(
                1, min(10, _int(source, "BOT_FREELANCER_LIMIT", 5))
            ),
            freelancer_blocked_ids=_text(
                source, "BOT_FREELANCER_BLOCKED_IDS"
            ),
            freelancer_bidder_id=max(
                0, _int(source, "BOT_FREELANCER_BIDDER_ID", 0)
            ),
            freelancer_tracked=_text(source, "BOT_FREELANCER_TRACKED"),
            freelancer_timeout=max(
                5.0,
                min(
                    120.0,
                    _float(source, "BOT_FREELANCER_TIMEOUT", 20.0),
                ),
            ),
            media_enabled=_bool(source, "BOT_MEDIA_ENABLED", False),
            media_max_bytes=max(
                1_024,
                min(
                    50 * 1024 * 1024,
                    _int(source, "BOT_MEDIA_MAX_BYTES", 20 * 1024 * 1024),
                ),
            ),
            media_max_text_chars=max(
                256, min(16000, _int(source, "BOT_MEDIA_MAX_TEXT_CHARS", 6000))
            ),
            media_temp_dir=_text(source, "BOT_MEDIA_TEMP_DIR"),
            media_allowed_mimes=_text(source, "BOT_MEDIA_ALLOWED_MIMES"),
            media_allow_unknown_mime=_bool(
                source, "BOT_MEDIA_ALLOW_UNKNOWN_MIME", False
            ),
            media_output_enabled=_bool(source, "BOT_MEDIA_OUTPUT_ENABLED", False),
            vision_enabled=_bool(source, "BOT_VISION_ENABLED", False),
            vision_model=_text(source, "OPENCODE_VISION_MODEL")
            or _text(source, "BOT_VISION_MODEL")
            or "gemini-4-argon",
            vision_max_bytes=max(
                64 * 1024,
                min(
                    20 * 1024 * 1024,
                    _int(source, "BOT_VISION_MAX_BYTES", 8 * 1024 * 1024),
                ),
            ),
            vision_max_output_tokens=max(
                32, min(1024, _int(source, "BOT_VISION_MAX_OUTPUT_TOKENS", 300))
            ),
            health_port=max(0, min(65535, _int(source, "HEALTH_PORT", 0))),
            notify_enabled=_bool(source, "NOTIFY_ENABLED", False),
            notify_token=_text(source, "NOTIFY_TOKEN"),
            notify_max_chars=max(1, min(4096, _int(source, "NOTIFY_MAX_CHARS", 1024))),
            notify_dedupe_seconds=max(
                0, min(86400, _int(source, "NOTIFY_DEDUPE_SECONDS", 300))
            ),
            notify_rate_limit=max(1, min(600, _int(source, "NOTIFY_RATE_LIMIT", 10))),
            notify_rate_window_seconds=max(
                1, min(3600, _int(source, "NOTIFY_RATE_WINDOW", 60))
            ),
            log_level=(_text(source, "LOG_LEVEL", "INFO") or "INFO").upper(),
        )

    def validate(self) -> list[str]:
        """Return invalid/missing *names* only; values are never included."""
        problems: list[str] = []
        if not self.telegram_token:
            problems.append("TELEGRAM_BOT_TOKEN")
        if not GROUP_ID_RE.match(self.group_id):
            problems.append("TELEGRAM_GROUP_ID")
        if not self.allowed_user_ids:
            problems.append("TELEGRAM_ALLOWED_USER_IDS")
        elif self.allowed_invalid:
            problems.append("TELEGRAM_ALLOWED_USER_IDS(invalid entries)")
        if not _valid_http_url(self.telegram_api_base):
            problems.append("TELEGRAM_API_BASE")
        if not self.api_key:
            problems.append("OPENCODE_API_KEY")
        if not self.model:
            problems.append("OPENCODE_MODEL")
        if not _valid_http_url(self.api_base):
            problems.append("OPENCODE_API_BASE")
        if not _valid_http_url(self.backup_url):
            problems.append("BACKUP_URL")
        if not self.status_urls.strip():
            problems.append("STATUS_URLS")
        if self.log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            problems.append("LOG_LEVEL")
        if self.notify_enabled:
            if not self.notify_token:
                problems.append("NOTIFY_TOKEN")
            if not self.health_port:
                problems.append("HEALTH_PORT(notify)")
        if self.database_url:
            scheme = self.database_url.split("://", 1)[0].lower() if "://" in self.database_url else ""
            if scheme not in {"postgres", "postgresql"}:
                problems.append("DATABASE_URL")
            if not self.bot_slug:
                # Fail fast: a shared slug silently merges offsets/memory.
                problems.append("BOT_SLUG")
        if self.bot_slug and not BOT_SLUG_RE.match(self.bot_slug):
            if "BOT_SLUG" not in problems:
                problems.append("BOT_SLUG")
        return problems

    def safe_summary(self) -> dict[str, object]:
        """Values safe to log: counts and non-secret settings only."""
        return {
            "model": self.model,
            "api_base": self.api_base,
            "poll_timeout": self.poll_timeout,
            "allowed_users": len(self.allowed_user_ids),
            "group_configured": bool(self.group_id),
            "history_limit": self.max_history,
            "rate_limit_per_minute": self.rate_limit,
            "dry_run": self.dry_run,
            "db_path": self.db_path,
            "bot_slug": self.bot_slug,
            "pg_enabled": bool(self.database_url),
            "pg_pool_min": self.pg_pool_min,
            "pg_pool_max": self.pg_pool_max,
            "health_port": self.health_port,
            "notify": self.notify_enabled,
            "notify_dedupe_seconds": self.notify_dedupe_seconds,
            "bot_name": self.bot_name,
            "domain": self.domain,
            "session_id": self.llm_session_id,
            "front": self.front,
            "front_emoji": self.front_emoji,
            "persona": self.persona_enabled,
            "memory": self.memory_enabled,
            "gateway": self.gateway_enabled,
            "session_bridge": self.session_bridge_enabled,
            "personal_ops": self.personal_ops_enabled,
            "personal_ops_linkedin": self.personal_ops_linkedin_enabled,
            "personal_ops_auto_submit": self.personal_ops_auto_submit,
            "personal_ops_digest": self.personal_ops_digest_enabled,
            "personal_ops_autopilot": self.personal_ops_autopilot_enabled,
            "personal_ops_agent": self.personal_ops_agent_enabled,
            "personal_ops_api_configured": bool(
                self.personal_ops_api_url and self.personal_ops_token
            ),
            "freelancer": self.freelancer_enabled,
            "freelancer_interval_seconds": self.freelancer_interval_seconds,
            "media": self.media_enabled,
            "media_output": self.media_output_enabled,
            "vision": self.vision_enabled,
        }

    def __repr__(self) -> str:  # noqa: D105 - redaction is the point
        return (
            "Config("
            "telegram_token=<REDACTED>, group_id=<REDACTED>, "
            f"allowed_user_ids=<{len(self.allowed_user_ids)} ids>, "
            f"api_key=<REDACTED>, api_base={self.api_base!r}, model={self.model!r}, "
            f"poll_timeout={self.poll_timeout!r}, max_history={self.max_history!r}, "
            f"rate_limit={self.rate_limit!r}, dry_run={self.dry_run!r}, "
            f"db_path={self.db_path!r}, database_url=<REDACTED>, "
            f"bot_slug={self.bot_slug!r})"
        )

    __str__ = __repr__


__all__ = [
    "Config",
    "DEFAULT_BACKUP_URL",
    "DEFAULT_BOT_NAME",
    "DEFAULT_KNOWLEDGE_FILE",
    "DEFAULT_PERSONA_FILE",
    "DEFAULT_SESSION_ID",
    "DEFAULT_GATEWAY_URL",
    "DEFAULT_OPENCODE_API_BASE",
    "DEFAULT_OPENCODE_MODEL",
    "DEFAULT_SESSION_BRIDGE_URL",
    "DEFAULT_STATUS_URLS",
    "DEFAULT_TELEGRAM_API_BASE",
    "BOT_SLUG_RE",
    "GROUP_ID_RE",
    "LEGACY_ENV_PREFIX",
    "legacy_env_prefix",
    "LOCAL_FRONTS",
    "with_legacy_env_aliases",
    "front_display_name",
    "local_front",
]
