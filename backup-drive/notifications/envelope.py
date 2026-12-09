"""Pure notification envelope schema for personal-ops producers.

Stdlib-only, no I/O, no framework imports. This module defines the single
additive envelope type that existing producers can migrate to later without
changing current delivery behavior.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Mapping

SCHEMA = "personal_ops.notify/v1"

ALLOWED_TAGS = frozenset({"OBS", "MON", "JOB", "FL", "APP", "MSG", "ACTION", "SYS"})
ALLOWED_SEVERITIES = frozenset({"info", "warn", "action", "critical"})

MAX_TITLE_LENGTH = 200
MAX_LINE_LENGTH = 1000
MAX_LINES = 20
MAX_SHORT_FIELD_LENGTH = 120
MAX_ID_LENGTH = 200

# Trivial secret/token markers. The envelope is metadata-only; free-form secrets
# must not be carried in routing/rendering fields.
_FORBIDDEN_SECRET_RE = re.compile(
    r"(Bearer\s+|bot\d+:[A-Za-z0-9_-]{10,}|\bsk-[A-Za-z0-9]{16,})",
    re.IGNORECASE,
)

_REQUIRED_FIELDS = frozenset(
    {
        "event_id",
        "ts",
        "front",
        "provider_id",
        "tag",
        "severity",
        "title",
    }
)
_OPTIONAL_FIELDS = frozenset(
    {
        "schema",
        "lines",
        "provider_tag",
        "dedupe_key",
        "cooldown_key",
        "budget_bucket",
        "action_required",
        "correlation_id",
    }
)
_ALLOWED_FIELDS = _REQUIRED_FIELDS | _OPTIONAL_FIELDS


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _contains_forbidden_secret(value: str) -> bool:
    return _FORBIDDEN_SECRET_RE.search(value) is not None


def _check_text(
    name: str,
    value: Any,
    *,
    max_length: int,
    required: bool = True,
    secret_scan: bool = True,
) -> str:
    if value is None:
        if required:
            raise ValueError(f"{name} is required")
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    normalized = value.strip()
    if required and not normalized:
        raise ValueError(f"{name} must not be empty")
    if len(value) > max_length:
        raise ValueError(f"{name} exceeds max length {max_length}")
    if secret_scan and _contains_forbidden_secret(value):
        raise ValueError(f"{name} contains forbidden secret-like content")
    return normalized if required else value


def _normalize_lines(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise ValueError("lines must be a sequence of strings")
    if len(value) > MAX_LINES:
        raise ValueError(f"lines exceeds max length {MAX_LINES}")
    out: list[str] = []
    for index, line in enumerate(value):
        if not isinstance(line, str):
            raise ValueError(f"lines[{index}] must be a string")
        if len(line) > MAX_LINE_LENGTH:
            raise ValueError(f"lines[{index}] exceeds max length {MAX_LINE_LENGTH}")
        if _contains_forbidden_secret(line):
            raise ValueError(f"lines[{index}] contains forbidden secret-like content")
        out.append(line)
    return tuple(out)


def _normalize_optional_text(
    name: str,
    value: Any,
    *,
    max_length: int = MAX_SHORT_FIELD_LENGTH,
) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{name} must not be empty when provided")
    if len(value) > max_length:
        raise ValueError(f"{name} exceeds max length {max_length}")
    if _contains_forbidden_secret(value):
        raise ValueError(f"{name} contains forbidden secret-like content")
    return normalized


def _derive_dedupe_key(*, front: str, provider_id: str, tag: str, event_id: str) -> str:
    # Deterministic and collision-resistant for the intended identity tuple.
    # event_id is required, so the default is stable per event and distinct
    # across events even when front/provider/tag match.
    return f"{front}:{provider_id}:{tag}:{event_id}"


@dataclass(frozen=True)
class NotificationEnvelope:
    """JSON-safe notification envelope.

    Required fields identify the event and routing category. Optional routing
    keys default to None except dedupe_key, which is derived deterministically
    from (front, provider_id, tag, event_id) when omitted.
    """

    event_id: str
    ts: str
    front: str
    provider_id: str
    tag: str
    severity: str
    title: str
    lines: tuple[str, ...] = ()
    provider_tag: str | None = None
    dedupe_key: str | None = None
    cooldown_key: str | None = None
    budget_bucket: str | None = None
    action_required: bool = False
    correlation_id: str | None = None
    schema: str = SCHEMA

    def __post_init__(self) -> None:
        schema = _check_text("schema", self.schema, max_length=64, secret_scan=False)
        if schema != SCHEMA:
            raise ValueError(f"schema must be {SCHEMA}")

        event_id = _check_text("event_id", self.event_id, max_length=MAX_ID_LENGTH)
        ts = _check_text("ts", self.ts, max_length=64, secret_scan=False)
        front = _check_text("front", self.front, max_length=MAX_SHORT_FIELD_LENGTH)
        provider_id = _check_text(
            "provider_id", self.provider_id, max_length=MAX_SHORT_FIELD_LENGTH
        )
        tag = _check_text("tag", self.tag, max_length=16, secret_scan=False).upper()
        if tag not in ALLOWED_TAGS:
            raise ValueError(f"tag must be one of {sorted(ALLOWED_TAGS)}")
        severity = _check_text(
            "severity", self.severity, max_length=16, secret_scan=False
        ).lower()
        if severity not in ALLOWED_SEVERITIES:
            raise ValueError(f"severity must be one of {sorted(ALLOWED_SEVERITIES)}")
        title = _check_text("title", self.title, max_length=MAX_TITLE_LENGTH)

        lines = _normalize_lines(self.lines)
        provider_tag = _normalize_optional_text("provider_tag", self.provider_tag)
        cooldown_key = _normalize_optional_text("cooldown_key", self.cooldown_key)
        budget_bucket = _normalize_optional_text("budget_bucket", self.budget_bucket)
        correlation_id = _normalize_optional_text(
            "correlation_id", self.correlation_id, max_length=MAX_ID_LENGTH
        )

        if not isinstance(self.action_required, bool):
            raise ValueError("action_required must be a boolean")

        dedupe_key = self.dedupe_key
        if dedupe_key is None:
            dedupe_key = _derive_dedupe_key(
                front=front, provider_id=provider_id, tag=tag, event_id=event_id
            )
        else:
            dedupe_key = _normalize_optional_text(
                "dedupe_key", dedupe_key, max_length=MAX_ID_LENGTH
            )

        object.__setattr__(self, "schema", schema)
        object.__setattr__(self, "event_id", event_id)
        object.__setattr__(self, "ts", ts)
        object.__setattr__(self, "front", front)
        object.__setattr__(self, "provider_id", provider_id)
        object.__setattr__(self, "tag", tag)
        object.__setattr__(self, "severity", severity)
        object.__setattr__(self, "title", title)
        object.__setattr__(self, "lines", lines)
        object.__setattr__(self, "provider_tag", provider_tag)
        object.__setattr__(self, "dedupe_key", dedupe_key)
        object.__setattr__(self, "cooldown_key", cooldown_key)
        object.__setattr__(self, "budget_bucket", budget_bucket)
        object.__setattr__(self, "correlation_id", correlation_id)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe plain dict with the schema field."""
        return {
            "schema": self.schema,
            "event_id": self.event_id,
            "ts": self.ts,
            "front": self.front,
            "provider_id": self.provider_id,
            "tag": self.tag,
            "severity": self.severity,
            "title": self.title,
            "lines": list(self.lines),
            "provider_tag": self.provider_tag,
            "dedupe_key": self.dedupe_key,
            "cooldown_key": self.cooldown_key,
            "budget_bucket": self.budget_bucket,
            "action_required": self.action_required,
            "correlation_id": self.correlation_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "NotificationEnvelope":
        """Build an envelope from a strict dict/mapping.

        Unknown keys fail closed to prevent silent schema drift.
        """
        if not isinstance(data, Mapping):
            raise ValueError("envelope payload must be a mapping")
        unknown = set(data.keys()) - _ALLOWED_FIELDS
        if unknown:
            raise ValueError(f"unknown envelope fields: {sorted(unknown)}")
        missing = _REQUIRED_FIELDS - set(data.keys())
        if missing:
            raise ValueError(f"missing envelope fields: {sorted(missing)}")

        payload = dict(data)
        lines = payload.get("lines")
        if lines is not None:
            if isinstance(lines, (str, bytes)) or not isinstance(lines, (list, tuple)):
                raise ValueError("lines must be a sequence of strings")
            payload["lines"] = tuple(lines)
        return cls(**payload)

    def render_subject(self) -> str:
        """Deterministic subject line for human-facing channels."""
        return f"[{self.tag}] {self.title}"


__all__ = [
    "ALLOWED_SEVERITIES",
    "ALLOWED_TAGS",
    "MAX_ID_LENGTH",
    "MAX_LINES",
    "MAX_LINE_LENGTH",
    "MAX_SHORT_FIELD_LENGTH",
    "MAX_TITLE_LENGTH",
    "NotificationEnvelope",
    "SCHEMA",
]
