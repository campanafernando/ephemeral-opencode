"""Multi-channel job application preparation and submission.

This module deliberately has **no** framework, network, Celery, FastAPI or
browser-driver dependency.  A browser object is injected and treated as an
untrusted, potentially failing adapter.  Tests use an in-memory fake.

The flow is split in two phases so that a real application can never be sent
without an explicit, one-time confirmation:

``prepare(job, profile, cv_ref)``
    Open the posting, detect the ATS/channel, fill only known profile fields,
    optionally upload the CV, and stop **before** clicking submit.  Returns an
    :class:`ApplicationPreview` with a one-time ``confirmation_token`` when the
    form is ready.

``submit(confirmation_token)``
    Consume the token exactly once, click the submit control and verify a
    success marker.  Invalid/missing tokens never click.  An unverifiable
    result latches the channel as ``uncertain`` and is never retried.

Fail-closed states return ``status == "needs_human"`` with a stable reason and
an optional safe field label.  Captcha/login/2FA/checkpoint pages are never
bypassed.  Profile values, CV bytes/paths, confirmation tokens and browser
exception text are never included in public dictionaries or evidence.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import time
import unicodedata
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import urlsplit

__all__ = [
    # channels
    "CHANNEL_LINKEDIN_EASY_APPLY",
    "CHANNEL_EXTERNAL_ATS",
    "CHANNEL_GUPY",
    "CHANNEL_EMAIL",
    "ATS_DOMAINS",
    "derive_channel",
    # status / reasons
    "STATUS_PREVIEW_READY",
    "STATUS_SUBMITTED",
    "STATUS_NEEDS_HUMAN",
    "STATUS_UNCERTAIN",
    "REASON_FEATURE_DISABLED",
    "REASON_NO_CHANNEL",
    "REASON_LOGIN",
    "REASON_CAPTCHA",
    "REASON_TWO_FACTOR",
    "REASON_CHECKPOINT",
    "REASON_UNKNOWN_QUESTION",
    "REASON_MISSING_PROFILE_VALUE",
    "REASON_UNSUPPORTED_FIELD",
    "REASON_FIELD_FILL_FAILED",
    "REASON_MISSING_CV",
    "REASON_UPLOAD_FAILED",
    "REASON_CONFIRMATION_REQUIRED",
    "REASON_INVALID_CONFIRMATION",
    "REASON_NO_PENDING",
    "REASON_NAVIGATION_FAILED",
    "REASON_AMBIGUOUS",
    "REASON_SUBMIT_OUTCOME_UNKNOWN",
    "REASON_SUBMIT_UNVERIFIED",
    "REASON_SUBMIT_FAILED",
    # feature flag
    "FEATURE_FLAG_ENV",
    "channels_enabled",
    # models
    "JobPosting",
    "coerce_job",
    "FieldOption",
    "FormField",
    "coerce_field",
    "FieldMapping",
    "MappingResult",
    "NeedsHuman",
    "ApplicationPreview",
    "ApplicationResult",
    "Evidence",
    # mapping
    "FormFieldMapper",
    "DEFAULT_SAFE_ALIASES",
    # channels
    "ApplicationChannel",
    "GenericFormAdapter",
    "GupyAdapter",
    "ApplicationOrchestrator",
]


# --------------------------------------------------------------------------- #
# channels
# --------------------------------------------------------------------------- #
CHANNEL_LINKEDIN_EASY_APPLY = "linkedin_easy_apply"
CHANNEL_EXTERNAL_ATS = "external_ats"
CHANNEL_GUPY = "gupy"
CHANNEL_EMAIL = "email"

#: Known external ATS hosts.  Used only for classification, never for auth.
ATS_DOMAINS = frozenset(
    {
        "greenhouse.io",
        "lever.co",
        "workday.com",
        "workdayjobs.com",
        "myworkdayjobs.com",
        "icims.com",
        "smartrecruiters.com",
        "ashbyhq.com",
        "bamboohr.com",
        "recruitee.com",
        "teamtailor.com",
        "gupy.io",
    }
)


# --------------------------------------------------------------------------- #
# statuses and reasons
# --------------------------------------------------------------------------- #
STATUS_PREVIEW_READY = "preview_ready"
STATUS_SUBMITTED = "submitted"
STATUS_NEEDS_HUMAN = "needs_human"
STATUS_UNCERTAIN = "uncertain"

REASON_FEATURE_DISABLED = "channels_disabled"
REASON_NO_CHANNEL = "no_channel"
REASON_LOGIN = "login"
REASON_CAPTCHA = "captcha"
REASON_TWO_FACTOR = "two_factor"
REASON_CHECKPOINT = "checkpoint"
REASON_UNKNOWN_QUESTION = "unknown_required_question"
REASON_MISSING_PROFILE_VALUE = "missing_profile_value"
REASON_UNSUPPORTED_FIELD = "unsupported_field_type"
REASON_FIELD_FILL_FAILED = "field_fill_failed"
REASON_MISSING_CV = "missing_cv"
REASON_UPLOAD_FAILED = "cv_upload_failed"
REASON_CONFIRMATION_REQUIRED = "confirmation_required"
REASON_INVALID_CONFIRMATION = "invalid_confirmation"
REASON_NO_PENDING = "no_pending_application"
REASON_NAVIGATION_FAILED = "navigation_failed"
REASON_AMBIGUOUS = "ambiguous_state"
REASON_SUBMIT_OUTCOME_UNKNOWN = "submit_outcome_unknown"
REASON_SUBMIT_UNVERIFIED = "submit_unverified"
REASON_SUBMIT_FAILED = "submit_failed"
REASON_ALREADY_SUBMITTED = "already_submitted"

#: Feature flag.  Default is OFF: no channel runs unless explicitly enabled.
FEATURE_FLAG_ENV = "PERSONAL_APPLICATION_CHANNELS_ENABLED"

_TRUTHY = frozenset({"1", "true", "yes", "on", "y", "t"})


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (str, int, float)):
        return str(value).strip()
    return ""


def _as_bool(value: object) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in _TRUTHY:
        return True
    if text in {"0", "false", "no", "n", "off", "f"}:
        return False
    return None


def _norm(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _first(raw: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in raw and raw.get(key) is not None:
            return raw.get(key)
    return None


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
    # Drop userinfo/query/fragment: tracking ids and tokens never leak.
    return f"{parts.scheme}://{host}{parts.path or ''}"


def _hostname(url: object) -> str:
    try:
        host = urlsplit(_text(url)).hostname or ""
    except ValueError:
        return ""
    return host.lower()


def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def derive_channel(
    url: object,
    *,
    easy_apply: Optional[bool] = None,
    source: object = None,
) -> str:
    """Return the application channel implied by a posting URL.

    ``easy_apply`` disambiguates LinkedIn listings: an explicit ``False`` means
    the posting redirects to an external ATS.  Unknown http(s) hosts are treated
    as the generic external ATS channel; they are never assumed to be Easy
    Apply.
    """

    host = _hostname(url)
    if not host:
        return ""
    if _host_matches(host, "linkedin.com"):
        if easy_apply is False:
            return CHANNEL_EXTERNAL_ATS
        return CHANNEL_LINKEDIN_EASY_APPLY
    if _host_matches(host, "gupy.io"):
        return CHANNEL_GUPY
    if "gupy" in host:
        return CHANNEL_GUPY
    if any(_host_matches(host, domain) for domain in ATS_DOMAINS):
        return CHANNEL_EXTERNAL_ATS
    return CHANNEL_EXTERNAL_ATS


def channels_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Return whether application channels are enabled (default ``False``)."""

    source = os.environ if env is None else env
    return _as_bool(source.get(FEATURE_FLAG_ENV)) is True


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- #
# normalized job posting
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class JobPosting:
    """A minimal, secret-free job record used by the channel layer.

    It accepts the monitor's plain dictionaries/objects through
    :func:`coerce_job`; ``channel`` is derived from ``external_url``/``url``
    when absent.
    """

    url: str = ""
    title: str = ""
    company: str = ""
    location: str = ""
    source: str = ""
    channel: str = ""
    external_url: str = ""
    tags: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @property
    def apply_url(self) -> str:
        return self.external_url or self.url

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "company": self.company,
            "location": self.location,
            "source": self.source,
            "channel": self.channel,
            "external_url": self.external_url,
            "tags": list(self.tags),
        }


def coerce_job(value: object) -> JobPosting:
    """Normalize a mapping, :class:`JobPosting` or monitor posting."""

    if isinstance(value, JobPosting):
        if value.channel:
            return value
        return JobPosting(
            url=value.url,
            title=value.title,
            company=value.company,
            location=value.location,
            source=value.source,
            channel=derive_channel(value.external_url or value.url),
            external_url=value.external_url,
            tags=tuple(value.tags),
            metadata=dict(value.metadata or {}),
        )

    if isinstance(value, Mapping):
        raw = dict(value)
        tags_raw = raw.get("tags") or ()
        if isinstance(tags_raw, str):
            tags = (tags_raw,)
        else:
            tags = tuple(_text(item) for item in tags_raw if _text(item))
        easy = _as_bool(
            _first(raw, "easy_apply", "easyApply", "is_easy_apply")
        )
        if easy is None and "easy_apply" in tags:
            easy = True
        url = _text(_first(raw, "url", "job_url", "link"))
        external_url = _text(
            _first(raw, "external_url", "apply_url", "application_url")
        )
        source = _text(raw.get("source"))
        channel = _text(_first(raw, "channel", "apply_channel"))
        if not channel:
            channel = derive_channel(
                external_url or url, easy_apply=easy, source=source
            )
        metadata = raw.get("metadata")
        return JobPosting(
            url=url,
            title=_text(raw.get("title") or raw.get("job_title") or raw.get("role")),
            company=_text(raw.get("company") or raw.get("company_name")),
            location=_text(raw.get("location") or raw.get("geo")),
            source=source,
            channel=channel,
            external_url=external_url,
            tags=tags,
            metadata=dict(metadata) if isinstance(metadata, Mapping) else {},
        )

    # personal_monitor.JobPosting and other attribute-based records.
    url = _text(getattr(value, "url", ""))
    external_url = _text(getattr(value, "external_url", ""))
    tags_raw = getattr(value, "tags", ()) or ()
    tags = tuple(_text(item) for item in tags_raw if _text(item))
    source = _text(getattr(value, "source", ""))
    easy = _as_bool(getattr(value, "easy_apply", None))
    if easy is None and "easy_apply" in tags:
        easy = True
    channel = _text(
        getattr(value, "channel", "") or getattr(value, "apply_channel", "")
    )
    if not channel:
        channel = derive_channel(
            external_url or url, easy_apply=easy, source=source
        )
    return JobPosting(
        url=url,
        title=_text(getattr(value, "title", "")),
        company=_text(getattr(value, "company", "")),
        location=_text(getattr(value, "location", "")),
        source=source,
        channel=channel,
        external_url=external_url,
        tags=tags,
    )


# --------------------------------------------------------------------------- #
# form models
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class FieldOption:
    value: str
    label: str = ""
    selected: bool = False


@dataclass(frozen=True)
class FormField:
    """Normalized input field returned by the injected browser."""

    name: str = ""
    label: str = ""
    type: str = "text"
    required: bool = False
    value: str = ""
    options: tuple[FieldOption, ...] = ()
    selector: str = ""
    visible: bool = True


def _coerce_option(raw: object) -> FieldOption:
    if isinstance(raw, FieldOption):
        return raw
    if isinstance(raw, Mapping):
        value = raw.get("value", raw.get("label", ""))
        label = raw.get("label", raw.get("text", value))
        selected = raw.get("selected", False)
    else:
        value = getattr(raw, "value", getattr(raw, "label", ""))
        label = getattr(raw, "label", getattr(raw, "text", value))
        selected = getattr(raw, "selected", False)
    return FieldOption(
        value=_text(value),
        label=_text(label) or _text(value),
        selected=_as_bool(selected) is True,
    )


def coerce_field(raw: object) -> FormField:
    if isinstance(raw, FormField):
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
            "visible": getattr(raw, "visible", True),
        }
    raw_options = data.get("options", ()) or ()
    if isinstance(raw_options, Mapping):
        raw_options = [
            {"value": key, "label": label}
            for key, label in raw_options.items()
        ]
    options = tuple(_coerce_option(item) for item in raw_options)
    return FormField(
        name=_text(data.get("name", data.get("key", ""))),
        label=_text(data.get("label", data.get("text", ""))),
        type=_norm(data.get("type", "text")).replace(" ", "") or "text",
        required=_as_bool(data.get("required", False)) is True,
        value=_text(data.get("value", "")),
        options=options,
        selector=_text(data.get("selector", "")),
        visible=_as_bool(data.get("visible", True)) is not False,
    )


def _field_selector(form_field: FormField) -> str:
    if form_field.selector:
        return form_field.selector
    name = (form_field.name or form_field.label).replace("\\", "\\\\").replace(
        "'", "\\'"
    )
    return f"[name='{name}']" if name else ""


_SAFE_NAME_LABELS = {
    "document.value": "CPF",
    "document": "CPF",
    "cpf": "CPF",
    "cep": "CEP",
    "postalcode": "CEP",
    "salaryexpectation": "Salary expectation",
    "linkedinusername": "LinkedIn",
    "phonecountry": "Phone country code",
}


def _safe_label(form_field: FormField) -> str:
    """Return a short, PII-free label suitable for an operator message."""

    explicit = _SAFE_NAME_LABELS.get(str(form_field.name or "").lower())
    if explicit:
        return explicit
    raw = form_field.label or form_field.name or "required_field"
    raw = re.sub(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b", "[redacted]", raw)
    raw = re.sub(r"\+?\d[\d\s().-]{6,}\d", "[redacted]", raw)
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", raw)
    cleaned = " ".join(cleaned.split())
    return cleaned[:80] or "required_field"


def _is_resume_field(form_field: FormField) -> bool:
    haystack = _norm(f"{form_field.name} {form_field.label}")
    return bool(re.search(r"\b(cv|resume|curriculum|curriculo)\b", haystack))


# --------------------------------------------------------------------------- #
# safe field mapping
# --------------------------------------------------------------------------- #
# Canonical key -> accepted aliases.  Only these fields are ever auto-filled.
# Legal, compensation and sensitive questions are intentionally absent.
DEFAULT_SAFE_ALIASES: dict[str, tuple[str, ...]] = {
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
    "phone_country": (
        "phone country",
        "phonecountry",
        "country code",
        "ddi",
        "codigo do pais",
    ),
    "city": ("city", "cidade", "town", "districtbr", "district br"),
    "state": ("state", "province", "estado"),
    "country": ("country", "pais"),
    "remote_work": (
        "are you available to work remotely",
        "available to work remotely",
        "work model",
        "workmodel",
        "remote work",
        "disponivel para trabalho remoto",
        "remoto",
    ),
    "postal_code": ("postal code", "postalcode", "zip", "zip code", "cep"),
    "address": ("address", "street address", "endereco"),
    "location": ("location", "current location", "localizacao"),
    "linkedin": ("linkedin", "linkedin profile", "linkedin url", "linkedinurl"),
    "website": ("website", "portfolio", "personal website", "site"),
    "github": ("github", "github url", "githuburl"),
    "headline": ("headline", "professional headline", "titulo"),
    "cpf": (
        "cpf",
        "document",
        "documento",
        "document value",
        "document.value",
        "documentvalue",
    ),
    "salary_expectation": (
        "salary expectation",
        "salaryexpectation",
        "expected salary",
        "salary",
        "pretensao salarial",
        "expectativa salarial",
        "pretensao",
    ),
    "salary_clt": (
        "salary clt",
        "clt salary",
        "salario clt",
        "expected gross monthly salary in brl for a clt contract",
    ),
    "salary_pj": (
        "salary pj",
        "pj salary",
        "salario pj",
        "pessoa juridica",
    ),
    "salary_usd": (
        "salary usd",
        "usd salary",
        "salario usd",
    ),
    "cover_letter": (
        "cover letter",
        "carta de apresentacao",
        "carta de apresentação",
    ),
}

#: Candidate fields a generic ATS almost always needs.  They are asked even
#: when the page does not set ``required`` (many React ATS forms validate in
#: JS), so the bot can collect them once and remember them for later forms.
_CORE_PROFILE_KEYS = frozenset(
    {
        "full_name",
        "first_name",
        "last_name",
        "email",
        "phone",
        "linkedin",
        "postal_code",
        "cpf",
        "salary_expectation",
        "salary_clt",
        "salary_pj",
        "salary_usd",
    }
)

def _salary_input_value(value: str) -> str:
    """Convert ``R$ 15.000,00``/``15000`` to the digits a currency mask wants."""

    text = str(value or "").strip()
    if not text:
        return ""
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    cleaned = re.sub(r"[^0-9.]", "", text)
    try:
        number = float(cleaned)
    except ValueError:
        return re.sub(r"\D", "", text)
    if number.is_integer():
        return str(int(number))
    return f"{number:.2f}"


_SKIP_TYPES = frozenset({"hidden", "submit", "button", "reset", "image", "file"})
_TEXT_TYPES = frozenset(
    {"text", "email", "tel", "phone", "url", "number", "textarea", "search", ""}
)
_SELECT_TYPES = frozenset({"radio", "select", "selectone", "dropdown", "checkbox"})


def _load_safe_aliases() -> dict[str, tuple[str, ...]]:
    """Return the built-in aliases plus a best-effort public reuse.

    ``linkedin_apply`` owns the original safe mapping.  Importing its private
    table is optional and failure is harmless; callers can always inject their
    own ``safe_aliases`` mapping into :class:`FormFieldMapper`.
    """

    aliases: dict[str, tuple[str, ...]] = {
        key: tuple(values) for key, values in DEFAULT_SAFE_ALIASES.items()
    }
    try:  # pragma: no cover - depends on optional sibling module internals
        import linkedin_apply as _la

        external = getattr(_la, "_SAFE_ALIASES", None)
        if isinstance(external, Mapping):
            for key, values in external.items():
                if isinstance(key, str) and isinstance(values, (tuple, list)):
                    aliases.setdefault(key, tuple(str(item) for item in values))
    except Exception:  # noqa: BLE001 - reuse is optional, never fatal
        pass
    return aliases


def _build_alias_index(
    safe_aliases: Mapping[str, Sequence[str]],
) -> dict[str, str]:
    index: dict[str, str] = {}
    for key, values in safe_aliases.items():
        canonical = _norm(key)
        if not canonical:
            continue
        index[canonical] = key
        for alias in values:
            normalized = _norm(alias)
            if normalized:
                index[normalized] = key
    return index


@dataclass(frozen=True)
class NeedsHuman:
    """A fail-closed operator action with a safe, PII-free label."""

    reason: str
    field_label: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"reason": self.reason, "field_label": self.field_label}


@dataclass(frozen=True)
class FieldMapping:
    key: str
    value: str
    selector: str
    label: str = ""
    type: str = "text"


@dataclass(frozen=True)
class MappingResult:
    fills: tuple[FieldMapping, ...] = ()
    unknown_required: tuple[NeedsHuman, ...] = ()
    skipped: tuple[str, ...] = ()

    @property
    def needs_human(self) -> bool:
        return bool(self.unknown_required)

    @property
    def unknown_labels(self) -> tuple[str, ...]:
        return tuple(item.field_label for item in self.unknown_required)


class FormFieldMapper:
    """Map profile values onto known fields only.

    Unknown **required** fields produce :class:`NeedsHuman` entries with a safe
    label.  Optional unknown fields are ignored.  The mapper never derives a
    value it does not have and never submits anything.
    """

    def __init__(
        self,
        safe_aliases: Optional[Mapping[str, Sequence[str]]] = None,
    ) -> None:
        aliases = _load_safe_aliases()
        if safe_aliases:
            for key, values in safe_aliases.items():
                if isinstance(values, str):
                    aliases[key] = (values,)
                else:
                    aliases[key] = tuple(_text(item) for item in values)
        self.safe_aliases: dict[str, tuple[str, ...]] = aliases
        self._alias_to_key = _build_alias_index(aliases)

    def key_for(self, form_field: FormField) -> Optional[str]:
        name_norm = _norm(form_field.name)
        label_norm = _norm(form_field.label)
        name_key = self._alias_to_key.get(name_norm) if name_norm else None
        label_key = self._alias_to_key.get(label_norm) if label_norm else None
        # Prefer a more descriptive label over an ambiguous machine name, e.g.
        # name="nome" + label="Nome completo" must map to ``full_name`` while
        # name="first_name" + label="Name" stays ``first_name``.
        if (
            label_key
            and label_key != name_key
            and len(label_norm.split()) > len(name_norm.split())
        ):
            return label_key
        return name_key or label_key

    def profile_value(
        self,
        profile: Mapping[str, str],
        canonical: str,
    ) -> Optional[str]:
        candidates = (canonical, *self.safe_aliases.get(canonical, ()))
        for candidate in candidates:
            value = profile.get(_norm(candidate))
            if value:
                return value
        # A full name can be composed from parts deterministically; splitting a
        # full name into first/last would be a guess and is intentionally not
        # implemented.
        if canonical == "full_name":
            first = profile.get(_norm("first_name")) or profile.get(_norm("first name"))
            last = profile.get(_norm("last_name")) or profile.get(_norm("last name"))
            if first and last:
                return f"{first} {last}".strip()
        return None

    def map(
        self,
        fields: Sequence[object],
        profile: Mapping[str, Any],
    ) -> MappingResult:
        normalized_profile: dict[str, str] = {}
        for raw_key, raw_value in (profile or {}).items():
            key = _norm(raw_key)
            value = _text(raw_value)
            if key and value:
                normalized_profile[key] = value

        fills: list[FieldMapping] = []
        unknown: list[NeedsHuman] = []
        skipped: list[str] = []

        for raw in fields or ():
            form_field = coerce_field(raw)
            label = _safe_label(form_field)
            if getattr(form_field, "visible", True) is False:
                skipped.append(label)
                continue
            if form_field.type in _SKIP_TYPES:
                skipped.append(label)
                continue
            if _has_value(form_field):
                continue

            folded_field = _norm(f"{form_field.name} {form_field.label}")
            if form_field.type == "password" or any(
                marker in folded_field
                for marker in ("password", "senha", "secret", "token")
            ):
                if form_field.required:
                    unknown.append(
                        NeedsHuman(REASON_UNKNOWN_QUESTION, label)
                    )
                else:
                    skipped.append(label)
                continue
            key = self.key_for(form_field)
            raw_value = ""
            if form_field.required:
                raw_value = (
                    normalized_profile.get(_norm(form_field.label))
                    or normalized_profile.get(_norm(form_field.name))
                    or ""
                )
            if key is None:
                if raw_value:
                    key = (
                        _norm(form_field.label)
                        or _norm(form_field.name)
                        or "answer"
                    )
                else:
                    if form_field.required:
                        unknown.append(
                            NeedsHuman(REASON_UNKNOWN_QUESTION, label)
                        )
                    else:
                        skipped.append(label)
                    continue

            value = self.profile_value(normalized_profile, key)
            if value is None:
                value = raw_value or None
            if value is None:
                if form_field.required or key in _CORE_PROFILE_KEYS:
                    unknown.append(
                        NeedsHuman(REASON_MISSING_PROFILE_VALUE, label)
                    )
                else:
                    skipped.append(label)
                continue
            if key.startswith("salary_"):
                # BRL currency inputs usually use a numeric mask; "R$ 15.000"
                # is filled as 15000 and the widget formats it.
                normalized_salary = _salary_input_value(value)
                if normalized_salary:
                    value = normalized_salary

            if form_field.type in _SELECT_TYPES:
                option = _matching_option(form_field, value)
                if option is None:
                    if form_field.required:
                        unknown.append(
                            NeedsHuman(REASON_MISSING_PROFILE_VALUE, label)
                        )
                    else:
                        skipped.append(label)
                    continue
                value = option.value or option.label
            elif form_field.type not in _TEXT_TYPES:
                if form_field.required:
                    unknown.append(
                        NeedsHuman(REASON_UNSUPPORTED_FIELD, label)
                    )
                else:
                    skipped.append(label)
                continue

            selector = _field_selector(form_field)
            if not selector:
                if form_field.required:
                    unknown.append(
                        NeedsHuman(REASON_UNSUPPORTED_FIELD, label)
                    )
                else:
                    skipped.append(label)
                continue

            fills.append(
                FieldMapping(
                    key=key,
                    value=value,
                    selector=selector,
                    label=label,
                    type=form_field.type or "text",
                )
            )

        return MappingResult(
            fills=tuple(fills),
            unknown_required=tuple(unknown),
            skipped=tuple(skipped),
        )


def _has_value(form_field: FormField) -> bool:
    if form_field.value.strip():
        if _is_phone_field(form_field):
            digits = re.sub(r"\D", "", form_field.value)
            if len(digits) < 8:
                return False
        return True
    return any(option.selected for option in form_field.options)


def _is_phone_field(form_field: FormField) -> bool:
    return bool(
        re.search(
            r"\b(phone|telefone|celular|mobile)\b",
            _norm(f"{form_field.name} {form_field.label}"),
        )
    )


def _matching_option(
    form_field: FormField, wanted: str
) -> Optional[FieldOption]:
    wanted_norm = _norm(wanted)
    for option in form_field.options:
        if _norm(option.value) == wanted_norm or _norm(option.label) == wanted_norm:
            return option
    return None


# --------------------------------------------------------------------------- #
# results and evidence
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ApplicationPreview:
    status: str
    channel: str = ""
    job_url: str = ""
    reason: Optional[str] = None
    confirmation_token: Optional[str] = field(
        default=None, repr=False, compare=False
    )
    filled_fields: tuple[str, ...] = ()
    unknown_fields: tuple[str, ...] = ()
    steps: int = 0
    artifact_ref: Optional[str] = field(
        default=None, repr=False, compare=False
    )

    @property
    def needs_human(self) -> bool:
        return self.status == STATUS_NEEDS_HUMAN

    @property
    def preview_ready(self) -> bool:
        return self.status == STATUS_PREVIEW_READY

    @property
    def confirmation_required(self) -> bool:
        return self.preview_ready and bool(self.confirmation_token)

    def to_dict(self, *, include_confirmation_token: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "status": self.status,
            "channel": self.channel,
            "job_url": self.job_url,
            "reason": self.reason,
            "filled_fields": list(self.filled_fields),
            "unknown_fields": list(self.unknown_fields),
            "steps": self.steps,
            "confirmation_required": self.confirmation_required,
        }
        if include_confirmation_token:
            data["confirmation_token"] = self.confirmation_token
        return data


@dataclass(frozen=True)
class ApplicationResult:
    status: str
    channel: str = ""
    job_url: str = ""
    reason: Optional[str] = None
    submitted: bool = False
    filled_fields: tuple[str, ...] = ()
    steps: int = 0
    artifact_ref: Optional[str] = field(
        default=None, repr=False, compare=False
    )

    @property
    def ok(self) -> bool:
        return self.status == STATUS_SUBMITTED

    @property
    def success(self) -> bool:
        return self.status == STATUS_SUBMITTED

    @property
    def needs_human(self) -> bool:
        return self.status == STATUS_NEEDS_HUMAN

    def to_dict(self) -> dict[str, Any]:
        # Tokens and private artifacts are intentionally never included.
        return {
            "status": self.status,
            "channel": self.channel,
            "job_url": self.job_url,
            "reason": self.reason,
            "submitted": self.submitted,
            "filled_fields": list(self.filled_fields),
            "steps": self.steps,
        }


@dataclass(frozen=True)
class Evidence:
    """One secret-free application attempt record.

    ``artifact_ref`` points to a private screenshot/artifact; it is excluded
    from ``repr`` and from :meth:`to_dict` unless explicitly requested.  No
    profile values, CV paths or tokens belong here.
    """

    url: str
    channel: str
    timestamp: datetime
    status: str
    reason: Optional[str] = None
    artifact_ref: Optional[str] = field(
        default=None, repr=False, compare=False
    )

    def to_dict(self, *, include_artifact_ref: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "url": _sanitize_url(self.url),
            "channel": self.channel,
            "timestamp": self.timestamp.isoformat(),
            "status": self.status,
            "reason": self.reason,
        }
        if include_artifact_ref:
            data["artifact_ref"] = self.artifact_ref
        return data


# --------------------------------------------------------------------------- #
# browser markers / selectors
# --------------------------------------------------------------------------- #
GENERIC_SUBMIT_SELECTORS = (
    "button[type='submit']",
    "input[type='submit']",
    "button[data-testid*='submit']",
    "button:has-text('Submit application')",
    "button:has-text('Apply')",
    "button:has-text('Enviar candidatura')",
    "button:has-text('Finalizar')",
    # Inhire's registration button is the final submit, despite the label.
    "button:has-text('Continue registration')",
    "a:has-text('Continue registration')",
)
GENERIC_CONSENT_SELECTORS = (
    "button:has-text('Accept all')",
    "button:has-text('Accept All')",
    "button:has-text('Accept cookies')",
    "button:has-text('Aceitar todos')",
    "button:has-text('Aceitar tudo')",
    "button:has-text('Decline all')",
    "button:has-text('Reject all')",
    "button:has-text('Rejeitar todos')",
)

GENERIC_START_SELECTORS = (
    "button:has-text('Apply now')",
    "a:has-text('Apply now')",
    "button:has-text('Apply for the job')",
    "a:has-text('Apply for the job')",
    "button:has-text('Apply for this job')",
    "a:has-text('Apply for this job')",
    "button:has-text('Candidatar-se')",
    "a:has-text('Candidatar-se')",
    "button:has-text('Iniciar candidatura')",
    "a:has-text('Iniciar candidatura')",
)
GENERIC_NEXT_SELECTORS = (
    "button[data-testid*='next']",
    "button:has-text('Next')",
    "a:has-text('Next')",
    "button:has-text('Continue')",
    "a:has-text('Continue')",
    "button:has-text('Continue registration')",
    "a:has-text('Continue registration')",
    "button:has-text('Avançar')",
    "button:has-text('Continuar')",
    "a:has-text('Continuar')",
    "button:has-text('Próximo')",
    "button:has-text('Proximo')",
)
GENERIC_UPLOAD_SELECTORS = (
    "input[type='file'][name*='resume' i]",
    "input[type='file'][name*='cv' i]",
    "input[type='file']",
)

GUPY_SUBMIT_SELECTORS = (
    "button:has-text('Enviar candidatura')",
    "button:has-text('Enviar')",
    "button[data-testid*='submit']",
    "button[type='submit']",
)
GUPY_NEXT_SELECTORS = (
    "button:has-text('Continuar')",
    "button:has-text('Próximo')",
    "button:has-text('Proximo')",
    "button[data-testid*='next']",
)
GUPY_UPLOAD_SELECTORS = (
    "input[type='file'][name*='resume' i]",
    "input[type='file'][name*='cv' i]",
    "input[type='file']",
)

_CAPTCHA_MARKERS = (
    "complete the captcha",
    "solve the captcha",
    "enter the captcha",
    "not a robot",
    "prove you are human",
    "prove you re human",
    "verify you are human",
    "verify you re human",
    "verify that you are human",
    "human verification",
    "check the box below",
    "checking your browser",
    "cf-challenge",
    "challenge-platform",
)
_CAPTCHA_SELECTORS = (
    "iframe[src*='challenges.cloudflare.com' i]",
    "iframe[src*='turnstile' i]",
    "iframe[src*='recaptcha' i]",
    "iframe[src*='hcaptcha' i]",
    "[data-sitekey]",
    "[data-captcha-widget]",
    "[data-captcha-widget='turnstile' i]",
    "[data-sentry-component='TurnstileChallenge']",
    ".cf-turnstile",
    "#cf-challenge",
    "input[type='checkbox'][name*='captcha' i]",
    "input[type='checkbox'][id*='captcha' i]",
)
_TWO_FACTOR_MARKERS = (
    "2fa",
    "two factor",
    "two-factor",
    "verification code",
    "codigo de verificacao",
    "código de verificação",
    "verificacao em duas etapas",
    "verificação em duas etapas",
    "authenticator",
    "autenticacao de dois fatores",
    "autenticação de dois fatores",
)
_LOGIN_URL_MARKERS = (
    "/login",
    "/uas/login",
    "/signin",
    "/auth/",
    "authwall",
    "session expired",
)
_LOGIN_TEXT_MARKERS = (
    "sign in to continue",
    "log in to continue",
    "sign in to apply",
    "log in to apply",
    "entre na sua conta para continuar",
    "inicie sessao para continuar",
    "inicie sessão para continuar",
    "faca login para continuar",
    "faça login para continuar",
    "acesse sua conta para continuar",
    "session expired",
)
_AUTH_HEADINGS = (
    "sign in to your account",
    "log in to your account",
    "enter your email to continue",
    "enter your email address to continue",
    "digite seu email para continuar",
    "digite seu e-mail para continuar",
    "entre com seu email",
    "entre com seu e-mail",
)
_CHECKPOINT_MARKERS = (
    "checkpoint",
    "security check",
    "security verification",
    "verify your identity",
    "confirm your identity",
    "confirme sua identidade",
    "unusual activity",
    "authwall",
)
_SUBMIT_MARKERS = (
    "submit application",
    "send application",
    "finish application",
    "complete application",
    "review and submit",
    "enviar candidatura",
    "finalizar candidatura",
    "concluir candidatura",
    "revise e envie",
)
_NEXT_MARKERS = (
    "next",
    "continue",
    "avançar",
    "avancar",
    "continuar",
    "próximo",
    "proximo",
    "save and continue",
)
_SUCCESS_MARKERS = (
    "application sent",
    "application was sent",
    "application was submitted",
    "application submitted",
    "application has been submitted",
    "successfully applied",
    "successfully submitted",
    "thanks for applying",
    "thank you for applying",
    "application received",
    "registration successful",
    "you have applied for the job",
    "candidatura enviada",
    "candidatura realizada",
    "inscricao realizada",
    "inscrição realizada",
    "recebemos sua candidatura",
    "obrigado por se candidatar",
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
    "nao foi possivel enviar",
    "não foi possível enviar",
)

_STATE_NEW = "new"
_STATE_FILLING = "filling"
_STATE_PREVIEW = "preview_ready"
_STATE_SUBMITTING = "submitting"
_STATE_SUBMITTED = "submitted"
_STATE_NEEDS_HUMAN = "needs_human"
_STATE_UNCERTAIN = "uncertain"


def _contains_any(haystack: str, needles: Sequence[str]) -> bool:
    return any(needle in haystack for needle in needles)


def _has_password_field(fields: Sequence[FormField] = ()) -> bool:
    for field in fields or ():
        if getattr(field, "visible", True) is False:
            continue
        if str(getattr(field, "type", "") or "").lower() == "password":
            return True
        name = str(getattr(field, "name", "") or "").lower()
        label = str(getattr(field, "label", "") or "").lower()
        if "password" in name or "password" in label:
            return True
        if "senha" in name or "senha" in label:
            return True
    return False


def _looks_like_auth_form(fields: Sequence[FormField] = ()) -> bool:
    """Email-first auth wall: a credential field and no application fields."""

    if _has_password_field(fields):
        return True
    labels: list[str] = []
    for field in fields or ():
        if getattr(field, "visible", True) is False:
            continue
        name = str(getattr(field, "name", "") or "").lower()
        label = str(getattr(field, "label", "") or "").lower()
        labels.append(f"{name} {label}".strip())
    if not labels:
        return False
    has_credential = any(
        "email" in item
        or "e-mail" in item
        or "username" in item
        or "user name" in item
        for item in labels
    )
    if not has_credential:
        return False
    blocked = (
        "full name",
        "first name",
        "last name",
        "nome completo",
        "primeiro nome",
        "sobrenome",
        "phone",
        "telefone",
        "resume",
        "currículo",
        "curriculo",
        "linkedin",
        "cpf",
    )
    return not any(marker in item for item in labels for marker in blocked)


def _blocker_reason(
    text: str,
    url: str,
    fields: Sequence[FormField] = (),
) -> Optional[str]:
    haystack = f"{url}\n{text}".lower()
    if _contains_any(haystack, _CAPTCHA_MARKERS):
        return REASON_CAPTCHA
    if _contains_any(haystack, _TWO_FACTOR_MARKERS):
        return REASON_TWO_FACTOR
    if (
        _has_password_field(fields)
        or _contains_any(str(url or "").lower(), _LOGIN_URL_MARKERS)
        or _contains_any(str(text or "").lower(), _LOGIN_TEXT_MARKERS)
        or (
            _contains_any(str(text or "").lower(), _AUTH_HEADINGS)
            and _looks_like_auth_form(fields)
        )
    ):
        return REASON_LOGIN
    if _contains_any(haystack, _CHECKPOINT_MARKERS):
        return REASON_CHECKPOINT
    return None


def _is_success(text: str, url: str) -> bool:
    return _contains_any(f"{text}\n{url}".lower(), _SUCCESS_MARKERS)


def _is_failure(text: str) -> bool:
    return _contains_any((text or "").lower(), _FAILURE_MARKERS)


@dataclass(frozen=True)
class _Page:
    text: str
    url: str
    fields: tuple[FormField, ...]
    signature: tuple[Any, ...]


_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def _application_key(url: str) -> Optional[tuple[str, tuple[str, ...]]]:
    """Stable host + job path, ignoring the human-readable slug.

    Inhire keeps a UUID in the path and lets the trailing slug vary (the
    LinkedIn redirect sometimes changes a letter).  Greenhouse keeps a numeric
    job id.  Reusing a tab must compare the stable part, not the slug.
    """

    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme not in {"http", "https"} or not host:
        return None
    segments = [item for item in (parts.path or "").split("/") if item]
    for index, segment in enumerate(segments):
        if _UUID_RE.match(segment) or segment.isdigit():
            segments = segments[: index + 1]
            break
    return host, tuple(segments)


def _same_application_page(current: str, target: str) -> bool:
    left = _application_key(current)
    right = _application_key(target)
    return bool(left and right and left == right)


def _signature(text: str, url: str, fields: Sequence[FormField]) -> tuple[Any, ...]:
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
    return (
        re.sub(r"\s+", " ", (text or "").strip().lower()),
        _sanitize_url(url),
        field_sig,
    )


# --------------------------------------------------------------------------- #
# channel contract
# --------------------------------------------------------------------------- #
class ApplicationChannel(ABC):
    """A two-phase, fail-closed application channel."""

    name: str = ""
    priority: int = 0

    @abstractmethod
    def can_handle(self, job: JobPosting) -> bool:
        """Return True when this channel understands ``job``."""

    @abstractmethod
    def prepare(
        self,
        job: JobPosting,
        profile: Mapping[str, Any],
        cv_ref: Optional[str] = None,
    ) -> ApplicationPreview:
        """Open and fill the form, stopping before submit."""

    @abstractmethod
    def submit(self, confirmation_token: Optional[str] = None) -> ApplicationResult:
        """Consume the pending token and submit at most once."""


# --------------------------------------------------------------------------- #
# generic external ATS adapter
# --------------------------------------------------------------------------- #
class GenericFormAdapter(ApplicationChannel):
    """Best-effort adapter for external ATS forms.

    The injected browser must provide the LinkedIn ``ApplyBrowser`` primitives
    (``goto``, ``click``, ``fill``, ``get_inputs``, ``get_modal_text``,
    ``current_url``) and may provide ``select_radio``, ``upload_file``,
    ``has_selector`` and ``capture_artifact``.  Missing optional methods are
    handled, but never guessed around.
    """

    name = CHANNEL_EXTERNAL_ATS
    priority = 10

    submit_selectors: tuple[str, ...] = GENERIC_SUBMIT_SELECTORS
    next_selectors: tuple[str, ...] = GENERIC_NEXT_SELECTORS
    upload_selectors: tuple[str, ...] = GENERIC_UPLOAD_SELECTORS
    start_selectors: tuple[str, ...] = GENERIC_START_SELECTORS

    def __init__(
        self,
        browser: Any,
        *,
        mapper: Optional[FormFieldMapper] = None,
        max_steps: int = 10,
        name: Optional[str] = None,
    ) -> None:
        self.browser = browser
        self.mapper = mapper or FormFieldMapper()
        self.max_steps = max(1, int(max_steps))
        if name:
            self.name = name
        self._reset()

    # -- selection --------------------------------------------------------- #
    def can_handle(self, job: JobPosting) -> bool:
        job = coerce_job(job)
        channel = (job.channel or "").strip().lower()
        if channel in {CHANNEL_GUPY, CHANNEL_LINKEDIN_EASY_APPLY, CHANNEL_EMAIL}:
            return False
        if channel == CHANNEL_EXTERNAL_ATS:
            return True
        host = _hostname(job.apply_url)
        if not host:
            return False
        return any(_host_matches(host, domain) for domain in ATS_DOMAINS)

    # -- public state ------------------------------------------------------ #
    @property
    def state(self) -> str:
        return self._state

    # -- phase 1: prepare -------------------------------------------------- #
    def prepare(
        self,
        job: JobPosting,
        profile: Mapping[str, Any],
        cv_ref: Optional[str] = None,
    ) -> ApplicationPreview:
        self._reset()
        target = coerce_job(job)
        if not target.apply_url:
            return self._hard_stop(REASON_AMBIGUOUS)
        if profile is None:
            profile = {}
        if not isinstance(profile, Mapping):
            raise TypeError("profile must be a mapping")

        self._job = target
        self._job_url = _sanitize_url(target.apply_url)

        current = ""
        try:
            current = str(self.browser.current_url() or "")
        except Exception:  # noqa: BLE001 - reuse is an optimization, not a gate
            current = ""
        reuse = _same_application_page(current, target.apply_url)
        if not reuse:
            try:
                goto_external = getattr(self.browser, "goto_external", None)
                if callable(goto_external):
                    goto_external(target.apply_url)
                else:
                    self.browser.goto(target.apply_url)
            except Exception:  # noqa: BLE001 - never leak adapter errors
                return self._hard_stop(REASON_AMBIGUOUS)
        # Many ATS postings open a marketing/landing page and only render the
        # form after an "Apply for the job"/"Candidatar-se" click.  Clicking
        # that control is not a submit; the two-phase guard still requires a
        # one-time token for the final Submit.  On a reused tab the form is
        # already open, so this is a no-op.
        self._start_application()
        self._dismiss_consent()
        self._state = _STATE_FILLING

        for _ in range(self.max_steps):
            # Inhire renders country/city/phone-country as custom comboboxes.
            # The city field is not even mounted until the country is
            # committed, so this must happen *before* reading the page fields;
            # otherwise the mapper receives a stale, disabled "district" input
            # and fails on "City".
            self._fill_custom_dropdowns(profile)

            page, reason = self._read_page()
            if page is None:
                return self._hard_stop(reason or REASON_AMBIGUOUS)

            blocker = self._delayed_blocker(
                page.text, page.url, page.fields
            )
            if blocker:
                return self._hard_stop(blocker)

            upload_reason = self._upload_cv(page.fields, cv_ref, page.text)
            if upload_reason is not None:
                return self._hard_stop(upload_reason.reason, upload_reason.field_label)

            mapping = self.mapper.map(page.fields, profile)
            if mapping.needs_human:
                first = mapping.unknown_required[0]
                self._unknown_fields = mapping.unknown_labels
                return self._hard_stop(first.reason, first.field_label)

            fill_reason = self._fill_fields(mapping)
            if fill_reason is not None:
                return self._hard_stop(fill_reason.reason, fill_reason.field_label)

            # A scripted fill/upload can trigger a late human-verification
            # panel (Inhire does this after the resume upload).  Re-read the
            # page briefly before trusting a submit control.
            time.sleep(0.6)
            post_blocker = self._delayed_blocker(
                self._page_text(), self._current_url()
            )
            if post_blocker:
                return self._hard_stop(post_blocker)

            if self._submit_ready(page):
                return self._preview(page)

            if not self._next_ready(page):
                # The continue control may appear a moment after the form,
                # and a Turnstile/reCAPTCHA iframe can mount even later.  Wait
                # briefly and re-check blockers before declaring ambiguity.
                time.sleep(1.5)
                delayed_blocker = self._delayed_blocker(
                    self._page_text(), self._current_url()
                )
                if delayed_blocker:
                    return self._hard_stop(delayed_blocker)
                return self._hard_stop(REASON_AMBIGUOUS)

            before = page.signature
            if not self._click_first(self.next_selectors):
                time.sleep(1.5)
                delayed_blocker = self._delayed_blocker(
                    self._page_text(), self._current_url()
                )
                if delayed_blocker:
                    return self._hard_stop(delayed_blocker)
                return self._hard_stop(REASON_NAVIGATION_FAILED)
            self._steps += 1

            next_page, reason = self._read_page()
            if next_page is None:
                return self._hard_stop(reason or REASON_AMBIGUOUS)
            if next_page.signature == before:
                delayed_blocker = self._delayed_blocker(
                    next_page.text, next_page.url
                )
                if delayed_blocker:
                    return self._hard_stop(delayed_blocker)
                return self._hard_stop(REASON_AMBIGUOUS)
            # Re-check the submit page on the next loop iteration *before*
            # clicking anything, so prepare can never send the application.

        return self._hard_stop(REASON_AMBIGUOUS)

    # -- phase 2: submit --------------------------------------------------- #
    def submit(self, confirmation_token: Optional[str] = None) -> ApplicationResult:
        if self._state == _STATE_SUBMITTED:
            return self._result(
                STATUS_SUBMITTED,
                reason=REASON_ALREADY_SUBMITTED,
                submitted=True,
            )
        if self._state == _STATE_UNCERTAIN:
            return self._result(
                STATUS_UNCERTAIN,
                reason=self._last_submit_reason or REASON_SUBMIT_OUTCOME_UNKNOWN,
            )
        if self._state != _STATE_PREVIEW or not self._pending_token_digest:
            return self._result(STATUS_NEEDS_HUMAN, reason=REASON_NO_PENDING)
        token = _text(confirmation_token)
        if not token:
            return self._result(
                STATUS_NEEDS_HUMAN, reason=REASON_CONFIRMATION_REQUIRED
            )

        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(digest, self._pending_token_digest):
            return self._result(
                STATUS_NEEDS_HUMAN, reason=REASON_INVALID_CONFIRMATION
            )

        # A challenge or auth wall can mount after preview; re-check before
        # consuming the one-time token so the operator can still retry.
        submit_blocker = self._delayed_blocker(
            self._page_text(), self._current_url()
        )
        if submit_blocker:
            return self._result(STATUS_NEEDS_HUMAN, reason=submit_blocker)

        # One-time: consume before the side effect and never retry afterwards.
        self._pending_token_digest = None
        self._state = _STATE_SUBMITTING
        if not self._click_first(self.submit_selectors):
            return self._uncertain(REASON_SUBMIT_OUTCOME_UNKNOWN)

        text = self._page_text()
        url = self._current_url()
        if _is_success(text, url):
            self._state = _STATE_SUBMITTED
            return self._result(
                STATUS_SUBMITTED,
                submitted=True,
                artifact_ref=self._capture_artifact(),
            )
        if _is_failure(text):
            return self._uncertain(REASON_SUBMIT_FAILED)
        if not text and not url:
            return self._uncertain(REASON_SUBMIT_OUTCOME_UNKNOWN)
        return self._uncertain(REASON_SUBMIT_UNVERIFIED)

    # -- page helpers ------------------------------------------------------ #
    def _blocker_reason(
        self,
        text: str,
        url: str,
        fields: Sequence[FormField] = (),
    ) -> Optional[str]:
        # Generic words in a nav/footer ("Login", "reCAPTCHA") are not an
        # auth wall or a challenge.  Require a password field, an auth URL or
        # a strong challenge phrase; visible selectors are only probed after a
        # click that failed to advance (see ``_delayed_blocker``).
        return _blocker_reason(text, url, fields)

    def _has_visible_captcha(self) -> bool:
        checker = getattr(self.browser, "has_visible_selector", None)
        if not callable(checker):
            return False
        for selector in _CAPTCHA_SELECTORS:
            try:
                if checker(selector):
                    return True
            except Exception:  # noqa: BLE001 - a failed probe is not fatal
                continue
        return False

    def _delayed_blocker(
        self,
        text: str,
        url: str,
        fields: Sequence[FormField] = (),
    ) -> Optional[str]:
        base = self._blocker_reason(text, url, fields)
        if base == REASON_CAPTCHA:
            # Inhire mounts a full-screen Turnstile card while it verifies the
            # session, then removes it automatically.  Do not abort on the
            # first frame; a challenge that is still visible after the grace
            # period is a real human gate.
            time.sleep(2.5)
            base = self._blocker_reason(
                self._page_text(), self._current_url(), fields
            )
        if base:
            return base
        if self._has_visible_captcha():
            time.sleep(2.5)
            if self._has_visible_captcha():
                return REASON_CAPTCHA
        return None

    def _read_page(self) -> tuple[Optional[_Page], Optional[str]]:
        try:
            url = str(self.browser.current_url() or "")
        except Exception:  # noqa: BLE001
            return None, REASON_AMBIGUOUS
        try:
            reader = getattr(self.browser, "get_page_inputs", None)
            if callable(reader):
                raw_fields = reader() or ()
            else:
                raw_fields = self.browser.get_inputs() or ()
        except Exception:  # noqa: BLE001
            return None, REASON_AMBIGUOUS
        fields = tuple(coerce_field(item) for item in raw_fields)
        text = self._page_text()
        if not text and not fields and not url:
            return None, REASON_AMBIGUOUS
        return (
            _Page(
                text=text,
                url=url,
                fields=fields,
                signature=_signature(text, url, fields),
            ),
            None,
        )

    def _page_text(self) -> str:
        for method_name in ("get_page_text", "get_body_text", "get_modal_text"):
            method = getattr(self.browser, method_name, None)
            if not callable(method):
                continue
            try:
                value = method()
            except Exception:  # noqa: BLE001 - try the next optional reader
                continue
            if value:
                return str(value)
        return ""

    def _current_url(self) -> str:
        try:
            return str(self.browser.current_url() or "")
        except Exception:  # noqa: BLE001
            return ""

    def _selector_present(
        self,
        selectors: Sequence[str],
        markers: Sequence[str],
        text: str,
    ) -> bool:
        checker = getattr(self.browser, "has_selector", None)
        if callable(checker):
            for selector in selectors:
                try:
                    if checker(selector):
                        return True
                except Exception:  # noqa: BLE001
                    continue
        lowered = (text or "").lower()
        return _contains_any(lowered, markers)

    def _submit_ready(self, page: _Page) -> bool:
        # A fieldless landing page with an "Apply" button is not a review
        # page; previewing it would ask the operator to confirm a navigation.
        if not page.fields and not _contains_any(
            page.text.lower(), _SUBMIT_MARKERS
        ):
            return False
        checker = getattr(self.browser, "selector_enabled", None)
        if callable(checker):
            for selector in self.submit_selectors:
                try:
                    if checker(selector):
                        return True
                except Exception:  # noqa: BLE001
                    continue
            # A disabled/hidden submit control must never produce a false
            # preview (Inhire keeps a disabled registration button in DOM).
            return False
        return self._selector_present(
            self.submit_selectors, _SUBMIT_MARKERS, page.text
        )

    def _next_ready(self, page: _Page) -> bool:
        return self._selector_present(
            self.next_selectors, _NEXT_MARKERS, page.text
        )

    def _start_application(self) -> bool:
        """Click a landing-page Apply control, if present, and let it render.

        This never submits: it only opens the form.  If the page already
        exposes text/select/radio fields, they are treated as the form and no
        start click is attempted.  A short pause gives the SPA time to mount
        the first step; the main loop then reads and fills.
        """

        try:
            reader = getattr(self.browser, "get_page_inputs", None)
            fields = (reader() if callable(reader) else self.browser.get_inputs()) or ()
        except Exception:  # noqa: BLE001 - let the main loop classify
            fields = ()
        interactive = {"text", "email", "tel", "phone", "url", "number",
                       "textarea", "search", "select", "radio", "checkbox"}
        for raw in fields:
            if str(raw.get("type", "")).lower() in interactive:
                return False
        clicked = self._click_first(self.start_selectors)
        if clicked:
            time.sleep(1.2)
        return clicked

    def _dismiss_consent(self) -> bool:
        """Close a cookie-consent overlay that would intercept clicks."""

        for selector in GENERIC_CONSENT_SELECTORS:
            try:
                clicked = self.browser.click(selector)
            except Exception:  # noqa: BLE001
                continue
            if clicked is False:
                continue
            time.sleep(0.4)
            return True
        return False

    def _click_first(self, selectors: Sequence[str]) -> bool:
        """Click the first control that appears to exist.

        ``None`` is treated as success because real Playwright clicks return
        ``None``; adapters that do not raise must return ``False`` for a missing
        selector.  Exceptions are treated as "not this selector".
        """

        for selector in selectors:
            try:
                clicked = self.browser.click(selector)
            except Exception:  # noqa: BLE001
                continue
            if clicked is False:
                continue
            return True
        return False

    # -- field application ------------------------------------------------- #
    def _upload_cv(
        self,
        fields: Sequence[FormField],
        cv_ref: Optional[str],
        text: str,
    ) -> Optional[NeedsHuman]:
        if self._uploaded:
            return None

        file_fields = [item for item in fields if item.type == "file"]
        resume_fields = [item for item in file_fields if _is_resume_field(item)]
        candidates = resume_fields or file_fields

        if not candidates:
            if cv_ref and self._selector_present(
                self.upload_selectors, (), text
            ):
                if self._try_upload(self.upload_selectors[0], cv_ref):
                    self._uploaded = True
            return None

        required = any(item.required for item in candidates)
        if not cv_ref:
            if required:
                return NeedsHuman(REASON_MISSING_CV, _safe_label(candidates[0]))
            return None

        for item in candidates:
            selector = item.selector or (
                self.upload_selectors[0] if self.upload_selectors else ""
            )
            if selector and self._try_upload(selector, cv_ref):
                self._uploaded = True
                return None
        label = _safe_label(candidates[0]) if candidates else ""
        return NeedsHuman(REASON_UPLOAD_FAILED, label or "CV")

    def _try_upload(self, selector: str, cv_ref: str) -> bool:
        uploader = getattr(self.browser, "upload_file", None)
        if not callable(uploader):
            return False
        try:
            updated = uploader(selector, cv_ref)
        except Exception:  # noqa: BLE001
            return False
        return updated is not False

    def _fill_custom_dropdowns(self, profile: Mapping[str, Any]) -> None:
        """Commit combobox values that gate other fields (e.g. Inhire country)."""

        selector = getattr(self.browser, "select_dropdown", None)
        if not callable(selector):
            return
        country = _text(profile.get("country")) or "Brazil"
        city = _text(profile.get("city"))
        pairs = [
            ("[name='country']", country),
            ("[name='districtBr']", city),
            ("[name='phoneCountry']", country),
        ]
        for css, value in pairs:
            if not value:
                continue
            checker = getattr(self.browser, "has_selector", None)
            if callable(checker):
                try:
                    if not checker(css):
                        continue
                except Exception:  # noqa: BLE001 - probe is best effort
                    continue
            try:
                selector(css, value)
            except Exception:  # noqa: BLE001 - mapper still fills the rest
                continue

    def _fill_fields(self, mapping: MappingResult) -> Optional[NeedsHuman]:
        for item in mapping.fills:
            if item.type in _SELECT_TYPES:
                selector_method = getattr(self.browser, "select_radio", None)
                if not callable(selector_method):
                    selector_method = getattr(self.browser, "select", None)
                if not callable(selector_method):
                    return NeedsHuman(REASON_UNSUPPORTED_FIELD, item.label)
                try:
                    updated = selector_method(item.selector, item.value)
                except Exception:  # noqa: BLE001
                    return NeedsHuman(REASON_FIELD_FILL_FAILED, item.label)
            else:
                filler = getattr(self.browser, "fill", None)
                if not callable(filler):
                    return NeedsHuman(REASON_FIELD_FILL_FAILED, item.label)
                try:
                    updated = filler(item.selector, item.value)
                except Exception:  # noqa: BLE001
                    return NeedsHuman(REASON_FIELD_FILL_FAILED, item.label)
            if updated is False:
                return NeedsHuman(REASON_FIELD_FILL_FAILED, item.label)
            if item.key not in self._filled:
                self._filled.append(item.key)
        return None

    # -- artifacts --------------------------------------------------------- #
    def _capture_artifact(self) -> Optional[str]:
        """Optionally capture a private screenshot reference for evidence."""

        capture = getattr(self.browser, "capture_artifact", None)
        if not callable(capture):
            return None
        try:
            reference = capture()
        except Exception:  # noqa: BLE001 - evidence capture is best effort
            return None
        return _text(reference) or None

    # -- result builders --------------------------------------------------- #
    def _preview(self, page: _Page) -> ApplicationPreview:
        token = secrets.token_urlsafe(32)
        self._pending_token_digest = hashlib.sha256(
            token.encode("utf-8")
        ).hexdigest()
        self._state = _STATE_PREVIEW
        return ApplicationPreview(
            status=STATUS_PREVIEW_READY,
            channel=self.name,
            job_url=self._job_url,
            confirmation_token=token,
            filled_fields=tuple(self._filled),
            unknown_fields=tuple(self._unknown_fields),
            steps=self._steps,
            artifact_ref=self._capture_artifact(),
        )

    def _hard_stop(
        self, reason: str, field_label: str = ""
    ) -> ApplicationPreview:
        self._state = _STATE_NEEDS_HUMAN
        self._pending_token_digest = None
        if field_label and field_label not in self._unknown_fields:
            self._unknown_fields = (*self._unknown_fields, field_label)
        return ApplicationPreview(
            status=STATUS_NEEDS_HUMAN,
            channel=self.name,
            job_url=self._job_url,
            reason=reason,
            filled_fields=tuple(self._filled),
            unknown_fields=tuple(self._unknown_fields),
            steps=self._steps,
        )

    def _result(
        self,
        status: str,
        *,
        reason: Optional[str] = None,
        submitted: bool = False,
        artifact_ref: Optional[str] = None,
    ) -> ApplicationResult:
        return ApplicationResult(
            status=status,
            channel=self.name,
            job_url=self._job_url,
            reason=reason,
            submitted=submitted,
            filled_fields=tuple(self._filled),
            steps=self._steps,
            artifact_ref=artifact_ref,
        )

    def _uncertain(self, reason: str) -> ApplicationResult:
        self._state = _STATE_UNCERTAIN
        self._pending_token_digest = None
        self._last_submit_reason = reason
        return self._result(STATUS_UNCERTAIN, reason=reason)

    def _reset(self) -> None:
        self._state = _STATE_NEW
        self._pending_token_digest: Optional[str] = None
        self._last_submit_reason: Optional[str] = None
        self._job: Optional[JobPosting] = None
        self._job_url = ""
        self._filled: list[str] = []
        self._unknown_fields: tuple[str, ...] = ()
        self._steps = 0
        self._uploaded = False


# --------------------------------------------------------------------------- #
# Gupy specialization
# --------------------------------------------------------------------------- #
class GupyAdapter(GenericFormAdapter):
    """Gupy-specific conventions on top of the safe generic adapter."""

    name = CHANNEL_GUPY
    priority = 20

    submit_selectors = GUPY_SUBMIT_SELECTORS
    next_selectors = GUPY_NEXT_SELECTORS
    upload_selectors = GUPY_UPLOAD_SELECTORS

    def can_handle(self, job: JobPosting) -> bool:
        job = coerce_job(job)
        channel = (job.channel or "").strip().lower()
        if channel == CHANNEL_GUPY:
            return True
        if channel in {CHANNEL_LINKEDIN_EASY_APPLY, CHANNEL_EMAIL}:
            return False
        host = _hostname(job.apply_url)
        return bool(host) and (
            _host_matches(host, "gupy.io") or "gupy" in host
        )

    def _blocker_reason(
        self,
        text: str,
        url: str,
        fields: Sequence[FormField] = (),
    ) -> Optional[str]:
        base = _blocker_reason(text, url, fields)
        if base:
            return base
        lowered = f"{url}\n{text}".lower()
        if _contains_any(
            lowered,
            (
                "entrar na gupy",
                "faca login na gupy",
                "faça login na gupy",
                "acesse sua conta para continuar",
                "codigo de verificacao",
                "código de verificação",
            ),
        ):
            return REASON_LOGIN
        return None


# --------------------------------------------------------------------------- #
# orchestrator
# --------------------------------------------------------------------------- #
class ApplicationOrchestrator:
    """Registry + evidence store for application channels.

    The feature flag :data:`FEATURE_FLAG_ENV` defaults to **off**.  Even when
    enabled, :meth:`prepare` only fills and stops; :meth:`submit` requires the
    one-time token from :meth:`prepare`.
    """

    def __init__(
        self,
        channels: Optional[Sequence[ApplicationChannel]] = None,
        *,
        browser: Any = None,
        enabled: Optional[bool] = None,
        env: Optional[Mapping[str, str]] = None,
    ) -> None:
        self._channels: dict[str, ApplicationChannel] = {}
        if channels is None and browser is not None:
            channels = [GupyAdapter(browser), GenericFormAdapter(browser)]
        for channel in channels or ():
            self.register(channel)
        self.enabled = (
            channels_enabled(env) if enabled is None else bool(enabled)
        )
        self._evidence: list[Evidence] = []
        self._pending_channel: Optional[ApplicationChannel] = None

    # -- registry ---------------------------------------------------------- #
    def register(self, channel: ApplicationChannel) -> None:
        name = _text(getattr(channel, "name", ""))
        if not name:
            raise ValueError("channel.name is required")
        self._channels[name] = channel

    @property
    def channels(self) -> tuple[ApplicationChannel, ...]:
        return tuple(self._channels.values())

    def select(self, job: object) -> Optional[ApplicationChannel]:
        target = coerce_job(job)
        desired = (target.channel or "").strip().lower()
        if desired:
            exact = self._channels.get(desired)
            if exact is not None:
                return exact
        ordered = sorted(
            self._channels.values(), key=lambda item: -int(item.priority)
        )
        for channel in ordered:
            try:
                if channel.can_handle(target):
                    return channel
            except Exception:  # noqa: BLE001 - a broken adapter must not win
                continue
        return None

    # -- two-phase API ----------------------------------------------------- #
    def prepare(
        self,
        job: object,
        profile: Optional[Mapping[str, Any]] = None,
        cv_ref: Optional[str] = None,
    ) -> ApplicationPreview:
        target = coerce_job(job)
        if not self.enabled:
            preview = ApplicationPreview(
                status=STATUS_NEEDS_HUMAN,
                channel=target.channel,
                job_url=_sanitize_url(target.apply_url),
                reason=REASON_FEATURE_DISABLED,
            )
            self._record(preview)
            return preview

        channel = self.select(target)
        if channel is None:
            preview = ApplicationPreview(
                status=STATUS_NEEDS_HUMAN,
                channel=target.channel,
                job_url=_sanitize_url(target.apply_url),
                reason=REASON_NO_CHANNEL,
            )
            self._record(preview)
            return preview

        try:
            result = channel.prepare(target, profile or {}, cv_ref)
        except Exception:  # noqa: BLE001 - adapters must fail closed
            result = ApplicationPreview(
                status=STATUS_NEEDS_HUMAN,
                channel=channel.name,
                job_url=_sanitize_url(target.apply_url),
                reason=REASON_AMBIGUOUS,
            )
        if result.preview_ready:
            self._pending_channel = channel
        else:
            self._pending_channel = None
        self._record(result)
        return result

    def submit(self, confirmation_token: Optional[str] = None) -> ApplicationResult:
        if not self.enabled:
            result = ApplicationResult(
                status=STATUS_NEEDS_HUMAN,
                channel=self._pending_channel.name if self._pending_channel else "",
                reason=REASON_FEATURE_DISABLED,
            )
            self._record(result)
            return result

        channel = self._pending_channel
        if channel is None:
            result = ApplicationResult(
                status=STATUS_NEEDS_HUMAN, reason=REASON_NO_PENDING
            )
            self._record(result)
            return result

        try:
            result = channel.submit(confirmation_token)
        except Exception:  # noqa: BLE001 - adapters must fail closed
            result = ApplicationResult(
                status=STATUS_UNCERTAIN,
                channel=channel.name,
                job_url="",
                reason=REASON_SUBMIT_OUTCOME_UNKNOWN,
            )
        if result.status == STATUS_NEEDS_HUMAN and result.reason in {
            REASON_CONFIRMATION_REQUIRED,
            REASON_INVALID_CONFIRMATION,
        }:
            # Keep the pending channel so the operator can retry with the
            # correct token; the channel still holds the unconsumed digest.
            pass
        else:
            self._pending_channel = None
        self._record(result)
        return result

    # -- evidence ---------------------------------------------------------- #
    @property
    def evidence(self) -> tuple[Evidence, ...]:
        return tuple(self._evidence)

    def evidence_dicts(self) -> tuple[dict[str, Any], ...]:
        return tuple(item.to_dict() for item in self._evidence)

    def _record(
        self,
        result: ApplicationPreview | ApplicationResult,
    ) -> None:
        artifact_ref = getattr(result, "artifact_ref", None)
        record = Evidence(
            url=_sanitize_url(getattr(result, "job_url", "")),
            channel=_text(getattr(result, "channel", "")),
            timestamp=_utcnow(),
            status=_text(getattr(result, "status", "")),
            reason=getattr(result, "reason", None),
            artifact_ref=artifact_ref or None,
        )
        self._evidence.append(record)
