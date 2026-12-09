from __future__ import annotations

import json

import httpx
import pytest

from gateway_client import GatewayClient, GatewayError

BASE = "http://gateway.example.test"
TOKEN = "test-gateway-token-not-real"
SCHEMA = "gateway/v1"


def make_client(handler, **kwargs) -> GatewayClient:
    http = httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0)
    return GatewayClient(BASE, TOKEN, client=http, **kwargs)


def _json(payload, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=payload)


def test_health_is_publicly_addressed_and_bearer_is_sent():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/gateway/health"
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        return _json(
            {
                "schema_version": SCHEMA,
                "ok": True,
                "gateway": {"enabled": False, "queue": "gateway"},
            }
        )

    body = make_client(handler).health()
    assert body["schema_version"] == SCHEMA
    assert body["gateway"]["enabled"] is False


def test_repr_never_contains_the_token():
    client = GatewayClient(BASE, TOKEN, client=httpx.Client(transport=httpx.MockTransport(lambda r: _json({}))))
    assert TOKEN not in repr(client)
    assert TOKEN not in str(client)
    assert "configured=True" in repr(client)


def test_status_endpoint_is_authenticated():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/gateway/status"
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        return _json(
            {
                "schema_version": SCHEMA,
                "queues": {"gateway": 0},
                "worker": "ok",
            }
        )

    body = make_client(handler).status()
    assert body["worker"] == "ok"


def test_list_projects_accepts_projects_and_items_envelopes():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/gateway/projects"
        calls["n"] += 1
        key = "projects" if calls["n"] == 1 else "items"
        return _json({"schema_version": "gateway/v2-beta", key: [{"id": "personal/alpha"}]})

    client = make_client(handler)
    assert client.list_projects() == [{"id": "personal/alpha"}]
    assert client.list_projects() == [{"id": "personal/alpha"}]


def test_project_and_status_keep_nested_project_id_in_the_path():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path.endswith("/status"):
            return _json(
                {
                    "schema_version": SCHEMA,
                    "status": {"project_id": "personal/alpha", "branch": "main"},
                }
            )
        return _json(
            {"schema_version": SCHEMA, "project": {"id": "personal/alpha", "group": "personal"}}
        )

    client = make_client(handler)
    assert client.project("personal/alpha") == {
        "id": "personal/alpha",
        "group": "personal",
    }
    assert client.project_status("personal/alpha") == {
        "project_id": "personal/alpha",
        "branch": "main",
    }
    assert seen == [
        "/api/gateway/projects/personal/alpha",
        "/api/gateway/projects/personal/alpha/status",
    ]


def test_list_sessions_filters_and_supports_optional_project():
    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        return _json(
            {"schema_version": SCHEMA, "sessions": [{"id": "ses_abc", "status": "active"}]}
        )

    client = make_client(handler)
    assert client.list_sessions() == [{"id": "ses_abc", "status": "active"}]
    assert client.list_sessions("personal/alpha") == [{"id": "ses_abc", "status": "active"}]
    assert seen == [{}, {"project_id": "personal/alpha"}]


def test_session_and_handoff_extract_inner_objects():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/handoff"):
            return _json(
                {
                    "schema_version": SCHEMA,
                    "handoff": {"session_id": "ses_abc", "summary": "ok"},
                }
            )
        assert request.url.path == "/api/gateway/sessions/ses_abc"
        return _json(
            {"schema_version": SCHEMA, "session": {"id": "ses_abc", "status": "idle"}}
        )

    client = make_client(handler)
    assert client.session("ses_abc") == {"id": "ses_abc", "status": "idle"}
    assert client.handoff("ses_abc") == {"session_id": "ses_abc", "summary": "ok"}


def test_list_jobs_sends_limit_and_optional_status():
    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        return _json({"schema_version": SCHEMA, "jobs": [{"job_id": "job_1"}]})

    client = make_client(handler)
    assert client.list_jobs() == [{"job_id": "job_1"}]
    assert client.list_jobs(limit=5, status="running") == [{"job_id": "job_1"}]
    assert seen == [{"limit": "20"}, {"limit": "5", "status": "running"}]

    def fail(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected for an empty id")

    with pytest.raises(GatewayError) as exc:
        make_client(fail).job("  ")
    assert exc.value.kind == "invalid_request"


def test_job_and_events_queries():
    seen: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, dict(request.url.params)))
        if request.url.path.endswith("/events"):
            return _json(
                {
                    "schema_version": SCHEMA,
                    "events": [{"sequence": 3, "type": "job.queued"}],
                    "next_since": "3",
                }
            )
        return _json(
            {"schema_version": SCHEMA, "job": {"job_id": "job_1", "status": "queued"}}
        )

    client = make_client(handler)
    assert client.job("job_1") == {"job_id": "job_1", "status": "queued"}
    assert client.list_events() == [{"sequence": 3, "type": "job.queued"}]
    assert client.list_events(since=7, limit=10) == [{"sequence": 3, "type": "job.queued"}]
    assert seen[0] == ("/api/gateway/jobs/job_1", {})
    assert seen[1] == ("/api/gateway/events", {"since": "0", "limit": "50"})
    assert seen[2] == ("/api/gateway/events", {"since": "7", "limit": "10"})


def test_request_approval_sends_only_explicit_fields_and_returns_nonce():
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/gateway/approvals"
        captured.update(json.loads(request.content))
        return _json(
            {
                "schema_version": SCHEMA,
                "approval_id": "apr_1",
                "status": "pending",
                "nonce": "nonce-returned-once",
            },
            201,
        )

    body = make_client(handler).request_approval(
        "session:prompt",
        "personal/alpha",
        session_id="ses_abc",
        params={"prompt_sha256": "sha256:abc"},
    )
    assert body["nonce"] == "nonce-returned-once"
    assert captured == {
        "scope": "session:prompt",
        "project_id": "personal/alpha",
        "session_id": "ses_abc",
        "params": {"prompt_sha256": "sha256:abc"},
        "requested_by": "telegram:operator",
        "ttl_seconds": 300,
    }


@pytest.mark.parametrize(
    ("action", "expected_path"),
    [("approve", "/api/gateway/approvals/apr_1/approve"), ("deny", "/api/gateway/approvals/apr_1/deny")],
)
def test_approve_and_deny_require_nonce(action, expected_path):
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == expected_path
        captured.update(json.loads(request.content))
        return _json(
            {
                "schema_version": SCHEMA,
                "approval": {"approval_id": "apr_1", "status": "approved"},
            }
        )

    client = make_client(handler)
    result = getattr(client, action)("apr_1", "nonce-value", approver="telegram:operator")
    assert result == {"approval_id": "apr_1", "status": "approved"}
    assert captured == {"nonce": "nonce-value", "approver": "telegram:operator"}

    with pytest.raises(GatewayError) as exc:
        getattr(make_client(lambda r: _json({})), action)("apr_1", "")
    assert exc.value.kind == "invalid_request"


@pytest.mark.parametrize(
    ("status", "kind"),
    [(401, "unauthorized"), (403, "forbidden"), (404, "not_found"), (409, "conflict"), (503, "unavailable")],
)
def test_http_errors_become_sanitized_gateway_errors(status, kind):
    secret = "super-secret-token-should-not-leak"
    body = {
        "schema_version": SCHEMA,
        "error": "server_error",
        "message": f"https://internal.example/{secret}",
        "request_id": "req_1",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return _json(body, status)

    with pytest.raises(GatewayError) as exc:
        make_client(handler).health()
    error = exc.value
    assert error.kind == kind
    assert error.status == status
    assert error.status_code == status
    for rendered in (str(error), repr(error)):
        assert secret not in rendered
        assert "internal.example" not in rendered
        assert TOKEN not in rendered


def test_timeout_and_network_are_classified_without_details():
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("boom")

    with pytest.raises(GatewayError) as exc:
        make_client(timeout_handler).health()
    assert exc.value.kind == "timeout"
    assert "http" not in str(exc.value)

    def network_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    with pytest.raises(GatewayError) as exc:
        make_client(network_handler).health()
    assert exc.value.kind == "network"


@pytest.mark.parametrize(
    "payload",
    [
        {"ok": True},
        {"schema_version": "", "ok": True},
        {"schema_version": 1, "ok": True},
    ],
)
def test_invalid_schema_version_is_rejected(payload):
    with pytest.raises(GatewayError) as exc:
        make_client(lambda r: _json(payload)).health()
    assert exc.value.kind == "invalid_response"


def test_invalid_json_and_non_object_are_rejected():
    with pytest.raises(GatewayError) as exc:
        make_client(lambda r: httpx.Response(200, text="not-json")).health()
    assert exc.value.kind == "invalid_response"

    with pytest.raises(GatewayError) as exc:
        make_client(lambda r: _json([1, 2, 3])).health()
    assert exc.value.kind == "invalid_response"


def test_base_url_may_already_include_the_gateway_prefix():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/gateway/health"
        return _json({"schema_version": SCHEMA, "ok": True})

    http = httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0)
    client = GatewayClient(f"{BASE}/api/gateway", TOKEN, client=http)
    assert client.health()["ok"] is True


def test_missing_base_url_fails_closed_without_network():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    http = httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0)
    client = GatewayClient("", TOKEN, client=http)
    with pytest.raises(GatewayError) as exc:
        client.health()
    assert exc.value.kind == "not_configured"


def test_close_does_not_close_an_injected_client():
    http = httpx.Client(transport=httpx.MockTransport(lambda r: _json({})))
    client = GatewayClient(BASE, TOKEN, client=http)
    client.close()
    assert http.is_closed is False
    http.close()
