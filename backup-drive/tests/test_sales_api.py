"""Sales webhook API: flag off, secret/HMAC auth, dedupe, refund, no PII."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import sys
import threading
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402
import gateway_store  # noqa: E402
import notifications  # noqa: E402
import sales  # noqa: E402

SECRET = "test-sales-secret"
BUYER_EMAIL = "buyer@example.com"


class FakeProvider:
    name = "fake"
    enabled = True

    def __init__(self, sent):
        self.sent = sent

    def send_alert(self, text):
        self.sent.append(text)
        return SimpleNamespace(ok=True, skipped=False, reason="", attempts=1, status_code=200)


@pytest.fixture
def client(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setenv("SALES_WEBHOOK_ENABLED", "1")
    db = tmp_path / "sales.db"
    monkeypatch.setenv("SALES_DB_PATH", str(db))
    monkeypatch.setenv("CAKTO_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("KIWIFY_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("API_TOKEN", "test-api-token")
    monkeypatch.setattr(notifications, "build_provider", lambda env=None: FakeProvider(sent))
    c = TestClient(api.app)
    c.sent = sent  # type: ignore[attr-defined]
    c.db_path = str(db)  # type: ignore[attr-defined]
    return c


def rows(client):
    if not os.path.exists(client.db_path):
        return []
    conn = sqlite3.connect(client.db_path)
    try:
        return conn.execute(
            "SELECT platform, event_id, product, amount_cents, currency, status, utm_json FROM sales_events ORDER BY event_id"
        ).fetchall()
    finally:
        conn.close()


def sale_payload(**overrides):
    payload = {
        "id": "evt-1",
        "amount_cents": 1990,
        "currency": "BRL",
        "product": {"name": "IA Pro"},
        "status": "approved",
        "buyer": {"email": BUYER_EMAIL},
        "utm_source": "instagram",
    }
    payload.update(overrides)
    return payload


def post_sale(client, payload=None, platform="cakto", headers=None):
    return client.post(
        f"/api/sales/webhook/{platform}",
        json=payload if payload is not None else sale_payload(),
        headers=headers if headers is not None else {"X-Sales-Secret": SECRET},
    )


def test_flag_off_returns_200_not_configured(monkeypatch, client):
    monkeypatch.setenv("SALES_WEBHOOK_ENABLED", "0")
    response = post_sale(client)
    assert response.status_code == 200
    assert response.json() == {"status": "not_configured"}
    assert rows(client) == []
    assert client.sent == []


def test_valid_secret_recorded_alerts_without_pii(client, caplog):
    response = post_sale(client)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "recorded"
    assert data["action"] == "inserted"
    assert data["event_id"] == "evt-1"
    db_rows = rows(client)
    assert db_rows == [("cakto", "evt-1", "IA Pro", 1990, "BRL", "approved", '{"utm_source": "instagram"}')]
    assert client.sent == ["[SALE] 💰 cakto · IA Pro · R$19.90 · approved"]
    assert BUYER_EMAIL not in " ".join(client.sent)
    assert BUYER_EMAIL not in caplog.text
    assert BUYER_EMAIL not in str(db_rows)


def test_valid_hmac_signature(client):
    payload = {"order_id": "k1", "amount_cents": 4970, "product_name": "Curso K", "event": "order_approved"}
    body = json.dumps(payload).encode()
    signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    first = client.post(
        "/api/sales/webhook/kiwify",
        content=body,
        headers={"Content-Type": "application/json", "X-Sales-Signature": signature},
    )
    assert first.status_code == 200
    assert first.json()["status"] == "recorded"
    # ``sha256=``-prefixed form is accepted too (exact replay -> duplicate)
    second = client.post(
        "/api/sales/webhook/kiwify",
        content=body,
        headers={"Content-Type": "application/json", "X-Sales-Signature": f"sha256={signature}"},
    )
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"
    assert len(rows(client)) == 1


def test_invalid_signature_403_and_nothing_recorded(client):
    response = post_sale(client, headers={"X-Sales-Secret": "wrong"})
    assert response.status_code == 403
    assert response.json() == {"status": "invalid_signature"}
    assert rows(client) == []
    assert client.sent == []


def test_invalid_hmac_403(client):
    response = client.post(
        "/api/sales/webhook/cakto",
        json=sale_payload(),
        headers={"X-Sales-Signature": "deadbeef"},
    )
    assert response.status_code == 403
    assert rows(client) == []


def test_enabled_without_secret_env_403_not_configured(monkeypatch, client):
    monkeypatch.delenv("CAKTO_WEBHOOK_SECRET")
    response = post_sale(client)
    assert response.status_code == 403
    assert response.json() == {"status": "not_configured"}
    assert rows(client) == []


def test_unknown_platform_404(client):
    response = post_sale(client, platform="stripe")
    assert response.status_code == 404
    assert response.json()["status"] == "unknown_platform"


def test_replay_twice_is_one_event_one_alert(client):
    assert post_sale(client).json()["action"] == "inserted"
    second = post_sale(client)
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"
    assert len(rows(client)) == 1
    assert len(client.sent) == 1


def test_refund_updates_status_without_duplicate_row(client):
    assert post_sale(client).json()["action"] == "inserted"
    refund = post_sale(client, sale_payload(status="refunded"))
    assert refund.status_code == 200
    assert refund.json()["action"] == "updated"
    db_rows = rows(client)
    assert len(db_rows) == 1
    assert db_rows[0][5] == "refunded"
    assert db_rows[0][3] == 1990  # amount untouched; revenue exclusion happens at summary
    assert client.sent[-1].endswith("· refunded")
    # replaying the refund itself is a no-op duplicate
    assert post_sale(client, sale_payload(status="refunded")).json()["status"] == "duplicate"
    assert len(rows(client)) == 1


def test_invalid_json_400_never_5xx(client):
    response = client.post(
        "/api/sales/webhook/cakto",
        content=b"{not-json",
        headers={"X-Sales-Secret": SECRET, "Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert response.json()["status"] == "invalid_json"


@pytest.mark.parametrize(
    "platform,payload,expected",
    [
        (
            "cakto",
            {"id": "c1", "amount": 1990, "currency": "BRL", "product": {"name": "IA Pro"}, "status": "approved", "buyer": {"email": BUYER_EMAIL}},
            ("c1", "IA Pro", 1990, "BRL", "approved"),
        ),
        (
            "kiwify",
            {"order_id": "k1", "amount_cents": 4970, "product_name": "Curso K", "event": "order_approved", "utm_source": "tiktok"},
            ("k1", "Curso K", 4970, "BRL", "approved"),
        ),
        (
            "greenn",
            {"transaction_id": "g1", "amount": 29.9, "product_name": "Curso G", "status": "paid"},
            ("g1", "Curso G", 2990, "BRL", "approved"),
        ),
        (
            "lemonsqueezy",
            {"meta": {"event_name": "order_created"}, "data": {"id": "ls1", "attributes": {"status": "paid", "total": 990, "currency": "USD", "product_name": "Ebook LS"}}},
            ("ls1", "Ebook LS", 990, "USD", "approved"),
        ),
        (
            "gumroad",
            {"id": "gm1", "price": 1500, "product_name": "Prod GM", "currency": "USD"},
            ("gm1", "Prod GM", 1500, "USD", "approved"),
        ),
        (
            "etsy",
            {"receipt_id": "e1", "total_price": {"amount": "9.99", "currency_code": "USD"}, "items": [{"name": "Poster"}], "status": "completed"},
            ("e1", "Poster", 999, "USD", "approved"),
        ),
    ],
)
def test_normalize_each_platform(platform, payload, expected):
    normalized = sales.normalize_payload(platform, payload)
    got = (
        normalized["event_id"],
        normalized["product"],
        normalized["amount_cents"],
        normalized["currency"],
        normalized["status"],
    )
    assert got == expected
    assert normalized["platform"] == platform


def test_normalize_refund_status_from_lemonsqueezy_event():
    payload = {
        "meta": {"event_name": "order_refunded"},
        "data": {"id": "ls1", "attributes": {"status": "refunded", "total": 990, "currency": "USD"}},
    }
    assert sales.normalize_payload("lemonsqueezy", payload)["status"] == "refunded"


def test_buyer_email_never_stored(client):
    post_sale(client)
    stored = rows(client)
    assert BUYER_EMAIL not in str(stored)
    assert "buyer" not in str(stored).lower()


def test_concurrent_record_sale_inserts_once(tmp_path):
    db = str(tmp_path / "sales.db")
    normalized = sales.normalize_payload("cakto", sale_payload())
    results = []

    def record():
        results.append(sales.record_sale(normalized, db))

    threads = [threading.Thread(target=record) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count("inserted") == 1
    assert results.count("duplicate") == 7
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM sales_events").fetchone()[0] == 1
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# F1 fronts wiring: gateway event + finance-routed alert (best-effort)
# --------------------------------------------------------------------------- #
@pytest.fixture
def gateway_on(monkeypatch):
    monkeypatch.setenv("GATEWAY_ENABLED", "1")
    monkeypatch.setenv("GATEWAY_STORE", "memory")
    gateway_store.reset_store()
    yield gateway_store.get_store()
    gateway_store.reset_store()


def _sale_events(store):
    return [event for event in store.list_events(since=0, limit=200) if str(event.get("type", "")).startswith("sale.")]


def test_gateway_on_sale_appends_event_and_routes_to_finance(client, gateway_on, monkeypatch):
    captured_envs = []

    def capturing_build_provider(env=None):
        captured_envs.append(env)
        return FakeProvider(client.sent)

    monkeypatch.setattr(notifications, "build_provider", capturing_build_provider)
    monkeypatch.setenv("TELEGRAM_FINANCE_BOT_TOKEN", "finance-token")
    monkeypatch.setenv("TELEGRAM_FINANCE_CHAT_ID", "-999-finance")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "global-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-111-global")

    response = post_sale(client)
    assert response.status_code == 200
    assert response.json()["status"] == "recorded"
    events = _sale_events(gateway_on)
    assert len(events) == 1
    assert events[0]["type"] == "sale.approved"
    payload = events[0]["payload"]
    assert payload["dedupe_key"] == "cakto:evt-1"
    assert payload["platform"] == "cakto"
    assert payload["amount_cents"] == 1990
    assert BUYER_EMAIL not in json.dumps(payload)
    assert "buyer" not in json.dumps(payload).lower()
    assert client.sent == ["[SALE] 💰 cakto · IA Pro · R$19.90 · approved"]
    assert captured_envs, "notifications.build_provider was not called"
    routed_env = captured_envs[-1]
    assert routed_env["TELEGRAM_BOT_TOKEN"] == "finance-token"
    assert routed_env["TELEGRAM_CHAT_ID"] == "-999-finance"


def test_gateway_on_refund_appends_refunded_event(client, gateway_on, monkeypatch):
    monkeypatch.setenv("TELEGRAM_FINANCE_BOT_TOKEN", "finance-token")
    monkeypatch.setenv("TELEGRAM_FINANCE_CHAT_ID", "-999-finance")
    assert post_sale(client).json()["action"] == "inserted"
    refund = post_sale(client, sale_payload(status="refunded"))
    assert refund.status_code == 200
    assert refund.json()["action"] == "updated"
    events = _sale_events(gateway_on)
    assert [event["type"] for event in events] == ["sale.approved", "sale.refunded"]
    assert events[-1]["payload"]["dedupe_key"] == "cakto:evt-1"
    assert len(client.sent) == 2
    assert client.sent[-1].endswith("· refunded")


def test_gateway_on_duplicate_replay_no_second_event_or_alert(client, gateway_on):
    assert post_sale(client).json()["action"] == "inserted"
    second = post_sale(client)
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"
    assert len(_sale_events(gateway_on)) == 1
    assert len(client.sent) == 1


def test_gateway_off_keeps_current_alert_path_without_event(client, gateway_on, monkeypatch):
    # gateway_on set the memory store up; flipping the flag OFF must keep the
    # pre-F1 behaviour: alert via the global provider, no gateway event.
    monkeypatch.setenv("GATEWAY_ENABLED", "0")
    response = post_sale(client)
    assert response.status_code == 200
    assert response.json()["status"] == "recorded"
    assert client.sent == ["[SALE] 💰 cakto · IA Pro · R$19.90 · approved"]
    assert _sale_events(gateway_on) == []


def test_gateway_store_failure_never_breaks_webhook(client, gateway_on, monkeypatch):
    class BrokenStore:
        def append_event(self, *args, **kwargs):
            raise RuntimeError("redis down")

    monkeypatch.setattr(gateway_store, "get_store", lambda *a, **k: BrokenStore())
    response = post_sale(client)
    assert response.status_code == 200
    assert response.json()["status"] == "recorded"
    assert len(rows(client)) == 1
    assert client.sent == ["[SALE] 💰 cakto · IA Pro · R$19.90 · approved"]


def test_send_sale_alert_gateway_on_with_explicit_provider(client, gateway_on):
    sent = []
    normalized = sales.normalize_payload("cakto", sale_payload())
    result = sales.send_sale_alert(
        {k: v for k, v in normalized.items() if k != "buyer_email"},
        provider=FakeProvider(sent),
    )
    assert result["sent"] is True
    assert sent == ["[SALE] 💰 cakto · IA Pro · R$19.90 · approved"]
    events = _sale_events(gateway_on)
    assert len(events) == 1
    assert events[0]["payload"]["dedupe_key"] == "cakto:evt-1"


def test_summary_route_requires_bearer_and_aggregates(client):
    assert post_sale(client).status_code == 200

    assert client.get("/api/sales/summary").status_code == 401

    response = client.get(
        "/api/sales/summary", headers={"Authorization": "Bearer test-api-token"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total"]["count"] == 1
    assert body["total"]["revenue_cents"] == 1990
    assert body["total"]["by_platform"]["cakto"]["count"] == 1
    assert "buyer" not in json.dumps(body).lower()


def test_summary_route_zeroes_without_db(client):
    response = client.get(
        "/api/sales/summary", headers={"Authorization": "Bearer test-api-token"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total"]["count"] == 0
    assert body["total"]["revenue_cents"] == 0
