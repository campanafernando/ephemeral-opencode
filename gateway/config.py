"""Gateway configuration and the ``GATEWAY_ENABLED`` feature flag.

The flag is **off by default**.  Importing :mod:`gateway` must never start a
service, open a socket or read a secret.  The existing Telegram bot keeps its
current behaviour while the flag is off.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

_TRUTHY = {"1", "true", "yes", "on", "y", "t"}
_FALSY = {"0", "false", "no", "off", "n", "f", ""}


def _env_bool(value: str | None, *, default: bool = False) -> bool:
    if value is None:
        return default
    cleaned = str(value).strip().lower()
    if cleaned in _TRUTHY:
        return True
    if cleaned in _FALSY:
        return False
    return default


def _env_int(value: str | None, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def _env_float(value: str | None, *, default: float, minimum: float, maximum: float) -> float:
    try:
        parsed = float(str(value).strip())
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def _env_csv(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(item.strip() for item in str(value).replace(";", ",").split(",") if item.strip())


def _default_workspace_root() -> Path:
    """Container default; document ``GATEWAY_WORKSPACE_ROOT=<workspace-root>`` for local use."""
    return Path(os.environ.get("GATEWAY_WORKSPACE_ROOT") or "/workspace")


def gateway_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Return whether the gateway is enabled (default: false)."""
    source = os.environ if env is None else env
    return _env_bool(source.get("GATEWAY_ENABLED"), default=False)


DEFAULT_EXCLUDED_PROJECTS: tuple[str, ...] = ("z2/distributed-config",)

DEFAULT_ALLOWED_EXTENSIONS: tuple[str, ...] = (
    ".md",
    ".txt",
    ".rst",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".py",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".jsx",
    ".go",
    ".rs",
    ".java",
    ".kt",
    ".kts",
    ".sql",
    ".sh",
    ".bash",
    ".zsh",
    ".html",
    ".css",
    ".scss",
    ".vue",
    ".svelte",
    ".rb",
    ".php",
    ".c",
    ".h",
    ".cpp",
    ".hpp",
    ".cs",
    ".swift",
    ".lua",
    ".tf",
    ".hcl",
    ".dockerfile",
)

DEFAULT_ALLOWED_FILENAMES: tuple[str, ...] = (
    "Dockerfile",
    "Makefile",
    "Procfile",
    "README",
    "LICENSE",
    "AGENTS.md",
    "HANDOFF.md",
)

DEFAULT_DENIED_NAMES: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*.token",
    "*.secret",
    "*.sqlite",
    "*.sqlite3",
    "*.db",
    "*.db-wal",
    "*.db-shm",
    "id_rsa",
    "id_ed25519",
    "credentials",
    "credentials.*",
    "secrets",
    "secrets.*",
    "service.json",
    "rclone.conf",
    "hosts.yml",
    ".opencode-backup-token",
    ".npmrc",
    ".pypirc",
    ".netrc",
)

DEFAULT_DENIED_DIRS: tuple[str, ...] = (
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".next",
    ".turbo",
    ".cache",
)


@dataclass(frozen=True)
class GatewayConfig:
    """Immutable gateway settings.

    ``approval_db_path=None`` keeps approvals in memory (P0 default); set
    ``GATEWAY_APPROVAL_DB`` for an auditable SQLite store.
    """

    enabled: bool = False
    read_only: bool = True
    workspace_root: Path = field(default_factory=_default_workspace_root)
    projects_file: Path | None = None
    excluded_projects: tuple[str, ...] = DEFAULT_EXCLUDED_PROJECTS
    allowed_extensions: tuple[str, ...] = DEFAULT_ALLOWED_EXTENSIONS
    allowed_filenames: tuple[str, ...] = DEFAULT_ALLOWED_FILENAMES
    denied_names: tuple[str, ...] = DEFAULT_DENIED_NAMES
    denied_dirs: tuple[str, ...] = DEFAULT_DENIED_DIRS
    max_read_bytes: int = 262_144
    max_list_entries: int = 200
    max_diff_lines: int = 80
    git_timeout_seconds: float = 5.0
    approval_ttl_seconds: int = 300
    approval_db_path: Path | None = None
    session_stub_file: Path | None = None

    @property
    def resolved_projects_file(self) -> Path:
        return self.projects_file or (self.workspace_root / "PROJECTS.md")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "GatewayConfig":
        source = os.environ if env is None else env
        workspace = Path(source.get("GATEWAY_WORKSPACE_ROOT") or "/workspace")
        projects_raw = source.get("GATEWAY_PROJECTS_FILE")
        approval_db_raw = source.get("GATEWAY_APPROVAL_DB")
        session_raw = source.get("GATEWAY_SESSION_STUB_FILE")
        extra_excluded = _env_csv(source.get("GATEWAY_EXCLUDED_PROJECTS"))
        excluded = tuple(dict.fromkeys((*DEFAULT_EXCLUDED_PROJECTS, *extra_excluded)))
        allowed_extra = tuple(x if x.startswith(".") else f".{x}" for x in _env_csv(source.get("GATEWAY_ALLOWED_EXTENSIONS")))
        allowed = tuple(dict.fromkeys((*DEFAULT_ALLOWED_EXTENSIONS, *allowed_extra)))
        return cls(
            enabled=_env_bool(source.get("GATEWAY_ENABLED"), default=False),
            read_only=_env_bool(source.get("GATEWAY_READ_ONLY"), default=True),
            workspace_root=workspace,
            projects_file=Path(projects_raw) if projects_raw else None,
            excluded_projects=excluded,
            allowed_extensions=allowed,
            max_read_bytes=_env_int(
                source.get("GATEWAY_MAX_READ_BYTES"),
                default=262_144,
                minimum=1_024,
                maximum=4_194_304,
            ),
            max_list_entries=_env_int(
                source.get("GATEWAY_MAX_LIST_ENTRIES"),
                default=200,
                minimum=10,
                maximum=2_000,
            ),
            max_diff_lines=_env_int(
                source.get("GATEWAY_MAX_DIFF_LINES"),
                default=80,
                minimum=5,
                maximum=2_000,
            ),
            git_timeout_seconds=_env_float(
                source.get("GATEWAY_GIT_TIMEOUT_SECONDS"),
                default=5.0,
                minimum=0.5,
                maximum=60.0,
            ),
            approval_ttl_seconds=_env_int(
                source.get("GATEWAY_APPROVAL_TTL_SECONDS"),
                default=300,
                minimum=30,
                maximum=3_600,
            ),
            approval_db_path=Path(approval_db_raw) if approval_db_raw else None,
            session_stub_file=Path(session_raw) if session_raw else None,
        )

    def validate(self) -> list[str]:
        problems: list[str] = []
        if not self.workspace_root.exists():
            problems.append("workspace_root does not exist")
        elif not self.workspace_root.is_dir():
            problems.append("workspace_root is not a directory")
        if self.max_read_bytes < 1:
            problems.append("max_read_bytes must be positive")
        if self.approval_ttl_seconds < 1:
            problems.append("approval_ttl_seconds must be positive")
        return problems
