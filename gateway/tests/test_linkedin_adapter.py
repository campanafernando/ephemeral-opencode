"""Tests for the write-capable LinkedIn adapter and its ports."""

from __future__ import annotations

import json

import httpx
import pytest

from gateway.adapters.linkedin import (
    LinkedInAdapterError,
    PersonalApiLinkedInAdapter,
)
from gateway.ports import LinkedInPort, OpportunityPort


TOKEN = "test-personal-token"
BASE = "http://backup-drive.test:8080"
SECRET_BODY = "super-secret-upstream-body"
JOB = "https://www.linkedin.com/jobs/view/123/"


def make_adapter(handler, **overrides):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    params = {
        "base_url": BASE,
        "token": TOKEN,
        "client": client,
        "max_response_bytes": 64 * 1024,
    }
    params.update(overrides)
    return PersonalApiLinkedInAdapter(**params)


def capture(calls, status=200, payload=None, headers=None):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            status,
            json=payload if payload is not None else {},
            headers=headers or {},
        )

    return handler


def test_search_sends_bearer_and_maps_jobs():
    calls: list[httpx.Request] = []
    adapter = make_adapter(
        capture(
            calls,
            payload={
                "results": [
                    {
                        "source": "linkedin",
                        "source_job_id": "123",
                        "title": "Python Backend",
                        "company": "Acme",
                        "location": "Remote",
                        "url": JOB,
                        "posted_at": "2026-12-01",
                        "salary": "PJ 15k",
                        "channel": "linkedin_easy_apply",
                        "easy_apply": True,
                        "remote": True,
                        "tags": ["python", "backend", 3],
                        "ignored": "drop-me",
                    }
                ]
            },
        )
    )

    jobs = adapter.search("python backend", limit=3, posted_within_days=14)

    assert len(jobs) == 1
    assert jobs[0]["title"] == "Python Backend"
    assert jobs[0]["company"] == "Acme"
    assert jobs[0]["easy_apply"] is True
    assert jobs[0]["tags"] == ["python", "backend", "3"]
    assert "ignored" not in jobs[0]

    request = calls[0]
    assert request.method == "POST"
    assert str(request.url) == f"{BASE}/api/personal/linkedin/search"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    sent = json.loads(request.content)
    assert sent["query"]["keywords"] == "python backend"
    assert sent["query"]["limit"] == 3
    assert sent["query"]["posted_within_days"] == 14


def test_search_posts_uses_posts_path_and_maps():
    calls: list[httpx.Request] = []
    adapter = make_adapter(
        capture(
            calls,
            payload={
                "results": [
                    {
                        "title": "Hiring Python devs",
                        "url": "https://www.linkedin.com/posts/acme_python",
                        "company": "Acme",
                        "snippet": "We are hiring",
                        "posted_at": "2026-11-30",
                        "window_days": 7,
                    }
                ]
            },
        )
    )

    posts = adapter.search_posts("python", limit=2)

    assert posts == [
        {
            "title": "Hiring Python devs",
            "url": "https://www.linkedin.com/posts/acme_python",
            "company": "Acme",
            "snippet": "We are hiring",
            "posted_at": "2026-11-30",
            "window_days": 7,
        }
    ]
    request = calls[0]
    assert str(request.url) == f"{BASE}/api/personal/posts/search"
    assert json.loads(request.content) == {"keywords": "python", "limit": 2}


def test_prepare_sends_profile_and_keeps_confirmation_token():
    calls: list[httpx.Request] = []
    adapter = make_adapter(
        capture(
            calls,
            payload={
                "status": "preview_ready",
                "confirmation_required": True,
                "confirmation_token": "tok-123",
                "filled_fields": ["email", "phone"],
                "unknown_fields": ["salary"],
                "modal_step": 4,
                "selected_resume": "/data/cv/candidate.pdf",
            },
        )
    )

    result = adapter.prepare(
        JOB,
        profile={"email": "operator@example.test"},
        answers={"salary": "15000"},
    )

    assert result["status"] == "preview_ready"
    assert result["confirmation_token"] == "tok-123"
    assert result["selected_resume"] == "candidate.pdf"
    assert result["filled_fields"] == ["email", "phone"]

    request = calls[0]
    assert str(request.url) == f"{BASE}/api/personal/linkedin/apply/prepare"
    sent = json.loads(request.content)
    assert sent["job_url"] == JOB
    assert sent["profile"] == {"email": "operator@example.test"}
    assert sent["answers"] == {"salary": "15000"}


def test_prepare_409_needs_human_is_mapped():
    calls: list[httpx.Request] = []
    adapter = make_adapter(
        capture(
            calls,
            status=409,
            payload={"status": "needs_human", "reason": "captcha"},
        )
    )

    result = adapter.prepare(JOB)

    assert result["status"] == "needs_human"
    assert result["reason"] == "captcha"


def test_submit_never_returns_confirmation_token():
    calls: list[httpx.Request] = []
    adapter = make_adapter(
        capture(
            calls,
            payload={
                "status": "submitted",
                "submitted": True,
                "confirmation_token": "must-not-escape",
            },
        )
    )

    result = adapter.submit("tok-123")

    assert result["status"] == "submitted"
    assert result["submitted"] is True
    assert "confirmation_token" not in result
    request = calls[0]
    assert str(request.url) == f"{BASE}/api/personal/linkedin/apply/submit"
    assert json.loads(request.content) == {"confirmation_token": "tok-123"}


def test_health_uses_personal_health_route():
    calls: list[httpx.Request] = []
    adapter = make_adapter(
        capture(
            calls,
            payload={"ok": True, "service": "personal-ops", "cv": {"enabled": True}},
        )
    )

    health = adapter.health()

    assert health["ok"] is True
    assert health["service"] == "personal-ops"
    assert calls[0].method == "GET"
    assert str(calls[0].url) == f"{BASE}/api/personal/health"


def test_base_url_with_api_prefix_is_not_doubled():
    calls: list[httpx.Request] = []
    adapter = make_adapter(
        capture(calls, payload={"results": []}),
        base_url=f"{BASE}/api/personal/",
    )

    adapter.search("python")

    assert str(calls[0].url) == f"{BASE}/api/personal/linkedin/search"


def test_upstream_500_body_is_never_exposed():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=SECRET_BODY)

    adapter = make_adapter(handler)

    with pytest.raises(LinkedInAdapterError) as caught:
        adapter.search("python")

    message = str(caught.value)
    assert SECRET_BODY not in message
    assert TOKEN not in message
    assert BASE not in message
    assert "status 500" in message


def test_redirect_is_refused():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://evil.test/"})

    adapter = make_adapter(handler)

    with pytest.raises(LinkedInAdapterError, match="redirect"):
        adapter.health()


def test_timeout_is_sanitized():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("upstream timeout with secret")

    adapter = make_adapter(handler)

    with pytest.raises(LinkedInAdapterError) as caught:
        adapter.health()

    message = str(caught.value)
    assert "upstream timeout" not in message
    assert message == "linkedin request failed"


def test_oversized_response_is_refused():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [], "padding": "x" * 5000})

    adapter = make_adapter(handler, max_response_bytes=100)

    with pytest.raises(LinkedInAdapterError, match="too large"):
        adapter.search("python")


def test_invalid_json_is_refused():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not-json")

    adapter = make_adapter(handler)

    with pytest.raises(LinkedInAdapterError, match="invalid response"):
        adapter.health()


def test_repr_hides_token_and_base_url():
    adapter = make_adapter(lambda request: httpx.Response(200, json={}))

    text = repr(adapter)

    assert TOKEN not in text
    assert BASE not in text
    assert "timeout=" in text


def test_constructor_requires_token_and_base_url():
    with pytest.raises(ValueError):
        PersonalApiLinkedInAdapter("", TOKEN)
    with pytest.raises(ValueError):
        PersonalApiLinkedInAdapter(BASE, "")
    with pytest.raises(ValueError):
        PersonalApiLinkedInAdapter(BASE, TOKEN, timeout=0)


class FakeDelegate:
    def __init__(self):
        self.calls: list[tuple] = []

    def search(self, query, limit, posted_within_days):
        self.calls.append(("search", query, limit, posted_within_days))
        return [{"title": "Backend", "url": JOB, "extra": "dropped"}]

    def search_posts(self, query, limit):
        self.calls.append(("search_posts", query, limit))
        return [{"title": "Post", "url": "https://www.linkedin.com/posts/x"}]

    def prepare(self, job_url, profile, answers):
        self.calls.append(("prepare", job_url, profile, answers))
        return {
            "status": "preview_ready",
            "confirmation_token": "delegate-token",
            "selected_resume": "/private/path/cv.pdf",
        }

    def submit(self, token):
        self.calls.append(("submit", token))
        return {"status": "submitted", "submitted": True}

    def health(self):
        self.calls.append(("health",))
        return {"ok": True, "cv": {"enabled": True}}


def test_delegate_is_used_without_http():
    delegate = FakeDelegate()
    adapter = PersonalApiLinkedInAdapter(BASE, TOKEN, client=delegate)

    jobs = adapter.search("python", 2, 9)
    posts = adapter.search_posts("python", 1)
    prepared = adapter.prepare(JOB, profile={"email": "a@b.test"}, answers={})
    submitted = adapter.submit("delegate-token")
    health = adapter.health()

    assert jobs == [{"title": "Backend", "url": JOB}]
    assert posts[0]["title"] == "Post"
    assert prepared["confirmation_token"] == "delegate-token"
    assert prepared["selected_resume"] == "cv.pdf"
    assert submitted == {"status": "submitted", "submitted": True}
    assert health["ok"] is True
    assert delegate.calls == [
        ("search", "python", 2, 9),
        ("search_posts", "python", 1),
        ("prepare", JOB, {"email": "a@b.test"}, {}),
        ("submit", "delegate-token"),
        ("health",),
    ]


def test_delegate_errors_are_sanitized():
    class BrokenDelegate(FakeDelegate):
        def search(self, *args):
            raise RuntimeError("token=" + TOKEN)

    adapter = PersonalApiLinkedInAdapter(BASE, TOKEN, client=BrokenDelegate())

    with pytest.raises(LinkedInAdapterError) as caught:
        adapter.search("python")

    assert TOKEN not in str(caught.value)
    assert str(caught.value) == "linkedin request failed"


def test_protocol_conformance():
    adapter = make_adapter(lambda request: httpx.Response(200, json={}))

    assert isinstance(adapter, LinkedInPort)


def test_opportunity_port_is_runtime_checkable():
    class Store:
        def new(self, limit=20):
            return []

        def applied(self):
            return set()

        def mark(self, url, status):
            return None

    assert isinstance(Store(), OpportunityPort)
