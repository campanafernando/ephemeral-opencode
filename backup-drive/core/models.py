"""Shared data models.  Everything here is plain data, no framework types."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_aware(dt: datetime) -> datetime:
    """Treat naive datetimes as UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def parse_iso8601(value: str) -> datetime:
    """Parse an ISO-8601 timestamp (incl. trailing ``Z``) into an aware datetime."""
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return ensure_aware(datetime.fromisoformat(text))


@dataclass(frozen=True)
class SnapshotMeta:
    """Metadata for one workspace snapshot in the source (``opencode-backup``)."""

    snapshot_id: str
    created_at: datetime
    size: int
    sha256: Optional[str] = None
    note: Optional[str] = None
    filename: Optional[str] = None
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def age_seconds(self) -> float:
        return (utcnow() - ensure_aware(self.created_at)).total_seconds()

    def age_seconds_at(self, now: datetime) -> float:
        return (ensure_aware(now) - ensure_aware(self.created_at)).total_seconds()


@dataclass(frozen=True)
class DownloadedArtifact:
    """A snapshot downloaded to a local temp file, with locally verified hashes."""

    local_path: Path
    filename: str
    size: int
    sha256: str
    source_id: Optional[str] = None
    server_sha256: Optional[str] = None
    server_size: Optional[int] = None
    created_at: Optional[datetime] = None
    snapshot_meta: Optional[SnapshotMeta] = None


@dataclass(frozen=True)
class RemoteArtifact:
    """An object stored at the destination."""

    remote_name: str
    size: Optional[int] = None
    sha256: Optional[str] = None
    meta: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class VerificationResult:
    """Outcome of verifying a remote object against expected size + SHA-256."""

    ok: bool
    remote_name: str
    expected_sha256: str
    actual_sha256: Optional[str]
    expected_size: int
    actual_size: Optional[int]
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "remote_name": self.remote_name,
            "expected_sha256": self.expected_sha256,
            "actual_sha256": self.actual_sha256,
            "expected_size": self.expected_size,
            "actual_size": self.actual_size,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class Schedule:
    """A recurring trigger.  Exactly one of ``cron`` / ``interval_seconds`` is used."""

    name: str
    task: str
    cron: Optional[str] = None
    interval_seconds: Optional[float] = None
    payload: Mapping[str, Any] = field(default_factory=dict)
    timezone: str = "UTC"
    enabled: bool = True
    description: str = ""
    queue: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "task": self.task,
            "cron": self.cron,
            "interval_seconds": self.interval_seconds,
            "payload": dict(self.payload),
            "timezone": self.timezone,
            "enabled": self.enabled,
            "description": self.description,
            "queue": self.queue,
        }


@dataclass
class TaskResult:
    """Serializable result of a task.  Safe to put in logs / Celery results."""

    task: str
    ok: bool
    dry_run: bool = False
    started_at: str = ""
    finished_at: str = ""
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "ok": self.ok,
            "dry_run": self.dry_run,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "data": self.data,
        }


@dataclass(frozen=True)
class ProviderInfo:
    """Public, secret-free description of a provider."""

    kind: str          # "queue" | "destination" | "source" | "schedule"
    name: str          # implementation name, e.g. "celery"
    selected_as: Optional[str] = None
    details: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "name": self.name,
            "selected_as": self.selected_as,
            "details": dict(self.details),
        }
