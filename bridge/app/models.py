"""Request bodies for the canary routes."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Severity = Literal["info", "warn", "error", "critical"]
Delivery = Literal["queue", "steer"]


class NotifyRequest(BaseModel):
    source: str = Field(min_length=1, max_length=200)
    severity: Severity
    title: str = Field(min_length=1, max_length=500)
    body: str = Field(default="", max_length=8000)
    dedupe_key: str = Field(min_length=1, max_length=200)
    bot_slug: str | None = Field(default=None, max_length=64)
    target: str | None = Field(default=None, max_length=200)
    payload: dict[str, Any] = Field(default_factory=dict)


class SessionResolveRequest(BaseModel):
    recycle: bool = False
    model: str | None = Field(default=None, max_length=200)
    agent: str | None = Field(default=None, max_length=200)
    directory: str | None = Field(default=None, max_length=500)


class SaleEventRequest(BaseModel):
    """Pre-normalized sale pushed by a trusted internal caller.

    ``platform`` must be one of ``app.sales.PLATFORMS`` (checked in the
    handler). Extra fields (e.g. a stray ``buyer_email``) are ignored by
    pydantic and never stored.
    """

    platform: str = Field(min_length=1, max_length=40)
    event_id: str = Field(min_length=1, max_length=200)
    product: str = Field(default="", max_length=1000)
    amount_cents: int = 0
    currency: str = Field(default="BRL", max_length=10)
    status: str = Field(default="approved", max_length=40)
    utm: dict[str, Any] = Field(default_factory=dict)


class PromptRequest(BaseModel):
    text: str = Field(min_length=1, max_length=100_000)
    message_id: str | None = Field(default=None, max_length=100)
    delivery: Delivery | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
