"""One-off SQLite -> Postgres copy for one bot (see build/pg-persistence.md §5).

Dry-run by default: reads the SQLite file, prints counts only, touches no
Postgres.  ``--apply`` copies bots/messages/memories/summaries/offset with
``ON CONFLICT DO NOTHING`` so a re-run over already-migrated natural keys
(memories, offsets, bots) is a no-op for those rows.  Message/summary rows
have no natural unique key in the PG schema, so re-running after a partial
apply can duplicate them; run in one transaction (the real sink does) or
from a clean target.

Summary ``covers_until_id`` values are remapped through the old->new
message id map built from ``RETURNING id``; unmapped values become NULL.

No message/memory content and no DATABASE_URL are ever printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Optional

from config import legacy_env_prefix
from memory import _tags_from_json
from pg_memory import SCHEMA_STATEMENTS as _MEMORY_SCHEMA
from pg_memory import _tags_value
from pg_store import SCHEMA_STATEMENTS as _HISTORY_SCHEMA
from pg_store import _cursor, _epoch_to_dt, _pool_conn, _row_get, _tx

_SCHEMA = tuple(dict.fromkeys(_HISTORY_SCHEMA + _MEMORY_SCHEMA))

SQL_BOT = (
    "INSERT INTO bots (bot_slug, session_id) VALUES (%s, %s) "
    "ON CONFLICT (bot_slug) DO NOTHING"
)
SQL_MESSAGE = (
    "INSERT INTO bot_messages (bot_slug, chat_key, role, content, created_at) "
    "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id"
)
SQL_MEMORY = (
    "INSERT INTO bot_memories (bot_slug, chat_key, kind, \"key\", value, tags, "
    "source, confidence, created_at, updated_at, expires_at, last_used_at) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
    "ON CONFLICT (bot_slug, chat_key, kind, \"key\") DO NOTHING RETURNING id"
)
SQL_SUMMARY = (
    "INSERT INTO bot_memory_summaries "
    "(bot_slug, chat_key, summary, covers_until_id, created_at) "
    "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id"
)
SQL_OFFSET = (
    "INSERT INTO bot_poll_offsets (bot_slug, \"offset\") VALUES (%s, %s) "
    "ON CONFLICT (bot_slug) DO NOTHING"
)


def _read_source(path: str | Path) -> dict[str, Any]:
    """Load migratable rows from SQLite; missing tables count as empty."""
    db = Path(path)
    if not db.exists():
        raise FileNotFoundError(f"sqlite file not found: {db}")
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }

        def rows(table: str, order: str) -> list[sqlite3.Row]:
            if table not in tables:
                return []
            return conn.execute(f"SELECT * FROM {table} ORDER BY {order}").fetchall()

        offset: Optional[int] = None
        if "meta" in tables:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = 'update_offset'"
            ).fetchone()
            if row is not None:
                try:
                    offset = int(row["value"])
                except (TypeError, ValueError):
                    offset = None
        return {
            "messages": rows("messages", "id"),
            "memories": rows("memories", "id"),
            "summaries": rows("memory_summaries", "id"),
            "offset": offset,
        }
    finally:
        conn.close()


def _new_id(rows: Any) -> Optional[int]:
    if not rows:
        return None
    value = _row_get(rows[0], "id", 0)
    return None if value is None else int(value)


def migrate(
    sqlite_path: str | Path,
    bot_slug: str,
    sink: Any = None,
    *,
    apply: bool = False,
    session_id: str = "",
) -> dict[str, Any]:
    """Copy (or, dry-run, only count) one bot's SQLite state.

    ``sink.execute(sql, params) -> rows`` receives every PG statement in
    apply mode.  Dry-run never calls the sink.  Returns counts only.
    """
    slug = str(bot_slug or "").strip().lower()
    if not slug:
        raise ValueError("bot_slug is required")
    source = _read_source(sqlite_path)
    result: dict[str, Any] = {
        "bot_slug": slug,
        "applied": bool(apply),
        "messages": len(source["messages"]),
        "memories": len(source["memories"]),
        "summaries": len(source["summaries"]),
        "offset": source["offset"],
    }
    if not apply:
        return result
    if sink is None:
        raise ValueError("sink is required with apply=True")

    ctx = sink if hasattr(sink, "__enter__") else nullcontext(sink)
    with ctx as execute_sink:
        execute = execute_sink.execute
        for statement in _SCHEMA:
            execute(statement, ())
        execute(SQL_BOT, (slug, session_id or None))

        message_id_map: dict[int, int] = {}
        inserted_messages = 0
        for row in source["messages"]:
            returned = execute(
                SQL_MESSAGE,
                (
                    slug,
                    str(row["chat_key"]),
                    str(row["role"]),
                    str(row["content"]),
                    _epoch_to_dt(row["created_at"]),
                ),
            )
            new_id = _new_id(returned)
            if new_id is not None:
                message_id_map[int(row["id"])] = new_id
                inserted_messages += 1

        inserted_memories = 0
        for row in source["memories"]:
            returned = execute(
                SQL_MEMORY,
                (
                    slug,
                    str(row["chat_key"]),
                    str(row["kind"]),
                    str(row["key"]),
                    str(row["value"]),
                    _tags_value(_tags_from_json(row["tags"])),
                    str(row["source"] or "user"),
                    float(row["confidence"]),
                    _epoch_to_dt(row["created_at"]),
                    _epoch_to_dt(row["updated_at"]),
                    _epoch_to_dt(row["expires_at"]),
                    _epoch_to_dt(row["last_used_at"]),
                ),
            )
            if _new_id(returned) is not None:
                inserted_memories += 1

        inserted_summaries = 0
        for row in source["summaries"]:
            covers_old = row["covers_until_id"]
            covers = (
                message_id_map.get(int(covers_old))
                if covers_old is not None
                else None
            )
            returned = execute(
                SQL_SUMMARY,
                (
                    slug,
                    str(row["chat_key"]),
                    str(row["summary"]),
                    covers,
                    _epoch_to_dt(row["created_at"]),
                ),
            )
            if _new_id(returned) is not None:
                inserted_summaries += 1

        if source["offset"] is not None:
            execute(SQL_OFFSET, (slug, int(source["offset"])))

    result.update(
        {
            "inserted_messages": inserted_messages,
            "inserted_memories": inserted_memories,
            "inserted_summaries": inserted_summaries,
            "message_id_map_size": len(message_id_map),
        }
    )
    return result


class _PoolSink:
    """One connection + one transaction for the whole copy (apply mode)."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool
        self._cms: list[Any] = []
        self._cursor: Any = None

    def __enter__(self) -> "_PoolSink":
        conn_cm = _pool_conn(self._pool)
        conn = conn_cm.__enter__()
        tx_cm = _tx(conn)
        tx_cm.__enter__()
        cur_cm = _cursor(conn)
        self._cursor = cur_cm.__enter__()
        self._cms = [cur_cm, tx_cm, conn_cm]
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        failure = None
        for cm in self._cms:
            try:
                cm.__exit__(exc_type, exc, tb)
            except Exception as err:  # noqa: BLE001 - keep unwinding
                failure = failure or err
        self._cms = []
        self._cursor = None
        if failure is not None and exc_type is None:
            raise failure
        return None

    def execute(self, sql: str, params: Any = ()) -> list[Any]:
        self._cursor.execute(sql, tuple(params or ()))
        try:
            return self._cursor.fetchall()
        except Exception:  # noqa: BLE001 - DDL without result set
            return []


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate one bot: SQLite -> Postgres")
    parser.add_argument(
        "--sqlite",
        "--db-path",
        dest="sqlite_path",
        default=os.environ.get("TELEGRAM_DB_PATH") or "/data/telegram-bot.sqlite3",
        help="source SQLite file (default: TELEGRAM_DB_PATH or /data/telegram-bot.sqlite3)",
    )
    parser.add_argument(
        "--bot-slug",
        default=(
            os.environ.get("BOT_SLUG")
            or os.environ.get("BOT_FRONT")
            or (os.environ.get(legacy_env_prefix() + "FRONT") if legacy_env_prefix() else None)
            or os.environ.get("BOT_DOMAIN")
            or (os.environ.get(legacy_env_prefix() + "DOMAIN") if legacy_env_prefix() else None)
            or ""
        ).strip().lower(),
        help="bot slug (default: BOT_SLUG / BOT_FRONT / BOT_DOMAIN env; legacy-prefixed aliases accepted)",
    )
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL", ""),
        help="Postgres URL (default: DATABASE_URL env; required only with --apply)",
    )
    parser.add_argument("--session-id", default="", help="optional bots.session_id")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="actually write to Postgres (default is a dry-run count)",
    )
    args = parser.parse_args(argv)

    if not args.bot_slug:
        parser.error("--bot-slug is required (no BOT_SLUG/BOT_FRONT/BOT_DOMAIN set)")
    if args.apply and not args.database_url:
        parser.error("--apply requires DATABASE_URL (flag or env)")

    try:
        if not args.apply:
            result = migrate(args.sqlite_path, args.bot_slug, apply=False)
        else:
            from pg_store import close_pool, get_pool

            pool = get_pool(args.database_url, 1, 1)
            try:
                result = migrate(
                    args.sqlite_path,
                    args.bot_slug,
                    sink=_PoolSink(pool),
                    apply=True,
                    session_id=args.session_id,
                )
            finally:
                close_pool()
    except (FileNotFoundError, sqlite3.Error) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1

    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
