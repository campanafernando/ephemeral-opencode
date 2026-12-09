"""Offline tests for the Freelancer project/bid alert monitor."""

from __future__ import annotations

import json

from config import Config
from freelancer_monitor import (
    FreelancerClient,
    FreelancerMonitor,
    FreelancerProject,
    FreelancerStore,
    _bid_state,
    normalize_project,
    parse_tracked,
    project_matches,
    rank_projects,
    render_digest,
)
from handlers import BotHandler
from store import HistoryStore

from .helpers import (
    FakeLLM,
    FakeOps,
    FakeTelegram,
    GROUP_ID,
    make_config,
    make_update,
)


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self.status_code = 200
        self._payload = payload
        self.content = json.dumps(payload).encode("utf-8")

    def json(self) -> dict:
        return self._payload


class FakeClient:
    """Tiny HTTP double: search returns a queue, detail returns a queue."""

    def __init__(self, searches=None, details=None, bids=None) -> None:
        self.searches = list(searches or [])
        self.details = list(details or [])
        self.bids = list(bids or [])
        self.search_calls: list[dict] = []
        self.detail_calls: list[dict] = []
        self.bid_calls: list[dict] = []

    def get(self, url, *, params=None, headers=None, timeout=None):
        if url.endswith("/projects/active/"):
            self.search_calls.append(dict(params or {}))
            payload = self.searches.pop(0) if self.searches else {"result": {"projects": []}}
            return FakeResponse(payload)
        if "/bids/" in url:
            self.bid_calls.append(dict(params or {}))
            payload = self.bids.pop(0) if self.bids else {"result": {"bids": []}}
            return FakeResponse(payload)
        self.detail_calls.append(dict(params or {}))
        payload = self.details.pop(0) if self.details else {"result": {}}
        return FakeResponse(payload)


def project_payload(**overrides):
    payload = {
        "id": 101,
        "title": "Python Web Scraping Pipeline",
        "seo_url": "python/Python-Web-Scraping-Pipeline",
        "status": "active",
        "frontend_project_status": "open",
        "type": "fixed",
        "budget": {"minimum": 200.0, "maximum": 500.0},
        "currency": {"code": "USD", "exchange_rate": 1.0},
        "bid_stats": {"bid_count": 12},
        "submitdate": 1_000_000.0 - 3600.0,
        "description": "Build a Playwright scraper with Celery and an LLM summary.",
        "jobs": [{"name": "Python"}, {"name": "Web Scraping"}],
    }
    payload.update(overrides)
    return payload


def search(payload):
    return {"result": {"projects": [payload]}}


def detail(status="active", frontend="open", bids=12):
    return {
        "result": {
            "id": 101,
            "title": "Python Web Scraping Pipeline",
            "status": status,
            "frontend_project_status": frontend,
            "bid_stats": {"bid_count": bids},
        }
    }


def test_normalize_project_converts_currency_and_age():
    raw = project_payload(
        currency={"code": "AUD", "exchange_rate": 0.65},
        budget={"minimum": 300.0, "maximum": 500.0},
    )
    project = normalize_project(raw, now=1_000_000.0)
    assert project is not None
    assert project.id == 101
    assert project.budget_usd == 325.0
    assert project.budget_type == "fixed"
    assert project.age_days == 1 / 24
    assert project.url.endswith("/python/Python-Web-Scraping-Pipeline")
    assert "Python" in project.skills


def test_normalize_project_rejects_closed_or_without_budget():
    assert normalize_project(project_payload(status="closed"), now=1_000_000.0) is None
    assert normalize_project(project_payload(hidebids=True), now=1_000_000.0) is None
    assert (
        normalize_project(project_payload(budget={"minimum": 0, "maximum": 0}), now=1_000_000.0)
        is None
    )


def test_project_matches_budget_bids_and_negative_keywords():
    project = FreelancerProject(
        id=1,
        title="Python scraping automation",
        url="https://www.freelancer.com/projects/python/x",
        budget_usd=500.0,
        budget_type="fixed",
        bids=10,
        age_days=1.0,
        submitted_at=1_000_000.0,
        currency="USD",
        skills=("Python",),
        description="Playwright and LLM",
    )
    keywords = ("python", "scrap", "llm")
    exclude = ("data entry",)
    assert project_matches(
        project,
        keywords=keywords,
        exclude=exclude,
        max_bids=80,
        min_fixed_usd=150,
        max_age_days=14,
    )
    assert not project_matches(
        project,
        keywords=keywords,
        exclude=exclude,
        max_bids=10,
        min_fixed_usd=150,
        max_age_days=14,
    )
    assert not project_matches(
        project,
        keywords=keywords,
        exclude=exclude,
        max_bids=80,
        min_fixed_usd=600,
        max_age_days=14,
    )
    excluded = FreelancerProject(
        id=2,
        title="Data entry Python",
        url="https://www.freelancer.com/projects/python/y",
        budget_usd=500.0,
        budget_type="fixed",
        bids=5,
        age_days=1.0,
        submitted_at=1_000_000.0,
        currency="USD",
        skills=("Python",),
        description="data entry",
    )
    assert not project_matches(
        excluded,
        keywords=keywords,
        exclude=exclude,
        max_bids=80,
        min_fixed_usd=150,
        max_age_days=14,
    )


def test_rank_prefers_fresh_high_budget_low_competition():
    older = FreelancerProject(
        id=1,
        title="Python scraping",
        url="https://example.test/1",
        budget_usd=200.0,
        budget_type="fixed",
        bids=40,
        age_days=10.0,
        submitted_at=1_000_000.0,
        currency="USD",
        description="scraping",
    )
    fresher = FreelancerProject(
        id=2,
        title="Python scraping with LLM",
        url="https://example.test/2",
        budget_usd=800.0,
        budget_type="fixed",
        bids=5,
        age_days=0.2,
        submitted_at=1_000_010.0,
        currency="USD",
        description="scraping and LLM",
    )
    assert [p.id for p in rank_projects([older, fresher])] == [2, 1]


def test_store_dedupes_and_persists_metadata(tmp_path):
    path = tmp_path / "bot.db"
    clock = Clock()
    store = FreelancerStore(path, clock=clock)
    project = normalize_project(project_payload(), now=1_000_000.0)
    assert project is not None
    assert store.is_seen(project.id) is False
    store.mark_seen([project])
    assert store.is_seen(project.id) is True
    assert store.seen_count() == 1
    store.meta_set("last_scan_at", "123")
    store.close()

    reopened = FreelancerStore(path, clock=clock)
    assert reopened.is_seen(project.id) is True
    assert reopened.meta_get_float("last_scan_at") == 123.0
    reopened.close()


def test_render_digest_contains_budget_url_and_tag():
    project = normalize_project(project_payload(), now=1_000_000.0)
    assert project is not None
    text = render_digest([project], limit=5)
    assert text.startswith("[FL]")
    assert "Python Web Scraping Pipeline" in text
    assert "$500 fixo" in text
    assert "12 bids" in text
    assert project.url in text


def test_monitor_sends_once_and_dedupes(tmp_path):
    client = FakeClient(searches=[search(project_payload()), search(project_payload())])
    telegram = FakeTelegram()
    monitor = FreelancerMonitor(
        telegram=telegram,
        chat_id="-100123",
        db_path=tmp_path / "bot.db",
        queries="python",
        keywords="python|scrap",
        exclude="",
        interval_seconds=0,
        limit=5,
        client=client,
        clock=Clock(),
    )

    assert monitor.maybe_run(force=True) is True
    assert len(telegram.sent) == 1
    assert "[FL]" in telegram.sent[0]["text"]
    assert monitor.status_text().count("Projetos vistos: 1") == 1

    assert monitor.maybe_run(force=True) is False
    assert len(telegram.sent) == 1
    monitor.close()


def test_monitor_skips_blocked_project_ids(tmp_path):
    client = FakeClient(searches=[search(project_payload())])
    telegram = FakeTelegram()
    monitor = FreelancerMonitor(
        telegram=telegram,
        chat_id="-100123",
        db_path=tmp_path / "bot.db",
        queries="python",
        keywords="python|scrap",
        exclude="",
        interval_seconds=0,
        blocked_ids="101",
        client=client,
        clock=Clock(),
    )
    assert monitor.maybe_run(force=True) is False
    assert telegram.sent == []
    monitor.close()


def test_monitor_alerts_when_tracked_bid_leaves_active(tmp_path):
    tracked = [
        {
            "id": 101,
            "url": "https://www.freelancer.com/projects/python/Python-Web-Scraping-Pipeline",
            "title": "Python Web Scraping Pipeline",
            "note": "$600 / 14d",
        }
    ]
    client = FakeClient(
        searches=[
            {"result": {"projects": []}},
            {"result": {"projects": []}},
        ],
        details=[detail("active"), detail("awarded", "closed", bids=20)],
    )
    telegram = FakeTelegram()
    monitor = FreelancerMonitor(
        telegram=telegram,
        chat_id="-100123",
        db_path=tmp_path / "bot.db",
        queries="python",
        keywords="python",
        exclude="",
        interval_seconds=0,
        tracked=json.dumps(tracked),
        client=client,
        clock=Clock(),
    )

    assert monitor.maybe_run(force=True) is False
    assert telegram.sent == []

    assert monitor.maybe_run(force=True) is True
    assert len(telegram.sent) == 1
    assert "active → awarded" in telegram.sent[0]["text"]
    assert "Python Web Scraping Pipeline" in telegram.sent[0]["text"]
    monitor.close()


def bid_payload(**overrides):
    bid = {
        "id": 500144323,
        "bidder_id": 95828686,
        "project_id": 101,
        "amount": 600.0,
        "period": 14,
        "retracted": False,
        "award_status": None,
        "frontend_bid_status": "active",
        "shortlisted": None,
        "time_awarded": None,
        "complete_status": None,
        "paid_status": None,
    }
    bid.update(overrides)
    return {"result": {"bids": [bid]}}


def test_monitor_alerts_when_my_bid_is_shortlisted(tmp_path):
    tracked = [
        {
            "id": 101,
            "url": "https://www.freelancer.com/projects/python/Python-Web-Scraping-Pipeline",
            "title": "Python Web Scraping Pipeline",
            "note": "$600 / 14d",
        }
    ]
    client = FakeClient(
        searches=[
            {"result": {"projects": []}},
            {"result": {"projects": []}},
        ],
        details=[detail("active"), detail("active")],
        bids=[bid_payload(), bid_payload(shortlisted=True)],
    )
    telegram = FakeTelegram()
    monitor = FreelancerMonitor(
        telegram=telegram,
        chat_id="-100123",
        db_path=tmp_path / "bot.db",
        queries="python",
        keywords="python",
        exclude="",
        interval_seconds=0,
        bidder_id=95828686,
        tracked=json.dumps(tracked),
        client=client,
        clock=Clock(),
    )

    assert monitor.maybe_run(force=True) is False
    assert telegram.sent == []

    assert monitor.maybe_run(force=True) is True
    assert len(telegram.sent) == 1
    assert "bid: ativo → shortlisted" in telegram.sent[0]["text"]
    monitor.close()


def test_bid_state_detects_frozen_project():
    assert _bid_state({"status": "frozen", "frontend_project_status": "open"}) == "frozen"
    assert _bid_state({"status": "active", "frontend_project_status": "open"}) == "active"
    assert _bid_state({"status": "awarded", "frontend_project_status": "closed"}) == "awarded"


def test_parse_tracked_accepts_json_and_skips_invalid():
    items = parse_tracked(
        json.dumps(
            [
                {"id": 1, "url": "https://www.freelancer.com/projects/python/a", "title": "A"},
                {"id": "x", "url": "https://www.freelancer.com/projects/python/b"},
                {"id": 2, "url": "javascript:alert(1)"},
                {"id": 1, "url": "https://www.freelancer.com/projects/python/a2"},
            ]
        )
    )
    assert len(items) == 1
    assert items[0]["id"] == 1


def test_config_parses_freelancer_flags():
    cfg = Config.from_env(
        {
            "TELEGRAM_BOT_TOKEN": "123:test",
            "TELEGRAM_GROUP_ID": "-1001234567890",
            "TELEGRAM_ALLOWED_USER_IDS": "111",
            "OPENCODE_API_KEY": "test",
            "BOT_FREELANCER_ENABLED": "1",
            "BOT_FREELANCER_INTERVAL_SECONDS": "900",
            "BOT_FREELANCER_LIMIT": "7",
            "BOT_FREELANCER_MIN_FIXED_USD": "250",
            "BOT_FREELANCER_BIDDER_ID": "95828686",
        }
    )
    assert cfg.freelancer_enabled is True
    assert cfg.freelancer_interval_seconds == 900
    assert cfg.freelancer_limit == 7
    assert cfg.freelancer_min_fixed_usd == 250.0
    assert cfg.freelancer_bidder_id == 95828686
    assert cfg.validate() == []


def test_freelancer_command_uses_monitor(tmp_path):
    class FakeMonitor:
        def __init__(self):
            self.forced = 0
            self.status = "Freelancer: monitor ativo."

        def maybe_run(self, *, force=False):
            self.forced += 1 if force else 0
            return True

        def status_text(self):
            return self.status

    cfg = make_config(db_path=str(tmp_path / "bot.db"))
    telegram = FakeTelegram()
    monitor = FakeMonitor()
    handler = BotHandler(
        config=cfg,
        telegram=telegram,
        llm=FakeLLM(),
        store=HistoryStore(cfg.db_path, max_messages=20, ttl_seconds=3600),
        ops=FakeOps(),
        bot_username="Assistant",
        knowledge="teste",
        freelancer_monitor=monitor,
    )

    handler.handle_update(make_update("/freelancer"))
    assert telegram.sent[-1]["text"] == "Freelancer: monitor ativo."

    handler.handle_update(make_update("/freelancer scan", message_id=11))
    assert monitor.forced == 1
    assert "Scan do Freelancer concluído" in telegram.sent[-1]["text"]
    assert "Freelancer: monitor ativo." in telegram.sent[-1]["text"]
    assert handler.maybe_run_freelancer() is True
