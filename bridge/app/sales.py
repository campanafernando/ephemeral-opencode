"""Sales: summary shape (panel-compatible) + webhook ingestion semantics.

Ingestion is a faithful port of the legacy checkout module:
same platform set, payload normalization,
secret/HMAC auth, cents/reais conversion and refund mapping. Differences
are storage-only (Postgres upsert on ``(platform, event_id)`` instead of
SQLite) and privacy-by-construction: ``buyer_email`` is never extracted,
stored, logged or forwarded.

Revenue excludes refunded/refused/cancelled/pending, matching panel/app.py.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Iterator, Mapping
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any
from urllib.parse import parse_qsl

PLATFORMS = frozenset({"cakto", "kiwify", "greenn", "lemonsqueezy", "gumroad", "etsy"})

_FLAG_TRUTHY = frozenset({"1", "true", "yes", "on", "y", "t"})


def flag_enabled(value: str | None) -> bool:
    return str(value or "").strip().lower() in _FLAG_TRUTHY


def secret_env_name(platform: str) -> str:
    return f"{str(platform or '').strip().upper()}_WEBHOOK_SECRET"


# --------------------------------------------------------------------------- #
# webhook auth: ``X-Sales-Secret`` OR HMAC-SHA256 hex of the raw body
# --------------------------------------------------------------------------- #
def verify_secret(provided: str | None, secret: str) -> bool:
    if not provided or not secret:
        return False
    return hmac.compare_digest(str(provided), str(secret))


def verify_hmac_sha256(raw_body: bytes, provided: str | None, secret: str) -> bool:
    """Constant-time check of a sha256 hex HMAC over the exact raw body."""
    if not provided or not secret:
        return False
    value = str(provided).strip()
    if value.lower().startswith("sha256="):
        value = value.split("=", 1)[1].strip()
    expected = hmac.new(
        str(secret).encode("utf-8"), raw_body or b"", hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, value.lower())


def auth_ok(headers: Any, raw_body: bytes, secret: str) -> bool:
    if not secret:
        return False
    if verify_secret(_header(headers, "x-sales-secret"), secret):
        return True
    return verify_hmac_sha256(raw_body, _header(headers, "x-sales-signature"), secret)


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


# --------------------------------------------------------------------------- #
# normalization (ported from the legacy module, buyer fields dropped)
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


def _to_cents(value: Any, *, already_cents: bool) -> int | None:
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


def _map_status(raw: str) -> str | None:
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


def normalize_payload(platform: str, payload: Any) -> dict[str, Any]:
    """Normalize one checkout payload to the shared sale shape.

    Buyer fields are never extracted: the returned mapping carries no
    email/PII key, so nothing downstream can persist or forward it.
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
    }


# --------------------------------------------------------------------------- #
# sale alert text (no buyer PII by construction)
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
    return f"[SALE] 💰 {platform} · {product} · {amount} · {status}"


# --------------------------------------------------------------------------- #
# summary shape (exact panel `/api/sales/summary` shape)
# --------------------------------------------------------------------------- #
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
