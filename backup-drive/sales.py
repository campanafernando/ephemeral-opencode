"""Sales webhook ingestion: normalization, HMAC/secret auth, SQLite store, alert.

Decisions (contract):
* ``SALES_WEBHOOK_ENABLED`` OFF (default) -> caller returns 200
  ``{"status": "not_configured"}`` (see ``api.py``).
* Flag ON + per-platform secret missing -> 403 ``not_configured``;
  flag ON + secret/signature invalid -> 403 ``invalid_signature``.
* Auth is header ``X-Sales-Secret`` OR HMAC-SHA256 hex of the raw body in
  ``X-Sales-Signature`` (optional ``sha256=`` prefix), checked against env
  ``<PLATFORM>_WEBHOOK_SECRET`` (upper-cased platform).
* ``buyer_email`` is extracted during normalization but is *never* stored,
  logged or sent to Telegram: the store/alert helpers ignore that key.
* Revenue lives only in rows whose status is not refunded (a refund updates
  the existing row's status in place; it never inserts a second revenue row).
* Amounts: explicit ``*_cents`` keys and bare ints under generic amount keys
  are already cents (the six checkouts send cents ints); float or
  decimal-string amounts (``19.9`` / ``"19.90"``) are reais and are x100.
"""

from __future__ import annotations

import hashlib
import hmac
import inspect
import json
import os
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Iterator, Mapping, Optional
from urllib.parse import parse_qsl

PLATFORMS = frozenset({"cakto", "kiwify", "greenn", "lemonsqueezy", "gumroad", "etsy"})

DEFAULT_DB_PATH = "/data/sales.db"
_FLAG_ENV = "SALES_WEBHOOK_ENABLED"
_TRUTHY = frozenset({"1", "true", "yes", "on", "y", "t"})

__all__ = [
    "PLATFORMS",
    "DEFAULT_DB_PATH",
    "auth_ok",
    "connect",
    "db_path",
    "format_amount",
    "normalize_payload",
    "record_sale",
    "render_sale_alert",
    "sales_enabled",
    "secret_env_name",
    "send_sale_alert",
    "verify_hmac_sha256",
    "verify_secret",
]


# --------------------------------------------------------------------------- #
# config / auth
# --------------------------------------------------------------------------- #
def sales_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    source = os.environ if env is None else env
    return str(source.get(_FLAG_ENV) or "").strip().lower() in _TRUTHY


def secret_env_name(platform: str) -> str:
    return f"{str(platform or '').strip().upper()}_WEBHOOK_SECRET"


def db_path(env: Optional[Mapping[str, str]] = None) -> str:
    source = os.environ if env is None else env
    return str(source.get("SALES_DB_PATH") or DEFAULT_DB_PATH)


def verify_secret(provided: Optional[str], secret: str) -> bool:
    if not provided or not secret:
        return False
    return hmac.compare_digest(str(provided), str(secret))


def verify_hmac_sha256(raw_body: bytes, provided: Optional[str], secret: str) -> bool:
    """Constant-time check of a sha256 hex HMAC over the exact raw body."""
    if not provided or not secret:
        return False
    value = str(provided).strip()
    if value.lower().startswith("sha256="):
        value = value.split("=", 1)[1].strip()
    expected = hmac.new(str(secret).encode("utf-8"), raw_body or b"", hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, value.lower())


def _header(headers: Any, name: str) -> str:
    if headers is None:
        return ""
    try:
        value = headers.get(name)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        value = None
    if value:
        return str(value)
    try:
        items = headers.items()  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return ""
    for key, val in items:
        if str(key).lower() == name:
            return str(val or "")
    return ""


def auth_ok(headers: Any, raw_body: bytes, secret: str) -> bool:
    if not secret:
        return False
    if verify_secret(_header(headers, "x-sales-secret"), secret):
        return True
    return verify_hmac_sha256(raw_body, _header(headers, "x-sales-signature"), secret)


# --------------------------------------------------------------------------- #
# normalization helpers
# --------------------------------------------------------------------------- #
def _walk(value: Any, depth: int = 0) -> Iterator[Any]:
    """Yield nested containers (dicts/lists) up to a bounded depth."""
    if depth > 4:
        return
    if isinstance(value, Mapping):
        yield value
        for item in value.values():
            yield from _walk(item, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk(item, depth + 1)


def _find_by_keys(payload: Any, keys: tuple[str, ...]) -> Any:
    """First scalar value found for any of ``keys`` (key priority, then DFS)."""
    containers = list(_walk(payload))
    for key in keys:
        for container in containers:
            if key in container:
                value = container[key]  # type: ignore[index]
                if value is not None and not isinstance(value, (Mapping, list, tuple)):
                    return value
    return None


def _get_path(payload: Any, *path: str) -> Any:
    current: Any = payload
    for key in path:
        if not isinstance(current, Mapping) or key not in current:
            return None
        current = current[key]
    if isinstance(current, (Mapping, list, tuple)):
        return None
    return current


def _first_path(payload: Any, paths: tuple[tuple[str, ...], ...]) -> Any:
    for path in paths:
        value = _get_path(payload, *path)
        if value is not None and str(value).strip() != "":
            return value
    return None


def _scalar_str(value: Any, limit: int = 200) -> str:
    if value is None or isinstance(value, bool):
        return ""
    return " ".join(str(value).split())[:limit]


def _event_id(payload: Mapping[str, Any]) -> str:
    value = _first_path(
        payload,
        (
            ("event_id",),
            ("transaction_id",),
            ("order_id",),
            ("sale_id",),
            ("receipt_id",),
            ("purchase_id",),
            ("id",),
            ("data", "id"),
            ("data", "attributes", "id"),
            ("resource", "id"),
        ),
    )
    if value is None:
        value = _find_by_keys(
            payload,
            ("event_id", "transaction_id", "order_id", "sale_id", "receipt_id", "purchase_id", "id"),
        )
    text = _scalar_str(value)
    if text:
        return text
    # No stable id in the payload: fall back to a hash of the canonical body,
    # so an exact replay still dedupes instead of double-counting.
    canonical = json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _product(payload: Mapping[str, Any]) -> str:
    value = _first_path(
        payload,
        (
            ("product_name",),
            ("product", "name"),
            ("product", "title"),
            ("product",),
            ("item", "name"),
            ("item", "title"),
            ("data", "attributes", "product_name"),
            ("data", "attributes", "name"),
            ("resource", "name"),
        ),
    )
    if value is None:
        value = _find_by_keys(payload, ("product_name", "product_title", "product"))
    if value is None:
        items = payload.get("items")
        if isinstance(items, (list, tuple)) and items and isinstance(items[0], Mapping):
            value = items[0].get("name") or items[0].get("title") or items[0].get("product_name")
    if value is None:
        value = _find_by_keys(payload, ("name", "title"))
    return _scalar_str(value, limit=200)


def _to_cents(value: Any, *, already_cents: bool) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Mapping):
        inner = value.get("amount", value.get("value", value.get("price")))
        return _to_cents(inner, already_cents=already_cents)
    try:
        if already_cents:
            return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        if isinstance(value, int):
            return int(value)  # bare int under a generic amount key is cents
        text = str(value).strip().replace("R$", "").strip()
        if not text:
            return None
        if "." in text or "," in text:
            if "," in text and "." in text:  # pt-BR "1.234,56"
                text = text.replace(".", "").replace(",", ".")
            else:
                text = text.replace(",", ".")
            reais = Decimal(text)
            return int((reais * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return int(Decimal(text))  # integer string: already cents
    except (InvalidOperation, ValueError):
        return None


def _amount_cents(payload: Mapping[str, Any]) -> int:
    for key in ("amount_cents", "total_cents", "price_cents", "value_in_cents", "amountInCents"):
        value = _find_by_keys(payload, (key,))
        cents = _to_cents(value, already_cents=True)
        if cents is not None:
            return cents
    for key in ("amount", "total", "price", "total_price", "value", "total_amount", "amount_paid", "paid_amount"):
        value = _find_by_keys(payload, (key,))
        if isinstance(value, Mapping):
            cents = _to_cents(value, already_cents=False)
        else:
            cents = _to_cents(value, already_cents=False)
        if cents is not None:
            return cents
    return 0


def _currency(payload: Mapping[str, Any], platform: str) -> str:
    value = _first_path(
        payload,
        (("currency",), ("currency_code",), ("data", "attributes", "currency")),
    )
    if value is None:
        value = _find_by_keys(payload, ("currency", "currency_code", "currencyCode"))
    text = _scalar_str(value, limit=3).upper()
    if len(text) == 3 and text.isalpha():
        return text
    return "USD" if platform in {"lemonsqueezy", "etsy", "gumroad"} else "BRL"


def _map_status(raw: str) -> Optional[str]:
    text = raw.strip().lower()
    if not text:
        return None
    if any(mark in text for mark in ("refund", "reembols", "chargeback", "estorn")):
        return "refunded"
    if "cancel" in text:
        return "cancelled"
    if any(mark in text for mark in ("refused", "denied", "failed", "rejected")):
        return "refused"
    if any(mark in text for mark in ("pending", "waiting", "processing", "unpaid")):
        return "pending"
    if any(
        mark in text
        for mark in ("approved", "paid", "completed", "complete", "success", "sold", "purchased", "created")
    ):
        return "approved"
    return None


def _status(payload: Mapping[str, Any]) -> str:
    raws: list[str] = []
    status_value = _find_by_keys(payload, ("status", "event_status", "payment_status", "state"))
    if status_value is not None:
        raws.append(str(status_value))
    event_value = _find_by_keys(payload, ("event_name", "event", "event_type", "type", "action"))
    if event_value is not None:
        raws.append(str(event_value))
    # A refund marker anywhere (status or event) wins over a plain "paid".
    for raw in raws:
        mapped = _map_status(raw)
        if mapped == "refunded":
            return mapped
    for raw in raws:
        mapped = _map_status(raw)
        if mapped is not None:
            return mapped
    if raws:
        slug = " ".join(str(raws[0]).split()).lower()[:40]
        return slug or "approved"
    return "approved"


def _utm(payload: Mapping[str, Any]) -> dict[str, str]:
    found: dict[str, str] = {}
    for container in _walk(payload):
        for key, value in container.items():  # type: ignore[attr-defined]
            name = str(key).lower()
            if name == "utm" and isinstance(value, str) and "=" in value:
                for sub_key, sub_val in parse_qsl(value):
                    if sub_key.lower().startswith("utm_"):
                        found[sub_key.lower()] = str(sub_val)[:200]
            elif name == "utm" and isinstance(value, Mapping):
                for sub_key, sub_val in value.items():
                    if isinstance(sub_val, (str, int, float)) and not isinstance(sub_val, bool):
                        found[str(sub_key).lower()] = str(sub_val)[:200]
            elif name.startswith("utm_") and isinstance(value, (str, int, float)) and not isinstance(value, bool):
                found[name] = str(value)[:200]
        if len(found) >= 20:
            break
    return found


def _buyer_email(payload: Mapping[str, Any]) -> Optional[str]:
    value = _first_path(
        payload,
        (
            ("buyer", "email"),
            ("customer", "email"),
            ("payer", "email"),
            ("purchaser", "email"),
            ("buyer_email",),
            ("customer_email",),
        ),
    )
    if value is None:
        value = _find_by_keys(payload, ("buyer_email", "customer_email", "email"))
    text = _scalar_str(value, limit=254)
    return text or None


def normalize_payload(platform: str, payload: Any) -> dict[str, Any]:
    """Normalize one checkout payload to the shared sale shape.

    The returned mapping *may* carry ``buyer_email`` transiently; callers must
    not persist, log or forward it (``record_sale``/``render_sale_alert`` drop it).
    """
    plat = str(platform or "").strip().lower()
    if plat not in PLATFORMS:
        raise ValueError(f"unknown platform {plat!r}")
    if not isinstance(payload, Mapping):
        raise ValueError("payload must be an object")
    data: Mapping[str, Any] = payload
    return {
        "platform": plat,
        "event_id": _event_id(data),
        "product": _product(data),
        "amount_cents": _amount_cents(data),
        "currency": _currency(data, plat),
        "status": _status(data),
        "utm": _utm(data),
        "buyer_email": _buyer_email(data),
    }


# --------------------------------------------------------------------------- #
# store (SQLite, INSERT OR IGNORE / single immediate transaction)
# --------------------------------------------------------------------------- #
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS sales_events("
    "platform TEXT NOT NULL, "
    "event_id TEXT NOT NULL, "
    "product TEXT, "
    "amount_cents INTEGER, "
    "currency TEXT, "
    "status TEXT, "
    "created_at TEXT, "
    "utm_json TEXT, "
    "PRIMARY KEY(platform, event_id))"
)


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    resolved = str(path or db_path())
    if resolved != ":memory:":
        directory = os.path.dirname(resolved)
        if directory:
            os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(resolved, timeout=10.0)
    conn.execute("PRAGMA busy_timeout = 10000")
    conn.execute(_SCHEMA)
    return conn


def record_sale(normalized: Mapping[str, Any], path: Optional[str] = None) -> str:
    """Insert one sale; return ``inserted`` / ``duplicate`` / ``updated``.

    ``buyer_email`` (and any other extra key) is intentionally ignored here.
    A refund for an existing ``(platform, event_id)`` updates the row status
    in place instead of inserting a second revenue-bearing row.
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
    utm = normalized.get("utm") if isinstance(normalized.get("utm"), Mapping) else {}
    utm_json = json.dumps(dict(utm), sort_keys=True, default=str)
    created_at = datetime.now(timezone.utc).isoformat()

    conn = connect(path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "INSERT OR IGNORE INTO sales_events"
            "(platform, event_id, product, amount_cents, currency, status, created_at, utm_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                platform,
                event_id,
                str(normalized.get("product") or ""),
                amount_cents,
                str(normalized.get("currency") or "BRL"),
                status,
                created_at,
                utm_json,
            ),
        )
        if cursor.rowcount == 1:
            conn.commit()
            return "inserted"
        row = conn.execute(
            "SELECT status FROM sales_events WHERE platform = ? AND event_id = ?",
            (platform, event_id),
        ).fetchone()
        existing = str(row[0]) if row and row[0] is not None else ""
        if status == "refunded" and existing != "refunded":
            conn.execute(
                "UPDATE sales_events SET status = 'refunded' WHERE platform = ? AND event_id = ?",
                (platform, event_id),
            )
            conn.commit()
            return "updated"
        conn.commit()
        return "duplicate"
    except Exception:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# Telegram alert (existing notifications provider; no PII)
# --------------------------------------------------------------------------- #
def format_amount(amount_cents: Any, currency: str = "BRL") -> str:
    try:
        cents = int(amount_cents or 0)
    except (TypeError, ValueError):
        cents = 0
    value = cents / 100
    code = str(currency or "BRL").strip().upper()
    if code in ("", "BRL"):
        return f"R${value:.2f}"
    return f"{code} {value:.2f}"


def render_sale_alert(normalized: Mapping[str, Any]) -> str:
    """Render ``[SALE] 💰 plataforma · produto · R$X · status`` (no buyer PII)."""
    platform = _scalar_str(normalized.get("platform"), limit=40) or "unknown"
    product = _scalar_str(normalized.get("product"), limit=80) or "produto"
    status = _scalar_str(normalized.get("status"), limit=40) or "approved"
    amount = format_amount(normalized.get("amount_cents"), str(normalized.get("currency") or "BRL"))
    text = f"[SALE] 💰 {platform} · {product} · {amount} · {status}"
    try:
        from core.redact import redact

        return redact(text)
    except Exception:  # noqa: BLE001 - rendering must never break the webhook
        return text


def _sale_gateway_event_type(normalized: Mapping[str, Any]) -> Optional[str]:
    status = _scalar_str(normalized.get("status"), limit=40).lower()
    if status == "refunded":
        return "sale.refunded"
    if status == "approved":
        return "sale.approved"
    return None


def _sales_gateway_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    try:
        import gateway_contract

        if env is not None and "GATEWAY_ENABLED" in env:
            return gateway_contract.gateway_enabled(env)
        return gateway_contract.gateway_enabled()
    except Exception:  # noqa: BLE001 - gateway state must never break the alert
        return False


def _append_sale_gateway_event(normalized: Mapping[str, Any], event_type: str) -> bool:
    """Best-effort domain event on the gateway store; never raises, no PII.

    The production stores' ``append_event`` does not accept a ``dedupe_key``
    keyword (see ``gateway_store``), so pass it only when the concrete
    store accepts it and always carry it in the payload; the ledger plus
    the webhook's inserted/updated gate provide the actual dedupe.
    """
    try:
        platform = _scalar_str(normalized.get("platform"), limit=40).lower()
        event_id = _scalar_str(normalized.get("event_id"), limit=200)
        if not platform or not event_id:
            return False
        dedupe_key = f"{platform}:{event_id}"
        try:
            amount_cents = int(normalized.get("amount_cents") or 0)
        except (TypeError, ValueError):
            amount_cents = 0
        payload = {
            "platform": platform,
            "event_id": event_id,
            "product": _scalar_str(normalized.get("product"), limit=200),
            "amount_cents": amount_cents,
            "currency": _scalar_str(normalized.get("currency"), limit=10) or "BRL",
            "status": _scalar_str(normalized.get("status"), limit=40),
            "front": "finance",
            "dedupe_key": dedupe_key,
        }
        import gateway_store

        store = gateway_store.get_store()
        append = getattr(store, "append_event", None)
        if not callable(append):
            return False
        try:
            params = inspect.signature(append).parameters
            accepts_dedupe = "dedupe_key" in params or any(
                param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()
            )
            positional = any(
                param.kind
                in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
                for param in params.values()
            )
        except Exception:  # noqa: BLE001 - unknown callable: try the contract shape
            accepts_dedupe = True
            positional = True
        kwargs: dict[str, Any] = {"payload": payload}
        if accepts_dedupe:
            kwargs["dedupe_key"] = dedupe_key
        try:
            if positional:
                append(event_type, **kwargs)
            else:
                append(event_type=event_type, **kwargs)
            return True
        except TypeError:
            append(event_type=event_type, payload=payload)
            return True
    except Exception:  # noqa: BLE001 - Redis/gateway failure never breaks ingestion
        return False


def _finance_routed_env(
    event_type: str, env: Optional[Mapping[str, str]] = None
) -> dict[str, Any]:
    """Env copy with the finance front's Telegram destination (fallback global)."""
    source: Mapping[str, str] = os.environ if env is None else env
    effective: dict[str, Any] = dict(source)
    try:
        import gateway_fronts

        front = gateway_fronts.front_for_event(event_type, effective) or gateway_fronts.get_front(
            "finance", effective
        )
        target = gateway_fronts.notify_target(front or "finance", effective)
    except Exception:  # noqa: BLE001 - routing failure falls back to the global env
        return effective
    token = str(target.get("bot_token") or target.get("token") or "").strip()
    chat_id = str(target.get("chat_id") or "").strip()
    if token:
        effective["TELEGRAM_BOT_TOKEN"] = token
    if chat_id:
        effective["TELEGRAM_CHAT_ID"] = chat_id
    return effective


def send_sale_alert(
    normalized: Mapping[str, Any],
    env: Optional[Mapping[str, str]] = None,
    provider: Any = None,
) -> dict[str, Any]:
    """Send via ``notifications.build_provider``; never raises, never sends PII.

    When the gateway is enabled, first best-effort append the
    ``sale.approved``/``sale.refunded`` domain event (dedupe key
    ``<platform>:<event_id>``) and route the alert through the finance
    front's Telegram destination. When the gateway is OFF the current
    global-provider path is kept unchanged. The webhook only calls this
    for inserted/updated ledger actions, so a replay/duplicate neither
    appends a second event nor sends a second alert.
    """
    text = render_sale_alert(normalized)
    active = provider
    provider_name = ""
    try:
        event_type = _sale_gateway_event_type(normalized) if _sales_gateway_enabled(env) else None
        if event_type is not None:
            _append_sale_gateway_event(normalized, event_type)
        if active is None:
            import notifications

            if event_type is not None:
                active = notifications.build_provider(_finance_routed_env(event_type, env))
            else:
                active = notifications.build_provider(env)
        provider_name = str(getattr(active, "name", "") or "")
        delivery = active.send_alert(text)
    except Exception:  # noqa: BLE001 - a failed alert must never break ingestion
        return {"ok": False, "sent": False, "skipped": False, "reason": "send_error", "provider": provider_name}
    ok = bool(getattr(delivery, "ok", False))
    skipped = bool(getattr(delivery, "skipped", False))
    return {
        "ok": ok,
        "sent": bool(ok and not skipped),
        "skipped": skipped,
        "reason": str(getattr(delivery, "reason", "") or "")[:80],
        "provider": provider_name[:80],
    }


_REVENUE_SQL = (
    "COALESCE(SUM(CASE WHEN status NOT IN "
    "('refunded','refused','cancelled','pending') "
    "THEN COALESCE(amount_cents, 0) ELSE 0 END), 0)"
)


def _summary_section(count, revenue, platforms, statuses):
    def rows(items):
        return {
            str(name): {"count": int(n), "revenue_cents": int(rev), "amount_cents": int(rev)}
            for name, n, rev in items
        }

    def listed(items, key):
        return [
            {key: str(name), "count": int(n), "revenue_cents": int(rev), "amount_cents": int(rev)}
            for name, n, rev in items
        ]

    return {
        "count": int(count),
        "revenue_cents": int(revenue),
        "amount_cents": int(revenue),
        "by_platform": rows(platforms),
        "by_status": rows(statuses),
        "platforms": listed(platforms, "platform"),
        "statuses": listed(statuses, "status"),
    }


def empty_summary() -> dict[str, Any]:
    today = _summary_section(0, 0, [], [])
    total = _summary_section(0, 0, [], [])
    return {"today": today, "total": total, "by_platform": [], "by_status": []}


def sales_summary(db_path: Optional[str] = None) -> dict[str, Any]:
    """Today/total revenue by platform and status, secret-free, read-only."""
    path = db_path if db_path is not None else os.getenv("SALES_DB_PATH", "/data/sales.db")
    if not path or path == ":memory:" or not os.path.exists(path):
        return empty_summary()
    from urllib.request import pathname2url

    def _from(conn, where):
        row = conn.execute(f"SELECT COUNT(*), {_REVENUE_SQL} FROM sales_events {where}").fetchone()
        platforms = conn.execute(
            f"SELECT platform, COUNT(*), {_REVENUE_SQL} FROM sales_events {where} "
            "GROUP BY platform ORDER BY platform"
        ).fetchall()
        statuses = conn.execute(
            f"SELECT status, COUNT(*), {_REVENUE_SQL} FROM sales_events {where} "
            "GROUP BY status ORDER BY status"
        ).fetchall()
        return _summary_section(row[0], row[1], platforms, statuses)

    conn = sqlite3.connect(f"file:{pathname2url(path)}?mode=ro", uri=True, timeout=5.0)
    try:
        today = _from(conn, "WHERE date(created_at) = date('now')")
        total = _from(conn, "")
    finally:
        conn.close()
    return {
        "today": today,
        "total": total,
        "by_platform": total["platforms"],
        "by_status": total["statuses"],
    }
