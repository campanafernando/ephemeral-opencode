"""Exact panel `/api/sales/summary` shape, built from aggregate rows.

Both the Postgres store and the test fake return the same intermediate
structure, so the shape lives here once:

    section = (count, revenue_cents, platform_rows, status_rows)
    platform_rows = [(platform, count, revenue_cents), ...]
    status_rows   = [(status, count, revenue_cents), ...]

Revenue excludes refunded/refused/cancelled/pending, matching panel/app.py.
"""

from __future__ import annotations

Section = tuple[int, int, list[tuple[str, int, int]], list[tuple[str, int, int]]]


def _section(
    count: int,
    revenue: int,
    platform_rows: list[tuple[str, int, int]],
    status_rows: list[tuple[str, int, int]],
) -> dict:
    by_platform = {
        str(name): {
            "count": int(n),
            "revenue_cents": int(rev),
            "amount_cents": int(rev),
        }
        for name, n, rev in platform_rows
    }
    by_status = {
        str(name): {
            "count": int(n),
            "revenue_cents": int(rev),
            "amount_cents": int(rev),
        }
        for name, n, rev in status_rows
    }
    return {
        "count": int(count),
        "revenue_cents": int(revenue),
        "amount_cents": int(revenue),
        "by_platform": by_platform,
        "by_status": by_status,
        "platforms": [
            {
                "platform": str(name),
                "count": int(n),
                "revenue_cents": int(rev),
                "amount_cents": int(rev),
            }
            for name, n, rev in platform_rows
        ],
        "statuses": [
            {
                "status": str(name),
                "count": int(n),
                "revenue_cents": int(rev),
                "amount_cents": int(rev),
            }
            for name, n, rev in status_rows
        ],
    }


def build_summary(today: Section, total: Section) -> dict:
    """Return exactly what the panel expects (it adds ``reachable`` itself)."""
    total_section = _section(*total)
    return {
        "today": _section(*today),
        "total": total_section,
        "by_platform": total_section["platforms"],
        "by_status": total_section["statuses"],
    }


def empty_summary() -> dict:
    empty: Section = (0, 0, [], [])
    return build_summary(empty, empty)
