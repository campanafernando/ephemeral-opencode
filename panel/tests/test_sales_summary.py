"""GET /api/sales/summary: cookie auth, today/total GROUP BY, revenue rules."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone

SCHEMA = (
    "CREATE TABLE sales_events("
    "platform TEXT NOT NULL, event_id TEXT NOT NULL, product TEXT, "
    "amount_cents INTEGER, currency TEXT, status TEXT, created_at TEXT, "
    "utm_json TEXT, PRIMARY KEY(platform, event_id))"
)


def _seed(tmp_path, monkeypatch):
    db = tmp_path / "sales.db"
    monkeypatch.setenv("SALES_DB_PATH", str(db))
    now = datetime.now(timezone.utc)
    old = now - timedelta(days=2)
    rows = [
        ("cakto", "evt-today-approved", "IA Pro", 1990, "BRL", "approved", now.isoformat(), "{}"),
        ("kiwify", "evt-today-refunded", "Curso K", 4970, "BRL", "refunded", now.isoformat(), "{}"),
        ("cakto", "evt-old-approved", "IA Pro", 1000, "BRL", "approved", old.isoformat(), "{}"),
    ]
    conn = sqlite3.connect(str(db))
    try:
        conn.execute(SCHEMA)
        conn.executemany("INSERT INTO sales_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        conn.commit()
    finally:
        conn.close()
    return db


def test_summary_401_without_cookie(client, tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    assert client.get("/api/sales/summary").status_code == 401


def test_summary_200_with_cookie_today_and_total(auth_client, tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    response = auth_client.get("/api/sales/summary")
    assert response.status_code == 200
    data = response.json()

    today = data["today"]
    assert today["count"] == 2
    # refunded row does not count as revenue
    assert today["revenue_cents"] == 1990
    assert today["by_platform"]["cakto"] == {"count": 1, "revenue_cents": 1990, "amount_cents": 1990}
    assert today["by_status"]["refunded"]["count"] == 1
    assert today["by_status"]["refunded"]["revenue_cents"] == 0
    assert today["by_status"]["approved"]["revenue_cents"] == 1990

    total = data["total"]
    assert total["count"] == 3
    assert total["revenue_cents"] == 2990
    assert total["by_platform"]["cakto"]["count"] == 2
    assert total["by_platform"]["cakto"]["revenue_cents"] == 2990

    top_platforms = {row["platform"]: row for row in data["by_platform"]}
    assert top_platforms["cakto"]["count"] == 2
    assert top_platforms["kiwify"]["revenue_cents"] == 0
    top_statuses = {row["status"]: row for row in data["by_status"]}
    assert top_statuses["approved"]["count"] == 2


def test_summary_missing_db_returns_zero_200(auth_client, tmp_path, monkeypatch):
    monkeypatch.setenv("SALES_DB_PATH", str(tmp_path / "does-not-exist.db"))
    response = auth_client.get("/api/sales/summary")
    assert response.status_code == 200
    data = response.json()
    assert data["today"]["count"] == 0
    assert data["today"]["revenue_cents"] == 0
    assert data["today"]["by_platform"] == {}
    assert data["total"]["count"] == 0
    assert data["by_platform"] == []


def test_summary_db_without_table_returns_zero_200(auth_client, tmp_path, monkeypatch):
    db = tmp_path / "empty.db"
    sqlite3.connect(str(db)).close()  # arquivo existe, tabela não
    monkeypatch.setenv("SALES_DB_PATH", str(db))
    response = auth_client.get("/api/sales/summary")
    assert response.status_code == 200
    assert response.json()["total"]["count"] == 0
    assert os.path.exists(db)


def test_summary_has_no_pii(auth_client, tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    response = auth_client.get("/api/sales/summary")
    assert response.status_code == 200
    body = response.text.lower()
    assert "buyer_email" not in body
    assert "@" not in body


def test_summary_proxies_when_no_local_db(auth_client, panel, monkeypatch, tmp_path):
    monkeypatch.setenv("SALES_DB_PATH", str(tmp_path / "missing.db"))
    payload = {
        "today": {"count": 1, "revenue_cents": 100},
        "total": {"count": 1, "revenue_cents": 100},
        "by_platform": [],
        "by_status": [],
    }

    async def fake():
        return payload

    monkeypatch.setattr(panel, "fetch_sales_summary", fake)
    response = auth_client.get("/api/sales/summary")
    assert response.status_code == 200
    body = response.json()
    assert body["reachable"] is True
    assert body["today"]["count"] == 1


def test_summary_unreachable_when_no_local_db_and_proxy_fails(
    auth_client, panel, monkeypatch, tmp_path
):
    monkeypatch.setenv("SALES_DB_PATH", str(tmp_path / "missing.db"))

    async def fake():
        return None

    monkeypatch.setattr(panel, "fetch_sales_summary", fake)
    response = auth_client.get("/api/sales/summary")
    assert response.status_code == 200
    body = response.json()
    assert body["reachable"] is False
    assert body["total"]["count"] == 0
