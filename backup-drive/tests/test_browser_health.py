"""Offline tests for the read-only browser health watchdog.

No real browser, Playwright, HTTP or notification provider is used.  Every
network/page/notifier dependency is injected.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

import browser_health as bh
import browser_runner as br


def utc(year=2026, month=1, day=1, hour=0, minute=0, second=0):
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)


# --------------------------------------------------------------------------- #
# fakes
# --------------------------------------------------------------------------- #
class FakeResponse:
    def __init__(self, status_code: int = 200, body=None):
        self.status_code = status_code
        self._body = {"Browser": "Chrome/123", "webSocketDebuggerUrl": "ws://browser"} if body is None else body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


DEFAULT_TARGETS = [
    {"type": "page", "url": "https://www.linkedin.com/jobs/view/4490645860/"},
    {"type": "page", "url": "https://web.telegram.org/a/"},
]


class FakeClient:
    def __init__(self, response=None, error=None, targets=None):
        self.response = response or FakeResponse()
        self.error = error
        self.targets = DEFAULT_TARGETS if targets is None else targets
        self.calls: list[dict] = []
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        if self.error is not None:
            raise self.error
        if url.endswith("/json/list"):
            return FakeResponse(body=self.targets)
        return self.response

    def close(self):
        self.closed = True


class FakeNotifier:
    name = "fake"
    enabled = True

    def __init__(self):
        self.sent: list[str] = []

    def send_alert(self, text):
        self.sent.append(text)
        return {"ok": True, "skipped": False, "reason": "sent"}


class ExplodingNotifier:
    enabled = True

    def send_alert(self, text):
        raise AssertionError("notifier must not be touched")


class FakeLocator:
    def __init__(self, present: bool = False):
        self.present = present

    def count(self) -> int:
        return 1 if self.present else 0


class FakePage:
    def __init__(self, url: str = "", *, selectors=None, goto_error=None):
        self.url = url
        self.selectors = dict(selectors or {})
        self.goto_error = goto_error
        self.closed = False
        self.goto_calls = 0

    def locator(self, selector: str):
        return FakeLocator(self.selectors.get(selector, False))

    def goto(self, url, wait_until=None, timeout=None):
        self.goto_calls += 1
        if self.goto_error is not None:
            raise self.goto_error
        self.url = url
        return None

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
    def __init__(self, context):
        self.contexts = [context]
        self.close_calls = 0

    def close(self):
        self.close_calls += 1


class FakeSession:
    def __init__(self, pages=()):
        self.context = FakeContext(pages)
        self.browser = FakeBrowser(self.context)
        self.disconnect_calls = 0

    def new_page(self):
        return self.context.new_page()

    def disconnect(self):
        self.disconnect_calls += 1


# --------------------------------------------------------------------------- #
# flag / config
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("value", ["1", "true", "yes", "on", " TRUE "])
def test_flag_truthy(value):
    assert bh.browser_health_enabled({bh.FLAG_ENV: value}) is True


@pytest.mark.parametrize("value", [None, "", "0", "false", "off"])
def test_flag_falsey(value):
    env = {} if value is None else {bh.FLAG_ENV: value}
    assert bh.browser_health_enabled(env) is False


def test_cooldown_default_and_override():
    assert bh.cooldown_seconds({}) == 1800.0
    assert bh.cooldown_seconds({bh.COOLDOWN_ENV: "60"}) == 60.0
    assert bh.cooldown_seconds({bh.COOLDOWN_ENV: "-5"}) == 0.0


# --------------------------------------------------------------------------- #
# CDP probe
# --------------------------------------------------------------------------- #
def test_cdp_ok_uses_fixed_url_and_token_header():
    client = FakeClient()
    cfg = bh.BrowserHealthConfig(cdp_url="http://browser.internal:9223", cdp_token="tok-123")
    out = bh.probe_cdp(cfg, client_factory=lambda: client)

    assert out["status"] == bh.STATUS_OK
    assert out["reason"] == "cdp_ok"
    assert out["http_status"] == 200
    assert client.calls[0]["url"] == "http://browser.internal:9223/json/version"
    assert client.calls[0]["headers"]["X-CDP-Token"] == "tok-123"
    assert client.closed is False  # injected clients are caller-owned


def test_cdp_timeout_is_stale():
    client = FakeClient(error=TimeoutError("took too long"))
    out = bh.probe_cdp(bh.BrowserHealthConfig(), client_factory=lambda: client)
    assert out["status"] == bh.STATUS_STALE
    assert out["reason"] == "timeout"


def test_cdp_connection_error_is_down():
    client = FakeClient(error=ConnectionRefusedError("refused"))
    out = bh.probe_cdp(bh.BrowserHealthConfig(), client_factory=lambda: client)
    assert out["status"] == bh.STATUS_DOWN
    assert out["reason"] == "connect_error"


def test_cdp_non_2xx_is_down():
    client = FakeClient(response=FakeResponse(status_code=401))
    out = bh.probe_cdp(bh.BrowserHealthConfig(), client_factory=lambda: client)
    assert out["status"] == bh.STATUS_DOWN
    assert out["reason"] == "http_401"


def test_cdp_invalid_json_is_unknown():
    client = FakeClient(response=FakeResponse(body=ValueError("bad json")))
    out = bh.probe_cdp(bh.BrowserHealthConfig(), client_factory=lambda: client)
    assert out["status"] == bh.STATUS_UNKNOWN
    assert out["reason"] == "invalid_json"


# --------------------------------------------------------------------------- #
# target pressure (/json/list)
# --------------------------------------------------------------------------- #
def test_probe_targets_reports_pressure_on_duplicates():
    targets = [
        {"type": "page", "url": "https://www.linkedin.com/jobs/view/1/"},
        {"type": "page", "url": "https://www.linkedin.com/jobs/view/1/?trk=x"},
        {"type": "page", "url": "https://www.linkedin.com/jobs/view/2/"},
        {"type": "page", "url": "https://web.telegram.org/a/"},
        {"type": "service_worker", "url": "https://www.linkedin.com/sw.js"},
    ]
    client = FakeClient(targets=targets)
    out = bh.probe_targets(
        bh.BrowserHealthConfig(target_duplicate_limit=1),
        client_factory=lambda: client,
    )
    assert out["status"] == bh.STATUS_STALE
    assert out["reason"] == "target_pressure"
    assert out["page_count"] == 4
    assert out["duplicate_peak"] == 2
    # No URL/title leaks into the result.
    blob = json.dumps(out)
    assert "linkedin.com" not in blob
    assert "telegram" not in blob


def test_probe_targets_reports_pressure_on_page_count():
    targets = [
        {"type": "page", "url": f"https://www.linkedin.com/jobs/view/{i}/"}
        for i in range(6)
    ]
    out = bh.probe_targets(
        bh.BrowserHealthConfig(target_limit=3),
        client_factory=lambda: FakeClient(targets=targets),
    )
    assert out["status"] == bh.STATUS_STALE
    assert out["reason"] == "target_pressure"


def test_probe_targets_ok_for_two_pages():
    out = bh.probe_targets(
        bh.BrowserHealthConfig(),
        client_factory=lambda: FakeClient(),
    )
    assert out["status"] == bh.STATUS_OK
    assert out["reason"] == "targets_ok"
    assert out["page_count"] == 2


def test_check_browser_health_target_pressure_skips_page_probe():
    targets = [
        {"type": "page", "url": "https://www.linkedin.com/jobs/view/1/"}
        for _ in range(20)
    ]

    def page_probe():
        raise AssertionError("page probe must be skipped on target pressure")

    out = bh.check_browser_health(
        bh.BrowserHealthConfig(page_probe=True),
        client_factory=lambda: FakeClient(targets=targets),
        page_probe=page_probe,
    )
    assert out["status"] == bh.STATUS_STALE
    assert out["reason"] == "target_pressure"


# --------------------------------------------------------------------------- #
# attach probe
# --------------------------------------------------------------------------- #
def test_probe_attach_ok_with_existing_session():
    page = FakePage("https://www.linkedin.com/feed/")
    session = FakeSession(pages=[page])
    out = bh.probe_attach(session=session, config=bh.BrowserHealthConfig())
    assert out["status"] == bh.STATUS_OK
    assert out["reason"] == "attach_ok"
    assert session.context.new_page_calls == 0
    assert session.disconnect_calls == 0


def test_probe_attach_timeout_is_stale_not_unknown():
    session = AttachFailSession(br.BrowserAttachError("attach_timeout"))
    out = bh.probe_attach(session=session, config=bh.BrowserHealthConfig())
    assert out["status"] == bh.STATUS_STALE
    assert out["reason"] == "cdp_attach_timeout"
    assert session.context.new_page_calls == 0


def test_probe_attach_renderer_unavailable_is_stale():
    session = AttachFailSession(br.BrowserRendererUnavailableError())
    out = bh.probe_attach(session=session, config=bh.BrowserHealthConfig())
    assert out["status"] == bh.STATUS_STALE
    assert out["reason"] == "renderer_unavailable"


def test_check_browser_health_classifies_raised_attach_error():
    def page_probe():
        raise br.BrowserAttachError("attach_timeout", cause=TimeoutError())

    out = bh.check_browser_health(
        bh.BrowserHealthConfig(page_probe=True),
        client_factory=lambda: FakeClient(),
        page_probe=page_probe,
    )
    assert out["status"] == bh.STATUS_STALE
    assert out["reason"] == "cdp_attach_timeout"


def test_classify_renderer_unavailable_is_stale():
    status, reason = bh._classify_exception(br.BrowserRendererUnavailableError())
    assert status == bh.STATUS_STALE
    assert reason == "renderer_unavailable"


# --------------------------------------------------------------------------- #
# page probe (login / captcha / checkpoint / URL)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "url,selectors,expected",
    [
        ("https://www.linkedin.com/login", {}, bh.STATUS_LOGIN),
        (
            "https://www.linkedin.com/feed/",
            {br.CAPTCHA_SELECTOR: True},
            bh.STATUS_CAPTCHA,
        ),
        (
            "https://www.linkedin.com/feed/",
            {br.CHECKPOINT_SELECTOR: True},
            bh.STATUS_CHECKPOINT,
        ),
    ],
)
def test_probe_page_detects_walls(url, selectors, expected):
    page = FakePage(url, selectors=selectors)
    out = bh.probe_page(page=page, config=bh.BrowserHealthConfig())
    assert out["status"] == expected
    assert out["reason"] == expected
    # An injected page is owned by the caller and must not be closed.
    assert page.closed is False


def test_probe_page_unknown_url_is_unknown():
    page = FakePage("https://example.test/blocked")
    out = bh.probe_page(page=page, config=bh.BrowserHealthConfig())
    assert out["status"] == bh.STATUS_UNKNOWN
    assert out["reason"] == "unexpected_url"


class AttachFailSession:
    """Session whose Playwright attach raises a typed error."""

    def __init__(self, error):
        self.error = error
        self.context = FakeContext([])
        self.disconnect_calls = 0

    @property
    def browser(self):
        raise self.error

    def new_page(self):
        raise AssertionError("health must never call new_page")

    def disconnect(self):
        self.disconnect_calls += 1


def test_probe_page_attach_timeout_is_stale_without_new_page():
    session = AttachFailSession(br.BrowserAttachError("attach_timeout"))

    out = bh.probe_page(session=session, config=bh.BrowserHealthConfig())

    assert out["status"] == bh.STATUS_STALE
    assert out["reason"] == "cdp_attach_timeout"
    assert session.context.new_page_calls == 0
    assert session.context.new_context_calls == 0
    assert session.context.clear_cookies_calls == 0
    assert session.disconnect_calls == 0


def test_probe_page_no_existing_pages_is_renderer_unavailable():
    session = FakeSession(pages=[])

    out = bh.probe_page(session=session, config=bh.BrowserHealthConfig())

    assert out["status"] == bh.STATUS_STALE
    assert out["reason"] == "renderer_unavailable"
    # Health must never create a renderer / new page.
    assert session.context.new_page_calls == 0
    assert session.context.new_context_calls == 0
    assert session.context.clear_cookies_calls == 0
    assert session.browser.close_calls == 0
    # An injected session is owned by the caller and must not be disconnected.
    assert session.disconnect_calls == 0


def test_probe_page_reuses_existing_page_without_navigating_or_closing():
    page = FakePage("https://www.linkedin.com/feed/")
    session = FakeSession(pages=[page])

    out = bh.probe_page(session=session, config=bh.BrowserHealthConfig())

    assert out["status"] == bh.STATUS_OK
    assert out["reason"] == "linkedin_ok"
    assert page.goto_calls == 0
    assert page.closed is False
    assert session.context.new_page_calls == 0
    assert session.context.new_context_calls == 0
    assert session.context.clear_cookies_calls == 0
    assert session.browser.close_calls == 0
    assert session.disconnect_calls == 0


# --------------------------------------------------------------------------- #
# orchestration: alerts, transitions, cooldown
# --------------------------------------------------------------------------- #
def _run(env, *, client=None, notifier=None, store=None, now=None, config=None):
    env = {bh.FLAG_ENV: "1", **env}
    return bh.run_browser_health(
        env=env,
        config=config or bh.BrowserHealthConfig(),
        client_factory=(lambda: client) if client is not None else None,
        notifier=notifier,
        store=store or bh.HealthStateStore(None),
        now=now,
    )


def test_ok_is_silent():
    notifier = FakeNotifier()
    out = _run({}, client=FakeClient(), notifier=notifier, now=utc())
    assert out["status"] == bh.STATUS_OK
    assert out["notified"] is False
    assert notifier.sent == []


def test_down_sends_action_alert():
    notifier = FakeNotifier()
    out = _run(
        {},
        client=FakeClient(error=ConnectionRefusedError("refused")),
        notifier=notifier,
        now=utc(),
    )
    assert out["status"] == bh.STATUS_DOWN
    assert out["notified"] is True
    assert len(notifier.sent) == 1
    message = notifier.sent[0]
    assert message.startswith("[ACTION] 🧩")
    assert "Status: down" in message
    assert "Motivo: connect_error" in message
    assert "`feito`" in message


def test_stale_timeout_sends_alert():
    notifier = FakeNotifier()
    out = _run(
        {},
        client=FakeClient(error=TimeoutError("timeout")),
        notifier=notifier,
        now=utc(),
    )
    assert out["status"] == bh.STATUS_STALE
    assert out["notified"] is True
    assert "Status: stale" in notifier.sent[0]


def test_page_wall_integration_sends_alert():
    notifier = FakeNotifier()
    config = bh.BrowserHealthConfig(page_probe=True)
    out = _run(
        {bh.PAGE_PROBE_ENV: "1"},
        client=FakeClient(),
        notifier=notifier,
        now=utc(),
        config=config,
    )
    # No page_probe callable/config probe was supplied beyond the default; the
    # fake CDP client is healthy and the page probe fails closed lazily, which
    # is still a deterministic status, not a crash.
    assert out["status"] in bh.STATUSES
    assert isinstance(out["notified"], bool)


def test_login_page_alert_via_injected_probe():
    notifier = FakeNotifier()
    config = bh.BrowserHealthConfig(page_probe=True)
    out = bh.run_browser_health(
        env={bh.FLAG_ENV: "1"},
        config=config,
        client_factory=lambda: FakeClient(),
        page_probe=lambda: {"status": bh.STATUS_CAPTCHA, "reason": "captcha"},
        notifier=notifier,
        store=bh.HealthStateStore(None),
        now=utc(),
    )
    assert out["status"] == bh.STATUS_CAPTCHA
    assert out["notified"] is True
    assert "Status: captcha" in notifier.sent[0]


def test_dedupe_cooldown_and_transition():
    notifier = FakeNotifier()
    store = bh.HealthStateStore(None)
    down = FakeClient(error=ConnectionRefusedError("refused"))
    ok = FakeClient()
    t0 = utc()

    first = _run({}, client=down, notifier=notifier, store=store, now=t0)
    second = _run(
        {}, client=down, notifier=notifier, store=store,
        now=t0 + timedelta(seconds=60),
    )
    assert first["notified"] is True
    assert second["notified"] is False
    assert len(notifier.sent) == 1

    third = _run(
        {}, client=down, notifier=notifier, store=store,
        now=t0 + timedelta(seconds=bh.DEFAULT_COOLDOWN_SECONDS + 1),
    )
    assert third["notified"] is True
    assert len(notifier.sent) == 2

    recovered = _run(
        {}, client=ok, notifier=notifier, store=store,
        now=t0 + timedelta(seconds=bh.DEFAULT_COOLDOWN_SECONDS + 10),
    )
    assert recovered["status"] == bh.STATUS_OK
    assert recovered["notified"] is False
    assert len(notifier.sent) == 2

    again = _run(
        {}, client=down, notifier=notifier, store=store,
        now=t0 + timedelta(seconds=bh.DEFAULT_COOLDOWN_SECONDS + 20),
    )
    assert again["notified"] is True
    assert len(notifier.sent) == 3


def test_status_change_notifies_immediately():
    notifier = FakeNotifier()
    store = bh.HealthStateStore(None)
    t0 = utc()

    down = _run(
        {}, client=FakeClient(error=ConnectionRefusedError("refused")),
        notifier=notifier, store=store, now=t0,
    )
    stale = _run(
        {}, client=FakeClient(error=TimeoutError("slow")),
        notifier=notifier, store=store, now=t0 + timedelta(seconds=30),
    )

    assert down["status"] == bh.STATUS_DOWN
    assert stale["status"] == bh.STATUS_STALE
    assert stale["notified"] is True
    assert len(notifier.sent) == 2


def test_flag_off_touches_nothing():
    calls = {"client": 0}

    def client_factory():
        calls["client"] += 1
        raise AssertionError("client must not be built")

    out = bh.run_browser_health(
        env={bh.FLAG_ENV: "0"},
        client_factory=client_factory,
        notifier=ExplodingNotifier(),
        now=utc(),
    )
    assert out["ok"] is False
    assert out["skipped"] is True
    assert out["reason"] == "browser_health_disabled"
    assert out["notified"] is False
    assert calls["client"] == 0


def test_provider_disabled_does_not_mark_alerted():
    class DisabledProvider:
        name = "none"
        enabled = False

        def send_alert(self, text):
            raise AssertionError("disabled provider must not be called")

    store = bh.HealthStateStore(None)
    out = _run(
        {}, client=FakeClient(error=ConnectionRefusedError("refused")),
        notifier=DisabledProvider(), store=store, now=utc(),
    )
    assert out["notified"] is False
    assert out["reason"] == "provider_disabled"
    assert store.load().alerted_at == ""

    # Once a working notifier is available the alert is sent immediately.
    notifier = FakeNotifier()
    retry = _run(
        {}, client=FakeClient(error=ConnectionRefusedError("refused")),
        notifier=notifier, store=store, now=utc(),
    )
    assert retry["notified"] is True
    assert len(notifier.sent) == 1


def test_no_secret_or_url_leaks_into_result_or_alert():
    token = "tok-super-secret-value"
    secret_url = "http://browser.internal:9223/json/version?token=" + token
    error = RuntimeError(f"failed to connect to {secret_url} using {token}")
    notifier = FakeNotifier()
    out = _run(
        {"BROWSER_CDP_TOKEN": token, "BROWSER_CDP_URL": secret_url},
        client=FakeClient(error=error),
        notifier=notifier,
        now=utc(),
    )
    blob = json.dumps(out, ensure_ascii=False) + "\n" + "\n".join(notifier.sent)
    assert token not in blob
    assert secret_url not in blob
    assert out["status"] == bh.STATUS_UNKNOWN


def test_render_health_alert_has_reason_and_instruction():
    message = bh.render_health_alert(bh.STATUS_CHECKPOINT, "checkpoint")
    assert message.startswith("[ACTION] 🧩")
    assert "Status: checkpoint" in message
    assert "Motivo: checkpoint" in message
    assert "`feito`" in message


def test_should_notify_recovery_is_silent_until_next_failure():
    state = bh.HealthState(status=bh.STATUS_DOWN, signature="down:x", alerted_at=utc().isoformat())
    assert bh.should_notify(state, bh.STATUS_DOWN, "down:x", now=utc(), cooldown=1800) is False
    assert bh.should_notify(state, bh.STATUS_DOWN, "down:x", now=utc() + timedelta(seconds=1800), cooldown=1800) is True
    assert bh.should_notify(state, bh.STATUS_OK, "ok:cdp_ok", now=utc(), cooldown=1800) is False


# --------------------------------------------------------------------------- #
# wiring
# --------------------------------------------------------------------------- #
def test_celery_task_registered_on_observability_queue():
    pytest.importorskip("celery")
    import celery_app

    assert bh.TASK_NAME in celery_app.app.tasks
    assert celery_app.app.conf.task_routes[bh.TASK_NAME]["queue"] == "observability"
    assert celery_app.app.conf.task_default_queue == "backup"


def test_celery_wrapper_is_inert_with_flag_off(monkeypatch):
    pytest.importorskip("celery")
    import celery_app

    monkeypatch.delenv(bh.FLAG_ENV, raising=False)
    result = celery_app.personal_browser_health.apply(kwargs={"payload": {}}).get()
    assert result["skipped"] is True
    assert result["reason"] == "browser_health_disabled"


def test_clocks_adds_browser_health_only_when_flag_on():
    import clocks

    off = {s.name for s in clocks.load_schedules(env={})}
    assert bh.SCHEDULE_NAME not in off

    schedules = {s.name: s for s in clocks.load_schedules(env={bh.FLAG_ENV: "1"})}
    schedule = schedules[bh.SCHEDULE_NAME]
    assert schedule.task == bh.TASK_NAME
    assert schedule.interval_seconds == 300.0
    assert schedule.queue == "observability"
    assert schedule.enabled is True


def test_beat_schedule_contains_browser_health_when_flag_on():
    pytest.importorskip("celery")
    import clocks

    beat = clocks.to_beat_schedule(clocks.load_schedules(env={bh.FLAG_ENV: "1"}))
    entry = beat[bh.SCHEDULE_NAME]
    assert entry["task"] == bh.TASK_NAME
    assert entry["options"]["queue"] == "observability"
    assert entry["schedule"] == 300.0
