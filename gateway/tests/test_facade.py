from __future__ import annotations

import pytest

from gateway.bridges.base import BaseBridge, READ_ONLY_CAPABILITIES
from gateway.config import GatewayConfig
from gateway.errors import ApprovalUsed, PolicyDenied, ProjectNotFound
from gateway.facade import Gateway
from gateway.models import (
    BridgeInfo,
    CommitInfo,
    FileContent,
    FileEntry,
    Project,
    ProjectStatus,
    SessionHandoff,
    SessionInfo,
)


class FakeRegistry:
    def __init__(self, projects: list[Project]) -> None:
        self.projects = {item.id: item for item in projects}

    def list_projects(self) -> list[Project]:
        return list(self.projects.values())

    def get(self, project_id: str) -> Project:
        if project_id not in self.projects:
            raise ProjectNotFound(project_id)
        return self.projects[project_id]


class FakeRepo:
    def status(self, project: Project) -> ProjectStatus:
        return ProjectStatus(
            project_id=project.id,
            branch="main",
            head="a" * 40,
            clean=True,
            last_commit=CommitInfo(
                hash="a" * 40,
                short_hash="a" * 7,
                subject="initial",
                author="Test <test@example.invalid>",
                committed_at="2026-01-01T00:00:00Z",
            ),
            captured_at="2026-01-01T00:00:00Z",
        )

    def list_files(self, project: Project, path: str = "") -> list[FileEntry]:
        return [FileEntry(path="README.md", kind="file", size=10, readable=True)]

    def read_file(self, project: Project, path: str) -> FileContent:
        return FileContent(path=path, content="# hello\n", bytes_read=8)


class FakeBridge(BaseBridge):
    def __init__(self) -> None:
        super().__init__(
            "telegram",
            kind="telegram",
            enabled=True,
            capabilities=READ_ONLY_CAPABILITIES,
        )
        self.sent: list[object] = []

    def send(self, event: object) -> bool:
        self.sent.append(event)
        return True


def _gateway(tmp_path, *, read_only: bool = True):
    project = Project(
        id="personal/alpha",
        group="personal",
        name="alpha",
        path=str(tmp_path / "personal" / "alpha"),
        remote="https://github.com/example/alpha.git",
    )
    config = GatewayConfig(
        enabled=True,
        read_only=read_only,
        workspace_root=tmp_path,
        excluded_projects=("z2/distributed-config",),
    )
    registry = FakeRegistry([project])
    sessions = type(
        "Sessions",
        (),
        {
            "list_sessions": lambda self, project_id=None: [
                SessionInfo(id="s1", project_id="personal/alpha", title="Work")
            ],
            "get_session": lambda self, session_id: SessionInfo(
                id=session_id, project_id="personal/alpha", title="Work"
            ),
            "handoff": lambda self, session_id: SessionHandoff(
                session_id=session_id,
                project_id="personal/alpha",
                summary="done",
                created_at="2026-01-01T00:00:00Z",
            ),
        },
    )()
    bridge = FakeBridge()
    return Gateway(
        config,
        registry=registry,
        repo=FakeRepo(),
        sessions=sessions,
        bridges=[bridge],
    ), bridge


def test_facade_reads_projects_status_files(tmp_path) -> None:
    gateway, _ = _gateway(tmp_path)
    assert [item.id for item in gateway.list_projects()] == ["personal/alpha"]
    status = gateway.project_status("personal/alpha")
    assert status.branch == "main"
    assert status.last_commit is not None
    assert gateway.read_file("personal/alpha", "README.md").content == "# hello\n"
    assert gateway.list_files("personal/alpha")[0].path == "README.md"
    with pytest.raises(ProjectNotFound):
        gateway.project("missing")


def test_facade_policy_denies_distributed_config_and_execute(tmp_path) -> None:
    gateway, _ = _gateway(tmp_path)
    with pytest.raises(PolicyDenied):
        gateway.project("z2/distributed-config")
    decision = gateway.authorize("session:prompt", project_id="personal/alpha")
    assert decision.allowed is False
    assert decision.reason == "read_only"
    shell = gateway.authorize("shell", project_id="personal/alpha")
    assert shell.allowed is False
    assert shell.reason == "shell_forbidden"


def test_facade_sessions_bridges_events_and_health(tmp_path) -> None:
    gateway, bridge = _gateway(tmp_path)
    assert [item.id for item in gateway.list_sessions("personal/alpha")] == ["s1"]
    assert gateway.handoff("s1").summary == "done"
    bridges = gateway.list_bridges()
    assert len(bridges) == 1
    assert isinstance(bridges[0], BridgeInfo)
    assert bridges[0].name == "telegram"

    gateway.events.publish("gateway.test", {"token": "abcdefghijklmnop"})
    events = gateway.list_events()
    assert len(events) == 1
    assert "abcdefghijklmnop" not in str(events[0].payload)
    health = gateway.health()
    assert health["ok"] is True
    assert health["read_only"] is True
    assert bridge.sent == []


def test_facade_approval_cycle_is_single_use(tmp_path) -> None:
    gateway, _ = _gateway(tmp_path)
    grant = gateway.request_approval(
        "session:prompt", "operator", project_id="personal/alpha", session_id="s1"
    )
    gateway.approve(grant.approval.id, "operator")
    consumed = gateway.consume(
        grant.approval.id,
        grant.nonce,
        scope="session:prompt",
        project_id="personal/alpha",
        session_id="s1",
    )
    assert consumed.status == "used"
    with pytest.raises(ApprovalUsed):
        gateway.consume(
            grant.approval.id,
            grant.nonce,
            scope="session:prompt",
            project_id="personal/alpha",
            session_id="s1",
        )


def test_facade_with_read_only_false_requires_approval(tmp_path) -> None:
    gateway, _ = _gateway(tmp_path, read_only=False)
    decision = gateway.authorize("session:prompt", project_id="personal/alpha", session_id="s1")
    assert decision.allowed is False
    assert decision.requires_approval is True
