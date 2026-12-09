"""Postgres access for the canary. One pool, one class, explicit SQL."""

from __future__ import annotations

import logging
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from .sales import Section

log = logging.getLogger("bridge.db")

REVENUE = (
    "COALESCE(SUM(CASE WHEN status NOT IN "
    "('refunded','refused','cancelled','pending') "
    "THEN amount_cents ELSE 0 END), 0)"
)
TODAY = (
    "WHERE created_at >= "
    "date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' "
    "AND created_at < "
    "date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' "
    "+ interval '1 day'"
)


class PostgresStore:
    def __init__(
        self,
        database_url: str,
        *,
        min_size: int = 1,
        max_size: int = 5,
    ) -> None:
        self._pool = AsyncConnectionPool(
            database_url,
            min_size=min_size,
            max_size=max_size,
            open=False,
            timeout=5,
            kwargs={"autocommit": True, "row_factory": dict_row},
        )

    async def open(self) -> None:
        await self._pool.open(wait=True, timeout=10)

    async def close(self) -> None:
        await self._pool.close()

    # ------------------------------------------------------------------ health
    async def ping(self) -> bool:
        try:
            async with self._pool.connection() as conn:
                await conn.execute("SELECT 1")
            return True
        except Exception as exc:  # noqa: BLE001 - readiness must never raise
            log.warning("pg ping failed: %s", type(exc).__name__)
            return False

    # ------------------------------------------------------------------- bots
    _BOT_SELECT = """
            SELECT b.slug, b.telegram_username, b.enabled, b.default_model,
                   b.default_agent, b.directory,
                   f.display_name, f.domain, f.emoji,
                   (SELECT s.opencode_session_id FROM bot_session s
                     WHERE s.bot_slug = b.slug AND s.is_current
                     ORDER BY s.id DESC LIMIT 1) AS current_session_id
              FROM bot b
              JOIN front f ON f.slug = b.slug
    """

    async def get_bot(self, slug: str) -> dict[str, Any] | None:
        async with self._pool.connection() as conn:
            row = await (
                await conn.execute(self._BOT_SELECT + " WHERE b.slug = %s", (slug,))
            ).fetchone()
        return row

    async def list_bots(self) -> list[dict[str, Any]]:
        async with self._pool.connection() as conn:
            rows = await (
                await conn.execute(self._BOT_SELECT + " ORDER BY b.slug")
            ).fetchall()
        return list(rows)

    async def current_session(self, slug: str) -> dict[str, Any] | None:
        sql = """
            SELECT id, opencode_session_id, directory, model, agent, status,
                   is_current, COALESCE(last_used_at, created_at) AS last_used_at
              FROM bot_session
             WHERE bot_slug = %s AND is_current
             LIMIT 1
        """
        async with self._pool.connection() as conn:
            return await (await conn.execute(sql, (slug,))).fetchone()

    async def session_count(self, slug: str) -> int:
        sql = "SELECT count(*) AS n FROM bot_session WHERE bot_slug = %s"
        async with self._pool.connection() as conn:
            row = await (await conn.execute(sql, (slug,))).fetchone()
        return int(row["n"]) if row else 0

    async def save_session(
        self,
        slug: str,
        session_id: str,
        directory: str,
        model: str,
        agent: str,
    ) -> dict[str, Any]:
        """Retire the current pointer and install ``session_id`` as current."""
        async with self._pool.connection() as conn:
            async with conn.transaction():
                await conn.execute(
                    """
                    UPDATE bot_session
                       SET is_current = false, status = 'recycled',
                           recycled_at = now()
                     WHERE bot_slug = %s AND is_current
                    """,
                    (slug,),
                )
                row = await (
                    await conn.execute(
                        """
                        INSERT INTO bot_session
                            (bot_slug, opencode_session_id, directory, model,
                             agent, status, is_current, last_used_at)
                        VALUES (%s, %s, %s, %s, %s, 'idle', true, now())
                        ON CONFLICT (bot_slug, opencode_session_id) DO UPDATE
                           SET directory = EXCLUDED.directory,
                               model = EXCLUDED.model,
                               agent = EXCLUDED.agent,
                               status = 'idle',
                               is_current = true,
                               recycled_at = NULL,
                               last_used_at = now()
                        RETURNING opencode_session_id, directory, model, agent,
                                  status, is_current
                        """,
                        (slug, session_id, directory, model, agent),
                    )
                ).fetchone()
        return row

    # --------------------------------------------------------------- poller
    async def get_offset(self, slug: str) -> int | None:
        sql = 'SELECT "offset" FROM bot_poll_offsets WHERE bot_slug = %s'
        async with self._pool.connection() as conn:
            row = await (await conn.execute(sql, (slug,))).fetchone()
        if row is None or row["offset"] is None:
            return None
        return int(row["offset"])

    async def set_offset(self, slug: str, offset: int) -> None:
        sql = """
            INSERT INTO bot_poll_offsets (bot_slug, "offset", updated_at)
            VALUES (%s, %s, now())
            ON CONFLICT (bot_slug) DO UPDATE
               SET "offset" = EXCLUDED."offset", updated_at = now()
        """
        async with self._pool.connection() as conn:
            await conn.execute(sql, (slug, int(offset)))

    async def heartbeat(self, slug: str) -> None:
        """Register the poller without clobbering an existing offset."""
        sql = """
            INSERT INTO bot_poll_offsets (bot_slug, "offset", updated_at)
            VALUES (%s, 0, now())
            ON CONFLICT (bot_slug) DO UPDATE SET updated_at = now()
        """
        async with self._pool.connection() as conn:
            await conn.execute(sql, (slug,))

    async def append_message(
        self, slug: str, chat_key: str, role: str, content: str
    ) -> None:
        sql = """
            INSERT INTO bot_messages (bot_slug, chat_key, role, content)
            VALUES (%s, %s, %s, %s)
        """
        async with self._pool.connection() as conn:
            await conn.execute(sql, (slug, chat_key, role, str(content)[:8000]))

    async def messages(
        self, slug: str, *, chat_key: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT role, content, created_at
              FROM bot_messages
             WHERE bot_slug = %s
        """
        args: list[Any] = [slug]
        if chat_key is not None:
            sql += " AND chat_key = %s"
            args.append(chat_key)
        sql += " ORDER BY id DESC LIMIT %s"
        args.append(max(1, min(int(limit), 200)))
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(sql, tuple(args))).fetchall()
        return list(reversed(rows))

    async def prune_messages(
        self, slug: str, chat_key: str, *, keep: int = 20, days: int = 7
    ) -> None:
        """Best-effort retention: newest ``keep`` rows and at most ``days``."""
        age_sql = """
            DELETE FROM bot_messages
             WHERE bot_slug = %s AND chat_key = %s
               AND created_at < now() - make_interval(days => %s)
        """
        keep_sql = """
            DELETE FROM bot_messages
             WHERE bot_slug = %s AND chat_key = %s
               AND id NOT IN (
                   SELECT id FROM bot_messages
                    WHERE bot_slug = %s AND chat_key = %s
                    ORDER BY id DESC LIMIT %s
               )
        """
        async with self._pool.connection() as conn:
            async with conn.transaction():
                await conn.execute(age_sql, (slug, chat_key, max(1, int(days))))
                await conn.execute(
                    keep_sql,
                    (slug, chat_key, slug, chat_key, max(1, int(keep))),
                )

    async def list_pollers(self) -> list[dict[str, Any]]:
        sql = """
            SELECT bot_slug AS slug, "offset" AS "offset", updated_at
              FROM bot_poll_offsets
             ORDER BY bot_slug
        """
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(sql)).fetchall()
        return list(rows)

    # ------------------------------------------------------------ idempotency
    async def idempotency_get(self, scope: str, key: str) -> dict[str, Any] | None:
        sql = """
            SELECT encode(request_sha256, 'hex') AS sha, response
              FROM idempotency_key
             WHERE scope = %s AND key = %s AND expires_at > now()
        """
        async with self._pool.connection() as conn:
            return await (await conn.execute(sql, (scope, key))).fetchone()

    async def idempotency_put(
        self,
        scope: str,
        key: str,
        sha_hex: str,
        response: dict[str, Any],
        ttl_hours: int,
    ) -> None:
        sql = """
            INSERT INTO idempotency_key
                (scope, key, request_sha256, response, expires_at)
            VALUES (%s, %s, decode(%s, 'hex'), %s,
                    now() + make_interval(hours => %s))
            ON CONFLICT (scope, key) DO NOTHING
        """
        async with self._pool.connection() as conn:
            await conn.execute(
                sql, (scope, key, sha_hex, Jsonb(response), int(ttl_hours))
            )

    # ----------------------------------------------------------------- notify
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
        async with self._pool.connection() as conn:
            async with conn.transaction():
                row = await (
                    await conn.execute(
                        """
                        INSERT INTO alert
                            (dedupe_key, source, severity, title, body,
                             bot_slug, payload)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (dedupe_key) DO NOTHING
                        RETURNING id
                        """,
                        (
                            dedupe_key,
                            source,
                            severity,
                            title,
                            body,
                            bot_slug,
                            Jsonb(payload),
                        ),
                    )
                ).fetchone()
                if row is not None:
                    alert_id = int(row["id"])
                    await conn.execute(
                        """
                        INSERT INTO outbox (topic, payload, idempotency_key)
                        VALUES ('alert.notify', %s, %s)
                        ON CONFLICT (idempotency_key) DO NOTHING
                        """,
                        (
                            Jsonb(
                                {
                                    "alert_id": alert_id,
                                    "dedupe_key": dedupe_key,
                                    "source": source,
                                    "severity": severity,
                                    "title": title,
                                    "bot_slug": bot_slug,
                                }
                            ),
                            "alert:%s" % dedupe_key,
                        ),
                    )
                    return alert_id, False

                existing = await (
                    await conn.execute(
                        "SELECT id FROM alert WHERE dedupe_key = %s",
                        (dedupe_key,),
                    )
                ).fetchone()
        if existing is None:  # pragma: no cover - conflict implies a row
            raise RuntimeError("alert upsert lost the row")
        return int(existing["id"]), True

    # ------------------------------------------------------------------ sales
    async def record_sale(self, normalized: dict[str, Any]) -> str:
        """Upsert one sale; return ``inserted`` / ``duplicate`` / ``updated``.

        Faithful to the legacy store: a refund for an existing
        ``(platform, event_id)`` flips that row's status in place (amount
        untouched; revenue exclusion happens at summary time) and never
        inserts a second revenue-bearing row. ``created_at`` defaults to
        ``now()``; the summary's UTC today boundary reads it unchanged.
        Only the normalized keys are written — no buyer/PII field exists.
        """
        platform = str(normalized.get("platform") or "").strip().lower()
        event_id = str(normalized.get("event_id") or "").strip()
        if not platform or not event_id:
            raise ValueError("platform and event_id are required")
        try:
            amount_cents = int(normalized.get("amount_cents") or 0)
        except (TypeError, ValueError):
            amount_cents = 0
        status = str(normalized.get("status") or "approved")
        utm = normalized.get("utm") if isinstance(normalized.get("utm"), dict) else {}

        async with self._pool.connection() as conn:
            row = await (
                await conn.execute(
                    """
                    INSERT INTO sales_event
                        (platform, event_id, product, amount_cents, currency, status, utm)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (platform, event_id) DO NOTHING
                    RETURNING platform
                    """,
                    (
                        platform,
                        event_id,
                        str(normalized.get("product") or ""),
                        amount_cents,
                        str(normalized.get("currency") or "BRL"),
                        status,
                        Jsonb(utm),
                    ),
                )
            ).fetchone()
            if row is not None:
                return "inserted"
            if status != "refunded":
                return "duplicate"
            # Atomic refund flip: only the caller that moves the row out of
            # a non-refunded status gets a row back (-> "updated").
            row = await (
                await conn.execute(
                    """
                    UPDATE sales_event SET status = 'refunded'
                     WHERE platform = %s AND event_id = %s
                       AND status IS DISTINCT FROM 'refunded'
                    RETURNING platform
                    """,
                    (platform, event_id),
                )
            ).fetchone()
            return "updated" if row is not None else "duplicate"

    async def _section(self, conn: Any, where: str) -> Section:
        total = await (
            await conn.execute(
                "SELECT count(*) AS n, %s AS revenue FROM sales_event %s"
                % (REVENUE, where)
            )
        ).fetchone()
        platforms = await (
            await conn.execute(
                "SELECT platform, count(*) AS n, %s AS revenue "
                "FROM sales_event %s GROUP BY platform ORDER BY platform"
                % (REVENUE, where)
            )
        ).fetchall()
        statuses = await (
            await conn.execute(
                "SELECT status, count(*) AS n, %s AS revenue "
                "FROM sales_event %s GROUP BY status ORDER BY status"
                % (REVENUE, where)
            )
        ).fetchall()
        return (
            int(total["n"]),
            int(total["revenue"]),
            [(r["platform"], int(r["n"]), int(r["revenue"])) for r in platforms],
            [(r["status"], int(r["n"]), int(r["revenue"])) for r in statuses],
        )

    async def sales_summary(self) -> dict[str, Section]:
        async with self._pool.connection() as conn:
            today = await self._section(conn, TODAY)
            total = await self._section(conn, "")
        return {"today": today, "total": total}
