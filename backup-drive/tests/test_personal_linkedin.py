"""Offline tests for the injectable LinkedIn orchestration.

No browser, network, Playwright, credentials or filesystem access is involved:
a fake runner and a fake Easy Apply browser are injected, mirroring the fakes
used by :mod:`test_linkedin_provider` and :mod:`test_linkedin_apply`.
"""

from __future__ import annotations

import json
import sys
import types

import pytest

import linkedin_apply as la
import linkedin_provider as lp
import personal_linkedin as pl


# --------------------------------------------------------------------------- #
# fakes
# --------------------------------------------------------------------------- #
class FakeRunner:
    """In-memory stand-in for the real ``LinkedInBrowserRunner`` adapter."""

    def __init__(self, results=None, *, error: Exception | None = None) -> None:
        self.results = list(results or [])
        self.error = error
        self.search_calls: list[lp.LinkedInSearchQuery] = []
        self.detail_calls: list[str] = []

    def search(self, query: lp.LinkedInSearchQuery):
        self.search_calls.append(query)
        if self.error is not None:
            raise self.error
        return list(self.results)

    def detail(self, url: str):
        self.detail_calls.append(url)
        return {}


class FakeApplyBrowser:
    """Minimal Easy Apply browser matching the existing test fake."""

    def __init__(
        self,
        pages,
        *,
        landing_text: str = "",
        landing_url: str = "https://www.linkedin.com/jobs/view/123/",
        submit_text: str = "Your application was sent.",
        submit_error: Exception | None = None,
    ) -> None:
        self.pages = list(pages)
        self.landing_text = landing_text
        self.landing_url = landing_url
        self.submit_text = submit_text
        self.submit_error = submit_error

        self.index = 0
        self.url = landing_url
        self.modal_open = False
        self.submitted = False

        self.easy_apply_clicks = 0
        self.next_clicks = 0
        self.submit_clicks = 0
        self.fill_calls: list[tuple[str, str]] = []
        self.select_calls: list[tuple[str, str]] = []
        self.upload_calls: list[tuple[str, str]] = []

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
            if self.submit_error is not None:
                raise self.submit_error
            self.submitted = True
            return True
        if selector == la.NEXT_BUTTON:
            self.next_clicks += 1
            self.index = min(self.index + 1, max(0, len(self.pages) - 1))
            return True
        return True

    def fill(self, selector: str, value: str):
        self.fill_calls.append((selector, value))
        return True

    def select_radio(self, selector: str, value: str):
        self.select_calls.append((selector, value))
        return True

    def upload_file(self, selector: str, path: str):
        self.upload_calls.append((selector, path))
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


# --------------------------------------------------------------------------- #
# page / result fixtures
# --------------------------------------------------------------------------- #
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
            {
                "name": "phone",
                "label": "Phone number",
                "type": "tel",
                "required": True,
                "selector": "input[name=phone]",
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
        "email": "jane.doe@example.com",
        "phone": "+15551234567",
        "password": "hunter2-do-not-use",
        "private_notes": "PII-NOT-TO-LEAK",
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
# search
# --------------------------------------------------------------------------- #
def test_search_uses_provider_defaults_and_returns_safe_postings():
    runner = FakeRunner([raw_job()])
    ops = pl.LinkedInOps(runner)

    results = ops.search("python backend")

    assert len(runner.search_calls) == 1
    query = runner.search_calls[0]
    assert query.keywords == "python backend"
    assert query.remote is False
    assert query.easy_apply is False
    assert query.limit == pl.DEFAULT_SEARCH_LIMIT

    assert len(results) == 1
    posting = results[0]
    assert posting["source"] == "linkedin"
    assert posting["title"] == "Senior Python Backend Engineer"
    assert posting["company"] == "Acme"
    assert posting["url"] == "https://www.linkedin.com/jobs/view/1"
    assert "remote" in posting["tags"]
    assert "easy_apply" in posting["tags"]


def test_search_maps_mapping_query_to_runner_query():
    runner = FakeRunner([raw_job()])
    ops = pl.LinkedInOps(runner)

    ops.search(
        {
            "keywords": "fastapi backend",
            "location": "Berlin",
            "remote": True,
            "limit": 5,
            "easy_apply": True,
            "salary_max_usd_month": 9000,
        }
    )

    query = runner.search_calls[0]
    assert query.keywords == "fastapi backend"
    assert query.geo == "Berlin"
    assert query.remote is True
    assert query.easy_apply is True
    assert query.limit == 5
    assert query.salary_max_usd_month == 9000


def test_search_requires_a_runner_and_hides_runner_errors():
    with pytest.raises(pl.LinkedInOpsUnavailable):
        pl.LinkedInOps().search("python")

    secret = "super-secret-browser-token"
    runner = FakeRunner(error=RuntimeError(f"browser failed with {secret}"))
    ops = pl.LinkedInOps(runner)

    with pytest.raises(pl.LinkedInRunnerError) as exc:
        ops.search("python")

    assert secret not in str(exc.value)


def test_normalize_search_query_accepts_search_query_and_rejects_other_types():
    existing = pl.pm.SearchQuery(keywords="kept", limit=7)
    assert pl.normalize_search_query(existing) is existing

    with pytest.raises(TypeError):
        pl.normalize_search_query(123)


# --------------------------------------------------------------------------- #
# Easy Apply: preview / confirmation
# --------------------------------------------------------------------------- #
def test_prepare_stops_at_preview_and_returns_token_without_leaks():
    browser = FakeApplyBrowser(happy_pages())
    ops = pl.LinkedInOps(apply_browser=browser, cv_filename="CV EN.pdf")

    result = ops.prepare_apply(
        "https://www.linkedin.com/jobs/view/9/?tracking=secret#fragment",
        profile(),
    )

    assert result["status"] == la.STATUS_PREVIEW_READY
    assert result["state"] == la.ApplyState.PREVIEW_READY.value
    assert result["confirmation_required"] is True
    assert result["submitted"] is False
    assert result["confirmation_token"]
    assert result["selected_resume"] == "CV EN.pdf"
    assert result["job_url"] == "https://www.linkedin.com/jobs/view/9/"

    assert browser.easy_apply_clicks == 1
    assert browser.submit_clicks == 0
    assert ("input[name=resume]", "CV EN.pdf") in browser.select_calls

    payload = json.dumps(result)
    for secret in (
        "jane.doe@example.com",
        "+15551234567",
        "hunter2-do-not-use",
        "PII-NOT-TO-LEAK",
        "tracking=secret",
    ):
        assert secret not in payload


def test_submit_requires_token_and_never_clicks_without_it():
    browser = FakeApplyBrowser(happy_pages())
    ops = pl.LinkedInOps(apply_browser=browser, cv_filename="CV EN.pdf")
    prepared = ops.prepare_apply("https://www.linkedin.com/jobs/view/9/", profile())
    token = prepared["confirmation_token"]

    missing = ops.submit(None)
    assert missing["status"] == la.STATUS_NEEDS_HUMAN
    assert missing["reason"] == la.REASON_CONFIRMATION_REQUIRED
    assert browser.submit_clicks == 0

    wrong = ops.submit("not-the-token")
    assert wrong["status"] == la.STATUS_NEEDS_HUMAN
    assert wrong["reason"] == la.REASON_INVALID_CONFIRMATION
    assert browser.submit_clicks == 0

    submitted = ops.submit(token)
    assert submitted["status"] == la.STATUS_SUBMITTED
    assert submitted["submitted"] is True
    assert "confirmation_token" not in submitted
    assert browser.submit_clicks == 1

    repeated = ops.submit(token)
    assert repeated["status"] == la.STATUS_SUBMITTED
    assert repeated["reason"] == "already_submitted"
    assert browser.submit_clicks == 1


def test_prepare_requires_an_apply_browser_and_a_job_url():
    ops = pl.LinkedInOps(FakeRunner([raw_job()]))

    with pytest.raises(pl.LinkedInOpsUnavailable):
        ops.prepare_apply("https://www.linkedin.com/jobs/view/9/", profile())
    with pytest.raises(pl.LinkedInOpsUnavailable):
        ops.submit("token")

    apply_ops = pl.LinkedInOps(apply_browser=FakeApplyBrowser(happy_pages()))
    with pytest.raises(ValueError):
        apply_ops.prepare_apply("   ", profile())


@pytest.mark.parametrize(
    ("landing_text", "landing_url", "reason"),
    [
        (
            "Please complete the CAPTCHA to continue.",
            "https://www.linkedin.com/jobs/view/1/",
            la.REASON_CAPTCHA,
        ),
        (
            "Sign in to continue",
            "https://www.linkedin.com/uas/login",
            la.REASON_LOGIN,
        ),
        (
            "We need to verify your identity",
            "https://www.linkedin.com/checkpoint/challenge",
            la.REASON_CHECKPOINT,
        ),
    ],
)
def test_captcha_login_and_checkpoint_map_to_needs_human(
    landing_text, landing_url, reason
):
    browser = FakeApplyBrowser(
        happy_pages(),
        landing_text=landing_text,
        landing_url=landing_url,
    )
    ops = pl.LinkedInOps(apply_browser=browser, cv_filename="CV EN.pdf")

    result = ops.prepare_apply(landing_url, profile())

    assert result["status"] == la.STATUS_NEEDS_HUMAN
    assert result["reason"] == reason
    assert result["confirmation_token"] is None
    assert browser.easy_apply_clicks == 0
    assert browser.submit_clicks == 0


# --------------------------------------------------------------------------- #
# lazy adapter factories
# --------------------------------------------------------------------------- #
def test_build_runner_imports_browser_runner_lazily_and_passes_env(monkeypatch):
    monkeypatch.delitem(sys.modules, "browser_runner", raising=False)
    runner = FakeRunner([raw_job()])
    calls: list[dict] = []

    module = types.ModuleType("browser_runner")

    def build_runner(env):
        calls.append(dict(env))
        return runner

    module.build_runner = build_runner
    monkeypatch.setitem(sys.modules, "browser_runner", module)

    built = pl.build_runner_from_env({"LINKEDIN_SEARCH_LIMIT": "3"})

    assert built is runner
    assert calls == [{"LINKEDIN_SEARCH_LIMIT": "3"}]


def test_build_apply_browser_supports_zero_argument_factory(monkeypatch):
    browser = FakeApplyBrowser(happy_pages())
    module = types.ModuleType("browser_runner")
    module.build_apply_browser = lambda: browser
    monkeypatch.setitem(sys.modules, "browser_runner", module)

    assert pl.build_apply_browser_from_env({"ANY": "VALUE"}) is browser


def test_missing_browser_runner_module_is_unavailable(monkeypatch):
    # ``None`` in sys.modules makes ``import browser_runner`` raise ImportError.
    monkeypatch.setitem(sys.modules, "browser_runner", None)

    with pytest.raises(pl.LinkedInOpsUnavailable) as runner_exc:
        pl.build_runner_from_env({})
    with pytest.raises(pl.LinkedInOpsUnavailable) as apply_exc:
        pl.build_apply_browser_from_env({})

    assert "not available" in str(runner_exc.value)
    assert "not available" in str(apply_exc.value)


def test_build_ops_from_env_keeps_search_when_apply_is_missing(monkeypatch):
    runner = FakeRunner([raw_job()])
    module = types.ModuleType("browser_runner")
    module.build_runner = lambda env: runner

    def no_apply(env):
        raise pl.LinkedInOpsUnavailable("apply browser is not configured")

    module.build_apply_browser = no_apply
    monkeypatch.setitem(sys.modules, "browser_runner", module)

    ops = pl.build_ops_from_env(
        {
            "LINKEDIN_SEARCH_KEYWORDS": "fastapi backend",
            "LINKEDIN_SEARCH_LIMIT": "3",
            "LINKEDIN_CV_FILENAME": "CV EN.pdf",
        }
    )

    results = ops.search()
    assert results
    assert runner.search_calls[0].keywords == "fastapi backend"
    assert runner.search_calls[0].limit == 3

    with pytest.raises(pl.LinkedInOpsUnavailable):
        ops.prepare_apply("https://www.linkedin.com/jobs/view/9/", {})
