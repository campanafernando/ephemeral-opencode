"""Workspace Gateway — bridge-neutral control-plane library.

P0 is intentionally **read-only by default**.  The gateway exposes projects,
repository status, read-only file access, a session *stub* and the contracts
used by optional bridges (Telegram, panel, CLI, OpenCode app).  It never runs
an arbitrary shell, never creates sessions in P0 and never requires a bridge.

See ``docs/gateway.md`` and ``gateway/README.md``.
"""

from __future__ import annotations

from .config import GatewayConfig, gateway_enabled

__version__ = "0.1.0"

__all__ = ["GatewayConfig", "__version__", "gateway_enabled"]
