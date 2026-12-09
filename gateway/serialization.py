"""Public JSON-safe serialisation for gateway models.

Rules: no absolute internal paths, no approval nonce hash, no remote userinfo,
no secret/PII in strings.  Bridges and the future HTTP layer must use these
helpers instead of exposing dataclasses directly.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Mapping

from .models import (
    Approval,
    BridgeInfo,
    CommitInfo,
    Event,
    FileContent,
    FileEntry,
    Job,
    PolicyDecision,
    Project,
    ProjectStatus,
    SessionHandoff,
    SessionInfo,
)
from .redact import redact, sanitize_remote_url

_MAX_TEXT = 4_000
_MAX_DEPTH = 5

_SENSITIVE_KEYS = {
    "token",
    "access_token",
    "refresh_token",
    "api_key",
    "apikey",
    "secret",
    "client_secret",
    "password",
    "passwd",
    "authorization",
    "nonce",
    "nonce_hash",
}


def _sensitive_key(key: str) -> bool:
    normalized = key.strip().lower().replace("-", "_")
    return normalized in _SENSITIVE_KEYS or normalized.endswith(("_token", "_secret", "_password"))


def _text(value: object, limit: int = _MAX_TEXT) -> str:
    return redact(value)[:limit]


def scrub_payload(value: Any, depth: int = 0) -> Any:
    """Recursively redact strings/keys in a JSON-like payload (public helper)."""
    return _scrub(value, depth)


def _scrub(value: Any, depth: int = 0) -> Any:
    """Recursively redact strings in small JSON-like payloads."""
    if depth > _MAX_DEPTH:
        return "<TRUNCATED>"
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            result[name] = "[REDACTED]" if _sensitive_key(name) else _scrub(item, depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [_scrub(item, depth + 1) for item in value]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _text(value)


def project_to_dict(project: Project) -> dict[str, Any]:
    return {
        "id": project.id,
        "group": project.group,
        "name": project.name,
        "remote": sanitize_remote_url(project.remote),
        "discovered": project.discovered,
        "restricted": project.restricted,
    }


def commit_to_dict(commit: CommitInfo | None) -> dict[str, Any] | None:
    if commit is None:
        return None
    # Author names/e-mails are PII and are not needed for a read-only status.
    return {
        "hash": commit.hash,
        "short_hash": commit.short_hash,
        "subject": _text(commit.subject, 300),
        "committed_at": commit.committed_at,
    }


def status_to_dict(status: ProjectStatus) -> dict[str, Any]:
    return {
        "project_id": status.project_id,
        "branch": status.branch,
        "head": status.head,
        "upstream": status.upstream,
        "ahead": status.ahead,
        "behind": status.behind,
        "staged": status.staged,
        "modified": status.modified,
        "untracked": status.untracked,
        "conflicted": status.conflicted,
        "clean": status.clean,
        "last_commit": commit_to_dict(status.last_commit),
        "diff_summary": _text(status.diff_summary, 8_000),
        "captured_at": status.captured_at,
    }


def file_entry_to_dict(entry: FileEntry) -> dict[str, Any]:
    return {"path": entry.path, "kind": entry.kind, "size": entry.size, "readable": entry.readable}


def file_content_to_dict(content: FileContent) -> dict[str, Any]:
    return {
        "path": content.path,
        "content": content.content,
        "bytes_read": content.bytes_read,
        "truncated": content.truncated,
        "redacted": content.redacted,
    }


def session_to_dict(session: SessionInfo) -> dict[str, Any]:
    return {
        "id": session.id,
        "project_id": session.project_id,
        "title": _text(session.title, 200),
        "status": session.status,
        "source": session.source,
        "created_at": session.created_at,
        "updated_at": session.updated_at,
        "read_only": True,
    }


def handoff_to_dict(handoff: SessionHandoff) -> dict[str, Any]:
    return {
        "session_id": handoff.session_id,
        "project_id": handoff.project_id,
        "summary": _text(handoff.summary, 2_000),
        "deep_link": handoff.deep_link,
        "created_at": handoff.created_at,
    }


def bridge_to_dict(bridge: BridgeInfo) -> dict[str, Any]:
    return {
        "name": bridge.name,
        "kind": bridge.kind,
        "enabled": bridge.enabled,
        "capabilities": sorted(bridge.capabilities),
        "description": _text(bridge.description, 300),
    }


def job_to_dict(job: Job) -> dict[str, Any]:
    return {
        "id": job.id,
        "kind": job.kind,
        "status": job.status,
        "scope": job.scope,
        "project_id": job.project_id,
        "session_id": job.session_id,
        "approval_id": job.approval_id,
        "idempotency_key": job.idempotency_key,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "result": _scrub(job.result),
        "error": _text(job.error, 1_000) if job.error else None,
    }


def approval_to_dict(approval: Approval) -> dict[str, Any]:
    data = asdict(approval)
    data.pop("nonce_hash", None)  # never expose the verifier
    data["reason"] = _text(approval.reason, 500)
    return data


def event_to_dict(event: Event) -> dict[str, Any]:
    return {
        "id": event.id,
        "type": event.type,
        "created_at": event.created_at,
        "sequence": event.sequence,
        "project_id": event.project_id,
        "session_id": event.session_id,
        "job_id": event.job_id,
        "payload": _scrub(dict(event.payload)),
    }


def decision_to_dict(decision: PolicyDecision) -> dict[str, Any]:
    return {
        "allowed": decision.allowed,
        "requires_approval": decision.requires_approval,
        "scope": decision.scope,
        "reason": _text(decision.reason, 300),
        "approval_id": decision.approval_id,
    }


def error_to_dict(error: Exception) -> dict[str, str]:
    code = getattr(error, "code", "gateway_error")
    message = getattr(error, "message", None) or str(error) or type(error).__name__
    return {"error": str(code), "message": _text(message, 500)}


__all__ = [
    "approval_to_dict",
    "bridge_to_dict",
    "commit_to_dict",
    "decision_to_dict",
    "error_to_dict",
    "event_to_dict",
    "file_content_to_dict",
    "file_entry_to_dict",
    "handoff_to_dict",
    "job_to_dict",
    "project_to_dict",
    "scrub_payload",
    "session_to_dict",
    "status_to_dict",
]
