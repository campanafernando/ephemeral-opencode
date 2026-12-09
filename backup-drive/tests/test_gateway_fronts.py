"""Gateway fronts registry + GET /api/gateway/fronts (flag gate, no secrets)."""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402
import gateway_fronts  # noqa: E402
import gateway_store  # noqa: E402

TOKEN = "fronts-test-token"
FINANCE_TOKEN = "finance-secret-token-value"
GLOBAL_TOKEN = "global-secret-token-value"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("GATEWAY_STORE", "memory")
    monkeypatch.setenv("API_TOKEN", TOKEN)
    gateway_store.reset_store()
    yield TestClient(api.app)
    gateway_store.reset_store()


def _auth():
    return {"Authorization": f"Bearer {TOKEN}"}


# --------------------------------------------------------------------------- #
# registry defaults / mapping
# --------------------------------------------------------------------------- #
def test_defaults_cover_four_fronts():
    fronts = gateway_fronts.list_fronts()
    assert [front["slug"] for front in fronts] == ["infra", "meta", "finance", "loja"]
    by_slug = {front["slug"]: front for front in fronts}
    assert by_slug["infra"]["emoji"] == "📡"
    assert by_slug["infra"]["session"] == "assistant-infra"
    assert by_slug["infra"]["event_prefixes"] == ["backup.", "gateway.", "approval."]
    assert by_slug["meta"]["emoji"] == "🎯"
    assert by_slug["meta"]["session"] == "assistant-meta"
    assert by_slug["meta"]["event_prefixes"] == ["ad."]
    assert by_slug["finance"]["emoji"] == "💰"
    assert by_slug["finance"]["session"] == "assistant-finance"
    assert by_slug["finance"]["event_prefixes"] == ["sale."]
    assert by_slug["loja"]["emoji"] == "🛍️"
    assert by_slug["loja"]["session"] == "assistant-store"
    assert by_slug["loja"]["event_prefixes"] == ["product."]
    for front in fronts:
        assert front["name"]
        assert front["emoji"]
        assert front["session"]


def test_list_fronts_returns_copies():
    fronts = gateway_fronts.list_fronts()
    fronts[0]["event_prefixes"].append("mutated.")
    assert "mutated." not in gateway_fronts.list_fronts()[0]["event_prefixes"]


@pytest.mark.parametrize(
    "event_type,expected_slug",
    [
        ("sale.approved", "finance"),
        ("sale.refunded", "finance"),
        ("ad.metric", "meta"),
        ("ad.budget_exceeded", "meta"),
        ("product.published", "loja"),
        ("backup.completed", "infra"),
        ("gateway.job_queued", "infra"),
        ("approval.approved", "infra"),
    ],
)
def test_front_for_event_mapping(event_type, expected_slug):
    front = gateway_fronts.front_for_event(event_type)
    assert front is not None
    assert front["slug"] == expected_slug


def test_front_for_event_unknown_is_none():
    assert gateway_fronts.front_for_event("something.else") is None
    assert gateway_fronts.front_for_event("") is None


# --------------------------------------------------------------------------- #
# GATEWAY_FRONTS_JSON override
# --------------------------------------------------------------------------- #
def test_override_valid_replaces_registry(monkeypatch):
    override = [
        {
            "slug": "ads",
            "name": "Ads",
            "emoji": "🚀",
            "session": "ads-session",
            "event_prefixes": ["campaign."],
        },
        {
            "slug": "finance",
            "name": "Caixa Custom",
            "emoji": "🧾",
            "session": "custom-finance",
            "event_prefixes": ["sale."],
        },
    ]
    monkeypatch.setenv("GATEWAY_FRONTS_JSON", json.dumps(override))
    fronts = gateway_fronts.list_fronts()
    assert [front["slug"] for front in fronts] == ["ads", "finance"]
    assert fronts[1]["name"] == "Caixa Custom"
    assert fronts[1]["session"] == "custom-finance"
    assert gateway_fronts.front_for_event("campaign.started")["slug"] == "ads"
    assert gateway_fronts.front_for_event("sale.approved")["slug"] == "finance"


@pytest.mark.parametrize(
    "raw",
    [
        "{not-json",
        json.dumps({"fronts": []}),
        json.dumps([{"slug": "finance"}]),
        json.dumps([{"slug": "Bad Slug!", "name": "X", "emoji": "x", "session": "s", "event_prefixes": ["x."]}]),
        json.dumps(
            [
                {"slug": "dup", "name": "A", "emoji": "a", "session": "s1", "event_prefixes": ["a."]},
                {"slug": "dup", "name": "B", "emoji": "b", "session": "s2", "event_prefixes": ["b."]},
            ]
        ),
        json.dumps([{"slug": "ok", "name": "A", "emoji": "a", "session": "s", "event_prefixes": []}]),
        json.dumps("just-a-string"),
    ],
)
def test_override_invalid_falls_back_to_defaults_with_warning(monkeypatch, caplog, raw):
    monkeypatch.setenv("GATEWAY_FRONTS_JSON", raw)
    with caplog.at_level("WARNING"):
        fronts = gateway_fronts.list_fronts()
    assert [front["slug"] for front in fronts] == ["infra", "meta", "finance", "loja"]
    assert "GATEWAY_FRONTS_JSON" in caplog.text


# --------------------------------------------------------------------------- #
# public view / notify target
# --------------------------------------------------------------------------- #
def test_public_fronts_never_expose_secrets(monkeypatch):
    monkeypatch.setenv("TELEGRAM_FINANCE_BOT_TOKEN", FINANCE_TOKEN)
    monkeypatch.setenv("TELEGRAM_FINANCE_CHAT_ID", "-999-finance")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", GLOBAL_TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-111-global")
    public = gateway_fronts.public_fronts()
    rendered = json.dumps(public, ensure_ascii=False)
    assert FINANCE_TOKEN not in rendered
    assert GLOBAL_TOKEN not in rendered
    assert "-999-finance" not in rendered
    assert "token" not in rendered.lower()
    for front in public:
        assert set(front) <= {
            "slug",
            "name",
            "bot",
            "emoji",
            "session",
            "session_id",
            "event_prefixes",
        }


def test_notify_target_prefers_front_destination(monkeypatch):
    monkeypatch.setenv("TELEGRAM_FINANCE_BOT_TOKEN", FINANCE_TOKEN)
    monkeypatch.setenv("TELEGRAM_FINANCE_CHAT_ID", "-999-finance")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", GLOBAL_TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-111-global")
    target = gateway_fronts.notify_target("finance")
    assert target["bot_token"] == FINANCE_TOKEN
    assert target["token"] == FINANCE_TOKEN
    assert target["chat_id"] == "-999-finance"
    # front mapping input works too
    front = gateway_fronts.front_for_event("sale.approved")
    assert gateway_fronts.notify_target(front)["chat_id"] == "-999-finance"


def test_notify_target_falls_back_to_global_per_field(monkeypatch):
    monkeypatch.setenv("TELEGRAM_FINANCE_BOT_TOKEN", FINANCE_TOKEN)
    monkeypatch.delenv("TELEGRAM_FINANCE_CHAT_ID", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", GLOBAL_TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-111-global")
    target = gateway_fronts.notify_target("finance")
    assert target["bot_token"] == FINANCE_TOKEN
    assert target["chat_id"] == "-111-global"
    # no per-front env at all -> global
    infra = gateway_fronts.notify_target("infra")
    assert infra["bot_token"] == GLOBAL_TOKEN
    assert infra["chat_id"] == "-111-global"
    unknown = gateway_fronts.notify_target("no-such-front")
    assert unknown["bot_token"] == GLOBAL_TOKEN


# --------------------------------------------------------------------------- #
# endpoint
# --------------------------------------------------------------------------- #
def test_fronts_endpoint_503_when_gateway_off(monkeypatch, client):
    monkeypatch.setenv("GATEWAY_ENABLED", "0")
    response = client.get("/api/gateway/fronts", headers=_auth())
    assert response.status_code == 503
    assert response.json()["error"] == "gateway_disabled"


def test_fronts_endpoint_requires_read_auth(monkeypatch, client):
    monkeypatch.setenv("GATEWAY_ENABLED", "1")
    assert client.get("/api/gateway/fronts").status_code == 401
    assert (
        client.get("/api/gateway/fronts", headers={"Authorization": "Bearer wrong"}).status_code
        == 401
    )


def test_fronts_endpoint_on_without_secrets(monkeypatch, client):
    monkeypatch.setenv("GATEWAY_ENABLED", "1")
    monkeypatch.setenv("TELEGRAM_FINANCE_BOT_TOKEN", FINANCE_TOKEN)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", GLOBAL_TOKEN)
    response = client.get("/api/gateway/fronts", headers=_auth())
    assert response.status_code == 200
    data = response.json()
    assert data["schema_version"] == "gateway/v1"
    fronts = data["fronts"]
    assert [front["slug"] for front in fronts] == ["infra", "meta", "finance", "loja"]
    assert data["items"] == fronts
    assert gateway_fronts.front_for_event("sale.approved")["slug"] == "finance"
    assert FINANCE_TOKEN not in response.text
    assert GLOBAL_TOKEN not in response.text
    assert "token" not in response.text.lower()


def test_fronts_endpoint_honours_valid_override(monkeypatch, client):
    monkeypatch.setenv("GATEWAY_ENABLED", "1")
    monkeypatch.setenv(
        "GATEWAY_FRONTS_JSON",
        json.dumps(
            [
                {
                    "slug": "finance",
                    "name": "Caixa Custom",
                    "emoji": "🧾",
                    "session": "custom-finance",
                    "event_prefixes": ["sale."],
                }
            ]
        ),
    )
    response = client.get("/api/gateway/fronts", headers=_auth())
    assert response.status_code == 200
    assert response.json()["fronts"][0]["name"] == "Caixa Custom"
