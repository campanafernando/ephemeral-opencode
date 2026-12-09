from __future__ import annotations

import logging

from gateway.bridges.base import READ_ONLY_CAPABILITIES, READ_SCOPES
from gateway.bridges.telegram import MAX_MESSAGE_CHARS, TelegramBridge
from gateway.models import CommitInfo, Event, Project, ProjectStatus, SessionHandoff, SessionInfo


def make_event(event_type: str, **payload: object) -> Event:
    return Event(
        id="evt_1",
        type=event_type,
        created_at="2026-01-01T12:00:00Z",
        payload=payload,
    )


class FakeSender:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def __call__(self, text: str) -> None:
        self.messages.append(text)


def test_defaults_are_disabled_and_read_only() -> None:
    bridge = TelegramBridge()
    info = bridge.info()
    assert info.name == "telegram"
    assert info.kind == "chat"
    assert info.enabled is False
    assert info.capabilities == READ_ONLY_CAPABILITIES
    assert bridge.supports("repo:read") is True
    assert bridge.supports("session:prompt") is False
    assert bridge.supports("deploy") is False
    assert bridge.supports("unknown:scope") is False


def test_execute_capabilities_cannot_be_declared_by_telegram() -> None:
    bridge = TelegramBridge(capabilities=READ_ONLY_CAPABILITIES | {"session:prompt", "deploy"})
    assert bridge.capabilities <= READ_SCOPES
    assert "session:prompt" not in bridge.capabilities
    assert "deploy" not in bridge.capabilities
    assert bridge.supports("session:prompt") is False


def test_send_requires_enabled_and_sender() -> None:
    sender = FakeSender()
    event = make_event("project.updated", project_id="personal/alpha")

    assert TelegramBridge(sender=sender).send(event) is False
    assert sender.messages == []

    assert TelegramBridge(enabled=True).send(event) is False
    assert sender.messages == []

    bridge = TelegramBridge(enabled=True, sender=sender)
    assert bridge.send(event) is True
    assert len(sender.messages) == 1
    assert "personal/alpha" in sender.messages[0]


def test_send_swallows_sender_errors_without_leaking_secret(caplog) -> None:
    def failing_sender(_text: str) -> None:
        raise RuntimeError("token=super-secret-token")

    bridge = TelegramBridge(enabled=True, sender=failing_sender)
    with caplog.at_level(logging.WARNING):
        assert bridge.send(make_event("alert", message="hello")) is False
    assert "super-secret-token" not in caplog.text
    assert "telegram sender failed" in caplog.text


def test_render_project_updated() -> None:
    text = TelegramBridge().render_event(
        make_event(
            "project.updated",
            project_id="personal/alpha",
            branch="main",
            commit="abc1234",
            subject="Fix tests",
            clean=True,
            ignored="must-not-appear",
        )
    )
    assert "📦 Projeto atualizado: personal/alpha" in text
    assert "Branch: main" in text
    assert "Commit: abc1234 — Fix tests" in text
    assert "Status: limpo" in text
    assert "must-not-appear" not in text


def test_project_updated_without_optional_data_does_not_invent_fields() -> None:
    text = TelegramBridge().render_event(make_event("project.updated"))
    assert "Projeto atualizado" in text
    assert "Branch:" not in text
    assert "Commit:" not in text
    assert "Status:" not in text


def test_render_session_handoff() -> None:
    text = TelegramBridge().render_event(
        make_event(
            "session.handoff",
            session_id="s1",
            project_id="personal/alpha",
            summary="Trabalho concluído; testes verdes.",
        )
    )
    assert "🧵 Handoff de sessão: s1" in text
    assert "Projeto: personal/alpha" in text
    assert "Trabalho concluído; testes verdes." in text


def test_render_job_status() -> None:
    text = TelegramBridge().render_event(
        make_event(
            "job.status",
            job_id="job_1",
            status="succeeded",
            kind="repo_read",
            project_id="z2/beta",
        )
    )
    assert "⚙️ Job job_1: succeeded" in text
    assert "Tipo: repo_read" in text
    assert "Projeto: z2/beta" in text


def test_render_approval_requested() -> None:
    text = TelegramBridge().render_event(
        make_event(
            "approval.requested",
            approval_id="apr_123",
            scope="session:prompt",
            project_id="personal/alpha",
            session_id="s1",
            requested_by="alice",
            expires_at="2026-01-01T12:05:00Z",
            reason="pedido do usuário",
        )
    )
    assert "🔐 Aprovação solicitada: apr_123" in text
    assert "Escopo: session:prompt" in text
    assert "Solicitado por: alice" in text
    assert "Expira em: 2026-01-01T12:05:00Z" in text
    assert "Motivo: pedido do usuário" in text


def test_render_alert() -> None:
    text = TelegramBridge().render_event(
        make_event("alert", level="critical", message="backup falhou", source="backup-drive")
    )
    assert "⚠️ Alerta (critical): backup falhou" in text
    assert "Origem: backup-drive" in text


def test_unknown_event_is_generic_and_does_not_dump_payload() -> None:
    text = TelegramBridge().render_event(
        make_event(
            "something.new",
            project_id="personal/alpha",
            session_id="s1",
            api_key="do-not-render-this",
        )
    )
    assert "📣 Evento do gateway: something.new" in text
    assert "Projeto: personal/alpha" in text
    assert "Sessão: s1" in text
    assert "do-not-render-this" not in text


def test_unknown_event_type_with_secret_is_redacted() -> None:
    text = TelegramBridge().render_event(
        make_event("api_key=very-secret", project_id="personal/alpha")
    )
    assert "very-secret" not in text


def test_render_redacts_pii_and_credentials() -> None:
    text = TelegramBridge().render_event(
        make_event(
            "alert",
            message=(
                "contato user@example.com telefone +55 11 99999-0000 "
                "api_key=super-secret"
            ),
        )
    )
    assert "user@example.com" not in text
    assert "+55 11 99999-0000" not in text
    assert "super-secret" not in text
    assert "<EMAIL>" in text
    assert "<PHONE_E164>" in text


def test_render_neutralises_html_markup() -> None:
    text = TelegramBridge().render_event(
        make_event("alert", message="<b>oi</b><script>alert(1)</script>")
    )
    assert "<b>" not in text
    assert "<script>" not in text
    assert "‹b›oi‹/b›" in text


def test_render_is_bounded() -> None:
    text = TelegramBridge().render_event(make_event("alert", message="x" * 10_000))
    assert len(text) <= MAX_MESSAGE_CHARS
    assert "…" in text


def test_render_malformed_event_never_raises() -> None:
    class BrokenEvent:
        id = None
        type = None
        created_at = None
        payload = None

    text = TelegramBridge().render_event(BrokenEvent())  # type: ignore[arg-type]
    assert text
    assert "Evento do gateway" in text


def test_max_chars_is_configurable_but_bounded() -> None:
    bridge = TelegramBridge(max_chars=80)
    text = bridge.render_event(make_event("alert", message="x" * 1_000))
    assert len(text) <= 80
    assert TelegramBridge(max_chars=99_999).max_chars == MAX_MESSAGE_CHARS


def test_render_project_list_never_includes_paths_or_remotes() -> None:
    projects = [
        Project(
            id="personal/alpha",
            group="personal",
            name="alpha",
            path="/srv/secret/alpha",
            remote="https://user:operator@example.com/example/alpha.git",
        ),
        Project(
            id="z2/beta",
            group="z2",
            name="beta",
            path="/srv/secret/beta",
            remote="https://github.com/example/beta.git",
        ),
        Project(
            id="z2/distributed-config",
            group="z2",
            name="distributed-config",
            path="/srv/secret/distributed-config",
            restricted=True,
        ),
    ]
    text = TelegramBridge().render_projects(projects)
    assert "personal/alpha" in text
    assert "z2/beta" in text
    assert "distributed-config" not in text
    assert "/srv/" not in text
    assert "user:pw" not in text
    assert "github.com" not in text
    assert text.index("personal/alpha") < text.index("z2/beta")


def test_render_project_detail_and_status() -> None:
    project = Project(
        id="personal/alpha",
        group="personal",
        name="alpha",
        path="/srv/secret/alpha",
        remote="https://user:operator@example.com/example/alpha.git",
    )
    status = ProjectStatus(
        project_id="personal/alpha",
        branch="main",
        head="abcdef123456",
        ahead=2,
        behind=1,
        modified=3,
        staged=1,
        untracked=2,
        conflicted=0,
        clean=False,
        last_commit=CommitInfo(
            hash="abcdef123456",
            short_hash="abcdef1",
            subject="Fix api_key=secret",
            author="Dev",
            committed_at="2026-01-01T00:00:00Z",
        ),
        diff_summary="src/app.py | 2 +-\n" + "x" * 5_000,
    )
    text = TelegramBridge().render_project(project, status)
    assert "personal/alpha" in text
    assert "Branch: main" in text
    assert "3 modificado(s)" in text
    assert "abcdef1" in text
    assert "api_key=secret" not in text
    assert "/srv/" not in text
    assert "user:pw" not in text
    assert len(text) <= MAX_MESSAGE_CHARS


def test_render_sessions_and_handoff_are_metadata_only() -> None:
    sessions = [
        SessionInfo(
            id="s1",
            project_id="personal/alpha",
            title="user@example.com work",
            status="idle",
            updated_at="2026-01-01T00:00:00Z",
        ),
        SessionInfo(
            id="s2",
            project_id="z2/beta",
            title="Beta",
            status="active",
            updated_at="2026-01-02T00:00:00Z",
        ),
    ]
    text = TelegramBridge().render_sessions(sessions)
    assert "s1" in text
    assert "s2" in text
    assert "user@example.com" not in text
    assert "<EMAIL>" in text
    assert "conversation" not in text.lower()

    handoff = SessionHandoff(
        session_id="s1",
        project_id="personal/alpha",
        summary="Resumo seguro com telefone +55 11 99999-0000",
        deep_link="https://example.invalid/session?token=super-secret",
        created_at="2026-01-01T00:00:00Z",
    )
    rendered = TelegramBridge().render_handoff(handoff)
    assert "s1" in rendered
    assert "Resumo seguro" in rendered
    assert "+55 11 99999-0000" not in rendered
    assert "super-secret" not in rendered
    assert "example.invalid" not in rendered


def test_empty_snapshots_have_friendly_text() -> None:
    bridge = TelegramBridge()
    assert "nenhum projeto" in bridge.render_projects([])
    assert "nenhuma sessão" in bridge.render_sessions([])


def test_bridge_never_opens_sockets(monkeypatch) -> None:
    import socket

    def explode(*_args, **_kwargs):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "socket", explode)
    sender = FakeSender()
    bridge = TelegramBridge(enabled=True, sender=sender)
    event = make_event("project.updated", project_id="personal/alpha")
    assert bridge.send(event) is True
    assert bridge.render_projects(
        [Project(id="personal/alpha", group="personal", name="alpha", path="/srv/secret/alpha")]
    )
    assert bridge.render_sessions(
        [SessionInfo(id="s1", project_id="personal/alpha", title="Alpha", status="idle")]
    )
    assert len(sender.messages) == 1
