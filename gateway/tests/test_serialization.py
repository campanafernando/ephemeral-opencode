from __future__ import annotations

import json

from gateway.errors import FileNotAllowed
from gateway.models import (
    Approval,
    BridgeInfo,
    Event,
    PolicyDecision,
    Project,
    ProjectStatus,
    SessionHandoff,
    SessionInfo,
)
from gateway.serialization import (
    approval_to_dict,
    bridge_to_dict,
    decision_to_dict,
    error_to_dict,
    event_to_dict,
    handoff_to_dict,
    project_to_dict,
    session_to_dict,
    status_to_dict,
)


def test_project_public_shape_has_no_absolute_path() -> None:
    project = Project(
        id="personal/alpha",
        group="personal",
        name="alpha",
        path="/workspace/personal/alpha",
        remote="https://user:operator@example.com/example/alpha.git?token=x",
    )
    data = project_to_dict(project)
    assert data["id"] == "personal/alpha"
    assert "path" not in data
    assert data["remote"] == "https://github.com/example/alpha.git"
    json.dumps(data)


def test_status_redacts_summary_and_includes_commit() -> None:
    status = ProjectStatus(
        project_id="personal/alpha",
        branch="main",
        head="a" * 40,
        clean=False,
        diff_summary="src/app.py | 2 +-\nAuthorization: Bearer abcdefghijklmnop",
    )
    data = status_to_dict(status)
    assert "abcdefghijklmnop" not in data["diff_summary"]
    assert data["clean"] is False
    json.dumps(data)


def test_session_and_handoff_are_redacted() -> None:
    session = SessionInfo(
        id="s1",
        project_id="personal/alpha",
        title="api_key=abcdefghijklmnop user@example.com",
    )
    data = session_to_dict(session)
    assert data["read_only"] is True
    assert "abcdefghijklmnop" not in data["title"]
    assert "user@example.com" not in data["title"]

    handoff = SessionHandoff(
        session_id="s1",
        project_id="personal/alpha",
        summary="phone +55 11 99999-0000",
    )
    assert "+55 11 99999-0000" not in handoff_to_dict(handoff)["summary"]


def test_approval_never_exposes_nonce_hash() -> None:
    approval = Approval(
        id="apr_1",
        scope="session:prompt",
        status="approved",
        requested_by="operator",
        requested_at="2026-01-01T00:00:00Z",
        expires_at="2026-01-01T00:05:00Z",
        nonce_hash="deadbeef",
    )
    data = approval_to_dict(approval)
    assert "nonce_hash" not in data
    json.dumps(data)


def test_event_payload_is_recursively_redacted() -> None:
    event = Event(
        id="evt_1",
        type="job.status",
        created_at="2026-01-01T00:00:00Z",
        payload={"nested": {"token": "abcdefghijklmnop", "safe": 1}},
    )
    data = event_to_dict(event)
    assert "abcdefghijklmnop" not in json.dumps(data)
    assert data["payload"]["nested"]["safe"] == 1


def test_bridge_and_decision_and_error_shapes() -> None:
    bridge = BridgeInfo(name="telegram", kind="telegram", enabled=True, capabilities=frozenset({"repo:read"}))
    assert bridge_to_dict(bridge)["capabilities"] == ["repo:read"]

    decision = PolicyDecision(allowed=False, requires_approval=True, scope="session:prompt", reason="approval_required")
    assert decision_to_dict(decision)["requires_approval"] is True

    error = FileNotAllowed("api_key=abcdefghijklmnop denied")
    data = error_to_dict(error)
    assert data["error"] == "file_not_allowed"
    assert "abcdefghijklmnop" not in data["message"]
