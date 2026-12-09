"""In-memory stand-ins for Postgres and OpenCode. No network, no DB."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.opencode import UpstreamError
from app.sales import Section

EXCLUDED = {"refunded", "refused", "cancelled", "pending"}


def demo_bot(slug: str = "demo", *, enabled: bool = True) -> dict[str, Any]:
    return {
        "slug": slug,
        "display_name": "Demo",
        "domain": None,
        "emoji": "🤖",
        "enabled": enabled,
        "telegram_username": "demo_bot",
        "default_model": "opencode-go/deepseek-v4.1-flash",
        "default_agent": "plan",
        "directory": "/root/agents/%s" % slug,
    }


class FakeStore:
    def __init__(
        self,
        bots: dict[str, dict[str, Any]] | None = None,
        sales: list[tuple[str, str, int, datetime]] | None = None,
    ) -> None:
        self.bots = bots if bots is not None else {"demo": demo_bot()}
        self.sessions: dict[str, list[dict[str, Any]]] = {}
        self.alerts: dict[str, int] = {}
        self.alert_rows: list[dict[str, Any]] = []
        self.outbox: dict[str, dict[str, Any]] = {}
        self.idem: dict[tuple[str, str], dict[str, Any]] = {}
        self.sales = sales or []
        self.sale_events: dict[tuple[str, str], dict[str, Any]] = {}
        self.pg_ok = True
        self._next_alert = 1

    # lifecycle -----------------------------------------------------------
    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def ping(self) -> bool:
        return self.pg_ok

    # bots ----------------------------------------------------------------
    async def get_bot(self, slug: str) -> dict[str, Any] | None:
        bot = self.bots.get(slug)
        if bot is None:
            return None
        current = await self.current_session(slug)
        return {
            **bot,
            "current_session_id": current["opencode_session_id"] if current else None,
        }

    async def list_bots(self) -> list[dict[str, Any]]:
        return [await self.get_bot(slug) for slug in sorted(self.bots)]

    async def current_session(self, slug: str) -> dict[str, Any] | None:
        for row in self.sessions.get(slug, []):
            if row["is_current"]:
                return row
        return None

    async def session_count(self, slug: str) -> int:
        return len(self.sessions.get(slug, []))

    async def save_session(
        self,
        slug: str,
        session_id: str,
        directory: str,
        model: str,
        agent: str,
    ) -> dict[str, Any]:
        rows = self.sessions.setdefault(slug, [])
        for row in rows:
            if row["is_current"]:
                row["is_current"] = False
                row["status"] = "recycled"
        row = next(
            (r for r in rows if r["opencode_session_id"] == session_id), None
        )
        if row is None:
            row = {
                "id": len(rows) + 1,
                "opencode_session_id": session_id,
                "directory": directory,
                "model": model,
                "agent": agent,
                "status": "idle",
                "is_current": True,
            }
            rows.append(row)
        else:
            row.update(
                {
                    "directory": directory,
                    "model": model,
                    "agent": agent,
                    "status": "idle",
                    "is_current": True,
                }
            )
        return dict(row)

    # idempotency ---------------------------------------------------------
    async def idempotency_get(self, scope: str, key: str) -> dict[str, Any] | None:
        item = self.idem.get((scope, key))
        return dict(item) if item else None

    async def idempotency_put(
        self,
        scope: str,
        key: str,
        sha: str,
        response: dict[str, Any],
        ttl_hours: int,
    ) -> None:
        self.idem.setdefault((scope, key), {"sha": sha, "response": dict(response)})

    # notify --------------------------------------------------------------
    async def notify(
        self,
        *,
        source: str,
        severity: str,
        title: str,
        body: str,
        dedupe_key: str,
        bot_slug: str | None,
        payload: dict[str, Any],
    ) -> tuple[int, bool]:
        if dedupe_key in self.alerts:
            return self.alerts[dedupe_key], True
        alert_id = self._next_alert
        self._next_alert += 1
        self.alerts[dedupe_key] = alert_id
        self.alert_rows.append(
            {
                "id": alert_id,
                "dedupe_key": dedupe_key,
                "source": source,
                "severity": severity,
                "title": title,
                "body": body,
                "bot_slug": bot_slug,
                "payload": payload,
            }
        )
        self.outbox["alert:%s" % dedupe_key] = {
            "topic": "alert.notify",
            "alert_id": alert_id,
            "dedupe_key": dedupe_key,
        }
        return alert_id, False

    # sales ---------------------------------------------------------------
    async def record_sale(self, normalized: dict[str, Any]) -> str:
        """Mirror PostgresStore semantics: inserted / duplicate / refunded-update."""
        platform = str(normalized.get("platform") or "").strip().lower()
        event_id = str(normalized.get("event_id") or "").strip()
        if not platform or not event_id:
            raise ValueError("platform and event_id are required")
        try:
            amount_cents = int(normalized.get("amount_cents") or 0)
        except (TypeError, ValueError):
            amount_cents = 0
        status = str(normalized.get("status") or "approved")
        key = (platform, event_id)
        existing = self.sale_events.get(key)
        if existing is None:
            self.sale_events[key] = {
                "platform": platform,
                "event_id": event_id,
                "product": str(normalized.get("product") or ""),
                "amount_cents": amount_cents,
                "currency": str(normalized.get("currency") or "BRL"),
                "status": status,
                "utm": dict(normalized.get("utm") or {}),
                "created_at": datetime.now(timezone.utc),
            }
            return "inserted"
        if status == "refunded" and existing["status"] != "refunded":
            existing["status"] = "refunded"
            return "updated"
        return "duplicate"

    def _all_sale_rows(self) -> list[tuple[str, str, int, datetime]]:
        recorded = [
            (r["platform"], r["status"], r["amount_cents"], r["created_at"])
            for r in self.sale_events.values()
        ]
        return list(self.sales) + recorded

    async def sales_summary(self) -> dict[str, Section]:
        rows = self._all_sale_rows()
        return {
            "today": self._agg(_today_rows(rows)),
            "total": self._agg(rows),
        }

    @staticmethod
    def _agg(rows: list[tuple[str, str, int, datetime]]) -> Section:
        count = len(rows)
        revenue = sum(amount for _, status, amount, _ in rows if status not in EXCLUDED)
        platforms: dict[str, list[int]] = {}
        statuses: dict[str, list[int]] = {}
        for platform, status, amount, _ in rows:
            p = platforms.setdefault(platform, [0, 0])
            p[0] += 1
            if status not in EXCLUDED:
                p[1] += amount
            s = statuses.setdefault(status, [0, 0])
            s[0] += 1
            if status not in EXCLUDED:
                s[1] += amount
        return (
            count,
            revenue,
            [(name, v[0], v[1]) for name, v in sorted(platforms.items())],
            [(name, v[0], v[1]) for name, v in sorted(statuses.items())],
        )


def _today_rows(
    rows: list[tuple[str, str, int, datetime]]
) -> list[tuple[str, str, int, datetime]]:
    today = datetime.now(timezone.utc).date()
    return [r for r in rows if r[3].astimezone(timezone.utc).date() == today]


class FakeOpenCode:
    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []
        self.prompts: list[dict[str, Any]] = []
        self.fail: Exception | None = None
        self.info_calls = 0

    async def info(self) -> dict[str, Any]:
        self.info_calls += 1
        if self.fail:
            raise self.fail
        return {"version": "2.4.6-test"}

    async def create_session(self, **kwargs: Any) -> dict[str, Any]:
        if self.fail:
            raise self.fail
        self.created.append(kwargs)
        return {"id": kwargs["session_id"]}

    async def prompt(
        self,
        *,
        session_id: str,
        message_id: str,
        text: str,
        delivery: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.fail:
            raise self.fail
        self.prompts.append(
            {
                "session_id": session_id,
                "message_id": message_id,
                "text": text,
                "delivery": delivery,
                "metadata": metadata,
            }
        )
        return {"id": message_id}

    async def aclose(self) -> None:
        return None


def upstream_down() -> UpstreamError:
    return UpstreamError(503, "unreachable")
