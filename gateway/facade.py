"""Read-only gateway facade.

The facade composes the registry, repo adapter, session stub, policy, approvals
and optional bridges.  It is deliberately transport-neutral: P0 callers use it
in-process, and P1 can mount the same methods behind FastAPI in the existing
``backup-drive`` service.

No method creates a session, prompts an agent, runs a shell or starts a
service.  Execute scopes are exposed only through :meth:`authorize`; the
facade never executes them.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

from .approvals import ApprovalStore
from .config import GatewayConfig
from .errors import ConfigurationError, PolicyDenied, ProjectNotFound
from .events import InMemoryEventBus
from .models import (
    Approval,
    ApprovalGrant,
    BridgeInfo,
    Event,
    FileContent,
    FileEntry,
    PolicyDecision,
    Project,
    ProjectStatus,
    SessionHandoff,
    SessionInfo,
)
from .policy import PolicyEngine
from .sessions import StubSessionAdapter
from .timeutil import utcnow


class Gateway:
    """Compose read-only adapters behind a policy check.

    Args:
        config: gateway config; defaults to ``GatewayConfig.from_env()``.
        registry: project registry (defaults to ``ProjectRegistry(config)``).
        repo: repo adapter (defaults to ``RepoAdapter(config, registry)``).
        sessions: session adapter; defaults to an empty read-only stub.
        policy: policy engine; defaults to one using ``approvals``.
        approvals: approval store; defaults to ``ApprovalStore(config)``.
        events: event bus; defaults to ``InMemoryEventBus``.
        bridges: optional bridge objects exposing ``info()``/``send()``.
    """

    def __init__(
        self,
        config: GatewayConfig | None = None,
        *,
        registry: Any = None,
        repo: Any = None,
        sessions: Any = None,
        policy: PolicyEngine | None = None,
        approvals: ApprovalStore | None = None,
        events: InMemoryEventBus | None = None,
        bridges: Iterable[Any] = (),
    ) -> None:
        self.config = config or GatewayConfig.from_env()
        self.registry = registry if registry is not None else self._default_registry()
        self.repo = repo if repo is not None else self._default_repo()
        self.sessions = sessions if sessions is not None else StubSessionAdapter()
        self.approvals = approvals if approvals is not None else ApprovalStore(self.config)
        self.policy = policy or PolicyEngine(
            self.approvals,
            config=self.config,
            denied_projects=self.config.excluded_projects,
        )
        self.events = events if events is not None else InMemoryEventBus()
        self.bridges: tuple[Any, ...] = tuple(bridges)

    def _default_registry(self) -> Any:
        try:
            from .registry import ProjectRegistry
        except ImportError as exc:  # pragma: no cover - only before core merge
            raise ConfigurationError("project registry is not installed") from exc
        return ProjectRegistry(self.config)

    def _default_repo(self) -> Any:
        try:
            from .adapters.repo import RepoAdapter
        except ImportError as exc:  # pragma: no cover - only before core merge
            raise ConfigurationError("repo adapter is not installed") from exc
        return RepoAdapter(self.config, registry=self.registry)

    # ------------------------------------------------------------------ reads

    def list_projects(self, *, bridge: Any = None, actor: str = "operator") -> list[Project]:
        self._require("repo:read", bridge=bridge, actor=actor)
        return list(self.registry.list_projects())

    def project(self, project_id: str, *, bridge: Any = None, actor: str = "operator") -> Project:
        self._require("repo:read", bridge=bridge, project_id=project_id, actor=actor)
        return self._get_project(project_id)

    def project_status(
        self, project_id: str, *, bridge: Any = None, actor: str = "operator"
    ) -> ProjectStatus:
        self._require("repo:diff", bridge=bridge, project_id=project_id, actor=actor)
        project = self._get_project(project_id)
        return self.repo.status(project)

    def diff_summary(self, project_id: str, *, bridge: Any = None, actor: str = "operator") -> str:
        self._require("repo:diff", bridge=bridge, project_id=project_id, actor=actor)
        project = self._get_project(project_id)
        if hasattr(self.repo, "diff_summary"):
            return self.repo.diff_summary(project)
        return self.repo.status(project).diff_summary

    def list_files(
        self,
        project_id: str,
        path: str = "",
        *,
        bridge: Any = None,
        actor: str = "operator",
    ) -> list[FileEntry]:
        self._require("docs:read", bridge=bridge, project_id=project_id, actor=actor)
        project = self._get_project(project_id)
        return list(self.repo.list_files(project, path))

    def read_file(
        self,
        project_id: str,
        path: str,
        *,
        bridge: Any = None,
        actor: str = "operator",
    ) -> FileContent:
        self._require("docs:read", bridge=bridge, project_id=project_id, actor=actor)
        project = self._get_project(project_id)
        return self.repo.read_file(project, path)

    def list_sessions(
        self,
        project_id: str | None = None,
        *,
        bridge: Any = None,
        actor: str = "operator",
    ) -> list[SessionInfo]:
        self._require("session:list", bridge=bridge, project_id=project_id, actor=actor)
        return list(self.sessions.list_sessions(project_id))

    def session(
        self, session_id: str, *, bridge: Any = None, actor: str = "operator"
    ) -> SessionInfo:
        session = self.sessions.get_session(session_id)
        self._require(
            "session:read", bridge=bridge, project_id=session.project_id, actor=actor
        )
        return session

    def handoff(
        self, session_id: str, *, bridge: Any = None, actor: str = "operator"
    ) -> SessionHandoff:
        handoff = self.sessions.handoff(session_id)
        self._require(
            "session:handoff", bridge=bridge, project_id=handoff.project_id, actor=actor
        )
        return handoff

    def list_bridges(self, *, bridge: Any = None, actor: str = "operator") -> list[BridgeInfo]:
        self._require("bridge:read", bridge=bridge, actor=actor)
        result: list[BridgeInfo] = []
        for item in self.bridges:
            info = item.info() if hasattr(item, "info") else item
            if isinstance(info, BridgeInfo):
                result.append(info)
        return result

    def list_events(
        self, *, since: int = 0, limit: int = 100, bridge: Any = None, actor: str = "operator"
    ) -> list[Event]:
        self._require("event:read", bridge=bridge, actor=actor)
        return list(self.events.list_events(since=since, limit=limit))

    # -------------------------------------------------------------- approvals

    def authorize(
        self,
        scope: str,
        *,
        bridge: Any = None,
        project_id: str | None = None,
        session_id: str | None = None,
        approval_id: str | None = None,
        nonce: str | None = None,
        actor: str = "operator",
    ) -> PolicyDecision:
        return self.policy.authorize(
            scope,
            bridge=bridge,
            project_id=project_id,
            session_id=session_id,
            approval_id=approval_id,
            nonce=nonce,
            actor=actor,
        )

    def request_approval(
        self,
        scope: str,
        requested_by: str,
        *,
        project_id: str | None = None,
        session_id: str | None = None,
        reason: str = "",
        ttl: int | None = None,
    ) -> ApprovalGrant:
        return self.approvals.request(
            scope,
            requested_by,
            project_id=project_id,
            session_id=session_id,
            reason=reason,
            ttl=ttl,
        )

    def approve(self, approval_id: str, approved_by: str) -> Approval:
        return self.approvals.approve(approval_id, approved_by)

    def deny(self, approval_id: str, denied_by: str) -> Approval:
        return self.approvals.deny(approval_id, denied_by)

    def consume(
        self,
        approval_id: str,
        nonce: str,
        *,
        scope: str,
        project_id: str | None = None,
        session_id: str | None = None,
        actor: str = "operator",
    ) -> Approval:
        return self.approvals.consume(
            approval_id,
            nonce,
            scope=scope,
            project_id=project_id,
            session_id=session_id,
            actor=actor,
        )

    def audit(self, action: str, actor: str, outcome: str, **kwargs: Any):
        return self.approvals.audit(action, actor, outcome, **kwargs)

    # ---------------------------------------------------------------- helpers

    def close(self) -> None:
        for component in (self.approvals, self.events):
            close = getattr(component, "close", None)
            if callable(close):
                close()

    def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "service": "gateway",
            "enabled": bool(self.config.enabled),
            "read_only": bool(self.config.read_only),
            "projects": self._safe_count(self.registry),
            "sessions": self._safe_count(self.sessions),
            "generated_at": utcnow().isoformat().replace("+00:00", "Z"),
        }

    def _get_project(self, project_id: str) -> Project:
        getter = getattr(self.registry, "get", None) or getattr(self.registry, "get_project", None)
        if not callable(getter):
            raise ProjectNotFound(project_id)
        return getter(project_id)

    def _require(
        self,
        scope: str,
        *,
        bridge: Any = None,
        project_id: str | None = None,
        actor: str = "operator",
    ) -> None:
        decision = self.policy.authorize(
            scope, bridge=bridge, project_id=project_id, actor=actor
        )
        if not decision.allowed:
            raise PolicyDenied(decision.reason)

    @staticmethod
    def _safe_count(component: Any) -> int | None:
        try:
            if hasattr(component, "list_projects"):
                return len(component.list_projects())
            if hasattr(component, "list_sessions"):
                return len(component.list_sessions())
        except Exception:
            return None
        return None


__all__ = ["Gateway"]
