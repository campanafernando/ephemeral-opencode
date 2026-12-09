"""Offline tests for the LinkedIn Easy Apply state machine.

No browser, network, Celery or credentials are involved: every test uses the
in-memory :class:`FakeBrowser` below.
"""

from __future__ import annotations

import json

import pytest

import linkedin_apply as la
from linkedin_apply import (
    EASY_APPLY_BUTTON,
    NEXT_BUTTON,
    STATUS_NEEDS_HUMAN,
    STATUS_PREVIEW_READY,
    STATUS_SUBMITTED,
    STATUS_UNCERTAIN,
    SUBMIT_BUTTON,
    LinkedInEasyApply,
)


# --------------------------------------------------------------------------- #
# fake browser
# --------------------------------------------------------------------------- #
class FakeBrowser:
    def __init__(
        self,
        pages,
        *,
        landing_text: str = "",
        landing_url: str = "https://www.linkedin.com/jobs/view/123/",
        submit_text: str = "Your application was sent.",
        submit_url: str | None = None,
        submit_error: Exception | None = None,
        easy_apply_error: Exception | None = None,
        easy_apply_result=None,
        next_error: Exception | None = None,
        page_stuck: bool = False,
        verify_error: Exception | None = None,
    ) -> None:
        self.pages = list(pages)
        self.landing_text = landing_text
        self.landing_url = landing_url
        self.submit_text = submit_text
        self.submit_url = submit_url
        self.submit_error = submit_error
        self.easy_apply_error = easy_apply_error
        self.easy_apply_result = easy_apply_result
        self.next_error = next_error
        self.page_stuck = page_stuck
        self.verify_error = verify_error

        self.index = 0
        self.url = landing_url
        self.modal_open = False
        self.submitted = False

        self.actions: list[tuple[str, str, str | None]] = []
        self.easy_apply_clicks = 0
        self.next_clicks = 0
        self.submit_clicks = 0
        self.fill_calls: list[tuple[str, str]] = []
        self.select_calls: list[tuple[str, str]] = []
        self.upload_calls: list[tuple[str, str]] = []

    # -- primitives ------------------------------------------------------- #
    def goto(self, url: str):
        self.actions.append(("goto", url, None))
        self.url = url
        self.index = 0
        self.modal_open = False
        self.submitted = False

    def click(self, selector: str):
        self.actions.append(("click", selector, None))
        lowered = selector.lower()
        if selector == EASY_APPLY_BUTTON or "easy apply" in lowered:
            self.easy_apply_clicks += 1
            if self.easy_apply_error:
                raise self.easy_apply_error
            if self.easy_apply_result is not None:
                return self.easy_apply_result
            self.modal_open = True
            return True
        if selector == SUBMIT_BUTTON or "submit application" in lowered:
            self.submit_clicks += 1
            if self.submit_error:
                raise self.submit_error
            self.submitted = True
            return True
        if selector == NEXT_BUTTON or "next" in lowered or "continue" in lowered:
            self.next_clicks += 1
            if self.next_error:
                raise self.next_error
            if not self.page_stuck:
                self.index = min(self.index + 1, max(0, len(self.pages) - 1))
            return True
        return True

    def fill(self, selector: str, value: str):
        self.actions.append(("fill", selector, None))
        self.fill_calls.append((selector, value))
        return True

    def select_radio(self, selector: str, value: str):
        self.actions.append(("select_radio", selector, value))
        self.select_calls.append((selector, value))
        return True

    def get_modal_text(self):
        if self.submitted:
            if self.verify_error:
                raise self.verify_error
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

    def upload_file(self, selector: str, path: str):
        self.actions.append(("upload_file", selector, None))
        self.upload_calls.append((selector, path))
        return True

    def current_url(self):
        if self.submitted and self.submit_url:
            return self.submit_url
        return self.url


# --------------------------------------------------------------------------- #
# page fixtures
# --------------------------------------------------------------------------- #
def resume_page(*, options=None):
    if options is None:
        options = [
            {"value": "CV PT.pdf", "label": "CV PT.pdf"},
            {"value": "CV EN.pdf", "label": "CV EN.pdf"},
        ]
    return {
        "text": "Easy Apply\nStep 1 of 3\nChoose a resume",
        "inputs": [
            {
                "name": "resume",
                "label": "Resume",
                "type": "radio",
                "required": True,
                "selector": "input[name=resume]",
                "options": options,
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


def questions_page():
    return {
        "text": "Easy Apply\nStep 2 of 3\nAdditional questions",
        "inputs": [
            {
                "name": "first_name",
                "label": "First name",
                "type": "text",
                "required": True,
                "selector": "input[name=first_name]",
            },
            {
                "name": "last_name",
                "label": "Last name",
                "type": "text",
                "required": True,
                "selector": "input[name=last_name]",
            },
            {
                "name": "salary",
                "label": "Expected salary",
                "type": "text",
                "required": False,
                "selector": "input[name=salary]",
            },
        ],
    }


def preview_page():
    return {
        "text": (
            "Easy Apply\nStep 3 of 3\nReview your application\n"
            "Submit application"
        ),
        "inputs": [],
    }


def happy_pages():
    return [resume_page(), questions_page(), preview_page()]


def contact_page():
    return {
        "text": "Easy Apply\nStep 1 of 2\nContact info",
        "inputs": [
            {
                "name": "primary_phone",
                "label": "Primary Phone Number",
                "type": "tel",
                "required": True,
                "selector": "#primary-phone",
            },
            {
                "name": "zip",
                "label": "Zip/Postal Code",
                "type": "text",
                "required": True,
                "selector": "#zip",
            },
            {
                "name": "country",
                "label": "Country",
                "type": "select",
                "required": True,
                "selector": "#country",
                "options": [
                    {"value": "Brazil", "label": "Brazil"},
                    {"value": "USA", "label": "USA"},
                ],
            },
            {
                "name": "phone_type",
                "label": "Type",
                "type": "select",
                "required": True,
                "selector": "#phone-type",
                "options": [
                    {"value": "Mobile", "label": "Mobile"},
                    {"value": "Home", "label": "Home"},
                ],
            },
            {
                "name": "work_auth",
                "label": (
                    "Are you legally authorized to work in the country "
                    "where you presently reside"
                ),
                "type": "radio",
                "required": True,
                "selector": "#work-auth",
                "options": [
                    {"value": "Yes", "label": "Yes"},
                    {"value": "No", "label": "No"},
                ],
            },
            {
                "name": "linkedin_url",
                "label": "What is your LinkedIn public profile URL?",
                "type": "url",
                "required": True,
                "selector": "#linkedin-url",
            },
        ],
    }


def contact_preview_page():
    return {
        "text": "Easy Apply\nStep 2 of 2\nReview your application\nSubmit application",
        "inputs": [],
    }


def test_easy_apply_fills_contact_derivations_and_work_authorization():
    browser = FakeBrowser([contact_page(), contact_preview_page()])
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")
    data = {
        "first_name": "Jane",
        "last_name": "Doe",
        "email": "jane.doe@example.test",
        "phone": "+55 11 99999-0000",
        "city": "Example City",
        "state": "EX",
        "country": "Brazil",
        "postal_code": "00000-000",
        "linkedin": "https://www.linkedin.com/in/janedoe",
        "authorized_to_work": "Yes",
        "phone_type": "Mobile",
    }

    prepared = engine.prepare("https://www.linkedin.com/jobs/view/123/", data)

    assert prepared.status == STATUS_PREVIEW_READY
    assert prepared.unknown_fields == ()
    fills = {selector: value for selector, value in browser.fill_calls}
    assert fills["#primary-phone"] == "+55 11 99999-0000"
    assert fills["#zip"] == "00000-000"
    assert fills["#linkedin-url"] == "https://www.linkedin.com/in/janedoe"
    selects = {selector: value for selector, value in browser.select_calls}
    assert selects["#country"] == "Brazil"
    assert selects["#phone-type"] == "Mobile"
    assert selects["#work-auth"] == "Yes"


def profile():
    return {
        "first_name": "Jane",
        "last_name": "Doe",
        "email": "jane.doe@example.com",
        "phone": "+15551234567",
        "password": "hunter2-do-not-use",
        "private_notes": "PII-NOT-TO-LEAK",
    }


# --------------------------------------------------------------------------- #
# happy path + confirmation
# --------------------------------------------------------------------------- #
def test_happy_path_stops_at_preview_then_submits_once():
    browser = FakeBrowser(happy_pages())
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")

    prepared = engine.prepare(
        "https://www.linkedin.com/jobs/view/123/?tracking=secret#fragment",
        profile(),
    )

    assert prepared.status == STATUS_PREVIEW_READY
    assert prepared.state == "preview_ready"
    assert prepared.confirmation_required is True
    assert prepared.confirmation_token
    assert prepared.submitted is False
    assert prepared.modal_step == 3
    assert prepared.modal_pages == 3
    assert prepared.selected_resume == "CV EN.pdf"
    assert prepared.job_url == "https://www.linkedin.com/jobs/view/123/"
    assert set(prepared.filled_fields) >= {"email", "phone", "first_name", "last_name"}
    assert "salary" not in prepared.filled_fields

    # No submit before confirmation.
    assert browser.submit_clicks == 0
    assert browser.next_clicks == 2
    assert browser.easy_apply_clicks == 1
    assert ("select_radio", "input[name=resume]", "CV EN.pdf") in browser.actions
    assert ("input[name=email]", "jane.doe@example.com") in browser.fill_calls
    assert ("input[name=phone]", "+15551234567") in browser.fill_calls

    submitted = engine.submit(prepared.confirmation_token)

    assert submitted.status == STATUS_SUBMITTED
    assert submitted.submitted is True
    assert submitted.reason is None
    assert browser.submit_clicks == 1
    assert engine.state is la.ApplyState.SUBMITTED


def test_existing_resume_is_selected_by_preferred_filename_without_extension():
    pages = [resume_page(), preview_page()]
    browser = FakeBrowser(pages)
    engine = LinkedInEasyApply(browser, cv_filename="cv en")

    prepared = engine.prepare("https://www.linkedin.com/jobs/view/9/", profile())

    assert prepared.status == STATUS_PREVIEW_READY
    assert prepared.selected_resume == "cv en"
    assert browser.select_calls == [("input[name=resume]", "CV EN.pdf")]


def test_missing_cv_stops_before_any_navigation():
    pages = [resume_page(options=[{"value": "other.pdf", "label": "other.pdf"}])]
    browser = FakeBrowser(pages)
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")

    result = engine.prepare("https://www.linkedin.com/jobs/view/9/", profile())

    assert result.status == STATUS_NEEDS_HUMAN
    assert result.reason == la.REASON_MISSING_CV
    assert browser.next_clicks == 0
    assert browser.submit_clicks == 0


def test_explicit_cv_path_upload_fallback_keeps_path_out_of_result():
    pages = [
        {
            "text": "Easy Apply\nStep 1 of 2\nUpload your resume",
            "inputs": [
                {
                    "name": "resume-upload",
                    "label": "Resume file",
                    "type": "file",
                    "required": True,
                    "selector": "input[type=file][name=resume-upload]",
                }
            ],
        },
        preview_page(),
    ]
    browser = FakeBrowser(pages)
    engine = LinkedInEasyApply(
        browser,
        cv_filename="CV EN.pdf",
        cv_path="/tmp/opencode/private/CV EN.pdf",
    )

    prepared = engine.prepare("https://www.linkedin.com/jobs/view/9/", profile())

    assert prepared.status == STATUS_PREVIEW_READY
    assert prepared.selected_resume == "CV EN.pdf"
    assert browser.upload_calls == [
        ("input[type=file][name=resume-upload]", "/tmp/opencode/private/CV EN.pdf")
    ]
    assert "/tmp/opencode/private" not in json.dumps(prepared.to_dict())


# --------------------------------------------------------------------------- #
# hard stops
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("landing_text", "landing_url", "reason"),
    [
        ("Please complete the CAPTCHA to continue.", "https://www.linkedin.com/jobs/view/1/", la.REASON_CAPTCHA),
        ("Sign in to continue", "https://www.linkedin.com/uas/login", la.REASON_LOGIN),
        ("We need to verify your identity", "https://www.linkedin.com/checkpoint/challenge", la.REASON_CHECKPOINT),
    ],
)
def test_login_captcha_checkpoint_are_hard_stops(landing_text, landing_url, reason):
    browser = FakeBrowser(happy_pages(), landing_text=landing_text, landing_url=landing_url)
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")

    result = engine.prepare(landing_url, profile())

    assert result.status == STATUS_NEEDS_HUMAN
    assert result.reason == reason
    assert browser.easy_apply_clicks == 0
    assert browser.submit_clicks == 0


def test_unknown_required_question_stops_without_filling_or_navigating():
    pages = [
        {
            "text": "Easy Apply\nStep 1 of 2\nAdditional questions",
            "inputs": [
                {
                    "name": "email",
                    "label": "Email address",
                    "type": "email",
                    "required": True,
                    "selector": "input[name=email]",
                },
                {
                    "name": "expected_salary",
                    "label": "Expected salary",
                    "type": "text",
                    "required": True,
                    "selector": "input[name=expected_salary]",
                },
            ],
        },
        preview_page(),
    ]
    browser = FakeBrowser(pages)
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")

    result = engine.prepare("https://www.linkedin.com/jobs/view/9/", profile())

    assert result.status == STATUS_NEEDS_HUMAN
    assert result.reason == la.REASON_UNKNOWN_QUESTION
    assert result.unknown_fields == ("Expected salary",)
    assert browser.next_clicks == 0
    assert browser.submit_clicks == 0


def radio_question_page(*, text_extra: str = ""):
    return {
        "text": (
            "Easy Apply\nStep 1 of 2\nAdditional Questions\n"
            "Have you built n8n workflows?*\nYes\nNo\n" + text_extra
        ),
        "inputs": [
            {
                "name": "radio-group-q",
                "label": "Have you built n8n workflows?",
                "type": "radio",
                "required": True,
                "value": "",
                "selector": "input[type='radio'][name=\"radio-group-q\"]",
                "options": [
                    {"value": "Yes", "label": "Yes"},
                    {"value": "No", "label": "No"},
                ],
            }
        ],
    }


def test_unanswered_required_radio_is_unknown_question_without_navigating():
    browser = FakeBrowser([radio_question_page(), preview_page()])
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")

    result = engine.prepare("https://www.linkedin.com/jobs/view/9/", profile())

    assert result.status == STATUS_NEEDS_HUMAN
    assert result.reason == la.REASON_UNKNOWN_QUESTION
    assert result.unknown_fields == ("Have you built n8n workflows",)
    assert browser.next_clicks == 0
    assert browser.submit_clicks == 0


def test_explicit_yes_answer_selects_required_radio_and_reaches_preview():
    browser = FakeBrowser([radio_question_page(), preview_page()])
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")

    result = engine.prepare(
        "https://www.linkedin.com/jobs/view/9/",
        profile(),
        answers={"have_you_built_n8n_workflows": "Yes"},
    )

    assert result.status == STATUS_PREVIEW_READY
    assert result.confirmation_required is True
    assert (
        "select_radio",
        "input[type='radio'][name=\"radio-group-q\"]",
        "Yes",
    ) in browser.actions
    assert browser.submit_clicks == 0


def test_validation_error_text_returns_unknown_question_instead_of_ambiguous():
    page = {
        "text": (
            "Easy Apply\nStep 1 of 2\nAdditional Questions\n"
            "Have you built n8n workflows?*\nYes\nNo\n"
            "Este campo é obrigatório"
        ),
        "inputs": [
            {
                "name": "website",
                "label": "Website",
                "type": "url",
                "required": False,
                "value": "",
                "selector": "input[name=website]",
            }
        ],
    }
    browser = FakeBrowser([page, preview_page()])
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")

    result = engine.prepare("https://www.linkedin.com/jobs/view/9/", profile())

    assert result.status == STATUS_NEEDS_HUMAN
    assert result.reason == la.REASON_UNKNOWN_QUESTION
    assert result.unknown_fields == ("Have you built n8n workflows",)
    assert browser.next_clicks == 0


def test_no_easy_apply_button_is_a_hard_stop():
    browser = FakeBrowser(happy_pages(), easy_apply_error=RuntimeError("element not found"))
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")

    result = engine.prepare("https://www.linkedin.com/jobs/view/9/", profile())

    assert result.status == STATUS_NEEDS_HUMAN
    assert result.reason == la.REASON_NO_EASY_APPLY
    assert browser.submit_clicks == 0


def test_empty_modal_is_modal_not_ready():
    browser = FakeBrowser([{"text": "", "inputs": []}])
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")

    result = engine.prepare("https://www.linkedin.com/jobs/view/9/", profile())

    assert result.status == STATUS_NEEDS_HUMAN
    assert result.reason == la.REASON_MODAL_NOT_READY
    assert browser.submit_clicks == 0


def test_repeated_page_is_ambiguous_and_never_submits():
    browser = FakeBrowser([resume_page(), preview_page()], page_stuck=True)
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")

    result = engine.prepare("https://www.linkedin.com/jobs/view/9/", profile())

    assert result.status == STATUS_NEEDS_HUMAN
    assert result.reason == la.REASON_AMBIGUOUS
    assert browser.submit_clicks == 0


# --------------------------------------------------------------------------- #
# confirmation / double submit
# --------------------------------------------------------------------------- #
def test_submit_without_confirmation_never_clicks_and_keeps_token():
    browser = FakeBrowser(happy_pages())
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")
    prepared = engine.prepare("https://www.linkedin.com/jobs/view/9/", profile())

    result = engine.submit(None)

    assert result.status == STATUS_NEEDS_HUMAN
    assert result.reason == la.REASON_CONFIRMATION_REQUIRED
    assert browser.submit_clicks == 0
    assert engine.state is la.ApplyState.PREVIEW_READY

    # The valid token still works after an empty attempt.
    assert engine.submit(prepared.confirmation_token).status == STATUS_SUBMITTED
    assert browser.submit_clicks == 1


def test_invalid_confirmation_never_clicks_and_does_not_consume_token():
    browser = FakeBrowser(happy_pages())
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")
    prepared = engine.prepare("https://www.linkedin.com/jobs/view/9/", profile())

    rejected = engine.submit("not-the-token")

    assert rejected.status == STATUS_NEEDS_HUMAN
    assert rejected.reason == la.REASON_INVALID_CONFIRMATION
    assert browser.submit_clicks == 0

    assert engine.submit(prepared.confirmation_token).status == STATUS_SUBMITTED
    assert browser.submit_clicks == 1


def test_double_submit_never_clicks_twice():
    browser = FakeBrowser(happy_pages())
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")
    prepared = engine.prepare("https://www.linkedin.com/jobs/view/9/", profile())

    first = engine.submit(prepared.confirmation_token)
    second = engine.submit(prepared.confirmation_token)

    assert first.status == STATUS_SUBMITTED
    assert second.status == STATUS_SUBMITTED
    assert second.reason == "already_submitted"
    assert browser.submit_clicks == 1
    assert engine.state is la.ApplyState.SUBMITTED


def test_submit_before_preview_is_human_stop():
    browser = FakeBrowser(happy_pages())
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")

    result = engine.submit("anything")

    assert result.status == STATUS_NEEDS_HUMAN
    assert result.reason == la.REASON_NO_PENDING
    assert browser.submit_clicks == 0


# --------------------------------------------------------------------------- #
# submit failure / uncertain: no retries
# --------------------------------------------------------------------------- #
def test_submit_click_failure_is_uncertain_and_never_retried():
    browser = FakeBrowser(
        happy_pages(),
        submit_error=RuntimeError("socket closed token=super-secret"),
    )
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")
    prepared = engine.prepare("https://www.linkedin.com/jobs/view/9/", profile())

    first = engine.submit(prepared.confirmation_token)
    second = engine.submit(prepared.confirmation_token)

    assert first.status == STATUS_UNCERTAIN
    assert first.reason == la.REASON_SUBMIT_OUTCOME_UNKNOWN
    assert second.status == STATUS_UNCERTAIN
    assert second.reason == la.REASON_SUBMIT_OUTCOME_UNKNOWN
    assert browser.submit_clicks == 1
    assert "super-secret" not in json.dumps(first.to_dict())
    assert engine.state is la.ApplyState.UNCERTAIN


@pytest.mark.parametrize(
    ("submit_text", "reason"),
    [
        ("Something went wrong. Please try again.", la.REASON_SUBMIT_FAILED),
        ("Your application was sent.", None),
    ],
)
def test_submit_verification_success_or_failure(submit_text, reason):
    browser = FakeBrowser(happy_pages(), submit_text=submit_text)
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")
    prepared = engine.prepare("https://www.linkedin.com/jobs/view/9/", profile())

    result = engine.submit(prepared.confirmation_token)

    if reason is None:
        assert result.status == STATUS_SUBMITTED
        assert result.submitted is True
    else:
        assert result.status == STATUS_UNCERTAIN
        assert result.reason == reason
        # A second call must not retry.
        assert engine.submit(prepared.confirmation_token).status == STATUS_UNCERTAIN
    assert browser.submit_clicks == 1


def test_unverifiable_submit_is_uncertain_not_success():
    browser = FakeBrowser(happy_pages(), submit_text="Still processing")
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")
    prepared = engine.prepare("https://www.linkedin.com/jobs/view/9/", profile())

    result = engine.submit(prepared.confirmation_token)

    assert result.status == STATUS_UNCERTAIN
    assert result.reason == la.REASON_SUBMIT_UNVERIFIED
    assert browser.submit_clicks == 1


# --------------------------------------------------------------------------- #
# secret / PII hygiene
# --------------------------------------------------------------------------- #
def test_result_contains_no_profile_values_token_or_cv_path():
    browser = FakeBrowser(happy_pages())
    engine = LinkedInEasyApply(
        browser,
        cv_filename="CV EN.pdf",
        cv_path="/tmp/opencode/private/CV EN.pdf",
    )
    prepared = engine.prepare("https://www.linkedin.com/jobs/view/9/?token=abc", profile())

    payload = json.dumps(prepared.to_dict())
    rendered = repr(prepared)

    for secret in (
        "jane.doe@example.com",
        "+15551234567",
        "Jane",
        "Doe",
        "hunter2-do-not-use",
        "PII-NOT-TO-LEAK",
        "/tmp/opencode/private",
        "token=abc",
    ):
        assert secret not in payload
        assert secret not in rendered
    assert prepared.confirmation_token
    assert prepared.confirmation_token not in payload
    assert prepared.confirmation_token not in rendered

    # The token is available when a caller explicitly asks for it.
    assert (
        prepared.to_dict(include_confirmation_token=True)["confirmation_token"]
        == prepared.confirmation_token
    )


def test_submitted_result_is_also_secret_free():
    browser = FakeBrowser(happy_pages())
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")
    prepared = engine.prepare("https://www.linkedin.com/jobs/view/9/", profile())
    submitted = engine.submit(prepared.confirmation_token)

    payload = json.dumps(submitted.to_dict())
    for secret in ("jane.doe@example.com", "+15551234567", "hunter2-do-not-use", "PII-NOT-TO-LEAK"):
        assert secret not in payload
    assert submitted.confirmation_token is None


# --------------------------------------------------------------------------- #
# label parsing helper
# --------------------------------------------------------------------------- #
def test_parse_modal_step_accepts_common_labels_and_rejects_garbage():
    assert la.parse_modal_step("Step 2 of 4") == (2, 4)
    assert la.parse_modal_step("Page 1/3") == (1, 3)
    assert la.parse_modal_step("no step here") == (None, None)
    with pytest.raises(ValueError):
        la.parse_modal_step("Step 5 of 3")


# --------------------------------------------------------------------------- #
# Portuguese modal labels
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Step 1 of 4", (1, 4)),
        ("step 2 of 4", (2, 4)),
        ("Page 1 of 4", (1, 4)),
        ("page 1/4", (1, 4)),
        ("1 de 4 páginas", (1, 4)),
        ("1 de 4 paginas", (1, 4)),
        ("página 1 de 4", (1, 4)),
        ("Página 1 de 4", (1, 4)),
        ("etapa 1 de 4", (1, 4)),
        ("passo 2 de 3", (2, 3)),
        ("1/4", (1, 4)),
        ("1 / 4", (1, 4)),
        ("1 de 4", (1, 4)),
        (
            "Candidate-se à empresa Brunel\n"
            "1 de 4 páginas\n"
            "Informações de contato",
            (1, 4),
        ),
        # A labeled modal position must win over an earlier bare fraction.
        ("3 de 9 unrelated body text\nPágina 2 de 4", (2, 4)),
        ("no step here", (None, None)),
    ],
)
def test_parse_modal_step_accepts_portuguese_and_english_labels(text, expected):
    assert la.parse_modal_step(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "0 de 4 páginas",
        "5 de 4 páginas",
        "1 de 0 páginas",
        "1 de 21 páginas",
        "Step 0 of 4",
        "page 1 of 40",
        "1/0",
    ],
)
def test_parse_modal_step_rejects_invalid_portuguese_labels(text):
    with pytest.raises(ValueError):
        la.parse_modal_step(text)


@pytest.mark.parametrize(
    "text",
    [
        "Página 1 de 4",
        "1 de 4 páginas",
        "Etapa 1 de 4",
        "Passo 1 de 4",
        "Candidatura simplificada",
        "Currículo",
        "Informações de contato",
        "Avançar",
        "Continuar",
        "Revisar",
        "Enviar candidatura",
    ],
)
def test_modal_markers_recognize_portuguese(text):
    assert la._modal_ready(text, ()) is True


# --------------------------------------------------------------------------- #
# Portuguese DOM flow (dialog + 3 contact inputs + Avançar)
# --------------------------------------------------------------------------- #
def pt_contact_page():
    return {
        "text": (
            "Candidate-se à empresa Brunel\n"
            "1 de 4 páginas\n"
            "Informações de contato\n"
            "E-mail\nCódigo do país\nCelular"
        ),
        "inputs": [
            {
                "name": "email",
                "label": "E-mail",
                "type": "email",
                "required": True,
                "selector": "input[name=email]",
            },
            {
                "name": "countryCode",
                "label": "Código do país",
                "type": "select",
                "required": True,
                "value": "br",
                "selector": "select[name=countryCode]",
                "options": [
                    {"value": "br", "label": "Brasil (+55)", "selected": True},
                ],
            },
            {
                "name": "phone",
                "label": "Celular",
                "type": "tel",
                "required": True,
                "selector": "input[name=phone]",
            },
        ],
    }


def pt_resume_page():
    return {
        "text": "2 de 4 páginas\nCurrículo\nEscolha um currículo",
        "inputs": [
            {
                "name": "resume",
                "label": "Currículo",
                "type": "radio",
                "required": True,
                "selector": "input[name=resume]",
                "options": [
                    {"value": "CV PT.pdf", "label": "CV PT.pdf"},
                    {"value": "CV EN.pdf", "label": "CV EN.pdf"},
                ],
            }
        ],
    }


def pt_questions_page():
    return {
        "text": "3 de 4 páginas\nPerguntas adicionais",
        "inputs": [
            {
                "name": "first_name",
                "label": "Nome",
                "type": "text",
                "required": True,
                "selector": "input[name=first_name]",
            },
            {
                "name": "last_name",
                "label": "Sobrenome",
                "type": "text",
                "required": True,
                "selector": "input[name=last_name]",
            },
        ],
    }


def pt_preview_page():
    return {
        "text": "4 de 4 páginas\nRevise sua candidatura\nEnviar candidatura",
        "inputs": [],
    }


def test_portuguese_easy_apply_reaches_preview_ready():
    browser = FakeBrowser(
        [pt_contact_page(), pt_resume_page(), pt_questions_page(), pt_preview_page()]
    )
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf", modal_wait_delay=0)

    prepared = engine.prepare(
        "https://www.linkedin.com/jobs/view/4490645860/?tracking=secret",
        profile(),
    )

    assert prepared.status == STATUS_PREVIEW_READY
    assert prepared.state == "preview_ready"
    assert prepared.reason is None
    assert prepared.confirmation_required is True
    assert prepared.confirmation_token
    assert prepared.modal_step == 4
    assert prepared.modal_pages == 4
    assert prepared.selected_resume == "CV EN.pdf"
    assert set(prepared.filled_fields) >= {"email", "phone", "first_name", "last_name"}
    assert prepared.job_url == "https://www.linkedin.com/jobs/view/4490645860/"
    assert browser.next_clicks == 3
    assert browser.submit_clicks == 0
    assert ("input[name=email]", "jane.doe@example.com") in browser.fill_calls
    assert ("input[name=phone]", "+15551234567") in browser.fill_calls
    assert ("select_radio", "input[name=resume]", "CV EN.pdf") in browser.actions


def test_portuguese_modal_that_does_not_advance_stays_fail_closed():
    browser = FakeBrowser([pt_contact_page()], page_stuck=True)
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf", modal_wait_delay=0)

    result = engine.prepare("https://www.linkedin.com/jobs/view/4490645860/", profile())

    assert result.status == STATUS_NEEDS_HUMAN
    assert result.reason == la.REASON_AMBIGUOUS
    assert result.submitted is False
    assert browser.submit_clicks == 0


class DelayedModalBrowser(FakeBrowser):
    """Return an empty dialog for the first N reads to model async rendering."""

    def __init__(self, pages, *, empty_reads: int, **kwargs) -> None:
        super().__init__(pages, **kwargs)
        self.empty_reads = empty_reads
        self._last_text_empty = False

    def get_modal_text(self):
        if self.modal_open and not self.submitted and self.empty_reads > 0:
            self.empty_reads -= 1
            self._last_text_empty = True
            return ""
        self._last_text_empty = False
        return super().get_modal_text()

    def get_inputs(self):
        if self._last_text_empty:
            return []
        return super().get_inputs()


def test_prepare_waits_for_delayed_portuguese_dialog_instead_of_ambiguous():
    browser = DelayedModalBrowser(
        [pt_contact_page(), pt_preview_page()],
        empty_reads=2,
    )
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf", modal_wait_delay=0)

    result = engine.prepare("https://www.linkedin.com/jobs/view/4490645860/", profile())

    assert result.status == STATUS_PREVIEW_READY
    assert result.reason is None
    assert result.modal_step == 4
    assert result.modal_pages == 4
    assert browser.submit_clicks == 0


def test_select_resume_accepts_already_selected_matching_cv():
    class Browser:
        def select_radio(self, selector, value):
            raise AssertionError("must not click an already selected matching radio")

    engine = la.LinkedInEasyApply(Browser(), cv_filename="Jane_Doe_CV_Full_EN.pdf")
    field = la.InputField(
        name="resume",
        type="radio",
        options=(
            la.FieldOption(
                value="",
                label="Jane Doe CV Full EN",
                selected=True,
            ),
        ),
    )

    ok, selected, reason = engine._select_resume([field])

    assert ok is True
    assert selected == "Jane_Doe_CV_Full_EN.pdf"
    assert reason is None


def test_next_button_includes_review_labels():
    assert "Avaliar" in la.NEXT_BUTTON
    assert "Revisar" in la.NEXT_BUTTON


def test_footer_sign_in_is_not_a_login_blocker():
    assert (
        la._blocker_reason(
            "About us. Sign in. Login. Cookies.",
            "https://www.linkedin.com/jobs/view/1/",
        )
        is None
    )


def test_login_url_or_explicit_session_message_is_a_blocker():
    assert (
        la._blocker_reason("", "https://www.linkedin.com/login")
        == la.REASON_LOGIN
    )
    assert (
        la._blocker_reason(
            "Session expired. Sign in to continue.",
            "https://www.linkedin.com/jobs/view/1/",
        )
        == la.REASON_LOGIN
    )


def test_safe_field_name_prefers_human_label_over_react_id():
    field = la.InputField(name="_r_2p_", label="How many years of Python experience?")
    assert la._safe_field_name(field) == "How many years of Python experience"


def test_explicit_operator_answers_fill_unknown_required_fields():
    browser = FakeBrowser([])
    engine = LinkedInEasyApply(browser)
    engine._answers = la._normalize_answers(
        {"years_python": "9", "years_development": "6"}
    )
    fields = [
        la.InputField(
            name="_r_2p_",
            label="How many years of professional software development experience do you have?",
            type="text",
            required=True,
            selector="#_r_2p_",
        ),
        la.InputField(
            name="_r_31_",
            label="How many years of hands-on experience do you have with Python?",
            type="text",
            required=True,
            selector="#_r_31_",
        ),
    ]

    unknown, filled = engine._fill_fields(fields, {})

    assert unknown == ()
    assert len(filled) == 2
    assert browser.fill_calls == [("#_r_2p_", "6"), ("#_r_31_", "9")]


def test_portuguese_candidatura_enviada_is_success():
    browser = FakeBrowser(happy_pages(), submit_text="Candidatura enviada")
    engine = LinkedInEasyApply(browser, cv_filename="CV EN.pdf")

    prepared = engine.prepare(
        "https://www.linkedin.com/jobs/view/123/", profile()
    )
    submitted = engine.submit(prepared.confirmation_token)

    assert prepared.status == STATUS_PREVIEW_READY
    assert submitted.status == STATUS_SUBMITTED
    assert submitted.submitted is True
    assert browser.submit_clicks == 1


@pytest.mark.parametrize(
    ("label", "answers", "expected"),
    [
        (
            "Expected gross monthly salary in BRL for a CLT contract",
            {"salary_clt": "12000"},
            "12000",
        ),
        ("Salary PJ", {"salary_pj": "15000"}, "15000"),
        ("Expected salary in USD", {"salary_usd": "4000"}, "4000"),
    ],
)
def test_contract_specific_salary_answers(label, answers, expected):
    form_field = la.InputField(label=label, type="text")
    assert la._match_answer(form_field, answers) == expected
