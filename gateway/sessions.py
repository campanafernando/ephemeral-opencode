"""Read-only session adapter contract.

P0 intentionally provides a **stub**: it can list and summarise session
metadata from an injected source (or a local JSON snapshot), but cannot create
sessions or send prompts.  The real sidecar-backed bridge is P1.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Protocol, Sequence, runtime_checkable

from .errors import NotSupported, SessionNotFound
from .models import SessionHandoff, SessionInfo
from .redact import redact
from .timeutil import utcnow, to_iso


@runtime_checkable
class SessionSource(Protocol):
    def list_sessions(self, project_id: str | None = None) -> Sequence[SessionInfo]: ...

    def get_session(self, session_id: str) -> SessionInfo | None: ...


class StubSessionAdapter:
    """In-memory read-only session view used by P0 and tests."""

    def __init__(self, sessions: Iterable[SessionInfo] = ()) -> None:
        self._sessions = {session.id: session for session in sessions}

    def list_sessions(self, project_id: str | None = None) -> list[SessionInfo]:
        # Stable two-pass sort: updated_at desc, id asc for ties.
        sessions = sorted(self._sessions.values(), key=lambda item: item.id)
        sessions.sort(key=lambda item: item.updated_at or "", reverse=True)
        if project_id is not None:
            sessions = [item for item in sessions if item.project_id == project_id]
        return [self._public(item) for item in sessions]

    def get_session(self, session_id: str) -> SessionInfo:
        session = self._sessions.get(session_id)
        if session is None:
            raise SessionNotFound(f"session {session_id!r} not found")
        return self._public(session)

    def handoff(self, session_id: str) -> SessionHandoff:
        session = self.get_session(session_id)
        summary = f"{session.title or session.id} ({session.status})"
        return SessionHandoff(
            session_id=session.id,
            project_id=session.project_id,
            summary=redact(summary),
            deep_link=None,
            created_at=to_iso(utcnow()),
        )

    def create_session(self, *_args: Any, **_kwargs: Any) -> None:
        raise NotSupported("session creation is P1; P0 is read-only")

    def prompt(self, *_args: Any, **_kwargs: Any) -> None:
        raise NotSupported("session prompting requires P1 sidecar and approval")

    @staticmethod
    def _public(session: SessionInfo) -> SessionInfo:
        # Titles are user-controlled data and may contain secrets/PII.
        return SessionInfo(
            id=session.id,
            project_id=session.project_id,
            title=redact(session.title)[:200],
            status=session.status,
            source=session.source,
            created_at=session.created_at,
            updated_at=session.updated_at,
            read_only=True,
        )


def load_stub_sessions(path: str | Path) -> list[SessionInfo]:
    """Load a local read-only session snapshot (JSON list or ``{"sessions": []}``)."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    items = raw.get("sessions", []) if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise ValueError("session snapshot must be a list or contain a 'sessions' list")
    sessions: list[SessionInfo] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        session_id = str(item.get("id") or f"stub-{index + 1}")
        sessions.append(
            SessionInfo(
                id=session_id,
                project_id=item.get("project_id"),
                title=str(item.get("title") or ""),
                status=str(item.get("status") or "unknown"),
                source="stub-file",
                created_at=item.get("created_at"),
                updated_at=item.get("updated_at"),
                read_only=True,
            )
        )
    return sessions


__all__ = ["SessionSource", "StubSessionAdapter", "load_stub_sessions"]
