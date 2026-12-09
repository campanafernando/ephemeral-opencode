"""Deterministic, read-only orchestration layer for the Assistant bot.

``Orchestrator.handle`` understands a small fixed set of gateway commands and a
conservative set of PT-BR/EN natural-language intents.  It never executes
shell, prompts, sessions or jobs; it only calls the read methods exposed by
:class:`gateway_client.GatewayClient` and renders compact plain text for
Telegram.  Anything it does not recognize returns ``None`` so the normal LLM
answer path can take over.

Security rules:
- all rendered text is redacted (tokens, nonces, e-mail, CPF, phone, absolute
  paths) and truncated to at most 3500 characters;
- raw payloads (job results, event payloads, remote URLs, internals) are not
  printed; only allowlisted metadata fields are formatted;
- gateway errors become short Portuguese messages, never bodies or URLs.
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from gateway_client import GatewayError

MAX_TELEGRAM_CHARS = 3500
MAX_INPUT_CHARS = 4000
DEFAULT_JOB_LIMIT = 20
DEFAULT_EVENT_LIMIT = 50
MAX_ITEMS = 40

PROJECT_USAGE = "Use /project <id> (ex.: personal/alpha)."
PROJECT_ID_INVALID = "Id de projeto inválido. Use grupo/nome, por exemplo personal/alpha."
SESSION_USAGE = "Use /session <id>."
SESSION_ID_INVALID = "Id de sessão inválido."
HANDOFF_USAGE = "Use /handoff <sessão>."
JOB_USAGE = "Use /job <id>."
JOBS_USAGE = "Use /jobs [limite] (1-100)."
EVENTS_USAGE = "Use /events [since] (inteiro >= 0)."

AUTH_ERROR = "O gateway recusou a autenticação. O operador precisa revisar a credencial."
FORBIDDEN_ERROR = "O gateway recusou esta consulta por permissão."
NOT_FOUND_ERROR = "Não encontrei esse item no gateway."
CONFLICT_ERROR = "O gateway recusou a consulta (conflito de estado)."
UNAVAILABLE_ERROR = "Gateway desabilitado ou indisponível no momento."
TIMEOUT_ERROR = "O gateway não respondeu a tempo."
NETWORK_ERROR = "Não consegui falar com o gateway agora."
RATE_ERROR = "O gateway está limitando consultas. Tente novamente em instantes."
INVALID_RESPONSE_ERROR = "O gateway devolveu uma resposta inválida."
NOT_CONFIGURED_ERROR = "Gateway não configurado neste bot."
INVALID_REQUEST_ERROR = "Comando inválido para o gateway."
GENERIC_ERROR = "Não consegui consultar o gateway agora."

_PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,127}$")
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

_COMMAND_RE = re.compile(
    r"^/([A-Za-z0-9_]{1,32})(?:@[A-Za-z0-9_]{1,64})?(?:\s+([\s\S]*))?$"
)
_COMMAND_NAMES = frozenset(
    {"projects", "project", "sessions", "session", "handoff", "jobs", "job", "events", "gateway"}
)

# --------------------------------------------------------------------------- #
# Natural-language patterns (applied to a folded, accent-free lower-case text).
# --------------------------------------------------------------------------- #
_GATEWAY_HEALTH_RE = re.compile(
    r"\bgateway\b.{0,50}\b(status|saude|health|healthy|saudavel|ok|online|offline|"
    r"fora do ar|no ar|up|down|disponivel|available|respondendo|responding|"
    r"funcionando|caiu|degradado|problema|reachable|acessivel)\b"
    r"|\b(status|saude|health|healthy|saudavel|ok|online|offline|disponivel|"
    r"available|como esta)\b.{0,30}\bgateway\b"
    r"|\bhow\s+is\s+(?:the\s+)?gateway(?:\s+(?:doing|today|now))?\s*[?!.]*$"
)
_HANDOFF_RE = re.compile(
    r"\b(handoff|resumo|summary|resume)\b.{0,40}\b(sessao|session)\b"
    r"|\b(sessao|session)\b.{0,30}\b(handoff|resumo|summary)\b"
    r"|\bhandoff\b"
)
_SESSIONS_RE = re.compile(
    r"\b(quais|which|liste|listar|lista|list|mostre|mostrar|show|todas|all)\b"
    r".{0,40}\b(sessao|sessoes|sessions?)\b"
    r"|\b(sessoes|sessions)\b.{0,30}\b(ativas?|abertas?|disponiveis|existem|"
    r"active|open|available)\b"
    r"|\b(sessao|sessoes|sessions?)\s+(do|da|de|for|of)\s+(projeto|project)\b"
    r"|\b(sessoes|sessions)\s+(do|da|de|for|of)\s+"
    r"[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._/-]*\b"
)
_PROJECT_STATUS_RE = re.compile(
    r"\b(status|estado|situacao|andamento|state)\b.{0,40}\b(projeto|project)\b"
    r"|\b(projeto|project)\b.{0,30}\b(status|estado|situacao|andamento|state)\b"
    r"|\bcomo\s+(esta|estao)\s+(o\s+|a\s+|os\s+|as\s+)?(projeto|project)\b"
)
_STATUS_WORD_RE = re.compile(r"\b(status|estado|situacao|andamento|state)\b")
_PROJECTS_RE = re.compile(
    r"\b(quais|which|what|liste|listar|lista|list|mostre|mostrar|show|existem|"
    r"disponiveis|available|todos|all)\b.{0,40}\b(projetos|projects|"
    r"repositorios|repositories|repos)\b"
    r"|\b(projetos|projects|repositorios|repositories|repos)\b.{0,25}\b("
    r"disponiveis|existem|listados|available|existentes)\b"
)
_JOBS_RE = re.compile(
    r"\b(quais|which|liste|listar|lista|list|mostre|mostrar|show|recentes|"
    r"ultimos|latest|recent|status|running|pending|failed|queued|succeeded)\b"
    r".{0,35}\b(jobs|tarefas|tasks)\b"
    r"|\b(jobs|tarefas|tasks)\b.{0,30}\b(recentes|ultimos|latest|recent|"
    r"pendentes|rodando|executando|falhos|falharam|failed|pending|running|"
    r"queued|succeeded|concluidos|cancelados)\b"
)
_EVENTS_RE = re.compile(
    r"\b(quais|which|liste|listar|lista|list|mostre|mostrar|show|recentes|"
    r"ultimos|latest|recent|desde|since)\b.{0,35}\b(eventos|events)\b"
    r"|\b(eventos|events)\b.{0,30}\b(recentes|ultimos|latest|recent|desde|since)\b"
)
_PROJECT_ID_TOKEN_RE = re.compile(
    r"(?<![\w./-])([A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)+)"
    r"(?![\w./-])"
)
_LIMIT_PATTERNS = (
    re.compile(r"\b(?:ultimos|ultimas|last|recentes|latest)\s+(\d{1,3})\b"),
    re.compile(r"\b(\d{1,3})\s+(?:jobs|tarefas|tasks|eventos|events)\b"),
    re.compile(r"\b(?:jobs|tarefas|tasks|eventos|events)\s+(\d{1,3})\b"),
)
_SINCE_RE = re.compile(r"\b(?:desde|since|apos|after)\s+(\d{1,9})\b")

_JOB_STATUS_WORDS = (
    (re.compile(r"\b(rodando|executando|running)\b"), "running"),
    (re.compile(r"\b(pendentes|pending|queued|na fila)\b"), "queued"),
    (re.compile(r"\b(falhos|falharam|failed)\b"), "failed"),
    (re.compile(r"\b(concluidos|succeeded)\b"), "succeeded"),
    (re.compile(r"\b(cancelados|canceled|cancelled)\b"), "canceled"),
)
_EXACT_INTENTS = {
    "projetos": "projects",
    "projects": "projects",
    "repositorios": "projects",
    "repositories": "projects",
    "repos": "projects",
    "sessoes": "sessions",
    "sessions": "sessions",
    "jobs": "jobs",
    "tarefas": "jobs",
    "tasks": "jobs",
    "eventos": "events",
    "events": "events",
    "gateway status": "health",
    "gateway health": "health",
    "gateway": "health",
    "status do gateway": "health",
    "saude do gateway": "health",
    "gateway saude": "health",
}
_SESSION_STOPWORDS = frozenset(
    {
        "a",
        "o",
        "as",
        "os",
        "da",
        "do",
        "de",
        "das",
        "dos",
        "the",
        "of",
        "for",
        "from",
        "com",
        "with",
        "para",
        "por",
        "atual",
        "atuais",
        "current",
        "last",
        "ultima",
        "ultimo",
        "ultimas",
        "ultimos",
        "recente",
        "recentes",
        "sessao",
        "sessoes",
        "session",
        "sessions",
        "handoff",
        "resumo",
        "summary",
        "resume",
    }
)

# --------------------------------------------------------------------------- #
# Redaction (defense in depth; only allowlisted fields are formatted anyway).
# --------------------------------------------------------------------------- #
_REDACTION_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
        ),
        "<REDACTED>",
    ),
    (
        re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{6,}"),
        r"\1 <REDACTED>",
    ),
    (
        re.compile(
            r"""(?ix)
            ["']?\b(
                token|access[_-]?token|refresh[_-]?token|api[_-]?key|apikey|
                secret|client[_-]?secret|password|passwd|senha|authorization|
                nonce|nonce_hash
            )\b["']?\s*[:=]\s*["']?[^\s,;"'}]{2,}
            """
        ),
        r"\1=<REDACTED>",
    ),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"), "<REDACTED>"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "<REDACTED>"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "<REDACTED>"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), "<REDACTED>"),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), "<REDACTED>"),
    (
        re.compile(
            r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
        ),
        "<REDACTED>",
    ),
    (re.compile(r"\b[0-9a-fA-F]{64}\b"), "<REDACTED>"),
    (re.compile(r"\b[A-Za-z0-9_-]{40,}\b"), "<REDACTED>"),
    (
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "<EMAIL>",
    ),
    (re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b"), "<CPF>"),
    (
        re.compile(
            r"(?<!\d)(?:\+?55\s?)?\(?\d{2}\)?\s?9?\d{4}[-\s]?\d{4}(?!\d)"
        ),
        "<TELEFONE>",
    ),
    (
        re.compile(
            r"(?<![\w:/])/(?:home|root|workspace|tmp|var|etc|opt|srv|usr|data|mnt)"
            r"(?![\w-])(?:/[^\s,;)\]]*)?"
        ),
        "<PATH>",
    ),
    (
        re.compile(r"(?<![\w:/])/(?:[A-Za-z0-9._-]+/)+[A-Za-z0-9._-]+"),
        "<PATH>",
    ),
    (
        re.compile(
            r"(?<![\w:/])/(?!(?:project|projects|sessions|session|handoff|jobs|job|"
            r"events|gateway)\b)[A-Za-z0-9._-]+(?![\w/.-])"
        ),
        "<PATH>",
    ),
)


def _redact(value: object) -> str:
    text = "" if value is None else str(value)
    for pattern, replacement in _REDACTION_RULES:
        text = pattern.sub(replacement, text)
    return text


def _fold(value: object) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(char for char in normalized if not unicodedata.combining(char)).lower()


def _clean_input(value: object) -> str:
    text = "" if value is None else str(value)
    cleaned = "".join(
        char
        for char in text
        if char in "\n\t" or not unicodedata.category(char).startswith("C")
    )
    return cleaned.strip()[:MAX_INPUT_CHARS]


def _parse_command(text: str) -> Optional[tuple[str, str]]:
    match = _COMMAND_RE.match(text or "")
    if not match:
        return None
    return match.group(1).lower(), (match.group(2) or "").strip()


def _normalize_project_id(value: object) -> str:
    text = str(value or "").strip().lower()
    if not text or ".." in text or "\\" in text or "//" in text:
        return ""
    if text.startswith("/") or text.endswith("/"):
        return ""
    if not _PROJECT_ID_RE.fullmatch(text):
        return ""
    return text


def _valid_session_id(value: object) -> str:
    text = str(value or "").strip()
    return text if _SESSION_ID_RE.fullmatch(text) else ""


def _valid_job_id(value: object) -> str:
    text = str(value or "").strip()
    return text if _JOB_ID_RE.fullmatch(text) else ""


def _extract_project_id(text: str) -> str:
    match = _PROJECT_ID_TOKEN_RE.search(str(text or ""))
    if not match:
        return ""
    return _normalize_project_id(match.group(1))


def _extract_session_id(text: str) -> str:
    value = str(text or "")
    patterns = (
        re.compile(
            r"\b(?:sessao|sessão|session)\s+([A-Za-z0-9][A-Za-z0-9_-]{2,127})\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"\b(?:handoff|resumo|summary)\s+"
            r"(?:de\s+|da\s+|do\s+|of\s+|the\s+|for\s+)?"
            r"(?:sessao\s+|sessão\s+|session\s+)?"
            r"([A-Za-z0-9][A-Za-z0-9_-]{2,127})\b",
            re.IGNORECASE,
        ),
    )
    for pattern in patterns:
        for match in pattern.finditer(value):
            candidate = match.group(1)
            if candidate.lower() not in _SESSION_STOPWORDS:
                return candidate
    return ""


def _extract_limit(text: str, default: int) -> int:
    for pattern in _LIMIT_PATTERNS:
        match = pattern.search(text or "")
        if match:
            try:
                return max(1, min(100, int(match.group(1))))
            except (TypeError, ValueError):
                continue
    return default


def _extract_since(text: str) -> int:
    match = _SINCE_RE.search(text or "")
    if not match:
        return 0
    try:
        return max(0, int(match.group(1)))
    except (TypeError, ValueError):
        return 0


def _extract_job_status(text: str) -> Optional[str]:
    for pattern, status in _JOB_STATUS_WORDS:
        if pattern.search(text or ""):
            return status
    return None


def _int_value(value: object, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _yes_no(value: object) -> str:
    if isinstance(value, bool):
        return "sim" if value else "não"
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "sim", "ok"}:
        return "sim"
    if text in {"0", "false", "no", "não", "nao", "off"}:
        return "não"
    return "?"


def _short(value: object, limit: int = 10) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else text[:limit]


def _fmt_time(value: object) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).strftime("%d/%m %H:%M UTC")
    except (TypeError, ValueError):
        return _inline(raw, 32)


def _items(value: object, *keys: str) -> list[Mapping[str, Any]]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, Mapping)]
    if isinstance(value, Mapping):
        for key in keys:
            nested = value.get(key)
            if isinstance(nested, list):
                return [item for item in nested if isinstance(item, Mapping)]
    return []


def _item(value: object, *keys: str) -> Optional[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        for key in keys:
            nested = value.get(key)
            if isinstance(nested, Mapping):
                return nested
        return value
    return None


def _cap_rows(rows: list[str], limit: int = MAX_ITEMS) -> list[str]:
    if len(rows) <= limit:
        return rows
    hidden = len(rows) - limit
    return rows[:limit] + [f"… +{hidden}"]


def _inline(value: object, limit: int = 120) -> str:
    text = "" if value is None else str(value)
    text = "".join(
        char
        for char in text
        if char in "\n\t" or not unicodedata.category(char).startswith("C")
    )
    text = re.sub(r"\s+", " ", text).strip()
    text = _redact(text)
    if len(text) > limit:
        if limit <= 1:
            return "…"[:limit]
        text = text[: limit - 1].rstrip() + "…"
    return text


def _block(value: object, limit: int = 900) -> str:
    text = "" if value is None else str(value)
    text = "".join(
        char
        for char in text
        if char in "\n\t" or not unicodedata.category(char).startswith("C")
    )
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    text = _redact(text)
    if len(text) > limit:
        if limit <= 1:
            return "…"[:limit]
        text = text[: limit - 1].rstrip() + "…"
    return text


class Orchestrator:
    """Read-only gateway commands and deterministic natural-language intents."""

    def __init__(
        self,
        gateway: Any,
        *,
        session_bridge: Any = None,
        max_reply_chars: int = MAX_TELEGRAM_CHARS,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.gateway = gateway
        self.session_bridge = session_bridge
        try:
            limit = int(max_reply_chars)
        except (TypeError, ValueError):
            limit = MAX_TELEGRAM_CHARS
        self.max_reply_chars = max(1, min(MAX_TELEGRAM_CHARS, limit))
        self._clock = clock or time.monotonic

    def __repr__(self) -> str:  # noqa: D105 - gateway credentials are not stored here
        return f"Orchestrator(max_reply_chars={self.max_reply_chars!r})"

    __str__ = __repr__

    # -- public entry point ---------------------------------------------- #
    def handle(self, text: object, *, chat_id: Optional[object] = None) -> Optional[str]:
        """Return a reply for a recognized command/intent, else ``None``."""
        del chat_id  # read-only; no per-chat state is kept
        raw = _clean_input(text)
        if not raw:
            return None
        try:
            command = _parse_command(raw)
            if command is not None:
                name, argument = command
                if name not in _COMMAND_NAMES:
                    return None
                return self._dispatch_command(name, argument)
            if raw.startswith("/"):
                return None
            intent = self._detect_intent(raw)
            if intent is None:
                return None
            return self._dispatch_intent(intent, raw)
        except Exception:  # noqa: BLE001 - never surface internals to chat
            return self._reply(GENERIC_ERROR)

    # -- gateway calls ---------------------------------------------------- #
    def _read(
        self,
        method: str,
        *args: Any,
        client: Any = None,
        **kwargs: Any,
    ) -> tuple[Any, Optional[str]]:
        source = client if client is not None else self.gateway
        if source is None:
            return None, NOT_CONFIGURED_ERROR
        function = getattr(source, method, None)
        if not callable(function):
            return None, NOT_CONFIGURED_ERROR
        try:
            return function(*args, **kwargs), None
        except GatewayError as exc:
            return None, self._error_text(exc)
        except Exception:  # noqa: BLE001 - custom clients must not leak details
            return None, GENERIC_ERROR

    @staticmethod
    def _error_text(exc: BaseException) -> str:
        kind = str(getattr(exc, "kind", "") or "").strip().lower()
        status = getattr(exc, "status", None)
        if kind in {"unauthorized", "auth"} or status in {401}:
            return AUTH_ERROR
        if kind in {"forbidden", "policy_denied"} or status in {403}:
            return FORBIDDEN_ERROR
        if kind in {"not_found", "project_not_found", "job_not_found"} or status in {404}:
            return NOT_FOUND_ERROR
        if kind in {"conflict", "idempotency_conflict"} or status in {409}:
            return CONFLICT_ERROR
        if kind in {"disabled", "unavailable", "not_configured"} or status in {503}:
            return UNAVAILABLE_ERROR if kind != "not_configured" else NOT_CONFIGURED_ERROR
        if kind in {"timeout"} or status in {408, 504}:
            return TIMEOUT_ERROR
        if kind in {"network"}:
            return NETWORK_ERROR
        if kind in {"rate_limit"} or status == 429:
            return RATE_ERROR
        if kind in {"invalid_response"}:
            return INVALID_RESPONSE_ERROR
        if kind in {"invalid_request"} or status in {400, 413, 422}:
            return INVALID_REQUEST_ERROR
        if kind in {"expired"} or status == 410:
            return NOT_FOUND_ERROR
        return GENERIC_ERROR

    def _reply(self, text: object) -> Optional[str]:
        value = _redact(text).strip()
        if not value:
            return None
        limit = self.max_reply_chars
        if len(value) > limit:
            value = ("…" if limit <= 1 else value[: limit - 1].rstrip() + "…")
        return value or None

    # -- command dispatcher ---------------------------------------------- #
    def _dispatch_command(self, name: str, argument: str) -> Optional[str]:
        if name == "projects":
            return self._cmd_projects()
        if name == "project":
            return self._cmd_project(argument)
        if name == "sessions":
            return self._cmd_sessions(argument)
        if name == "session":
            return self._cmd_session(argument)
        if name == "handoff":
            return self._cmd_handoff(argument)
        if name == "jobs":
            limit, usage = self._parse_jobs_argument(argument)
            if usage is not None:
                return self._reply(usage)
            return self._cmd_jobs(limit)
        if name == "job":
            return self._cmd_job(argument)
        if name == "events":
            since, usage = self._parse_events_argument(argument)
            if usage is not None:
                return self._reply(usage)
            return self._cmd_events(since)
        if name == "gateway":
            return self._cmd_gateway()
        return None

    @staticmethod
    def _parse_jobs_argument(argument: str) -> tuple[int, Optional[str]]:
        text = (argument or "").strip()
        if not text:
            return DEFAULT_JOB_LIMIT, None
        try:
            value = int(text.split()[0])
        except (IndexError, ValueError):
            return 0, JOBS_USAGE
        return max(1, min(100, value)), None

    @staticmethod
    def _parse_events_argument(argument: str) -> tuple[int, Optional[str]]:
        text = (argument or "").strip()
        if not text:
            return 0, None
        try:
            value = int(text.split()[0])
        except (IndexError, ValueError):
            return 0, EVENTS_USAGE
        if value < 0:
            return 0, EVENTS_USAGE
        return value, None

    # -- command implementations ----------------------------------------- #
    def _cmd_projects(self) -> Optional[str]:
        value, error = self._read("list_projects")
        if error:
            return self._reply(error)
        return self._reply(self._format_projects(value))

    def _cmd_project(self, argument: str) -> Optional[str]:
        project_id = _normalize_project_id(argument)
        if not project_id:
            return self._reply(PROJECT_ID_INVALID if str(argument or "").strip() else PROJECT_USAGE)
        value, error = self._read("project_status", project_id)
        if error:
            return self._reply(error)
        return self._reply(self._format_status(value))

    def _cmd_sessions(self, argument: str = "") -> Optional[str]:
        text = (argument or "").strip()
        project_id: Optional[str] = None
        if text:
            project_id = _normalize_project_id(text)
            if not project_id:
                return self._reply(PROJECT_ID_INVALID)
        if self.session_bridge is not None:
            value, error = self._read(
                "list_sessions", project_id=project_id, client=self.session_bridge
            )
        elif project_id:
            value, error = self._read("list_sessions", project_id=project_id)
        else:
            value, error = self._read("list_sessions")
        if error:
            return self._reply(error)
        return self._reply(self._format_sessions(value, project_id))

    def _cmd_session(self, argument: str) -> Optional[str]:
        session_id = _valid_session_id(argument)
        if not session_id:
            return self._reply(SESSION_USAGE if not str(argument or "").strip() else SESSION_ID_INVALID)
        value, error = self._read_session(session_id)
        if error:
            return self._reply(error)
        return self._reply(self._format_session(value, session_id))

    def _read_session(self, session_id: str) -> tuple[Any, Optional[str]]:
        if self.session_bridge is not None:
            return self._read("session", session_id, client=self.session_bridge)
        function = getattr(self.gateway, "session", None) if self.gateway is not None else None
        if callable(function):
            return self._read("session", session_id)
        value, error = self._read("list_sessions")
        if error:
            return None, error
        for item in _items(value, "sessions", "items", "data"):
            if str(item.get("id") or item.get("session_id") or "") == session_id:
                return item, None
        return None, f"Sessão {session_id} não encontrada."

    def _cmd_handoff(self, argument: str) -> Optional[str]:
        session_id = _valid_session_id(argument)
        if not session_id:
            return self._reply(HANDOFF_USAGE if not str(argument or "").strip() else SESSION_ID_INVALID)
        if self.session_bridge is not None:
            value, error = self._read("handoff", session_id, client=self.session_bridge)
        else:
            value, error = self._read("handoff", session_id)
        if error:
            return self._reply(error)
        return self._reply(self._format_handoff(value, session_id))

    def _cmd_jobs(self, limit: int = DEFAULT_JOB_LIMIT, status: Optional[str] = None) -> Optional[str]:
        if status:
            value, error = self._read("list_jobs", limit=limit, status=status)
        else:
            value, error = self._read("list_jobs", limit=limit)
        if error:
            return self._reply(error)
        return self._reply(self._format_jobs(value))

    def _cmd_job(self, argument: str) -> Optional[str]:
        job_id = _valid_job_id(argument)
        if not job_id:
            return self._reply(JOB_USAGE if not str(argument or "").strip() else "Id de job inválido.")
        value, error = self._read("job", job_id)
        if error:
            return self._reply(error)
        return self._reply(self._format_job(value, job_id))

    def _cmd_events(self, since: int, limit: int = DEFAULT_EVENT_LIMIT) -> Optional[str]:
        value, error = self._read("list_events", since=since, limit=limit)
        if error:
            return self._reply(error)
        return self._reply(self._format_events(value, since))

    def _cmd_gateway(self) -> Optional[str]:
        value, error = self._read("health")
        if error:
            return self._reply(error)
        return self._reply(self._format_health(value))

    # -- natural-language dispatcher ------------------------------------- #
    @staticmethod
    def _detect_intent(text: str) -> Optional[str]:
        folded = _fold(text)
        compact = re.sub(r"\s+", " ", folded).strip(" \t\n?!.,;:")
        if compact in _EXACT_INTENTS:
            return _EXACT_INTENTS[compact]
        if _GATEWAY_HEALTH_RE.search(folded):
            return "health"
        if _HANDOFF_RE.search(folded) and _extract_session_id(text):
            return "handoff"
        if _SESSIONS_RE.search(folded):
            return "sessions"
        if _PROJECT_STATUS_RE.search(folded) or (
            _STATUS_WORD_RE.search(folded) and _extract_project_id(text)
        ):
            return "project_status"
        if _PROJECTS_RE.search(folded):
            return "projects"
        if _JOBS_RE.search(folded):
            return "jobs"
        if _EVENTS_RE.search(folded):
            return "events"
        return None

    def _dispatch_intent(self, intent: str, text: str) -> Optional[str]:
        if intent == "health":
            return self._cmd_gateway()
        if intent == "handoff":
            session_id = _extract_session_id(text)
            if not session_id:
                return None
            return self._cmd_handoff(session_id)
        if intent == "sessions":
            project_id = _extract_project_id(text)
            return self._cmd_sessions(project_id)
        if intent == "project_status":
            project_id = _extract_project_id(text)
            if not project_id:
                return self._reply(PROJECT_USAGE)
            return self._cmd_project(project_id)
        if intent == "projects":
            return self._cmd_projects()
        if intent == "jobs":
            folded = _fold(text)
            return self._cmd_jobs(_extract_limit(folded, DEFAULT_JOB_LIMIT), _extract_job_status(folded))
        if intent == "events":
            folded = _fold(text)
            return self._cmd_events(_extract_since(folded), _extract_limit(folded, DEFAULT_EVENT_LIMIT))
        return None

    # -- formatting ------------------------------------------------------- #
    @staticmethod
    def _format_projects(value: object) -> str:
        items = _items(value, "projects", "items")
        if not items:
            return "Nenhum projeto disponível."
        rows: list[str] = []
        for item in sorted(items, key=lambda entry: str(entry.get("id") or entry.get("project_id") or "")):
            project_id = _inline(item.get("id") or item.get("project_id") or "?", 80)
            rows.append(f"- {project_id}")
        rows = _cap_rows(rows)
        return f"Projetos ({len(items)}):\n" + "\n".join(rows)

    @staticmethod
    def _format_status(value: object) -> str:
        item = _item(value, "status", "project_status")
        if item is None:
            return "Projeto não encontrado."
        project_id = _inline(item.get("project_id") or item.get("id") or "?", 80)
        lines = [f"Projeto: {project_id}"]

        branch_parts: list[str] = []
        branch = item.get("branch")
        if branch not in (None, ""):
            branch_parts.append(f"Branch: {_inline(branch, 40)}")
        elif "branch" in item:
            branch_parts.append("Branch: (detached)")
        head = item.get("head")
        if head not in (None, ""):
            branch_parts.append(f"HEAD: {_short(head)}")
        if branch_parts:
            lines.append(" | ".join(branch_parts))

        if "clean" in item:
            lines.append(f"Limpo: {_yes_no(item.get('clean'))}")

        counts = {
            "staged": _int_value(item.get("staged")),
            "modified": _int_value(item.get("modified")),
            "untracked": _int_value(item.get("untracked")),
            "conflicted": _int_value(item.get("conflicted")),
        }
        if any(counts.values()) or any(
            key in item for key in ("staged", "modified", "untracked", "conflicted")
        ):
            lines.append(
                "Alterações: staged {staged}, modified {modified}, "
                "untracked {untracked}, conflitos {conflicted}".format(**counts)
            )

        if "ahead" in item or "behind" in item:
            lines.append(
                f"Ahead/behind: {_int_value(item.get('ahead'))}/{_int_value(item.get('behind'))}"
            )

        commit = item.get("last_commit")
        if isinstance(commit, Mapping):
            short_hash = _short(commit.get("short_hash") or commit.get("hash") or "?", 12)
            subject = _inline(commit.get("subject"), 120)
            line = f"Último commit: {short_hash}"
            if subject:
                line += f" — {subject}"
            committed_at = _fmt_time(commit.get("committed_at"))
            if committed_at:
                line += f" ({committed_at})"
            lines.append(line)
        elif "last_commit" in item:
            lines.append("Último commit: nenhum")

        diff_summary = item.get("diff_summary")
        if diff_summary not in (None, ""):
            lines.append("Diff (resumo):\n" + _block(diff_summary, 700))

        captured_at = _fmt_time(item.get("captured_at"))
        if captured_at:
            lines.append(f"Capturado: {captured_at}")
        return "\n".join(lines)

    @staticmethod
    def _format_sessions(value: object, project_id: Optional[str] = None) -> str:
        items = _items(value, "sessions", "items", "data")
        heading = (
            f"Sessões em {project_id} ({len(items)}):"
            if project_id
            else f"Sessões ({len(items)}):"
        )
        if not items:
            suffix = f" para {project_id}" if project_id else ""
            return f"Nenhuma sessão encontrada{suffix}."
        rows: list[str] = []
        for item in sorted(items, key=lambda entry: str(entry.get("id") or entry.get("session_id") or "")):
            session_id = _inline(item.get("id") or item.get("session_id") or "?", 80)
            status = _inline(item.get("status") or "unknown", 20)
            project = _inline(item.get("project_id") or "?", 80)
            title = _inline(item.get("title"), 90)
            line = f"- {session_id} [{status}] {project}"
            if title:
                line += f" — {title}"
            rows.append(line)
        rows = _cap_rows(rows)
        return heading + "\n" + "\n".join(rows)

    @staticmethod
    def _format_session(value: object, session_id: str) -> str:
        item = _item(value, "session")
        if item is None:
            return f"Sessão {session_id} não encontrada."
        sid = _inline(item.get("id") or item.get("session_id") or session_id, 80)
        lines = [f"Sessão: {sid}"]
        project = _inline(item.get("project_id"), 80)
        if project:
            lines.append(f"Projeto: {project}")
        lines.append(f"Status: {_inline(item.get('status') or 'unknown', 20)}")
        title = _inline(item.get("title"), 120)
        if title:
            lines.append(f"Título: {title}")
        elif "title" in item:
            lines.append("Título: (sem título)")
        source = _inline(item.get("source"), 40)
        if source:
            lines.append(f"Origem: {source}")
        updated_at = _fmt_time(item.get("updated_at"))
        if updated_at:
            lines.append(f"Atualizada: {updated_at}")
        created_at = _fmt_time(item.get("created_at"))
        if created_at:
            lines.append(f"Criada: {created_at}")
        lines.append("Somente leitura (metadados).")
        return "\n".join(lines)

    @staticmethod
    def _format_handoff(value: object, session_id: str) -> str:
        item = _item(value, "handoff")
        if item is None:
            return f"Handoff da sessão {session_id} não encontrado."
        sid = _inline(item.get("session_id") or session_id, 80)
        project = _inline(item.get("project_id"), 80)
        header = f"Handoff da sessão {sid}"
        if project:
            header += f" ({project})"
        lines = [header]
        summary = _block(item.get("summary"), 1200)
        lines.append(summary if summary else "Sem resumo disponível.")
        created_at = _fmt_time(item.get("created_at"))
        if created_at:
            lines.append(f"Criado: {created_at}")
        return "\n".join(lines)

    @staticmethod
    def _format_jobs(value: object) -> str:
        items = _items(value, "jobs", "items")
        if not items:
            return "Nenhum job encontrado."
        rows: list[str] = []
        for item in items:
            job_id = _inline(item.get("job_id") or item.get("id") or "?", 80)
            status = _inline(item.get("status") or "unknown", 20)
            kind = _inline(item.get("kind") or "?", 40)
            project = _inline(item.get("project_id"), 80)
            line = f"- {job_id} [{status}] {kind}"
            if project:
                line += f" {project}"
            when = _fmt_time(item.get("updated_at") or item.get("created_at"))
            if when:
                line += f" — {when}"
            error_code = _inline(item.get("error_code"), 40)
            if error_code and status == "failed":
                line += f" (erro: {error_code})"
            rows.append(line)
        rows = _cap_rows(rows)
        return f"Jobs ({len(items)}):\n" + "\n".join(rows)

    @staticmethod
    def _format_job(value: object, job_id: str) -> str:
        item = _item(value, "job")
        if item is None:
            return f"Job {job_id} não encontrado."
        jid = _inline(item.get("job_id") or item.get("id") or job_id, 80)
        lines = [f"Job: {jid}"]
        lines.append(f"Status: {_inline(item.get('status') or 'unknown', 20)}")
        kind = _inline(item.get("kind"), 40)
        scope = _inline(item.get("scope"), 40)
        if kind or scope:
            parts = []
            if kind:
                parts.append(f"Tipo: {kind}")
            if scope:
                parts.append(f"Escopo: {scope}")
            lines.append(" | ".join(parts))
        project = _inline(item.get("project_id"), 80)
        if project:
            lines.append(f"Projeto: {project}")
        session_id = _inline(item.get("session_id"), 80)
        if session_id:
            lines.append(f"Sessão: {session_id}")
        approval_id = _inline(item.get("approval_id"), 80)
        if approval_id:
            lines.append(f"Aprovação: {approval_id}")
        created_at = _fmt_time(item.get("created_at"))
        updated_at = _fmt_time(item.get("updated_at"))
        times = []
        if created_at:
            times.append(f"Criado: {created_at}")
        if updated_at:
            times.append(f"Atualizado: {updated_at}")
        if times:
            lines.append(" | ".join(times))
        error = _block(item.get("error"), 300)
        if error:
            lines.append(f"Erro: {error}")
        result = item.get("result")
        if isinstance(result, Mapping) and result:
            lines.append(f"Resultado: disponível ({len(result)} campo(s))")
        elif isinstance(result, list) and result:
            lines.append(f"Resultado: disponível ({len(result)} item(ns))")
        return "\n".join(lines)

    @staticmethod
    def _format_events(value: object, since: int) -> str:
        items = _items(value, "events")
        if not items:
            return f"Nenhum evento desde {since}."
        rows: list[str] = []
        sequences: list[int] = []
        for item in items:
            sequence = _int_value(item.get("sequence"), -1)
            if sequence >= 0:
                sequences.append(sequence)
            seq_label = str(sequence) if sequence >= 0 else "?"
            event_type = _inline(item.get("type") or "?", 60)
            line = f"- #{seq_label} {event_type}"
            when = _fmt_time(item.get("created_at"))
            if when:
                line += f" — {when}"
            refs = []
            project = _inline(item.get("project_id"), 80)
            job_id = _inline(item.get("job_id"), 80)
            session_id = _inline(item.get("session_id"), 80)
            if project:
                refs.append(project)
            if job_id:
                refs.append(job_id)
            if session_id:
                refs.append(session_id)
            if refs:
                line += f" ({', '.join(refs)})"
            rows.append(line)
        rows = _cap_rows(rows)
        next_since = max(sequences) if sequences else since
        return (
            f"Eventos ({len(items)}, desde {since}):\n"
            + "\n".join(rows)
            + f"\nPróximo cursor: {next_since}"
        )

    @staticmethod
    def _format_health(value: object) -> str:
        body = value if isinstance(value, Mapping) else {}
        gateway = body.get("gateway")
        gateway_info = gateway if isinstance(gateway, Mapping) else {}
        enabled = gateway_info.get("enabled", body.get("enabled"))
        ok = body.get("ok")

        if enabled is False:
            lines = ["Gateway: desabilitado"]
        elif enabled is True:
            lines = ["Gateway: habilitado"]
        elif ok is False:
            lines = ["Gateway: degradado"]
        else:
            lines = ["Gateway: resposta recebida"]

        if ok is not None:
            lines.append(f"- ok: {_yes_no(ok)}")
        queue = _inline(gateway_info.get("queue"), 40)
        if queue:
            lines.append(f"- fila: {queue}")
        store = _inline(gateway_info.get("store"), 40)
        if store:
            lines.append(f"- store: {store}")
        if "executor_configured" in gateway_info:
            configured = gateway_info.get("executor_configured")
            configured_flag = configured is True or str(configured).strip().lower() in {
                "1",
                "true",
                "yes",
                "sim",
                "on",
            }
            lines.append(f"- executor: {'configurado' if configured_flag else 'não configurado'}")
        version = _inline(gateway_info.get("version") or body.get("schema_version"), 40)
        if version:
            lines.append(f"- versão: {version}")
        if enabled is False:
            lines.append("Consultas autenticadas estão desligadas no momento.")
        return "\n".join(lines)


__all__ = ["MAX_TELEGRAM_CHARS", "Orchestrator"]
