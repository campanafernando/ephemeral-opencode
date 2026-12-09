"""Thin Telegram bridge adapter (P0).

This adapter only **renders events to safe plain text** and optionally hands
that text to an injected ``sender`` callable.  It performs no HTTP request,
does not poll Telegram and does not know about bot tokens.  The real
integration with the current bot (long polling, allowlist, chat routing) is
**P1** and must stay behind ``GATEWAY_ENABLED`` and the bot's own feature flag.

Security notes:

* output is always plain text; this adapter never builds Telegram HTML/entities
  and never selects a ``parse_mode``.  Untrusted fields have ``<``/``>``
  neutralised as defence in depth;
* every field is bounded, control characters are removed and the final text is
  passed through :func:`gateway.redact.redact`;
* ``send`` never raises because of the sender: it returns ``False`` and logs a
  redacted warning.  The raw nonce of an approval is never rendered because
  events carry only the approval id.
"""

from __future__ import annotations

import logging
import re
from typing import Callable, Iterable, Mapping

from ..models import BridgeInfo, Event, Project, ProjectStatus, SessionHandoff, SessionInfo
from ..redact import redact, safe_error
from .base import (
    READ_ONLY_CAPABILITIES,
    READ_SCOPES,
    BaseBridge,
    clip_text,
    normalize_scope,
)

logger = logging.getLogger(__name__)

#: Telegram's hard limit is 4096 characters; stay below it with room to spare.
MAX_MESSAGE_CHARS = 3_500

Sender = Callable[[str], object]

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# Neutralise markup delimiters in untrusted fields.  The message itself is
# sent as plain text, but this keeps it safe if a future sender enables HTML.
_ANGLE_TRANSLATION = str.maketrans({"<": "‹", ">": "›"})


def _as_field(value: object, limit: int) -> str:
    """Return a safe single-line-ish field or ``""`` for non-scalars."""

    if value is None:
        return ""
    if isinstance(value, bool):
        raw = "sim" if value else "não"
    elif isinstance(value, (int, float)):
        raw = str(value)
    elif isinstance(value, str):
        raw = value
    else:
        # Never stringify dicts/lists: they may hide unrelated secrets.
        return ""
    raw = _CONTROL_CHARS.sub("", raw).translate(_ANGLE_TRANSLATION).strip()
    return clip_text(raw, max(1, limit), suffix="…")


def _payload(event: Event) -> Mapping[str, object]:
    payload = getattr(event, "payload", None)
    return payload if isinstance(payload, Mapping) else {}


def _field(payload: Mapping[str, object], *names: str, limit: int = 200) -> str:
    for name in names:
        if name in payload:
            value = _as_field(payload.get(name), limit)
            if value:
                return value
    return ""


def _event_type(event: Event) -> str:
    return _as_field(getattr(event, "type", ""), 80)


def _event_id(event: Event) -> str:
    return _as_field(getattr(event, "id", ""), 120)


def _render_project_updated(event: Event, payload: Mapping[str, object]) -> str:
    project = _field(payload, "project_id", "project", "id")
    header = "📦 Projeto atualizado" + (f": {project}" if project else "")
    lines = [header]
    branch = _field(payload, "branch", limit=120)
    if branch:
        lines.append(f"Branch: {branch}")
    commit = _field(payload, "commit", "short_hash", "last_commit", limit=80)
    if commit:
        subject = _field(payload, "subject", "last_commit_subject", limit=160)
        lines.append(f"Commit: {commit}" + (f" — {subject}" if subject else ""))
    status = _field(payload, "status", limit=120)
    if status:
        lines.append(f"Status: {status}")
    elif "clean" in payload and isinstance(payload.get("clean"), bool):
        lines.append("Status: limpo" if payload["clean"] else "Status: com alterações")
    if len(lines) == 1:
        lines.append("Evento de projeto recebido.")
    return "\n".join(lines)


def _render_session_handoff(event: Event, payload: Mapping[str, object]) -> str:
    session = _field(payload, "session_id", "session", "id")
    header = "🧵 Handoff de sessão" + (f": {session}" if session else "")
    lines = [header]
    project = _field(payload, "project_id", "project")
    if project:
        lines.append(f"Projeto: {project}")
    summary = _field(payload, "summary", "handoff", "message", limit=1_500)
    if summary:
        lines.append(summary)
    return "\n".join(lines)


def _render_job_status(event: Event, payload: Mapping[str, object]) -> str:
    job = _field(payload, "job_id", "job", "id")
    status = _field(payload, "status", limit=60)
    if job and status:
        header = f"⚙️ Job {job}: {status}"
    elif job:
        header = f"⚙️ Job {job}"
    elif status:
        header = f"⚙️ Job atualizado: {status}"
    else:
        header = "⚙️ Job atualizado"
    lines = [header]
    kind = _field(payload, "kind", limit=80)
    if kind:
        lines.append(f"Tipo: {kind}")
    project = _field(payload, "project_id", "project")
    if project:
        lines.append(f"Projeto: {project}")
    return "\n".join(lines)


def _render_approval_requested(event: Event, payload: Mapping[str, object]) -> str:
    approval = _field(payload, "approval_id", "approval", "id")
    header = "🔐 Aprovação solicitada" + (f": {approval}" if approval else "")
    lines = [header]
    scope = _field(payload, "scope", limit=80)
    if scope:
        lines.append(f"Escopo: {scope}")
    project = _field(payload, "project_id", "project")
    if project:
        lines.append(f"Projeto: {project}")
    session = _field(payload, "session_id", "session")
    if session:
        lines.append(f"Sessão: {session}")
    requested_by = _field(payload, "requested_by", "actor", limit=120)
    if requested_by:
        lines.append(f"Solicitado por: {requested_by}")
    expires_at = _field(payload, "expires_at", "ttl", limit=80)
    if expires_at:
        lines.append(f"Expira em: {expires_at}")
    reason = _field(payload, "reason", limit=300)
    if reason:
        lines.append(f"Motivo: {reason}")
    return "\n".join(lines)


def _render_alert(event: Event, payload: Mapping[str, object]) -> str:
    level = _field(payload, "level", "severity", limit=40)
    message = _field(payload, "message", "summary", "detail", limit=2_000)
    header = "⚠️ Alerta" + (f" ({level})" if level else "")
    lines = [f"{header}: {message}" if message else header]
    source = _field(payload, "source", "provider", limit=120)
    if source:
        lines.append(f"Origem: {source}")
    return "\n".join(lines)


_RENDERERS = {
    "project.updated": _render_project_updated,
    "session.handoff": _render_session_handoff,
    "job.status": _render_job_status,
    "approval.requested": _render_approval_requested,
    "alert": _render_alert,
}


def _render_unknown(event: Event, payload: Mapping[str, object]) -> str:
    event_type = _event_type(event)
    header = "📣 Evento do gateway" + (f": {event_type}" if event_type else "")
    lines = [header]
    project = _field(payload, "project_id", "project")
    if project:
        lines.append(f"Projeto: {project}")
    session = _field(payload, "session_id", "session")
    if session:
        lines.append(f"Sessão: {session}")
    job = _field(payload, "job_id", "job")
    if job:
        lines.append(f"Job: {job}")
    event_id = _event_id(event)
    if event_id:
        lines.append(f"ID: {event_id}")
    return "\n".join(lines)


def _finalize(text: str, limit: int) -> str:
    """Redact, strip control chars and bound a rendered message."""

    cleaned = _CONTROL_CHARS.sub("", str(text))
    cleaned = redact(cleaned)
    return clip_text(cleaned, limit, suffix="\n… (truncado)")


class TelegramBridge(BaseBridge):
    """In-memory Telegram renderer with an injected sender.

    Args:
        name: bridge name used in policy/registry (default ``"telegram"``).
        enabled: only an enabled bridge calls the sender.
        sender: callable receiving the final plain-text message.  No HTTP
            client is provided or created here.
        capabilities: declared scopes; intersected with read-only scopes, so
            this adapter can never advertise ``session:prompt``, ``deploy``,
            ``shell`` or any other mutating scope.
        max_chars: optional smaller message limit (capped at
            :data:`MAX_MESSAGE_CHARS`).

    ``send`` returns ``True`` only when a message was handed to the sender.
    It returns ``False`` when disabled, when no sender exists, or when the
    sender raises; failures are logged with :func:`safe_error`, never with the
    raw exception or the event payload.  The adapter never raises from
    ``send`` because of transport errors.
    """

    allowed_scopes = READ_SCOPES

    def __init__(
        self,
        name: str = "telegram",
        enabled: bool = False,
        sender: Sender | None = None,
        capabilities: frozenset[str] = READ_ONLY_CAPABILITIES,
        description: str = "Telegram chat bridge (plain text, no network in P0).",
        *,
        max_chars: int = MAX_MESSAGE_CHARS,
    ) -> None:
        super().__init__(
            name,
            kind="chat",
            enabled=enabled,
            capabilities=capabilities,
            description=description,
        )
        self._sender = sender
        # Never exceed the safe P0 cap even if a caller asks for a larger one.
        self.max_chars = max(1, min(int(max_chars), MAX_MESSAGE_CHARS))

    def info(self) -> BridgeInfo:
        return BridgeInfo(
            name=self.name,
            kind=self.kind,
            enabled=self.enabled,
            capabilities=self.capabilities,
            description=self.description,
        )

    def supports(self, scope: str) -> bool:
        """Only read-only canonical scopes are supported by Telegram."""

        normalized = normalize_scope(scope)
        return normalized is not None and normalized in READ_SCOPES and normalized in self.capabilities

    def render_event(self, event: Event) -> str:
        """Render an :class:`~gateway.models.Event` as bounded plain text.

        Unknown event types get a generic message containing only the type and
        canonical ids; no payload field is rendered.  The method never raises
        for malformed events and always returns a non-empty, redacted string.
        """

        try:
            event_type = _event_type(event)
            payload = _payload(event)
            renderer = _RENDERERS.get(event_type)
            body = renderer(event, payload) if renderer is not None else _render_unknown(event, payload)
        except Exception as exc:  # defensive: malformed event objects
            logger.warning("telegram render failed: %s", safe_error(exc))
            body = "📣 Evento do gateway (formato não reconhecido)"
        return _finalize(body, self.max_chars)

    # ----------------------------------------------------- snapshot renderers
    # These helpers format read-only gateway models.  They never touch
    # ``Project.path`` or ``Project.remote`` and never emit a deep link, so an
    # absolute path, credentialed remote or token cannot reach the chat.

    def render_projects(self, projects: Iterable[Project], *, limit: int = 50) -> str:
        """Render a deterministic list of project ids (no paths/remotes)."""

        items = sorted(projects, key=lambda item: item.id)[: max(1, limit)]
        visible = [item for item in items if not item.restricted]
        if not visible:
            return _finalize("📚 Projetos: nenhum projeto disponível.", self.max_chars)
        lines = [f"📚 Projetos ({len(visible)}):"]
        for project in visible:
            name = _as_field(project.id, 200)
            group = _as_field(project.group, 80)
            if name:
                lines.append(f"- {name}" + (f" [{group}]" if group else ""))
        return _finalize("\n".join(lines), self.max_chars)

    def render_project(self, project: Project, status: ProjectStatus | None = None) -> str:
        """Render project metadata and optional status without internal paths."""

        project_id = _as_field(project.id, 200)
        if not project_id:
            return _finalize("📦 Projeto sem identificador.", self.max_chars)
        lines = [f"📦 Projeto: {project_id}"]
        group = _as_field(project.group, 80)
        if group:
            lines.append(f"Grupo: {group}")
        if project.restricted:
            lines.append("Acesso: restrito")
        if status is not None:
            branch = _as_field(status.branch, 120)
            if branch:
                lines.append(f"Branch: {branch}")
            if status.clean:
                lines.append("Status: limpo")
            else:
                lines.append(
                    "Status: "
                    f"{status.modified} modificado(s), {status.staged} staged, "
                    f"{status.untracked} não rastreado(s), {status.conflicted} conflito(s)"
                )
            if status.ahead or status.behind:
                lines.append(f"Upstream: {status.ahead} à frente, {status.behind} atrás")
            commit = status.last_commit
            if commit is not None:
                short = _as_field(commit.short_hash or commit.hash, 80)
                subject = _as_field(commit.subject, 160)
                if short:
                    lines.append(f"Último commit: {short}" + (f" — {subject}" if subject else ""))
            if status.diff_summary:
                lines.append("Diff:")
                lines.append(_as_field(status.diff_summary, 1_200))
        return _finalize("\n".join(lines), self.max_chars)

    def render_sessions(self, sessions: Iterable[SessionInfo], *, limit: int = 50) -> str:
        """Render session metadata only (no conversation content)."""

        ordered = sorted(
            sessions,
            key=lambda item: (item.updated_at or "", item.id),
            reverse=True,
        )[: max(1, limit)]
        if not ordered:
            return _finalize("🧵 Sessões: nenhuma sessão disponível.", self.max_chars)
        lines = [f"🧵 Sessões ({len(ordered)}):"]
        for session in ordered:
            session_id = _as_field(session.id, 120)
            title = _as_field(session.title, 120)
            project = _as_field(session.project_id, 120)
            label = session_id or "sessão"
            if title:
                label += f" — {title}"
            if project:
                label += f" [{project}]"
            lines.append(f"- {label} ({_as_field(session.status, 40) or 'unknown'})")
        return _finalize("\n".join(lines), self.max_chars)

    def render_handoff(self, handoff: SessionHandoff) -> str:
        """Render a session handoff summary; deep links stay out of P0 chat."""

        session_id = _as_field(handoff.session_id, 120)
        header = "🧵 Handoff de sessão" + (f": {session_id}" if session_id else "")
        lines = [header]
        project = _as_field(handoff.project_id, 120)
        if project:
            lines.append(f"Projeto: {project}")
        summary = _as_field(handoff.summary, 1_500)
        if summary:
            lines.append(summary)
        return _finalize("\n".join(lines), self.max_chars)

    def send(self, event: Event) -> bool:
        """Send a rendered event through the injected sender, if enabled.

        No network call is made.  See the class docstring for the return and
        error semantics.
        """

        if not self.enabled or self._sender is None:
            return False
        text = self.render_event(event)
        if not text:
            return False
        try:
            self._sender(text)
        except Exception as exc:
            logger.warning("telegram sender failed: %s", safe_error(exc))
            return False
        return True


__all__ = ["MAX_MESSAGE_CHARS", "Sender", "TelegramBridge"]
