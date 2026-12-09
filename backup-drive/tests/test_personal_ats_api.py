"""HTTP and orchestration tests for the flag-gated personal ATS routes.

Everything is offline: a :class:`fastapi.testclient.TestClient` drives the app,
and :class:`personal_ats.AtsOps` is built with an in-memory fake browser.  No
Playwright, network, rclone or real token is involved.
"""

from __future__ import annotations

import logging

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402
import application_api  # noqa: E402
import application_channels as ac  # noqa: E402
import personal_api  # noqa: E402
import personal_ats  # noqa: E402

TOKEN = "personal-ops-ats-token-123"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PREPARE_PATH = "/api/personal/ats/prepare"
SUBMIT_PATH = "/api/personal/ats/submit"
JOB_URL = "https://boards.greenhouse.io/acme/jobs/1"
GUPY_URL = "https://acme.gupy.io/jobs/123"


# --------------------------------------------------------------------------- #
# fake browser (same shape as tests/test_application_channels.py)
# --------------------------------------------------------------------------- #
def page(
    text: str,
    inputs=(),
    *,
    submit: bool = False,
    next: bool = False,
    file: bool = False,
    url: str | None = None,
) -> dict:
    return {
        "text": text,
        "inputs": list(inputs),
        "submit": submit,
        "next": next,
        "file": file,
        "url": url,
    }


def field(
    name: str,
    label: str,
    *,
    type: str = "text",
    required: bool = False,
    selector: str = "",
    value: str = "",
    options=(),
) -> dict:
    return {
        "name": name,
        "label": label,
        "type": type,
        "required": required,
        "selector": selector or f"#{name}",
        "value": value,
        "options": list(options),
    }


class FakeFormBrowser:
    def __init__(
        self,
        pages,
        *,
        start_url: str = JOB_URL,
        submit_text: str = "Your application was submitted successfully.",
        capture: str | None = None,
    ) -> None:
        self.pages = list(pages)
        self.start_url = start_url
        self.submit_text = submit_text
        self.capture = capture

        self.index = 0
        self.url = start_url
        self.submitted = False
        self.actions: list[tuple[str, str]] = []
        self.fills: list[tuple[str, str]] = []
        self.selects: list[tuple[str, str]] = []
        self.uploads: list[tuple[str, str]] = []
        self.submit_clicks = 0
        self.next_clicks = 0

    def goto(self, url: str):
        self.actions.append(("goto", url))
        self.url = url
        self.index = 0
        self.submitted = False

    def _page(self) -> dict:
        if not self.pages:
            return {}
        return self.pages[min(self.index, len(self.pages) - 1)]

    def current_url(self) -> str:
        return (self._page() or {}).get("url") or self.url

    def get_modal_text(self) -> str:
        if self.submitted:
            return self.submit_text
        return (self._page() or {}).get("text", "")

    def get_inputs(self):
        if self.submitted:
            return []
        return (self._page() or {}).get("inputs", [])

    @staticmethod
    def _kind(selector: str) -> str:
        low = selector.lower()
        if "continue registration" in low:
            return "submit"
        if (
            "submit" in low
            or "enviar candidatura" in low
            or "finalizar" in low
            or "enviar" in low
        ):
            return "submit"
        if (
            "next" in low
            or "continue" in low
            or "continuar" in low
            or "avançar" in low
            or "avancar" in low
            or "próximo" in low
            or "proximo" in low
        ):
            return "next"
        if "file" in low:
            return "file"
        return ""

    def has_selector(self, selector: str) -> bool:
        kind = self._kind(selector)
        page_data = self._page() or {}
        if kind == "submit":
            return bool(page_data.get("submit"))
        if kind == "next":
            return bool(page_data.get("next"))
        if kind == "file":
            return bool(page_data.get("file"))
        return False

    def click(self, selector: str):
        self.actions.append(("click", selector))
        kind = self._kind(selector)
        page_data = self._page() or {}
        if kind == "submit":
            if not page_data.get("submit"):
                return False
            self.submit_clicks += 1
            self.submitted = True
            return True
        if kind == "next":
            if not page_data.get("next"):
                return False
            self.next_clicks += 1
            if self.index < len(self.pages) - 1:
                self.index += 1
                return True
            return False
        return False

    def fill(self, selector: str, value: str):
        self.fills.append((selector, value))
        return True

    def select_radio(self, selector: str, value: str):
        self.selects.append((selector, value))
        return True

    def upload_file(self, selector: str, path: str):
        self.uploads.append((selector, path))
        return True

    def capture_artifact(self):
        return self.capture


class RecordingOrchestrator:
    """A stand-in that must never be called when the flag is off."""

    def __init__(self) -> None:
        self.prepare_calls = 0
        self.submit_calls = 0

    def prepare(self, *args, **kwargs):
        self.prepare_calls += 1
        raise AssertionError("orchestrator.prepare must not be called")

    def submit(self, *args, **kwargs):
        self.submit_calls += 1
        raise AssertionError("orchestrator.submit must not be called")


# --------------------------------------------------------------------------- #
# fixtures / helpers
# --------------------------------------------------------------------------- #
PROFILE = {
    "full_name": "Fake Candidate",
    "first_name": "Fake",
    "last_name": "Candidate",
    "email": "fake.candidate@example.test",
    "phone": "+10000000000",
    "password": "must-never-be-filled",
    "private_notes": "PII-NOT-TO-LEAK",
}


def happy_browser() -> FakeFormBrowser:
    return FakeFormBrowser(
        [
            page(
                "Apply for this job\nPlease fill your details",
                [field("name", "Full name", required=True)],
                next=True,
            ),
            page("Review and submit application", [], submit=True),
        ]
    )


def make_ops(browser: FakeFormBrowser) -> personal_ats.AtsOps:
    orchestrator = ac.ApplicationOrchestrator(browser=browser, enabled=True)
    return personal_ats.AtsOps(orchestrator=orchestrator)


def wire(monkeypatch, ops) -> TestClient:
    """Point the router singleton at ``ops`` and return a TestClient."""

    monkeypatch.setattr(application_api, "get_ats_ops", lambda: ops)
    application_api.reset_ats_ops()
    return TestClient(api.app)


@pytest.fixture
def base_env(monkeypatch):
    monkeypatch.setenv("PERSONAL_OPS_ENABLED", "1")
    monkeypatch.setenv("PERSONAL_OPS_TOKEN", TOKEN)
    monkeypatch.setenv("PERSONAL_OPS_ATS_ENABLED", "1")
    try:
        yield
    finally:
        application_api.reset_ats_ops()


# --------------------------------------------------------------------------- #
# flag gating / auth
# --------------------------------------------------------------------------- #
def test_ats_flag_off_prepare_fails_closed_without_browser(monkeypatch, base_env):
    monkeypatch.delenv("PERSONAL_OPS_ATS_ENABLED", raising=False)
    recording = RecordingOrchestrator()
    # Explicit env mapping keeps the disabled state deterministic.
    ops = personal_ats.AtsOps(
        orchestrator=recording, env={"PERSONAL_OPS_ATS_ENABLED": "0"}
    )
    client = wire(monkeypatch, ops)

    response = client.post(PREPARE_PATH, headers=AUTH, json={"job_url": JOB_URL})

    assert response.status_code == 409, response.text
    body = response.json()
    assert body["status"] == ac.STATUS_NEEDS_HUMAN
    assert body["error"] == "needs_human"
    assert body["reason"] == ac.REASON_FEATURE_DISABLED
    assert "confirmation_token" not in body
    assert recording.prepare_calls == 0
    assert TOKEN not in response.text


def test_ats_flag_off_never_builds_browser(monkeypatch):
    def boom(_env=None):
        raise AssertionError("browser must not be built while disabled")

    monkeypatch.setattr(personal_ats, "build_apply_browser_from_env", boom)
    ops = personal_ats.AtsOps(env={"PERSONAL_OPS_ATS_ENABLED": "0"})

    preview = ops.prepare(JOB_URL)
    result = ops.submit("whatever")

    assert preview["status"] == ac.STATUS_NEEDS_HUMAN
    assert preview["reason"] == ac.REASON_FEATURE_DISABLED
    assert result["status"] == ac.STATUS_NEEDS_HUMAN
    assert result["reason"] == ac.REASON_FEATURE_DISABLED


def test_personal_ops_disabled_returns_503(monkeypatch, base_env):
    monkeypatch.delenv("PERSONAL_OPS_ENABLED", raising=False)
    client = wire(monkeypatch, personal_ats.AtsOps(orchestrator=RecordingOrchestrator(), env={}))

    for path in (PREPARE_PATH, SUBMIT_PATH):
        response = client.post(path, headers=AUTH, json={})
        assert response.status_code == 503, path
        assert response.json()["error"] == "personal_ops_disabled"
        assert TOKEN not in response.text


def test_unconfigured_token_returns_503(monkeypatch, base_env):
    monkeypatch.delenv("PERSONAL_OPS_TOKEN", raising=False)
    client = wire(monkeypatch, personal_ats.AtsOps(orchestrator=RecordingOrchestrator(), env={}))

    for path in (PREPARE_PATH, SUBMIT_PATH):
        response = client.post(path, headers=AUTH, json={})
        assert response.status_code == 503, path
        assert response.json()["error"] == "not_configured"


def test_bearer_token_is_required(monkeypatch, base_env):
    client = wire(monkeypatch, personal_ats.AtsOps(orchestrator=RecordingOrchestrator(), env={}))

    for path in (PREPARE_PATH, SUBMIT_PATH):
        missing = client.post(path, json={})
        assert missing.status_code == 401, path
        assert missing.headers["www-authenticate"] == "Bearer"

        wrong = client.post(path, headers={"Authorization": "Bearer wrong"}, json={})
        assert wrong.status_code == 401, path

        assert TOKEN not in missing.text + wrong.text


# --------------------------------------------------------------------------- #
# prepare / submit
# --------------------------------------------------------------------------- #
def test_prepare_returns_preview_and_confirmation_token(monkeypatch, base_env):
    browser = happy_browser()
    client = wire(monkeypatch, make_ops(browser))

    response = client.post(
        PREPARE_PATH,
        headers=AUTH,
        json={
            "job_url": JOB_URL + "?tracking_id=secret",
            "channel": "external_ats",
            "profile": PROFILE,
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == ac.STATUS_PREVIEW_READY
    assert body["channel"] == ac.CHANNEL_EXTERNAL_ATS
    assert body["confirmation_required"] is True
    assert body["confirmation_token"]
    assert body["job_url"] == JOB_URL
    assert "filled_fields" in body

    # Prepare fills but never submits.
    assert browser.submit_clicks == 0
    assert browser.next_clicks == 1
    assert ("#name", "Fake Candidate") in browser.fills

    # Secrets/PII/tracking must not leak.
    for secret in (
        TOKEN,
        "?tracking_id=secret",
        "fake.candidate@example.test",
        "+10000000000",
        "must-never-be-filled",
        "PII-NOT-TO-LEAK",
    ):
        assert secret not in response.text


def test_prepare_sanitizes_job_url_without_query(monkeypatch, base_env):
    browser = happy_browser()
    client = wire(monkeypatch, make_ops(browser))

    response = client.post(
        PREPARE_PATH,
        headers=AUTH,
        json={"job_url": JOB_URL + "?utm_source=secret#frag", "profile": PROFILE},
    )

    assert response.status_code == 200, response.text
    assert response.json()["job_url"] == JOB_URL


def test_submit_without_token_never_clicks(monkeypatch, base_env):
    browser = happy_browser()
    client = wire(monkeypatch, make_ops(browser))

    prepared = client.post(
        PREPARE_PATH, headers=AUTH, json={"job_url": JOB_URL, "profile": PROFILE}
    )
    assert prepared.status_code == 200, prepared.text
    token = prepared.json()["confirmation_token"]

    missing = client.post(SUBMIT_PATH, headers=AUTH, json={})
    assert missing.status_code == 409
    assert missing.json()["error"] == "needs_human"
    assert missing.json()["reason"] == ac.REASON_CONFIRMATION_REQUIRED
    assert browser.submit_clicks == 0
    assert token not in missing.text

    wrong = client.post(
        SUBMIT_PATH, headers=AUTH, json={"confirmation_token": "not-the-token"}
    )
    assert wrong.status_code == 409
    assert wrong.json()["reason"] == ac.REASON_INVALID_CONFIRMATION
    assert browser.submit_clicks == 0
    assert token not in wrong.text

    accepted = client.post(
        SUBMIT_PATH, headers=AUTH, json={"confirmation_token": token}
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == ac.STATUS_SUBMITTED
    assert accepted.json()["submitted"] is True
    assert browser.submit_clicks == 1
    assert "confirmation_token" not in accepted.json()
    assert token not in accepted.text


def test_submit_consumes_token_once(monkeypatch, base_env):
    browser = happy_browser()
    client = wire(monkeypatch, make_ops(browser))

    prepared = client.post(
        PREPARE_PATH, headers=AUTH, json={"job_url": JOB_URL, "profile": PROFILE}
    ).json()
    token = prepared["confirmation_token"]

    first = client.post(SUBMIT_PATH, headers=AUTH, json={"confirmation_token": token})
    assert first.status_code == 200, first.text
    assert first.json()["status"] == ac.STATUS_SUBMITTED
    assert browser.submit_clicks == 1

    second = client.post(SUBMIT_PATH, headers=AUTH, json={"confirmation_token": token})
    assert second.status_code == 409
    assert second.json()["status"] == ac.STATUS_NEEDS_HUMAN
    assert second.json()["reason"] == ac.REASON_NO_PENDING
    assert browser.submit_clicks == 1
    assert token not in first.text + second.text


def test_prepare_unknown_field_maps_to_409_with_stable_reason(monkeypatch, base_env):
    browser = FakeFormBrowser(
        [
            page(
                "Apply for this job",
                [
                    field("name", "Full name", required=True),
                    field("cpf", "CPF do candidato", required=True),
                ],
                next=True,
            )
        ]
    )
    client = wire(monkeypatch, make_ops(browser))

    response = client.post(
        PREPARE_PATH, headers=AUTH, json={"job_url": JOB_URL, "profile": PROFILE}
    )

    assert response.status_code == 409, response.text
    body = response.json()
    assert body["status"] == ac.STATUS_NEEDS_HUMAN
    assert body["error"] == "needs_human"
    assert body["reason"] == ac.REASON_MISSING_PROFILE_VALUE
    assert body["unknown_fields"] == ["CPF"]
    assert "confirmation_token" not in body
    assert browser.submit_clicks == 0
    assert browser.next_clicks == 0


class _FocusPage:
    def __init__(self) -> None:
        self.brought = 0

    def bring_to_front(self) -> None:
        self.brought += 1


class _RetainBrowser:
    def __init__(self) -> None:
        self.reset_calls = 0
        self.page = _FocusPage()

    def reset(self) -> None:
        self.reset_calls += 1

    def _page(self):
        return self.page


class _PreviewOrchestrator:
    def __init__(self, preview) -> None:
        self.preview = preview

    def prepare(self, *args, **kwargs):
        return self.preview

    def submit(self, *args, **kwargs):
        raise AssertionError("submit must not run here")


def test_login_gate_keeps_and_focuses_the_shared_browser_page():
    orchestrator = _PreviewOrchestrator(
        ac.ApplicationPreview(
            status=ac.STATUS_NEEDS_HUMAN,
            channel="external_ats",
            job_url=JOB_URL,
            reason=ac.REASON_LOGIN,
        )
    )
    ops = personal_ats.AtsOps(
        orchestrator=orchestrator,
        env={"PERSONAL_OPS_ATS_ENABLED": "1"},
    )
    browser = _RetainBrowser()
    ops._browser = browser

    data = ops.prepare(JOB_URL)

    assert data["reason"] == ac.REASON_LOGIN
    assert browser.reset_calls == 0
    assert browser.page.brought == 1


def test_non_human_failure_closes_the_page():
    orchestrator = _PreviewOrchestrator(
        ac.ApplicationPreview(
            status=ac.STATUS_NEEDS_HUMAN,
            channel="external_ats",
            job_url=JOB_URL,
            reason=ac.REASON_AMBIGUOUS,
        )
    )
    ops = personal_ats.AtsOps(
        orchestrator=orchestrator,
        env={"PERSONAL_OPS_ATS_ENABLED": "1"},
    )
    browser = _RetainBrowser()
    ops._browser = browser

    ops.prepare(JOB_URL)

    assert browser.reset_calls == 1
    assert browser.page.brought == 0


def test_prepare_captcha_maps_to_409(monkeypatch, base_env):
    browser = FakeFormBrowser(
        [page("Please complete the CAPTCHA to continue", [], next=True)]
    )
    client = wire(monkeypatch, make_ops(browser))

    response = client.post(
        PREPARE_PATH, headers=AUTH, json={"job_url": JOB_URL, "profile": PROFILE}
    )

    assert response.status_code == 409, response.text
    assert response.json()["reason"] == ac.REASON_CAPTCHA
    assert browser.submit_clicks == 0


def test_submit_uncertain_maps_to_503(monkeypatch, base_env):
    browser = FakeFormBrowser(
        [page("Review and submit application", [], submit=True)],
        submit_text="",
    )
    client = wire(monkeypatch, make_ops(browser))

    prepared = client.post(
        PREPARE_PATH, headers=AUTH, json={"job_url": JOB_URL, "profile": PROFILE}
    ).json()
    token = prepared["confirmation_token"]

    response = client.post(SUBMIT_PATH, headers=AUTH, json={"confirmation_token": token})

    assert response.status_code == 503, response.text
    body = response.json()
    assert body["status"] == ac.STATUS_UNCERTAIN
    assert body["error"] == "uncertain"
    assert "confirmation_token" not in body
    assert token not in response.text
    assert browser.submit_clicks == 1


def test_gupy_channel_is_selected(monkeypatch, base_env):
    browser = FakeFormBrowser(
        [
            page(
                "Candidate-se à vaga",
                [field("nome", "Nome completo", required=True)],
                submit=True,
            )
        ]
    )
    client = wire(monkeypatch, make_ops(browser))

    response = client.post(
        PREPARE_PATH,
        headers=AUTH,
        json={"job_url": GUPY_URL, "channel": "gupy", "profile": PROFILE},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == ac.STATUS_PREVIEW_READY
    assert body["channel"] == ac.CHANNEL_GUPY
    assert body["confirmation_token"]


# --------------------------------------------------------------------------- #
# validation / unavailable
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"job_url": "   "},
        {"job_url": JOB_URL, "profile": []},
        {"job_url": JOB_URL, "channel": 123},
        {"job_url": JOB_URL, "cv_ref": 123},
    ],
)
def test_prepare_rejects_invalid_bodies(monkeypatch, base_env, payload):
    client = wire(monkeypatch, make_ops(happy_browser()))

    response = client.post(PREPARE_PATH, headers=AUTH, json=payload)

    assert response.status_code == 400, response.text
    assert TOKEN not in response.text


def test_submit_rejects_non_string_token(monkeypatch, base_env):
    client = wire(monkeypatch, make_ops(happy_browser()))

    response = client.post(
        SUBMIT_PATH, headers=AUTH, json={"confirmation_token": 123}
    )

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_confirmation"


def test_ats_unavailable_is_503_without_details(monkeypatch, base_env):
    secret = "browser dependency missing at /private/adapter.py"

    class UnavailableOps:
        def prepare(self, *args, **kwargs):
            raise personal_ats.AtsOpsUnavailable(secret)

        def submit(self, *args, **kwargs):
            raise personal_ats.AtsOpsUnavailable(secret)

    client = wire(monkeypatch, UnavailableOps())

    for path, payload in (
        (PREPARE_PATH, {"job_url": JOB_URL}),
        (SUBMIT_PATH, {"confirmation_token": "x"}),
    ):
        response = client.post(path, headers=AUTH, json=payload)
        assert response.status_code == 503, path
        assert response.json()["error"] == "ats_unavailable"
        assert secret not in response.text
        assert TOKEN not in response.text


def test_responses_and_logs_never_leak_secrets(monkeypatch, base_env, caplog):
    browser = happy_browser()
    client = wire(monkeypatch, make_ops(browser))

    with caplog.at_level(logging.DEBUG):
        prepared = client.post(
            PREPARE_PATH,
            headers=AUTH,
            json={"job_url": JOB_URL + "?token=secret", "profile": PROFILE},
        )

    assert prepared.status_code == 200, prepared.text
    token = prepared.json()["confirmation_token"]

    with caplog.at_level(logging.DEBUG):
        submitted = client.post(
            SUBMIT_PATH, headers=AUTH, json={"confirmation_token": token}
        )

    assert submitted.status_code == 200, submitted.text

    # Prepare legitimately returns the one-time token; everything else must not.
    assert prepared.json()["confirmation_token"] == token
    combined = submitted.text + caplog.text
    for secret in (
        TOKEN,
        token,
        "?token=secret",
        "fake.candidate@example.test",
        "+10000000000",
        "must-never-be-filled",
        "PII-NOT-TO-LEAK",
    ):
        assert secret not in combined
        assert secret not in prepared.text or secret == token

    # The token is only returned by prepare.
    assert "confirmation_token" not in submitted.json()


# --------------------------------------------------------------------------- #
# LinkedIn -> external ATS URL resolution
# --------------------------------------------------------------------------- #
class _EmptyLocator:
    def count(self) -> int:
        return 0


class _ResolvePage:
    def __init__(self, href: str = "", url: str = "https://www.linkedin.com/jobs/view/1/") -> None:
        self.href = href
        self.url = url

    def evaluate(self, expression: str):
        if not self.href:
            return None
        return {"href": self.href, "text": "Candidatar-se"}

    def locator(self, selector: str):
        return _EmptyLocator()


class _ResolveBrowser:
    def __init__(self, page: _ResolvePage) -> None:
        self._the_page = page
        self.gotos: list[str] = []

    def goto(self, url: str) -> None:
        self.gotos.append(url)
        self._the_page.url = url

    def _page(self) -> _ResolvePage:
        return self._the_page


class _RecordingOrchestrator:
    def __init__(self) -> None:
        self.jobs: list[dict] = []

    def prepare(self, job, profile=None, cv_ref=None):
        self.jobs.append(dict(job))
        return ac.ApplicationPreview(
            status=ac.STATUS_PREVIEW_READY,
            channel="external_ats",
            job_url=str(job.get("external_url") or ""),
            confirmation_token="tok-external",
        )

    def submit(self, confirmation_token=None):  # pragma: no cover - not used
        raise AssertionError("submit must not be called")


def test_linkedin_safety_redirect_is_unwrapped_and_used_as_apply_url():
    href = (
        "https://www.linkedin.com/safety/go/?url="
        "https%3A%2F%2Facme.inhire.app%2Fvagas%2F2040%2Fpython"
        "%3Fsource%3Dlinkedin&urlhash=SRR7&mt=secret"
    )
    orchestrator = _RecordingOrchestrator()
    ops = personal_ats.AtsOps(
        orchestrator, env={"PERSONAL_OPS_ATS_ENABLED": "1"}
    )
    ops._browser = _ResolveBrowser(_ResolvePage(href=href))

    result = ops.prepare(
        "https://www.linkedin.com/jobs/view/4492080728/",
        "external_ats",
    )

    assert result["status"] == "preview_ready"
    assert orchestrator.jobs[0]["external_url"] == (
        "https://acme.inhire.app/vagas/2040/python"
    )
    assert orchestrator.jobs[0]["url"].startswith("https://www.linkedin.com/jobs/")
    assert "urlhash" not in repr(result)
    assert "mt=secret" not in repr(result)


def test_missing_external_apply_url_fails_closed_with_actionable_reason():
    orchestrator = _RecordingOrchestrator()
    ops = personal_ats.AtsOps(
        orchestrator, env={"PERSONAL_OPS_ATS_ENABLED": "1"}
    )
    ops._browser = _ResolveBrowser(_ResolvePage(href=""))

    result = ops.prepare(
        "https://www.linkedin.com/jobs/view/4492080728/",
        "external_ats",
    )

    assert result["status"] == "needs_human"
    assert result["reason"] == personal_ats.REASON_EXTERNAL_NOT_FOUND
    assert orchestrator.jobs == []


class _Tab:
    def __init__(self, url: str, title: str = "") -> None:
        self.url = url
        self._title = title

    def title(self) -> str:
        return self._title


class _TabSession:
    def __init__(self, pages) -> None:
        self._pages = list(pages)

    def list_pages(self):
        return list(self._pages)


def test_current_ats_page_prefers_a_linkedin_job_tab():
    session = _TabSession(
        [
            _Tab("https://web.telegram.org/k/#-1"),
            _Tab("https://www.linkedin.com/feed/"),
            _Tab("https://www.linkedin.com/jobs/view/4485531740/", "Inviso"),
            _Tab(
                "https://talent.fullstack.com/jobs/abc/apply?token=secret",
                "FullStack",
            ),
        ]
    )

    data = personal_api._current_ats_page(session)

    assert data["ok"] is True
    assert data["url"] == "https://www.linkedin.com/jobs/view/4485531740/"
    assert "token" not in data["url"]
    assert data["title"] == "Inviso"


def test_current_ats_page_falls_back_to_the_last_form_tab():
    session = _TabSession(
        [
            _Tab("https://web.telegram.org/k/#-1"),
            _Tab(
                "https://talent.fullstack.com/jobs/abc/apply?token=secret",
                "FullStack",
            ),
        ]
    )

    data = personal_api._current_ats_page(session)

    assert data["url"] == "https://talent.fullstack.com/jobs/abc/apply"
    assert "token" not in data["url"]
    assert data["title"] == "FullStack"


def test_current_ats_page_skips_feeds_and_returns_linkedin_job():
    session = _TabSession(
        [
            _Tab("https://web.telegram.org/k/#-1"),
            _Tab("https://www.linkedin.com/jobs/view/4485531740/", "Inviso"),
            _Tab("https://www.linkedin.com/feed/"),
        ]
    )

    data = personal_api._current_ats_page(session)

    assert data["url"] == "https://www.linkedin.com/jobs/view/4485531740/"
    assert data["title"] == "Inviso"


def test_ats_profile_splits_international_phone_for_form_fields():
    ops = personal_ats.AtsOps(env={"PERSONAL_OPS_ATS_ENABLED": "1"})
    normalized = ops._ats_profile(
        {"phone": "+55 11 99999-0000", "phone_country": "Brasil"}
    )
    assert normalized["phone"] == "11999990000"
    assert normalized["phone_country"] == "+55"
    assert normalized["phone_full"] == "+55 11 99999-0000"


def test_ats_profile_derives_names_country_and_salary():
    ops = personal_ats.AtsOps(env={"PERSONAL_OPS_ATS_ENABLED": "1"})
    normalized = ops._ats_profile(
        {
            "full_name": "Jane Doe",
            "phone": "+55 11 99999-0000",
            "postal_code": "00000-000",
            "contract": "PJ",
            "salary_pj": "15000",
        }
    )

    assert normalized["first_name"] == "Jane"
    assert normalized["last_name"] == "Doe"
    assert normalized["country"] == "Brazil"
    assert normalized["salary_expectation"] == "15000"
