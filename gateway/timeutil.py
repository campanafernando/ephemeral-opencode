"""Small time helpers shared by gateway modules (UTC, ISO-8601)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(value: datetime | None = None) -> str:
    moment = value or utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso(value: str) -> datetime:
    """Parse an ISO timestamp; naive values are treated as UTC."""
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def iso_after(seconds: int | float, *, now: datetime | None = None) -> str:
    return to_iso((now or utcnow()) + timedelta(seconds=max(0, int(seconds))))


def is_expired(expires_at: str, *, now: datetime | None = None) -> bool:
    return parse_iso(expires_at) <= (now or utcnow())
