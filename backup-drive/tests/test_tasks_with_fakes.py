"""Tasks work with fakes - no Celery, no rclone, no network."""

from __future__ import annotations

import inspect
from datetime import timedelta

import pytest

import tasks
from core.exceptions import IntegrityError, VerificationError
from tasks import archive_old_workspace_state, select_archive_candidates, sync_latest_state_to_drive

from .fakes import FakeDestinationProvider, FakeSourceProvider, make_snapshot, utc


NOW = utc(2026, 6, 1)


# --------------------------------------------------------------------------- #
# structural: tasks.py depends only on interfaces
# --------------------------------------------------------------------------- #
def test_tasks_module_does_not_import_celery_or_rclone_or_fastapi():
    import ast

    src = inspect.getsource(tasks)
    tree = ast.parse(src)
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
            imported += [f"{node.module}.{a.name}" for a in node.names]
    blob = " ".join(imported).lower()
    for bad in ("celery", "rclone", "fastapi", "httpx", "redis", "providers", "subprocess"):
        assert bad not in blob, f"tasks.py must not import {bad!r}; imports={imported}"
    # only stdlib + core.* allowed
    for mod in imported:
        root = mod.split(".")[0]
        assert root in {"core", "hashlib", "logging", "re", "shutil", "tempfile", "datetime",
                        "pathlib", "typing", "__future__", ""} or root == "core", mod


def test_task_names():
    assert tasks.TASK_NAMES == ("sync_latest_state_to_drive", "archive_old_workspace_state")


# --------------------------------------------------------------------------- #
# sync_latest_state_to_drive
# --------------------------------------------------------------------------- #
def test_sync_latest_uploads_verifies_and_is_idempotent_by_sha():
    src = FakeSourceProvider(latest_bytes=b"hello-state")
    dst = FakeDestinationProvider()

    r1 = sync_latest_state_to_drive(src, dst)
    assert r1.ok and r1.task == "sync_latest_state_to_drive"
    assert r1.data["uploaded"] is True
    assert r1.data["verified"] is True
    assert r1.data["sha256"]  # sha256 of content
    assert r1.data["size"] == len(b"hello-state")
    remote = "latest/workspace-state-latest.tar.gz"
    assert r1.data["remote_name"] == remote
    assert dst.store[remote] == b"hello-state"
    # a verify call happened after put
    ops = [op for op, _ in dst.calls]
    assert ops.index("put") < len(ops) - 1 - ops[::-1].index("verify")

    # second run with identical content -> no second upload (idempotent by SHA)
    puts_before = dst.put_count()
    r2 = sync_latest_state_to_drive(src, dst)
    assert r2.ok
    assert r2.data["uploaded"] is False
    assert r2.data["skipped_idempotent"] is True
    assert dst.put_count() == puts_before

    # changed content -> uploads again
    src.latest_bytes = b"hello-state-v2"
    r3 = sync_latest_state_to_drive(src, dst)
    assert r3.data["uploaded"] is True
    assert dst.store[remote] == b"hello-state-v2"


def test_sync_latest_raises_on_download_integrity_mismatch():
    src = FakeSourceProvider(latest_bytes=b"hello-state", corrupt_downloads=True)
    dst = FakeDestinationProvider()
    with pytest.raises(IntegrityError):
        sync_latest_state_to_drive(src, dst)
    assert dst.put_count() == 0  # nothing uploaded on corrupt download


def test_sync_latest_raises_on_destination_verification_failure():
    src = FakeSourceProvider(latest_bytes=b"hello-state")
    dst = FakeDestinationProvider(fail_verification=True)
    with pytest.raises(VerificationError):
        sync_latest_state_to_drive(src, dst)


def test_sync_latest_dry_run():
    src = FakeSourceProvider(latest_bytes=b"hello-state")
    dst = FakeDestinationProvider()
    r = sync_latest_state_to_drive(src, dst, dry_run=True)
    assert r.ok and r.dry_run
    assert dst.put_count() == 0
    assert dst.store == {}


# --------------------------------------------------------------------------- #
# archive_old_workspace_state - selection
# --------------------------------------------------------------------------- #
def test_select_archive_candidates_age_and_latest():
    snaps = [
        make_snapshot("1", NOW - timedelta(days=30)),
        make_snapshot("2", NOW - timedelta(days=8)),
        make_snapshot("3", NOW - timedelta(days=6)),   # not old enough
        make_snapshot("4", NOW - timedelta(days=1)),
        make_snapshot("5", NOW - timedelta(days=100)),  # latest by id BUT old -> still excluded
    ]
    chosen = select_archive_candidates(snaps, now=NOW, max_age_days=7, retention=0)
    ids = [s.snapshot_id for s in chosen]
    assert "1" in ids and "2" in ids
    assert "3" not in ids and "4" not in ids
    assert "5" not in ids  # latest never selected
    # oldest first
    assert ids == sorted(ids, key=lambda i: [s for s in snaps if s.snapshot_id == i][0].created_at.timestamp())


def test_select_archive_candidates_retention_cap():
    snaps = [make_snapshot(str(i), NOW - timedelta(days=30 - i)) for i in range(1, 6)]
    # snapshot 5 is newest -> excluded; others old
    chosen = select_archive_candidates(snaps, now=NOW, max_age_days=1, retention=2)
    assert len(chosen) <= 2


def test_select_archive_candidates_never_selects_latest_even_if_only_snapshot():
    snaps = [make_snapshot("1", NOW - timedelta(days=365))]
    assert select_archive_candidates(snaps, now=NOW, max_age_days=7) == []


# --------------------------------------------------------------------------- #
# archive_old_workspace_state - safety ordering
# --------------------------------------------------------------------------- #
def _old_snap(sid, days, body=None):
    return make_snapshot(sid, NOW - timedelta(days=days))


def test_archive_deletes_only_after_upload_and_verification():
    # snapshot 1 old, snapshot 2 latest
    snaps = [make_snapshot("1", NOW - timedelta(days=10)), make_snapshot("2", NOW)]
    src = FakeSourceProvider(snaps, bodies={"1": b"old-state", "2": b"new-state"})
    dst = FakeDestinationProvider()

    result = archive_old_workspace_state(src, dst, max_age_days=7, retention=0, now=NOW)

    assert result.ok, result.data
    assert result.data["deleted"] == ["1"]
    assert src.deleted == ["1"]
    # ordering on destination: put happened, verify after put
    ops = [op for op, _ in dst.calls if op in ("put", "verify")]
    assert "put" in ops and "verify" in ops
    assert ops.index("put") < len(ops) - 1 - ops[::-1].index("verify")
    # source deletion happened after a successful verify (source called after verify)
    # destination has a copy before source delete
    remote = result.data["archived"][0]["remote_name"]
    assert dst.store[remote] == b"old-state"
    # latest preserved
    assert any(s.snapshot_id == "2" for s in src.snapshots)
    assert "2" not in src.deleted
    assert result.data["latest_preserved"] is True


def test_archive_never_deletes_when_verification_fails():
    snaps = [make_snapshot("1", NOW - timedelta(days=10)), make_snapshot("2", NOW)]
    src = FakeSourceProvider(snaps, bodies={"1": b"old-state", "2": b"new"})
    dst = FakeDestinationProvider(fail_verification=True)

    result = archive_old_workspace_state(src, dst, max_age_days=7, retention=0, now=NOW)

    assert not result.ok
    assert src.deleted == []                 # nothing removed from source
    assert result.data["deleted"] == []
    assert len(result.data["failed"]) == 1
    assert result.data["failed"][0]["snapshot_id"] == "1"
    assert result.data["failed"][0]["source_deleted"] is False
    # source untouched
    assert any(s.snapshot_id == "1" for s in src.snapshots)
    assert ("delete", "1") not in src.calls  # no DELETE call attempted


def test_archive_never_deletes_when_download_integrity_fails():
    snaps = [make_snapshot("1", NOW - timedelta(days=10)), make_snapshot("2", NOW)]
    src = FakeSourceProvider(snaps, bodies={"1": b"old-state", "2": b"new"}, corrupt_downloads=True)
    # latest (id=2) also "corrupt" but it's not selected; id=1 corrupt -> no upload/no delete
    dst = FakeDestinationProvider()

    result = archive_old_workspace_state(src, dst, max_age_days=7, retention=0, now=NOW)
    assert not result.ok
    assert src.deleted == []
    assert dst.put_count() == 0
    assert ("delete", "1") not in src.calls


def test_archive_never_deletes_when_upload_fails():
    class FailingDest(FakeDestinationProvider):
        def put(self, *a, **k):
            raise RuntimeError("upload boom")

    snaps = [make_snapshot("1", NOW - timedelta(days=10)), make_snapshot("2", NOW)]
    src = FakeSourceProvider(snaps, bodies={"1": b"x", "2": b"y"})
    dst = FailingDest()
    result = archive_old_workspace_state(src, dst, max_age_days=7, retention=0, now=NOW)
    assert not result.ok
    assert src.deleted == []
    assert ("delete", "1") not in src.calls


def test_archive_latest_is_preserved_even_if_old():
    # latest (id=99) is very old but must never be selected/deleted
    snaps = [
        make_snapshot("1", NOW - timedelta(days=10)),
        make_snapshot("99", NOW - timedelta(days=999)),
    ]
    # make id=99 the latest by id; it must still be excluded
    src = FakeSourceProvider(snaps, bodies={"1": b"a", "99": b"b"})
    dst = FakeDestinationProvider()
    result = archive_old_workspace_state(src, dst, max_age_days=7, retention=0, now=NOW)
    assert "99" not in src.deleted
    assert ("delete", "99") not in src.calls
    assert result.data["latest_id"] == "99"
    assert any(s.snapshot_id == "99" for s in src.snapshots)


def test_archive_ignores_recent_snapshots():
    snaps = [make_snapshot("1", NOW - timedelta(days=2)), make_snapshot("2", NOW)]
    src = FakeSourceProvider(snaps, bodies={"1": b"a", "2": b"b"})
    dst = FakeDestinationProvider()
    result = archive_old_workspace_state(src, dst, max_age_days=7, retention=0, now=NOW)
    assert result.ok
    assert result.data["selected"] == []
    assert src.deleted == []
    assert dst.put_count() == 0


def test_archive_idempotent_when_already_archived_remote():
    snaps = [make_snapshot("1", NOW - timedelta(days=10)), make_snapshot("2", NOW)]
    src = FakeSourceProvider(snaps, bodies={"1": b"old-state", "2": b"new"})
    dst = FakeDestinationProvider()
    # first run archives + deletes from source; re-add source snap to simulate retry
    r1 = archive_old_workspace_state(src, dst, max_age_days=7, retention=0, now=NOW)
    assert r1.data["archived"][0]["uploaded"] is True
    src.snapshots = [make_snapshot("1", NOW - timedelta(days=10)), make_snapshot("2", NOW)]
    puts_before = dst.put_count()
    r2 = archive_old_workspace_state(src, dst, max_age_days=7, retention=0, now=NOW)
    assert r2.ok
    assert dst.put_count() == puts_before  # no re-upload; verified existing
    assert r2.data["archived"][0]["skipped_idempotent"] is True
    assert src.deleted[-1] == "1"


def test_archive_per_snapshot_isolation():
    snaps = [
        make_snapshot("1", NOW - timedelta(days=10)),
        make_snapshot("2", NOW - timedelta(days=9)),
        make_snapshot("3", NOW),
    ]
    src = FakeSourceProvider(snaps, bodies={"1": b"a", "2": b"b", "3": b"c"})
    # destination fails verification only for snapshot 1's remote
    class SelectiveDest(FakeDestinationProvider):
        def verify(self, remote_name, *, sha256, size):
            if "-1-" in remote_name:
                from core.models import VerificationResult
                return VerificationResult(ok=False, remote_name=remote_name, expected_sha256=sha256,
                                          actual_sha256=None, expected_size=size, actual_size=None, detail="x")
            return super().verify(remote_name, sha256=sha256, size=size)

    dst = SelectiveDest()
    result = archive_old_workspace_state(src, dst, max_age_days=7, retention=0, now=NOW)
    assert not result.ok
    # snapshot 1 not deleted; snapshot 2 archived+deleted
    assert "1" not in src.deleted
    assert "2" in src.deleted


def test_archive_dry_run_selects_without_side_effects():
    snaps = [make_snapshot("1", NOW - timedelta(days=10)), make_snapshot("2", NOW)]
    src = FakeSourceProvider(snaps, bodies={"1": b"a", "2": b"b"})
    dst = FakeDestinationProvider()
    result = archive_old_workspace_state(src, dst, max_age_days=7, retention=0, now=NOW, dry_run=True)
    assert result.ok and result.dry_run
    assert result.data["selected"] == ["1"]
    assert src.deleted == [] and dst.put_count() == 0
    assert ("delete", "1") not in src.calls


def test_archive_respects_retention_batch():
    snaps = [make_snapshot(str(i), NOW - timedelta(days=20 + i)) for i in range(1, 10)] + [make_snapshot("99", NOW)]
    src = FakeSourceProvider(snaps, bodies={str(i): b"x" + bytes([i]) for i in range(1, 10)} | {"99": b"z"})
    dst = FakeDestinationProvider()
    result = archive_old_workspace_state(src, dst, max_age_days=7, retention=3, now=NOW)
    assert len(result.data["deleted"]) <= 3
