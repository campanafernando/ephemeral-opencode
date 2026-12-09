from __future__ import annotations

import json

import pytest

from gateway.errors import NotSupported, SessionNotFound
from gateway.models import SessionInfo
from gateway.sessions import StubSessionAdapter, load_stub_sessions


def test_stub_filters_and_sorts_deterministically() -> None:
    adapter = StubSessionAdapter(
        [
            SessionInfo(id="b", project_id="p/1", title="B", updated_at="2026-01-01T00:00:00Z"),
            SessionInfo(id="a", project_id="p/1", title="A", updated_at="2026-01-01T00:00:00Z"),
            SessionInfo(id="c", project_id="p/2", title="C", updated_at="2026-01-02T00:00:00Z"),
        ]
    )
    assert [item.id for item in adapter.list_sessions()] == ["c", "a", "b"]
    assert [item.id for item in adapter.list_sessions("p/1")] == ["a", "b"]
    assert adapter.list_sessions("missing") == []


def test_stub_titles_are_redacted_and_read_only() -> None:
    adapter = StubSessionAdapter(
        [SessionInfo(id="s1", title="api_key=abcdefghijklmnop user@example.com")]
    )
    session = adapter.get_session("s1")
    assert session.read_only is True
    assert "abcdefghijklmnop" not in session.title
    assert "user@example.com" not in session.title


def test_stub_never_writes_or_creates() -> None:
    adapter = StubSessionAdapter()
    with pytest.raises(SessionNotFound):
        adapter.get_session("missing")
    with pytest.raises(NotSupported):
        adapter.create_session("project", "title")
    with pytest.raises(NotSupported):
        adapter.prompt("s1", "hello")


def test_load_stub_sessions_accepts_list_and_envelope(tmp_path) -> None:
    list_path = tmp_path / "list.json"
    list_path.write_text(json.dumps([{"id": "s1"}, {"title": "no id"}]), encoding="utf-8")
    sessions = load_stub_sessions(list_path)
    assert [item.id for item in sessions] == ["s1", "stub-2"]

    envelope = tmp_path / "envelope.json"
    envelope.write_text(json.dumps({"sessions": []}), encoding="utf-8")
    assert load_stub_sessions(envelope) == []


def test_load_stub_sessions_rejects_invalid_json(tmp_path) -> None:
    path = tmp_path / "invalid.json"
    path.write_text("{not-json", encoding="utf-8")
    with pytest.raises(ValueError):
        load_stub_sessions(path)
