"""HTTP tests for the flag-gated personal LinkedIn routes.

Everything is offline: a :class:`fastapi.testclient.TestClient` drives the app,
and the shared orchestration object is built with in-memory runner/browser
fakes.  No Playwright, network, rclone or real token is used.
"""

from __future__ import annotations

import json
import logging

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402
import linkedin_apply as la  # noqa: E402
import linkedin_provider as lp  # noqa: E402
import personal_api  # noqa: E402
import personal_linkedin as pl  # noqa: E402

TOKEN = "personal-ops-api-token-123"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SEARCH_PATH = "/api/personal/linkedin/search"
PREPARE_PATH = "/api/personal/linkedin/apply/prepare"
SUBMIT_PATH = "/api/personal/linkedin/apply/submit"
JOB_URL = "https://www.linkedin.com/jobs/view/123/"


# --------------------------------------------------------------------------- #
# fakes (same shapes as the unit-level LinkedIn tests)
# --------------------------------------------------------------------------- #
class FakeRunner:
    def __init__(self, results=None, *, error: Exception | None = None) -> None:
        self.results = list(results or [])
        self.error = error
        self.search_calls: list[lp.LinkedInSearchQuery] = []

    def search(self, query: lp.LinkedInSearchQuery):
        self.search_calls.append(query)
        if self.error is not None:
            raise self.error
        return list(self.results)

    def detail(self, url: str):
        return {}


class FakeApplyBrowser:
    def __init__(
        self,
        pages,
        *,
        landing_text: str = "",
        landing_url: str = JOB_URL,
        submit_text: str = "Your application was sent.",
    ) -> None:
        self.pages = list(pages)
        self.landing_text = landing_text
        self.landing_url = landing_url
        self.submit_text = submit_text
        self.index = 0
        self.url = landing_url
        self.modal_open = False
        self.submitted = False
        self.easy_apply_clicks = 0
        self.next_clicks = 0
        self.submit_clicks = 0

    def goto(self, url: str):
        self.url = url
        self.index = 0
        self.modal_open = False
        self.submitted = False

    def click(self, selector: str):
        if selector == la.EASY_APPLY_BUTTON:
            self.easy_apply_clicks += 1
            self.modal_open = True
            return True
        if selector == la.SUBMIT_BUTTON:
            self.submit_clicks += 1
            self.submitted = True
            return True
        if selector == la.NEXT_BUTTON:
            self.next_clicks += 1
            self.index = min(self.index + 1, max(0, len(self.pages) - 1))
            return True
        return True

    def fill(self, selector: str, value: str):
        return True

    def select_radio(self, selector: str, value: str):
        return True

    def upload_file(self, selector: str, path: str):
        return True

    def get_modal_text(self):
        if self.submitted:
            return self.submit_text
        if not self.modal_open and self.landing_text:
            return self.landing_text
        if not self.pages:
            return ""
        return self.pages[self.index].get("text", "")

    def get_inputs(self):
        if self.submitted or not self.pages:
            return []
        return self.pages[self.index].get("inputs", [])

    def current_url(self):
        return self.url


def resume_page():
    return {
        "text": "Easy Apply\nStep 1 of 2\nChoose a resume",
        "inputs": [
            {
                "name": "resume",
                "label": "Resume",
                "type": "radio",
                "required": True,
                "selector": "input[name=resume]",
                "options": [
                    {"value": "CV PT.pdf", "label": "CV PT.pdf"},
                    {"value": "CV EN.pdf", "label": "CV EN.pdf"},
                ],
            },
            {
                "name": "email",
                "label": "Email address",
                "type": "email",
                "required": True,
                "selector": "input[name=email]",
            },
        ],
    }


def preview_page():
    return {
        "text": (
            "Easy Apply\nStep 2 of 2\nReview your application\n"
            "Submit application"
        ),
        "inputs": [],
    }


def happy_pages():
    return [resume_page(), preview_page()]


def profile():
    return {
        "first_name": "Jane",
        "last_name": "Doe",
        "email": "jane.secret@example.com",
        "phone": "+15551234567",
        "password": "hunter2-do-not-use",
    }


def raw_job(**overrides):
    data = {
        "url": "https://www.linkedin.com/jobs/view/1",
        "title": "Senior Python Backend Engineer",
        "company": "Acme",
        "location": "Remote - LATAM",
        "remote": True,
        "salary": "$6,000/month",
        "easy_apply": True,
        "description": "Python FastAPI backend automation services",
    }
    data.update(overrides)
    return data


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner([raw_job()])


@pytest.fixture
def apply_browser() -> FakeApplyBrowser:
    return FakeApplyBrowser(happy_pages())


@pytest.fixture
def ops(runner, apply_browser) -> pl.LinkedInOps:
    return pl.LinkedInOps(runner, apply_browser, cv_filename="CV EN.pdf")


@pytest.fixture
def client(monkeypatch, ops) -> TestClient:
    monkeypatch.setenv("PERSONAL_OPS_ENABLED", "1")
    monkeypatch.setenv("PERSONAL_OPS_LINKEDIN_ENABLED", "1")
    monkeypatch.setenv("PERSONAL_OPS_TOKEN", TOKEN)
    monkeypatch.setattr(personal_api, "get_linkedin_ops", lambda: ops)
    personal_api.reset_linkedin_ops()
    try:
        yield TestClient(api.app)
    finally:
        personal_api.reset_linkedin_ops()


# --------------------------------------------------------------------------- #
# flag gating / auth
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "flag",
    ["PERSONAL_OPS_ENABLED", "PERSONAL_OPS_LINKEDIN_ENABLED"],
)
def test_each_flag_off_returns_503(client, monkeypatch, flag):
    monkeypatch.delenv(flag, raising=False)

    for path in (SEARCH_PATH, PREPARE_PATH, SUBMIT_PATH):
        response = client.post(path, headers=AUTH, json={})
        assert response.status_code == 503, (path, response.text)
        assert response.json()["error"] == "personal_ops_disabled"
        assert TOKEN not in response.text


def test_bearer_token_is_required(client):
    for path in (SEARCH_PATH, PREPARE_PATH, SUBMIT_PATH):
        missing = client.post(path, json={})
        assert missing.status_code == 401, path
        assert missing.headers["www-authenticate"] == "Bearer"

        wrong = client.post(path, headers={"Authorization": "Bearer wrong"}, json={})
        assert wrong.status_code == 401, path

        assert TOKEN not in missing.text + wrong.text


# --------------------------------------------------------------------------- #
# search
# --------------------------------------------------------------------------- #
def test_search_success_returns_normalized_results(client, runner):
    response = client.post(
        SEARCH_PATH,
        headers=AUTH,
        json={
            "query": {
                "keywords": "fastapi backend",
                "location": "Berlin",
                "remote": True,
                "limit": 5,
            }
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] == 1
    assert len(body["results"]) == 1
    posting = body["results"][0]
    assert posting["source"] == "linkedin"
    assert posting["title"] == "Senior Python Backend Engineer"
    assert posting["company"] == "Acme"
    assert "remote" in posting["tags"]

    query = runner.search_calls[0]
    assert query.keywords == "fastapi backend"
    assert query.geo == "Berlin"
    assert query.remote is True
    assert query.limit == 5


def test_search_accepts_top_level_fields(client):
    response = client.post(
        SEARCH_PATH,
        headers=AUTH,
        json={"keywords": "python backend", "easy_apply": True},
    )

    assert response.status_code == 200, response.text
    assert response.json()["count"] == 1


# --------------------------------------------------------------------------- #
# Easy Apply: prepare / submit
# --------------------------------------------------------------------------- #
def test_prepare_returns_preview_and_confirmation_token(client, apply_browser):
    response = client.post(
        PREPARE_PATH,
        headers=AUTH,
        json={"job_url": JOB_URL + "?tracking=secret", "profile": profile()},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "preview_ready"
    assert body["confirmation_required"] is True
    assert body["submitted"] is False
    assert body["confirmation_token"]
    assert body["selected_resume"] == "CV EN.pdf"
    assert body["job_url"] == JOB_URL

    assert apply_browser.easy_apply_clicks == 1
    assert apply_browser.submit_clicks == 0

    assert "jane.secret@example.com" not in response.text
    assert "hunter2-do-not-use" not in response.text
    assert "?tracking=secret" not in response.text
    assert TOKEN not in response.text


def test_submit_without_token_is_409_and_never_clicks(client, apply_browser):
    prepared = client.post(
        PREPARE_PATH,
        headers=AUTH,
        json={"job_url": JOB_URL, "profile": profile()},
    )
    assert prepared.status_code == 200, prepared.text

    missing = client.post(SUBMIT_PATH, headers=AUTH, json={})
    assert missing.status_code == 409
    assert missing.json()["error"] == "needs_human"
    assert missing.json()["reason"] == la.REASON_CONFIRMATION_REQUIRED
    assert apply_browser.submit_clicks == 0

    wrong = client.post(
        SUBMIT_PATH,
        headers=AUTH,
        json={"confirmation_token": "not-the-token"},
    )
    assert wrong.status_code == 409
    assert wrong.json()["reason"] == la.REASON_INVALID_CONFIRMATION
    assert apply_browser.submit_clicks == 0


def test_submit_with_token_succeeds_once_and_hides_token(client, apply_browser):
    prepared = client.post(
        PREPARE_PATH,
        headers=AUTH,
        json={"job_url": JOB_URL, "profile": profile()},
    ).json()
    token = prepared["confirmation_token"]

    response = client.post(
        SUBMIT_PATH,
        headers=AUTH,
        json={"confirmation_token": token},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "submitted"
    assert body["submitted"] is True
    assert "confirmation_token" not in body
    assert token not in response.text
    assert apply_browser.submit_clicks == 1

    repeated = client.post(
        SUBMIT_PATH,
        headers=AUTH,
        json={"confirmation_token": token},
    )
    assert repeated.status_code == 200
    assert repeated.json()["status"] == "submitted"
    assert apply_browser.submit_clicks == 1


def test_prepare_captcha_maps_to_needs_human_409(client, monkeypatch):
    browser = FakeApplyBrowser(
        happy_pages(),
        landing_text="Please complete the CAPTCHA to continue.",
    )
    captcha_ops = pl.LinkedInOps(apply_browser=browser, cv_filename="CV EN.pdf")
    monkeypatch.setattr(personal_api, "get_linkedin_ops", lambda: captcha_ops)

    response = client.post(
        PREPARE_PATH,
        headers=AUTH,
        json={"job_url": JOB_URL, "profile": profile()},
    )

    assert response.status_code == 409, response.text
    body = response.json()
    assert body["status"] == "needs_human"
    assert body["error"] == "needs_human"
    assert body["reason"] == la.REASON_CAPTCHA
    assert browser.easy_apply_clicks == 0
    assert browser.submit_clicks == 0


# --------------------------------------------------------------------------- #
# adapter unavailable
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("path", [SEARCH_PATH, PREPARE_PATH, SUBMIT_PATH])
def test_adapter_unavailable_is_503_without_details(client, monkeypatch, path):
    secret = "browser dependency missing at /private/adapter.py"

    def boom():
        raise pl.LinkedInOpsUnavailable(secret)

    monkeypatch.setattr(personal_api, "get_linkedin_ops", boom)

    response = client.post(path, headers=AUTH, json={"job_url": JOB_URL})

    assert response.status_code == 503, response.text
    assert response.json()["error"] == "linkedin_unavailable"
    assert secret not in response.text
    assert TOKEN not in response.text


# --------------------------------------------------------------------------- #
# secret / path / bytes hygiene
# --------------------------------------------------------------------------- #
def test_responses_and_logs_never_leak_secrets(client, monkeypatch, caplog):
    secret_path = "/private/workspace/CV EN.pdf"
    raw_secret = "raw-provider-secret"

    class BoomRunner:
        def search(self, query):
            raise RuntimeError(f"failed with {TOKEN} {raw_secret} at {secret_path}")

        def detail(self, url):
            return {}

    leak_ops = pl.LinkedInOps(
        BoomRunner(),
        FakeApplyBrowser(happy_pages()),
        cv_filename="CV EN.pdf",
        cv_path=secret_path,
    )
    monkeypatch.setattr(personal_api, "get_linkedin_ops", lambda: leak_ops)

    with caplog.at_level(logging.DEBUG):
        search_response = client.post(
            SEARCH_PATH,
            headers=AUTH,
            json={"query": {"keywords": "python"}},
        )
        prepare_response = client.post(
            PREPARE_PATH,
            headers=AUTH,
            json={"job_url": JOB_URL, "profile": profile()},
        )

    assert search_response.status_code == 503
    assert search_response.json()["error"] == "linkedin_unavailable"
    assert prepare_response.status_code == 200, prepare_response.text

    combined = search_response.text + prepare_response.text
    for secret in (
        TOKEN,
        secret_path,
        raw_secret,
        "jane.secret@example.com",
        "+15551234567",
        "hunter2-do-not-use",
    ):
        assert secret not in combined
        assert secret not in caplog.text

    # The generated confirmation token is returned only by prepare.
    assert prepare_response.json()["confirmation_token"]
    assert isinstance(json.loads(prepare_response.text), dict)


def test_search_does_not_copy_unknown_runner_fields(client, runner):
    runner.results = [
        raw_job(
            secret_token=TOKEN,
            internal_path="/private/internal/job-cache",
            raw_html="<html>untracked-bytes</html>",
        )
    ]

    response = client.post(SEARCH_PATH, headers=AUTH, json={"query": "python"})

    assert response.status_code == 200, response.text
    assert TOKEN not in response.text
    assert "/private/internal" not in response.text
    assert "untracked-bytes" not in response.text
