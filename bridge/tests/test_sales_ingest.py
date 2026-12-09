"""Sales ingestion: legacy webhook semantics on the bridge, plus internal events.

Fixtures adapted from the legacy sales tests: flag-off,
secret/HMAC auth, per-platform normalization, dedupe, refund-update, no PII.
Gateway-event tests from the legacy suite are intentionally not ported
(the bridge has no gateway; the alert goes through notify/outbox instead).
"""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.sales import PLATFORMS, normalize_payload
from tests.conftest import INTERNAL, SALES
from tests.fakes import FakeOpenCode, FakeStore

SECRET = "test-sales-secret"
BUYER_EMAIL = "buyer@example.com"


def _settings(**over) -> Settings:
    base = {
        "internal_token": INTERNAL,
        "database_url": "postgresql://fake/fake",
        "sales_tokens": (INTERNAL, SALES),
        "sales_webhook_enabled": True,
        "sales_webhook_secrets": {p.upper(): SECRET for p in sorted(PLATFORMS)},
        "sales_notify_bot_slug": "demo",
    }
    base.update(over)
    return Settings(**base)


@pytest.fixture
def ingest():
    store = FakeStore()
    app = create_app(settings=_settings(), store=store, opencode=FakeOpenCode())
    with TestClient(app) as client:
        client.headers.update({"Authorization": "Bearer %s" % INTERNAL})
        client.store = store  # type: ignore[attr-defined]
        yield client


def rows(client) -> list[dict]:
    return sorted(client.store.sale_events.values(), key=lambda r: r["event_id"])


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


# --------------------------------------------------------------------------- #
# normalization (legacy semantics, incl. cents vs reais)
# --------------------------------------------------------------------------- #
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
    normalized = normalize_payload(platform, payload)
    got = (
        normalized["event_id"],
        normalized["product"],
        normalized["amount_cents"],
        normalized["currency"],
        normalized["status"],
    )
    assert got == expected
    assert normalized["platform"] == platform
    # buyer fields are never extracted, let alone stored
    assert "buyer_email" not in normalized
    assert BUYER_EMAIL not in json.dumps(normalized)


def test_normalize_refund_status_from_lemonsqueezy_event():
    payload = {
        "meta": {"event_name": "order_refunded"},
        "data": {"id": "ls1", "attributes": {"status": "refunded", "total": 990, "currency": "USD"}},
    }
    assert normalize_payload("lemonsqueezy", payload)["status"] == "refunded"


def test_normalize_reais_string_and_pt_br_formatting():
    decimal = normalize_payload("cakto", {"id": "x", "price": "19.90", "status": "approved"})
    assert decimal["amount_cents"] == 1990
    pt_br = normalize_payload("cakto", {"id": "x", "amount": "1.234,56", "status": "approved"})
    assert pt_br["amount_cents"] == 123456
    int_string = normalize_payload("cakto", {"id": "x", "amount": "1990", "status": "approved"})
    assert int_string["amount_cents"] == 1990  # integer string: already cents


def test_normalize_unknown_platform_and_non_object_raise():
    with pytest.raises(ValueError):
        normalize_payload("stripe", {"id": "x"})
    with pytest.raises(ValueError):
        normalize_payload("cakto", [1, 2])


# --------------------------------------------------------------------------- #
# public webhook
# --------------------------------------------------------------------------- #
def test_flag_off_returns_200_not_configured(client, store):
    # conftest settings default SALES_WEBHOOK_ENABLED off (legacy default)
    response = post_sale(client)
    assert response.status_code == 200
    assert response.json() == {"status": "not_configured"}
    assert store.sale_events == {}
    assert store.alert_rows == []


def test_valid_secret_recorded_alerts_without_pii(ingest, caplog):
    response = post_sale(ingest)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "recorded"
    assert data["action"] == "inserted"
    assert data["event_id"] == "evt-1"

    stored = rows(ingest)
    assert len(stored) == 1
    row = stored[0]
    assert row["platform"] == "cakto"
    assert row["product"] == "IA Pro"
    assert row["amount_cents"] == 1990
    assert row["currency"] == "BRL"
    assert row["status"] == "approved"
    assert row["utm"] == {"utm_source": "instagram"}
    assert BUYER_EMAIL not in str(stored)
    assert "buyer" not in str(stored).lower()
    assert BUYER_EMAIL not in caplog.text

    assert len(ingest.store.alert_rows) == 1
    alert = ingest.store.alert_rows[0]
    assert alert["source"] == "sales"
    assert alert["bot_slug"] == "demo"
    assert alert["dedupe_key"] == "sale:cakto:evt-1:approved"
    assert alert["title"] == "[SALE] 💰 cakto · IA Pro · R$19.90 · approved"
    assert BUYER_EMAIL not in str(alert)
    assert list(ingest.store.outbox) == ["alert:sale:cakto:evt-1:approved"]


def test_valid_hmac_signature_and_sha256_prefix_replay(ingest):
    payload = {"order_id": "k1", "amount_cents": 4970, "product_name": "Curso K", "event": "order_approved"}
    body = json.dumps(payload).encode()
    signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    first = ingest.post(
        "/api/sales/webhook/kiwify",
        content=body,
        headers={"Content-Type": "application/json", "X-Sales-Signature": signature},
    )
    assert first.status_code == 200
    assert first.json()["status"] == "recorded"
    # ``sha256=``-prefixed form is accepted too (exact replay -> duplicate)
    second = ingest.post(
        "/api/sales/webhook/kiwify",
        content=body,
        headers={"Content-Type": "application/json", "X-Sales-Signature": f"sha256={signature}"},
    )
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"
    assert len(rows(ingest)) == 1


def test_invalid_signature_403_and_nothing_recorded(ingest):
    response = post_sale(ingest, headers={"X-Sales-Secret": "wrong"})
    assert response.status_code == 403
    assert response.json() == {"status": "invalid_signature"}
    assert rows(ingest) == []
    assert ingest.store.alert_rows == []


def test_invalid_hmac_403(ingest):
    response = ingest.post(
        "/api/sales/webhook/cakto",
        json=sale_payload(),
        headers={"X-Sales-Signature": "deadbeef"},
    )
    assert response.status_code == 403
    assert response.json() == {"status": "invalid_signature"}


def test_enabled_without_secret_env_403_not_configured():
    store = FakeStore()
    settings = _settings(sales_webhook_secrets={})
    app = create_app(settings=settings, store=store, opencode=FakeOpenCode())
    with TestClient(app) as client:
        response = client.post(
            "/api/sales/webhook/cakto",
            json=sale_payload(),
            headers={"X-Sales-Secret": SECRET},
        )
    assert response.status_code == 403
    assert response.json() == {"status": "not_configured"}
    assert store.sale_events == {}


def test_unknown_platform_404(ingest):
    response = post_sale(ingest, platform="stripe")
    assert response.status_code == 404
    assert response.json()["status"] == "unknown_platform"


def test_replay_twice_is_one_event_one_alert(ingest):
    assert post_sale(ingest).json()["action"] == "inserted"
    second = post_sale(ingest)
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"
    assert len(rows(ingest)) == 1
    assert len(ingest.store.alert_rows) == 1


def test_refund_updates_status_without_duplicate_row(ingest):
    assert post_sale(ingest).json()["action"] == "inserted"
    refund = post_sale(ingest, sale_payload(status="refunded"))
    assert refund.status_code == 200
    assert refund.json()["action"] == "updated"
    stored = rows(ingest)
    assert len(stored) == 1
    assert stored[0]["status"] == "refunded"
    assert stored[0]["amount_cents"] == 1990  # amount untouched; summary excludes it
    assert ingest.store.alert_rows[-1]["title"].endswith("· refunded")
    assert ingest.store.alert_rows[-1]["dedupe_key"] == "sale:cakto:evt-1:refunded"
    # replaying the refund itself is a no-op duplicate
    assert post_sale(ingest, sale_payload(status="refunded")).json()["status"] == "duplicate"
    assert len(rows(ingest)) == 1
    assert len(ingest.store.alert_rows) == 2


def test_refund_as_first_event_inserts_refunded_row(ingest):
    response = post_sale(ingest, sale_payload(status="refunded"))
    assert response.json()["action"] == "inserted"
    assert rows(ingest)[0]["status"] == "refunded"


def test_invalid_json_400_never_5xx(ingest):
    response = ingest.post(
        "/api/sales/webhook/cakto",
        content=b"{not-json",
        headers={"X-Sales-Secret": SECRET, "Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert response.json()["status"] == "invalid_json"
    assert rows(ingest) == []


def test_non_object_payload_400(ingest):
    response = ingest.post(
        "/api/sales/webhook/cakto",
        json=[1, 2, 3],
        headers={"X-Sales-Secret": SECRET},
    )
    assert response.status_code == 400
    assert response.json()["status"] == "invalid_payload"


def test_too_large_body_413(ingest):
    response = ingest.post(
        "/api/sales/webhook/cakto",
        content=b"x" * (64 * 1024 + 1),
        headers={"X-Sales-Secret": SECRET, "Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json() == {"status": "too_large"}
    assert rows(ingest) == []


def test_notify_failure_never_breaks_ingestion():
    class BrokenNotify(FakeStore):
        async def notify(self, **kwargs):
            raise RuntimeError("outbox down")

    store = BrokenNotify()
    app = create_app(settings=_settings(), store=store, opencode=FakeOpenCode())
    with TestClient(app) as client:
        response = client.post(
            "/api/sales/webhook/cakto",
            json=sale_payload(),
            headers={"X-Sales-Secret": SECRET},
        )
    assert response.status_code == 200
    assert response.json()["action"] == "inserted"
    assert len(store.sale_events) == 1


def test_ingested_sale_feeds_summary_today_and_total(ingest):
    post_sale(ingest)
    summary = ingest.get(
        "/api/sales/summary", headers={"Authorization": "Bearer %s" % SALES}
    ).json()
    assert summary["today"]["count"] == 1
    assert summary["today"]["revenue_cents"] == 1990
    assert summary["total"]["by_platform"]["cakto"]["count"] == 1

    post_sale(ingest, sale_payload(status="refunded"))
    summary = ingest.get(
        "/api/sales/summary", headers={"Authorization": "Bearer %s" % SALES}
    ).json()
    assert summary["today"]["count"] == 1
    assert summary["today"]["revenue_cents"] == 0  # refunded rows earn nothing


# --------------------------------------------------------------------------- #
# internal events (Bearer)
# --------------------------------------------------------------------------- #
def _event_body(**over):
    body = {
        "platform": "cakto",
        "event_id": "evt-9",
        "product": "IA Pro",
        "amount_cents": 1990,
        "currency": "BRL",
        "status": "approved",
        "utm": {"utm_source": "instagram"},
    }
    body.update(over)
    return body


def test_internal_event_inserted_duplicate_refund(ingest):
    first = ingest.post("/v1/sales/events", json=_event_body())
    assert first.status_code == 200
    assert first.json() == {
        "status": "recorded",
        "action": "inserted",
        "platform": "cakto",
        "event_id": "evt-9",
    }
    assert len(ingest.store.alert_rows) == 1

    second = ingest.post("/v1/sales/events", json=_event_body())
    assert second.json()["status"] == "duplicate"
    assert len(rows(ingest)) == 1
    assert len(ingest.store.alert_rows) == 1

    refund = ingest.post("/v1/sales/events", json=_event_body(status="refunded"))
    assert refund.json()["action"] == "updated"
    assert rows(ingest)[0]["status"] == "refunded"
    assert len(ingest.store.alert_rows) == 2


def test_internal_event_requires_internal_bearer(ingest, sales_auth):
    no_auth = ingest.post(
        "/v1/sales/events", json=_event_body(), headers={"Authorization": ""}
    )
    assert no_auth.status_code == 401
    # the read-only sales token must not be able to write
    sales_only = ingest.post("/v1/sales/events", json=_event_body(), headers=sales_auth)
    assert sales_only.status_code == 401
    assert rows(ingest) == []


def test_internal_event_unknown_platform_is_400_envelope(ingest):
    response = ingest.post("/v1/sales/events", json=_event_body(platform="stripe"))
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "unknown_platform"
    assert rows(ingest) == []


def test_internal_event_ignores_buyer_email_extra_field(ingest):
    response = ingest.post(
        "/v1/sales/events", json=_event_body(buyer_email=BUYER_EMAIL)
    )
    assert response.status_code == 200
    assert response.json()["action"] == "inserted"
    assert BUYER_EMAIL not in str(rows(ingest))
    assert BUYER_EMAIL not in str(ingest.store.alert_rows)


def test_internal_event_works_with_webhook_flag_off():
    store = FakeStore()
    settings = _settings(sales_webhook_enabled=False, sales_webhook_secrets={})
    app = create_app(settings=settings, store=store, opencode=FakeOpenCode())
    with TestClient(app) as client:
        client.headers.update({"Authorization": "Bearer %s" % INTERNAL})
        response = client.post("/v1/sales/events", json=_event_body())
    assert response.status_code == 200
    assert response.json()["action"] == "inserted"


# --------------------------------------------------------------------------- #
# settings
# --------------------------------------------------------------------------- #
def test_settings_reads_sales_webhook_env():
    settings = Settings.from_env(
        {
            "INTERNAL_TOKEN": INTERNAL,
            "SALES_WEBHOOK_ENABLED": "1",
            "CAKTO_WEBHOOK_SECRET": " secret-a ",
            "KIWIFY_WEBHOOK_SECRET": "secret-b",
            "SALES_NOTIFY_BOT_SLUG": "demo",
        }
    )
    assert settings.sales_webhook_enabled is True
    assert settings.sales_webhook_secrets == {"CAKTO": "secret-a", "KIWIFY": "secret-b"}
    assert settings.sales_notify_bot_slug == "demo"

    default = Settings.from_env({"INTERNAL_TOKEN": INTERNAL})
    assert default.sales_webhook_enabled is False
    assert default.sales_webhook_secrets == {}
    assert default.sales_notify_bot_slug is None
