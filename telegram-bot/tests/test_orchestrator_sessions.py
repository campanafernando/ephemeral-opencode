from __future__ import annotations

from orchestrator import Orchestrator


class FakeSessions:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def list_sessions(self, project_id=None):
        self.calls.append(("list", project_id))
        return [{"id": "ses_1", "project_id": "personal/alpha", "title": "Trabalho", "status": "idle"}]

    def session(self, session_id):
        self.calls.append(("get", session_id))
        return {"id": session_id, "project_id": "personal/alpha", "title": "Trabalho", "status": "idle"}

    def handoff(self, session_id):
        self.calls.append(("handoff", session_id))
        return {"session_id": session_id, "project_id": "personal/alpha", "summary": "Resumo curto"}


def test_orchestrator_uses_session_bridge_without_gateway():
    bridge = FakeSessions()
    orch = Orchestrator(None, session_bridge=bridge)
    assert "ses_1" in orch.handle("/sessions")
    assert "ses_1" in orch.handle("/session ses_1")
    assert "Resumo curto" in orch.handle("/handoff ses_1")
    assert [call[0] for call in bridge.calls] == ["list", "get", "handoff"]
