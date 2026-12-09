"""Hexagonal ports for Assistant and future bridges.

The ports in this module are intentionally small, dependency-free protocols.
They return plain ``dict``/``list`` values so a bridge (Telegram, panel, CLI,
OpenCode app) can consume them without importing a concrete adapter.

Two groups are defined:

``LinkedInPort``
    **Write-capable.**  ``prepare`` drives a browser form to the review page and
    ``submit`` performs the irreversible send.  An implementation must keep the
    confirmation token private, enforce one pending application at a time and
    never log job URLs, profile data or tokens.

``OpportunityPort``
    **Write-capable and stateful.**  It persists opportunities across restarts
    and records ``new``/``applied``/``skipped``/``failed`` transitions.

Important distinction: the read-only Gateway facade
(:class:`gateway.facade.Gateway`) deliberately exposes only project, repository,
file and session metadata.  It does **not** expose these ports, does not call a
browser and does not mutate durable state.  The ports here are the explicit
seam used by Assistant/backup-drive and by a future ``browser_job`` executor;
they are not capabilities of the read-only facade.
"""

from __future__ import annotations

from typing import Any, Mapping, Protocol, runtime_checkable


@runtime_checkable
class LinkedInPort(Protocol):
    """Write-capable LinkedIn search/Easy Apply seam.

    Implementations may talk to the personal API, a browser executor or a test
    fake.  Every method returns plain data (``dict``/``list``); no adapter
    client, browser page or credential is ever returned to the caller.
    """

    def search(
        self,
        query: str,
        limit: int = 10,
        posted_within_days: int = 7,
    ) -> list[dict[str, Any]]:
        """Return recent job postings as plain dictionaries.

        ``posted_within_days`` is a recency preference; adapters may fall back
        to a wider window but should keep the requested value visible in the
        returned records when the upstream provides it.
        """

    def search_posts(
        self,
        query: str,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Return recent publications/posts as plain dictionaries.

        Posts are evidence, not jobs: callers must not pass them to
        :meth:`prepare`.
        """

    def prepare(
        self,
        job_url: str,
        profile: Mapping[str, Any] | None = None,
        answers: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Fill an application up to the review page and return its state.

        The returned mapping must contain a ``status`` field.  When the status
        is ``preview_ready`` the adapter may include a one-time
        ``confirmation_token``; it is a secret capability for :meth:`submit`
        and must never be logged, serialized in events or put in ``repr``.
        """

    def submit(self, token: str) -> dict[str, Any]:
        """Submit the pending application at most once.

        The confirmation token is single-use.  A missing, invalid or reused
        token must fail closed and never click the final submit control.
        """

    def health(self) -> dict[str, Any]:
        """Return a secret-free health/configuration snapshot."""


@runtime_checkable
class OpportunityPort(Protocol):
    """Write-capable durable opportunity store seam.

    Statuses are the canonical ``new``/``seen``/``applied``/``skipped``/
    ``failed`` strings.  ``new`` returns the current queue, ``applied`` returns
    the canonical URLs already sent and ``mark`` persists a transition.  This
    is the future bridge between the Telegram bot, the digest clock and the
    workspace; it is not exposed by the read-only facade.
    """

    def new(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return unprocessed opportunities, newest first."""

    def applied(self) -> set[str]:
        """Return canonical URLs that must never be applied again."""

    def mark(self, url: str, status: str) -> None:
        """Persist a status transition for ``url`` (idempotent)."""


__all__ = ["LinkedInPort", "OpportunityPort"]
