from __future__ import annotations

import httpx
import pytest

from gateway_client import GatewayClient, GatewayError
from orchestrator import (
    GENERIC_ERROR,
    NOT_CONFIGURED_ERROR,
    Orchestrator,
)

BASE = "http://gateway.example.test"
TOKEN = "test-gateway-token-not-real"

PROJECTS = [{"id": "personal/alpha"}, {"id": "z2/beta"}]
STATUS = {
    "project_id": "personal/alpha",
    "branch": "main",
    "head": "abcdef1234567890",
    "clean": True,
    "staged": 0,
    "modified": 0,
    "untracked": 0,
    "conflicted": 0,
    "ahead": 1,
    "behind": 0,
    "last_commit": {
        "short_hash": "abc1234",
        "subject": "Add feature",
        "committed_at": "2026-12-03T10:00:00Z",
    },
    "diff_summary": "diff --git a/x b/x\n+hello",
    "captured_at": "2026-12-03T12:00:00Z",
}
SESSIONS = [
    {
        "id": "ses_abc",
        "project_id": "personal/alpha",
        "status": "active",
        "title": "Trabalho",
        "updated_at": "2026-12-03T11:00:00Z",
    },
    {
        "id": "ses_def",
        "project_id": "z2/beta",
        "status": "idle",
        "title": "",
        "updated_at": "2026-12-02T11:00:00Z",
    },
]
SESSION = {
    "id": "ses_abc",
    "project_id": "personal/alpha",
    "status": "active",
    "title": "Trabalho",
    "source": "stub",
    "created_at": "2026-12-01T10:00:00Z",
    "updated_at": "2026-12-03T11:00:00Z",
    "read_only": True,
}
HANDOFF = {
    "session_id": "ses_abc",
    "project_id": "personal/alpha",
    "summary": "Resumo do trabalho.\n- item concluído",
    "deep_link": "https://internal.example/secret-link",
    "created_at": "2026-12-03T11:00:00Z",
}
JOBS = [
    {
        "job_id": "job_1",
        "status": "running",
        "kind": "repo_read",
        "project_id": "personal/alpha",
        "created_at": "2026-12-03T10:00:00Z",
        "updated_at": "2026-12-03T10:01:00Z",
    },
    {
        "job_id": "job_2",
        "status": "failed",
        "kind": "repo_read",
        "project_id": "z2/beta",
        "error_code": "git_timeout",
        "created_at": "2026-12-03T09:00:00Z",
        "updated_at": "2026-12-03T09:01:00Z",
    },
]
JOB = {
    "job_id": "job_1",
    "status": "succeeded",
    "kind": "repo_read",
    "scope": "repo:read",
    "project_id": "personal/alpha",
    "created_at": "2026-12-03T10:00:00Z",
    "updated_at": "2026-12-03T10:01:00Z",
    "result": {"branch": "main"},
    "error": None,
}
EVENTS = [
    {
        "sequence": 1,
        "type": "job.queued",
        "created_at": "2026-12-03T10:00:00Z",
        "project_id": "personal/alpha",
        "job_id": "job_1",
    },
    {
        "sequence": 2,
        "type": "job.succeeded",
        "created_at": "2026-12-03T10:01:00Z",
        "project_id": "personal/alpha",
        "job_id": "job_1",
    },
]
HEALTH = {
    "schema_version": "gateway/v1",
    "ok": True,
    "gateway": {
        "enabled": True,
        "queue": "gateway",
        "store": "ok",
        "executor_configured": False,
        "version": "gateway/v1",
    },
}


class FakeGateway:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []
        self.errors: dict[str, BaseException] = {}
        self.projects = [dict(item) for item in PROJECTS]
        self.status = dict(STATUS)
        self.sessions = [dict(item) for item in SESSIONS]
        self.session_data = dict(SESSION)
        self.handoff_data = dict(HANDOFF)
        self.jobs = [dict(item) for item in JOBS]
        self.job_data = dict(JOB)
        self.events = [dict(item) for item in EVENTS]
        self.health_data = {
            **HEALTH,
            "gateway": dict(HEALTH["gateway"]),
        }

    def _record(self, name: str, *args, **kwargs):
        self.calls.append((name, args, kwargs))
        error = self.errors.get(name)
        if error is not None:
            raise error

    def health(self):
        self._record("health")
        return self.health_data

    def list_projects(self):
        self._record("list_projects")
        return self.projects

    def project(self, project_id):
        self._record("project", project_id)
        return {"id": project_id}

    def project_status(self, project_id):
        self._record("project_status", project_id)
        return self.status

    def list_sessions(self, project_id=None):
        if project_id is None:
            self._record("list_sessions")
        else:
            self._record("list_sessions", project_id=project_id)
        return [
            item
            for item in self.sessions
            if project_id is None or item.get("project_id") == project_id
        ]

    def session(self, session_id):
        self._record("session", session_id)
        return self.session_data if session_id == self.session_data["id"] else None

    def handoff(self, session_id):
        self._record("handoff", session_id)
        return self.handoff_data if session_id == self.handoff_data["session_id"] else None

    def list_jobs(self, limit=20, status=None):
        self._record("list_jobs", limit=limit, status=status)
        return self.jobs

    def job(self, job_id):
        self._record("job", job_id)
        return self.job_data if job_id == self.job_data["job_id"] else None

    def list_events(self, since=0, limit=50):
        self._record("list_events", since=since, limit=limit)
        return self.events

    def request_approval(self, *args, **kwargs):  # pragma: no cover - must stay unused
        self._record("request_approval", *args, **kwargs)
        raise AssertionError("orchestrator must never create approvals")

    def approve(self, *args, **kwargs):  # pragma: no cover - must stay unused
        self._record("approve", *args, **kwargs)
        raise AssertionError("orchestrator must never approve")

    def deny(self, *args, **kwargs):  # pragma: no cover - must stay unused
        self._record("deny", *args, **kwargs)
        raise AssertionError("orchestrator must never deny")


def make_orchestrator(**kwargs):
    gateway = FakeGateway()
    return gateway, Orchestrator(gateway, **kwargs)


def last_call(gateway: FakeGateway, name: str):
    matching = [call for call in gateway.calls if call[0] == name]
    assert matching, f"{name} was not called: {gateway.calls!r}"
    return matching[-1]


def test_projects_command_is_case_insensitive_and_compact():
    gateway, orchestrator = make_orchestrator()
    text = orchestrator.handle("/PROJECTS@Assistant")
    assert text is not None
    assert "Projetos (2)" in text
    assert "personal/alpha" in text
    assert "z2/beta" in text
    assert len(gateway.calls) == 1
    assert gateway.calls[0][0] == "list_projects"


def test_project_command_shows_status_and_commit():
    gateway, orchestrator = make_orchestrator()
    text = orchestrator.handle("/project personal/alpha")
    assert text is not None
    assert "personal/alpha" in text
    assert "main" in text
    assert "abc1234" in text
    assert "Add feature" in text
    assert "Limpo: sim" in text
    assert last_call(gateway, "project_status")[1] == ("personal/alpha",)


def test_project_command_requires_valid_id_without_network():
    gateway, orchestrator = make_orchestrator()
    assert "/project" in orchestrator.handle("/project")
    invalid = orchestrator.handle("/project ../etc/passwd")
    assert invalid is not None
    assert "inválido" in invalid.lower()
    assert gateway.calls == []


def test_sessions_all_and_filtered():
    gateway, orchestrator = make_orchestrator()
    all_sessions = orchestrator.handle("/sessions")
    assert all_sessions is not None
    assert "Sessões (2)" in all_sessions
    assert "ses_abc [active]" in all_sessions
    assert gateway.calls[-1] == ("list_sessions", (), {})

    filtered = orchestrator.handle("/sessions personal/alpha")
    assert filtered is not None
    assert "Sessões em personal/alpha (1)" in filtered
    assert "ses_def" not in filtered
    assert last_call(gateway, "list_sessions")[2] == {"project_id": "personal/alpha"}


def test_session_command_and_fallback():
    gateway, orchestrator = make_orchestrator()
    text = orchestrator.handle("/session ses_abc")
    assert text is not None
    assert "Sessão: ses_abc" in text
    assert "Status: active" in text
    assert "Trabalho" in text
    assert last_call(gateway, "session")[1] == ("ses_abc",)

    gateway.session = None  # type: ignore[assignment]
    fallback = orchestrator.handle("/session ses_abc")
    assert fallback is not None
    assert "Sessão: ses_abc" in fallback
    assert last_call(gateway, "list_sessions")[0] == "list_sessions"

    assert "não encontrada" in (orchestrator.handle("/session ses_missing") or "")
    assert "/session" in (orchestrator.handle("/session") or "")


def test_handoff_command_hides_deep_link():
    gateway, orchestrator = make_orchestrator()
    text = orchestrator.handle("/handoff ses_abc")
    assert text is not None
    assert "Handoff da sessão ses_abc" in text
    assert "Resumo do trabalho." in text
    assert "internal.example" not in text
    assert last_call(gateway, "handoff")[1] == ("ses_abc",)
    assert "/handoff" in (orchestrator.handle("/handoff") or "")


def test_jobs_and_job_commands():
    gateway, orchestrator = make_orchestrator()
    listing = orchestrator.handle("/jobs")
    assert listing is not None
    assert "Jobs (2)" in listing
    assert "job_1 [running]" in listing
    assert "job_2 [failed]" in listing
    assert "git_timeout" in listing
    assert last_call(gateway, "list_jobs")[2] == {"limit": 20, "status": None}

    limited = orchestrator.handle("/jobs 5")
    assert limited is not None
    assert last_call(gateway, "list_jobs")[2] == {"limit": 5, "status": None}
    assert "/jobs" in (orchestrator.handle("/jobs many") or "")

    job = orchestrator.handle("/job job_1")
    assert job is not None
    assert "Job: job_1" in job
    assert "succeeded" in job
    assert "repo:read" in job
    assert "Resultado: disponível" in job
    assert "/job" in (orchestrator.handle("/job") or "")


def test_events_command_and_argument_validation():
    gateway, orchestrator = make_orchestrator()
    text = orchestrator.handle("/events")
    assert text is not None
    assert "Eventos (2, desde 0)" in text
    assert "job.queued" in text
    assert "Próximo cursor: 2" in text
    assert last_call(gateway, "list_events")[2] == {"since": 0, "limit": 50}

    since_text = orchestrator.handle("/events 2")
    assert since_text is not None
    assert last_call(gateway, "list_events")[2] == {"since": 2, "limit": 50}
    assert "/events" in (orchestrator.handle("/events -1") or "")
    assert "/events" in (orchestrator.handle("/events abc") or "")


def test_gateway_health_enabled_and_disabled():
    gateway, orchestrator = make_orchestrator()
    text = orchestrator.handle("/gateway")
    assert text is not None
    assert "Gateway: habilitado" in text
    assert "store: ok" in text
    assert "executor: não configurado" in text
    assert TOKEN not in text

    gateway.health_data = {
        "schema_version": "gateway/v1",
        "ok": True,
        "gateway": {"enabled": False, "queue": "gateway", "store": "disabled"},
    }
    disabled = orchestrator.handle("/gw")
    assert disabled is None  # unknown command, not a gateway operation
    disabled = orchestrator.handle("/gateway")
    assert disabled is not None
    assert "desabilitado" in disabled
    assert "desligadas" in disabled


@pytest.mark.parametrize(
    ("text", "method", "args", "kwargs"),
    [
        ("quais projetos existem?", "list_projects", (), {}),
        ("list projects", "list_projects", (), {}),
        ("quais repositórios?", "list_projects", (), {}),
        ("list repositories", "list_projects", (), {}),
        ("status do projeto personal/alpha", "project_status", ("personal/alpha",), {}),
        ("project status personal/alpha", "project_status", ("personal/alpha",), {}),
        ("status of project personal/alpha", "project_status", ("personal/alpha",), {}),
        ("status de personal/alpha", "project_status", ("personal/alpha",), {}),
        (
            "liste as sessões do projeto personal/alpha",
            "list_sessions",
            (),
            {"project_id": "personal/alpha"},
        ),
        (
            "sessions for personal/alpha",
            "list_sessions",
            (),
            {"project_id": "personal/alpha"},
        ),
        ("which sessions are active?", "list_sessions", (), {}),
        ("handoff da sessão ses_abc", "handoff", ("ses_abc",), {}),
        ("session summary ses_abc", "handoff", ("ses_abc",), {}),
        ("handoff ses_abc", "handoff", ("ses_abc",), {}),
        ("quais jobs estão rodando?", "list_jobs", (), {"limit": 20, "status": "running"}),
        ("list jobs", "list_jobs", (), {"limit": 20, "status": None}),
        ("failed jobs", "list_jobs", (), {"limit": 20, "status": "failed"}),
        ("which jobs are running?", "list_jobs", (), {"limit": 20, "status": "running"}),
        ("últimos 5 eventos", "list_events", (), {"since": 0, "limit": 5}),
        ("events since 5", "list_events", (), {"since": 5, "limit": 50}),
        ("gateway está saudável?", "health", (), {}),
        ("gateway status", "health", (), {}),
        ("gateway", "health", (), {}),
        ("is the gateway up?", "health", (), {}),
        ("how is the gateway?", "health", (), {}),
    ],
)
def test_natural_language_maps_to_read_only_calls(text, method, args, kwargs):
    gateway, orchestrator = make_orchestrator()
    reply = orchestrator.handle(text)
    assert reply is not None, text
    call = last_call(gateway, method)
    assert call[1] == args
    assert call[2] == kwargs


def test_generic_question_returns_none_and_does_not_touch_gateway():
    gateway, orchestrator = make_orchestrator()
    for text in (
        "como funciona o backup do workspace?",
        "o que é o gateway?",
        "como funcionam os jobs?",
        "como funciona o handoff de sessão?",
        "qual o status do backup?",
        "quem é você?",
        "/help",
        "/status",
        "",
        None,
    ):
        assert orchestrator.handle(text) is None, text
    assert gateway.calls == []


@pytest.mark.parametrize(
    ("error", "needle"),
    [
        (GatewayError("unauthorized", 401), "autenticação"),
        (GatewayError("forbidden", 403), "permissão"),
        (GatewayError("not_found", 404), "Não encontrei"),
        (GatewayError("conflict", 409), "conflito"),
        (GatewayError("unavailable", 503), "indisponível"),
        (GatewayError("timeout"), "a tempo"),
        (GatewayError("network"), "falar com o gateway"),
        (GatewayError("rate_limit", 429), "limitando"),
        (GatewayError("invalid_response", 200), "resposta inválida"),
        (GatewayError("server", 500), "Não consegui consultar"),
    ],
)
def test_gateway_errors_are_friendly_and_sanitized(error, needle):
    gateway, orchestrator = make_orchestrator()
    gateway.errors["list_projects"] = error
    text = orchestrator.handle("/projects")
    assert text is not None
    assert needle in text
    assert "http_" not in text
    assert TOKEN not in text
    assert "Traceback" not in text


def test_unexpected_error_is_generic_and_does_not_leak_details():
    gateway, orchestrator = make_orchestrator()
    gateway.errors["list_projects"] = RuntimeError("super-secret internal detail")
    text = orchestrator.handle("/projects")
    assert text == GENERIC_ERROR
    assert "super-secret" not in text


def test_missing_gateway_is_reported_but_generic_question_stays_none():
    orchestrator = Orchestrator(None)
    assert orchestrator.handle("/projects") == NOT_CONFIGURED_ERROR
    assert orchestrator.handle("gateway status") == NOT_CONFIGURED_ERROR
    assert orchestrator.handle("como funciona o backup?") is None


def test_redaction_of_secrets_pii_and_absolute_paths():
    gateway, orchestrator = make_orchestrator()
    secret_nonce = "a" * 64
    opaque_nonce = "A" * 43
    gateway.status["diff_summary"] = (
        "password=EXAMPLE_PASSWORD_VALUE\n"
        "API_KEY: sk-test-EXAMPLE1234\n"
        "contato ops@example.com\n"
        "CPF 111.111.111-11\n"
        "telefone +55 11 99999-0000\n"
        "arquivo /home/user/private/secret.txt\n"
        "atalho /private\n"
        f"nonce {secret_nonce}\n"
        f"opaco {opaque_nonce}"
    )
    gateway.handoff_data["summary"] = "token=abcd1234 e /root/.config/opencode"
    gateway.sessions[0]["title"] = "contato ops@example.com"
    gateway.health_data["token"] = "health-secret-value"
    gateway.events[0]["payload"] = {"nonce": secret_nonce, "token": "event-secret"}

    combined = "\n".join(
        value
        for value in (
            orchestrator.handle("/project personal/alpha"),
            orchestrator.handle("/sessions"),
            orchestrator.handle("/handoff ses_abc"),
            orchestrator.handle("/gateway"),
            orchestrator.handle("/events"),
        )
        if value
    )
    assert "EXAMPLE_PASSWORD_VALUE" not in combined
    assert "sk-test" not in combined
    assert "ops@example.com" not in combined
    assert "111.111.111-11" not in combined
    assert "99999-9999" not in combined
    assert "/home/user" not in combined
    assert "/private" not in combined
    assert "/root/.config" not in combined
    assert secret_nonce not in combined
    assert opaque_nonce not in combined
    assert "health-secret-value" not in combined
    assert "event-secret" not in combined
    assert "<REDACTED>" in combined
    assert "<EMAIL>" in combined
    assert "<CPF>" in combined
    assert "<TELEFONE>" in combined
    assert "<PATH>" in combined


def test_output_is_truncated_to_the_configured_limit_and_hard_cap():
    gateway, _ = make_orchestrator()
    gateway.projects = [
        {"id": f"personal/project-{index:03d}-{'x' * 40}"} for index in range(100)
    ]
    small = Orchestrator(gateway, max_reply_chars=200)
    text = small.handle("/projects")
    assert text is not None
    assert len(text) <= 200
    assert text.endswith("…")

    gateway.jobs = [
        {
            "job_id": f"job_{index:04d}-{'y' * 70}",
            "status": "running",
            "kind": "repo_read-" + "k" * 40,
            "project_id": "personal/" + "z" * 30,
            "updated_at": "2026-12-03T10:00:00Z",
        }
        for index in range(80)
    ]
    hard_capped = Orchestrator(gateway, max_reply_chars=5000)
    assert hard_capped.max_reply_chars == 3500
    long_text = hard_capped.handle("/jobs")
    assert long_text is not None
    assert len(long_text) <= 3500
    assert long_text.endswith("…")


def test_orchestrator_never_calls_write_methods():
    gateway, orchestrator = make_orchestrator()
    for text in (
        "/projects",
        "/project personal/alpha",
        "/sessions",
        "/session ses_abc",
        "/handoff ses_abc",
        "/jobs",
        "/job job_1",
        "/events",
        "/gateway",
        "quais jobs estão rodando?",
        "gateway status",
    ):
        assert orchestrator.handle(text) is not None, text
    write_names = {"request_approval", "approve", "deny"}
    assert not [call for call in gateway.calls if call[0] in write_names]


def test_end_to_end_with_mock_transport_and_no_real_network():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path in {"/api/gateway/projects", "/api/gateway/health"}
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        if request.url.path.endswith("/health"):
            return httpx.Response(200, json={"schema_version": "gateway/v1", "ok": True})
        return httpx.Response(
            200,
            json={"schema_version": "gateway/v1", "projects": [{"id": "personal/alpha"}]},
        )

    http = httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0)
    gateway = GatewayClient(BASE, TOKEN, client=http)
    orchestrator = Orchestrator(gateway)
    assert "personal/alpha" in (orchestrator.handle("/projects") or "")
    assert "Gateway: resposta recebida" in (orchestrator.handle("/gateway") or "")
