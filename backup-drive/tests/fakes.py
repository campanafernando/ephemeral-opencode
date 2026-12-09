"""Fake providers for testing tasks without Celery / rclone / network."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from core.interfaces import DestinationProvider, QueueProvider, ScheduleProvider, SourceProvider
from core.models import (
    DownloadedArtifact,
    ProviderInfo,
    RemoteArtifact,
    Schedule,
    SnapshotMeta,
    VerificationResult,
)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FakeQueueProvider(QueueProvider):
    name = "fake"

    def __init__(self) -> None:
        self.enqueued: list[dict[str, Any]] = []

    def enqueue(self, task, payload=None, *, queue=None, countdown_seconds=None) -> str:
        job_id = f"fake-{len(self.enqueued) + 1}"
        self.enqueued.append({
            "task": task, "payload": dict(payload or {}), "queue": queue,
            "countdown_seconds": countdown_seconds, "job_id": job_id,
        })
        return job_id

    def healthcheck(self) -> bool:
        return True

    def describe(self) -> ProviderInfo:
        return ProviderInfo(kind="queue", name=self.name, details={"enqueued": len(self.enqueued)})


class FakeDestinationProvider(DestinationProvider):
    """In-memory destination.  Records call order for assertions."""

    name = "fake"

    def __init__(self, *, fail_verification: bool = False, corrupt_on_put: bool = False) -> None:
        self.store: dict[str, bytes] = {}
        self.meta: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str]] = []          # (op, remote_name)
        self.fail_verification = fail_verification
        self.corrupt_on_put = corrupt_on_put

    def put(self, local_path, remote_name, *, content_type=None, meta=None) -> RemoteArtifact:
        data = Path(local_path).read_bytes()
        self.calls.append(("put", remote_name))
        self.store[remote_name] = data if not self.corrupt_on_put else data + b"CORRUPT"
        sha = _sha(data)
        rec = {"sha256": sha, "size": len(data), "content_type": content_type, "meta": dict(meta or {})}
        self.meta[remote_name] = rec
        return RemoteArtifact(remote_name=remote_name, size=len(data), sha256=sha, meta=rec)

    def info(self, remote_name) -> Optional[RemoteArtifact]:
        self.calls.append(("info", remote_name))
        if remote_name not in self.store:
            return None
        rec = self.meta.get(remote_name, {})
        return RemoteArtifact(remote_name=remote_name, size=len(self.store[remote_name]),
                              sha256=rec.get("sha256"), meta=rec)

    def verify(self, remote_name, *, sha256, size) -> VerificationResult:
        self.calls.append(("verify", remote_name))
        if self.fail_verification:
            return VerificationResult(ok=False, remote_name=remote_name, expected_sha256=sha256,
                                      actual_sha256=None, expected_size=size, actual_size=None,
                                      detail="forced failure (test)")
        data = self.store.get(remote_name)
        if data is None:
            return VerificationResult(ok=False, remote_name=remote_name, expected_sha256=sha256,
                                      actual_sha256=None, expected_size=size, actual_size=None, detail="missing")
        actual_sha = _sha(data)
        actual_size = len(data)
        ok = actual_sha == sha256.lower() and actual_size == size
        return VerificationResult(ok=ok, remote_name=remote_name, expected_sha256=sha256,
                                  actual_sha256=actual_sha, expected_size=size, actual_size=actual_size,
                                  detail="ok" if ok else "mismatch")

    def find_by_sha256(self, sha256, *, folder=None) -> Optional[RemoteArtifact]:
        for name, rec in self.meta.items():
            if rec.get("sha256", "").lower() == sha256.lower():
                return RemoteArtifact(remote_name=name, size=rec.get("size"), sha256=rec.get("sha256"), meta=rec)
        return None

    def delete(self, remote_name) -> None:
        self.calls.append(("delete", remote_name))
        self.store.pop(remote_name, None)

    def healthcheck(self) -> bool:
        return True

    # test helpers
    def put_count(self, remote_name: Optional[str] = None) -> int:
        return sum(1 for op, name in self.calls if op == "put" and (remote_name is None or name == remote_name))


class FakeSourceProvider(SourceProvider):
    """In-memory source with controllable snapshots; records deletions."""

    name = "fake"

    def __init__(
        self,
        snapshots: Optional[list[SnapshotMeta]] = None,
        *,
        latest_bytes: bytes = b"latest-state",
        bodies: Optional[Mapping[str, bytes]] = None,
        corrupt_downloads: bool = False,
    ) -> None:
        self.snapshots: list[SnapshotMeta] = list(snapshots or [])
        self.latest_bytes = latest_bytes
        self.bodies: dict[str, bytes] = dict(bodies or {})
        self.corrupt_downloads = corrupt_downloads
        self.deleted: list[str] = []
        self.calls: list[tuple[str, Optional[str]]] = []

    def list_workspace_snapshots(self) -> list[SnapshotMeta]:
        self.calls.append(("list", None))
        return list(self.snapshots)

    def _body_for(self, sid: Optional[str], snap: Optional[SnapshotMeta]) -> bytes:
        if sid and sid in self.bodies:
            return self.bodies[sid]
        return f"state-{sid or 'latest'}".encode()

    def download_workspace_latest(self, dest_path: Path) -> DownloadedArtifact:
        self.calls.append(("download_latest", None))
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        original = self.latest_bytes
        written = original + (b"X" if self.corrupt_downloads else b"")
        dest_path.write_bytes(written)
        snap = self.latest_workspace()
        sid = snap.snapshot_id if snap else None
        created = snap.created_at if snap else None
        # server-reported truth = original bytes; actual = written
        return DownloadedArtifact(
            local_path=dest_path, filename=dest_path.name, size=len(written), sha256=_sha(written),
            source_id=sid, server_sha256=_sha(original), server_size=len(original),
            created_at=created, snapshot_meta=None,
        )

    def download_workspace(self, snapshot_id, dest_path: Path) -> DownloadedArtifact:
        sid = str(snapshot_id)
        self.calls.append(("download", sid))
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        snap = next((s for s in self.snapshots if s.snapshot_id == sid), None)
        original = self._body_for(sid, snap)
        written = original + (b"X" if self.corrupt_downloads else b"")
        dest_path.write_bytes(written)
        # metadata reported by source (== server truth), NOT influenced by corrupt write
        meta = SnapshotMeta(
            snapshot_id=sid,
            created_at=snap.created_at if snap else datetime.now(timezone.utc),
            size=len(original), sha256=_sha(original),
            note=snap.note if snap else None, filename=snap.filename if snap else None,
        )
        return DownloadedArtifact(
            local_path=dest_path, filename=dest_path.name, size=len(written), sha256=_sha(written),
            source_id=sid, server_sha256=_sha(original), server_size=len(original),
            created_at=meta.created_at, snapshot_meta=meta,
        )

    def delete_workspace(self, snapshot_id) -> None:
        sid = str(snapshot_id)
        self.calls.append(("delete", sid))
        # mimic source latest-protection
        latest = self.latest_workspace()
        if latest is not None and sid == latest.snapshot_id:
            raise RuntimeError("refusing to delete latest workspace snapshot")
        self.deleted.append(sid)
        self.snapshots = [s for s in self.snapshots if s.snapshot_id != sid]

    def healthcheck(self) -> bool:
        return True

    def describe(self) -> ProviderInfo:
        return ProviderInfo(kind="source", name=self.name)


class FakeScheduleProvider(ScheduleProvider):
    name = "fake"

    def __init__(self, schedules: Optional[Sequence[Schedule]] = None) -> None:
        self._schedules = list(schedules or [])

    def schedules(self) -> list[Schedule]:
        return list(self._schedules)


def make_snapshot(sid: str, created_at: datetime, *, size: int = 100, sha256: Optional[str] = None,
                  note: Optional[str] = None) -> SnapshotMeta:
    return SnapshotMeta(snapshot_id=sid, created_at=created_at, size=size, sha256=sha256, note=note)


def utc(year=2026, month=1, day=1, hour=0, minute=0, second=0) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
