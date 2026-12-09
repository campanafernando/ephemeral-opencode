"""HttpOpencodeBackupSource against a mocked HTTP transport (no real network)."""

from __future__ import annotations

import hashlib
import json

import httpx
import pytest

from core.exceptions import SourceDeleteError, SourceError
from providers.opencode_backup_source import HttpOpencodeBackupSource

BASE = "http://opencode-backup.test"

SNAPSHOTS = {
    "snapshots": [
        {"id": 3, "created_at": "2026-06-01T00:00:00.000Z", "size": 5, "sha256": hashlib.sha256(b"three").hexdigest(), "note": "state-only"},
        {"id": 2, "created_at": "2026-05-20T00:00:00.000Z", "size": 5, "sha256": hashlib.sha256(b"twoo!").hexdigest(), "note": None},
        {"id": 1, "created_at": "2026-05-10T00:00:00.000Z", "size": 3, "sha256": hashlib.sha256(b"one").hexdigest(), "note": None},
    ]
}


def make_source(handler, token="secret-token"):
    transport = httpx.MockTransport(handler)
    client = httpx.Client(base_url=BASE, transport=transport)
    return HttpOpencodeBackupSource(BASE, token, client=client)


def test_list_workspace_snapshots_parses_and_sorts():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer secret-token"
        assert request.url.path == "/workspace/snapshots"
        return httpx.Response(200, json=SNAPSHOTS)

    src = make_source(handler)
    snaps = src.list_workspace_snapshots()
    assert [s.snapshot_id for s in snaps] == ["3", "2", "1"]
    assert snaps[0].sha256 == hashlib.sha256(b"three").hexdigest()
    assert snaps[0].created_at.isoformat().startswith("2026-06-01")
    assert src.latest_workspace().snapshot_id == "3"


def test_download_workspace_verifies_server_headers(tmp_path):
    body = b"three"
    sha = hashlib.sha256(body).hexdigest()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/workspace/snapshots":
            return httpx.Response(200, json=SNAPSHOTS)
        if request.url.path == "/workspace/3":
            return httpx.Response(
                200, content=body,
                headers={
                    "content-type": "application/gzip",
                    "content-length": str(len(body)),
                    "x-workspace-id": "3",
                    "x-workspace-sha256": sha,
                    "content-disposition": 'attachment; filename="workspace-x.tar.gz"',
                },
            )
        return httpx.Response(404, json={"error": "not found"})

    src = make_source(handler)
    dest = tmp_path / "out.tar.gz"
    art = src.download_workspace("3", dest)
    assert art.sha256 == sha
    assert art.server_sha256 == sha
    assert art.size == len(body)
    assert art.server_size == len(body)
    assert art.source_id == "3"
    assert art.filename == "workspace-x.tar.gz"
    assert art.snapshot_meta is not None and art.snapshot_meta.snapshot_id == "3"
    assert dest.read_bytes() == body


def test_download_workspace_latest(tmp_path):
    body = b"three"
    sha = hashlib.sha256(body).hexdigest()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/workspace/snapshots":
            return httpx.Response(200, json=SNAPSHOTS)
        if request.url.path == "/workspace/latest":
            return httpx.Response(200, content=body, headers={"x-workspace-id": "3", "x-workspace-sha256": sha})
        return httpx.Response(404)

    src = make_source(handler)
    art = src.download_workspace_latest(tmp_path / "latest.tar.gz")
    assert art.sha256 == sha == art.server_sha256
    assert art.source_id == "3"


def test_delete_workspace_sends_delete_and_protects_latest():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path == "/workspace/snapshots":
            return httpx.Response(200, json=SNAPSHOTS)
        if request.method == "DELETE" and request.url.path == "/workspace/1":
            return httpx.Response(200, json={"ok": True, "id": 1})
        return httpx.Response(404)

    src = make_source(handler)
    src.delete_workspace("1")
    assert ("DELETE", "/workspace/1") in calls

    # deleting the latest id is refused client-side (and server would 409)
    with pytest.raises(SourceDeleteError):
        src.delete_workspace("3")


def test_delete_workspace_surfaces_server_409():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/workspace/snapshots":
            # server thinks id=1 is latest here to force 409 path
            return httpx.Response(200, json={"snapshots": [
                {"id": 1, "created_at": "2026-05-01T00:00:00.000Z", "size": 3, "sha256": "x", "note": None},
                {"id": 2, "created_at": "2026-06-01T00:00:00.000Z", "size": 3, "sha256": "y", "note": None},
            ]})
        if request.method == "DELETE":
            return httpx.Response(409, json={"error": "refusing to delete latest workspace snapshot"})
        return httpx.Response(404)

    src = make_source(handler)
    with pytest.raises(SourceDeleteError):
        src.delete_workspace("1")


def test_source_error_on_http_error_and_no_token_leak():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    src = make_source(handler, token="super-secret-token")
    with pytest.raises(SourceError) as ei:
        src.list_workspace_snapshots()
    assert "super-secret-token" not in str(ei.value)
