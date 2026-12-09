"""High-level, injectable orchestration for external ATS / Gupy applications.

This is the HTTP-facing wrapper around :mod:`application_channels`.  It keeps
the same safe, two-phase contract:

* :meth:`AtsOps.prepare` opens the posting, fills only known profile fields,
  optionally uploads the CV and stops **before** submit.  It returns a one-time
  ``confirmation_token`` only when ``status == "preview_ready"``.
* :meth:`AtsOps.submit` consumes that token exactly once and never echoes it.

No browser driver is imported at module import time.  The real adapter is built
lazily through :func:`personal_linkedin.build_apply_browser_from_env`; tests
inject an :class:`application_channels.ApplicationOrchestrator` built with an
in-memory fake browser.

The feature flag ``PERSONAL_OPS_ATS_ENABLED`` defaults to **off**.  When it is
off, :meth:`prepare` fails closed with a stable reason and never touches the
browser.  Nothing here logs profile values, CV bytes/paths or tokens.
"""

from __future__ import annotations

import os
import re
import threading
from typing import Any, Mapping, Optional
from urllib.parse import parse_qs, unquote, urlsplit

import application_channels as ac
from personal_linkedin import (
    CV_FILENAME_ENV,
    CV_PATH_ENV,
    LinkedInOpsUnavailable,
    build_apply_browser_from_env,
)

__all__ = [
    "ATS_ENABLED_ENV",
    "AtsOps",
    "AtsOpsUnavailable",
    "ats_enabled",
]

#: Feature flag for the external ATS / Gupy flow (default off).
ATS_ENABLED_ENV = "PERSONAL_OPS_ATS_ENABLED"

_TRUTHY = frozenset({"1", "true", "yes", "on", "y", "t"})

# Stable reason codes for the bot when an external form cannot be located.
REASON_EXTERNAL_NOT_FOUND = "external_apply_not_found"
REASON_APPLY_URL_INVALID = "external_apply_url_invalid"
_SUBMIT_LABEL_RE = re.compile(
    r"\b(submit|submit application|send application|enviar|enviar candidatura|"
    r"finalizar|concluir|continue registration)\b",
    re.IGNORECASE,
)
_SENSITIVE_FIELD_RE = re.compile(
    r"\b(email|e-mail|phone|telefone|celular|mobile|cpf|document|documento|"
    r"linkedin|name|nome)\b",
    re.IGNORECASE,
)


def _public_field(raw: object) -> dict[str, Any]:
    field = ac.coerce_field(raw)
    label = str(field.label or field.name or "")
    value = str(field.value or "")
    sensitive = bool(_SENSITIVE_FIELD_RE.search(f"{field.name} {label}"))
    return {
        "name": field.name[:120],
        "label": label[:120],
        "type": field.type[:30],
        "required": bool(field.required),
        "visible": bool(field.visible),
        "filled": bool(value),
        "value": ("***" if sensitive and value else value[:80]),
        "selector": field.selector[:200],
        "options": [
            {
                "label": str(option.label)[:80],
                "value": str(option.value)[:80],
                "selected": bool(option.selected),
            }
            for option in field.options[:30]
        ],
    }


_HUMAN_GATE_REASONS = frozenset(
    {
        ac.REASON_CAPTCHA,
        ac.REASON_LOGIN,
        ac.REASON_TWO_FACTOR,
        ac.REASON_CHECKPOINT,
        ac.REASON_UNKNOWN_QUESTION,
        ac.REASON_MISSING_PROFILE_VALUE,
    }
)

_LINKEDIN_HOSTS = ("linkedin.com", "www.linkedin.com", "br.linkedin.com")

# LinkedIn's external apply anchor is a safety redirect:
#   https://www.linkedin.com/safety/go/?url=<external>&urlhash=...
_EXTERNAL_APPLY_JS = """
() => {
  const nodes = Array.from(document.querySelectorAll('a[href], button'));
  let fallback = null;
  for (const el of nodes) {
    const text = ((el.innerText || '') + ' ' +
      (el.getAttribute('aria-label') || '')).toLowerCase();
    if (!/(candidat|apply|inscrev|apply now)/.test(text)) continue;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) continue;
    const href = (el.getAttribute('href') || '').trim();
    const external = href && href !== '#'
      && !/linkedin\\.com\\/jobs\\//i.test(href);
    if (external) {
      return {
        href: href,
        text: (el.innerText || '').trim().slice(0, 80),
      };
    }
    if (fallback === null) {
      fallback = {
        href: '',
        text: (el.innerText || '').trim().slice(0, 80),
      };
    }
  }
  return fallback;
}
"""

_TRACKING_QUERY = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_content",
        "utm_term",
        "trk",
        "trackingid",
        "refid",
        "src",
        "source",
        "urlhash",
        "mt",
        "issdui",
    }
)


def _is_linkedin_url(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in _LINKEDIN_HOSTS or host.endswith(".linkedin.com")


def _clean_external_url(value: object) -> str:
    """Return a safe http(s) external URL without tracking parameters/query.

    The path is preserved (ATS postings often carry the job id there).  Query
    strings are dropped entirely: LinkedIn's safety redirect puts the target in
    ``?url=`` and the remaining parameters are tracking/one-time values.
    """

    text = unquote(str(value or "")).strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return ""
    host = parts.hostname.lower()
    if host in _LINKEDIN_HOSTS or host.endswith(".linkedin.com"):
        return ""
    # Preserve the path only; strip query/fragment/tracking and userinfo.
    return f"https://{host}{parts.path or '/'}"


def _unwrap_linkedin_safety_url(href: str) -> str:
    """Decode LinkedIn's ``/safety/go?url=...`` redirect, if present."""

    try:
        parts = urlsplit(href)
        query = parse_qs(parts.query or "", keep_blank_values=False)
    except ValueError:
        return ""
    for key in ("url", "u"):
        for raw in query.get(key, ()):
            cleaned = _clean_external_url(raw)
            if cleaned:
                return cleaned
    return ""


def _external_from_href(href: str) -> str:
    if not href:
        return ""
    lowered = href.lower()
    if "linkedin.com/safety/go" in lowered or "/redir/" in lowered:
        unwrapped = _unwrap_linkedin_safety_url(href)
        if unwrapped:
            return unwrapped
    return _clean_external_url(href)


class AtsOpsUnavailable(LinkedInOpsUnavailable):
    """Raised when the ATS browser adapter is unavailable (secret-free)."""


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (str, int, float)):
        return str(value).strip()
    return ""


def ats_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Return whether the ATS flow is enabled (default ``False``)."""

    source = os.environ if env is None else env
    return str(source.get(ATS_ENABLED_ENV) or "").strip().lower() in _TRUTHY


def _public_preview(preview: object) -> dict[str, Any]:
    """Return a secret-free preview dictionary.

    The one-time token is included only for a ``preview_ready`` result.  Any
    unexpected object degrades to a fail-closed ``needs_human`` shape.
    """

    to_dict = getattr(preview, "to_dict", None)
    if callable(to_dict):
        ready = getattr(preview, "preview_ready", False) is True
        try:
            data = to_dict(include_confirmation_token=ready)
        except TypeError:
            data = to_dict()
        if isinstance(data, Mapping):
            return dict(data)

    if isinstance(preview, Mapping):
        data = dict(preview)
        if data.get("status") != ac.STATUS_PREVIEW_READY:
            data.pop("confirmation_token", None)
        return data

    return {
        "status": ac.STATUS_NEEDS_HUMAN,
        "reason": ac.REASON_AMBIGUOUS,
    }


def _public_result(result: object) -> dict[str, Any]:
    """Return a secret-free submit result; tokens/artifacts never leave here."""

    to_dict = getattr(result, "to_dict", None)
    if callable(to_dict):
        data = to_dict()
        if isinstance(data, Mapping):
            return dict(data)

    if isinstance(result, Mapping):
        return {
            key: value
            for key, value in result.items()
            if key not in {"confirmation_token", "artifact_ref"}
        }

    return {
        "status": ac.STATUS_UNCERTAIN,
        "reason": ac.REASON_SUBMIT_OUTCOME_UNKNOWN,
    }


class AtsOps:
    """Thread-safe external ATS / Gupy orchestration.

    One instance owns at most one pending application, so ``prepare`` and
    ``submit`` must be served by the same instance (the API keeps a
    process-wide singleton for this reason).  An internal re-entrant lock
    serializes browser access because adapters are not guaranteed to be
    thread-safe.
    """

    def __init__(
        self,
        orchestrator: Optional[ac.ApplicationOrchestrator] = None,
        *,
        env: Optional[Mapping[str, str]] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._env = env
        self._orchestrator = orchestrator
        self._browser: Any = None

    # -- configuration ----------------------------------------------------- #
    def _source(self) -> Mapping[str, str]:
        return os.environ if self._env is None else self._env

    @property
    def enabled(self) -> bool:
        return ats_enabled(self._source())

    def _get_orchestrator(self) -> ac.ApplicationOrchestrator:
        if self._orchestrator is not None:
            return self._orchestrator
        with self._lock:
            if self._orchestrator is None:
                source = self._source()
                try:
                    browser = build_apply_browser_from_env(source)
                except LinkedInOpsUnavailable as exc:
                    raise AtsOpsUnavailable(
                        "ATS browser adapter is not available"
                    ) from exc
                self._browser = browser
                self._orchestrator = ac.ApplicationOrchestrator(
                    browser=browser, enabled=ats_enabled(source)
                )
        return self._orchestrator

    def _reset_browser(self) -> None:
        browser = self._browser
        if browser is None:
            return
        reset = getattr(browser, "reset", None)
        if callable(reset):
            try:
                reset()
            except Exception:  # noqa: BLE001 - cleanup must never break a result
                pass

    def _focus_browser(self) -> None:
        """Bring the human-gate page to the front of the shared browser."""

        browser = self._browser
        if browser is None:
            return
        getter = getattr(browser, "_page", None)
        try:
            page = getter() if callable(getter) else None
        except Exception:  # noqa: BLE001
            page = None
        bring = getattr(page, "bring_to_front", None)
        if callable(bring):
            try:
                bring()
            except Exception:  # noqa: BLE001 - best effort
                pass

    def _resolve_external_url(self, job_url: str, channel: str) -> str:
        """Resolve the real external ATS URL for a LinkedIn posting.

        LinkedIn exposes an external apply anchor whose href is a
        ``/safety/go?url=...`` redirect.  We decode that before opening the
        ATS so the browser never wastes a page on the LinkedIn shell.  When
        the control is a button (no href), click it once and capture the
        popup/same-tab navigation.  No form field is filled here.
        """

        if not _is_linkedin_url(job_url):
            return _clean_external_url(job_url)
        browser = self._browser
        if browser is None:
            return ""
        try:
            browser.goto(job_url)
            page_getter = getattr(browser, "_page", None)
            page = page_getter() if callable(page_getter) else None
        except Exception:  # noqa: BLE001 - fail closed as not found
            return ""
        if page is None:
            return ""
        try:
            info = page.evaluate(_EXTERNAL_APPLY_JS)
        except Exception:  # noqa: BLE001
            info = None
        if isinstance(info, Mapping):
            external = _external_from_href(str(info.get("href") or ""))
            if external:
                return external
        # Some postings render the control as a button; click and capture.
        try:
            locator = page.locator(
                "a:has-text('Candidatar-se'), "
                "button:has-text('Candidatar-se'), "
                "a:has-text('Apply'), button:has-text('Apply')"
            ).first
            if not locator.count():
                return ""
            with page.context.expect_page(timeout=8000) as popup_info:
                locator.click(timeout=8000)
            popup = popup_info.value
            popup.wait_for_load_state("domcontentloaded", timeout=30000)
            return _clean_external_url(popup.url)
        except Exception:  # noqa: BLE001 - try same-tab navigation
            try:
                current = str(page.url or "")
            except Exception:  # noqa: BLE001
                return ""
            if current and current.rstrip("/") != job_url.rstrip("/"):
                return _clean_external_url(current)
        return ""

    def _ats_profile(
        self, profile: Optional[Mapping[str, Any]]
    ) -> dict[str, Any]:
        """Normalize the operator profile for external ATS field shapes."""

        data = dict(profile or {})
        phone = _text(data.get("phone") or data.get("telefone"))
        if phone:
            digits = re.sub(r"\D", "", phone)
            if digits:
                if digits.startswith("55") and len(digits) >= 12:
                    data["phone"] = digits[2:]
                    data["phone_country"] = "+55"
                else:
                    data["phone"] = digits
                    country = _text(
                        data.get("phone_country")
                        or data.get("phoneCountry")
                        or data.get("country_code")
                    )
                    if country:
                        data["phone_country"] = country
                data["phone_full"] = phone
        full_name = _text(data.get("full_name") or data.get("name"))
        if full_name:
            parts = full_name.split()
            if parts and not _text(data.get("first_name")):
                data["first_name"] = parts[0]
            if len(parts) > 1 and not _text(data.get("last_name")):
                data["last_name"] = " ".join(parts[1:])
        if not _text(data.get("country")) and (
            _text(data.get("phone_country")) == "+55"
            or _text(data.get("postal_code"))
            or _text(data.get("address"))
        ):
            data["country"] = "Brazil"
        if not _text(data.get("salary_expectation")):
            contract = _text(
                data.get("contract") or data.get("tipo_contrato")
            ).lower()
            if "clt" in contract:
                fallback = _text(data.get("salary_clt"))
            elif "usd" in contract:
                fallback = _text(data.get("salary_usd"))
            else:
                fallback = _text(data.get("salary_pj"))
            if fallback:
                data["salary_expectation"] = fallback
        # The operator works remotely; this is a stable preference, not a
        # guess about a specific posting.
        data.setdefault("remote_work", "yes")
        return data

    def _cv_ref(self, cv_ref: object) -> Optional[str]:
        explicit = _text(cv_ref)
        if explicit:
            return explicit
        source = self._source()
        configured = _text(source.get(CV_PATH_ENV))
        if configured and os.path.exists(configured):
            return configured
        # The container may not have the PDF yet (entrypoint/rclone failed).
        # Materialize the default CV from the configured provider once, then
        # reuse the local file for the browser upload.
        try:
            from personal_api import build_provider

            provider = build_provider(source)
            destination = os.path.dirname(configured) or "/tmp"
            materialized = provider.materialize(None, destination)
            return str(materialized.path)
        except Exception:  # noqa: BLE001 - fall back to the configured name
            pass
        return _text(source.get(CV_FILENAME_ENV)) or None

    @staticmethod
    def _job(
        job_url: str, channel: str, external_url: str = ""
    ) -> dict[str, str]:
        # ``coerce_job`` derives the channel from the URL when it is empty.
        return {
            "url": job_url,
            "external_url": external_url,
            "channel": channel,
        }

    def _disabled_preview(self, job_url: str, channel: str) -> dict[str, Any]:
        target = ac.coerce_job(self._job(job_url, channel))
        return ac.ApplicationPreview(
            status=ac.STATUS_NEEDS_HUMAN,
            channel=target.channel,
            job_url=ac._sanitize_url(target.apply_url),
            reason=ac.REASON_FEATURE_DISABLED,
        ).to_dict()

    # -- granular browser actions (agent bridge) -------------------------- #
    def browser_read(self) -> dict[str, Any]:
        """Return a sanitized view of the current ATS page for the agent."""

        with self._lock:
            browser = self._get_browser()
            try:
                fields = list(browser.get_page_inputs() or ())
                text = str(browser.get_page_text() or "")
                url = str(browser.current_url() or "")
                title = str(browser.page_title() or "")
            except Exception:  # noqa: BLE001 - browser errors stay opaque
                raise AtsOpsUnavailable("ATS browser read failed") from None
            return {
                "ok": True,
                "url": ac._sanitize_url(url),
                "title": title[:200],
                "text": text[:5000],
                "fields": [_public_field(item) for item in fields[:80]],
            }

    def browser_action(
        self,
        action: str,
        selector: str = "",
        value: str = "",
        *,
        allow_submit: bool = False,
    ) -> dict[str, Any]:
        """Perform one explicit browser action for the conversational agent.

        The model can fill/select/click step by step, but a submit-like click
        is refused unless the operator approved it in the current turn.
        """

        name = _text(action).lower()
        target = _text(selector)[:500]
        text = _text(value)[:2000]
        if name == "read":
            return self.browser_read()
        if name not in {"click", "fill", "select", "select_dropdown", "goto"}:
            raise ValueError("unsupported browser action")
        if name != "goto" and not target:
            raise ValueError("selector is required")
        with self._lock:
            browser = self._get_browser()
            if name == "click":
                if not allow_submit:
                    label = str(getattr(browser, "element_text", lambda _s: "")(target) or "")
                    if _SUBMIT_LABEL_RE.search(label):
                        return {
                            "ok": False,
                            "error": "submit_requires_approval",
                            "label": label[:120],
                        }
                ok = bool(browser.click(target))
            elif name == "fill":
                ok = bool(browser.fill(target, text))
            elif name == "select":
                ok = bool(browser.select_radio(target, text))
            elif name == "select_dropdown":
                method = getattr(browser, "select_dropdown", None)
                if not callable(method):
                    raise AtsOpsUnavailable("dropdown action unavailable")
                ok = bool(method(target, text))
            else:  # goto
                if not text.lower().startswith(("http://", "https://")):
                    raise ValueError("invalid url")
                ok = bool(browser.goto_external(text))
            data = self.browser_read()
            data["action_ok"] = ok
            return data

    def _get_browser(self) -> Any:
        if self._browser is None:
            self._get_orchestrator()
        if self._browser is None:
            raise AtsOpsUnavailable("ATS browser adapter is not available")
        attach = getattr(self._browser, "attach_current", None)
        if callable(attach):
            try:
                attach()
            except Exception:  # noqa: BLE001 - read/action will fail closed
                pass
        return self._browser

    # -- phase 1: prepare -------------------------------------------------- #
    def prepare(
        self,
        job_url: str,
        channel: str = "",
        profile: Optional[Mapping[str, Any]] = None,
        cv_ref: Optional[str] = None,
    ) -> dict[str, Any]:
        """Open and fill the posting, stopping before submit.

        Returns a secret-free dictionary.  ``confirmation_token`` is present
        only when the result is ``preview_ready``.
        """

        url = _text(job_url)
        if not url:
            raise ValueError("job_url is required")
        if profile is None:
            profile = {}
        if not isinstance(profile, Mapping):
            raise TypeError("profile must be a mapping")

        channel_name = _text(channel)

        if not self.enabled:
            # Fail closed *without* building the browser or touching the page.
            return self._disabled_preview(url, channel_name)

        with self._lock:
            orchestrator = self._get_orchestrator()
            external_url = self._resolve_external_url(url, channel_name)
            if not external_url:
                target = ac.coerce_job(self._job(url, channel_name))
                return ac.ApplicationPreview(
                    status=ac.STATUS_NEEDS_HUMAN,
                    channel=target.channel,
                    job_url=ac._sanitize_url(target.url),
                    reason=REASON_EXTERNAL_NOT_FOUND,
                ).to_dict()
            preview = orchestrator.prepare(
                self._job(url, channel_name, external_url),
                self._ats_profile(profile),
                self._cv_ref(cv_ref),
            )
            data = _public_preview(preview)
            # Keep the page open for submit and for every human gate so the
            # operator can interact with the shared OpenCode browser instead of
            # being told to solve a form that has already been closed.
            reason = str(data.get("reason") or "")
            if (
                data.get("status") != ac.STATUS_PREVIEW_READY
                and reason not in _HUMAN_GATE_REASONS
            ):
                self._reset_browser()
            elif data.get("status") != ac.STATUS_PREVIEW_READY:
                self._focus_browser()
            return data

    # -- phase 2: submit --------------------------------------------------- #
    def submit(self, confirmation_token: Optional[str] = None) -> dict[str, Any]:
        """Consume the pending token and submit at most once.

        A missing/invalid/already-consumed token never clicks.  The token is
        excluded from the returned dictionary.
        """

        token = _text(confirmation_token)

        if not self.enabled:
            return ac.ApplicationResult(
                status=ac.STATUS_NEEDS_HUMAN,
                reason=ac.REASON_FEATURE_DISABLED,
            ).to_dict()

        with self._lock:
            orchestrator = self._get_orchestrator()
            result = orchestrator.submit(token)
            data = _public_result(result)
            self._reset_browser()
            return data
