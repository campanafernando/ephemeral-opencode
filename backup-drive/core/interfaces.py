"""Provider interfaces (ABCs).

The tasks in :mod:`tasks` depend **only** on these abstractions.  Concrete
adapters live in :mod:`providers` and are wired in :mod:`registry`.  Nothing
here imports Celery, FastAPI, rclone, httpx or any cloud SDK.

Four provider kinds:

* :class:`QueueProvider`      - the executor (default Celery/Redis; swappable,
                                e.g. RQ, Dramatiq, a fake in tests).
* :class:`DestinationProvider`- where backups are written (default Google
                                Drive via rclone; swappable, e.g. S3/R2,
                                Dropbox, OneDrive).
* :class:`SourceProvider`     - where state backups are read (default
                                ``opencode-backup`` HTTP service).
* :class:`ScheduleProvider`   - recurring triggers (default static schedules).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .models import (
    DownloadedArtifact,
    ProviderInfo,
    RemoteArtifact,
    Schedule,
    SnapshotMeta,
    VerificationResult,
)


class QueueProvider(ABC):
    """Executor abstraction.  The API only *enqueues*; workers execute."""

    name: str = "queue"

    @abstractmethod
    def enqueue(
        self,
        task: str,
        payload: Optional[Mapping[str, Any]] = None,
        *,
        queue: Optional[str] = None,
        countdown_seconds: Optional[float] = None,
    ) -> str:
        """Enqueue ``task`` with optional JSON-serializable ``payload``.

        Returns a job id.  Must not execute the task inline (that is the
        worker's job); a fake in tests may record it instead.
        """

    def healthcheck(self) -> bool:
        """Return True if the broker/queue is reachable.  Must not raise."""
        return True

    def describe(self) -> ProviderInfo:
        return ProviderInfo(kind="queue", name=self.name)


class DestinationProvider(ABC):
    """Where backup artifacts are stored.  Verification is part of the contract."""

    name: str = "destination"

    @abstractmethod
    def put(
        self,
        local_path: Path,
        remote_name: str,
        *,
        content_type: Optional[str] = None,
        meta: Optional[Mapping[str, Any]] = None,
    ) -> RemoteArtifact:
        """Upload ``local_path`` to ``remote_name`` (relative to the provider root).

        ``meta`` is stored as a sidecar so verification/idempotency works on
        any backend.  Returns the stored artifact reference.
        """

    @abstractmethod
    def info(self, remote_name: str) -> Optional[RemoteArtifact]:
        """Return remote artifact info, or None if it does not exist."""

    @abstractmethod
    def verify(
        self,
        remote_name: str,
        *,
        sha256: str,
        size: int,
    ) -> VerificationResult:
        """Verify remote object exists with exactly ``size`` bytes and SHA-256 ``sha256``.

        Implementations re-read the remote bytes (e.g. ``rclone copyto`` back)
        so verification does not trust a possibly-stale listing.  Must not
        raise for a missing/corrupt object - return ``ok=False``.
        """

    def find_by_sha256(self, sha256: str, *, folder: Optional[str] = None) -> Optional[RemoteArtifact]:
        """Best-effort lookup of an existing remote object by recorded SHA-256."""
        return None

    def delete(self, remote_name: str) -> None:
        """Delete a remote object.  Not used by the tasks; provided for completeness."""
        raise NotImplementedError

    def healthcheck(self) -> bool:
        """Return True if the destination is reachable.  Must not raise."""
        return True

    def describe(self) -> ProviderInfo:
        return ProviderInfo(kind="destination", name=self.name)


class SourceProvider(ABC):
    """Where state-only backups are read from."""

    name: str = "source"

    @abstractmethod
    def list_workspace_snapshots(self) -> Sequence[SnapshotMeta]:
        """List workspace snapshots.  Most recent first is preferred, not required."""

    @abstractmethod
    def download_workspace_latest(self, dest_path: Path) -> DownloadedArtifact:
        """Download the current ``/workspace/latest`` artifact to ``dest_path``."""

    @abstractmethod
    def download_workspace(self, snapshot_id: str, dest_path: Path) -> DownloadedArtifact:
        """Download snapshot ``snapshot_id`` (``GET /workspace/:id``) to ``dest_path``."""

    @abstractmethod
    def delete_workspace(self, snapshot_id: str) -> None:
        """Delete snapshot ``snapshot_id`` (``DELETE /workspace/:id``).

        Callers must only invoke this AFTER the artifact is verified at the
        destination.  Implementations must never delete the latest snapshot.
        """

    def latest_workspace(self) -> Optional[SnapshotMeta]:
        """Metadata of the latest snapshot, if known."""
        snaps = self.list_workspace_snapshots()
        return pick_latest(snaps)

    def healthcheck(self) -> bool:
        """Return True if the source is reachable.  Must not raise."""
        return True

    def describe(self) -> ProviderInfo:
        return ProviderInfo(kind="source", name=self.name)


class ScheduleProvider(ABC):
    """Supplies recurring schedules (cron / interval)."""

    name: str = "schedule"

    @abstractmethod
    def schedules(self) -> Sequence[Schedule]:
        """Return the configured schedules (enabled and disabled)."""

    def describe(self) -> ProviderInfo:
        return ProviderInfo(kind="schedule", name=self.name)


def pick_latest(snapshots: Sequence[SnapshotMeta]) -> Optional[SnapshotMeta]:
    """Return the 'latest' snapshot.  Numeric ids win; else newest created_at; else last."""
    if not snapshots:
        return None
    numeric = [s for s in snapshots if s.snapshot_id.isdigit()]
    if numeric:
        return max(numeric, key=lambda s: int(s.snapshot_id))
    dated = [s for s in snapshots if s.created_at is not None]
    if dated:
        return max(dated, key=lambda s: s.created_at)
    return snapshots[-1]
