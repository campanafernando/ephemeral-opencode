"""Canonical gateway data model.

These dataclasses are the shared contract between the registry/adapter layer,
the policy/approval layer, bridges and the future HTTP API.  They are frozen:
updates create a new instance (``dataclasses.replace``), which keeps audit and
event handling deterministic.

Public responses must use :func:`gateway.serialization.to_jsonable`-style
conversion, never ``dataclasses.asdict`` blindly, so secrets and absolute
internal paths are not exposed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass(frozen=True)
class Project:
    """A repository discovered in the workspace.

    ``path`` is absolute for internal adapter use and must never be returned
    verbatim by the HTTP API; expose ``project.id`` / ``relative_path`` instead.
    """

    id: str
    group: str
    name: str
    path: str
    remote: str | None = None
    discovered: bool = False
    restricted: bool = False

    @property
    def relative_path(self) -> str:
        return self.id


@dataclass(frozen=True)
class CommitInfo:
    hash: str
    short_hash: str
    subject: str
    author: str
    committed_at: str


@dataclass(frozen=True)
class ProjectStatus:
    project_id: str
    branch: str | None = None
    head: str | None = None
    upstream: str | None = None
    ahead: int = 0
    behind: int = 0
    staged: int = 0
    modified: int = 0
    untracked: int = 0
    conflicted: int = 0
    clean: bool = True
    last_commit: CommitInfo | None = None
    diff_summary: str = ""
    captured_at: str = ""


@dataclass(frozen=True)
class FileEntry:
    path: str
    kind: str  # "file" | "dir"
    size: int | None = None
    readable: bool = False


@dataclass(frozen=True)
class FileContent:
    path: str
    content: str
    bytes_read: int
    truncated: bool = False
    redacted: bool = False


@dataclass(frozen=True)
class SessionInfo:
    """Read-only session metadata.  P0 never creates or prompts sessions."""

    id: str
    project_id: str | None = None
    title: str = ""
    status: str = "unknown"  # active | idle | unknown
    source: str = "stub"
    created_at: str | None = None
    updated_at: str | None = None
    read_only: bool = True


@dataclass(frozen=True)
class SessionHandoff:
    session_id: str
    project_id: str | None
    summary: str
    deep_link: str | None = None
    created_at: str = ""


@dataclass(frozen=True)
class Job:
    id: str
    kind: str
    status: str  # queued | running | succeeded | failed | canceled | needs_approval
    scope: str
    project_id: str | None = None
    session_id: str | None = None
    approval_id: str | None = None
    idempotency_key: str | None = None
    created_at: str = ""
    updated_at: str = ""
    result: Mapping[str, Any] | None = None
    error: str | None = None


@dataclass(frozen=True)
class BridgeInfo:
    name: str
    kind: str
    enabled: bool = False
    capabilities: frozenset[str] = field(default_factory=frozenset)
    description: str = ""


@dataclass(frozen=True)
class Event:
    id: str
    type: str
    created_at: str
    sequence: int = 0
    project_id: str | None = None
    session_id: str | None = None
    job_id: str | None = None
    payload: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Approval:
    """An approval record.  Only the nonce **hash** is persisted."""

    id: str
    scope: str
    status: str  # pending | approved | denied | expired | used
    requested_by: str
    requested_at: str
    expires_at: str
    nonce_hash: str = field(repr=False)
    project_id: str | None = None
    session_id: str | None = None
    reason: str = ""
    approved_by: str | None = None
    approved_at: str | None = None
    used_at: str | None = None


@dataclass(frozen=True)
class ApprovalGrant:
    """Returned once when an approval is created; ``nonce`` is never stored raw."""

    approval: Approval
    nonce: str = field(repr=False)


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    requires_approval: bool
    scope: str
    reason: str
    approval_id: str | None = None


@dataclass(frozen=True)
class AuditEntry:
    id: str
    timestamp: str
    action: str
    actor: str
    outcome: str
    scope: str | None = None
    project_id: str | None = None
    session_id: str | None = None
    approval_id: str | None = None
    detail: str = ""
