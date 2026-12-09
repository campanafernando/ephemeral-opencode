"""DestinationProvider: Google Drive (or any rclone remote) via the ``rclone`` CLI.

Private Drive folder, e.g. ``backups/workspace`` under remote ``gdrive``.

* No secrets on the command line; rclone reads its own config/env
  (``RCLONE_CONFIG_DRIVE_*``) - we pass through the process environment and
  never print it.  We never log tokens.
* ``put`` uploads the object AND a ``<name>.meta.json`` sidecar
  (sha256/size/source meta) so verification + idempotency work on any backend.
* ``verify`` re-reads remote size (``rclone lsjson``) AND re-downloads the
  object to a temp file and re-hashes it locally - it does not trust a stale
  listing or the source's own checksum.
* ``find_by_sha256`` scans sidecars in a folder.

Swappable for S3/R2/Dropbox/OneDrive: the same rclone adapter works if
``RCLONE_REMOTE`` points at another configured remote; a native adapter just
implements :class:`core.interfaces.DestinationProvider`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Mapping, Optional

from core.exceptions import DestinationError
from core.interfaces import DestinationProvider
from core.models import ProviderInfo, RemoteArtifact, VerificationResult
from core.redact import redact

log = logging.getLogger("backup_drive.destination.gdrive")

_RCLONE_TIMEOUT = int(os.environ.get("RCLONE_TIMEOUT_SECONDS", "300"))
# The readiness probe must never block on a slow remote.  A short timeout keeps
# /ready responsive; the cache avoids hammering Drive when health is polled.
_HEALTHCHECK_TIMEOUT = float(os.environ.get("RCLONE_HEALTHCHECK_TIMEOUT_SECONDS", "5"))
_HEALTHCHECK_TTL = float(os.environ.get("RCLONE_HEALTHCHECK_TTL_SECONDS", "45"))
_HEALTHCHECK_FAILURE_TTL = float(
    os.environ.get("RCLONE_HEALTHCHECK_FAILURE_TTL_SECONDS", "10")
)
_HEALTHCHECK_CACHE: dict[tuple[str, str, str], tuple[float, bool]] = {}
_HEALTHCHECK_LOCK = threading.Lock()


def clear_healthcheck_cache() -> None:
    """Test/ops hook; never required in normal operation."""
    with _HEALTHCHECK_LOCK:
        _HEALTHCHECK_CACHE.clear()


class RcloneDestination(DestinationProvider):
    """Generic rclone-backed destination.  Subclassed by GDriveDestination."""

    name = "rclone"

    def __init__(
        self,
        remote: str = "gdrive",
        root_folder: str = "",
        *,
        rclone_binary: Optional[str] = None,
        extra_flags: Optional[list[str]] = None,
        env: Optional[Mapping[str, str]] = None,
    ) -> None:
        self.remote = remote.strip().rstrip(":")
        # strip TRAILING slash only; keep leading "/" (absolute local paths) intact
        self.root_folder = root_folder.strip().rstrip("/").replace("\\", "/")
        self.rclone_binary = rclone_binary or shutil.which("rclone") or "rclone"
        self.extra_flags = list(extra_flags or [])
        self._env = dict(env) if env is not None else None

    # -- rclone plumbing --------------------------------------------------- #
    def _remote_path(self, remote_name: str) -> str:
        rel = remote_name.strip("/").replace("\\", "/")
        parts = [p for p in (self.root_folder, rel) if p]
        return f"{self.remote}:" + "/".join(parts)

    def _root_remote(self) -> str:
        return f"{self.remote}:" + self.root_folder if self.root_folder else f"{self.remote}:"

    def _run(
        self,
        args: list[str],
        *,
        capture: bool = True,
        timeout: Optional[float] = None,
    ) -> subprocess.CompletedProcess:
        cmd = [self.rclone_binary, *args, *self.extra_flags]
        env = None
        if self._env is not None:
            env = {**os.environ, **self._env}
        # NOTE: never log full env / secrets.  Command contains no credentials.
        log.debug("rclone %s", " ".join(redact(a) for a in args))
        try:
            proc = subprocess.run(
                cmd,
                capture_output=capture,
                text=True,
                timeout=_RCLONE_TIMEOUT if timeout is None else max(0.1, float(timeout)),
                env=env,
                check=False,
            )
        except FileNotFoundError as exc:
            raise DestinationError("rclone binary not found; install rclone in the image") from exc
        except subprocess.TimeoutExpired as exc:
            raise DestinationError(redact(f"rclone timed out: {' '.join(args[:2])}")) from exc
        if proc.returncode != 0:
            stderr = redact((proc.stderr or "").strip()[-500:])
            raise DestinationError(redact(f"rclone {args[0]} failed rc={proc.returncode}: {stderr}"))
        return proc

    def _lsjson(self, remote_path: str) -> list[dict[str, Any]]:
        proc = self._run(["lsjson", remote_path, "--no-mimetype"])
        try:
            return json.loads(proc.stdout or "[]")
        except json.JSONDecodeError:
            return []

    # -- DestinationProvider ---------------------------------------------- #
    def put(
        self,
        local_path: Path,
        remote_name: str,
        *,
        content_type: Optional[str] = None,
        meta: Optional[Mapping[str, Any]] = None,
    ) -> RemoteArtifact:
        local_path = Path(local_path)
        if not local_path.is_file():
            raise DestinationError(f"local file not found: {local_path.name}")
        remote = self._remote_path(remote_name)
        # ensure parent folder exists (idempotent)
        parent = remote.rsplit("/", 1)[0]
        try:
            self._run(["mkdir", parent])
        except DestinationError:
            pass
        args = ["copyto", str(local_path), remote]
        if content_type:
            args += ["--header-upload", f"Content-Type: {content_type}"]
        self._run(args)
        sha256 = _sha256_file(local_path)
        size = local_path.stat().st_size
        record = {"sha256": sha256, "size": size, "content_type": content_type, "meta": dict(meta or {})}
        # sidecar metadata for verification + idempotency on any backend
        sidecar = remote + ".meta.json"
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump(record, tf)
            tf_path = tf.name
        try:
            self._run(["copyto", tf_path, sidecar])
        finally:
            try:
                os.unlink(tf_path)
            except OSError:
                pass
        log.info("put remote=%s size=%d sha256=%s", remote_name, size, sha256)
        return RemoteArtifact(remote_name=remote_name, size=size, sha256=sha256, meta=record)

    def info(self, remote_name: str) -> Optional[RemoteArtifact]:
        remote = self._remote_path(remote_name)
        try:
            entries = self._lsjson(remote)
        except DestinationError:
            return None
        entry = next((e for e in entries if not e.get("IsDir")), None)
        if entry is None:
            return None
        size = entry.get("Size")
        sha = None
        meta: dict[str, Any] = {}
        # read sidecar if present
        try:
            proc = self._run(["cat", remote + ".meta.json"])
            rec = json.loads(proc.stdout or "{}")
            sha = rec.get("sha256")
            meta = rec
        except (DestinationError, json.JSONDecodeError):
            sha = None
        return RemoteArtifact(remote_name=remote_name, size=size, sha256=sha, meta=meta)

    def verify(self, remote_name: str, *, sha256: str, size: int) -> VerificationResult:
        remote = self._remote_path(remote_name)
        expected_sha = sha256.lower()
        try:
            entries = self._lsjson(remote)
        except DestinationError as exc:
            return VerificationResult(ok=False, remote_name=remote_name, expected_sha256=sha256,
                                      actual_sha256=None, expected_size=size, actual_size=None,
                                      detail=redact(str(exc)))
        entry = next((e for e in entries if not e.get("IsDir")), None)
        if entry is None:
            return VerificationResult(ok=False, remote_name=remote_name, expected_sha256=sha256,
                                      actual_sha256=None, expected_size=size, actual_size=None,
                                      detail="remote object missing")
        actual_size = entry.get("Size")
        if actual_size is None or int(actual_size) != int(size):
            return VerificationResult(ok=False, remote_name=remote_name, expected_sha256=sha256,
                                      actual_sha256=None, expected_size=size, actual_size=actual_size,
                                      detail=f"size mismatch remote={actual_size} expected={size}")
        # re-download and re-hash locally; do not trust backend checksums
        with tempfile.TemporaryDirectory(prefix="backup-drive-verify-") as tmp:
            local = Path(tmp) / "object.bin"
            try:
                self._run(["copyto", remote, str(local)])
            except DestinationError as exc:
                return VerificationResult(ok=False, remote_name=remote_name, expected_sha256=sha256,
                                          actual_sha256=None, expected_size=size, actual_size=actual_size,
                                          detail=redact(str(exc)))
            if not local.is_file():
                return VerificationResult(ok=False, remote_name=remote_name, expected_sha256=sha256,
                                          actual_sha256=None, expected_size=size, actual_size=actual_size,
                                          detail="re-download produced no file")
            downloaded_size = local.stat().st_size
            actual_sha = _sha256_file(local)
        if downloaded_size != int(size):
            return VerificationResult(ok=False, remote_name=remote_name, expected_sha256=sha256,
                                      actual_sha256=actual_sha, expected_size=size, actual_size=downloaded_size,
                                      detail=f"re-download size mismatch {downloaded_size} != {size}")
        if actual_sha.lower() != expected_sha:
            return VerificationResult(ok=False, remote_name=remote_name, expected_sha256=sha256,
                                      actual_sha256=actual_sha, expected_size=size, actual_size=downloaded_size,
                                      detail="sha256 mismatch")
        return VerificationResult(ok=True, remote_name=remote_name, expected_sha256=sha256,
                                  actual_sha256=actual_sha, expected_size=size, actual_size=downloaded_size,
                                  detail="size + sha256 verified")

    def find_by_sha256(self, sha256: str, *, folder: Optional[str] = None) -> Optional[RemoteArtifact]:
        target = sha256.lower()
        root = self._remote_path(folder or "")
        try:
            proc = self._run(["lsf", root, "--recursive", "--files-only", "--include", "*.meta.json"])
        except DestinationError:
            return None
        for line in (proc.stdout or "").splitlines():
            name = line.strip()
            if not name:
                continue
            sidecar = name if name.endswith(".meta.json") else name + ".meta.json"
            try:
                cat = self._run(["cat", root.rstrip("/") + "/" + sidecar.lstrip("/")])
                rec = json.loads(cat.stdout or "{}")
            except (DestinationError, json.JSONDecodeError):
                continue
            if str(rec.get("sha256", "")).lower() == target:
                obj_name = sidecar[: -len(".meta.json")]
                obj_remote = root.rstrip("/") + "/" + obj_name.lstrip("/")
                # remote_name relative to provider root for callers
                prefix = f"{self.remote}:"
                full = obj_remote[len(prefix):] if obj_remote.startswith(prefix) else obj_remote
                full_norm = full.lstrip("/")
                root_norm = self.root_folder.lstrip("/").rstrip("/")
                if root_norm and full_norm.startswith(root_norm + "/"):
                    rel = full_norm[len(root_norm) + 1:]
                elif root_norm and full_norm == root_norm:
                    rel = ""
                else:
                    rel = full_norm
                return RemoteArtifact(remote_name=rel, size=rec.get("size"), sha256=rec.get("sha256"), meta=rec)
        return None

    def delete(self, remote_name: str) -> None:
        self._run(["deletefile", self._remote_path(remote_name)])

    def healthcheck(self) -> bool:
        key = (self.rclone_binary, self.remote, self.root_folder or "")
        now = time.monotonic()
        with _HEALTHCHECK_LOCK:
            cached = _HEALTHCHECK_CACHE.get(key)
            if cached is not None:
                age = now - cached[0]
                if age < (_HEALTHCHECK_TTL if cached[1] else _HEALTHCHECK_FAILURE_TTL):
                    return cached[1]
        try:
            self._run(
                ["lsd", self._root_remote(), "--max-depth", "1"],
                timeout=_HEALTHCHECK_TIMEOUT,
            )
            ok = True
        except Exception:  # noqa: BLE001 - readiness is best-effort
            ok = False
        with _HEALTHCHECK_LOCK:
            _HEALTHCHECK_CACHE[key] = (time.monotonic(), ok)
        return ok

    def describe(self) -> ProviderInfo:
        return ProviderInfo(
            kind="destination", name=self.name,
            details={"remote": self.remote, "root_folder": self.root_folder or "."},
        )


class GDriveDestination(RcloneDestination):
    """Google Drive via rclone.  Default remote ``gdrive``, folder ``backups/workspace``."""

    name = "gdrive"

    def __init__(
        self,
        remote: Optional[str] = None,
        root_folder: Optional[str] = None,
        *,
        rclone_binary: Optional[str] = None,
        env: Optional[Mapping[str, str]] = None,
    ) -> None:
        super().__init__(
            remote=remote or os.environ.get("RCLONE_REMOTE", "gdrive"),
            root_folder=root_folder if root_folder is not None else os.environ.get("GDRIVE_FOLDER", "backups/workspace"),
            rclone_binary=rclone_binary,
            env=env,
        )


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()
