"""Unified redaction/sanitization superset for backup-drive and gateway callers.

Pipeline (ordered):
1. Telegram token forms (bot URL and raw token) are redacted first so token
   material is never partially matched by later rules.
2. Telegram chat-id values are scrubbed only when a chat-id key context is
   present, avoiding false positives on unrelated bare integers.
3. Known secret environment-variable values (runtime-only, never logged) are
   replaced when they are long enough to be unambiguous.
4. Secret/header/key patterns (auth, bearer, API keys, private keys, provider
   tokens) are redacted.
5. E-mail addresses are scrubbed.
6. WhatsApp group JIDs are stashed so phone scrubbing cannot mangle identifiers.
7. Phone-like numbers are scrubbed when they have phone context or E.164 form.
8. Stashed group JIDs are restored.

Why this module exists:
``backup-drive/core/redact.py`` and ``gateway/redact.py`` evolved separately.
This module merges protections from both (env-secret-by-value scrubbing, WAHA
group-id preservation, chat-id patterns, Telegram token/phone patterns, e-mail
scrubbing, and remote-URL sanitization) so callers can migrate incrementally
without losing coverage. Existing copies remain until a later migration wave.
"""

from __future__ import annotations

import os
import re
from typing import Any, Mapping
from urllib.parse import urlsplit, urlunsplit

EMAIL_PLACEHOLDER = "<EMAIL>"
PHONE_PLACEHOLDER = "<PHONE_E164>"
CHAT_ID_PLACEHOLDER = "<CHAT_ID>"
REDACTED_PLACEHOLDER = "[REDACTED]"

_TELEGRAM_BOT_TOKEN_PATTERN = re.compile(r"(?i)\bbot\d+:[A-Za-z0-9_-]{5,}\b")
_TELEGRAM_RAW_TOKEN_PATTERN = re.compile(r"\b\d{5,}:[A-Za-z0-9_-]{20,}\b")
_TELEGRAM_CHAT_ID_PATTERN = re.compile(
    r"(?i)("
    r"[\"']?(?:telegram[_\s-]?)?chat(?:[_\s-]?id)?[\"']?"
    r"(?:\s*:\s*\{\s*[\"']?id[\"']?)?"
    r"\s*[:=]\s*[\"']?"
    r")(?![\d-]+@g\.us)(-?\d{5,})"
)

_EMAIL_PATTERN = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")

_GROUP_ID_PATTERN = re.compile(r"(?<![\w@])\+?\d{10,}@g\.us\b")
_PHONE_PATTERN = re.compile(r"(?<![\w@])(\+?\d[\d\s().-]{7,}\d)(?![\w@])")
_PHONE_CONTEXT = re.compile(
    r"(?i)(telefone|phone|fone|celular|whatsapp|contato|contact|numero|número|msisdn|"
    r"sender|remetente|from|author|participant|participante|chat)"
)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
    ),
    re.compile(r"(?i)(authorization\s*[:=]\s*)(bearer\s+)?\S+"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-~+/=]+"),
    re.compile(
        r"(?i)\b(x-api-key|x-cdp-token|x-webhook-secret|x-webhook-hmac)\b"
        r"(\s*[:=]\s*)\"?[^\s\",}]+"
    ),
    re.compile(
        r"(?i)(token|secret|password|passwd|api[_-]?key|client[_-]?secret)"
        r"\"?\s*[:=]\s*\"?[^\s\",}]+"
    ),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),
    re.compile(r"\boc_sk_[A-Za-z0-9_-]{10,}\b"),
)

_SECRET_ENV_NAMES = [
    "BACKUP_TOKEN",
    "API_TOKEN",
    "PERSONAL_OPS_TOKEN",
    "REDIS_URL",
    "RCLONE_CONFIG_DRIVE_TOKEN",
    "RCLONE_CONFIG_DRIVE_CLIENT_SECRET",
    "RCLONE_CONFIG_DRIVE_CLIENT_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_ACCESS_KEY_ID",
    "WAHA_API_KEY",
    "WAHA_GROUP_ID",
    "WAHA_WEBHOOK_SECRET",
    "WAHA_WEBHOOK_HMAC_KEY",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "CDP_TOKEN",
    "BROWSER_CDP_TOKEN",
    "OPENCODE_SERVER_PASSWORD",
    "GATEWAY_API_TOKEN",
]
_SECRET_ENV_PREFIXES = ("PANEL_",)
_MIN_SECRET_ENV_VALUE_LENGTH = 4

_SENSITIVE_KEYS = {
    "token",
    "access_token",
    "refresh_token",
    "api_key",
    "apikey",
    "secret",
    "client_secret",
    "password",
    "passwd",
    "authorization",
    "nonce",
    "nonce_hash",
}


def _secret_env_values() -> list[str]:
    names = list(_SECRET_ENV_NAMES)
    names.extend(name for name in os.environ if name.startswith(_SECRET_ENV_PREFIXES))
    values: list[str] = []
    for name in set(names):
        value = os.environ.get(name)
        if value and len(value) >= _MIN_SECRET_ENV_VALUE_LENGTH:
            values.append(value)
    return sorted(values, key=len, reverse=True)


def _scrub_telegram_tokens(text: str) -> str:
    out = _TELEGRAM_BOT_TOKEN_PATTERN.sub(REDACTED_PLACEHOLDER, text)
    out = _TELEGRAM_RAW_TOKEN_PATTERN.sub(REDACTED_PLACEHOLDER, out)
    return out


def _scrub_telegram_chat_ids(text: str) -> str:
    return _TELEGRAM_CHAT_ID_PATTERN.sub(
        lambda match: f"{match.group(1)}{CHAT_ID_PLACEHOLDER}", text
    )


def _scrub_env_secret_values(text: str) -> str:
    out = text
    for value in _secret_env_values():
        out = out.replace(value, REDACTED_PLACEHOLDER)
    return out


def _scrub_secret_patterns(text: str) -> str:
    out = text
    for pattern in _SECRET_PATTERNS:
        if pattern.groups >= 2:
            out = pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED_PLACEHOLDER}", out)
        else:
            out = pattern.sub(REDACTED_PLACEHOLDER, out)
    return out


def _scrub_emails(text: str) -> str:
    return _EMAIL_PATTERN.sub(EMAIL_PLACEHOLDER, text)


def _is_date_or_time(token: str) -> bool:
    stripped = token.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", stripped):
        return True
    if re.fullmatch(r"\d{2}:\d{2}(?::\d{2})?", stripped):
        return True
    return False


def _phone_replacement(match: re.Match[str], text: str) -> str:
    token = match.group(1)
    digits = re.sub(r"\D", "", token)
    if not 10 <= len(digits) <= 15:
        return token
    if _is_date_or_time(token):
        return token
    context = text[max(0, match.start() - 60) : match.start()]
    if token.strip().startswith("+") or _PHONE_CONTEXT.search(context):
        return PHONE_PLACEHOLDER
    return token


def _stash_group_ids(text: str) -> tuple[str, list[str]]:
    groups: list[str] = []

    def _stash(match: re.Match[str]) -> str:
        groups.append(match.group(0))
        return f"\x00GROUP{len(groups) - 1}\x00"

    return _GROUP_ID_PATTERN.sub(_stash, text), groups


def _restore_group_ids(text: str, groups: list[str]) -> str:
    out = text
    for index, value in enumerate(groups):
        out = out.replace(f"\x00GROUP{index}\x00", value)
    return out


def _scrub_phones(text: str) -> str:
    return _PHONE_PATTERN.sub(lambda match: _phone_replacement(match, text), text)


def redact(value: object) -> str:
    """Return ``value`` as text with secrets, PII, and identifiers scrubbed."""
    if value is None:
        return ""
    out = str(value)
    out = _scrub_telegram_tokens(out)
    out = _scrub_telegram_chat_ids(out)
    out = _scrub_env_secret_values(out)
    out = _scrub_secret_patterns(out)
    out, groups = _stash_group_ids(out)
    out = _scrub_emails(out)
    out = _scrub_phones(out)
    out = _restore_group_ids(out, groups)
    return out


def _is_sensitive_key(key: str) -> bool:
    normalized = key.strip().lower().replace("-", "_")
    return normalized in _SENSITIVE_KEYS or normalized.endswith(("_token", "_secret", "_password"))


def redact_payload(value: Any, depth: int = 0, *, max_string: int = 65536) -> Any:
    """Deep-walk a JSON-like payload, redacting strings and sensitive keys."""
    if depth > 8:
        return "<TRUNCATED>"
    if isinstance(value, str):
        return redact(value)[:max_string]
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            result[name] = REDACTED_PLACEHOLDER if _is_sensitive_key(name) else redact_payload(
                item, depth + 1, max_string=max_string
            )
        return result
    if isinstance(value, (list, tuple)):
        return [redact_payload(item, depth + 1, max_string=max_string) for item in value]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return redact(value)[:max_string]


def sanitize_remote_url(url: str | None) -> str | None:
    """Strip userinfo, query, and fragment from a git remote URL."""
    if not url:
        return None
    raw = str(url).strip()
    if not raw:
        return None

    scp_like = re.match(r"^[^/@\s]+@([^:/\s]+):(.+)$", raw)
    if scp_like:
        host, path = scp_like.group(1), scp_like.group(2).lstrip("/")
        return f"ssh://{host}/{path}"[:500]

    try:
        parsed = urlsplit(raw)
    except ValueError:
        return redact(raw)[:500]

    scheme = (parsed.scheme or "").lower()
    if scheme in {"http", "https", "ssh", "git"}:
        host = parsed.hostname or ""
        if not host:
            return "<REMOTE>"
        try:
            port = f":{parsed.port}" if parsed.port else ""
        except ValueError:
            port = ""
        path = parsed.path or ""
        return urlunsplit((scheme, f"{host}{port}", path, "", ""))[:500]
    if scheme == "file":
        cleaned = raw.split("?", 1)[0].split("#", 1)[0]
        return cleaned[:500]
    return redact(raw)[:500]


def safe_error(value: object, limit: int = 500) -> str:
    """Return redacted, length-bounded error text safe for logs/responses."""
    return redact(value)[: max(1, limit)]


__all__ = [
    "CHAT_ID_PLACEHOLDER",
    "EMAIL_PLACEHOLDER",
    "PHONE_PLACEHOLDER",
    "REDACTED_PLACEHOLDER",
    "redact",
    "redact_payload",
    "safe_error",
    "sanitize_remote_url",
]
