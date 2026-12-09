"""Deterministic adapters used by the gateway and its explicit bridges.

:class:`RepoAdapter` is read-only.  :class:`PersonalApiLinkedInAdapter` is the
write-capable seam for Assistant/backup-drive and a future ``browser_job``
executor; the read-only :class:`gateway.facade.Gateway` does not expose it.
"""

from __future__ import annotations

from .linkedin import LinkedInAdapterError, PersonalApiLinkedInAdapter
from .repo import Clock, GitRunner, RepoAdapter

__all__ = [
    "Clock",
    "GitRunner",
    "LinkedInAdapterError",
    "PersonalApiLinkedInAdapter",
    "RepoAdapter",
]
