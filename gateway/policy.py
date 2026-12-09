"""Bridge-aware policy engine for the P0 gateway.

Policy is intentionally small and in-process: it never performs I/O, never
calls a bridge, and never executes anything.  It answers one question for a
caller: *may this actor perform this canonical scope on this target?*

Rules:

* unknown scopes are denied;
* ``shell`` is **always** denied, even with a valid approval — the LLM never
  receives shell access; deterministic adapters are the only execution path;
* ``read_only`` is true by default (from :class:`GatewayConfig` or the
  ``read_only`` keyword).  While true, **every** execute scope is denied with
  reason ``read_only`` even if the approval is valid; the approval is not
  consumed.  With ``read_only=False`` execute scopes still need an exact,
  single-use approval.  ``deploy`` additionally needs an explicit future
  policy (``allow_deploy=True``) and is denied by default;
* a provided bridge must be enabled and declare/support the scope;
* read scopes are allowed by default (``default_read_allow=True``); with
  ``False`` they need a bridge capability or an explicit read allowlist;
* every execute scope requires an approved, unexpired, single-use approval
  whose nonce, scope, project and session match exactly.  The approval is
  consumed at decision time, so a retry needs a new approval;
* ``z2/distributed-config`` (and configured ``denied_projects`` /
  ``GatewayConfig.excluded_projects``) is denied for **every** scope, actor
  and approval, before any approval is consumed.  The registry/adapter remain
  the primary barrier (realpath/symlink checks); policy supports an explicit
  ``denied_projects`` set when those components are not wired yet;
* project allowlists are optional and only constrain project-scoped requests.

The engine accepts a :class:`~gateway.approvals.ApprovalStore` optionally and
a bridge registry mapping name to bridge.  A bridge object passed to
:meth:`PolicyEngine.authorize` is resolved through the registry by name when
possible, so a caller cannot bypass a registered disabled bridge by passing a
look-alike object.

Compatibility aliases: ``ApprovalStore.create`` -> ``request``,
``PolicyEngine.check`` -> ``authorize``, and ``Policy = PolicyEngine``.
``PolicyEngine.check`` also accepts an ``ApprovalGrant`` via ``approval=``.
``require`` calls ``check`` and raises ``ApprovalRequired`` / ``PolicyDenied``
for a negative decision.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Callable, Iterable, Mapping

from .approvals import ApprovalStore
from .bridges.base import (
    EXECUTE_SCOPES,
    READ_SCOPES,
    Bridge,
    normalize_scope,
)
from .config import GatewayConfig
from .errors import (
    ApprovalExpired,
    ApprovalInvalid,
    ApprovalRequired,
    ApprovalScopeMismatch,
    ApprovalUsed,
    PolicyDenied,
)
from .models import Approval, ApprovalGrant, PolicyDecision
from .redact import redact

#: Projects that are never exposed or authorised, even with an approval.
#: Registry/adapter remain the primary barrier (realpath/symlink); this is a
#: second, policy-level line of defence and can be extended with
#: ``denied_projects`` or ``GatewayConfig.excluded_projects``.
DEFAULT_DENIED_PROJECTS: frozenset[str] = frozenset({"z2/distributed-config"})

# Stable, secret-free reasons used in PolicyDecision.reason.
REASON_ALLOWED = "read_allowed"
REASON_APPROVAL_CONSUMED = "approval_consumed"
REASON_APPROVAL_REQUIRED = "approval_required"
REASON_APPROVAL_ID_REQUIRED = "approval_id_required"
REASON_APPROVAL_NONCE_REQUIRED = "approval_nonce_required"
REASON_APPROVAL_INVALID = "approval_invalid"
REASON_APPROVAL_EXPIRED = "approval_expired"
REASON_APPROVAL_USED = "approval_used"
REASON_APPROVAL_SCOPE_MISMATCH = "approval_scope_mismatch"
REASON_APPROVALS_UNAVAILABLE = "approvals_unavailable"
REASON_BRIDGE_DISABLED = "bridge_disabled"
REASON_BRIDGE_SCOPE = "bridge_scope_not_supported"
REASON_BRIDGE_UNKNOWN = "bridge_unknown"
REASON_DEPLOY_FORBIDDEN = "deploy_forbidden"
REASON_PROJECT_DENIED = "project_not_allowed"
REASON_READ_DENIED = "read_not_allowed"
REASON_READ_ALLOWLISTED = "read_allowlisted"
REASON_READ_ONLY = "read_only"
REASON_BRIDGE_CAPABILITY = "bridge_capability"
REASON_SHELL_FORBIDDEN = "shell_forbidden"
REASON_UNKNOWN_SCOPE = "unknown_scope"


def _deny(
    scope: str,
    reason: str,
    *,
    requires_approval: bool = False,
    approval_id: str | None = None,
) -> PolicyDecision:
    return PolicyDecision(
        allowed=False,
        requires_approval=requires_approval,
        scope=scope,
        reason=reason,
        approval_id=approval_id,
    )


def _clean_id(value: object, limit: int = 200) -> str | None:
    if value is None:
        return None
    text = redact(str(value)).strip()
    return text[:limit] or None


def _project_key(value: object) -> str | None:
    """Canonical comparison key for project ids (case/slash tolerant)."""

    if value is None:
        return None
    text = redact(str(value)).strip().replace("\\", "/").strip("/")
    return text.lower() or None


def _looks_like_bridge(value: object) -> bool:
    return all(
        hasattr(value, attribute)
        for attribute in ("name", "kind", "enabled", "capabilities", "info", "supports")
    )


class PolicyEngine:
    """Decide whether a scope/target is authorised.

    Args:
        approvals: optional store used to consume execute approvals.  Without
            it, every execute scope is denied.  For convenience, passing a
            :class:`GatewayConfig` positionally is treated as ``config``
            (acceptance vocabulary ``Policy(config)``).
        config: optional gateway config.  ``config.read_only`` defaults to
            true; when true, every execute scope is denied with reason
            ``read_only`` and no approval is consumed.
        enabled_bridges: optional ``{name: bridge}`` registry.  Names are
            looked up case-sensitively after trimming.
        allowed_projects: ``None`` allows every project id; an iterable is an
            exact allowlist (case/slash tolerant); a callable receives the
            project id.  Requests without a project id are not constrained by
            the allowlist.  Denied projects always win.
        denied_projects: extra project ids denied in every scope.  Always
            includes ``z2/distributed-config`` and
            ``config.excluded_projects``.
        default_read_allow: allow read scopes without an approval (default).
        read_allowlist: optional scopes allowed for reads when
            ``default_read_allow=False`` and no bridge is involved.
        read_only: explicit override for ``config.read_only`` (or ``True``
            when neither is supplied).
        allow_deploy: P0 default false; ``deploy`` is denied even with a valid
            approval until a future explicit policy enables it.
    """

    def __init__(
        self,
        approvals: ApprovalStore | GatewayConfig | None = None,
        *,
        config: GatewayConfig | None = None,
        enabled_bridges: Mapping[str, Bridge] | None = None,
        allowed_projects: Iterable[str] | Callable[[str], bool] | str | None = None,
        denied_projects: Iterable[str] | str | None = None,
        default_read_allow: bool = True,
        read_allowlist: Iterable[str] | str | None = None,
        read_only: bool | None = None,
        allow_deploy: bool = False,
    ) -> None:
        if isinstance(approvals, GatewayConfig):
            if config is not None:
                raise TypeError("config supplied twice")
            config = approvals
            approvals = None
        self._approvals = approvals
        self._config = config
        if read_only is None:
            self._read_only = bool(config.read_only) if config is not None else True
        else:
            self._read_only = bool(read_only)
        self._allow_deploy = bool(allow_deploy)
        self._bridges: dict[str, Bridge] = {
            str(name).strip(): item
            for name, item in (enabled_bridges or {}).items()
            if str(name).strip()
        }
        self._default_read_allow = bool(default_read_allow)

        if allowed_projects is None:
            self._project_allowlist: frozenset[str] | None = None
            self._project_predicate: Callable[[str], bool] | None = None
        elif callable(allowed_projects):
            self._project_allowlist = None
            self._project_predicate = allowed_projects
        elif isinstance(allowed_projects, str):
            key = _project_key(allowed_projects)
            self._project_allowlist = frozenset({key}) if key else frozenset()
            self._project_predicate = None
        else:
            self._project_allowlist = frozenset(
                key for key in (_project_key(entry) for entry in allowed_projects) if key
            )
            self._project_predicate = None

        denied: set[str] = set(DEFAULT_DENIED_PROJECTS)
        if config is not None:
            denied.update(config.excluded_projects)
        if denied_projects is not None:
            if isinstance(denied_projects, str):
                denied.add(denied_projects)
            else:
                denied.update(denied_projects)
        self._denied_projects = frozenset(
            key for key in (_project_key(entry) for entry in denied) if key
        )

        if read_allowlist is None:
            self._read_allowlist: frozenset[str] = frozenset()
        elif isinstance(read_allowlist, str):
            self._read_allowlist = frozenset({read_allowlist.strip()}) if read_allowlist.strip() else frozenset()
        else:
            self._read_allowlist = frozenset(
                item for item in (str(entry).strip() for entry in read_allowlist) if item
            )

    @property
    def approvals(self) -> ApprovalStore | None:
        return self._approvals

    @property
    def config(self) -> GatewayConfig | None:
        return self._config

    @property
    def read_only(self) -> bool:
        return self._read_only

    @property
    def denied_projects(self) -> frozenset[str]:
        return self._denied_projects

    @property
    def enabled_bridges(self) -> Mapping[str, Bridge]:
        return dict(self._bridges)

    def is_project_denied(self, project_id: str | None) -> bool:
        """Whether ``project_id`` is hard-denied for every scope."""

        key = _project_key(project_id)
        return key is not None and key in self._denied_projects

    def _project_allowed(self, project_id: str | None) -> bool:
        if project_id is None:
            return True
        key = _project_key(project_id)
        if key is None:
            return False
        if key in self._denied_projects:
            return False
        if self._project_predicate is not None:
            try:
                return bool(self._project_predicate(project_id))
            except Exception:
                return False
        if self._project_allowlist is None:
            return True
        return key in self._project_allowlist

    def _resolve_bridge(
        self, bridge: Bridge | str | None
    ) -> tuple[Bridge | None, PolicyDecision | None, str]:
        """Resolve a bridge and return ``(bridge, failure_decision, name)``."""

        if bridge is None:
            return None, None, ""
        if isinstance(bridge, str):
            name = bridge.strip()
            if not name:
                return None, _deny("", REASON_BRIDGE_UNKNOWN), name
            registered = self._bridges.get(name)
            if registered is None:
                return None, _deny("", REASON_BRIDGE_UNKNOWN), name
            return registered, None, name
        if not _looks_like_bridge(bridge):
            return None, _deny("", REASON_BRIDGE_UNKNOWN), ""
        name = _clean_id(getattr(bridge, "name", ""), 64) or ""
        registered = self._bridges.get(name) if name else None
        return (registered or bridge), None, name

    def authorize(
        self,
        scope: str,
        *,
        bridge: Bridge | str | None = None,
        project_id: str | None = None,
        session_id: str | None = None,
        approval_id: str | None = None,
        nonce: str | None = None,
        actor: str = "",
    ) -> PolicyDecision:
        """Return a serialisable :class:`~gateway.models.PolicyDecision`.

        ``actor`` is accepted for API symmetry and future auditing; the P0
        engine itself does not write audit records (the approval store audits
        consumption).  No secret is ever placed in the decision.
        """

        normalized = normalize_scope(scope)
        if normalized is None:
            echoed = redact(str(scope))[:80] if scope is not None else ""
            return _deny(echoed, REASON_UNKNOWN_SCOPE)

        # Shell is never delegated to an LLM, even with an approval.
        if normalized == "shell":
            return _deny(normalized, REASON_SHELL_FORBIDDEN, requires_approval=False)

        cleaned_project = _clean_id(project_id)
        cleaned_session = _clean_id(session_id)
        cleaned_approval_id = _clean_id(approval_id)
        cleaned_actor = _clean_id(actor, 120) or ""

        # Hard project denial applies to every scope, actor and approval and is
        # evaluated before any approval can be consumed.
        if self.is_project_denied(cleaned_project):
            return _deny(normalized, REASON_PROJECT_DENIED, approval_id=cleaned_approval_id)
        if not self._project_allowed(cleaned_project):
            return _deny(normalized, REASON_PROJECT_DENIED, approval_id=cleaned_approval_id)

        resolved, failure, _name = self._resolve_bridge(bridge)
        if failure is not None:
            failure = PolicyDecision(
                allowed=False,
                requires_approval=failure.requires_approval,
                scope=normalized,
                reason=failure.reason,
                approval_id=cleaned_approval_id,
            )
            return failure

        if resolved is not None:
            if not bool(getattr(resolved, "enabled", False)):
                return _deny(normalized, REASON_BRIDGE_DISABLED, approval_id=cleaned_approval_id)
            capabilities = getattr(resolved, "capabilities", frozenset())
            try:
                capability_set = frozenset(capabilities)
            except TypeError:
                capability_set = frozenset()
            try:
                supported = bool(resolved.supports(normalized))
            except Exception:
                supported = False
            if normalized not in capability_set or not supported:
                return _deny(normalized, REASON_BRIDGE_SCOPE, approval_id=cleaned_approval_id)

        if normalized in READ_SCOPES:
            if self._default_read_allow:
                return PolicyDecision(
                    allowed=True,
                    requires_approval=False,
                    scope=normalized,
                    reason=REASON_ALLOWED,
                    approval_id=None,
                )
            if resolved is not None:
                return PolicyDecision(
                    allowed=True,
                    requires_approval=False,
                    scope=normalized,
                    reason=REASON_BRIDGE_CAPABILITY,
                    approval_id=None,
                )
            if normalized in self._read_allowlist:
                return PolicyDecision(
                    allowed=True,
                    requires_approval=False,
                    scope=normalized,
                    reason=REASON_READ_ALLOWLISTED,
                    approval_id=None,
                )
            return _deny(normalized, REASON_READ_DENIED, approval_id=cleaned_approval_id)

        # Every remaining canonical scope is an execute scope.
        if normalized not in EXECUTE_SCOPES:
            return _deny(normalized, REASON_UNKNOWN_SCOPE, approval_id=cleaned_approval_id)

        # P0 default: read-only means no execution path at all, approval or not.
        if self._read_only:
            return _deny(normalized, REASON_READ_ONLY, requires_approval=False)

        # Deploy is never enabled by an approval alone; a future explicit policy
        # must opt in.  shell was already denied above.
        if normalized == "deploy" and not self._allow_deploy:
            return _deny(normalized, REASON_DEPLOY_FORBIDDEN, requires_approval=False)

        if self._approvals is None:
            return _deny(
                normalized,
                REASON_APPROVALS_UNAVAILABLE,
                requires_approval=True,
                approval_id=cleaned_approval_id,
            )
        if cleaned_approval_id is None and not nonce:
            return _deny(
                normalized,
                REASON_APPROVAL_REQUIRED,
                requires_approval=True,
            )
        if cleaned_approval_id is None:
            return _deny(
                normalized,
                REASON_APPROVAL_ID_REQUIRED,
                requires_approval=True,
            )
        if not nonce:
            return _deny(
                normalized,
                REASON_APPROVAL_NONCE_REQUIRED,
                requires_approval=True,
                approval_id=cleaned_approval_id,
            )

        try:
            consumed = self._approvals.consume(
                cleaned_approval_id,
                nonce,
                scope=normalized,
                project_id=cleaned_project,
                session_id=cleaned_session,
                actor=cleaned_actor,
            )
        except ApprovalExpired:
            return _deny(
                normalized,
                REASON_APPROVAL_EXPIRED,
                requires_approval=True,
                approval_id=cleaned_approval_id,
            )
        except ApprovalUsed:
            return _deny(
                normalized,
                REASON_APPROVAL_USED,
                requires_approval=True,
                approval_id=cleaned_approval_id,
            )
        except ApprovalScopeMismatch:
            return _deny(
                normalized,
                REASON_APPROVAL_SCOPE_MISMATCH,
                requires_approval=True,
                approval_id=cleaned_approval_id,
            )
        except ApprovalInvalid:
            return _deny(
                normalized,
                REASON_APPROVAL_INVALID,
                requires_approval=True,
                approval_id=cleaned_approval_id,
            )

        return PolicyDecision(
            allowed=True,
            requires_approval=False,
            scope=normalized,
            reason=REASON_APPROVAL_CONSUMED,
            approval_id=consumed.id,
        )

    # -------------------------------------------------- compatibility bridges

    def check(
        self,
        scope: str,
        *,
        bridge: Bridge | str | None = None,
        project_id: str | None = None,
        session_id: str | None = None,
        approval: ApprovalGrant | Approval | tuple[str, str] | str | None = None,
        approval_id: str | None = None,
        nonce: str | None = None,
        actor: str = "",
    ) -> PolicyDecision:
        """Compatibility alias for :meth:`authorize`.

        Also accepts ``approval=`` as an :class:`ApprovalGrant`, an
        :class:`Approval` (nonce still required), a ``(id, nonce)`` tuple or an
        approval id string.
        """

        if approval is not None:
            auto_id: str | None = None
            auto_nonce: str | None = None
            if isinstance(approval, ApprovalGrant):
                auto_id = approval.approval.id
                auto_nonce = approval.nonce
            elif isinstance(approval, Approval):
                auto_id = approval.id
            elif isinstance(approval, tuple) and len(approval) == 2:
                auto_id = str(approval[0])
                auto_nonce = str(approval[1])
            elif isinstance(approval, str):
                auto_id = approval
            else:
                raise TypeError("unsupported approval value")
            if approval_id is None:
                approval_id = auto_id
            if nonce is None:
                nonce = auto_nonce
        return self.authorize(
            scope,
            bridge=bridge,
            project_id=project_id,
            session_id=session_id,
            approval_id=approval_id,
            nonce=nonce,
            actor=actor,
        )

    def require(
        self,
        scope: str,
        *,
        bridge: Bridge | str | None = None,
        project_id: str | None = None,
        session_id: str | None = None,
        approval: ApprovalGrant | Approval | tuple[str, str] | str | None = None,
        approval_id: str | None = None,
        nonce: str | None = None,
        actor: str = "",
    ) -> PolicyDecision:
        """Like :meth:`check`, but raise a safe error on a negative decision.

        Raises :class:`gateway.errors.ApprovalRequired` when the scope needs an
        approval (or a fresh one) and :class:`gateway.errors.PolicyDenied` for
        hard denials (unknown scope, bridge, project, read-only, shell).
        Messages contain only the stable reason, never a nonce or secret.
        """

        decision = self.check(
            scope,
            bridge=bridge,
            project_id=project_id,
            session_id=session_id,
            approval=approval,
            approval_id=approval_id,
            nonce=nonce,
            actor=actor,
        )
        if decision.allowed:
            return decision
        if decision.requires_approval:
            raise ApprovalRequired(decision.reason)
        raise PolicyDenied(decision.reason)

    # ------------------------------------------------------------ utilities

    def requires_approval(self, scope: str) -> bool:
        """Whether ``scope`` is a known execute scope (shell aside)."""

        normalized = normalize_scope(scope)
        return normalized in EXECUTE_SCOPES and normalized != "shell"


#: Acceptance-friendly short name; ``Policy(config)`` constructs a
#: :class:`PolicyEngine` with read-only semantics from the config.
Policy = PolicyEngine


def decision_to_dict(decision: PolicyDecision) -> dict[str, object]:
    """Return a JSON-serialisable, secret-free representation."""

    return asdict(decision)


__all__ = [
    "DEFAULT_DENIED_PROJECTS",
    "Policy",
    "PolicyEngine",
    "REASON_ALLOWED",
    "REASON_APPROVAL_CONSUMED",
    "REASON_APPROVAL_EXPIRED",
    "REASON_APPROVAL_ID_REQUIRED",
    "REASON_APPROVAL_INVALID",
    "REASON_APPROVAL_NONCE_REQUIRED",
    "REASON_APPROVAL_REQUIRED",
    "REASON_APPROVAL_SCOPE_MISMATCH",
    "REASON_APPROVAL_USED",
    "REASON_APPROVALS_UNAVAILABLE",
    "REASON_BRIDGE_CAPABILITY",
    "REASON_BRIDGE_DISABLED",
    "REASON_BRIDGE_SCOPE",
    "REASON_BRIDGE_UNKNOWN",
    "REASON_DEPLOY_FORBIDDEN",
    "REASON_PROJECT_DENIED",
    "REASON_READ_ALLOWLISTED",
    "REASON_READ_DENIED",
    "REASON_READ_ONLY",
    "REASON_SHELL_FORBIDDEN",
    "REASON_UNKNOWN_SCOPE",
    "decision_to_dict",
]
