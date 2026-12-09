"""Bridge contract and the canonical gateway scopes.

A **bridge** is an optional presentation/adapter surface (Telegram, panel,
CLI, OpenCode app).  Bridges never own sessions, jobs or policy: they attach to
the canonical gateway objects and only offer what their declared capabilities
allow.  A bridge does not restrict another bridge; direct interaction remains
first-class.

The module is deliberately passive: constructing a bridge performs **no I/O**,
opens no sockets and reads no secrets.  Concrete bridges may only render and
hand text to an injected sender.

Canonical scopes are grouped into two explicit sets:

* :data:`READ_SCOPES` — observation only; safe by default.
* :data:`EXECUTE_SCOPES` — mutate state or run work; require an approved,
  single-use :class:`gateway.models.ApprovalGrant` nonce.

``shell`` is listed as an execute scope only so policy can recognise and
**always deny** it; there is no shell capability in P0.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping, Protocol, runtime_checkable

from ..models import BridgeInfo

#: Scopes that only read gateway state.  Read access does not require approval.
READ_SCOPES: frozenset[str] = frozenset(
    {
        "repo:read",
        "repo:diff",
        "docs:read",
        "session:list",
        "session:read",
        "session:handoff",
        "job:read",
        "event:read",
        "bridge:read",
    }
)

#: Scopes that execute or mutate.  Every one of these requires an approval.
#: ``shell`` is intentionally included but is always denied by policy.
EXECUTE_SCOPES: frozenset[str] = frozenset(
    {
        "session:prompt",
        "session:create",
        "job:enqueue",
        "browser:job",
        "repo:write",
        "deploy",
        "shell",
    }
)

#: Every canonical scope understood by the gateway.
KNOWN_SCOPES: frozenset[str] = READ_SCOPES | EXECUTE_SCOPES

#: Capabilities a read-only bridge (for example Telegram in P0) may declare.
READ_ONLY_CAPABILITIES: frozenset[str] = READ_SCOPES

#: Capabilities that imply side effects.  Bridges must opt in explicitly and
#: policy still requires an approval for every execute scope.
EXECUTE_CAPABILITIES: frozenset[str] = EXECUTE_SCOPES

#: Convenience alias for a bridge that truly declares everything.
ALL_CAPABILITIES: frozenset[str] = KNOWN_SCOPES

#: Default maximum size for a rendered chat message.
DEFAULT_MESSAGE_LIMIT = 3_500


def normalize_scope(scope: object) -> str | None:
    """Return the canonical form of ``scope`` or ``None`` when unknown.

    Normalisation is limited to trimming and lower-casing; aliases are not
    invented.  Callers that need to reject an unknown scope should test for
    ``None`` explicitly.
    """

    if scope is None:
        return None
    text = str(scope).strip().lower()
    if not text:
        return None
    return text if text in KNOWN_SCOPES else None


def is_read_scope(scope: object) -> bool:
    """Whether ``scope`` is a known read-only scope."""

    return normalize_scope(scope) in READ_SCOPES


def is_execute_scope(scope: object) -> bool:
    """Whether ``scope`` is a known execute/mutating scope."""

    return normalize_scope(scope) in EXECUTE_SCOPES


def is_known_scope(scope: object) -> bool:
    """Whether ``scope`` is one of the canonical scopes."""

    return normalize_scope(scope) is not None


def clip_text(text: object, limit: int = DEFAULT_MESSAGE_LIMIT, *, suffix: str = "\n…") -> str:
    """Return ``text`` bounded to ``limit`` characters.

    The suffix is only appended when it fits; the result is never longer than
    ``limit`` (for ``limit >= 1``).  Newlines are preserved so chat renders
    stay readable.
    """

    raw = "" if text is None else str(text)
    if limit < 1:
        return ""
    if len(raw) <= limit:
        return raw
    if suffix and len(suffix) < limit:
        return raw[: limit - len(suffix)] + suffix
    return raw[:limit]


@dataclass(frozen=True)
class RenderedMessage:
    """A ready-to-send bridge message with a known size bound.

    ``metadata`` is for routing/debugging only and is **not** sent to end
    users; callers must not put secrets in it.  Use :meth:`clipped` to build a
    bounded message from untrusted text.
    """

    text: str
    truncated: bool = False
    metadata: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def clipped(
        cls,
        text: object,
        *,
        limit: int = DEFAULT_MESSAGE_LIMIT,
        metadata: Mapping[str, str] | None = None,
    ) -> "RenderedMessage":
        raw = "" if text is None else str(text)
        bounded = clip_text(raw, limit)
        return cls(
            text=bounded,
            truncated=len(bounded) < len(raw),
            metadata=dict(metadata or {}),
        )


@runtime_checkable
class Bridge(Protocol):
    """Structural contract implemented by every bridge adapter.

    Attributes are intentionally simple so alternative implementations (CLI,
    panel, app) do not need to inherit from a specific base class.  Policy
    treats a bridge that is disabled, has no matching capability, or uses an
    unknown scope as non-authorising.
    """

    name: str
    kind: str
    enabled: bool
    capabilities: frozenset[str]

    def info(self) -> BridgeInfo:
        """Return public, serialisable metadata about this bridge."""

    def supports(self, scope: str) -> bool:
        """Whether this bridge can handle the canonical ``scope``."""

    def send(self, event: object) -> bool:
        """Render/deliver an event; disabled bridges must return ``False``."""


class BaseBridge:
    """Minimal concrete bridge usable by tests and future adapters.

    Capabilities are intersected with :data:`KNOWN_SCOPES`, so a typo can
    never grant an unknown scope.  Subclasses may narrow the allowed set via
    :attr:`allowed_scopes` (Telegram narrows it to read-only).
    """

    #: Hard upper bound for capabilities of this class; ``None`` means all
    #: known scopes.
    allowed_scopes: frozenset[str] | None = None

    def __init__(
        self,
        name: str,
        *,
        kind: str = "generic",
        enabled: bool = False,
        capabilities: Iterable[str] = (),
        description: str = "",
    ) -> None:
        cleaned_name = str(name).strip()
        if not cleaned_name:
            raise ValueError("bridge name must not be empty")
        self.name = cleaned_name[:64]
        self.kind = (str(kind).strip() or "generic")[:32]
        self.enabled = bool(enabled)
        self.description = str(description).strip()[:200]

        allowed = KNOWN_SCOPES if self.allowed_scopes is None else self.allowed_scopes
        normalised = {normalize_scope(item) for item in capabilities}
        self._capabilities: frozenset[str] = frozenset(
            item for item in normalised if item is not None and item in allowed
        )

    @property
    def capabilities(self) -> frozenset[str]:
        return self._capabilities

    def info(self) -> BridgeInfo:
        return BridgeInfo(
            name=self.name,
            kind=self.kind,
            enabled=self.enabled,
            capabilities=self._capabilities,
            description=self.description,
        )

    def supports(self, scope: str) -> bool:
        normalized = normalize_scope(scope)
        return normalized is not None and normalized in self._capabilities

    def send(self, event: object) -> bool:
        """Base bridges do not deliver; ``False`` keeps the default inert.

        Concrete bridges (for example ``TelegramBridge``) override this with an
        injected transport.  The base implementation never performs I/O.
        """

        return False


class NullBridge(BaseBridge):
    """Disabled, capability-less bridge.

    Useful as a safe default when configuration omits a bridge: policy denies
    anything routed through it and direct gateway access is unaffected.
    """

    def __init__(self, name: str = "null") -> None:
        super().__init__(
            name,
            kind="null",
            enabled=False,
            capabilities=(),
            description="Disabled null bridge (no capabilities).",
        )


__all__ = [
    "ALL_CAPABILITIES",
    "BaseBridge",
    "Bridge",
    "DEFAULT_MESSAGE_LIMIT",
    "EXECUTE_CAPABILITIES",
    "EXECUTE_SCOPES",
    "KNOWN_SCOPES",
    "NullBridge",
    "READ_ONLY_CAPABILITIES",
    "READ_SCOPES",
    "RenderedMessage",
    "clip_text",
    "is_execute_scope",
    "is_known_scope",
    "is_read_scope",
    "normalize_scope",
]
