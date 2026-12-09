from __future__ import annotations

import json

import httpx
import pytest

from personal_client import (
    MAX_RESPONSE_BYTES,
    PersonalOpsClient,
    PersonalOpsError,
)

BASE = "http://personal.example.test:8080"
TOKEN = "test-personal-token-not-real"
PATH_PREFIX = "/api/personal"


def make_client(handler, **kwargs) -> PersonalOpsClient:
    http = httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0)
    return PersonalOpsClient(BASE, TOKEN, client=http, **kwargs)


def _json(payload, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=payload)


def test_search_posts_to_personal_prefix_with_bearer_and_parses_cards():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == f"{PATH_PREFIX}/linkedin/search"
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        body = json.loads(request.content)
        assert body == {"limit": 5, "query": "python"}
        return _json(
            {
                "jobs": [
                    {
                        "id": "job-1",
                        "title": "Backend Engineer",
                        "company": "ACME",
                        "location": "Remote",
                        "url": "https://www.linkedin.com/jobs/view/1/",
                        "remote": True,
                        "easy_apply": True,
                        "salary": "USD 5000",
                    }
                ]
            }
        )

    cards = make_client(handler).search("python")

    assert len(cards) == 1
    assert cards[0].job_id == "job-1"
    assert cards[0].title == "Backend Engineer"
    assert cards[0].company == "ACME"
    assert cards[0].remote is True
    assert cards[0].easy_apply is True


@pytest.mark.parametrize(
    "payload",
    [
        [{"title": "Flat", "url": "https://example.test/1"}],
        {"items": [{"title": "Items", "url": "https://example.test/2"}]},
        {"results": [{"title": "Results", "url": "https://example.test/3"}]},
        {
            "data": {
                "jobs": [{"job": {"title": "Nested", "url": "https://example.test/4"}}]
            }
        },
        {"job": {"title": "Single", "url": "https://example.test/5"}},
    ],
)
def test_search_tolerates_flat_and_enveloped_responses(payload):
    client = make_client(lambda request: _json(payload))

    cards = client.search()

    assert len(cards) == 1
    assert cards[0].url.startswith("https://example.test/")


def test_current_page_reads_the_open_ats_tab():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == f"{PATH_PREFIX}/ats/current"
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        return _json(
            {
                "ok": True,
                "url": "https://www.linkedin.com/jobs/view/4485531740/",
                "title": "Inviso",
            }
        )

    page = make_client(handler).current_page()

    assert page == {
        "url": "https://www.linkedin.com/jobs/view/4485531740/",
        "title": "Inviso",
    }


def test_prepare_parses_nested_application_and_hides_token():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == f"{PATH_PREFIX}/linkedin/apply/prepare"
        assert json.loads(request.content)["job_url"] == "https://example.test/job"
        return _json(
            {
                "application": {
                    "status": "preview_ready",
                    "confirmation_required": True,
                    "confirmation_token": "tok-secret-123",
                    "job": {
                        "title": "Staff Engineer",
                        "company": "ACME",
                        "url": "https://example.test/job",
                    },
                    "selected_resume": "CV EN.pdf",
                    "filled_fields": ["email", "phone"],
                    "unknown_fields": ["salary"],
                }
            }
        )

    prepared = make_client(handler).prepare("https://example.test/job")

    assert prepared.status == "preview_ready"
    assert prepared.confirmation_token == "tok-secret-123"
    assert prepared.title == "Staff Engineer"
    assert prepared.company == "ACME"
    assert prepared.selected_resume == "CV EN.pdf"
    assert prepared.filled_fields == ("email", "phone")
    assert prepared.unknown_fields == ("salary",)
    assert prepared.preview_ready is True
    assert "tok-secret-123" not in repr(prepared)


def test_submit_sends_confirmation_token_and_parses_success():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"{PATH_PREFIX}/linkedin/apply/submit"
        assert json.loads(request.content) == {"confirmation_token": "tok-123"}
        return _json(
            {
                "application": {
                    "status": "submitted",
                    "submitted": True,
                    "job_url": "https://example.test/job",
                }
            }
        )

    result = make_client(handler).submit("tok-123")

    assert result.ok is True
    assert result.submitted is True
    assert result.job_url == "https://example.test/job"


def test_submit_retries_once_after_502_without_duplicate_click():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(502, text="bad gateway")
        return _json({"result": {"status": "submitted", "submitted": True}})

    result = make_client(handler).submit("tok-123")

    assert len(calls) == 2
    assert result.submitted is True


def test_submit_502_then_no_pending_is_reported_as_uncertain():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(502, text="bad gateway")
        return httpx.Response(
            409,
            json={"reason": "no_pending_application"},
        )

    result = make_client(handler).submit("tok-123")

    assert len(calls) == 2
    assert result.status == "uncertain"
    assert result.reason == "submit_outcome_unknown"
    assert result.submitted is False


def test_submit_uncertain_is_exposed_without_retrying():
    client = make_client(
        lambda request: _json({"result": {"status": "uncertain", "reason": "submit_outcome_unknown"}})
    )

    result = client.submit("tok-123")

    assert result.ok is False
    assert result.uncertain is True
    assert result.reason == "submit_outcome_unknown"


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (401, "unauthorized"),
        (403, "forbidden"),
        (404, "not_found"),
        (409, "conflict"),
        (410, "expired"),
        (422, "invalid_request"),
        (429, "rate_limit"),
        (503, "unavailable"),
        (500, "server"),
    ],
)
def test_http_errors_are_sanitized(status, kind):
    secret_body = "response-body-secret"
    client = make_client(
        lambda request: httpx.Response(status, json={"error": secret_body}),
    )

    with pytest.raises(PersonalOpsError) as info:
        client.search()

    exc = info.value
    assert exc.kind == kind
    assert exc.status == status
    rendered = str(exc) + repr(exc)
    assert secret_body not in rendered
    assert TOKEN not in rendered
    assert "personal.example.test" not in rendered


def test_conflict_reason_is_extracted_and_sanitized_without_body_leak():
    secret = "response-body-secret"
    body = {
        "reason": "  NO_EASY_APPLY\r\n  ",
        "code": "conflict",
        "detail": {"message": secret, "token": TOKEN},
    }
    client = make_client(lambda request: httpx.Response(409, json=body))

    with pytest.raises(PersonalOpsError) as info:
        client.search()

    exc = info.value
    assert exc.kind == "conflict"
    assert exc.status == 409
    assert exc.reason == "no_easy_apply"
    rendered = str(exc) + repr(exc)
    assert secret not in rendered
    assert TOKEN not in rendered
    assert "personal.example.test" not in rendered
    assert "\n" not in repr(exc)


def test_conflict_reason_from_nested_fastapi_detail():
    body = {
        "detail": {
            "reason": "captcha",
            "code": "conflict",
            "detail": "raw provider text",
        }
    }
    client = make_client(lambda request: httpx.Response(409, json=body))

    with pytest.raises(PersonalOpsError) as info:
        client.search()

    exc = info.value
    assert exc.kind == "conflict"
    assert exc.status == 409
    assert exc.reason == "captcha"
    assert "raw provider text" not in str(exc) + repr(exc)


def test_conflict_without_reason_keeps_kind_and_status():
    client = make_client(
        lambda request: httpx.Response(409, json={"detail": "no machine reason"})
    )

    with pytest.raises(PersonalOpsError) as info:
        client.search()

    exc = info.value
    assert exc.kind == "conflict"
    assert exc.status == 409
    assert exc.reason is None
    assert "no machine reason" not in str(exc) + repr(exc)


def test_missing_url_or_token_fails_closed_without_network():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        calls.append(request)
        return _json({})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    for client in (
        PersonalOpsClient("", TOKEN, client=http),
        PersonalOpsClient(BASE, "", client=http),
    ):
        with pytest.raises(PersonalOpsError) as info:
            client.search()
        assert info.value.kind == "not_configured"
    assert calls == []


def test_response_larger_than_one_mib_is_rejected():
    client = make_client(
        lambda request: httpx.Response(200, content=b"x" * (MAX_RESPONSE_BYTES + 1))
    )

    with pytest.raises(PersonalOpsError) as info:
        client.search()

    assert info.value.kind == "too_large"


def test_invalid_json_is_rejected():
    client = make_client(lambda request: httpx.Response(200, content=b"not json"))

    with pytest.raises(PersonalOpsError) as info:
        client.search()

    assert info.value.kind == "invalid_response"


@pytest.mark.parametrize(
    ("base", "expected_path"),
    [
        ("http://host:8080", f"{PATH_PREFIX}/linkedin/search"),
        ("http://host:8080/", f"{PATH_PREFIX}/linkedin/search"),
        (f"http://host:8080{PATH_PREFIX}", f"{PATH_PREFIX}/linkedin/search"),
        ("http://host:8080/api", f"{PATH_PREFIX}/linkedin/search"),
        ("http://host:8080/personal", "/personal/linkedin/search"),
    ],
)
def test_base_url_normalization(base, expected_path):
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return _json({"jobs": []})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    PersonalOpsClient(base, TOKEN, client=http).search()

    assert seen == [expected_path]


def test_lazy_httpx_client_disables_env_and_redirects(monkeypatch):
    import personal_client as module

    captured: dict[str, object] = {}
    real_client = httpx.Client

    def handler(request: httpx.Request) -> httpx.Response:
        return _json({"jobs": []})

    def fake_client(**kwargs):
        captured.update(kwargs)
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(module.httpx if hasattr(module, "httpx") else httpx, "Client", fake_client)

    client = PersonalOpsClient(BASE, TOKEN)
    assert client.search() == []

    assert captured["follow_redirects"] is False
    assert captured["trust_env"] is False
    assert isinstance(captured["timeout"], httpx.Timeout)


def test_repr_never_contains_token_or_url():
    client = PersonalOpsClient(BASE, TOKEN, client=httpx.Client(transport=httpx.MockTransport(lambda r: _json({}))))

    rendered = repr(client) + str(client)

    assert TOKEN not in rendered
    assert "personal.example.test" not in rendered
    assert "configured=True" in rendered


def test_search_retries_once_on_transient_unavailable(monkeypatch):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if len(calls) == 1:
            return _json({"error": "linkedin_unavailable"}, 503)
        return _json(
            {
                "results": [
                    {
                        "title": "Backend Engineer",
                        "company": "Acme",
                        "url": "https://www.linkedin.com/jobs/view/1/",
                        "easy_apply": True,
                    }
                ]
            }
        )

    monkeypatch.setattr("personal_client.time.sleep", lambda _: None)
    client = make_client(handler)

    cards = client.search("python backend")

    assert len(calls) == 2
    assert len(cards) == 1
    assert cards[0].title == "Backend Engineer"
