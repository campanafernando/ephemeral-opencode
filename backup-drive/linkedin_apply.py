"""LinkedIn Easy Apply state machine with an injected browser.

This module is deliberately **offline and standalone**: it imports only the
Python standard library and never imports a browser driver, HTTP client,
Celery, FastAPI or any credentials.  The caller supplies an object implementing
the :class:`ApplyBrowser` protocol; tests use a fake.

The flow is split in two phases so a side effect can never happen without an
explicit human confirmation:

``prepare(job_url, profile)``
    Open the job, click *Easy Apply*, follow the modal pages, select the
    existing resume whose filename matches ``cv_filename`` and fill only safe,
    known profile fields.  It stops at the review/preview page and returns a
    one-time ``confirmation_token``.

``submit(confirmation_token)``
    Verify the token, consume it, click *Submit* exactly once and verify the
    success message.  A rejected/invalid token never clicks.  If the result of
    the click is unknown, the engine latches ``uncertain`` and never retries.

Fail-closed states return ``status == "needs_human"`` and a stable reason code.
No profile value, CV bytes, filesystem path or browser exception text is ever
placed in an :class:`ApplyResult`; :meth:`ApplyResult.to_dict` omits the
confirmation token unless explicitly requested.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import time
import unicodedata
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable
from urllib.parse import urlsplit

__all__ = [
    # protocol
    "ApplyBrowser",
    # state / status
    "ApplyState",
    "STATUS_PREVIEW_READY",
    "STATUS_SUBMITTED",
    "STATUS_NEEDS_HUMAN",
    "STATUS_UNCERTAIN",
    # reasons
    "REASON_LOGIN",
    "REASON_CAPTCHA",
    "REASON_CHECKPOINT",
    "REASON_UNKNOWN_QUESTION",
    "REASON_MISSING_CV",
    "REASON_NO_EASY_APPLY",
    "REASON_MODAL_NOT_READY",
    "REASON_AMBIGUOUS",
    "REASON_CONFIRMATION_REQUIRED",
    "REASON_INVALID_CONFIRMATION",
    "REASON_NO_PENDING",
    "REASON_NAVIGATION_FAILED",
    "REASON_SUBMIT_OUTCOME_UNKNOWN",
    "REASON_SUBMIT_UNVERIFIED",
    "REASON_SUBMIT_FAILED",
    # selectors
    "EASY_APPLY_BUTTON",
    "NEXT_BUTTON",
    "SUBMIT_BUTTON",
    "RESUME_SELECTOR",
    "UPLOAD_CV_SELECTOR",
    "UPLOAD_CV_BUTTON",
    # models
    "ApplyResult",
    "InputField",
    "FieldOption",
    # engine
    "LinkedInEasyApply",
    "EasyApply",
    # helpers
    "parse_modal_step",
]

# --------------------------------------------------------------------------- #
# statuses and reason codes
# --------------------------------------------------------------------------- #
STATUS_PREVIEW_READY = "preview_ready"
STATUS_SUBMITTED = "submitted"
STATUS_NEEDS_HUMAN = "needs_human"
STATUS_UNCERTAIN = "uncertain"

REASON_LOGIN = "login"
REASON_CAPTCHA = "captcha"
REASON_CHECKPOINT = "checkpoint"
REASON_UNKNOWN_QUESTION = "unknown_required_question"
REASON_MISSING_CV = "missing_cv"
REASON_NO_EASY_APPLY = "no_easy_apply"
REASON_MODAL_NOT_READY = "modal_not_ready"
REASON_AMBIGUOUS = "ambiguous_state"
REASON_CONFIRMATION_REQUIRED = "confirmation_required"
REASON_INVALID_CONFIRMATION = "invalid_confirmation"
REASON_NO_PENDING = "no_pending_application"
REASON_NAVIGATION_FAILED = "navigation_failed"
REASON_SUBMIT_OUTCOME_UNKNOWN = "submit_outcome_unknown"
REASON_SUBMIT_UNVERIFIED = "submit_unverified"
REASON_SUBMIT_FAILED = "submit_failed"

# Selectors are intentionally conservative and easy to override in a fake or
# in a future adapter.  They are the only selectors this module ever clicks.
EASY_APPLY_BUTTON = (
    "button[aria-label*='Easy Apply' i], "
    "button[aria-label*='candidatura simplificada' i], "
    "button:has-text('Easy Apply'), "
    "button:has-text('Candidatura simplificada')"
)
NEXT_BUTTON = (
    "button[aria-label*='next' i], "
    "button[aria-label*='continue' i], "
    "button[aria-label*='avançar' i], "
    "button[aria-label*='review' i], "
    "button:has-text('Avançar'), "
    "button:has-text('Continuar'), "
    "button:has-text('Avaliar'), "
    "button:has-text('Revisar'), "
    "button:has-text('Review')"
)
SUBMIT_BUTTON = (
    "button[aria-label*='Submit application' i], "
    "button[aria-label*='enviar candidatura' i], "
    "button:has-text('Enviar candidatura')"
)
RESUME_SELECTOR = "input[type='radio'][name*='resume' i]"
UPLOAD_CV_SELECTOR = "input[type='file'][name*='resume' i]"
UPLOAD_CV_BUTTON = (
    "button:has-text('Carregar currículo'), "
    "button:has-text('Carregar curriculo'), "
    "button:has-text('Upload resume'), "
    "button[aria-label*='currículo' i], "
    "button[aria-label*='resume' i]"
)

MAX_MODAL_PAGES = 20
DEFAULT_MAX_STEPS = 10
# The apply dialog is rendered asynchronously and a page transition may briefly
# leave the DOM without form controls.  Poll a few times before declaring the
# modal not ready or a click ineffective; never click twice while waiting.
DEFAULT_MODAL_WAIT_ATTEMPTS = 15
DEFAULT_MODAL_WAIT_DELAY = 0.3


class ApplyState(str, Enum):
    """Internal state of one application attempt."""

    NEW = "new"
    JOB_OPENED = "job_opened"
    EASY_APPLY_OPENED = "easy_apply_opened"
    FILLING = "filling"
    PREVIEW_READY = "preview_ready"
    SUBMITTING = "submitting"
    SUBMITTED = "submitted"
    NEEDS_HUMAN = "needs_human"
    UNCERTAIN = "uncertain"


# --------------------------------------------------------------------------- #
# browser protocol and form models
# --------------------------------------------------------------------------- #
@runtime_checkable
class ApplyBrowser(Protocol):
    """Minimal browser primitives used by the state machine.

    Implementations may be Playwright, CDP, a fake, etc.  The engine treats all
    methods as potentially failing and never reads credentials from them.
    """

    def goto(self, url: str) -> Any: ...

    def click(self, selector: str) -> Any: ...

    def fill(self, selector: str, value: str) -> Any: ...

    def select_radio(self, selector: str, value: str) -> Any: ...

    def get_modal_text(self) -> str: ...

    def get_inputs(self) -> Sequence[Any]: ...

    def upload_file(self, selector: str, path: str) -> Any: ...

    def current_url(self) -> str: ...


@dataclass(frozen=True)
class FieldOption:
    value: str
    label: str = ""
    selected: bool = False


@dataclass(frozen=True)
class InputField:
    """Normalized form field returned by :meth:`ApplyBrowser.get_inputs`."""

    name: str = ""
    label: str = ""
    type: str = "text"
    required: bool = False
    value: str = ""
    options: tuple[FieldOption, ...] = ()
    selector: str = ""


@dataclass(frozen=True)
class ApplyResult:
    """Secret-free result of :meth:`LinkedInEasyApply.prepare` / ``submit``."""

    status: str
    state: str
    reason: str | None = None
    job_url: str = ""
    modal_step: int | None = None
    modal_pages: int | None = None
    selected_resume: str | None = None
    filled_fields: tuple[str, ...] = ()
    unknown_fields: tuple[str, ...] = ()
    steps: int = 0
    confirmation_required: bool = False
    submitted: bool = False
    # Capability token returned once at preview.  Never include it in logs; it
    # is excluded from repr and from to_dict() unless explicitly requested.
    confirmation_token: str | None = field(default=None, repr=False, compare=False)

    @property
    def ok(self) -> bool:
        return self.status == STATUS_SUBMITTED

    @property
    def success(self) -> bool:
        return self.status == STATUS_SUBMITTED

    @property
    def needs_human(self) -> bool:
        return self.status == STATUS_NEEDS_HUMAN

    def to_dict(self, *, include_confirmation_token: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "status": self.status,
            "state": self.state,
            "reason": self.reason,
            "job_url": self.job_url,
            "modal_step": self.modal_step,
            "modal_pages": self.modal_pages,
            "selected_resume": self.selected_resume,
            "filled_fields": list(self.filled_fields),
            "unknown_fields": list(self.unknown_fields),
            "steps": self.steps,
            "confirmation_required": self.confirmation_required,
            "submitted": self.submitted,
        }
        if include_confirmation_token:
            data["confirmation_token"] = self.confirmation_token
        return data


# --------------------------------------------------------------------------- #
# normalization helpers
# --------------------------------------------------------------------------- #
def _norm(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _as_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in {"1", "true", "yes", "y", "on"}


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (str, int, float)):
        return str(value).strip()
    return ""


def _option_from(raw: Any) -> FieldOption:
    if isinstance(raw, FieldOption):
        return raw
    if isinstance(raw, Mapping):
        value = raw.get("value", raw.get("label", ""))
        label = raw.get("label", raw.get("text", value))
        selected = raw.get("selected", False)
    elif any(hasattr(raw, attr) for attr in ("value", "label", "text", "selected")):
        value = getattr(raw, "value", getattr(raw, "label", ""))
        label = getattr(raw, "label", getattr(raw, "text", value))
        selected = getattr(raw, "selected", False)
    else:
        return FieldOption(value=_text(raw), label=_text(raw))
    return FieldOption(
        value=_text(value),
        label=_text(label) or _text(value),
        selected=_as_bool(selected),
    )


def _coerce_field(raw: Any) -> InputField:
    if isinstance(raw, InputField):
        return raw
    if isinstance(raw, Mapping):
        data = dict(raw)
    else:
        data = {
            "name": getattr(raw, "name", ""),
            "label": getattr(raw, "label", ""),
            "type": getattr(raw, "type", "text"),
            "required": getattr(raw, "required", False),
            "value": getattr(raw, "value", ""),
            "options": getattr(raw, "options", ()),
            "selector": getattr(raw, "selector", ""),
        }
    raw_options = data.get("options", ()) or ()
    if isinstance(raw_options, Mapping):
        raw_options = [
            {"value": key, "label": value}
            for key, value in raw_options.items()
        ]
    options = tuple(_option_from(item) for item in raw_options)
    return InputField(
        name=_text(data.get("name", data.get("key", ""))),
        label=_text(data.get("label", data.get("text", ""))),
        type=_norm(data.get("type", "text")).replace(" ", "") or "text",
        required=_as_bool(data.get("required", False)),
        value=_text(data.get("value", "")),
        options=options,
        selector=_text(data.get("selector", "")),
    )


def _field_selector(form_field: InputField) -> str:
    if form_field.selector:
        return form_field.selector
    name = (form_field.name or form_field.label).replace("\\", "\\\\").replace("'", "\\'")
    return f"[name='{name}']" if name else RESUME_SELECTOR


def _safe_field_name(form_field: InputField) -> str:
    # React/ATS inputs often have opaque names (``_r_2p_``) while the real
    # question lives in the accessible label/aria-label.  Prefer the label so
    # the operator sees an actionable question instead of an internal id.
    raw = form_field.label or form_field.name or "required_field"
    cleaned = re.sub(r"[^A-Za-z0-9 _-]+", " ", raw).strip()
    return (cleaned[:120] or "required_field")


def _sanitize_url(url: object) -> str:
    text = _text(url)
    if not text:
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    if not parts.scheme or not parts.hostname:
        return ""
    host = parts.hostname
    if parts.port:
        host = f"{host}:{parts.port}"
    # Drop query/fragment (may contain tracking or tokens) and userinfo.
    return f"{parts.scheme}://{host}{parts.path or ''}"


def _norm_resume(value: object) -> str:
    base = os.path.basename(_text(value))
    stem, _ = os.path.splitext(base)
    return _norm(stem or base)


# --------------------------------------------------------------------------- #
# text detection
# --------------------------------------------------------------------------- #
_CAPTCHA_MARKERS = (
    "captcha",
    "recaptcha",
    "hcaptcha",
    "not a robot",
    "prove you are human",
    "prove you re human",
    "verify you are human",
    "verify you re human",
    "human verification",
)
_CHECKPOINT_MARKERS = (
    "checkpoint",
    "security check",
    "security verification",
    "verify your identity",
    "confirm your identity",
    "unusual activity",
    "authwall",
)
_LOGIN_MARKERS = (
    "/login",
    "/uas/login",
    "sign in",
    "signin",
    "log in",
    "login",
    "session expired",
)
# A normal logged-in LinkedIn job page contains footer "Sign in"/"Login" text.
# Only these strong signals justify classifying the whole page as an auth wall.
_LOGIN_URL_MARKERS = ("/login", "/uas/login", "authwall")
_LOGIN_TEXT_MARKERS = (
    "session expired",
    "sign in to continue",
    "sign in to view",
    "log in to continue",
    "faça login",
    "faca login",
    "entre para continuar",
)

_MODAL_MARKERS = (
    "step",
    " of ",
    "page",
    "application",
    "resume",
    "curriculum",
    "contact info",
    "additional question",
    "review",
    "next",
    "continue",
    "submit",
    "choose",
    # Portuguese Easy Apply UI.  Keep both accented and unaccented variants:
    # the dialog text carries accents but a fallback/body snapshot may not.
    "página",
    "páginas",
    "pagina",
    "paginas",
    "etapa",
    "passo",
    "candidatura",
    "currículo",
    "curriculo",
    "informações de contato",
    "informacoes de contato",
    "avançar",
    "avancar",
    "continuar",
    "revisar",
    "enviar",
)
_PREVIEW_MARKERS = (
    "review your application",
    "review application",
    "review and submit",
    "review your info",
    "your application is ready",
    "preview your application",
    "preview",
    "submit application",
    # Portuguese review page ("Revise sua candidatura" + "Enviar candidatura").
    "revise sua candidatura",
    "revise a candidatura",
    "revisar sua candidatura",
    "revisar candidatura",
    "sua candidatura está pronta",
    "sua candidatura esta pronta",
    "pré-visualização",
    "pre visualizacao",
    "enviar candidatura",
)
_SUCCESS_MARKERS = (
    "application sent",
    "application was sent",
    "application submitted",
    "application has been submitted",
    "successfully applied",
    "successfully submitted",
    "thanks for applying",
    "thank you for applying",
    "application received",
    "you applied",
    "applied on",
    "candidatura enviada",
    "candidatura realizada",
    "voce se candidatou",
    "você se candidatou",
    "ja se candidatou",
    "já se candidatou",
)
_FAILURE_MARKERS = (
    "something went wrong",
    "could not submit",
    "couldn t submit",
    "unable to submit",
    "failed to submit",
    "please try again",
    "an error occurred",
    "error submitting",
)


def _contains_any(haystack: str, needles: Sequence[str]) -> bool:
    return any(needle in haystack for needle in needles)


def _blocker_reason(text: str, url: str) -> str | None:
    haystack = f"{url}\n{text}".lower()
    if _contains_any(haystack, _CAPTCHA_MARKERS):
        return REASON_CAPTCHA
    # A logged-in job page may contain footer "Sign in"/"Login"; only a
    # login URL or a direct "session expired/sign in to continue" message is
    # an auth wall.  This prevents false needs_human/login on real jobs.
    if _contains_any(url.lower(), _LOGIN_URL_MARKERS) or _contains_any(
        text.lower(), _LOGIN_TEXT_MARKERS
    ):
        return REASON_LOGIN
    if _contains_any(haystack, _CHECKPOINT_MARKERS):
        return REASON_CHECKPOINT
    return None


def _modal_ready(text: str, fields: Sequence[InputField]) -> bool:
    if fields:
        return True
    low = (text or "").strip().lower()
    if not low:
        return False
    if _contains_any(low, ("loading", "please wait", "one moment")) and len(low) < 80:
        return False
    return _contains_any(low, _MODAL_MARKERS)


def _is_preview(text: str) -> bool:
    return _contains_any((text or "").lower(), _PREVIEW_MARKERS)


def _is_success(text: str, url: str) -> bool:
    return _contains_any(f"{text}\n{url}".lower(), _SUCCESS_MARKERS)


def _is_failure(text: str) -> bool:
    return _contains_any((text or "").lower(), _FAILURE_MARKERS)


_REQUIRED_ERROR_MARKERS = (
    "este campo e obrigatorio",
    "this field is required",
    "this is a required field",
    "required field",
    "campo obrigatorio",
)


def _required_questions_from_text(text: str) -> tuple[str, ...]:
    """Recover question labels from LinkedIn's inline validation errors.

    When a custom required control is missed, the modal stays on the same step
    and appends "Este campo é obrigatório"/"This field is required" after the
    option row.  Walk back to the nearest question line (LinkedIn marks it with
    a trailing ``*``) so the operator can answer instead of getting an opaque
    ``ambiguous_state``.  This only extracts labels; it never fills anything.
    """

    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    found: list[str] = []
    for index, line in enumerate(lines):
        if not _contains_any(_norm(line), _REQUIRED_ERROR_MARKERS):
            continue
        candidate = ""
        for back in range(index - 1, max(-1, index - 12), -1):
            raw = lines[back].strip()
            if raw.endswith("*"):
                candidate = raw.rstrip("* ").strip()
                break
        if not candidate:
            for back in range(index - 1, max(-1, index - 12), -1):
                raw = lines[back].strip()
                if raw.endswith("?"):
                    candidate = raw
                    break
        candidate = re.sub(r"\s+", " ", candidate).strip()
        if candidate and candidate not in found:
            found.append(candidate)
    return tuple(found)


_STEP_LABEL_RE = re.compile(
    r"(?:step|page|p[aá]gina|p[aá]ginas|etapa|passo)"
    r"\s*[:#-]?\s*(\d{1,2})\s*(?:of|de|/)\s*(\d{1,2})(?!\d)",
    re.I,
)
_STEP_TRAILING_LABEL_RE = re.compile(
    r"\b(\d{1,2})\s*(?:of|de|/)\s*(\d{1,2})\s*"
    r"(?:p[aá]ginas?|paginas?|steps?|pages?|etapas?|passos?)\b",
    re.I,
)
_STEP_FRACTION_RE = re.compile(r"\b(\d{1,2})\s*/\s*(\d{1,2})(?!\d)")
_BARE_STEP_RE = re.compile(r"\b(\d{1,2})\s+(?:of|de)\s+(\d{1,2})(?!\d)", re.I)

_LABELED_STEP_RES = (_STEP_LABEL_RE, _STEP_TRAILING_LABEL_RE)
_FALLBACK_STEP_RES = (_STEP_FRACTION_RE, _BARE_STEP_RE)


def _find_step_match(text: str) -> re.Match[str] | None:
    """Prefer a labeled modal position over a bare ``1 de 4`` in body text.

    Both label orderings are considered and the earliest labeled match wins
    (``Página 1 de 4`` vs ``1 de 4 páginas``).  Only when no label exists do we
    fall back to fractions and bare ``N de M`` text, and the same sanity guards
    still apply to whatever is found.
    """

    labeled: list[tuple[int, re.Match[str]]] = []
    for regex in _LABELED_STEP_RES:
        match = regex.search(text)
        if match is not None:
            labeled.append((match.start(), match))
    if labeled:
        return min(labeled, key=lambda item: item[0])[1]
    for regex in _FALLBACK_STEP_RES:
        match = regex.search(text)
        if match is not None:
            return match
    return None


def parse_modal_step(text: str) -> tuple[int | None, int | None]:
    """Return ``(current, total)`` from a modal page label or ``(None, None)``.

    Accepts English and Portuguese labels such as ``Step 1 of 4``,
    ``Page 1/4``, ``1 de 4 páginas``, ``Página 1 de 4``, ``etapa 1 de 4``,
    ``passo 1 de 4`` and ``1/4``.  Invalid values (total below current, zero,
    or beyond :data:`MAX_MODAL_PAGES`) raise ``ValueError`` so the caller can
    fail closed as an ambiguous state instead of navigating blindly.
    """

    match = _find_step_match(text or "")
    if not match:
        return None, None
    current, total = int(match.group(1)), int(match.group(2))
    if not (1 <= current <= total <= MAX_MODAL_PAGES):
        raise ValueError("invalid modal step")
    return current, total


# --------------------------------------------------------------------------- #
# safe profile fields
# --------------------------------------------------------------------------- #
# canonical key -> accepted profile/field aliases.  Only these fields are ever
# auto-filled.  Legal/compensation/sensitive questions are intentionally absent.
_SAFE_ALIASES: dict[str, tuple[str, ...]] = {
    "first_name": ("first name", "firstname", "given name", "nome"),
    "last_name": ("last name", "lastname", "surname", "family name", "sobrenome"),
    "full_name": ("full name", "fullname", "name", "nome completo"),
    "email": ("email", "e mail", "email address", "emailaddress", "correio eletronico"),
    "phone": (
        "phone",
        "phone number",
        "phonenumber",
        "mobile",
        "mobile phone",
        "telephone",
        "telefone",
        "celular",
    ),
    "city": ("city", "cidade", "town"),
    "state": ("state", "province", "estado"),
    "country": ("country", "pais"),
    "postal_code": ("postal code", "postalcode", "zip", "zip code", "cep"),
    "address": ("address", "street address", "endereco"),
    "location": ("location", "current location", "localizacao"),
    "linkedin": ("linkedin", "linkedin profile", "linkedin url", "linkedinurl"),
    "website": ("website", "portfolio", "personal website", "site"),
    "github": ("github", "github url", "githuburl"),
    "headline": ("headline", "professional headline", "titulo"),
    "authorized_to_work": (
        "are you legally authorized to work in the country where you presently reside",
        "legally authorized to work",
        "authorized to work",
        "work authorization",
        "autorizado a trabalhar",
    ),
    "phone_type": ("phone type", "type"),
    "years_python": ("years of python", "years with python", "anos de python"),
    "years_experience": (
        "years of experience",
        "years of professional experience",
        "anos de experiencia",
    ),
    "english_level": ("english level", "english proficiency", "nivel de ingles"),
    "degree": ("degree", "college degree", "formacao", "formação"),
    "notice_period": ("notice period", "notice", "aviso previo", "aviso prévio"),
}

_ALIAS_TO_KEY: dict[str, str] = {}
for _key, _aliases in _SAFE_ALIASES.items():
    _ALIAS_TO_KEY[_norm(_key)] = _key
    for _alias in _aliases:
        _ALIAS_TO_KEY[_norm(_alias)] = _key

_TEXT_TYPES = frozenset({"text", "email", "tel", "phone", "url", "number", "textarea", "search"})
_SKIP_TYPES = frozenset({"hidden", "submit", "button", "reset", "image"})
_SELECT_TYPES = frozenset({"radio", "select", "selectone", "dropdown"})


def _field_key(form_field: InputField) -> str | None:
    for candidate in (form_field.name, form_field.label):
        key = _ALIAS_TO_KEY.get(_norm(candidate))
        if key:
            return key
    # ATS fields often prepend words ("Primary Phone Number", "Zip/Postal
    # Code", "LinkedIn public profile URL").  Match the longest alias as a
    # whole phrase after exact matches, while ignoring very short generic
    # words such as "name" and "type".
    haystack = _norm(f"{form_field.name} {form_field.label}")
    if not haystack:
        return None
    for alias, key in sorted(
        _ALIAS_TO_KEY.items(), key=lambda item: len(item[0]), reverse=True
    ):
        if len(alias) < 5:
            continue
        if re.search(rf"\b{re.escape(alias)}\b", haystack):
            return key
    return None


def _field_value(form_field: InputField) -> str | None:
    if form_field.value.strip():
        return form_field.value.strip()
    return None


def _field_has_value(form_field: InputField) -> bool:
    if _field_value(form_field) is not None:
        return True
    return any(option.selected for option in form_field.options)


def _is_resume_field(form_field: InputField) -> bool:
    haystack = _norm(f"{form_field.name} {form_field.label}")
    return bool(re.search(r"\b(cv|resume|curriculum|curriculo)\b", haystack))


def _normalize_profile(profile: Mapping[str, Any]) -> dict[str, str]:
    if not isinstance(profile, Mapping):
        raise TypeError("profile must be a mapping")
    normalized: dict[str, str] = {}
    for raw_key, raw_value in profile.items():
        key = _norm(raw_key)
        if not key:
            continue
        value = _text(raw_value)
        if value:
            normalized[key] = value
    return normalized


def _profile_value(profile: Mapping[str, str], canonical: str | None) -> str | None:
    if not canonical:
        return None
    candidates = (canonical, *_SAFE_ALIASES.get(canonical, ()))
    for candidate in candidates:
        value = profile.get(_norm(candidate))
        if value:
            return value
    return None


def _normalize_answers(answers: Mapping[str, Any] | None) -> dict[str, str]:
    """Normalize explicit operator answers; no PII invention.

    Unlike field labels, answer keys keep underscores (``years_python``).
    """

    if answers is None:
        return {}
    if not isinstance(answers, Mapping):
        raise TypeError("answers must be a mapping")
    normalized: dict[str, str] = {}
    for raw_key, raw_value in answers.items():
        key = re.sub(
            r"[^a-z0-9_]+", "_", str(raw_key or "").strip().lower()
        ).strip("_")
        value = _text(raw_value)
        if key and value:
            normalized[key] = value
    return normalized


def _match_answer(form_field: InputField, answers: Mapping[str, str]) -> str | None:
    """Match an explicit answer to a field label/name, then to known semantics."""

    if not answers:
        return None
    candidates = (
        _norm(form_field.name),
        _norm(form_field.label),
        _norm(_field_key(form_field) or ""),
    )
    for candidate in candidates:
        if not candidate:
            continue
        answer_key = re.sub(r"\s+", "_", candidate).strip("_")
        if answer_key in answers:
            return answers[answer_key]
        if candidate in answers:
            return answers[candidate]
    label = _norm(form_field.label or form_field.name)
    # Labels inside a normalized answer key also match (e.g. exact question).
    # Answer keys keep underscores; field labels use spaces, so compare both.
    for key, value in answers.items():
        key_space = key.replace("_", " ")
        if key and (key in label or key_space in label):
            return value
    if answers.get("notice_period") and any(
        marker in label for marker in ("notice", "aviso previo", "aviso")
    ):
        return answers["notice_period"]
    salary_label = any(
        marker in label
        for marker in (
            "salary",
            "salario",
            "compensation",
            "expectation",
            "expectativa",
            "pretensao",
        )
    )
    if salary_label:
        # Contract-specific ranges are authoritative over the generic value.
        if answers.get("salary_clt") and re.search(r"\bclt\b", label):
            return answers["salary_clt"]
        if answers.get("salary_pj") and (
            re.search(r"\bpj\b", label) or "pessoa juridica" in label
        ):
            return answers["salary_pj"]
        if answers.get("salary_usd") and re.search(
            r"\b(usd|dollar|dolar)\b", label
        ):
            return answers["salary_usd"]
        if answers.get("salary_expectation"):
            return answers["salary_expectation"]
    # Explicit years-of-experience facts answer the matching schema question.
    if answers.get("years_python") and "python" in label:
        return answers["years_python"]
    if answers.get("years_development") and any(
        marker in label for marker in ("software", "development", "desenvolvimento")
    ):
        return answers["years_development"]
    if answers.get("years_experience") and any(
        marker in label for marker in ("experience", "experiencia", "experiencia profissional")
    ):
        return answers["years_experience"]
    return None


_YES_ANSWERS = frozenset({"yes", "y", "sim", "s", "true", "1"})
_NO_ANSWERS = frozenset({"no", "n", "nao", "false", "0"})


def _select_option(form_field: InputField, wanted: str) -> FieldOption | None:
    wanted_norm = _norm(wanted)
    for option in form_field.options:
        candidates = {_norm(option.value), _norm(option.label)}
        if wanted_norm in candidates:
            return option
        if wanted_norm in _YES_ANSWERS and candidates & _YES_ANSWERS:
            return option
        if wanted_norm in _NO_ANSWERS and candidates & _NO_ANSWERS:
            return option
    return None


# --------------------------------------------------------------------------- #
# internal page snapshot
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class _Page:
    text: str
    url: str
    fields: tuple[InputField, ...]
    step: int | None
    total: int | None
    preview: bool
    signature: tuple[Any, ...]


def _signature(text: str, fields: Sequence[InputField]) -> tuple[Any, ...]:
    field_sig = tuple(
        (
            item.name,
            item.label,
            item.type,
            item.value,
            tuple((option.value, option.selected) for option in item.options),
        )
        for item in fields
    )
    return (re.sub(r"\s+", " ", (text or "").strip().lower()), field_sig)


# --------------------------------------------------------------------------- #
# engine
# --------------------------------------------------------------------------- #
class LinkedInEasyApply:
    """Two-phase LinkedIn Easy Apply state machine.

    The instance represents one application attempt at a time.  Calling
    :meth:`prepare` again resets any previous pending token.
    """

    def __init__(
        self,
        browser: ApplyBrowser,
        *,
        cv_filename: str | None = None,
        cv_path: str | None = None,
        max_steps: int = DEFAULT_MAX_STEPS,
        modal_wait_attempts: int = DEFAULT_MODAL_WAIT_ATTEMPTS,
        modal_wait_delay: float = DEFAULT_MODAL_WAIT_DELAY,
    ) -> None:
        self.browser = browser
        self.cv_filename = _text(cv_filename) or None
        self.cv_path = _text(cv_path) or None
        self.max_steps = max(1, int(max_steps))
        self.modal_wait_attempts = max(1, int(modal_wait_attempts))
        self.modal_wait_delay = max(0.0, float(modal_wait_delay))
        self._state = ApplyState.NEW
        self._pending_token_digest: str | None = None
        self._last_submit_reason: str | None = None
        self._job_url = ""
        self._selected_resume: str | None = None
        self._filled: list[str] = []
        self._modal_step: int | None = None
        self._modal_pages: int | None = None
        self._steps = 0
        self._unknown_fields: tuple[str, ...] = ()
        self._answers: dict[str, str] = {}

    # -- public state ------------------------------------------------------ #
    @property
    def state(self) -> ApplyState:
        return self._state

    # -- phase 1: prepare -------------------------------------------------- #
    def prepare(
        self,
        job_url: str,
        profile: Mapping[str, Any],
        answers: Mapping[str, Any] | None = None,
    ) -> ApplyResult:
        """Open the job and stop at the preview page.

        Returns ``status == "preview_ready"`` with a one-time
        ``confirmation_token`` on success.  Any blocker returns
        ``status == "needs_human"`` without submitting.

        ``answers`` are explicit operator-provided values for required fields
        (for example years of experience); only known/label-matched fields are
        filled.  Unknown required fields still fail closed; nothing is guessed.
        """

        self._reset()
        if not _text(job_url):
            return self._hard_stop(REASON_AMBIGUOUS)
        profile_norm = _normalize_profile(profile)
        self._answers = _normalize_answers(answers)
        self._job_url = _sanitize_url(job_url)

        try:
            self.browser.goto(job_url)
        except Exception:  # noqa: BLE001 - never leak provider error text
            return self._hard_stop(REASON_AMBIGUOUS)
        self._state = ApplyState.JOB_OPENED

        # Inspect the landing page before clicking anything.
        try:
            landing_url = str(self.browser.current_url() or "")
            landing_text = str(self.browser.get_modal_text() or "")
        except Exception:  # noqa: BLE001
            return self._hard_stop(REASON_AMBIGUOUS)
        blocker = _blocker_reason(landing_text, landing_url)
        if blocker:
            return self._hard_stop(blocker)

        try:
            clicked = self.browser.click(EASY_APPLY_BUTTON)
        except Exception as exc:  # noqa: BLE001
            return self._hard_stop(self._classify_click_failure(exc))
        if clicked is False:
            return self._hard_stop(REASON_NO_EASY_APPLY)
        self._state = ApplyState.EASY_APPLY_OPENED

        page, reason = self._read_page()
        if page is None:
            return self._hard_stop(reason or REASON_AMBIGUOUS)
        self._state = ApplyState.FILLING

        last_total: int | None = None
        last_step: int | None = None
        while True:
            if page.preview:
                return self._preview(page)

            required_questions = _required_questions_from_text(page.text)
            if required_questions:
                self._unknown_fields = tuple(
                    _safe_field_name(InputField(label=question))
                    for question in required_questions
                )
                return self._hard_stop(REASON_UNKNOWN_QUESTION)

            if page.total is not None:
                if last_total is None:
                    last_total = page.total
                elif page.total != last_total:
                    return self._hard_stop(REASON_AMBIGUOUS)
            if page.step is not None:
                if last_step is not None and page.step <= last_step:
                    return self._hard_stop(REASON_AMBIGUOUS)
                last_step = page.step

            if self._is_resume_page(page):
                ok, selected, reason = self._select_resume(page.fields)
                if not ok:
                    return self._hard_stop(reason)
                self._selected_resume = selected

            unknown, filled = self._fill_fields(page.fields, profile_norm)
            if unknown:
                self._unknown_fields = unknown
                return self._hard_stop(REASON_UNKNOWN_QUESTION)
            for key in filled:
                if key not in self._filled:
                    self._filled.append(key)

            if self._steps >= self.max_steps:
                return self._hard_stop(REASON_AMBIGUOUS)

            before = page.signature
            try:
                advanced = self.browser.click(NEXT_BUTTON)
            except Exception:  # noqa: BLE001
                return self._hard_stop(REASON_NAVIGATION_FAILED)
            if advanced is False:
                return self._hard_stop(REASON_NAVIGATION_FAILED)
            self._steps += 1

            next_page, reason = self._read_advanced_page(before)
            if next_page is None:
                return self._hard_stop(reason or REASON_AMBIGUOUS)
            if next_page.preview:
                return self._preview(next_page)
            if next_page.signature == before:
                return self._hard_stop(REASON_AMBIGUOUS)
            page = next_page

    # -- phase 2: submit --------------------------------------------------- #
    def submit(self, confirmation_token: str | None = None) -> ApplyResult:
        """Consume the one-time token and submit exactly once.

        The token is consumed *before* the click, so a failure or a repeated
        call can never submit twice.  An uncertain submit latches the engine in
        ``uncertain``; later calls return the same outcome without clicking.
        """

        if self._state is ApplyState.SUBMITTED:
            return self._result(
                STATUS_SUBMITTED,
                reason="already_submitted",
                submitted=True,
            )
        if self._state is ApplyState.UNCERTAIN:
            return self._uncertain(self._last_submit_reason or REASON_SUBMIT_OUTCOME_UNKNOWN)
        if self._state is not ApplyState.PREVIEW_READY or not self._pending_token_digest:
            return self._result(STATUS_NEEDS_HUMAN, reason=REASON_NO_PENDING)
        if not _text(confirmation_token):
            # Do not consume the token on a missing confirmation.
            return self._result(STATUS_NEEDS_HUMAN, reason=REASON_CONFIRMATION_REQUIRED)

        digest = hashlib.sha256(_text(confirmation_token).encode("utf-8")).hexdigest()
        if not hmac.compare_digest(digest, self._pending_token_digest):
            return self._result(STATUS_NEEDS_HUMAN, reason=REASON_INVALID_CONFIRMATION)

        # One-time: consume before the side effect.  Never retry afterwards.
        self._pending_token_digest = None
        self._state = ApplyState.SUBMITTING
        try:
            clicked = self.browser.click(SUBMIT_BUTTON)
        except Exception:  # noqa: BLE001
            return self._uncertain(REASON_SUBMIT_OUTCOME_UNKNOWN)
        if clicked is False:
            return self._uncertain(REASON_SUBMIT_OUTCOME_UNKNOWN)

        text_ok = True
        text = ""
        try:
            url = str(self.browser.current_url() or "")
        except Exception:  # noqa: BLE001
            url = ""
        # The confirmation panel can render a moment after the click; poll a
        # few times before declaring the outcome unknown.
        for attempt in range(3):
            try:
                text = str(self.browser.get_modal_text() or "")
                text_ok = True
            except Exception:  # noqa: BLE001
                text = ""
                text_ok = False
            if _is_success(text, url) or _is_failure(text):
                break
            if attempt < 2:
                time.sleep(0.5)

        if _is_success(text, url):
            self._state = ApplyState.SUBMITTED
            return self._result(STATUS_SUBMITTED, submitted=True)
        if not text_ok:
            return self._uncertain(REASON_SUBMIT_OUTCOME_UNKNOWN)
        if _is_failure(text):
            return self._uncertain(REASON_SUBMIT_FAILED)
        return self._uncertain(REASON_SUBMIT_UNVERIFIED)

    # Convenience alias used by approval flows.
    def confirm(self, confirmation_token: str | None = None) -> ApplyResult:
        return self.submit(confirmation_token)

    # -- page reading ------------------------------------------------------ #
    def _read_page(self) -> tuple[_Page | None, str | None]:
        """Read the modal, waiting briefly while it renders.

        The dialog/step label can appear a moment after the click.  Polling
        here prevents a transient empty DOM from turning into
        ``ambiguous_state``; a genuinely missing modal still fails closed with
        ``modal_not_ready``.
        """

        reason: str | None = REASON_MODAL_NOT_READY
        for attempt in range(self.modal_wait_attempts):
            page, reason = self._read_page_once()
            if page is not None:
                return page, None
            if reason != REASON_MODAL_NOT_READY:
                return None, reason
            if attempt + 1 < self.modal_wait_attempts and self.modal_wait_delay:
                time.sleep(self.modal_wait_delay)
        return None, reason

    def _read_advanced_page(self, before: tuple[Any, ...]) -> tuple[_Page | None, str | None]:
        """Read after a Next click, tolerating a short transition.

        The click is performed exactly once by the caller.  This helper only
        re-reads the DOM until the page signature changes or a preview shows
        up.  If nothing changes it returns the last page so the caller can fail
        closed with ``ambiguous_state``.
        """

        last_page: _Page | None = None
        last_reason: str | None = REASON_AMBIGUOUS
        for attempt in range(self.modal_wait_attempts):
            page, reason = self._read_page_once()
            if page is not None:
                last_page = page
                if page.preview or page.signature != before:
                    return page, None
            else:
                last_reason = reason
                if reason != REASON_MODAL_NOT_READY:
                    return None, reason
            if attempt + 1 < self.modal_wait_attempts and self.modal_wait_delay:
                time.sleep(self.modal_wait_delay)
        if last_page is not None:
            return last_page, None
        return None, last_reason

    def _read_page_once(self) -> tuple[_Page | None, str | None]:
        try:
            url = str(self.browser.current_url() or "")
        except Exception:  # noqa: BLE001
            return None, REASON_AMBIGUOUS
        try:
            text = str(self.browser.get_modal_text() or "")
        except Exception:  # noqa: BLE001
            return None, REASON_AMBIGUOUS

        blocker = _blocker_reason(text, url)
        if blocker:
            return None, blocker

        try:
            raw_fields = self.browser.get_inputs() or ()
        except Exception:  # noqa: BLE001
            return None, REASON_AMBIGUOUS
        fields = tuple(_coerce_field(item) for item in raw_fields)
        if not _modal_ready(text, fields):
            return None, REASON_MODAL_NOT_READY

        try:
            step, total = parse_modal_step(text)
        except ValueError:
            return None, REASON_AMBIGUOUS

        self._modal_step = step
        self._modal_pages = total
        return (
            _Page(
                text=text,
                url=url,
                fields=fields,
                step=step,
                total=total,
                preview=_is_preview(text),
                signature=_signature(text, fields),
            ),
            None,
        )

    def _is_resume_page(self, page: _Page) -> bool:
        if _contains_any(
            page.text.lower(),
            ("resume", "curriculum", "currículo", "curriculo", " cv "),
        ):
            return True
        return any(_is_resume_field(item) for item in page.fields)

    def _select_resume(
        self, fields: Sequence[InputField]
    ) -> tuple[bool, str | None, str | None]:
        preferred = self.cv_filename or (os.path.basename(self.cv_path) if self.cv_path else None)
        if not preferred:
            return False, None, REASON_MISSING_CV
        preferred_norm = _norm_resume(preferred)
        if not preferred_norm:
            return False, None, REASON_MISSING_CV

        # Prefer an existing resume whose filename matches exactly (after
        # removing directories and the extension).
        for form_field in fields:
            if not _is_resume_field(form_field):
                continue
            for option in form_field.options:
                if _norm_resume(option.value) == preferred_norm or _norm_resume(option.label) == preferred_norm:
                    # LinkedIn may already have the exact preferred CV
                    # selected.  Accepting it is safe and avoids a click on a
                    # radio group that can reject a re-selection.
                    if option.selected:
                        return True, os.path.basename(preferred), None
                    try:
                        selected = self.browser.select_radio(
                            _field_selector(form_field),
                            option.value or option.label,
                        )
                    except Exception:  # noqa: BLE001
                        return False, None, REASON_MISSING_CV
                    if selected is False:
                        return False, None, REASON_MISSING_CV
                    return True, os.path.basename(preferred), None

        # If an existing saved resume matches the preferred filename, the
        # loop above already selected it.  Otherwise upload the explicit CV
        # (the real LinkedIn modal may hide the file input behind a
        # "Carregar currículo" button/file-chooser).
        if self.cv_path:
            uploader = getattr(self.browser, "upload_resume", None)
            if callable(uploader):
                try:
                    uploaded = uploader(self.cv_path)
                except Exception:  # noqa: BLE001
                    return False, None, REASON_MISSING_CV
                if uploaded is False:
                    return False, None, REASON_MISSING_CV
                if uploaded is True:
                    return True, os.path.basename(self.cv_path), None

        # Fallback for adapters that expose a plain resume file input.
        if self.cv_path:
            for form_field in fields:
                if form_field.type == "file" and _is_resume_field(form_field):
                    try:
                        uploaded = self.browser.upload_file(
                            _field_selector(form_field),
                            self.cv_path,
                        )
                    except Exception:  # noqa: BLE001
                        return False, None, REASON_MISSING_CV
                    if uploaded is False:
                        return False, None, REASON_MISSING_CV
                    return True, os.path.basename(self.cv_path), None

        return False, None, REASON_MISSING_CV

    def _fill_fields(
        self,
        fields: Sequence[InputField],
        profile: Mapping[str, str],
    ) -> tuple[tuple[str, ...], list[str]]:
        unknown: list[str] = []
        filled: list[str] = []

        for form_field in fields:
            if _is_resume_field(form_field):
                # Handled by _select_resume; never ask for it again.
                continue
            if form_field.type in _SKIP_TYPES:
                continue
            if _field_has_value(form_field):
                continue

            key = _field_key(form_field)
            value = _profile_value(profile, key)
            if value is None:
                value = _match_answer(form_field, self._answers)
            if value is not None:
                if form_field.type in _SELECT_TYPES:
                    option = _select_option(form_field, value)
                    if option is not None:
                        try:
                            selected = self.browser.select_radio(
                                _field_selector(form_field),
                                option.value or option.label,
                            )
                        except Exception:  # noqa: BLE001
                            return (_safe_field_name(form_field),), filled
                        if selected is False:
                            return (_safe_field_name(form_field),), filled
                        filled.append(key or _safe_field_name(form_field))
                        continue
                elif form_field.type in _TEXT_TYPES:
                    try:
                        wrote = self.browser.fill(_field_selector(form_field), value)
                    except Exception:  # noqa: BLE001
                        return (_safe_field_name(form_field),), filled
                    if wrote is False:
                        return (_safe_field_name(form_field),), filled
                    filled.append(key or _safe_field_name(form_field))
                    continue

            if form_field.required:
                unknown.append(_safe_field_name(form_field))

        return tuple(unknown), filled

    # -- result builders --------------------------------------------------- #
    def _base_kwargs(self) -> dict[str, Any]:
        return {
            "job_url": self._job_url,
            "modal_step": self._modal_step,
            "modal_pages": self._modal_pages,
            "selected_resume": self._selected_resume,
            "filled_fields": tuple(self._filled),
            "unknown_fields": self._unknown_fields,
            "steps": self._steps,
        }

    def _result(
        self,
        status: str,
        *,
        reason: str | None = None,
        confirmation_required: bool = False,
        confirmation_token: str | None = None,
        submitted: bool = False,
    ) -> ApplyResult:
        kwargs = self._base_kwargs()
        return ApplyResult(
            status=status,
            state=self._state.value,
            reason=reason,
            confirmation_required=confirmation_required,
            confirmation_token=confirmation_token,
            submitted=submitted,
            **kwargs,
        )

    def _preview(self, page: _Page) -> ApplyResult:
        self._modal_step = page.step
        self._modal_pages = page.total
        token = secrets.token_urlsafe(32)
        self._pending_token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        self._state = ApplyState.PREVIEW_READY
        return self._result(
            STATUS_PREVIEW_READY,
            confirmation_required=True,
            confirmation_token=token,
        )

    def _hard_stop(self, reason: str) -> ApplyResult:
        self._state = ApplyState.NEEDS_HUMAN
        self._pending_token_digest = None
        return self._result(STATUS_NEEDS_HUMAN, reason=reason)

    def _uncertain(self, reason: str) -> ApplyResult:
        self._state = ApplyState.UNCERTAIN
        self._pending_token_digest = None
        self._last_submit_reason = reason
        return self._result(STATUS_UNCERTAIN, reason=reason)

    def _classify_click_failure(self, exc: Exception) -> str:
        message = str(exc).lower()
        if _contains_any(message, _CAPTCHA_MARKERS):
            return REASON_CAPTCHA
        if _contains_any(message, _LOGIN_MARKERS):
            return REASON_LOGIN
        if _contains_any(message, _CHECKPOINT_MARKERS):
            return REASON_CHECKPOINT
        if _contains_any(
            message,
            ("not found", "no such", "no element", "unable to locate", "timeout"),
        ):
            return REASON_NO_EASY_APPLY
        return REASON_AMBIGUOUS

    def _reset(self) -> None:
        self._state = ApplyState.NEW
        self._pending_token_digest = None
        self._last_submit_reason = None
        self._job_url = ""
        self._selected_resume = None
        self._filled = []
        self._modal_step = None
        self._modal_pages = None
        self._steps = 0
        self._unknown_fields = ()
        self._answers = {}


# Short alias for callers that prefer a concise name.
EasyApply = LinkedInEasyApply
