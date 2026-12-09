"""SourceProvider for the ``opencode-backup`` service.

Talks to the Node service in ``/tmp/backup-service-workspace/server.js``:

  GET    /workspace/snapshots   -> {"snapshots": [{id, created_at, size, sha256, note}]}
  GET    /workspace/latest      -> tar.gz bytes + x-workspace-* headers
  GET    /workspace/:id         -> tar.gz bytes + x-workspace-* headers
  DELETE /workspace/:id         -> 200 ok | 409 refusing to delete latest

Auth: ``Authorization: Bearer <BACKUP_TOKEN>`` (never logged).

Hard guarantee on our side: :meth:`delete_workspace` **refuses to delete the
latest snapshot** (re-checks server state) and surfaces the server's 409
latest-protection as :class:`SourceDeleteError`.  It is only ever called by
tasks AFTER destination verification.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx

from core.exceptions import SourceDeleteError, SourceError
from core.interfaces import SourceProvider, pick_latest
from core.models import DownloadedArtifact, ProviderInfo, SnapshotMeta, parse_iso8601
from core.redact import redact

log = logging.getLogger("backup_drive.source.opencode_backup")


def _parse_snapshot(raw: dict[str, Any]) -> SnapshotMeta:
    created = raw.get("created_at") or raw.get("createdAt") or raw.get("created")
    if isinstance(created, str):
        created_at = parse_iso8601(created)
    elif isinstance(created, (int, float)):
        created_at = datetime.fromtimestamp(created / (1000 if created > 1e12 else 1), tz=timezone.utc)
    else:
        created_at = datetime.now(timezone.utc)
    sid = raw.get("id", raw.get("snapshot_id"))
    return SnapshotMeta(
        snapshot_id=str(sid),
        created_at=created_at,
        size=int(raw.get("size") or 0),
        sha256=(raw.get("sha256") or raw.get("sha_256") or None),
        note=raw.get("note"),
        filename=raw.get("filename"),
        extra={k: v for k, v in raw.items() if k not in {"id", "created_at", "size", "sha256", "note", "filename"}},
    )


class HttpOpencodeBackupSource(SourceProvider):
    """httpx-backed source.  Pass ``client`` to inject a mock for tests."""

    name = "opencode_backup"

    def __init__(
        self,
        base_url: str,
        token: str = "",
        *,
        client: Optional[httpx.Client] = None,
        timeout_seconds: float = 60.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout_seconds),
            headers=self._auth_headers(),
            follow_redirects=True,
        )

    # -- internals --------------------------------------------------------- #
    def _auth_headers(self) -> dict[str, str]:
        if self._token:
            return {"Authorization": f"Bearer {self._token}"}
        return {}

    def _request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        try:
            headers = dict(kw.pop("headers", {}) or {})
            headers.update(self._auth_headers())
            resp = self._client.request(method, f"{self.base_url}{path}", headers=headers, **kw)
        except httpx.HTTPError as exc:
            raise SourceError(redact(f"{method} {path} failed: {exc}")) from exc
        if resp.status_code >= 400:
            raise SourceError(redact(f"{method} {path} -> HTTP {resp.status_code}: {resp.text[:200]}"))
        return resp

    # -- SourceProvider ---------------------------------------------------- #
    def list_workspace_snapshots(self) -> list[SnapshotMeta]:
        resp = self._request("GET", "/workspace/snapshots")
        body = resp.json()
        rows = body.get("snapshots", body) if isinstance(body, dict) else body
        snaps = [_parse_snapshot(r) for r in rows]
        snaps.sort(key=lambda s: (s.created_at, s.snapshot_id), reverse=True)
        return snaps

    def download_workspace_latest(self, dest_path: Path) -> DownloadedArtifact:
        art = self._download("/workspace/latest", dest_path, None)
        # Attach latest meta for reporting only.  Integrity is checked against
        # the server's own headers (x-workspace-sha256 / content-length).
        try:
            latest = self.latest_workspace()
        except SourceError:
            latest = None
        if latest is not None and (art.source_id is None or str(latest.snapshot_id) == str(art.source_id)):
            art = DownloadedArtifact(
                local_path=art.local_path, filename=art.filename or (latest.filename or dest_path.name),
                size=art.size, sha256=art.sha256, source_id=art.source_id or latest.snapshot_id,
                server_sha256=art.server_sha256, server_size=art.server_size,
                created_at=latest.created_at, snapshot_meta=None,
            )
        return art

    def download_workspace(self, snapshot_id: str, dest_path: Path) -> DownloadedArtifact:
        sid = str(snapshot_id)
        meta: Optional[SnapshotMeta] = None
        try:
            for s in self.list_workspace_snapshots():
                if s.snapshot_id == sid:
                    meta = s
                    break
        except SourceError:
            meta = None
        art = self._download(f"/workspace/{sid}", dest_path, sid)
        return DownloadedArtifact(
            local_path=art.local_path, filename=art.filename or (meta.filename if meta else dest_path.name),
            size=art.size, sha256=art.sha256, source_id=art.source_id or sid,
            server_sha256=art.server_sha256 or (meta.sha256 if meta else None),
            server_size=art.server_size, created_at=meta.created_at if meta else art.created_at,
            snapshot_meta=meta,
        )

    def _download(self, path: str, dest_path: Path, source_id: Optional[str]) -> DownloadedArtifact:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        server_sha: Optional[str] = None
        server_size: Optional[int] = None
        filename = dest_path.name
        header_id = source_id
        try:
            with self._client.stream("GET", f"{self.base_url}{path}", headers=self._auth_headers()) as resp:
                if resp.status_code >= 400:
                    raise SourceError(redact(f"GET {path} -> HTTP {resp.status_code}"))
                h = resp.headers
                server_sha = h.get("x-workspace-sha256") or h.get("x-snapshot-sha256")
                header_id = h.get("x-workspace-id") or h.get("x-snapshot-id") or source_id
                clen = h.get("content-length")
                server_size = int(clen) if clen and clen.isdigit() else None
                filename = _filename_from_disposition(h.get("content-disposition")) or filename
                with open(dest_path, "wb") as fh:
                    for chunk in resp.iter_bytes(1024 * 256):
                        fh.write(chunk)
        except httpx.HTTPError as exc:
            raise SourceError(redact(f"GET {path} failed: {exc}")) from exc

        size = dest_path.stat().st_size
        sha256 = _sha256_file(dest_path)
        return DownloadedArtifact(
            local_path=dest_path,
            filename=filename,
            size=size,
            sha256=sha256,
            source_id=str(header_id) if header_id is not None else None,
            server_sha256=server_sha,
            server_size=server_size if server_size is not None else size,
            created_at=None,
            snapshot_meta=None,
        )

    def delete_workspace(self, snapshot_id: str) -> None:
        sid = str(snapshot_id)
        # Defence in depth: never delete the current latest snapshot.
        latest = pick_latest(self.list_workspace_snapshots())
        if latest is not None and sid == latest.snapshot_id:
            raise SourceDeleteError(redact(f"refusing to delete latest snapshot id={sid}"))
        path = f"/workspace/{sid}"
        try:
            resp = self._client.request("DELETE", f"{self.base_url}{path}", headers=self._auth_headers())
        except httpx.HTTPError as exc:
            raise SourceDeleteError(redact(f"DELETE {path} failed: {exc}")) from exc
        if resp.status_code == 409:
            raise SourceDeleteError(redact(f"source refused to delete id={sid}: {resp.text[:200]}"))
        if resp.status_code == 404:
            log.info("DELETE %s -> 404 (already gone)", path)
            return
        if resp.status_code >= 400:
            raise SourceDeleteError(redact(f"DELETE {path} -> HTTP {resp.status_code}: {resp.text[:200]}"))
        log.info("DELETE %s -> %d (source removed id=%s)", path, resp.status_code, sid)

    def healthcheck(self) -> bool:
        try:
            resp = self._client.get(f"{self.base_url}/health", timeout=5.0)
            return resp.status_code == 200
        except Exception:  # noqa: BLE001
            return False

    def describe(self) -> ProviderInfo:
        return ProviderInfo(kind="source", name=self.name, details={"base_url": self.base_url})

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


def _sha256_file(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _filename_from_disposition(disposition: Optional[str]) -> Optional[str]:
    if not disposition:
        return None
    for part in disposition.split(";"):
        part = part.strip()
        if part.lower().startswith("filename="):
            return part.split("=", 1)[1].strip().strip('"')
    return None
