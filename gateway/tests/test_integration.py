from __future__ import annotations

import pytest

from gateway.adapters.repo import RepoAdapter
from gateway.config import GatewayConfig
from gateway.errors import FileNotAllowed, PathNotAllowed, PolicyDenied, SessionNotFound
from gateway.facade import Gateway
from gateway.registry import ProjectRegistry


def _gateway(fake_workspace, *, read_only: bool = True) -> Gateway:
    config = GatewayConfig(
        enabled=True,
        read_only=read_only,
        workspace_root=fake_workspace.root,
        projects_file=fake_workspace.projects_file,
        excluded_projects=("z2/distributed-config",),
    )
    registry = ProjectRegistry(config)
    repo = RepoAdapter(config, registry=registry)
    return Gateway(config, registry=registry, repo=repo)


def test_integration_list_projects_excludes_restricted(fake_workspace) -> None:
    gateway = _gateway(fake_workspace)
    ids = [project.id for project in gateway.list_projects()]
    assert "personal/alpha" in ids
    assert "personal/discovered" in ids
    assert "z2/beta" in ids
    assert "infra/gamma" in ids
    assert "z2/distributed-config" not in ids
    assert ids == sorted(ids)


def test_integration_status_and_files(fake_workspace) -> None:
    gateway = _gateway(fake_workspace)
    status = gateway.project_status("personal/alpha")
    assert status.branch == "main"
    assert status.clean is False
    assert status.modified >= 1
    assert status.untracked >= 1
    assert status.last_commit is not None
    assert status.last_commit.subject == "commit 2"

    readme = gateway.read_file("personal/alpha", "README.md")
    assert "commit 2" in readme.content
    assert readme.redacted is False

    with pytest.raises(FileNotAllowed):
        gateway.read_file("personal/alpha", ".env")
    with pytest.raises(FileNotAllowed):
        gateway.read_file("personal/alpha", "private.pem")
    with pytest.raises(PathNotAllowed):
        gateway.read_file("personal/alpha", "../beta/README.md")


def test_integration_policy_denies_restricted_and_execution(fake_workspace) -> None:
    gateway = _gateway(fake_workspace)
    with pytest.raises(PolicyDenied):
        gateway.project("z2/distributed-config")
    decision = gateway.authorize("session:prompt", project_id="personal/alpha")
    assert decision.allowed is False
    assert decision.reason == "read_only"
    assert gateway.authorize("shell").allowed is False


def test_integration_sessions_stub_and_events(fake_workspace) -> None:
    gateway = _gateway(fake_workspace)
    assert gateway.list_sessions() == []
    with pytest.raises(SessionNotFound):
        gateway.session("missing")
    event = gateway.events.publish("gateway.test", {"token": "abcdefghijklmnop"})
    assert gateway.list_events()[0].id == event.id
    assert "abcdefghijklmnop" not in str(event.payload)
    assert gateway.health()["projects"] == len(gateway.list_projects())


def test_integration_read_only_false_still_requires_approval(fake_workspace) -> None:
    gateway = _gateway(fake_workspace, read_only=False)
    decision = gateway.authorize(
        "session:prompt", project_id="personal/alpha", session_id="s1"
    )
    assert decision.allowed is False
    assert decision.requires_approval is True
