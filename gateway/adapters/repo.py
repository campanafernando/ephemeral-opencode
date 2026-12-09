"""Read-only git and file adapter for a workspace project.

Every git invocation uses a fixed argv with ``shell=False`` and a timeout.  The
adapter never fetches, pulls, pushes, checks out, writes the index or executes
an arbitrary command.  ``git status``, ``git log`` and ``git diff --stat`` are
the only subcommands used.

The real workspace is owned by another user while the gateway often runs as
root; every command therefore passes ``-c safe.directory=<project path>`` so
git 2.39 does not fail with ``fatal: detected dubious ownership``.  The local
repository/global configuration is still respected (we deliberately do not set
``GIT_CONFIG_NOSYSTEM``).

Status semantics: a detached HEAD yields ``branch=None`` with ``head`` set; an
unborn HEAD yields ``head=None``/``last_commit=None`` and the current branch
name; a branch without upstream yields ``upstream=None`` and ``ahead/behind=0``.
File extensions are matched case-insensitively (``.MD`` is readable); symlinks
are followed only when their real path stays inside the project.  Files larger
than a hard multiple of ``max_read_bytes`` raise :class:`FileTooLarge`; smaller
oversized files are truncated.
"""

from __future__ import annotations

import fnmatch
import heapq
import os
import re
import stat as stat_module
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Callable, Sequence

from ..config import GatewayConfig
from ..errors import (
    FileNotAllowed,
    FileTooLarge,
    GatewayError,
    GitError,
    GitTimeout,
    PathNotAllowed,
    ProjectAccessDenied,
    ProjectNotFound,
)
from ..models import CommitInfo, FileContent, FileEntry, Project, ProjectStatus
from ..redact import redact, safe_error
from ..registry import ProjectRegistry, normalize_project_id
from ..timeutil import to_iso, utcnow

GitRunner = Callable[[Sequence[str], str, float], subprocess.CompletedProcess[str]]
Clock = Callable[[], datetime | str]

_HASH_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_BRANCH_AB_RE = re.compile(r"^\+(\d+)\s+-(\d+)$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
#: Reject URL-encoded traversal/separator/NUL sequences before touching the FS.
_PERCENT_TRAVERSAL_RE = re.compile(r"(?i)%(?:2e|2f|5c|00)")

#: Files larger than this multiple of ``max_read_bytes`` are refused instead of
#: streamed.  Small/medium files are truncated to ``max_read_bytes``.
_READ_HARD_LIMIT_FACTOR = 64
_READ_HARD_LIMIT_MIN_BYTES = 4 * 1024 * 1024

_ALLOWED_COMMANDS = frozenset({"status", "log", "diff"})


@dataclass(frozen=True)
class _ParsedStatus:
    branch: str | None = None
    head: str | None = None
    upstream: str | None = None
    ahead: int = 0
    behind: int = 0
    staged: int = 0
    modified: int = 0
    untracked: int = 0
    conflicted: int = 0

    @property
    def clean(self) -> bool:
        return not (self.staged or self.modified or self.untracked or self.conflicted)


def _as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _git_env() -> dict[str, str]:
    """Environment for fixed, non-interactive, read-only git commands."""
    env = {**os.environ}
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_PAGER": "cat",
            "PAGER": "cat",
            "LC_ALL": "C",
            "LANG": "C",
            "LANGUAGE": "C",
            "TZ": "UTC",
        }
    )
    return env


def _subprocess_git_runner(
    args: Sequence[str], cwd: str, timeout: float
) -> subprocess.CompletedProcess[str]:
    """Default runner: fixed argv, no shell, no prompt, bounded by timeout."""
    return subprocess.run(
        list(args),
        cwd=cwd,
        env=_git_env(),
        shell=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _normalize_relative_path(value: object, *, allow_root: bool) -> str | None:
    """Strictly normalise a project-relative POSIX path.

    Unlike registry ids this rejects backslashes, percent-encoded traversal,
    ``.``/``..`` and empty segments rather than silently collapsing them.
    """
    if value is None:
        return None
    try:
        raw = os.fspath(value)
    except TypeError:
        return None
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(raw, str):
        return None

    text = raw.strip()
    if text in {"", "."} and allow_root:
        return ""
    if not text or len(text) > 512:
        return None
    if "\\" in text or "\x00" in text:
        return None
    if text == "~" or text.startswith("~/"):
        return None
    if text.startswith("/") or text.endswith("/") or _DRIVE_RE.match(text):
        return None
    if _PERCENT_TRAVERSAL_RE.search(text):
        return None

    parts = text.split("/")
    for part in parts:
        if part in {"", ".", ".."}:
            return None
        if any(ord(char) < 32 or ord(char) == 127 for char in part):
            return None
    return "/".join(parts)


def _parse_status_v2(text: str) -> _ParsedStatus:
    branch: str | None = None
    head: str | None = None
    upstream: str | None = None
    ahead = behind = 0
    staged = modified = untracked = conflicted = 0

    for line in text.splitlines():
        if line.startswith("# branch.oid "):
            value = line[len("# branch.oid ") :].strip()
            head = value if _HASH_RE.fullmatch(value) else None
        elif line.startswith("# branch.head "):
            value = line[len("# branch.head ") :].strip()
            branch = None if not value or value.startswith("(") else redact(value)[:200]
        elif line.startswith("# branch.upstream "):
            value = line[len("# branch.upstream ") :].strip()
            upstream = None if not value or value.startswith("(") else redact(value)[:200]
        elif line.startswith("# branch.ab "):
            value = line[len("# branch.ab ") :].strip()
            match = _BRANCH_AB_RE.match(value)
            if match is not None:
                ahead = int(match.group(1))
                behind = int(match.group(2))
        elif line.startswith("? "):
            untracked += 1
        elif line.startswith("! "):
            # Ignored files are not requested (no --ignored) but never dirty.
            continue
        elif len(line) >= 4 and line[0] in "12u" and line[1] == " ":
            xy = line[2:4]
            if line[0] == "u":
                conflicted += 1
            else:
                if xy[0] not in ". ":
                    staged += 1
                if xy[1] not in ". ":
                    modified += 1

    return _ParsedStatus(
        branch=branch,
        head=head,
        upstream=upstream,
        ahead=ahead,
        behind=behind,
        staged=staged,
        modified=modified,
        untracked=untracked,
        conflicted=conflicted,
    )


def _parse_commit(text: str | None) -> CommitInfo | None:
    if not text:
        return None
    parts = text.split("\x00")
    if len(parts) < 5:
        return None
    commit_hash = parts[0].strip()
    if not commit_hash:
        return None
    short_hash = parts[1].strip()
    if not _HASH_RE.fullmatch(short_hash):
        short_hash = commit_hash[:7]
    return CommitInfo(
        hash=commit_hash[:64],
        short_hash=short_hash[:16],
        subject=redact(parts[2].strip())[:300],
        author=redact(parts[3].strip())[:120],
        committed_at=redact(parts[4].strip())[:64],
    )


def _limit_lines(text: str, limit: int) -> str:
    """Return at most ``limit`` lines, appending a truncation marker."""
    if limit <= 0:
        return ""
    lines = text.splitlines()
    if len(lines) <= limit:
        return text.strip()
    kept = lines[: limit - 1]
    kept.append("... (truncated)")
    return "\n".join(kept[:limit]).strip()


def _within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


class RepoAdapter:
    """Read-only git status/log/diff and allowlisted file access."""

    def __init__(
        self,
        config: GatewayConfig,
        registry: ProjectRegistry | None = None,
        *,
        git_runner: GitRunner | None = None,
        clock: Clock | None = None,
        runner: GitRunner | None = None,
    ) -> None:
        self.config = config
        self.registry = registry or ProjectRegistry(config)
        self._root = self.registry.workspace_root.resolve()
        if git_runner is not None and runner is not None:
            raise TypeError("pass either git_runner or runner, not both")
        selected_runner = git_runner if git_runner is not None else runner
        if selected_runner is not None and not callable(selected_runner):
            raise TypeError("git_runner must be callable")
        if clock is not None and not callable(clock):
            raise TypeError("clock must be callable")
        self._git_runner: GitRunner = selected_runner or _subprocess_git_runner
        self._clock = clock
        extensions: set[str] = set()
        for extension in self.config.allowed_extensions:
            cleaned = str(extension).strip().lower()
            if not cleaned:
                continue
            extensions.add(cleaned if cleaned.startswith(".") else f".{cleaned}")
        self._allowed_extensions = frozenset(extensions)

    # -- git status / commit / diff ------------------------------------

    def status(self, project_or_id: object) -> ProjectStatus:
        project, path = self._resolve_target(project_or_id)
        self._require_git(project, path)

        status_text = self._run_git(
            project,
            path,
            ["status", "--porcelain=v2", "--branch", "--ignore-submodules=dirty", "--"],
            required=True,
        )
        parsed = _parse_status_v2(status_text or "")

        # An empty/unborn repository makes ``git log`` fail; that is expected.
        log_text = self._run_git(
            project,
            path,
            ["log", "-1", "--no-color", "--format=%H%x00%h%x00%s%x00%an%x00%cI", "--"],
            required=False,
        )
        last_commit = _parse_commit(log_text)
        diff_summary = self._diff_summary(project, path, required=False)
        head = parsed.head or (last_commit.hash if last_commit is not None else None)

        return ProjectStatus(
            project_id=project.id,
            branch=parsed.branch,
            head=head,
            upstream=parsed.upstream,
            ahead=parsed.ahead,
            behind=parsed.behind,
            staged=parsed.staged,
            modified=parsed.modified,
            untracked=parsed.untracked,
            conflicted=parsed.conflicted,
            clean=parsed.clean,
            last_commit=last_commit,
            diff_summary=diff_summary,
            captured_at=self._now(),
        )

    def diff_summary(self, project_or_id: object) -> str:
        project, path = self._resolve_target(project_or_id)
        self._require_git(project, path)
        return self._diff_summary(project, path, required=True)

    def _diff_summary(self, project: Project, path: Path, *, required: bool) -> str:
        blocks: list[str] = []
        for label, extra in (("unstaged", ()), ("staged", ("--cached",))):
            output = self._run_git(
                project,
                path,
                [
                    "diff",
                    *extra,
                    "--stat",
                    "--no-ext-diff",
                    "--no-textconv",
                    "--no-color",
                    "--",
                ],
                required=required,
            )
            if output and output.strip():
                blocks.append(f"{label}:\n{output.strip()}")
        return _limit_lines(redact("\n".join(blocks)), self.config.max_diff_lines)

    # -- file listing / reading ----------------------------------------

    def list_files(
        self,
        project_or_id: object,
        subdir: str = "",
        *,
        path: str | None = None,
    ) -> list[FileEntry]:
        if path is not None:
            if subdir not in ("", None):
                raise TypeError("pass either subdir or path, not both")
            subdir = path
        project, root = self._resolve_target(project_or_id)
        relative = _normalize_relative_path(subdir, allow_root=True)
        if relative is None:
            raise PathNotAllowed("subdirectory is not allowed")
        if relative and self._path_is_denied(relative):
            raise PathNotAllowed("subdirectory is not allowed")

        start = root if not relative else root / relative
        try:
            start_resolved = start.resolve(strict=False)
        except (OSError, RuntimeError):
            raise PathNotAllowed("subdirectory is not allowed") from None
        if not _within(start_resolved, root):
            raise PathNotAllowed("subdirectory is not allowed")
        try:
            resolved_relative = start_resolved.relative_to(root).as_posix()
        except ValueError:
            raise PathNotAllowed("subdirectory is not allowed") from None
        if resolved_relative and self._path_is_denied(resolved_relative):
            raise PathNotAllowed("subdirectory is not allowed")
        if not start_resolved.is_dir():
            raise PathNotAllowed("subdirectory is not allowed")

        limit = max(0, int(self.config.max_list_entries))
        if limit == 0:
            return []

        # (relative path, kind, real path, size, descend, readable) sorted by
        # relative path via a heap, so output is lexicographic and bounded.
        heap: list[tuple[str, str, str, int | None, bool, bool]] = []

        def push_children(directory: Path, rel_prefix: str) -> None:
            try:
                with os.scandir(directory) as iterator:
                    entries = list(iterator)
            except OSError:
                return
            for entry in entries:
                name = entry.name
                if not name or name in {".", ".."}:
                    continue
                if self._path_is_denied(name):
                    continue
                child_rel = f"{rel_prefix}/{name}" if rel_prefix else name
                try:
                    if entry.is_symlink():
                        target = Path(entry.path).resolve(strict=False)
                        if not _within(target, root):
                            continue
                        target_rel = target.relative_to(root).as_posix()
                        if not target_rel or self._path_is_denied(target_rel):
                            continue
                        if entry.is_dir(follow_symlinks=True):
                            heapq.heappush(
                                heap,
                                (child_rel, "dir", str(target), None, False, False),
                            )
                        elif entry.is_file(follow_symlinks=True):
                            if not self._is_readable_relpath(target_rel):
                                continue
                            size = int(target.stat().st_size)
                            heapq.heappush(
                                heap,
                                (child_rel, "file", str(target), size, False, True),
                            )
                    elif entry.is_dir(follow_symlinks=False):
                        heapq.heappush(
                            heap,
                            (child_rel, "dir", entry.path, None, True, False),
                        )
                    elif entry.is_file(follow_symlinks=False):
                        size = int(entry.stat(follow_symlinks=False).st_size)
                        readable = self._is_readable_relpath(child_rel)
                        heapq.heappush(
                            heap,
                            (child_rel, "file", entry.path, size, False, readable),
                        )
                except (OSError, RuntimeError):
                    continue

        push_children(start_resolved, relative)
        results: list[FileEntry] = []
        while heap and len(results) < limit:
            child_rel, kind, real_path, size, descend, readable = heapq.heappop(heap)
            if kind == "dir":
                results.append(FileEntry(path=child_rel, kind="dir", size=None, readable=False))
                if descend and len(results) < limit:
                    push_children(Path(real_path), child_rel)
            else:
                results.append(
                    FileEntry(
                        path=child_rel,
                        kind="file",
                        size=size,
                        readable=bool(readable),
                    )
                )
        return results

    def read_file(
        self,
        project_or_id: object,
        relpath: str | None = None,
        *,
        path: str | None = None,
    ) -> FileContent:
        if path is not None:
            if relpath is not None:
                raise TypeError("pass either relpath or path, not both")
            relpath = path
        project, root = self._resolve_target(project_or_id)
        relative = _normalize_relative_path(relpath, allow_root=False)
        if relative is None:
            raise PathNotAllowed("file path is not allowed")
        if self._path_is_denied(relative) or not self._is_readable_relpath(relative):
            raise FileNotAllowed(f"file {relative!r} is not allowed")

        candidate = root / relative
        try:
            resolved = candidate.resolve(strict=False)
        except (OSError, RuntimeError):
            raise PathNotAllowed("file path is not allowed") from None
        if not _within(resolved, root):
            raise PathNotAllowed("file path is not allowed")
        try:
            target_relative = resolved.relative_to(root).as_posix()
        except ValueError:
            raise PathNotAllowed("file path is not allowed") from None
        if not target_relative:
            raise FileNotAllowed(f"file {relative!r} is not allowed")
        # A symlink with an allowed name must not alias a denied file/dir.
        if self._path_is_denied(target_relative) or not self._is_readable_relpath(target_relative):
            raise FileNotAllowed(f"file {relative!r} is not allowed")

        try:
            st = os.stat(resolved)
        except OSError:
            raise FileNotAllowed(f"file {relative!r} is not available") from None
        if not stat_module.S_ISREG(st.st_mode):
            raise FileNotAllowed(f"file {relative!r} is not a regular file")

        limit = max(0, int(self.config.max_read_bytes))
        hard_limit = max(limit * _READ_HARD_LIMIT_FACTOR, _READ_HARD_LIMIT_MIN_BYTES)
        if st.st_size > hard_limit:
            raise FileTooLarge(f"file {relative!r} is too large to read")

        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(resolved, flags)
        except OSError:
            raise FileNotAllowed(f"file {relative!r} is not available") from None
        try:
            handle = os.fdopen(descriptor, "rb")
        except OSError:
            os.close(descriptor)
            raise FileNotAllowed(f"file {relative!r} is not available") from None

        try:
            with handle:
                current = os.fstat(handle.fileno())
                if not stat_module.S_ISREG(current.st_mode):
                    raise FileNotAllowed(f"file {relative!r} is not a regular file")
                if current.st_size > hard_limit:
                    raise FileTooLarge(f"file {relative!r} is too large to read")
                raw = handle.read(limit + 1)
        except OSError:
            raise FileNotAllowed(f"file {relative!r} is not available") from None

        if b"\x00" in raw:
            raise FileNotAllowed(f"file {relative!r} is binary and cannot be read as text")
        truncated = len(raw) > limit
        raw = raw[:limit]
        decoded = raw.decode("utf-8", errors="replace")
        cleaned = redact(decoded)
        return FileContent(
            path=relative,
            content=cleaned,
            bytes_read=len(raw),
            truncated=truncated,
            redacted=cleaned != decoded,
        )

    # -- internal ------------------------------------------------------

    def _resolve_target(self, project_or_id: object) -> tuple[Project, Path]:
        if isinstance(project_or_id, Project):
            normalized = normalize_project_id(project_or_id.id)
            if normalized is None:
                raise ProjectNotFound("project not found")
            try:
                canonical = self.registry.require(normalized)
            except ProjectAccessDenied:
                raise
            except ProjectNotFound:
                canonical = None
            if canonical is not None:
                return canonical, self.registry.resolve_path(normalized)

            raw_path = Path(project_or_id.path)
            if not raw_path.is_absolute():
                raw_path = self._root / raw_path
            try:
                resolved = raw_path.resolve(strict=False)
            except (OSError, RuntimeError):
                raise PathNotAllowed("project path is not allowed") from None
            if not _within(resolved, self._root):
                raise PathNotAllowed("project path is not allowed")
            if self.registry.is_path_excluded(resolved):
                raise ProjectAccessDenied("project access denied")
            if not resolved.exists():
                raise ProjectNotFound(f"project {normalized!r} is unavailable")
            if not resolved.is_dir():
                raise PathNotAllowed("project path is not allowed")
            return (
                Project(
                    id=normalized,
                    group=normalized.split("/", 1)[0],
                    name=normalized.rsplit("/", 1)[-1],
                    path=str(resolved),
                    remote=None,
                    discovered=True,
                    restricted=False,
                ),
                resolved,
            )

        normalized = normalize_project_id(project_or_id)
        if normalized is None:
            raise ProjectNotFound("project not found")
        project = self.registry.require(normalized)
        return project, self.registry.resolve_path(normalized)

    def _require_git(self, project: Project, path: Path) -> None:
        marker = path / ".git"
        try:
            exists = marker.is_dir() or marker.is_file()
        except OSError:
            exists = False
        if not exists:
            raise GitError(f"project {project.id!r} is not a git repository")
        if marker.is_symlink():
            try:
                resolved = marker.resolve(strict=False)
            except (OSError, RuntimeError):
                raise PathNotAllowed("git metadata path is not allowed") from None
            if not _within(resolved, self._root) or self.registry.is_path_excluded(resolved):
                raise PathNotAllowed("git metadata path is not allowed")

    def _run_git(
        self,
        project: Project,
        path: Path,
        command: Sequence[str],
        *,
        required: bool,
    ) -> str | None:
        subcommand = command[0]
        if subcommand not in _ALLOWED_COMMANDS:
            raise GitError("git subcommand is not allowed")
        args = [*self._base_args(path), *command]
        timeout = float(self.config.git_timeout_seconds)
        try:
            result = self._git_runner(args, str(path), timeout)
        except (subprocess.TimeoutExpired, TimeoutError):
            raise GitTimeout(
                f"git {subcommand} timed out for project {project.id!r}"
            ) from None
        except FileNotFoundError:
            raise GitError("git executable is not available") from None
        except OSError:
            raise GitError(
                f"git {subcommand} could not run for project {project.id!r}"
            ) from None
        except GatewayError:
            raise
        except Exception:
            raise GitError(
                f"git {subcommand} failed for project {project.id!r}"
            ) from None

        try:
            if isinstance(result, tuple):
                returncode, stdout, stderr = result[0], result[1], result[2]
            else:
                returncode = result.returncode
                stdout = result.stdout
                stderr = result.stderr
            returncode = int(returncode)
        except Exception:
            raise GitError(
                f"git {subcommand} returned an invalid result for project {project.id!r}"
            ) from None

        if returncode != 0:
            if not required:
                return None
            detail = self._safe_detail(_as_text(stderr))
            raise GitError(
                f"git {subcommand} failed for project {project.id!r}{detail}"
            )
        return _as_text(stdout)

    def _base_args(self, path: Path) -> list[str]:
        return [
            "git",
            "-C",
            str(path),
            "--no-pager",
            "-c",
            f"safe.directory={path}",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.quotepath=false",
            "-c",
            "color.ui=false",
        ]

    def _safe_detail(self, stderr: str) -> str:
        cleaned = safe_error(stderr, 600)
        if not cleaned.strip():
            return ""
        cleaned = cleaned.replace(str(self._root), "<workspace>")
        # Do not echo arbitrary absolute filesystem paths in public errors.
        cleaned = re.sub(r"(?<![\w</:>])/(?:[^\s\"']*)", "<path>", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return f": {cleaned[:240]}"

    def _path_is_denied(self, relpath: str) -> bool:
        for part in relpath.split("/"):
            if not part:
                continue
            if self._matches(part, self.config.denied_names):
                return True
            if self._matches(part, self.config.denied_dirs):
                return True
        return False

    def _is_readable_relpath(self, relpath: str) -> bool:
        if not relpath or self._path_is_denied(relpath):
            return False
        name = relpath.rsplit("/", 1)[-1]
        if self._matches(name, self.config.allowed_filenames):
            return True
        suffix = PurePosixPath(name).suffix.lower()
        return suffix in self._allowed_extensions

    @staticmethod
    def _matches(name: str, patterns: Sequence[str]) -> bool:
        return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)

    def _now(self) -> str:
        if self._clock is None:
            return to_iso(utcnow())
        try:
            value = self._clock()
        except Exception:
            return to_iso(utcnow())
        if isinstance(value, datetime):
            return to_iso(value)
        if isinstance(value, str) and value:
            return value
        return to_iso(utcnow())


__all__ = ["Clock", "GitRunner", "RepoAdapter"]
