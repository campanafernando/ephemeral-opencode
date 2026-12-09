"""Backup tasks.

This module is **framework-agnostic**: it imports nothing but
:mod:`core.interfaces`.  Tasks receive fully-constructed providers and work
identically with Celery, RQ, a fake queue, or direct calls in tests.  No
Celery import, no rclone, no FastAPI, no network setup here.

Two tasks:

* :func:`sync_latest_state_to_drive`
* :func:`archive_old_workspace_state`

Both operate on **state-only** backups (git manifest, diffs, small untracked
files, stashes, refs) produced by ``workspace-backup.mjs`` and served by the
``opencode-backup`` source service.  They never read or write outside the
providers they are given, never print secrets, and never delete a source
snapshot until the artifact has been re-uploaded AND verified at the
destination (SHA-256 + size).
"""

from __future__ import annotations

import hashlib
import logging
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from core.exceptions import IntegrityError, SourceDeleteError, VerificationError
from core.interfaces import DestinationProvider, SourceProvider, pick_latest
from core.models import (
    DownloadedArtifact,
    SnapshotMeta,
    TaskResult,
    VerificationResult,
    utcnow,
)
from core.redact import redact

log = logging.getLogger("backup_drive.tasks")

TASK_SYNC_LATEST = "sync_latest_state_to_drive"
TASK_ARCHIVE_OLD = "archive_old_workspace_state"

#: Names the API/queue accept.  ``POST /api/tasks/{name}/trigger`` uses these.
TASK_NAMES = (TASK_SYNC_LATEST, TASK_ARCHIVE_OLD)

DEFAULT_SYNC_REMOTE_FOLDER = "latest"
DEFAULT_ARCHIVE_REMOTE_FOLDER = "archive"
LATEST_REMOTE_NAME = "workspace-state-latest.tar.gz"

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_segment(value: str) -> str:
    return _UNSAFE.sub("-", value).strip("-.") or "unknown"


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


def _verify_download_integrity(artifact: DownloadedArtifact) -> None:
    """A downloaded artifact must match every hash/size the source reported."""
    problems: list[str] = []
    if artifact.server_sha256 and artifact.server_sha256.lower() != artifact.sha256.lower():
        problems.append(
            f"server sha256 {artifact.server_sha256} != local {artifact.sha256}"
        )
    if artifact.server_size is not None and int(artifact.server_size) != int(artifact.size):
        problems.append(f"server size {artifact.server_size} != local {artifact.size}")
    meta = artifact.snapshot_meta
    if meta is not None:
        if meta.sha256 and meta.sha256.lower() != artifact.sha256.lower():
            problems.append(f"snapshot sha256 {meta.sha256} != local {artifact.sha256}")
        if meta.size and int(meta.size) != int(artifact.size):
            problems.append(f"snapshot size {meta.size} != local {artifact.size}")
    if artifact.size < 0:
        problems.append("negative size")
    if problems:
        raise IntegrityError(redact("; ".join(problems)))


def _archive_remote_name(remote_folder: str, snapshot: SnapshotMeta, sha256: str) -> str:
    sid = _safe_segment(str(snapshot.snapshot_id))
    sha12 = sha256[:12] or "nohash"
    return f"{remote_folder}/workspace-{sid}-{sha12}.tar.gz"


def _meta_for(snapshot: Optional[SnapshotMeta], artifact: DownloadedArtifact, task: str) -> dict[str, Any]:
    return {
        "schema": "workspace-state-archive/v1",
        "task": task,
        "source_id": artifact.source_id,
        "source_filename": artifact.filename,
        "source_created_at": _iso(artifact.created_at),
        "source_sha256": snapshot.sha256 if snapshot else artifact.server_sha256,
        "sha256": artifact.sha256,
        "size": artifact.size,
        "content_type": "application/gzip",
        "archived_at": utcnow().isoformat(),
    }


def _already_stored(destination: DestinationProvider, remote_name: str, sha256: str, size: int) -> bool:
    """Idempotency: the SAME remote object exists, records matching SHA, and verifies."""
    try:
        existing = destination.info(remote_name)
    except Exception as exc:  # noqa: BLE001 - never let a probe break idempotency check
        log.warning("info(%s) failed during idempotency check: %s", remote_name, redact(exc))
        existing = None
    if existing is not None:
        if (existing.sha256 or "").lower() == sha256.lower() and (existing.size in (None, size)):
            try:
                # verify the SAME remote_name we would later verify
                if destination.verify(remote_name, sha256=sha256, size=size).ok:
                    return True
            except Exception as exc:  # noqa: BLE001
                log.warning("verify(%s) failed during idempotency check: %s", remote_name, redact(exc))
    return False


# --------------------------------------------------------------------------- #
# task: sync latest state -> destination
# --------------------------------------------------------------------------- #
def sync_latest_state_to_drive(
    source: SourceProvider,
    destination: DestinationProvider,
    *,
    remote_folder: str = DEFAULT_SYNC_REMOTE_FOLDER,
    remote_name: Optional[str] = None,
    dry_run: bool = False,
    now: Optional[datetime] = None,
) -> TaskResult:
    """Copy the current ``/workspace/latest`` state artifact to the destination.

    Steps:
      1. download ``/workspace/latest`` to a temp file;
      2. verify local SHA-256 + size against what the source reported;
      3. upload to ``<remote_folder>/<name>`` (+ sidecar metadata);
      4. re-read the destination object and verify SHA-256 + size;
      5. report.  **Idempotent by SHA-256**: if the destination already holds a
         verified object with identical SHA-256 + size, the upload is skipped.

    Never deletes anything.  Raises :class:`IntegrityError` if the download
    does not match the source's reported hash, or :class:`VerificationError`
    if the uploaded object fails verification.
    """
    started = (now or utcnow()).isoformat()
    task = TASK_SYNC_LATEST

    with tempfile.TemporaryDirectory(prefix="backup-drive-sync-") as tmp:
        local = Path(tmp) / "workspace-state-latest.tar.gz"
        artifact = source.download_workspace_latest(local)
        _verify_download_integrity(artifact)

        sha256 = artifact.sha256
        size = artifact.size
        target = f"{remote_folder.strip('/')}/{remote_name or LATEST_REMOTE_NAME}"

        log.info(
            "sync_latest_state_to_drive source=%s sha256=%s size=%d remote=%s dry_run=%s",
            artifact.source_id, sha256, size, target, dry_run,
        )

        already = _already_stored(destination, target, sha256, size) if not dry_run else False

        uploaded = False
        if not already and not dry_run:
            destination.put(
                artifact.local_path,
                target,
                content_type="application/gzip",
                meta=_meta_for(artifact.snapshot_meta, artifact, task),
            )
            uploaded = True

        if dry_run:
            verification = VerificationResult(
                ok=True, remote_name=target, expected_sha256=sha256,
                actual_sha256=None, expected_size=size, actual_size=None,
                detail="dry_run: nothing uploaded or verified",
            )
        else:
            verification = destination.verify(target, sha256=sha256, size=size)
            if not verification.ok:
                raise VerificationError(
                    redact(f"destination verification failed for {target}: {verification.detail}")
                )

    finished = utcnow().isoformat()
    return TaskResult(
        task=task,
        ok=True,
        dry_run=dry_run,
        started_at=started,
        finished_at=finished,
        data={
            "source_id": artifact.source_id,
            "source_created_at": _iso(artifact.created_at),
            "sha256": sha256,
            "size": size,
            "remote_name": verification.remote_name,
            "uploaded": uploaded,
            "skipped_idempotent": already,
            "verified": verification.ok,
            "verification": verification.to_dict(),
        },
    )


# --------------------------------------------------------------------------- #
# task: archive old workspace state -> destination, then remove from source
# --------------------------------------------------------------------------- #
def select_archive_candidates(
    snapshots: list[SnapshotMeta],
    *,
    now: datetime,
    max_age_days: float,
    retention: int = 0,
) -> list[SnapshotMeta]:
    """Pure selection logic (separately testable).

    Candidates are snapshots that are
      * **older than** ``max_age_days`` (strictly),
      * **not** the latest snapshot (never deleted),
    sorted oldest-first.  ``retention`` (>=0) caps how many are returned
    (per-run batch); ``0`` means no cap.  The latest snapshot is always
    excluded regardless of age.
    """
    if not snapshots:
        return []
    latest = pick_latest(snapshots)
    latest_id = latest.snapshot_id if latest else None
    threshold_seconds = max_age_days * 86400.0

    candidates = [
        s for s in snapshots
        if s.snapshot_id != latest_id
        and s.age_seconds_at(now) > threshold_seconds
    ]
    candidates.sort(key=lambda s: (s.created_at, s.snapshot_id))
    if retention and retention > 0:
        candidates = candidates[:retention]
    return candidates


def archive_old_workspace_state(
    source: SourceProvider,
    destination: DestinationProvider,
    *,
    max_age_days: float = 7.0,
    retention: Optional[int] = None,
    remote_folder: str = DEFAULT_ARCHIVE_REMOTE_FOLDER,
    now: Optional[datetime] = None,
    dry_run: bool = False,
) -> TaskResult:
    """Archive workspace snapshots older than ``max_age_days`` to the destination,
    and only then remove them from the source.

    Per selected snapshot, strictly in this order:
      1. download from source (``GET /workspace/:id``);
      2. verify local SHA-256 + size against source-reported values;
      3. upload to destination (idempotent by SHA-256; + sidecar meta);
      4. re-read destination object and verify SHA-256 + size;
      5. **only if verification succeeded**, ``DELETE /workspace/:id`` on source.

    Guarantees:
      * the **latest** snapshot is never selected and never deleted;
      * nothing is deleted from source if download integrity or destination
        verification fails (the snapshot is reported in ``failed``);
      * snapshots not selected are left untouched;
      * ``retention`` optionally caps snapshots archived+removed per run
        (None/0 = no cap); env ``WORKSPACE_RETENTION=14`` wires it in the
        Celery wrapper;
      * per-snapshot failures don't abort the rest; result.ok is False if any
        failed; nothing secret is logged.

    ``dry_run=True`` performs selection only (no upload, no verify, no delete).
    """
    started_dt = now or utcnow()
    started = started_dt.isoformat()
    task = TASK_ARCHIVE_OLD

    snapshots = list(source.list_workspace_snapshots())
    latest = pick_latest(snapshots)
    latest_id = latest.snapshot_id if latest else None
    cap = retention if (retention and retention > 0) else 0
    candidates = select_archive_candidates(
        snapshots, now=started_dt, max_age_days=max_age_days, retention=cap
    )

    log.info(
        "archive_old_workspace_state total=%d candidates=%d max_age_days=%s retention=%d latest_id=%s dry_run=%s",
        len(snapshots), len(candidates), max_age_days, retention, latest_id, dry_run,
    )

    archived: list[dict[str, Any]] = []
    deleted: list[str] = []
    failed: list[dict[str, Any]] = []

    if dry_run:
        return TaskResult(
            task=task, ok=True, dry_run=True, started_at=started, finished_at=utcnow().isoformat(),
            data={
                "max_age_days": max_age_days,
                "retention": retention,
                "latest_id": latest_id,
                "latest_preserved": True,
                "total_snapshots": len(snapshots),
                "selected": [s.snapshot_id for s in candidates],
                "selected_details": [
                    {
                        "snapshot_id": s.snapshot_id,
                        "created_at": _iso(s.created_at),
                        "size": s.size,
                        "sha256": s.sha256,
                        "age_days": round(s.age_seconds_at(started_dt) / 86400.0, 3),
                    }
                    for s in candidates
                ],
                "archived": [], "deleted": [], "failed": [],
            },
        )

    for snap in candidates:
        sid = snap.snapshot_id
        # Defence in depth: never touch latest.
        if sid == latest_id:
            log.warning("refusing to archive latest snapshot id=%s", sid)
            continue
        try:
            with tempfile.TemporaryDirectory(prefix="backup-drive-archive-") as tmp:
                local = Path(tmp) / f"workspace-{_safe_segment(sid)}.tar.gz"
                artifact = source.download_workspace(sid, local)
                _verify_download_integrity(artifact)  # raises IntegrityError -> no upload, no delete

                sha256 = artifact.sha256
                size = artifact.size
                remote_name = _archive_remote_name(remote_folder, snap, sha256)

                already = _already_stored(destination, remote_name, sha256, size)
                uploaded = False
                if not already:
                    destination.put(
                        artifact.local_path,
                        remote_name,
                        content_type="application/gzip",
                        meta=_meta_for(snap, artifact, task),
                    )
                    uploaded = True

                verification = destination.verify(remote_name, sha256=sha256, size=size)
                if not verification.ok:
                    raise VerificationError(
                        redact(f"destination verification failed for {remote_name}: {verification.detail}")
                    )

            # ---- verified at destination: only NOW remove from source ----
            # Defence in depth: re-list and re-confirm we are not deleting latest.
            current_latest = pick_latest(list(source.list_workspace_snapshots()))
            if sid == latest_id or (current_latest is not None and sid == current_latest.snapshot_id):
                raise SourceDeleteError(redact(f"refusing to delete latest snapshot id={sid}"))
            source.delete_workspace(sid)
            deleted.append(sid)

            archived.append({
                "snapshot_id": sid,
                "created_at": _iso(snap.created_at),
                "sha256": sha256,
                "size": size,
                "remote_name": remote_name,
                "uploaded": uploaded,
                "skipped_idempotent": already,
                "verified": True,
                "source_deleted": True,
            })
            log.info(
                "archived snapshot id=%s sha256=%s size=%d remote=%s uploaded=%s source_deleted=true",
                sid, sha256, size, remote_name, uploaded,
            )
        except Exception as exc:  # noqa: BLE001 - per-snapshot isolation; source NOT deleted
            failed.append({
                "snapshot_id": sid,
                "error": redact(f"{type(exc).__name__}: {exc}"),
                "source_deleted": sid in deleted,
            })
            log.error("failed to archive snapshot id=%s: %s", sid, redact(exc))

    ok = not failed
    return TaskResult(
        task=task,
        ok=ok,
        dry_run=False,
        started_at=started,
        finished_at=utcnow().isoformat(),
        data={
            "max_age_days": max_age_days,
            "retention": retention,
            "latest_id": latest_id,
            "latest_preserved": latest_id not in deleted,
            "total_snapshots": len(snapshots),
            "selected": [s.snapshot_id for s in candidates],
            "archived": archived,
            "deleted": deleted,
            "failed": failed,
        },
    )
