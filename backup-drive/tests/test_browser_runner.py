"""Offline tests for the Playwright/CDP LinkedIn adapters.

No Playwright import, browser binary, network or credentials are used: every
test injects fake pages/sessions, exactly like the provider/apply tests.
"""

from __future__ import annotations

import builtins

import pytest

import browser_runner as br
import linkedin_apply as la
import linkedin_provider as lp


# --------------------------------------------------------------------------- #
# tiny fake DOM
# --------------------------------------------------------------------------- #
class FakeLocator:
    def __init__(self, elements=()):
        self.elements = list(elements)

    def count(self) -> int:
        return len(self.elements)

    @property
    def first(self):
        return FakeLocator(self.elements[:1])

    def nth(self, index: int):
        return FakeLocator([self.elements[index]])

    def locator(self, selector: str):
        found = []
        for element in self.elements:
            child = element.locator(selector)
            found.extend(child.elements)
        return FakeLocator(found)

    def inner_text(self, timeout=None) -> str:
        if not self.elements:
            return ""
        return self.elements[0].text

    def get_attribute(self, name: str):
        if not self.elements:
            return None
        return self.elements[0].attrs.get(name)

    def evaluate(self, expression: str):
        if not self.elements:
            return None
        return self.elements[0].evaluate(expression)

    def click(self, timeout=None):
        if self.elements:
            self.elements[0].clicks += 1
        return None

    def fill(self, value, timeout=None):
        self.elements[0].filled.append(value)
        return None

    def set_input_files(self, path, timeout=None):
        self.elements[0].uploads.append(path)
        return None

    def select_option(self, **kwargs):
        self.elements[0].selected_options.append(kwargs)
        return []


class FakeElement:
    def __init__(
        self,
        text: str = "",
        *,
        attrs=None,
        tag: str = "div",
        label: str = "",
        checked: bool = False,
        selected: bool = False,
        required: bool = False,
        group_required: bool = False,
        option_text: str = "",
        value: str = "",
        selectors=None,
    ):
        self.text = text
        self.attrs = dict(attrs or {})
        self.tag = tag
        self.label = label
        self.checked = checked
        self.selected = selected
        self.required = required
        self.group_required = group_required
        self.option_text = option_text
        self.value = value
        self.selectors = dict(selectors or {})
        self.clicks = 0
        self.filled: list[str] = []
        self.uploads: list[str] = []
        self.selected_options: list[dict] = []

    def locator(self, selector: str):
        return self.selectors.get(selector, FakeLocator())

    def evaluate(self, expression: str):
        expr = expression.lower()
        if "queryselectorall" in expr:
            return self.option_text
        if "closest" in expr:
            return self.group_required
        if "click" in expr:
            self.clicks += 1
            return True
        if "tagname" in expr:
            return self.tag
        if "labels" in expr:
            return self.label
        if "selected" in expr:
            return self.selected
        if "checked" in expr:
            return self.checked
        if "required" in expr:
            return self.required
        if "value" in expr:
            return self.value
        return None


class FakePage:
    def __init__(self, url: str = "", selector_map=None, *, goto_error=None):
        self.url = url
        self.selector_map = dict(selector_map or {})
        self.closed = False
        self.goto_error = goto_error
        self.navigation_timeout = None
        self.default_timeout = None
        self.waited_selectors: list[tuple[str, object, object]] = []

    def locator(self, selector: str):
        return self.selector_map.get(selector, FakeLocator())

    def wait_for_selector(self, selector: str, timeout=None, state=None):
        self.waited_selectors.append((selector, timeout, state))
        return object()

    def goto(self, url: str, wait_until=None, timeout=None):
        if self.goto_error is not None:
            raise self.goto_error
        self.url = url
        return None

    def is_closed(self) -> bool:
        return self.closed

    def set_default_navigation_timeout(self, timeout):
        self.navigation_timeout = timeout

    def set_default_timeout(self, timeout):
        self.default_timeout = timeout

    def close(self):
        self.closed = True


class FakeContext:
    def __init__(self, pages=()):
        self.pages = list(pages)
        self.new_page_calls = 0
        self.new_context_calls = 0
        self.clear_cookies_calls = 0

    def new_page(self):
        self.new_page_calls += 1
        return self.pages.pop(0)

    def new_context(self, *args, **kwargs):
        self.new_context_calls += 1
        raise AssertionError("new_context must never be used")

    def clear_cookies(self, *args, **kwargs):
        self.clear_cookies_calls += 1
        raise AssertionError("cookies must never be cleared")


class FakeBrowser:
    def __init__(self, context=None, *, contexts=None):
        if contexts is not None:
            self.contexts = list(contexts)
        else:
            self.contexts = [context]
        self.close_calls = 0
        self.clear_cookies_calls = 0

    def close(self):
        self.close_calls += 1

    def clear_cookies(self, *args, **kwargs):
        self.clear_cookies_calls += 1


class FakeSession:
    """Injected in place of :class:`CdpBrowserSession`."""

    def __init__(self, pages=()):
        self.context = FakeContext(pages)
        self.browser = FakeBrowser(self.context)
        self.disconnect_calls = 0

    def new_page(self):
        return self.context.new_page()

    def disconnect(self):
        self.disconnect_calls += 1


# --------------------------------------------------------------------------- #
# page builders
# --------------------------------------------------------------------------- #
def _card(job_id: str, title: str, company: str, location: str, *, easy_apply=True):
    # The card link doubles as the title anchor; keep text on the same element.
    link = FakeElement(text=title, attrs={"href": f"/jobs/view/{job_id}/?tracking=abc"})
    return FakeElement(
        selectors={
            br.SEARCH_CARD_LINK_SELECTOR: FakeLocator([link]),
            br.SEARCH_COMPANY_SELECTOR: FakeLocator([FakeElement(text=company)]),
            br.SEARCH_LOCATION_SELECTOR: FakeLocator([FakeElement(text=location)]),
            br.SEARCH_SALARY_SELECTOR: FakeLocator([FakeElement(text="$5,000/month")]),
            br.SEARCH_EASY_APPLY_SELECTOR: (
                FakeLocator([FakeElement(text="Easy Apply")])
                if easy_apply
                else FakeLocator()
            ),
        }
    )


def _search_page(cards):
    return FakePage(
        br.build_search_url(lp.LinkedInSearchQuery()),
        {
            br.SEARCH_CARD_SELECTOR: FakeLocator(cards),
            "body": FakeLocator([FakeElement(text="Jobs")]),
        },
    )


def _detail_page(
    url: str,
    *,
    title: str = "Python Backend Engineer",
    company: str = "Acme",
    location: str = "Remote - LATAM",
    salary: str = "$6,000/month",
    description: str = "Python FastAPI backend automation",
    easy_apply: bool = True,
):
    return FakePage(
        url,
        {
            br.DETAIL_TITLE_SELECTOR: FakeLocator([FakeElement(text=title)]),
            br.DETAIL_COMPANY_SELECTOR: FakeLocator([FakeElement(text=company)]),
            br.DETAIL_LOCATION_SELECTOR: FakeLocator([FakeElement(text=location)]),
            br.DETAIL_SALARY_SELECTOR: FakeLocator([FakeElement(text=salary)]),
            br.DETAIL_DESCRIPTION_SELECTOR: FakeLocator(
                [FakeElement(text=description)]
            ),
            br.DETAIL_EASY_APPLY_SELECTOR: (
                FakeLocator([FakeElement(text="Easy Apply")])
                if easy_apply
                else FakeLocator()
            ),
            "body": FakeLocator([FakeElement(text=description)]),
        },
    )


def _apply_page(*, url: str = "", body: str = "", modal=None):
    selector_map = {"body": FakeLocator([FakeElement(text=body)])}
    if modal is not None:
        selector_map[br.MODAL_SELECTOR] = FakeLocator([modal])
    return FakePage(url, selector_map)


# --------------------------------------------------------------------------- #
# configuration / lazy import
# --------------------------------------------------------------------------- #
def test_config_defaults_and_overrides():
    default = br.BrowserRunnerConfig.from_env({})
    assert default.cdp_url == br.DEFAULT_CDP_URL
    assert default.cdp_token == ""
    assert default.connect_timeout_ms == 15_000
    assert default.navigation_timeout_ms == 45_000
    assert default.selector_timeout_ms == 10_000
    assert default.action_timeout_ms == 15_000
    assert default.max_page_size == 25
    # User agent is deliberately not a config field: never change it.
    assert not hasattr(default, "user_agent")

    cfg = br.BrowserRunnerConfig.from_env(
        {
            "BROWSER_CDP_URL": "http://browser.internal:9223/",
            "BROWSER_CDP_TOKEN": "secret-token",
            "BROWSER_CONNECT_TIMEOUT_MS": "111",
            "BROWSER_NAVIGATION_TIMEOUT_MS": "222",
            "BROWSER_SELECTOR_TIMEOUT_MS": "333",
            "BROWSER_ACTION_TIMEOUT_MS": "444",
            "BROWSER_MAX_PAGE_SIZE": "7",
        }
    )
    assert cfg.cdp_url == "http://browser.internal:9223"
    assert cfg.cdp_token == "secret-token"
    assert cfg.connect_timeout_ms == 111
    assert cfg.navigation_timeout_ms == 222
    assert cfg.selector_timeout_ms == 333
    assert cfg.action_timeout_ms == 444
    assert cfg.max_page_size == 7


def test_config_token_falls_back_to_cdp_token_and_bad_ints():
    cfg = br.BrowserRunnerConfig.from_env(
        {
            "CDP_TOKEN": "legacy-token",
            "BROWSER_CONNECT_TIMEOUT_MS": "not-a-number",
            "BROWSER_MAX_PAGE_SIZE": "0",
        }
    )
    assert cfg.cdp_token == "legacy-token"
    assert cfg.connect_timeout_ms == 15_000
    assert cfg.max_page_size == 1


def test_playwright_import_is_lazy_and_failure_is_human_readable(monkeypatch):
    real_import = builtins.__import__

    def blocked(name, *args, **kwargs):
        if name == "playwright" or name.startswith("playwright."):
            raise ImportError("playwright not installed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocked)
    session = br.CdpBrowserSession(br.BrowserRunnerConfig())
    with pytest.raises(br.BrowserRunnerError) as info:
        _ = session.browser
    assert "could not connect" in str(info.value)
    assert "playwright" not in str(info.value).lower()


# --------------------------------------------------------------------------- #
# CDP session
# --------------------------------------------------------------------------- #
class FakePlaywrightRoot:
    def __init__(self, browser):
        self.browser = browser
        self.chromium = self
        self.connect_calls: list[dict] = []
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True
        return self

    def stop(self):
        self.stopped = True

    def connect_over_cdp(self, endpoint_url, headers=None, timeout=None):
        self.connect_calls.append(
            {"endpoint_url": endpoint_url, "headers": headers, "timeout": timeout}
        )
        return self.browser


class CrashOnNewPageContext(FakeContext):
    """Reproduces the live browser: creating a renderer crashes."""

    def new_page(self):
        self.new_page_calls += 1
        raise RuntimeError("BrowserContext.new_page: Target crashed")


class FlakyPlaywrightRoot(FakePlaywrightRoot):
    """Root whose connect raises the queued errors before succeeding."""

    def __init__(self, browser, errors=()):
        super().__init__(browser)
        self.errors = list(errors)

    def connect_over_cdp(self, endpoint_url, headers=None, timeout=None):
        self.connect_calls.append(
            {"endpoint_url": endpoint_url, "headers": headers, "timeout": timeout}
        )
        if self.errors:
            raise self.errors.pop(0)
        return self.browser


def test_session_reuses_existing_context_and_never_closes_browser():
    page = FakePage(url="https://www.linkedin.com/jobs/")
    context = FakeContext([page])
    browser = FakeBrowser(context)
    root = FakePlaywrightRoot(browser)
    session = br.CdpBrowserSession(
        br.BrowserRunnerConfig(cdp_url="http://cdp.local:9223", cdp_token="tok"),
        playwright_factory=lambda: root,
    )

    opened = session.new_page()
    assert opened is page
    assert page.navigation_timeout == 45_000
    assert page.default_timeout == 10_000
    assert session.context() is context
    assert len(browser.contexts) == 1

    assert len(root.connect_calls) == 1
    call = root.connect_calls[0]
    assert call["endpoint_url"] == "http://cdp.local:9223"
    assert call["headers"] == {"X-CDP-Token": "tok"}
    assert call["timeout"] == 15_000
    assert context.new_context_calls == 0
    assert context.clear_cookies_calls == 0
    assert browser.close_calls == 0

    session.disconnect()
    assert root.stopped is True
    assert browser.close_calls == 0
    assert context.new_context_calls == 0


def test_session_refuses_to_invent_a_context():
    browser = FakeBrowser(contexts=[])
    root = FakePlaywrightRoot(browser)
    session = br.CdpBrowserSession(playwright_factory=lambda: root)
    with pytest.raises(br.BrowserRunnerError) as info:
        _ = session.browser
    assert "no context" in str(info.value)
    assert root.stopped is True
    assert browser.close_calls == 0


def test_session_retries_once_after_attach_timeout_then_succeeds():
    page = FakePage(url="https://www.linkedin.com/jobs/")
    context = FakeContext([page])
    browser = FakeBrowser(context)
    roots: list[FlakyPlaywrightRoot] = []

    def factory():
        # First driver: connect times out.  Second driver: connects.
        errors = [TimeoutError("handshake timeout")] if not roots else []
        root = FlakyPlaywrightRoot(browser, errors)
        roots.append(root)
        return root

    session = br.CdpBrowserSession(
        br.BrowserRunnerConfig(connect_attempts=2),
        playwright_factory=factory,
    )

    assert session.browser is browser
    assert len(roots) == 2
    assert roots[0].stopped is True
    assert roots[1].stopped is False
    assert browser.close_calls == 0
    assert context.new_context_calls == 0
    assert context.clear_cookies_calls == 0

    session.disconnect()
    assert roots[1].stopped is True
    assert browser.close_calls == 0


def test_session_final_attach_timeout_is_typed_stale_reason():
    browser = FakeBrowser(FakeContext([FakePage()]))
    roots: list[FlakyPlaywrightRoot] = []

    def factory():
        root = FlakyPlaywrightRoot(browser, [TimeoutError("timeout")])
        roots.append(root)
        return root

    session = br.CdpBrowserSession(
        br.BrowserRunnerConfig(
            cdp_url="http://cdp.local:9223",
            cdp_token="super-secret-token",
            connect_attempts=2,
        ),
        playwright_factory=factory,
    )
    with pytest.raises(br.BrowserAttachError) as info:
        _ = session.browser

    error = info.value
    assert error.reason == br.ATTACH_TIMEOUT
    assert error.attempts == 2
    assert len(roots) == 2
    assert all(root.stopped for root in roots)
    assert "super-secret-token" not in str(error)
    assert "cdp.local" not in str(error)
    assert browser.close_calls == 0


def test_session_final_connect_error_is_typed():
    browser = FakeBrowser(FakeContext([FakePage()]))
    root = FlakyPlaywrightRoot(browser, [RuntimeError("boom")])

    session = br.CdpBrowserSession(
        br.BrowserRunnerConfig(connect_attempts=1),
        playwright_factory=lambda: root,
    )
    with pytest.raises(br.BrowserAttachError) as info:
        _ = session.browser
    assert info.value.reason == br.ATTACH_CONNECT_ERROR
    assert root.stopped is True


def test_new_page_falls_back_to_existing_safe_page_when_renderer_crashes():
    existing = FakePage("https://www.linkedin.com/jobs/view/4490645860/")
    context = CrashOnNewPageContext([existing])
    browser = FakeBrowser(context)
    root = FakePlaywrightRoot(browser)
    session = br.CdpBrowserSession(playwright_factory=lambda: root)

    page = session.new_page()

    assert page is existing
    # One creation attempt only; no infinite retry.
    assert context.new_page_calls == 1
    assert existing.closed is False
    assert context.new_context_calls == 0
    assert context.clear_cookies_calls == 0
    assert browser.close_calls == 0

    # Closing a borrowed page is a no-op; disconnect must not close it.
    session.close_page(existing)
    assert existing.closed is False
    session.disconnect()
    assert existing.closed is False


def test_new_page_without_safe_page_raises_renderer_unavailable():
    telegram = FakePage("https://web.telegram.org/a/")
    context = CrashOnNewPageContext([telegram])
    browser = FakeBrowser(context)
    session = br.CdpBrowserSession(
        playwright_factory=lambda: FakePlaywrightRoot(browser)
    )

    with pytest.raises(br.BrowserRendererUnavailableError) as info:
        session.new_page()
    # A later call does not retry the known-broken renderer creation.
    with pytest.raises(br.BrowserRendererUnavailableError):
        session.new_page()

    assert info.value.reason == br.RENDERER_UNAVAILABLE
    assert context.new_page_calls == 1
    assert telegram.closed is False
    assert context.new_context_calls == 0
    assert context.clear_cookies_calls == 0
    assert browser.close_calls == 0


def test_runner_reuses_existing_page_and_never_closes_it():
    existing = _detail_page("https://www.linkedin.com/jobs/view/77/")
    context = CrashOnNewPageContext([existing])
    browser = FakeBrowser(context)
    session = br.CdpBrowserSession(
        playwright_factory=lambda: FakePlaywrightRoot(browser)
    )
    runner = br.PlaywrightLinkedInRunner(session=session)

    data = runner.detail("https://www.linkedin.com/jobs/view/77/")

    assert data["title"] == "Python Backend Engineer"
    assert context.new_page_calls == 1
    assert existing.closed is False
    session.disconnect()
    # The only page available stays open for the next real run.
    assert existing.closed is False
    assert browser.close_calls == 0


def test_runner_closes_only_an_owned_page_on_exception():
    page = FakePage(
        "https://www.linkedin.com/jobs/view/1/",
        goto_error=TimeoutError("navigation timeout"),
    )
    session = FakeSession([page])
    runner = br.PlaywrightLinkedInRunner(session=session)

    with pytest.raises(br.BrowserRunnerError):
        runner.detail("https://www.linkedin.com/jobs/view/1/")

    assert page.closed is True
    assert session.browser.close_calls == 0
    assert session.context.new_context_calls == 0
    assert session.context.clear_cookies_calls == 0


# --------------------------------------------------------------------------- #
# read runner
# --------------------------------------------------------------------------- #
def test_search_and_detail_extract_data_and_close_only_pages():
    first = _detail_page(
        "https://www.linkedin.com/jobs/view/1/",
        description="Python FastAPI backend automation",
    )
    second = _detail_page(
        "https://www.linkedin.com/jobs/view/2/",
        title="Backend Engineer (Django)",
        description="Python Django LLM service",
        easy_apply=False,
    )
    search = _search_page(
        [
            _card("1", "Python Backend Engineer", "Acme", "Remote - LATAM"),
            _card("2", "Backend Engineer", "Beta", "Worldwide", easy_apply=False),
        ]
    )
    session = FakeSession([search, first, second])
    runner = br.PlaywrightLinkedInRunner(
        br.BrowserRunnerConfig(max_page_size=10), session=session
    )

    results = runner.search(lp.LinkedInSearchQuery(keywords="python", limit=5))

    assert len(results) == 2
    assert results[0]["url"] == "https://www.linkedin.com/jobs/view/1/"
    assert results[0]["title"] == "Python Backend Engineer"
    assert results[0]["company"] == "Acme"
    assert results[0]["location"] == "Remote - LATAM"
    assert results[0]["salary_text"] == "$6,000/month"
    assert results[0]["easy_apply"] is True
    assert "FastAPI" in results[0]["description"]
    assert results[0]["remote"] is True

    assert results[1]["easy_apply"] is False
    assert results[1]["remote"] is True  # "Worldwide"
    assert "Django" in results[1]["description"]

    # One page for the search + one page per job, all closed.
    assert session.context.new_page_calls == 3
    assert search.closed is True
    assert first.closed is True
    assert second.closed is True
    assert session.context.new_context_calls == 0
    assert session.context.clear_cookies_calls == 0
    assert session.browser.close_calls == 0


def test_detail_returns_normalized_dict_and_rejects_non_linkedin():
    page = _detail_page(
        "https://www.linkedin.com/jobs/view/9/",
        title="Senior Python Engineer",
        company="Gamma",
        location="Remote",
        salary="$30/hour",
        description="Python LLM automation",
    )
    session = FakeSession([page])
    runner = br.PlaywrightLinkedInRunner(session=session)

    data = runner.detail("https://www.linkedin.com/jobs/view/9/")

    assert data["url"] == "https://www.linkedin.com/jobs/view/9/"
    assert data["title"] == "Senior Python Engineer"
    assert data["company"] == "Gamma"
    assert data["salary_text"] == "$30/hour"
    assert data["remote"] is True
    assert data["easy_apply"] is True
    assert data["description"] == "Python LLM automation"
    assert page.closed is True
    assert session.browser.close_calls == 0

    with pytest.raises(br.BrowserRunnerError):
        runner.detail("https://evil.example/jobs/view/1")
    # Rejected before opening a page.
    assert session.context.new_page_calls == 1


def test_search_returns_empty_without_opening_a_page_for_zero_limit():
    session = FakeSession([])
    runner = br.PlaywrightLinkedInRunner(session=session)
    assert runner.search(lp.LinkedInSearchQuery(limit=0)) == []
    assert session.context.new_page_calls == 0


def test_search_without_detail_enrichment_uses_cards_only():
    search = _search_page(
        [_card("1", "Python Backend Engineer", "Acme", "Remote")]
    )
    session = FakeSession([search])
    runner = br.PlaywrightLinkedInRunner(session=session, enrich_details=False)
    results = runner.search(lp.LinkedInSearchQuery(limit=3))
    assert results == [
        {
            "url": "https://www.linkedin.com/jobs/view/1/",
            "title": "Python Backend Engineer",
            "company": "Acme",
            "location": "Remote",
            "remote": True,
            "salary_text": "$5,000/month",
            "easy_apply": True,
        }
    ]
    assert session.context.new_page_calls == 1


def test_search_detects_login_wall_without_dumping_dom():
    login_page = FakePage(
        "https://www.linkedin.com/login",
        {br.LOGIN_SELECTOR: FakeLocator([FakeElement(tag="input")])},
    )
    session = FakeSession([login_page])
    runner = br.PlaywrightLinkedInRunner(session=session)
    with pytest.raises(br.BrowserNeedsHumanError) as info:
        runner.search(lp.LinkedInSearchQuery(limit=5))
    assert info.value.reason == br.REASON_LOGIN
    assert "needs human" in str(info.value)
    assert login_page.closed is True


def test_build_search_url_encodes_filters():
    query = lp.LinkedInSearchQuery(
        keywords="python backend", geo="Europe", easy_apply=True, remote=True
    )
    url = br.build_search_url(query)
    assert url.startswith("https://www.linkedin.com/jobs/search/?")
    assert "keywords=python+backend" in url
    assert "location=Europe" in url
    assert "f_AL=true" in url
    assert "f_WT=2" in url


def test_adapters_satisfy_existing_protocols():
    session = FakeSession([])
    assert isinstance(br.PlaywrightLinkedInRunner(session=session), lp.LinkedInBrowserRunner)
    assert isinstance(br.PlaywrightApplyBrowser(_apply_page()), la.ApplyBrowser)


# --------------------------------------------------------------------------- #
# apply browser
# --------------------------------------------------------------------------- #
def _modal_with_inputs(*elements, selector_map=None):
    selectors = {br.INPUT_SELECTOR: FakeLocator(elements)}
    selectors.update(selector_map or {})
    return FakeElement(tag="div", selectors=selectors)


def test_get_modal_text_prefers_modal_and_caps_length():
    modal = FakeElement(text="Step 1 of 3  Review your application")
    page = _apply_page(url="https://www.linkedin.com/jobs/view/1/", body="body", modal=modal)
    browser = br.PlaywrightApplyBrowser(page)
    assert browser.get_modal_text() == "Step 1 of 3 Review your application"

    modal.text = "x" * (br.MAX_MODAL_TEXT_CHARS + 50)
    assert len(browser.get_modal_text()) == br.MAX_MODAL_TEXT_CHARS


def test_get_inputs_normalizes_text_select_and_radio_groups():
    first_name = FakeElement(
        tag="input",
        attrs={"name": "first_name", "id": "first-name", "type": "text", "required": ""},
        label="First name",
        required=True,
    )
    country = FakeElement(
        tag="select",
        attrs={"name": "country", "id": "country"},
        label="Country",
        selectors={
            "option": FakeLocator(
                [
                    FakeElement(tag="option", text="Brazil", attrs={"value": "BR"}, selected=True),
                    FakeElement(tag="option", text="Portugal", attrs={"value": "PT"}),
                ]
            )
        },
    )
    radio_selector = "input[type='radio'][name=\"resume\"]"
    resume_a = FakeElement(
        tag="input",
        attrs={"name": "resume", "type": "radio", "value": "cv-a.pdf"},
        label="CV A",
        checked=True,
    )
    resume_b = FakeElement(
        tag="input",
        attrs={"name": "resume", "type": "radio", "value": "cv-b.pdf"},
        label="CV B",
    )
    modal = _modal_with_inputs(
        first_name,
        country,
        resume_a,
        resume_b,
        selector_map={radio_selector: FakeLocator([resume_a, resume_b])},
    )
    page = _apply_page(url="https://www.linkedin.com/jobs/view/1/", modal=modal)
    browser = br.PlaywrightApplyBrowser(page)

    fields = list(browser.get_inputs())

    assert [field["name"] for field in fields] == ["first_name", "country", "resume"]
    assert fields[0]["type"] == "text"
    assert fields[0]["required"] is True
    assert fields[0]["selector"] == "#first-name"
    assert fields[0]["label"] == "First name"

    assert fields[1]["type"] == "select"
    assert fields[1]["selector"] == "#country"
    assert [option["value"] for option in fields[1]["options"]] == ["BR", "PT"]
    assert fields[1]["options"][0]["selected"] is True

    assert fields[2]["type"] == "radio"
    assert fields[2]["selector"] == radio_selector
    assert [option["value"] for option in fields[2]["options"]] == [
        "cv-a.pdf",
        "cv-b.pdf",
    ]
    assert fields[2]["options"][0]["selected"] is True
    assert fields[2]["value"] == "cv-a.pdf"


def test_radio_group_reads_visible_yes_no_and_group_required():
    selector = "input[type='radio'][name=\"radio-group-q\"]"
    yes = FakeElement(
        tag="input",
        attrs={"name": "radio-group-q", "type": "radio", "value": ""},
        label="Have you built n8n workflows?",
        option_text="Yes",
        group_required=True,
    )
    no = FakeElement(
        tag="input",
        attrs={"name": "radio-group-q", "type": "radio", "value": ""},
        label="Have you built n8n workflows?",
        option_text="No",
        group_required=True,
    )
    modal = _modal_with_inputs(
        yes, no, selector_map={selector: FakeLocator([yes, no])}
    )
    page = _apply_page(url="https://www.linkedin.com/jobs/view/1/", modal=modal)
    page.selector_map[selector] = FakeLocator([yes, no])
    browser = br.PlaywrightApplyBrowser(page)

    fields = list(browser.get_inputs())

    assert len(fields) == 1
    assert fields[0]["required"] is True
    assert [option["label"] for option in fields[0]["options"]] == ["Yes", "No"]
    assert [option["value"] for option in fields[0]["options"]] == ["Yes", "No"]

    assert browser.select_radio(selector, "Yes") is True
    assert yes.clicks == 1
    assert no.clicks == 0


def test_fill_select_radio_and_upload_primitives():
    text_selector = "[name=\"first_name\"]"
    radio_selector = "input[type='radio'][name=\"resume\"]"
    select_selector = "#country"
    file_selector = "input[type='file'][name=\"resume\"]"

    text_input = FakeElement(tag="input", attrs={"name": "first_name", "type": "text"})
    radio_a = FakeElement(tag="input", attrs={"name": "resume", "type": "radio", "value": "cv-a.pdf"})
    radio_b = FakeElement(tag="input", attrs={"name": "resume", "type": "radio", "value": "cv-b.pdf"})
    select = FakeElement(tag="select", attrs={"id": "country", "name": "country"})
    file_input = FakeElement(tag="input", attrs={"type": "file", "name": "resume"})

    page = _apply_page(url="https://www.linkedin.com/jobs/view/1/")
    page.selector_map[text_selector] = FakeLocator([text_input])
    page.selector_map[radio_selector] = FakeLocator([radio_a, radio_b])
    page.selector_map[select_selector] = FakeLocator([select])
    page.selector_map[file_selector] = FakeLocator([file_input])
    browser = br.PlaywrightApplyBrowser(page)

    assert browser.fill(text_selector, "Ada") is True
    assert text_input.filled == ["Ada"]

    assert browser.select_radio(radio_selector, "cv-b.pdf") is True
    assert radio_a.clicks == 0
    assert radio_b.clicks == 1

    assert browser.select_radio(select_selector, "BR") is True
    assert select.selected_options == [{"label": "BR"}]

    assert browser.upload_file(file_selector, "/tmp/cv.pdf") is True
    assert file_input.uploads == ["/tmp/cv.pdf"]

    missing = "[name=\"missing\"]"
    assert browser.fill(missing, "x") is False
    assert browser.upload_file(missing, "/tmp/cv.pdf") is False
    assert browser.click(missing) is False


def test_click_stops_on_captcha_text_and_does_not_click():
    button = FakeElement(text="Easy Apply")
    page = _apply_page(
        url="https://www.linkedin.com/jobs/view/1/",
        body="Please complete the CAPTCHA to continue",
    )
    page.selector_map["button.jobs-apply-button"] = FakeLocator([button])
    browser = br.PlaywrightApplyBrowser(page)

    with pytest.raises(br.BrowserNeedsHumanError) as info:
        browser.click("button.jobs-apply-button")
    assert info.value.reason == br.REASON_CAPTCHA
    assert button.clicks == 0


def test_click_ignores_footer_sign_in_but_blocks_login_url():
    button = FakeElement(text="Easy Apply")
    page = _apply_page(
        url="https://www.linkedin.com/jobs/view/1/",
        body="About us ... Sign in ...",
    )
    page.selector_map["button.jobs-apply-button"] = FakeLocator([button])
    browser = br.PlaywrightApplyBrowser(page)
    assert browser.click("button.jobs-apply-button") is True
    assert button.clicks == 1

    login = _apply_page(url="https://www.linkedin.com/login", body="Sign in")
    assert br.PlaywrightApplyBrowser(login).detect_blocker() == br.REASON_LOGIN


def test_goto_uses_session_page_and_closes_only_that_page():
    page = FakePage(url="")
    session = FakeSession([page])
    browser = br.PlaywrightApplyBrowser(session=session)

    assert browser.goto("https://www.linkedin.com/jobs/view/1/") is True
    assert page.url == "https://www.linkedin.com/jobs/view/1/"
    assert browser.current_url() == "https://www.linkedin.com/jobs/view/1/"

    browser.close()
    assert page.closed is True
    assert session.browser.close_calls == 0
    assert session.context.new_context_calls == 0
    assert session.context.clear_cookies_calls == 0


def test_apply_page_session_closes_owned_page_on_exception():
    page = FakePage(url="https://www.linkedin.com/jobs/view/1/")
    session = FakeSession([page])
    browser = br.PlaywrightApplyBrowser(session=session)

    with pytest.raises(RuntimeError):
        with browser.page_session() as leased:
            assert leased is page
            raise RuntimeError("boom")

    assert page.closed is True
    assert session.browser.close_calls == 0
    assert session.context.new_context_calls == 0
    assert session.context.clear_cookies_calls == 0


def test_apply_browser_leases_existing_page_and_never_closes_it():
    existing = FakePage("https://www.linkedin.com/jobs/view/4490645860/")
    context = CrashOnNewPageContext([existing])
    browser_fake = FakeBrowser(context)
    session = br.CdpBrowserSession(
        playwright_factory=lambda: FakePlaywrightRoot(browser_fake)
    )
    browser = br.PlaywrightApplyBrowser(session=session)

    assert browser.goto("https://www.linkedin.com/jobs/view/1/") is True
    assert existing.url == "https://www.linkedin.com/jobs/view/1/"
    # A second prepare reuses the same borrowed lease (no new tab attempt).
    assert browser.goto("https://www.linkedin.com/jobs/view/2/") is True
    assert existing.closed is False

    browser.close()
    assert existing.closed is False
    session.disconnect()
    assert existing.closed is False
    assert context.new_page_calls == 1  # one bounded attempt, then reuse
    assert context.new_context_calls == 0
    assert context.clear_cookies_calls == 0
    assert browser_fake.close_calls == 0


def test_apply_goto_failure_never_closes_borrowed_page():
    existing = FakePage(
        "https://www.linkedin.com/jobs/view/4490645860/",
        goto_error=TimeoutError("navigation timeout"),
    )
    context = CrashOnNewPageContext([existing])
    browser_fake = FakeBrowser(context)
    session = br.CdpBrowserSession(
        playwright_factory=lambda: FakePlaywrightRoot(browser_fake)
    )
    browser = br.PlaywrightApplyBrowser(session=session)

    with pytest.raises(br.BrowserRunnerError):
        browser.goto("https://www.linkedin.com/jobs/view/1/")

    assert existing.closed is False
    assert browser_fake.close_calls == 0
    assert context.new_context_calls == 0
    assert context.clear_cookies_calls == 0


def test_apply_browser_does_not_close_an_external_page():
    page = _apply_page(url="https://www.linkedin.com/jobs/view/1/")
    browser = br.PlaywrightApplyBrowser(page)
    browser.close()
    assert page.closed is False


def test_goto_rejects_non_linkedin_urls():
    browser = br.PlaywrightApplyBrowser(_apply_page())
    with pytest.raises(br.BrowserRunnerError):
        browser.goto("https://example.com/jobs/view/1")


def test_click_apply_waits_for_spa_button_before_lookup():
    button = FakeElement(text="Candidatura simplificada")
    page = _apply_page(url="https://www.linkedin.com/jobs/view/1/")
    page.selector_map["button.jobs-apply-button"] = FakeLocator([button])
    browser = br.PlaywrightApplyBrowser(page)

    assert browser.click("button.jobs-apply-button") is True
    assert page.waited_selectors
    assert page.waited_selectors[0][0] == br._APPLY_WAIT_SELECTOR
    assert button.clicks == 1


def test_click_non_apply_does_not_wait_for_apply_button():
    button = FakeElement(text="Avançar")
    page = _apply_page(url="https://www.linkedin.com/jobs/view/1/")
    page.selector_map["button.next"] = FakeLocator([button])
    browser = br.PlaywrightApplyBrowser(page)

    assert browser.click("button.next") is True
    assert page.waited_selectors == []
    assert button.clicks == 1


def test_upload_resume_prefers_direct_file_input():
    file_input = FakeElement(tag="input")
    page = _apply_page(url="https://www.linkedin.com/jobs/view/1/")
    page.selector_map["input[type='file']"] = FakeLocator([file_input])
    browser = br.PlaywrightApplyBrowser(page)

    assert browser.upload_resume("/tmp/cv.pdf") is True
    assert file_input.uploads == ["/tmp/cv.pdf"]


def test_search_url_uses_recent_posted_window():
    query = br.build_search_url(
        type(
            "Q",
            (),
            {
                "keywords": "python backend",
                "geo": "",
                "easy_apply": False,
                "remote": True,
                "posted_within_days": 7,
            },
        )()
    )

    assert "f_TPR=r604800" in query
    assert "f_WT=2" in query


# --------------------------------------------------------------------------- #
# external ATS navigation (async adapter only)
# --------------------------------------------------------------------------- #
def test_goto_external_allows_http_ats_but_goto_keeps_linkedin_guard():
    page = FakePage(url="https://www.linkedin.com/jobs/view/1/")
    browser = br.PlaywrightApplyBrowser(page)

    assert browser.goto_external("https://acme.gupy.io/jobs/123") is True
    assert page.url == "https://acme.gupy.io/jobs/123"

    with pytest.raises(br.BrowserRunnerError):
        browser.goto("https://acme.gupy.io/jobs/123")
    with pytest.raises(br.BrowserRunnerError):
        browser.goto_external("javascript:alert(1)")
    with pytest.raises(br.BrowserRunnerError):
        browser.goto_external("file:///etc/passwd")


def test_get_page_text_and_inputs_bypass_first_dialog_scope():
    email = FakeElement(
        tag="input",
        attrs={"name": "email", "type": "email", "id": "email"},
        label="Email",
    )
    body = FakeElement(text="Please verify that you are human")
    cookie_modal = FakeElement(text="We use cookies")
    page = FakePage(
        url="https://acme.inhire.app/vagas/1",
        selector_map={
            "body": FakeLocator([body]),
            br.INPUT_SELECTOR: FakeLocator([email]),
            br.MODAL_SELECTOR: FakeLocator([cookie_modal]),
        },
    )
    browser = br.PlaywrightApplyBrowser(page)

    assert "verify that you are human" in browser.get_page_text().lower()
    fields = list(browser.get_page_inputs())
    assert [field["name"] for field in fields] == ["email"]


def test_has_selector_probes_current_page():
    page = FakePage(
        url="https://acme.inhire.app/vagas/1",
        selector_map={"iframe[src*='turnstile']": FakeLocator([FakeElement(tag="iframe")])},
    )
    browser = br.PlaywrightApplyBrowser(page)

    assert browser.has_selector("iframe[src*='turnstile']") is True
    assert browser.has_selector("iframe[src*='missing']") is False


class _InterceptedLocator(FakeLocator):
    def __init__(self, elements=(), *, evaluate_result=True):
        super().__init__(elements)
        self.evaluate_result = evaluate_result
        self.dom_clicks = 0

    @property
    def first(self):
        return self

    def click(self, timeout=None):
        raise RuntimeError("iframe intercepts pointer events")

    def evaluate(self, expression):
        if "el.click" in expression:
            self.dom_clicks += 1
            return self.evaluate_result
        return super().evaluate(expression)


def test_click_falls_back_to_dom_click_when_overlay_intercepts():
    selector = "button:has-text('Continue registration')"
    locator = _InterceptedLocator([FakeElement(tag="button")])
    page = FakePage(
        url="https://agtaxtech.inhire.app/vagas/1",
        selector_map={selector: locator},
    )
    browser = br.PlaywrightApplyBrowser(page)

    assert browser.click(selector) is True
    assert locator.dom_clicks == 1


def test_click_dom_fallback_refuses_disabled_button():
    selector = "button:has-text('Continue registration')"
    locator = _InterceptedLocator(
        [FakeElement(tag="button")], evaluate_result=False
    )
    page = FakePage(
        url="https://agtaxtech.inhire.app/vagas/1",
        selector_map={selector: locator},
    )
    browser = br.PlaywrightApplyBrowser(page)

    assert browser.click(selector) is False
    assert locator.dom_clicks == 1
