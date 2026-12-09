"""Server-side gateway contract for the backup-drive (P1a).

The build context of ``backup-drive`` does not include the root ``gateway/``
library, so this module duplicates only the small JSON contract needed by the
API/worker.  It is dependency-free (stdlib + ``redaction``) and is never
imported by ``tasks.py``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from redaction import redact, redact_payload as _redact_payload

GATEWAY_SCHEMA = "gateway/v1"
JOB_SCHEMA = "gateway/job/v1"
APPROVAL_SCHEMA = "gateway/approval/v1"
TASK_SCHEMA = "gateway/task/v1"

READ_SCOPES = frozenset(
    {
        "repo:read",
        "repo:diff",
        "docs:read",
        "session:list",
        "session:read",
        "session:handoff",
        "job:read",
        "event:read",
        "bridge:read",
    }
)
EXECUTE_SCOPES = frozenset(
    {
        "session:prompt",
        "session:create",
        "job:enqueue",
        "browser:job",
        "repo:write",
        "deploy",
        "shell",
    }
)
KNOWN_SCOPES = READ_SCOPES | EXECUTE_SCOPES
JOB_STATUSES = frozenset(
    {"queued", "running", "succeeded", "failed", "canceled", "needs_approval", "uncertain", "expired"}
)
TERMINAL_JOB_STATUSES = frozenset({"succeeded", "failed", "canceled", "uncertain", "expired"})

_PROJECT_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,127}$")
_IDEM_RE = re.compile(r"^[A-Za-z0-9._:-]{16,128}$")
_ACTOR_RE = re.compile(r"^[a-z0-9][a-z0-9:_-]{2,63}$")
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

MAX_BODY_BYTES = 131_072
MAX_PARAMS_BYTES = 16_384
MAX_RESULT_BYTES = 65_536
DEFAULT_JOB_TTL_SECONDS = 3_600
DEFAULT_APPROVAL_TTL_SECONDS = 300
DEFAULT_IDEMPOTENCY_TTL_SECONDS = 86_400
DEFAULT_PAYLOAD_TTL_SECONDS = 7_200
DEFAULT_EVENT_MAXLEN = 10_000


def _env(env: Mapping[str, str] | None = None) -> Mapping[str, str]:
    return os.environ if env is None else env


def _truthy(value: object, default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on", "y", "t"}


def gateway_enabled(env: Mapping[str, str] | None = None) -> bool:
    return _truthy(_env(env).get("GATEWAY_ENABLED"), False)


def gateway_read_only(env: Mapping[str, str] | None = None) -> bool:
    return _truthy(_env(env).get("GATEWAY_READ_ONLY"), True)


def gateway_api_token(env: Mapping[str, str] | None = None) -> str:
    source = _env(env)
    return (source.get("GATEWAY_API_TOKEN") or source.get("API_TOKEN") or "").strip()


def allowed_projects(env: Mapping[str, str] | None = None) -> frozenset[str]:
    raw = _env(env).get("GATEWAY_PROJECTS", "")
    return frozenset(item.strip() for item in raw.replace(";", ",").split(",") if item.strip())


def allowed_kinds(env: Mapping[str, str] | None = None) -> frozenset[str]:
    raw = _env(env).get("GATEWAY_KINDS", "repo_read")
    return frozenset(item.strip() for item in raw.replace(";", ",").split(",") if item.strip())


def token_matches(provided: str | None, expected: str | None) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(str(provided), str(expected))


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(value: datetime | None = None) -> str:
    moment = value or utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def iso_after(seconds: int | float, *, now: datetime | None = None) -> str:
    return to_iso((now or utcnow()) + timedelta(seconds=max(0, int(seconds))))


def parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def is_expired(value: str | None, *, now: datetime | None = None) -> bool:
    if not value:
        return False
    return parse_iso(value) <= (now or utcnow())


def new_id(prefix: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,15}", prefix):
        raise ValueError("invalid id prefix")
    return f"{prefix}_{secrets.token_hex(12)}"


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def request_hash(payload: Mapping[str, Any]) -> str:
    return sha256_text(canonical_json(payload))


def redact_payload(value: Any, depth: int = 0) -> Any:
    return _redact_payload(value, depth, max_string=MAX_RESULT_BYTES)


def safe_error(value: object, limit: int = 300) -> str:
    return redact(value)[:limit]


def clean_text(value: object, limit: int = 200) -> str:
    return CONTROL_RE.sub("", redact(value)).strip()[: max(1, limit)]


def validate_project_id(value: object) -> str | None:
    text = str(value or "").strip()
    if not text or ".." in text or text.startswith("/") or text.endswith("/") or "\\" in text:
        return None
    if not _PROJECT_RE.fullmatch(text):
        return None
    return text


def validate_scope(value: object) -> str | None:
    text = str(value or "").strip().lower()
    return text if text in KNOWN_SCOPES else None


def validate_kind(value: object) -> str | None:
    text = str(value or "").strip().lower()
    return text if text in {"repo_read", "session_prompt", "browser_job"} else None


def validate_session_id(value: object) -> str | None:
    text = str(value or "").strip()
    return text if text and _SESSION_RE.fullmatch(text) else None


def validate_idempotency_key(value: object) -> str | None:
    text = str(value or "").strip()
    return text if _IDEM_RE.fullmatch(text) else None


def validate_actor(value: object) -> str | None:
    text = str(value or "").strip()
    if not text or not _ACTOR_RE.fullmatch(text):
        return None
    if re.search(r"\d{10,}", text):
        return None
    return text


def validate_id(value: object) -> str | None:
    text = str(value or "").strip()
    return text if _ID_RE.fullmatch(text) else None


def safe_json_body(raw: bytes) -> dict[str, Any] | None:
    if not raw or len(raw) > MAX_BODY_BYTES:
        return None
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


__all__ = [
    "APPROVAL_SCHEMA",
    "DEFAULT_APPROVAL_TTL_SECONDS",
    "DEFAULT_EVENT_MAXLEN",
    "DEFAULT_IDEMPOTENCY_TTL_SECONDS",
    "DEFAULT_JOB_TTL_SECONDS",
    "DEFAULT_PAYLOAD_TTL_SECONDS",
    "EXECUTE_SCOPES",
    "GATEWAY_SCHEMA",
    "JOB_SCHEMA",
    "JOB_STATUSES",
    "KNOWN_SCOPES",
    "MAX_BODY_BYTES",
    "MAX_PARAMS_BYTES",
    "MAX_RESULT_BYTES",
    "READ_SCOPES",
    "TASK_SCHEMA",
    "TERMINAL_JOB_STATUSES",
    "allowed_kinds",
    "allowed_projects",
    "canonical_json",
    "clean_text",
    "gateway_api_token",
    "gateway_enabled",
    "gateway_read_only",
    "is_expired",
    "iso_after",
    "new_id",
    "parse_iso",
    "redact_payload",
    "request_hash",
    "safe_error",
    "safe_json_body",
    "sha256_text",
    "to_iso",
    "token_matches",
    "utcnow",
    "validate_actor",
    "validate_id",
    "validate_idempotency_key",
    "validate_kind",
    "validate_project_id",
    "validate_scope",
    "validate_session_id",
]
