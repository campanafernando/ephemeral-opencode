"""Read-only project registry for the workspace gateway.

The registry combines two sources:

* ``PROJECTS.md`` at the workspace root (``## group`` headings and
  ``- `relative/path` — remote`` entries);
* a deterministic filesystem scan of ``personal/``, ``z2/`` and ``infra/`` for
  first-level directories containing a ``.git`` directory *or* file (the
  latter is how linked worktrees are represented).

Only metadata is read.  The registry never runs ``git``, never reads file
contents and never follows a symlink out of the workspace root.  Project ids
are workspace-relative POSIX paths such as ``personal/alpha``; absolute paths,
backslashes, empty segments and ``..`` components are rejected.  Excluded
projects (``z2/distributed-config`` by default) are never listed and raise
:class:`ProjectAccessDenied` when requested; symlink aliases to an excluded
real path are denied too.

Bare repositories (no ``.git`` entry) are not discovered in P0.  A
``projects_file`` outside the workspace is ignored and the workspace
``PROJECTS.md`` is used instead.  On duplicate ids the first valid index entry
wins, and filesystem discovery never overrides listed metadata.
"""

from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Iterable

from .config import GatewayConfig
from .errors import PathNotAllowed, ProjectAccessDenied, ProjectNotFound
from .models import Project
from .redact import sanitize_remote_url

#: Groups scanned for repositories that are not listed in ``PROJECTS.md``.
WORKSPACE_GROUPS: tuple[str, ...] = ("personal", "z2", "infra")

_MAX_ID_LENGTH = 512
_MAX_PROJECTS_FILE_CHARS = 1_048_576
_ENTRY_RE = re.compile(r"^[-*]\s+`([^`]+)`\s*(.*)$")
_SEPARATOR_RE = re.compile(r"^[—–-]\s*(.*)$", re.DOTALL)
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def normalize_project_id(value: object) -> str | None:
    """Return a safe workspace-relative POSIX project id, or ``None``.

    IDs are strict: backslashes, absolute paths, drive-qualified paths, empty
    segments (``a//b``, leading/trailing ``/``), ``.``/``..`` segments, NUL and
    other control characters are rejected instead of being normalised into a
    different path.  Outer whitespace is trimmed; inner whitespace and unicode
    are preserved.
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
    if not text or len(text) > _MAX_ID_LENGTH:
        return None
    if "\\" in text or "\x00" in text or text.startswith("/") or text.endswith("/"):
        return None
    if _DRIVE_RE.match(text):
        return None

    parts = text.split("/")
    for part in parts:
        if part in {"", ".", ".."}:
            return None
        if any(ord(char) < 32 or ord(char) == 127 for char in part):
            return None
    return "/".join(parts)


def _normalize_excluded_id(value: object) -> str | None:
    """Lenient normalisation for configuration entries (trailing slash, ``\\``)."""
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
    text = raw.strip().replace("\\", "/").rstrip("/")
    return normalize_project_id(text)


def _valid_group(value: str) -> str | None:
    group = value.strip()
    if not group or len(group) > 128:
        return None
    if group.startswith("#") or "/" in group or "\\" in group:
        return None
    if group in {".", ".."}:
        return None
    if any(ord(char) < 32 or ord(char) == 127 for char in group):
        return None
    return group


def _parse_entry(line: str, current_group: str | None) -> tuple[str, str, str | None] | None:
    """Parse one markdown bullet; return ``(id, group, remote)`` or ``None``."""
    if current_group is None:
        return None
    match = _ENTRY_RE.match(line)
    if match is None:
        return None

    project_id = normalize_project_id(match.group(1))
    if project_id is None:
        return None
    group, separator, name = project_id.partition("/")
    if not separator or not name or group != current_group:
        return None

    remainder = match.group(2).strip()
    remote: str | None = None
    if remainder:
        separator_match = _SEPARATOR_RE.match(remainder)
        if separator_match is None:
            return None
        remote = separator_match.group(1).strip() or None
    return project_id, group, remote


class ProjectRegistry:
    """Deterministic, read-only index of workspace repositories."""

    def __init__(
        self,
        config: GatewayConfig | None = None,
        *,
        workspace_root: Path | None = None,
        projects_file: Path | None = None,
    ) -> None:
        self.config = config or GatewayConfig()
        root = workspace_root if workspace_root is not None else self.config.workspace_root
        self.workspace_root = Path(root).expanduser().resolve()

        default_projects_file = (self.workspace_root / "PROJECTS.md").resolve()
        if projects_file is not None:
            candidate = Path(projects_file).expanduser()
        elif self.config.projects_file is not None:
            candidate = Path(self.config.projects_file).expanduser()
        else:
            candidate = default_projects_file
        if not candidate.is_absolute():
            candidate = self.workspace_root / candidate
        resolved_candidate = self._safe_resolve(candidate) or candidate
        # A projects index outside the workspace is a configuration error.
        # Ignore it (fail closed) and fall back to the workspace default.
        self.projects_file_ignored = not self._within(resolved_candidate, self.workspace_root)
        self.projects_file = (
            default_projects_file if self.projects_file_ignored else resolved_candidate
        )

        excluded: set[str] = set()
        for item in self.config.excluded_projects:
            normalized = _normalize_excluded_id(item)
            if normalized is not None:
                excluded.add(normalized)
        self._excluded = frozenset(excluded)
        self._excluded_folded = frozenset(item.casefold() for item in excluded)

        self._lock = threading.RLock()
        self._projects: dict[str, Project] = {}
        self._blocked: frozenset[str] = frozenset()
        self.refresh()

    # -- public API -----------------------------------------------------

    @property
    def excluded_projects(self) -> tuple[str, ...]:
        return tuple(sorted(self._excluded))

    def is_excluded(self, project_id: object) -> bool:
        normalized = normalize_project_id(project_id)
        if normalized is None:
            # Be lenient for configured exclusions: ``z2/distributed-config/``
            # and backslash forms must still be denied, never looked up.
            normalized = _normalize_excluded_id(project_id)
        if normalized is None:
            return False
        return (
            normalized in self._excluded
            or normalized.casefold() in self._excluded_folded
        )

    def is_path_excluded(self, path: str | os.PathLike[str]) -> bool:
        """Whether a resolved path is an excluded project (or inside one).

        This is checked on the real path, so a symlink alias such as
        ``z2/dc-alias -> ../distributed-config`` is denied too.
        """
        try:
            relative = Path(path).resolve(strict=False).relative_to(self.workspace_root)
        except (OSError, RuntimeError, ValueError):
            return False
        relative_id = relative.as_posix().casefold()
        return any(
            relative_id == excluded or relative_id.startswith(excluded + "/")
            for excluded in self._excluded_folded
        )

    def refresh(self) -> None:
        """Reload ``PROJECTS.md`` and rescan the workspace groups."""
        listed, listed_blocked = self._parse_projects_file()
        discovered, discovered_blocked = self._discover_repositories()

        projects = dict(listed)
        for project_id, project in discovered.items():
            projects.setdefault(project_id, project)

        blocked = {
            project_id
            for project_id in (listed_blocked | discovered_blocked)
            if not self.is_excluded(project_id)
        } - set(projects)
        with self._lock:
            self._projects = projects
            self._blocked = frozenset(blocked)

    def list_projects(self, group: str | None = None) -> list[Project]:
        with self._lock:
            projects: Iterable[Project] = tuple(self._projects.values())
        if group is not None:
            group_name = str(group).strip()
            projects = [project for project in projects if project.group == group_name]
        return sorted(projects, key=lambda project: project.id)

    def get(self, project_id: object) -> Project:
        normalized = normalize_project_id(project_id)
        if normalized is None:
            if self.is_excluded(project_id):
                raise ProjectAccessDenied("project access denied")
            raise ProjectNotFound("project not found")
        if self.is_excluded(normalized):
            raise ProjectAccessDenied(f"project {normalized!r} is excluded")
        if normalized in self._blocked:
            raise ProjectAccessDenied("project access denied")
        with self._lock:
            project = self._projects.get(normalized)
        if project is None:
            raise ProjectNotFound(f"project {normalized!r} not found")

        # Fail closed if the repository disappeared or was replaced by a
        # symlink after the index was built.
        resolved = self._safe_resolve(Path(project.path))
        if resolved is None or not self._within(resolved, self.workspace_root):
            raise ProjectAccessDenied("project access denied")
        if self.is_path_excluded(resolved):
            raise ProjectAccessDenied("project access denied")
        if not resolved.is_dir():
            raise ProjectNotFound(f"project {normalized!r} is unavailable")
        return project

    def require(self, project_id: object) -> Project:
        """Alias for :meth:`get` used by adapters that must fail closed."""
        return self.get(project_id)

    # Compatibility alias for the acceptance-test vocabulary.
    def get_project(self, project_id: object) -> Project:
        return self.get(project_id)

    def resolve_path(self, project_id: object) -> Path:
        """Return the validated absolute path of a project.

        Raises :class:`ProjectAccessDenied` for excluded projects,
        :class:`ProjectNotFound` for unknown/missing projects and
        :class:`PathNotAllowed` when the resolved path escapes the workspace.
        """
        project = self.get(project_id)
        lexical = Path(project.path)
        if not self._within(lexical.resolve(strict=False) if lexical.exists() else lexical, self.workspace_root):
            raise PathNotAllowed("project path is outside the workspace")
        try:
            resolved = lexical.resolve(strict=True)
        except (OSError, RuntimeError):
            raise ProjectNotFound(f"project {project.id!r} is unavailable") from None
        if not self._within(resolved, self.workspace_root):
            raise PathNotAllowed("project path is outside the workspace")
        if not resolved.is_dir():
            raise PathNotAllowed("project path is not a directory")
        return resolved

    def groups(self) -> list[str]:
        with self._lock:
            groups = {project.group for project in self._projects.values()}
        for group in WORKSPACE_GROUPS:
            candidate = self.workspace_root / group
            try:
                if candidate.is_dir() and self._within(candidate.resolve(strict=False), self.workspace_root):
                    groups.add(group)
            except (OSError, RuntimeError):
                continue
        return sorted(groups)

    # -- parsing / discovery -------------------------------------------

    def _parse_projects_file(self) -> tuple[dict[str, Project], set[str]]:
        projects: dict[str, Project] = {}
        blocked: set[str] = set()
        path = self.projects_file
        if not path.is_file():
            return projects, blocked
        try:
            with path.open("r", encoding="utf-8-sig", errors="replace") as handle:
                text = handle.read(_MAX_PROJECTS_FILE_CHARS)
        except OSError:
            return projects, blocked

        current_group: str | None = None
        fence: str | None = None
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if fence is not None:
                if line.startswith(fence):
                    fence = None
                continue
            if line.startswith("```") or line.startswith("~~~"):
                fence = line[:3]
                continue
            # Indented markdown code blocks are not project entries.
            if raw_line.startswith(("    ", "\t")):
                continue
            if not line:
                continue
            if line.startswith("#"):
                current_group = _valid_group(line[2:].strip()) if line.startswith("##") else None
                continue
            parsed = _parse_entry(line, current_group)
            if parsed is None:
                continue
            project_id, group, remote = parsed
            if self.is_excluded(project_id) or project_id in projects:
                continue
            candidate = self.workspace_root.joinpath(*project_id.split("/"))
            resolved = self._safe_resolve(candidate)
            if resolved is None or not self._within(resolved, self.workspace_root):
                blocked.add(project_id)
                continue
            if self.is_path_excluded(resolved):
                blocked.add(project_id)
                continue
            if not candidate.is_dir():
                continue
            projects[project_id] = self._make_project(
                project_id,
                group=group,
                remote=remote,
                discovered=False,
            )
        return projects, blocked

    def _discover_repositories(self) -> tuple[dict[str, Project], set[str]]:
        projects: dict[str, Project] = {}
        blocked: set[str] = set()

        for group in WORKSPACE_GROUPS:
            base = self.workspace_root / group
            resolved_base = self._safe_resolve(base)
            if resolved_base is None or not self._within(resolved_base, self.workspace_root):
                continue
            if not base.is_dir():
                continue
            try:
                entries = sorted(base.iterdir(), key=lambda item: item.name)
            except OSError:
                continue

            for candidate in entries:
                name = candidate.name
                if not name or name in {".", ".."} or "\\" in name:
                    continue
                if any(ord(char) < 32 or ord(char) == 127 for char in name):
                    continue
                project_id = f"{group}/{name}"
                if self.is_excluded(project_id) or project_id in projects:
                    continue

                resolved = self._safe_resolve(candidate)
                if resolved is None or not self._within(resolved, self.workspace_root):
                    blocked.add(project_id)
                    continue
                # Deny aliases (symlinks or nested paths) of excluded projects.
                if self.is_path_excluded(resolved):
                    blocked.add(project_id)
                    continue
                if not candidate.is_dir():
                    continue

                git_path = candidate / ".git"
                if not (git_path.is_dir() or git_path.is_file()):
                    continue
                if git_path.is_symlink():
                    resolved_git = self._safe_resolve(git_path)
                    if resolved_git is None or not self._within(resolved_git, self.workspace_root):
                        blocked.add(project_id)
                        continue
                    if self.is_path_excluded(resolved_git):
                        blocked.add(project_id)
                        continue

                projects[project_id] = self._make_project(
                    project_id,
                    group=group,
                    remote=None,
                    discovered=True,
                )
        return projects, blocked

    def _make_project(
        self,
        project_id: str,
        *,
        group: str,
        remote: str | None,
        discovered: bool,
    ) -> Project:
        candidate = self.workspace_root.joinpath(*project_id.split("/"))
        name = project_id.rsplit("/", 1)[-1]
        return Project(
            id=project_id,
            group=group,
            name=name,
            path=str(candidate),
            remote=sanitize_remote_url(remote),
            discovered=discovered,
            restricted=False,
        )

    # -- helpers --------------------------------------------------------

    @staticmethod
    def _safe_resolve(path: Path) -> Path | None:
        try:
            return path.resolve(strict=False)
        except (OSError, RuntimeError):
            return None

    @staticmethod
    def _within(child: Path, parent: Path) -> bool:
        try:
            child.relative_to(parent)
        except ValueError:
            return False
        return True


__all__ = ["ProjectRegistry", "WORKSPACE_GROUPS", "normalize_project_id"]
