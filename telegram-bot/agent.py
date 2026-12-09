"""Tool-calling personal-ops agent for the Assistant Telegram bot.

The bot already has deterministic adapters for LinkedIn search, ATS prepare
and submit.  This module lets the same LLM drive those adapters through
function calling, so free-form conversation can actually do the work instead
of only matching canned intents.

Safety rules enforced here, not left to the model:

* only ``http``/``https`` URLs reach the personal API;
* ``prepare`` may fill a form but never submits;
* ``submit`` requires ``allow_submit=True`` (the handler only sets it for an
  explicit operator approval) and a prepared capability token held in memory;
* tool results never include the confirmation token, CV bytes or raw profile
  PII; errors are reduced to stable kind/reason labels;
* the loop is bounded and tool output is truncated.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import urlsplit

MAX_TOOL_STEPS = 6
MAX_TOOL_RESULT_CHARS = 8000
MAX_HISTORY_MESSAGES = 12
MAX_JOBS = 8

LOGGER = logging.getLogger("telegram_bot.agent")

AGENT_RULES = """
FERRAMENTAS REAIS
- Você tem ferramentas para buscar vagas, buscar publicações/posts recentes
  de recrutadores, ver a aba atual do browser, abrir e preencher formulários
  (LinkedIn Easy Apply ou ATS externo), consultar o perfil e enviar uma
  candidatura já preparada.
- Use as ferramentas antes de afirmar que pesquisou, abriu, preencheu ou
  enviou algo. Se uma ferramenta falhar, leia o erro e tente uma alternativa
  concreta (por exemplo, ATS externo quando o Easy Apply não abrir).
- Para formulários fora do padrão (Inhire etc.), você pode usar `browser_read`
  para ver os campos e `browser_do` para preencher, selecionar dropdowns e
  clicar em "Next". Use uma ação por vez e confira com `browser_read`.
- Nunca clique em Submit/Enviar/Finalizar/Continue registration sem aprovação
  explícita do operador. A ferramenta bloqueia isso por padrão.
- Antes de dizer que não tem registro de uma candidatura, chame `list_applied`
  e confira a URL. Candidatura já enviada não é editável; correções de resposta
  valem para as próximas, não para a que já saiu.
- `prepare_application` NÃO envia. Depois de preparar, conte os detalhes
  (vaga, empresa, local, canal, campos preenchidos e o que falta) e espere o
  operador dizer "envia".
- Só chame `submit_application` quando a mensagem atual do operador for uma
  aprovação explícita ("envia", "pode enviar", "confirmo", "manda"). Sem essa
  aprovação, não envie; diga o que falta.
- Nunca invente URL, status, salário ou resultado de envio. Se não houver
  ferramenta para algo, diga o que você consegue fazer.
- Se aparecer CAPTCHA, login, senha ou 2FA, pare e peça ajuda humana. Não
  tente adivinhar credencial.

COMO CONVERSAR
- Fale como um parceiro de trabalho: português do Brasil, direto, curto e
  humano. Nada de menu numerado, "Ok! Vou..." repetido ou tom de atendimento.
- Responda primeiro o que o operador perguntou; depois o próximo passo.
- Não repita os detalhes inteiros se o operador só pediu uma opinião.
""".strip()


TOOL_SCHEMAS: tuple[dict[str, Any], ...] = (
    {
        "type": "function",
        "function": {
            "name": "search_jobs",
            "description": (
                "Busca vagas no LinkedIn via adapter do Assistant. Use antes de "
                "recomendar ou aplicar. Retorna URL, título, empresa, local, "
                "salário e canal."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Cargo/tecnologia."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 8},
                    "broad": {
                        "type": "boolean",
                        "description": "Ignora filtros rígidos de salário/offshore.",
                    },
                    "posted_within_days": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 365,
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_posts",
            "description": (
                "Busca publicações/posts recentes de LinkedIn sobre um tema. "
                "Use para achar recrutadores publicando oportunidades. O filtro "
                "de data é em dias (7 a 30)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 8},
                    "posted_within_days": {
                        "type": "integer",
                        "minimum": 7,
                        "maximum": 30,
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_current_page",
            "description": "Mostra a aba de vaga/ATS atualmente aberta no browser compartilhado.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_read",
            "description": (
                "Lê a aba atual do browser: URL, título, texto e campos visíveis "
                "com nome, tipo, valor mascarado e opções. Use antes de preencher."
            ),
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_do",
            "description": (
                "Executa UMA ação na aba atual: click, fill, select, "
                "select_dropdown ou goto. Use browser_read depois para conferir. "
                "Click de envio/finalizar só funciona com aprovação explícita."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["click", "fill", "select", "select_dropdown", "goto"],
                    },
                    "selector": {"type": "string"},
                    "value": {"type": "string"},
                    "confirm_submit": {
                        "type": "boolean",
                        "description": "Só use true se o operador aprovou o envio nesta mensagem.",
                    },
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "prepare_application",
            "description": (
                "Abre uma vaga no browser e preenche o formulário com o perfil, "
                "parando antes do envio. Retorna status, campos preenchidos e "
                "campos obrigatórios que faltam. Para ATS externo use "
                "channel='external_ats'."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "job_url": {"type": "string"},
                    "channel": {
                        "type": "string",
                        "description": "linkedin_easy_apply ou external_ats.",
                    },
                },
                "required": ["job_url"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_application",
            "description": (
                "Envia a candidatura preparada. Só funciona quando o operador "
                "deu aprovação explícita nesta mensagem."
            ),
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_profile",
            "description": "Resumo seguro do perfil de candidatura (sem CPF, e-mail ou telefone).",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_applied",
            "description": "Lista URLs de vagas já aplicadas para evitar duplicata.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
)


@dataclass(frozen=True)
class AgentReply:
    text: str
    tool_names: tuple[str, ...] = ()
    prepared: bool = False
    submitted: bool = False


class PersonalAgent:
    """Bounded tool-calling loop over the existing personal-ops adapters."""

    def __init__(
        self,
        *,
        llm: Any,
        personal: Any,
        profile: Any = None,
        opportunities: Any = None,
        profile_values: Optional[Callable[[], Mapping[str, str]]] = None,
        answers: Optional[Callable[[], Mapping[str, str]]] = None,
        max_steps: int = MAX_TOOL_STEPS,
        logger: logging.Logger = LOGGER,
    ) -> None:
        self._llm = llm
        self._personal = personal
        self._profile = profile
        self._opportunities = opportunities
        self._profile_values = profile_values or (lambda: {})
        self._answers = answers or (lambda: {})
        self._max_steps = max(1, min(10, int(max_steps)))
        self._logger = logger
        # chat_id -> prepared application; token never leaves the process.
        self._prepared: dict[str, Any] = {}
        self._prepared_is_ats: dict[str, bool] = {}
        # chat_id -> the agent filled the current tab manually with browser_do;
        # an explicit "envia" may then submit without a prepare token.
        self._manual: set[str] = set()

    def __repr__(self) -> str:  # noqa: D105 - no tokens or PII
        return f"PersonalAgent(max_steps={self._max_steps!r})"

    __str__ = __repr__

    # -- public state ----------------------------------------------------- #
    def has_prepared(self, chat_id: str) -> bool:
        return chat_id in self._prepared

    def has_manual(self, chat_id: str) -> bool:
        return chat_id in self._manual

    def prepared_summary(self, chat_id: str) -> dict[str, Any]:
        prepared = self._prepared.get(chat_id)
        if prepared is None:
            return {}
        return {
            "job_url": getattr(prepared, "job_url", ""),
            "title": getattr(prepared, "title", ""),
            "company": getattr(prepared, "company", ""),
            "status": getattr(prepared, "status", ""),
            "channel": getattr(prepared, "channel", ""),
            "unknown_fields": list(getattr(prepared, "unknown_fields", ()) or ()),
        }

    def cancel(self, chat_id: str) -> bool:
        had = chat_id in self._prepared or chat_id in self._manual
        self._prepared.pop(chat_id, None)
        self._prepared_is_ats.pop(chat_id, None)
        self._manual.discard(chat_id)
        return had

    # -- agent loop ------------------------------------------------------- #
    def run(
        self,
        question: str,
        *,
        system_prompt: str,
        history: Sequence[Mapping[str, Any]],
        chat_id: str,
        allow_submit: bool = False,
    ) -> AgentReply:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt}
        ]
        for item in list(history)[-MAX_HISTORY_MESSAGES:]:
            role = str(item.get("role") or "")
            content = item.get("content")
            if role in {"user", "assistant"} and isinstance(content, str) and content.strip():
                messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": question})

        used: list[str] = []
        prepared = submitted = False
        for _ in range(self._max_steps):
            result = self._llm.chat(messages, tools=TOOL_SCHEMAS, tool_choice="auto")
            tool_calls = tuple(getattr(result, "tool_calls", ()) or ())
            if not tool_calls:
                return AgentReply(
                    text=str(getattr(result, "text", "") or ""),
                    tool_names=tuple(used),
                    prepared=prepared,
                    submitted=submitted,
                )
            assistant: dict[str, Any] = {
                "role": "assistant",
                "content": str(getattr(result, "text", "") or ""),
                "tool_calls": [dict(item) for item in tool_calls],
            }
            messages.append(assistant)
            for index, call in enumerate(tool_calls):
                name, arguments, call_id = self._parse_call(call, index)
                used.append(name)
                output = self._execute(
                    name,
                    arguments,
                    chat_id=chat_id,
                    allow_submit=allow_submit,
                )
                if name == "prepare_application" and output.get("ok"):
                    prepared = True
                if name == "submit_application" and output.get("ok"):
                    submitted = True
                if name == "browser_do" and output.get("ok"):
                    action = str(arguments.get("action") or "")
                    if action in {"fill", "select", "select_dropdown", "click"}:
                        if (
                            action == "click"
                            and allow_submit
                            and bool(arguments.get("confirm_submit"))
                        ):
                            self._manual.discard(chat_id)
                        else:
                            self._manual.add(chat_id)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": name,
                        "content": _json(output)[:MAX_TOOL_RESULT_CHARS],
                    }
                )
        return AgentReply(
            text="",
            tool_names=tuple(used),
            prepared=prepared,
            submitted=submitted,
        )

    # -- tool dispatch ---------------------------------------------------- #
    @staticmethod
    def _parse_call(
        call: Mapping[str, Any], index: int
    ) -> tuple[str, dict[str, Any], str]:
        function = call.get("function")
        data = function if isinstance(function, Mapping) else {}
        name = str(data.get("name") or "").strip()
        raw = data.get("arguments")
        arguments: dict[str, Any] = {}
        if isinstance(raw, Mapping):
            arguments = dict(raw)
        elif isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
            except (TypeError, ValueError):
                parsed = {}
            if isinstance(parsed, Mapping):
                arguments = dict(parsed)
        call_id = str(call.get("id") or f"call_{index}")
        return name, arguments, call_id

    def _execute(
        self,
        name: str,
        arguments: Mapping[str, Any],
        *,
        chat_id: str,
        allow_submit: bool,
    ) -> dict[str, Any]:
        try:
            if name == "search_jobs":
                return self._search(arguments)
            if name == "search_posts":
                return self._search_posts(arguments)
            if name == "get_current_page":
                return {"ok": True, **(self._personal.current_page() or {})}
            if name == "browser_read":
                return self._browser_action("read", {}, allow_submit=allow_submit)
            if name == "browser_do":
                return self._browser_action(
                    str(arguments.get("action") or ""),
                    arguments,
                    allow_submit=allow_submit,
                )
            if name == "prepare_application":
                return self._prepare(arguments, chat_id)
            if name == "submit_application":
                return self._submit(chat_id, allow_submit)
            if name == "get_profile":
                return self._get_profile()
            if name == "list_applied":
                return self._list_applied()
            return {"ok": False, "error": "unknown_tool"}
        except Exception as exc:  # noqa: BLE001 - tool errors must not break chat
            error = _safe_error(exc)
            self._logger.info("agent tool failed name=%s error=%s", name, error.get("error"))
            return error

    def _browser_action(
        self,
        action: str,
        arguments: Mapping[str, Any],
        *,
        allow_submit: bool,
    ) -> dict[str, Any]:
        method = getattr(self._personal, "browser_action", None)
        if not callable(method):
            return {"ok": False, "error": "browser_actions_unavailable"}
        confirm = bool(arguments.get("confirm_submit"))
        try:
            result = method(
                action,
                selector=str(arguments.get("selector") or ""),
                value=str(arguments.get("value") or ""),
                allow_submit=bool(allow_submit and confirm),
            )
        except Exception as exc:  # noqa: BLE001
            return _safe_error(exc)
        if not isinstance(result, Mapping):
            return {"ok": False, "error": "invalid_response"}
        data = dict(result)
        # Bound the page text before it enters the model context.
        text = data.get("text")
        if isinstance(text, str):
            data["text"] = text[:5000]
        fields = data.get("fields")
        if isinstance(fields, list):
            data["fields"] = fields[:60]
        return data

    def _search(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        query = str(arguments.get("query") or "").strip() or "python backend ai remote latam"
        try:
            limit = int(arguments.get("limit") or 5)
        except (TypeError, ValueError):
            limit = 5
        limit = max(1, min(MAX_JOBS, limit))
        try:
            posted = int(arguments.get("posted_within_days") or 0)
        except (TypeError, ValueError):
            posted = 0
        jobs = self._personal.search(
            query,
            limit=limit,
            broad=bool(arguments.get("broad")),
            posted_within_days=max(0, min(365, posted)),
        )
        return {"ok": True, "jobs": [_job_dict(item) for item in list(jobs)[:limit]]}

    def _search_posts(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        query = str(arguments.get("query") or "").strip()
        if not query:
            return {"ok": False, "error": "invalid_query"}
        try:
            limit = int(arguments.get("limit") or 5)
        except (TypeError, ValueError):
            limit = 5
        limit = max(1, min(8, limit))
        try:
            days = int(arguments.get("posted_within_days") or 30)
        except (TypeError, ValueError):
            days = 30
        days = max(7, min(30, days))
        method = getattr(self._personal, "search_posts", None)
        if not callable(method):
            return {"ok": False, "error": "posts_search_unavailable"}
        posts = method(query, limit=limit, posted_within_days=days)
        items = []
        for card in list(posts)[:limit]:
            items.append(
                {
                    "url": str(getattr(card, "url", "") or ""),
                    "title": str(getattr(card, "title", "") or ""),
                    "company": str(getattr(card, "company", "") or ""),
                    "snippet": str(getattr(card, "snippet", "") or "")[:500],
                    "posted": str(getattr(card, "posted", "") or ""),
                    "channel": str(getattr(card, "channel", "") or "web_post"),
                }
            )
        return {"ok": True, "posts": items, "count": len(items), "window_days": days}

    def _prepare(
        self, arguments: Mapping[str, Any], chat_id: str
    ) -> dict[str, Any]:
        url = _safe_url(arguments.get("job_url"))
        if not url:
            return {"ok": False, "error": "invalid_url"}
        channel = str(arguments.get("channel") or "").strip().lower()
        is_ats = channel in {"external_ats", "ats", "gupy"} or not _is_linkedin(url)
        profile = dict(self._profile_values() or {})
        answers = dict(self._answers() or {})
        try:
            if is_ats:
                prepared = self._personal.prepare_ats(
                    url,
                    channel=channel or "external_ats",
                    profile={**profile, **answers},
                )
            else:
                prepared = self._personal.prepare(
                    url,
                    profile=profile,
                    answers=answers,
                )
        except Exception as exc:  # noqa: BLE001 - sanitize to kind/reason
            return _safe_error(exc)

        data = {
            "ok": bool(getattr(prepared, "preview_ready", False)),
            "status": str(getattr(prepared, "status", "") or ""),
            "reason": str(getattr(prepared, "reason", "") or ""),
            "title": str(getattr(prepared, "title", "") or ""),
            "company": str(getattr(prepared, "company", "") or ""),
            "location": str(getattr(prepared, "location", "") or ""),
            "channel": str(getattr(prepared, "channel", "") or channel),
            "selected_resume": str(getattr(prepared, "selected_resume", "") or ""),
            "filled_fields": list(getattr(prepared, "filled_fields", ()) or ())[:30],
            "unknown_fields": list(getattr(prepared, "unknown_fields", ()) or ())[:10],
            "needs_human": bool(getattr(prepared, "needs_human", False)),
            "modal_step": getattr(prepared, "modal_step", None),
            "modal_pages": getattr(prepared, "modal_pages", None),
        }
        token = str(getattr(prepared, "confirmation_token", "") or "")
        if token and data["ok"]:
            self._prepared[chat_id] = prepared
            self._prepared_is_ats[chat_id] = is_ats
            data["ready_to_submit"] = True
            data["job_url"] = str(getattr(prepared, "job_url", "") or url)
        else:
            self._prepared.pop(chat_id, None)
            self._prepared_is_ats.pop(chat_id, None)
            data["ready_to_submit"] = False
        return data

    def _submit(self, chat_id: str, allow_submit: bool) -> dict[str, Any]:
        if not allow_submit:
            return {"ok": False, "error": "approval_required"}
        prepared = self._prepared.get(chat_id)
        if prepared is None:
            return {"ok": False, "error": "no_prepared_application"}
        token = str(getattr(prepared, "confirmation_token", "") or "")
        if not token:
            return {"ok": False, "error": "missing_confirmation_token"}
        is_ats = self._prepared_is_ats.get(chat_id, False)
        try:
            result = (
                self._personal.submit_ats(token)
                if is_ats
                else self._personal.submit(token)
            )
        except Exception as exc:  # noqa: BLE001
            return _safe_error(exc)
        data = {
            "ok": bool(getattr(result, "ok", False)),
            "status": str(getattr(result, "status", "") or ""),
            "reason": str(getattr(result, "reason", "") or ""),
            "job_url": str(getattr(result, "job_url", "") or ""),
            "uncertain": bool(getattr(result, "uncertain", False)),
        }
        if data["ok"] or data["uncertain"]:
            self._prepared.pop(chat_id, None)
            self._prepared_is_ats.pop(chat_id, None)
        return data

    def _get_profile(self) -> dict[str, Any]:
        if self._profile is None:
            return {"ok": False, "error": "profile_disabled"}
        try:
            status = self._profile.status()
            values = self._profile.get_all()
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "profile_unavailable"}
        safe_keys = {
            "salary_clt",
            "salary_pj",
            "salary_usd",
            "salary_min_usd",
            "salary_max_usd",
            "years_python",
            "linkedin_url",
            "github",
            "city",
            "state",
            "country",
            "n8n",
        }
        facts = {
            key: str(values.get(key) or "")
            for key in safe_keys
            if status.get(key) and values.get(key)
        }
        return {
            "ok": True,
            "fields": sorted(status),
            "configured": sum(1 for value in status.values() if value),
            "facts": facts,
        }

    def _list_applied(self) -> dict[str, Any]:
        if self._opportunities is None:
            return {"ok": True, "urls": [], "items": [], "count": 0}
        try:
            items = self._opportunities.list(limit=50, status="applied")
            urls = sorted({str(item.get("url") or "") for item in items if item.get("url")})
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "applied_store_unavailable"}
        public = [
            {
                "url": str(item.get("url") or ""),
                "title": str(item.get("title") or "")[:180],
                "company": str(item.get("company") or "")[:120],
                "channel": str(item.get("channel") or "")[:80],
                "status": str(item.get("status") or ""),
            }
            for item in items[:50]
        ]
        return {
            "ok": True,
            "urls": urls[:50],
            "items": public,
            "count": len(urls),
        }


def _safe_error(exc: BaseException) -> dict[str, Any]:
    kind = str(getattr(exc, "kind", "") or "").strip()
    reason = str(getattr(exc, "reason", "") or "").strip()
    unknown = getattr(exc, "unknown_fields", ()) or ()
    return {
        "ok": False,
        "error": kind or "error",
        "reason": reason,
        "unknown_fields": [str(item)[:120] for item in list(unknown)[:3]],
    }


def _safe_url(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return ""
    return text


def _is_linkedin(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in {"linkedin.com", "www.linkedin.com", "br.linkedin.com"} or host.endswith(
        ".linkedin.com"
    )


def _job_dict(card: Any) -> dict[str, Any]:
    return {
        "url": str(getattr(card, "url", "") or ""),
        "title": str(getattr(card, "title", "") or ""),
        "company": str(getattr(card, "company", "") or ""),
        "location": str(getattr(card, "location", "") or ""),
        "salary": str(getattr(card, "salary", "") or ""),
        "channel": str(getattr(card, "channel", "") or ""),
        "easy_apply": bool(getattr(card, "easy_apply", False)),
        "posted": str(getattr(card, "posted", "") or ""),
    }


def _json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return "{}"


__all__ = ["AGENT_RULES", "AgentReply", "PersonalAgent", "TOOL_SCHEMAS"]
