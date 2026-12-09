"""Bearer auth: header only, constant-time compare, query tokens rejected."""

from __future__ import annotations

import hmac

from fastapi import Request

from .errors import ApiError

_UNAUTHORIZED = {
    "WWW-Authenticate": "Bearer",
}


def _bearer(request: Request) -> str | None:
    if request.query_params.get("token") or request.query_params.get("access_token"):
        # Contract: query tokens are never accepted.
        raise ApiError(
            401,
            "unauthorized",
            "token must be sent in the Authorization header",
            headers=_UNAUTHORIZED,
        )
    header = request.headers.get("authorization") or ""
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    value = value.strip()
    return value or None


def require_internal(request: Request) -> None:
    settings = request.app.state.settings
    token = _bearer(request)
    if not token or not hmac.compare_digest(token, settings.internal_token):
        raise ApiError(
            401,
            "unauthorized",
            "invalid or missing internal token",
            headers=_UNAUTHORIZED,
        )


def require_sales(request: Request) -> None:
    settings = request.app.state.settings
    token = _bearer(request)
    ok = False
    if token:
        for candidate in settings.sales_tokens:
            if hmac.compare_digest(token, candidate):
                ok = True
                break
    if not ok:
        raise ApiError(
            401,
            "unauthorized",
            "invalid or missing sales token",
            headers=_UNAUTHORIZED,
        )
