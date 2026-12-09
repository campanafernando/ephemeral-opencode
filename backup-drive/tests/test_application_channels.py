"""Offline tests for the multi-channel application layer.

No browser, network, Playwright, Celery, credentials or real PII are involved:
the injected browser is an in-memory fake and all profile values are fake.
"""

from __future__ import annotations

import pytest

import application_channels as ac
import personal_linkedin as pl


# --------------------------------------------------------------------------- #
# fake browser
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
        start_url: str = "https://jobs.example.test/apply",
        submit_text: str = "Your application was submitted successfully.",
        submit_url: str = "",
        submit_error: Exception | None = None,
        fill_error: Exception | None = None,
        capture: str | None = "private://artifact/1",
    ) -> None:
        self.pages = list(pages)
        self.start_url = start_url
        self.submit_text = submit_text
        self.submit_url = submit_url
        self.submit_error = submit_error
        self.fill_error = fill_error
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

    # -- navigation / reading --------------------------------------------- #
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
        if self.submitted and self.submit_url:
            return self.submit_url
        return (self._page() or {}).get("url") or self.url

    def get_modal_text(self) -> str:
        if self.submitted:
            return self.submit_text
        return (self._page() or {}).get("text", "")

    def get_inputs(self):
        if self.submitted:
            return []
        return (self._page() or {}).get("inputs", [])

    # -- interactions ------------------------------------------------------ #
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
            if self.submit_error is not None:
                raise self.submit_error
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
        if self.fill_error is not None:
            raise self.fill_error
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


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #
PROFILE = {
    "full_name": "Fake Candidate",
    "email": "fake.candidate@example.test",
    "phone": "+10000000000",
    "city": "Fake City",
    "state": "Fake State",
    "country": "Fake Country",
    "postal_code": "00000-000",
    "linkedin": "https://www.linkedin.com/in/fake-candidate",
    "github": "https://github.com/fake-candidate",
    "website": "https://fake.example.test",
    "headline": "Python backend engineer",
    "password": "must-never-be-filled",
    "private_notes": "PII-NOT-TO-LEAK",
}


def generic_job() -> ac.JobPosting:
    return ac.JobPosting(
        url="https://boards.greenhouse.io/acme/jobs/1",
        title="Senior Python Backend Engineer",
        company="Acme",
        channel=ac.CHANNEL_EXTERNAL_ATS,
    )


def gupy_job() -> ac.JobPosting:
    return ac.JobPosting(
        url="https://acme.gupy.io/jobs/123",
        title="Pessoa Desenvolvedora Python",
        company="Acme",
        channel=ac.CHANNEL_GUPY,
    )


# --------------------------------------------------------------------------- #
# channel derivation / job coercion
# --------------------------------------------------------------------------- #
def test_derive_channel_from_url_and_linkedin_easy_apply_flag():
    assert (
        ac.derive_channel("https://www.linkedin.com/jobs/view/1/")
        == ac.CHANNEL_LINKEDIN_EASY_APPLY
    )
    assert (
        ac.derive_channel(
            "https://www.linkedin.com/jobs/view/2/", easy_apply=False
        )
        == ac.CHANNEL_EXTERNAL_ATS
    )
    assert (
        ac.derive_channel("https://acme.gupy.io/jobs/3")
        == ac.CHANNEL_GUPY
    )
    assert (
        ac.derive_channel("https://boards.greenhouse.io/acme/jobs/4")
        == ac.CHANNEL_EXTERNAL_ATS
    )
    assert (
        ac.derive_channel("https://jobs.lever.co/acme/5")
        == ac.CHANNEL_EXTERNAL_ATS
    )


def test_coerce_job_accepts_mapping_and_derives_channel():
    job = ac.coerce_job(
        {
            "url": "https://acme.gupy.io/jobs/9",
            "title": "Backend",
            "company": "Acme",
            "tags": ["remote"],
        }
    )
    assert job.channel == ac.CHANNEL_GUPY
    assert job.apply_url == "https://acme.gupy.io/jobs/9"


# --------------------------------------------------------------------------- #
# mapper
# --------------------------------------------------------------------------- #
def test_mapper_fills_known_fields_only_and_skips_sensitive_inputs():
    mapper = ac.FormFieldMapper()
    fields = [
        field("name", "Full name", required=True),
        field("email", "Email", type="email", required=True),
        field("phone", "Phone", type="tel"),
        field("password", "Password", required=True),
        field("private_notes", "Private notes"),
        field("cv", "Resume", type="file", required=True),
    ]

    result = mapper.map(fields, PROFILE)

    assert [item.key for item in result.fills] == ["full_name", "email", "phone"]
    assert result.fills[0].value == "Fake Candidate"
    assert all("password" not in item.value.lower() for item in result.fills)
    # Unknown optional fields and file fields are skipped, not guessed.
    assert result.unknown_required[0].field_label == "Password"


def test_mapper_unknown_required_field_returns_safe_needs_human_label():
    mapper = ac.FormFieldMapper()
    fields = [field("security_clearance", "Security clearance", required=True)]

    result = mapper.map(fields, PROFILE)

    assert result.needs_human
    assert result.unknown_required[0].reason == ac.REASON_UNKNOWN_QUESTION
    assert result.unknown_required[0].field_label == "Security clearance"


def test_mapper_missing_required_known_value_is_not_guessed():
    mapper = ac.FormFieldMapper()
    fields = [field("email", "Email", type="email", required=True)]

    result = mapper.map(fields, {"full_name": "Fake Candidate"})

    assert result.unknown_required[0].reason == ac.REASON_MISSING_PROFILE_VALUE
    assert result.unknown_required[0].field_label == "Email"


def test_mapper_accepts_injected_safe_aliases():
    mapper = ac.FormFieldMapper(safe_aliases={"cpf": ("documento", "doc")})
    fields = [field("documento", "Documento", required=True)]

    result = mapper.map(fields, {"cpf": "00000000000"})

    assert result.fills[0].key == "cpf"
    assert result.fills[0].value == "00000000000"


def test_mapper_safe_label_redacts_email_and_phone():
    mapper = ac.FormFieldMapper()
    fields = [
        field(
            "recruiter_note",
            "Recruiter contact fake@example.test +15551234567",
            required=True,
        )
    ]

    result = mapper.map(fields, PROFILE)

    label = result.unknown_required[0].field_label
    assert "fake@example.test" not in label
    assert "5551234567" not in label
    assert "[redacted]" in label


# --------------------------------------------------------------------------- #
# generic prepare
# --------------------------------------------------------------------------- #
def test_generic_prepare_fills_and_stops_before_submit():
    browser = FakeFormBrowser(
        [
            page(
                "Apply for this job\nPlease fill your details",
                [
                    field("name", "Full name", required=True),
                    field("email", "Email", type="email", required=True),
                ],
                next=True,
            ),
            page(
                "Review and submit application",
                [],
                submit=True,
            ),
        ]
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_PREVIEW_READY
    assert preview.confirmation_required
    assert preview.confirmation_token
    assert preview.filled_fields == ("full_name", "email")
    assert browser.submit_clicks == 0
    assert browser.next_clicks == 1
    assert ("#name", "Fake Candidate") in browser.fills
    assert ("#email", "fake.candidate@example.test") in browser.fills


def test_application_key_ignores_slug_but_keeps_job_id():
    uuid = "00000000-0000-4000-8000-7293dc18e08b"
    assert ac._application_key(
        f"https://brq.inhire.app/vagas/{uuid}/desenvolvedora-senior"
    ) == ac._application_key(
        f"https://brq.inhire.app/vagas/{uuid}/desenvolvedora-saanior"
    )
    assert ac._same_application_page(
        "https://job-boards.greenhouse.io/openmined/jobs/4477421009?gh_src=x",
        "https://job-boards.greenhouse.io/openmined/jobs/4477421009",
    )
    assert not ac._same_application_page(
        "https://job-boards.greenhouse.io/openmined/jobs/1",
        "https://job-boards.greenhouse.io/openmined/jobs/2",
    )


def test_generic_prepare_commits_custom_country_dropdowns_before_city():
    class DropdownBrowser(FakeFormBrowser):
        def __init__(self, pages):
            super().__init__(pages)
            self.dropdowns: list[tuple[str, str]] = []

        def has_selector(self, selector: str) -> bool:
            if selector in {
                "[name='country']",
                "[name='districtBr']",
                "[name='phoneCountry']",
            }:
                return True
            return super().has_selector(selector)

        def select_dropdown(self, selector: str, value: str) -> bool:
            self.dropdowns.append((selector, value))
            return True

    browser = DropdownBrowser(
        [
            page(
                "Apply for this job",
                [
                    field("country", "Country of origin", required=True),
                    field("district", "City", required=True),
                    field("name", "Full name", required=True),
                ],
                next=True,
            ),
            page("Review and submit application", [], submit=True),
        ]
    )
    adapter = ac.GenericFormAdapter(browser)
    profile = {**PROFILE, "country": "Brazil", "city": "Cidade Exemplo"}

    preview = adapter.prepare(generic_job(), profile, cv_ref=None)

    assert preview.status == ac.STATUS_PREVIEW_READY
    assert ("[name='country']", "Brazil") in browser.dropdowns
    assert ("[name='districtBr']", "Cidade Exemplo") in browser.dropdowns
    assert ("[name='phoneCountry']", "Brazil") in browser.dropdowns
    assert ("#district", "Cidade Exemplo") in browser.fills


def test_generic_prepare_unknown_required_field_needs_human():
    browser = FakeFormBrowser(
        [
            page(
                "Apply for this job",
                [
                    field("name", "Full name", required=True),
                    field("security_clearance", "Security clearance", required=True),
                ],
                next=True,
            )
        ]
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_NEEDS_HUMAN
    assert preview.reason == ac.REASON_UNKNOWN_QUESTION
    assert preview.unknown_fields == ("Security clearance",)
    assert preview.confirmation_token is None
    assert browser.submit_clicks == 0
    assert browser.next_clicks == 0


def test_generic_prepare_captcha_needs_human_without_clicking():
    browser = FakeFormBrowser(
        [page("Please prove you are human: complete the captcha", [], next=True)]
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_NEEDS_HUMAN
    assert preview.reason == ac.REASON_CAPTCHA
    assert browser.submit_clicks == 0
    assert browser.next_clicks == 0


def test_generic_prepare_login_and_2fa_need_human():
    for text, reason in (
        ("Sign in to continue", ac.REASON_LOGIN),
        ("Digite o código de verificação / 2FA", ac.REASON_TWO_FACTOR),
    ):
        browser = FakeFormBrowser([page(text, [], next=True)])
        adapter = ac.GenericFormAdapter(browser)
        preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)
        assert preview.status == ac.STATUS_NEEDS_HUMAN
        assert preview.reason == reason
        assert browser.submit_clicks == 0


def test_generic_prepare_ignores_login_nav_and_recaptcha_footer():
    browser = FakeFormBrowser(
        [
            page(
                "Apply for this job\nLogin\n"
                "This site is protected by reCAPTCHA and the Google "
                "Privacy Policy and Terms of Service apply.",
                [
                    field("name", "Full name", required=True),
                    field("email", "Email", type="email", required=True),
                ],
                next=True,
            ),
            page("Review and submit application", [], submit=True),
        ]
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_PREVIEW_READY
    assert browser.next_clicks == 1
    assert ("#name", "Fake Candidate") in browser.fills


def test_generic_prepare_auth_url_is_a_login_wall():
    browser = FakeFormBrowser(
        [
            page(
                "Welcome back",
                [field("email", "Email", type="email")],
                next=True,
                url="https://jobs.example.test/login",
            )
        ]
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_NEEDS_HUMAN
    assert preview.reason == ac.REASON_LOGIN
    assert browser.next_clicks == 0


class ApplyNowBrowser(FakeFormBrowser):
    def click(self, selector: str):
        if "Apply now" in selector:
            self.actions.append(("click", selector))
            if self.index < len(self.pages) - 1:
                self.index += 1
            return True
        return super().click(selector)


def test_generic_prepare_dismisses_cookie_consent_before_filling():
    browser = FakeFormBrowser(
        [
            page(
                "Apply for this job",
                [
                    field("name", "Full name", required=True),
                    field("email", "Email", type="email", required=True),
                ],
                next=True,
            ),
            page("Review and submit application", [], submit=True),
        ]
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_PREVIEW_READY
    clicks = [action[1] for action in browser.actions if action[0] == "click"]
    assert any("Accept all" in selector for selector in clicks)


def test_generic_prepare_clicks_apply_now_and_opens_the_form():
    browser = ApplyNowBrowser(
        [
            page("Forward Deployed Engineer\nApply now"),
            page(
                "Apply for this job",
                [
                    field("name", "Full name", required=True),
                    field("email", "Email", type="email", required=True),
                ],
                next=True,
            ),
            page("Review and submit application", [], submit=True),
        ]
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_PREVIEW_READY
    clicks = [action for action in browser.actions if action[0] == "click"]
    assert any("Apply now" in selector for _kind, selector in clicks)
    assert ("#name", "Fake Candidate") in browser.fills


def test_generic_prepare_email_first_auth_form_is_a_login_wall():
    browser = FakeFormBrowser(
        [
            page(
                "Sign in to your account\nEnter your email to continue",
                [field("email", "Email", type="email")],
                next=True,
            )
        ]
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_NEEDS_HUMAN
    assert preview.reason == ac.REASON_LOGIN
    assert browser.fills == []
    assert browser.next_clicks == 0


class VisibleCaptchaBrowser(FakeFormBrowser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.visible_captcha = False

    def has_visible_selector(self, selector):
        return self.visible_captcha and "captcha" in selector.lower()


def test_generic_prepare_visible_captcha_blocks_before_filling():
    browser = VisibleCaptchaBrowser(
        [
            page(
                "Apply for this job",
                [field("email", "Email", type="email")],
                next=True,
            )
        ]
    )
    browser.visible_captcha = True
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_NEEDS_HUMAN
    assert preview.reason == ac.REASON_CAPTCHA
    assert browser.fills == []


def test_submit_rechecks_visible_captcha_without_clicking():
    browser = VisibleCaptchaBrowser(
        [
            page(
                "Apply for this job",
                [
                    field("name", "Full name", required=True),
                    field("email", "Email", type="email", required=True),
                ],
                next=True,
            ),
            page("Review and submit application", [], submit=True),
        ]
    )
    adapter = ac.GenericFormAdapter(browser)
    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)
    assert preview.status == ac.STATUS_PREVIEW_READY

    browser.visible_captcha = True
    result = adapter.submit(preview.confirmation_token)

    assert result.status == ac.STATUS_NEEDS_HUMAN
    assert result.reason == ac.REASON_CAPTCHA
    assert browser.submit_clicks == 0


def test_generic_prepare_password_field_is_a_login_wall():
    browser = FakeFormBrowser(
        [
            page(
                "Sign in to your account",
                [field("password", "Password", type="password")],
                next=True,
            )
        ]
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_NEEDS_HUMAN
    assert preview.reason == ac.REASON_LOGIN
    assert browser.next_clicks == 0


def test_hidden_password_field_does_not_trigger_login_wall():
    hidden_password = field("password", "Password", type="password")
    hidden_password["visible"] = False
    browser = FakeFormBrowser(
        [
            page(
                "Apply for this job",
                [
                    hidden_password,
                    field("name", "Full name", required=True),
                    field("email", "Email", type="email", required=True),
                ],
                next=True,
            ),
            page("Review and submit application", [], submit=True),
        ]
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_PREVIEW_READY
    assert browser.next_clicks == 1


def test_generic_prepare_missing_required_cv_needs_human():
    browser = FakeFormBrowser(
        [
            page(
                "Apply",
                [field("resume", "Resume", type="file", required=True)],
                submit=True,
                file=True,
            )
        ]
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_NEEDS_HUMAN
    assert preview.reason == ac.REASON_MISSING_CV


# --------------------------------------------------------------------------- #
# Gupy
# --------------------------------------------------------------------------- #
def test_gupy_prepare_uploads_cv_and_uses_gupy_conventions():
    browser = FakeFormBrowser(
        [
            page(
                "Candidate-se à vaga\nPreencha seus dados",
                [
                    field("nome", "Nome completo", required=True),
                    field("email", "E-mail", type="email", required=True),
                    field("telefone", "Telefone", type="tel", required=True),
                    field(
                        "resume",
                        "Currículo",
                        type="file",
                        required=True,
                        selector="input[type=file]",
                    ),
                ],
                submit=True,
                file=True,
            )
        ]
    )
    adapter = ac.GupyAdapter(browser)

    preview = adapter.prepare(gupy_job(), PROFILE, cv_ref="cv-ref-private")

    assert preview.status == ac.STATUS_PREVIEW_READY
    assert preview.channel == ac.CHANNEL_GUPY
    assert browser.submit_clicks == 0
    assert browser.uploads == [("input[type=file]", "cv-ref-private")]
    assert ("#email", "fake.candidate@example.test") in browser.fills


def test_gupy_login_page_needs_human():
    browser = FakeFormBrowser(
        [page("Faça login na Gupy para continuar", [], next=True)]
    )
    adapter = ac.GupyAdapter(browser)

    preview = adapter.prepare(gupy_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_NEEDS_HUMAN
    assert preview.reason == ac.REASON_LOGIN
    assert browser.submit_clicks == 0


# --------------------------------------------------------------------------- #
# submit
# --------------------------------------------------------------------------- #
def _prepared_generic():
    browser = FakeFormBrowser(
        [
            page(
                "Apply for this job",
                [field("name", "Full name", required=True)],
                next=True,
            ),
            page("Review and submit application", [], submit=True),
        ]
    )
    adapter = ac.GenericFormAdapter(browser)
    preview = adapter.prepare(generic_job(), PROFILE)
    return browser, adapter, preview


def test_submit_without_token_never_clicks():
    browser, adapter, preview = _prepared_generic()

    result = adapter.submit()

    assert result.status == ac.STATUS_NEEDS_HUMAN
    assert result.reason == ac.REASON_CONFIRMATION_REQUIRED
    assert browser.submit_clicks == 0
    # The pending token is still usable after a missing confirmation.
    assert adapter.submit(preview.confirmation_token).status == ac.STATUS_SUBMITTED


def test_invalid_token_does_not_consume_the_real_token():
    browser, adapter, preview = _prepared_generic()

    rejected = adapter.submit("not-the-token")

    assert rejected.status == ac.STATUS_NEEDS_HUMAN
    assert rejected.reason == ac.REASON_INVALID_CONFIRMATION
    assert browser.submit_clicks == 0

    accepted = adapter.submit(preview.confirmation_token)
    assert accepted.status == ac.STATUS_SUBMITTED
    assert browser.submit_clicks == 1


def test_submit_succeeds_once_and_cannot_repeat():
    browser, adapter, preview = _prepared_generic()

    first = adapter.submit(preview.confirmation_token)
    second = adapter.submit(preview.confirmation_token)

    assert first.status == ac.STATUS_SUBMITTED
    assert first.submitted is True
    assert second.status == ac.STATUS_SUBMITTED
    assert second.reason == ac.REASON_ALREADY_SUBMITTED
    assert browser.submit_clicks == 1


def test_submit_unverified_is_uncertain_and_never_retries():
    browser = FakeFormBrowser(
        [
            page("Apply", [field("name", "Full name", required=True)], submit=True),
        ],
        submit_text="",
    )
    adapter = ac.GenericFormAdapter(browser)
    preview = adapter.prepare(generic_job(), PROFILE)
    assert preview.confirmation_required

    first = adapter.submit(preview.confirmation_token)
    second = adapter.submit(preview.confirmation_token)

    assert first.status == ac.STATUS_UNCERTAIN
    assert first.reason == ac.REASON_SUBMIT_UNVERIFIED
    assert second.status == ac.STATUS_UNCERTAIN
    assert browser.submit_clicks == 1


def test_submit_failure_marker_is_uncertain():
    browser = FakeFormBrowser(
        [
            page("Apply", [field("name", "Full name", required=True)], submit=True),
        ],
        submit_text="Something went wrong",
    )
    adapter = ac.GenericFormAdapter(browser)
    preview = adapter.prepare(generic_job(), PROFILE)

    result = adapter.submit(preview.confirmation_token)

    assert result.status == ac.STATUS_UNCERTAIN
    assert result.reason == ac.REASON_SUBMIT_FAILED
    assert browser.submit_clicks == 1


def test_prepare_captures_private_artifact_reference():
    browser = FakeFormBrowser(
        [
            page("Apply", [field("name", "Full name", required=True)], submit=True),
        ],
        capture="private://evidence/abc",
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE)

    assert preview.artifact_ref == "private://evidence/abc"
    assert "private://" not in repr(preview)
    assert "artifact_ref" not in preview.to_dict()


# --------------------------------------------------------------------------- #
# orchestrator
# --------------------------------------------------------------------------- #
def test_orchestrator_feature_flag_defaults_off_and_has_no_side_effect():
    browser = FakeFormBrowser(
        [page("Apply", [field("name", "Full name", required=True)], submit=True)]
    )
    orchestrator = ac.ApplicationOrchestrator(
        [ac.GenericFormAdapter(browser)], env={}
    )

    preview = orchestrator.prepare(generic_job(), PROFILE)

    assert preview.status == ac.STATUS_NEEDS_HUMAN
    assert preview.reason == ac.REASON_FEATURE_DISABLED
    assert browser.actions == []
    assert orchestrator.evidence


def test_orchestrator_selects_most_specific_channel():
    browser = FakeFormBrowser([])
    orchestrator = ac.ApplicationOrchestrator(
        [ac.GenericFormAdapter(browser), ac.GupyAdapter(browser)],
        enabled=True,
    )

    assert orchestrator.select(gupy_job()) is orchestrator._channels[ac.CHANNEL_GUPY]
    generic = orchestrator.select(generic_job())
    assert generic is not None
    assert generic.name == ac.CHANNEL_EXTERNAL_ATS


def test_orchestrator_records_secret_free_evidence_and_requires_token():
    browser = FakeFormBrowser(
        [
            page(
                "Apply",
                [
                    field("name", "Full name", required=True),
                    field("email", "Email", type="email", required=True),
                ],
                submit=True,
            )
        ]
    )
    orchestrator = ac.ApplicationOrchestrator(
        [ac.GenericFormAdapter(browser)], enabled=True
    )

    preview = orchestrator.prepare(generic_job(), PROFILE, cv_ref="private-cv-ref")
    assert preview.status == ac.STATUS_PREVIEW_READY
    assert browser.submit_clicks == 0

    rejected = orchestrator.submit()
    assert rejected.reason == ac.REASON_CONFIRMATION_REQUIRED
    assert browser.submit_clicks == 0

    accepted = orchestrator.submit(preview.confirmation_token)
    assert accepted.status == ac.STATUS_SUBMITTED
    assert browser.submit_clicks == 1

    records = orchestrator.evidence
    assert len(records) == 3
    assert all(record.timestamp.tzinfo is not None for record in records)

    rendered = repr(orchestrator.evidence_dicts())
    assert "fake.candidate@example.test" not in rendered
    assert "private-cv-ref" not in rendered
    assert preview.confirmation_token not in rendered
    assert "artifact_ref" not in rendered


def test_orchestrator_records_private_artifact_only_when_requested():
    browser = FakeFormBrowser(
        [
            page(
                "Apply",
                [field("name", "Full name", required=True)],
                submit=True,
            )
        ],
        capture="private://evidence/xyz",
    )
    orchestrator = ac.ApplicationOrchestrator(
        [ac.GenericFormAdapter(browser)], enabled=True
    )

    orchestrator.prepare(generic_job(), PROFILE)

    public = orchestrator.evidence_dicts()[0]
    private = orchestrator.evidence[0].to_dict(include_artifact_ref=True)

    assert "artifact_ref" not in public
    assert private["artifact_ref"] == "private://evidence/xyz"


# --------------------------------------------------------------------------- #
# personal_linkedin card channel
# --------------------------------------------------------------------------- #
class FakeLinkedInRunner:
    def __init__(self, results):
        self.results = list(results)
        self.query = None

    def search(self, query):
        self.query = query
        return list(self.results)

    def detail(self, url):
        return {}


def _raw_linkedin_job(**overrides) -> dict:
    raw = {
        "url": "https://www.linkedin.com/jobs/view/1",
        "title": "Senior Python Backend Engineer",
        "company": "Acme",
        "location": "Remote - LATAM",
        "remote": True,
        "salary": "$6,000/month",
        "easy_apply": True,
        "description": "Python FastAPI backend automation services",
    }
    raw.update(overrides)
    return raw


def test_linkedin_search_does_not_filter_easy_apply_by_default_and_exposes_channel():
    runner = FakeLinkedInRunner([_raw_linkedin_job()])
    ops = pl.LinkedInOps(runner)

    results = ops.search("python backend")

    assert runner.query.easy_apply is False
    assert results[0]["channel"] == ac.CHANNEL_LINKEDIN_EASY_APPLY


def test_linkedin_search_marks_non_easy_apply_card_as_external_ats():
    runner = FakeLinkedInRunner([_raw_linkedin_job(easy_apply=False)])
    ops = pl.LinkedInOps(runner)

    results = ops.search("python backend")

    assert results[0]["channel"] == ac.CHANNEL_EXTERNAL_ATS


def test_generic_prepare_human_check_is_captcha_not_navigation_failed():
    browser = FakeFormBrowser(
        [
            page(
                "Apply for this job\nPlease verify that you are human\n"
                "Check the box below to continue.",
                [field("email", "Email", type="email")],
                next=True,
            )
        ]
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_NEEDS_HUMAN
    assert preview.reason == ac.REASON_CAPTCHA
    assert browser.next_clicks == 0
    assert browser.submit_clicks == 0


class PageScopedCaptchaBrowser(FakeFormBrowser):
    def get_modal_text(self):
        return "cookie banner"

    def get_page_text(self):
        return "Please verify that you are human. Check the box below to continue."

    def get_page_inputs(self):
        return self.get_inputs()


def test_generic_prepare_reads_full_page_and_detects_human_check():
    browser = PageScopedCaptchaBrowser(
        [page("unused modal", [field("email", "Email", type="email")], next=True)]
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_NEEDS_HUMAN
    assert preview.reason == ac.REASON_CAPTCHA
    assert browser.next_clicks == 0


class SelectorCaptchaBrowser(FakeFormBrowser):
    def has_selector(self, selector):
        return "turnstile" in selector.lower()

    def get_page_text(self):
        return (self._page() or {}).get("text", "")

    def get_page_inputs(self):
        return self.get_inputs()


def test_generic_prepare_detects_captcha_text_before_clicking():
    browser = SelectorCaptchaBrowser(
        [
            page(
                "Apply for this job\nPlease verify that you are human",
                [field("email", "Email", type="email")],
                next=True,
            )
        ]
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_NEEDS_HUMAN
    assert preview.reason == ac.REASON_CAPTCHA
    assert browser.next_clicks == 0


class LateCaptchaBrowser(FakeFormBrowser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._text_calls = 0

    def get_page_text(self):
        self._text_calls += 1
        if self._text_calls <= 1:
            return "Apply for this job"
        return "Please verify that you are human. Check the box below to continue."

    def get_page_inputs(self):
        return self.get_inputs()


def test_generic_prepare_rechecks_late_captcha_before_ambiguous():
    browser = LateCaptchaBrowser(
        [page("Apply for this job", [field("email", "Email", type="email")], next=False)]
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_NEEDS_HUMAN
    assert preview.reason == ac.REASON_CAPTCHA
    assert browser.next_clicks == 0


def test_mapper_ignores_hidden_duplicate_form_fields():
    hidden = field("hidden_email", "Email", type="email", required=True)
    hidden["visible"] = False
    visible = field("email", "Email", type="email", required=True)
    mapper = ac.FormFieldMapper()

    result = mapper.map([hidden, visible], {"email": "operator@example.test"})

    assert [item.key for item in result.fills] == ["email"]
    assert result.unknown_required == ()


def test_mapper_uses_operator_answer_by_full_label():
    mapper = ac.FormFieldMapper()
    fields = [
        field(
            "q1",
            "How many years of Python experience?",
            required=True,
        )
    ]
    result = mapper.map(
        fields,
        {"how_many_years_of_python_experience": "8"},
    )

    assert result.unknown_required == ()
    assert result.fills[0].value == "8"


def test_mapper_normalizes_salary_mask_and_phone_country():
    mapper = ac.FormFieldMapper()
    fields = [
        field("salaryExpectation", "Salary as contractor", required=True),
        field("phoneCountry", "Phone country"),
        field("phone", "Cell phone with area code"),
    ]

    result = mapper.map(
        fields,
        {
            "salary_expectation": "R$ 15.000,00",
            "phone": "11999999999",
            "phone_country": "+55",
        },
    )

    by_key = {item.key: item.value for item in result.fills}
    assert by_key["salary_expectation"] == "15000"
    assert by_key["phone_country"] == "+55"
    assert by_key["phone"] == "11999999999"


class HiddenTurnstileBrowser(FakeFormBrowser):
    def has_selector(self, selector):
        low = selector.lower()
        if "turnstile" in low or "captcha" in low:
            return True
        return super().has_selector(selector)

    def has_visible_selector(self, selector):
        return False

    def get_page_text(self):
        return (self._page() or {}).get("text", "")

    def get_page_inputs(self):
        return self.get_inputs()


def test_hidden_turnstile_does_not_block_form_filling():
    browser = HiddenTurnstileBrowser(
        [
            page(
                "Apply for this job",
                [
                    field("name", "Full name", required=True),
                    field("email", "Email", type="email", required=True),
                ],
                next=True,
            ),
            page("Review and submit application", [], submit=True),
        ]
    )
    adapter = ac.GenericFormAdapter(browser)

    preview = adapter.prepare(generic_job(), PROFILE, cv_ref=None)

    assert preview.status == ac.STATUS_PREVIEW_READY
    assert browser.next_clicks == 1
    assert ("#name", "Fake Candidate") in browser.fills


def test_mapper_uses_contract_specific_salary_values():
    mapper = ac.FormFieldMapper()
    fields = [
        field("salary_clt", "Salary CLT", required=True),
        field("salary_pj", "Salary PJ", required=True),
        field("salary_usd", "Salary USD", required=True),
    ]

    result = mapper.map(
        fields,
        {"salary_clt": "12000", "salary_pj": "15000", "salary_usd": "4000"},
    )

    by_key = {item.key: item.value for item in result.fills}
    assert by_key == {
        "salary_clt": "12000",
        "salary_pj": "15000",
        "salary_usd": "4000",
    }
