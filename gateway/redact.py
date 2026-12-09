"""Deterministic redaction and remote-URL sanitisation.

The gateway must be safe to use from a chat bridge: file content, git output,
remote URLs and error messages are redacted before they leave an adapter.
This module is intentionally conservative and dependency-free.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit

EMAIL_PLACEHOLDER = "<EMAIL>"
PHONE_PLACEHOLDER = "<PHONE_E164>"

#: Telegram bot token embedded in a Bot API URL (``/bot<id>:<secret>/...``).
_TELEGRAM_TOKEN = re.compile(r"(?i)\bbot\d+:[A-Za-z0-9_-]{5,}\b")
#: Raw Telegram-style token (``<id>:<secret>``).
_TELEGRAM_RAW_TOKEN = re.compile(r"\b\d{5,}:[A-Za-z0-9_-]{20,}\b")
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<![\w@])(\+?\d[\d\s().-]{7,}\d)(?![\w@])")
_PHONE_CONTEXT = re.compile(
    r"(?i)(telefone|phone|fone|celular|whatsapp|contato|contact|numero|número|"
    r"msisdn|sender|remetente|participant|participante)"
)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)(authorization\s*[:=]\s*)(bearer\s+)?\S+"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-~+/=]{12,}"),
    re.compile(r"(?i)\b(x-api-key|x-cdp-token|x-webhook-secret|x-webhook-hmac)\b(\s*[:=]\s*)\"?[^\s\",}]+"),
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


def _phone_sub(match: re.Match[str], text: str) -> str:
    token = match.group(1)
    digits = re.sub(r"\D", "", token)
    if not 10 <= len(digits) <= 15:
        return token
    stripped = token.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", stripped):
        return token
    if re.fullmatch(r"\d{2}:\d{2}(?::\d{2})?", stripped):
        return token
    context = text[max(0, match.start() - 60) : match.start()]
    if stripped.startswith("+") or _PHONE_CONTEXT.search(context):
        return PHONE_PLACEHOLDER
    return token


def redact(value: object) -> str:
    """Return ``value`` as text with credentials, e-mails and phones scrubbed."""
    if value is None:
        return ""
    out = str(value)
    for pattern in _SECRET_PATTERNS:
        out = pattern.sub("[REDACTED]", out)
    out = _TELEGRAM_TOKEN.sub("[REDACTED]", out)
    out = _TELEGRAM_RAW_TOKEN.sub("[REDACTED]", out)
    out = _EMAIL.sub(EMAIL_PLACEHOLDER, out)
    out = _PHONE.sub(lambda m: _phone_sub(m, out), out)
    return out


def sanitize_remote_url(url: str | None) -> str | None:
    """Strip userinfo, query and fragment from a git remote URL.

    Supports ``https://``, ``ssh://``, ``git://`` and scp-like
    ``user@host:path``.  Unknown schemes are redacted and truncated.
    """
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
    """Redacted, length-bounded error text safe for logs/API responses."""
    return redact(value)[:limit]


__all__ = [
    "EMAIL_PLACEHOLDER",
    "PHONE_PLACEHOLDER",
    "redact",
    "safe_error",
    "sanitize_remote_url",
]
