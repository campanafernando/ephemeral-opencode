# Session Bridge (P1) — pesquisa e arquitetura

> **Legacy/optional — not part of the default 6-service profile; see [docs/architecture.md §Services](architecture.md#services). The bridge owns the new bot/session contract; Celery/Redis/backup-drive are migration-only.**
>
> **Current state (P1b, manual/optional):** `session-bridge/session-bridge.mjs` exists as a standalone **read-only manual process** — it is **not** copied or started by the `opencode` image/`boot.sh`, publishes no `:8788` listener in the default profile (only when an operator runs it manually), and **never creates sessions or sends prompts** (`POST`/`PATCH`/`PUT`/`DELETE` → `403 read_only`). New installs use `bridge/` → OpenCode via `OPENCODE_URL` instead. Sections 3–4 below are the original design proposal: the §4 flags (`SESSION_BRIDGE_ENABLED`, `SESSION_BRIDGE_READ_ONLY`, `SESSION_BRIDGE_ALLOW_PROMPT`, `SESSION_BRIDGE_ALLOW_CREATE`, `SESSION_BRIDGE_URL`, `SESSION_BRIDGE_PROJECT_ALLOWLIST`) are **not implemented** in the code. Implemented envs are `SESSION_BRIDGE_TOKEN` (required, ≥32 chars), `PORT` (default `8788` when run), `SESSION_BRIDGE_TIMEOUT_SECONDS`, `SESSION_BRIDGE_LOG_LEVEL`, `SESSION_BRIDGE_TITLE_MAX_CHARS` and `SESSION_BRIDGE_MESSAGE_MAX_CHARS`.

Status: **P1b manual/opcional, read-only** (ver nota acima). O P0 usa apenas
`gateway/sessions.py::StubSessionAdapter` (metadados read-only, sem rede).
Este documento registra a pesquisa verificada no runtime local
**OpenCode v2.4.3** e o desenho recomendado para o sidecar.

> Nada aqui autoriza restart/redeploy de `opencode`/`browser` nem exposição
> pública de portas. Segredos reais nunca entram no repo/logs.

## 1. Fatos verificados

- O servidor canônico roda `opencode serve --service` em loopback
  `127.0.0.1:49374` (default do canal `latest`); o link-helper existente usa
  `0.0.0.0:8787`.
- Auth v2: HTTP Basic, usuário fixo `opencode`, senha de
  `service.json` (modo 0600) ou `OPENCODE_SERVER_PASSWORD` (legado
  `OPENCODE_PASSWORD`). A OpenAPI é experimental e **não** declara
  `securitySchemes`; o middleware exige auth em runtime.
- O servidor é o mesmo que atende app/TUI/painel; as sessões são canônicas.
- `--service` faz `chdir` para `/root`; para sessões de projeto, sempre envie
  `location.directory` explícito.
- `opencode service set hostname|port|password|remote` chama `Service.stop()`:
  **reinicia** o servidor. Não usar para “aplicar” o sidecar.
- Um serviço Railway separado não alcança o loopback. O sidecar precisa rodar
  no mesmo container/namespace do `opencode`.
- O Dockerfile atual pina `@opencode/cli@2.4.6` (a pesquisa abaixo foi feita
  na v2.4.3); a API pode mudar entre minors — manter o pin e fazer feature
  detection por `GET /api/info.version`.

## 2. Endpoints principais (v2.4.3)

| Método | Caminho | Uso |
|---|---|---|
| `GET` | `/api/info` | health/versão; sem envelope `data` |
| `GET` | `/api/project` | projetos OpenCode (`id`, `canonical`, `vcs`) |
| `GET` | `/api/location?location[directory]=<abs>` | mapear diretório → projeto |
| `GET` | `/api/session` | listar com `limit`, `order`, `project`, `directory`, `parentID`, `cursor` |
| `GET` | `/api/session/{id}` | metadados da sessão |
| `POST` | `/api/session` | criar; `id` opcional é idempotente |
| `POST` | `/api/session/{id}/prompt` | enfileira prompt; retorna `Inbox.User`, não a resposta |
| `GET` | `/api/session/{id}/message` | mensagens paginadas |
| `POST` | `/api/experimental/session/{id}/wait` | espera a execução parar (experimental) |
| `GET` | `/api/event` | SSE live-only (sem replay) |
| `GET` | `/api/experimental/session/{id}/log?after=<seq>` | replay durável por sessão |
| `GET` | `/api/permission/request` | aprovações pendentes do OpenCode |
| `POST` | `/api/session/{id}/permission/{requestID}/reply` | `once|always|reject` |

`Session.Info` relevante: `id` (`^ses`), `parentID`, `projectID`, `title`,
`time` (epoch ms), `location.directory`, `cost`, `tokens`, `outcome`,
`permissions`, `metadata`. Não há `status` textual; derive de
`/api/session/active` e `time/outcome`.

`POST /api/session/{id}/prompt` aceita `id` (`msg_...`) idempotente, `text`,
`delivery` (`queue|steer`), `resume` e `metadata`; resposta é
`Session.Inbox.User`. Para conclusão, use `/wait`, polling de mensagens ou
`session.log` durável; nunca retry cego.

## 3. Sidecar recomendado

```
Gateway/bridges (telegram, painel, CLI)
        │ Bearer SESSION_BRIDGE_TOKEN (rede privada Railway)
        ▼
opencode-session-bridge (processo no container opencode, 0.0.0.0:8788)
        │ Basic opencode:<senha de service.json> (loopback)
        ▼
opencode serve --service (127.0.0.1:49374) → sessões canônicas
```

- Bind `0.0.0.0:8788` somente na rede privada; **sem domínio público**.
- `GET /health` mínimo: `{ok, service, version, read_only, opencode_reachable}`;
  sem URL, senha, path absoluto ou erro cru.
- Token `SESSION_BRIDGE_TOKEN` de 32 bytes, distinto de `BACKUP_TOKEN`,
  `CDP_TOKEN`, `PANEL_SECRET` e `OPENCODE_API_KEY`; Bearer,
  `hmac.compare_digest`, sem token em query.
- Allowlist estrita de rotas: projeto/sessão/mensagens/handoff. Bloquear
  `/api/shell`, `/api/fs`, `/api/config`, `/api/credential` e proxy genérico.
- Timeouts curtos (connect 2s, read 30s; wait pode ser maior), body ≤64 KB,
  concorrência limitada por sessão, logs sem body/Authorization.
- Leitura de `service.json` com cache por `mtime`; em 401, reler uma vez;
  nunca logar/copiar o arquivo. Alternativa: `opencode api` com `--server`
  explícito, sem auto-start.
- Entrega do sidecar sem restart: processo adicional no container via exec/
  artifact autorizado. Se a única opção for rebuild/redeploy do `opencode`,
  parar e pedir janela de manutenção.
- Se o sidecar cair, sessões diretas continuam; gateway usa fallback
  read-only/cache e alerta.

## 4. Flags P1

> Propostas no desenho original — **não implementadas** em
> `session-bridge/session-bridge.mjs` (ver nota no topo). Não as configure
> esperando efeito; a tabela registra o contrato pretendido.

| Flag | Default | Efeito |
|---|---|---|
| `SESSION_BRIDGE_ENABLED` | `0` | sidecar pode existir, mas não é chamado |
| `SESSION_BRIDGE_READ_ONLY` | `1` | POST/PATCH/DELETE → 403 `read_only` |
| `SESSION_BRIDGE_ALLOW_PROMPT` | `0` | habilita prompt somente com aprovação |
| `SESSION_BRIDGE_ALLOW_CREATE` | `0` | habilita criação de sessão |
| `SESSION_BRIDGE_URL` | vazio | URL privada do sidecar |
| `SESSION_BRIDGE_TOKEN` | vazio | Bearer interno (secret) |
| `SESSION_BRIDGE_TIMEOUT_SECONDS` | `10` | timeout de leitura |
| `SESSION_BRIDGE_PROJECT_ALLOWLIST` | vazio | projetos canários permitidos |

O P0 continua com `GATEWAY_ENABLED=0`; o sidecar não é pré-requisito para
projetos, status, arquivos, sessões stub ou Telegram read-only.

## 5. Contrato mínimo

Separar leitura e escrita para manter o P0 read-only:

```python
class SessionReader(Protocol):
    def health(self) -> SessionHealth: ...
    def list_sessions(self, project_id=None, limit=50, cursor=None) -> SessionPage: ...
    def get_session(self, session_id: str) -> SessionInfo: ...
    def list_messages(self, session_id: str, limit=50, after=None) -> MessagePage: ...
    def handoff(self, session_id: str) -> SessionHandoff: ...

class SessionWriter(Protocol):
    def create_session(self, request: CreateSessionRequest) -> SessionInfo: ...
    def prompt(self, request: PromptRequest) -> PromptResult: ...
    def wait(self, session_id: str, timeout_s: float) -> SessionStatus: ...
    def interrupt(self, session_id: str) -> bool: ...
```

Regras de mapeamento:

- `Project.id` do gateway (`personal/foo`) ≠ `Project.ID` do OpenCode; mapeie
  por `location.directory` canônico (`realpath` de `<workspace-root>`).
- Guarde `gateway_session_id -> opencode_session_id`, `project_id`, bridge,
  `last_seq`; nunca uma cópia autoritativa do transcript.
- Criação idempotente: `id` `ses_...` determinístico ou tabela de
  idempotência; prompt idempotente: `id` `msg_...`; 409 → buscar existente.
- Sessões subordinadas: root por projeto + child por job/conversa
  (`parentID`), sem “sessão única global”.
- `permissions` explícitas para negar `bash`/`edit` em sessões de bridge;
  agente restrito (`plan`/read-only) e modelo barato explícito.
- `session:create:<project>` / `session:prompt:<session>` exigem aprovação
  single-use, TTL curto; Telegram só enfileira/consulta, não executa.
- Auditoria: ator, projeto, sessão, job, idempotency key, custo/tokens,
  resultado; sem prompt completo/PII.

## 6. Testes P1 (sem rede/segredos)

- Fake HTTP server em `127.0.0.1:0` com fixtures de `/api/info`,
  `/api/project`, `/api/location`, `/api/session`, mensagens, prompt e log.
- `tmp_path/service.json` fake; testar 401 → re-read, cache por `mtime`,
  arquivo ausente → 503.
- OpenAPI 2.4.3 reduzida em fixture (sem fetch em teste).
- Matriz: auth Basic/Bearer, read-only 403, allowlist de rotas, paginação,
  create/prompt idempotentes, 409, wait/poll/log, interrupt, redaction,
  fallback stale, versão incompatível, flags OFF.
- Nenhum teste inicia `opencode serve`, lê `/root/.local/state/opencode` ou
  usa token real.

## 7. Perguntas abertas

1. Versão exata em produção — Dockerfile pina `@opencode/cli@2.4.6`; confirmar
   via `GET /api/info.version` antes de rodar o processo manual.
2. `service.json` legível no container de produção? Confirmar sem imprimir.
3. Link-helper `8787` está público? Verificar Railway networking.
4. `<opencode-service>.railway.internal:8788` funciona sem declarar porta?
5. Formato de deep link app/painel (`opencode://...` ou URL) — confirmar.
6. `wait` com múltiplos itens na fila pode retornar entre execuções; validar
   polling por mensagem/seq.
7. Formato de erros/auth em versões futuras; API experimental.
