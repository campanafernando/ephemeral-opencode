# Workspace Gateway — arquitetura e contrato

> **Legacy/optional — not part of the default 6-service profile; see [docs/architecture.md §Services](architecture.md#services). The bridge owns the new bot/session contract; Celery/Redis/backup-drive are migration-only.**
>
> For new installs §7's in-container sidecar design is superseded: `bridge/` talks to OpenCode directly via `OPENCODE_URL` (see [architecture.md](architecture.md)); `session-bridge/` remains an optional manual read-only process, not started by the `opencode` image.

Status: **P0 (read-only)**. Em produção vale o **plano B** (HTTP em
`backup-drive`) — ver `docs/adr-gateway-winner.md` e `docs/gateway-fronts.md`.
Esta lib `gateway/` é referência semântica em aposentadoria; nenhum caminho de
produção a importa. Este documento é a fonte do contrato original do P0. O Telegram é uma bridge **opcional**;
o app OpenCode, o painel e a CLI usam o mesmo contrato. Nenhum bridge é
pré-requisito para outro.

## 1. Princípios

1. **OpenCode Ephemeral é o control plane.** O workspace real (`personal/`,
   `z2/`, `infra/` e novos repos) é o domínio; o gateway não duplica o workspace.
2. **Read-only por padrão.** `GATEWAY_ENABLED=0` e `GATEWAY_READ_ONLY=1` são os
   defaults. Leitura é permitida por escopo; execução exige aprovação explícita
   e `GATEWAY_READ_ONLY=0`.
3. **Sessões são canônicas.** Bridges apenas se anexam a sessões; não criam um
   “sessão única” paralela. No P0, sessões são apenas um stub read-only.
4. **O LLM nunca recebe shell.** Ele escolhe adapters determinísticos; nenhuma
   task ou bridge executa comando arbitrário.
5. **Reutilizar a malha existente.** Jobs/eventos usam `backup-drive`
   (FastAPI/Celery) e `backup-redis`; não existe broker, fila ou serviço
   paralelo.
6. **Isolamento de falhas.** API/Celery/Redis fora do ar não bloqueiam sessões
   diretas nem o chat read-only. Uma bridge que falha não derruba as outras.
7. **Sem segredos no caminho de leitura.** Redaction antes de qualquer resposta,
   log, evento ou persistência de resultado.

## 2. Visão de componentes

```
OpenCode Ephemeral (control plane)
  └── Workspace Gateway (biblioteca P0; HTTP P1 no backup-drive)
        ├── ProjectRegistry      PROJECTS.md + descoberta no workspace
        ├── RepoAdapter          git/status/diff/arquivos read-only
        ├── SessionAdapter       stub read-only (P1: sidecar autenticado)
        ├── Policy               escopos, read-only, aprovação
        ├── ApprovalStore        nonce/hash, TTL, single-use, auditoria
        └── EventBus/Bridge      fan-out isolado; Telegram/painel/CLI/app
  └── Workspace real <workspace-root> (personal/, z2/, infra/)
```

### 2.1 Ownership no P0

| Módulo | Responsabilidade |
|---|---|
| `gateway/registry.py` | `ProjectRegistry`: índice + descoberta, IDs canônicos, exclusões |
| `gateway/adapters/repo.py` | `RepoAdapter`: status/branch/commit/diff, listagem/leitura segura |
| `gateway/sessions.py` | `StubSessionAdapter`: listar/resumir; nunca criar/prompt |
| `gateway/bridges/base.py` | protocolo `Bridge`, capabilities read-only |
| `gateway/bridges/telegram.py` | `TelegramBridge` fino, sem rede no adaptador |
| `gateway/policy.py` | `PolicyEngine`: decisão por escopo/bridge/projeto |
| `gateway/approvals.py` | `ApprovalStore`: nonce, TTL, single-use, auditoria |
| `gateway/facade.py` | `Gateway`/`GatewayFacade`: composição e serialização pública |

## 3. Modelo de dados

Todos os modelos são dataclasses frozen em `gateway/models.py`. Timestamps são
strings ISO-8601 UTC (`...Z`). Campos internos (path absoluto, `nonce_hash`,
remotes com userinfo) nunca são serializados para bridges/HTTP.

### 3.1 `Project`

| Campo | Tipo | Invariante |
|---|---|---|
| `id` | `str` | caminho relativo POSIX canônico `grupo/nome` (`personal/alpha`) |
| `group` | `str` | `personal`, `z2`, `infra` ou grupo descoberto |
| `name` | `str` | nome do diretório |
| `path` | `str` | absoluto interno; **nunca** exposto publicamente |
| `remote` | `str \| None` | sanitizado: sem userinfo/query/fragment |
| `discovered` | `bool` | achado no filesystem e ausente do `PROJECTS.md` |
| `restricted` | `bool` | reservado; projetos excluídos nem aparecem |

`z2/distributed-config` é excluído por default (`GATEWAY_EXCLUDED_PROJECTS`
adiciona itens). Acesso direto por id/realpath gera `ProjectAccessDenied`.

### 3.2 `ProjectStatus` e `CommitInfo`

`ProjectStatus` contém `project_id`, `branch`, `head`, `upstream`, `ahead`,
`behind`, contadores `staged/modified/untracked/conflicted`, `clean`,
`last_commit` (`CommitInfo` com `hash`, `short_hash`, `subject`, `committed_at`;
o autor/e-mail é PII e não é exposto na serialização pública), `diff_summary`
limitado e `captured_at`.

- `diff_summary` é estatística resumida, redigida e limitada por
  `GATEWAY_MAX_DIFF_LINES`; nunca um patch completo.
- Repo sem commit (unborn HEAD): `last_commit=None`; não é erro.
- Detached HEAD: `branch=None` ou `HEAD`, documentado; não quebra o status.
- `ahead/behind` só quando há upstream; sem upstream, `0/0`.

### 3.3 `FileEntry` e `FileContent`

`FileContent` contém `path` relativo, `content` redigido/truncado,
`bytes_read`, `truncated` e `redacted`. `FileEntry` contém `path`, `kind`
(`file`/`dir`), `size` opcional e `readable`.

Allowlist inicial (configurável): documentação e código-fonte comuns (`.md`,
`.txt`, `.rst`, `.json`, `.yaml`, `.py`, `.js`, `.ts`, `.go`, `.rs`, `.sql`,
`.sh`, `.html`, `.css`, etc.) e nomes como `Dockerfile`, `Makefile`, `README`,
`LICENSE`, `AGENTS.md`, `HANDOFF.md`.

Denylist: `.env*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`, `*.keystore`,
`*.token`, `*.secret`, `*.sqlite*`, `*.db*`, `id_rsa`, `id_ed25519`,
`credentials*`, `secrets*`, `service.json`, `rclone.conf`, `hosts.yml`,
`.opencode-backup-token`, `.npmrc`, `.pypirc`, `.netrc`, e diretórios `.git`,
`node_modules`, `.venv`, `__pycache__`, caches, `dist`, `build`, `.next`,
`.turbo`, `.cache`.

### 3.4 `SessionInfo` e `SessionHandoff`

`SessionInfo`: `id`, `project_id`, `title`, `status` (`active|idle|unknown`),
`source`, `created_at`, `updated_at`, `read_only=True`. Título é redigido e
limitado; nenhum conteúdo de conversa é retornado no P0.

`SessionHandoff`: `session_id`, `project_id`, `summary`, `deep_link` (None no
P0), `created_at`. O stub nunca cria sessão, nunca envia prompt e nunca abre
socket.

### 3.5 `Job`

`Job`: `id`, `kind`, `status` (`queued|running|succeeded|failed|canceled|
needs_approval`), `scope`, `project_id`, `session_id`, `approval_id`,
`idempotency_key`, timestamps, `result` redigido e `error` sanitizado.

P0 não implementa execução de jobs; o modelo e o contrato existem para P1. Os
kinds previstos: `repo_read`, `session_list`, `session_handoff`,
`session_prompt`, `browser_job`, `job_finalize`. Nenhum kind é shell livre.

### 3.6 `BridgeInfo`

`name`, `kind`, `enabled`, `capabilities: frozenset[str]`, `description`. As
capabilities P0 são somente leitura. Execução (`session:prompt`, `job:enqueue`,
`browser:job`, `deploy`, `shell`) nunca é capability de bridge P0.

### 3.7 `Approval`

`id`, `scope`, `status` (`pending|approved|denied|expired|used`),
`requested_by`, `requested_at`, `expires_at`, `nonce_hash`, `project_id`,
`session_id`, `reason`, `approved_by`, `approved_at`, `used_at`.

Invariantes:

- O nonce bruto só aparece uma vez em `ApprovalGrant`; o store persiste apenas
  SHA-256.
- TTL default 300s (`GATEWAY_APPROVAL_TTL_SECONDS`, 30..3600).
- Single-use: `consume` marca `used`; replay falha com `ApprovalUsed`.
- Escopo/projeto/sessão são binding exato; não há escalada por prefixo.
- Auditoria append-only guarda ator, ação, outcome, ids e timestamp, sem nonce.

### 3.8 `Event`

`id`, `type`, `created_at`, `sequence`, `project_id`, `session_id`, `job_id`,
`payload` redigido. Eventos P0 são gerados apenas pelo facade/adapters locais;
P1 usa Redis pub-sub/fila existente, sem broker novo.

## 4. Contrato da Gateway API

### 4.1 P0 — biblioteca/facade

O P0 entrega a facade (`gateway/facade.py`) com métodos equivalentes às rotas
abaixo. O HTTP `/api/gateway/*` é **P1** e deve ser montado no `backup-drive`
existente, não em um serviço novo.

| Método da facade | Equivalente HTTP P1 | Retorno |
|---|---|---|
| `list_projects()` | `GET /api/gateway/projects` | lista de projetos públicos |
| `project(project_id)` | `GET /api/gateway/projects/{id}` | metadados do projeto |
| `project_status(project_id)` | `GET /api/gateway/projects/{id}/status` | branch/head/commit/diff |
| `list_files(project_id, path="")` | `GET /api/gateway/projects/{id}/files?path=` | `FileEntry[]` |
| `read_file(project_id, path)` | `GET /api/gateway/projects/{id}/file?path=` | `FileContent` |
| `list_sessions(project_id=None)` | `GET /api/gateway/sessions` | `SessionInfo[]` |
| `session(session_id)` | `GET /api/gateway/sessions/{id}` | `SessionInfo` |
| `handoff(session_id)` | `GET /api/gateway/sessions/{id}/handoff` | `SessionHandoff` |
| `list_bridges()` | `GET /api/gateway/bridges` | `BridgeInfo[]` |
| `events(since=None, limit=...)` | `GET /api/gateway/events` | `Event[]` (P1) |

Regras de resposta:

- IDs relativos; nunca `Project.path` absoluto, `nonce_hash` ou remote com
  credenciais.
- Erros: `{"error": "<code>", "message": "<sanitized>"}`; códigos em
  `gateway/errors.py` (`project_not_found`, `path_not_allowed`,
  `file_not_allowed`, `git_timeout`, `approval_required`, etc.).
- Paginação/limites: `GATEWAY_MAX_LIST_ENTRIES` para arquivos e eventos;
  `GATEWAY_MAX_READ_BYTES` para conteúdo; `GATEWAY_MAX_DIFF_LINES` para diff.
- Auth P1: endpoints internos exigem `Authorization: Bearer <API_TOKEN>` do
  `backup-drive`; o bridge usa um token de escopo mínimo, **nunca**
  `BACKUP_TOKEN`. Endpoints públicos só de health, sem segredos.

### 4.2 P1 — jobs e aprovações (reuso do backup-drive)

Contrato alvo, sem criar serviço. Detalhes completos em
`docs/gateway-api-celery.md`.

- `POST /api/gateway/jobs` → `202 {"job_id": "..."}`. Body:
  `{kind, project_id, session_id?, scope, params, input?, approval_id?,
  approval_nonce?, idempotency_key, requested_by, reason?}`.
- `GET /api/gateway/jobs/{id}` → status, resultado redigido, erro, timestamps.
- `GET /api/gateway/jobs?project_id=&status=&limit=` → lista paginada.
- `POST /api/gateway/approvals` → `201` com `approval_id` e nonce (uma vez).
- `POST /api/gateway/approvals/{id}/approve` / `deny` → estado atualizado.
- `GET /api/gateway/events?since=<sequence>&limit=...` (polling P1; SSE P2).
- `GET /api/gateway/health` público e `GET /api/gateway/status` autenticado.

Idempotência:

- `idempotency_key` é obrigatório para jobs; dedupe em Redis
  `gateway:idempotency:<sha256>` com TTL de 24h. Repetição devolve o mesmo
  `job_id` (200), sem reexecutar; corpo diferente → 409.
- Aprovação é vinculada a `scope + project_id + session_id + params_hash +
  input_sha256`; nonce 256-bit, TTL 300s, single-use. Execução exige
  `approval_id` **e** `approval_nonce`; o consumo é implícito no `POST /jobs`
  (a biblioteca P0 expõe `consume` explicitamente para testes).
- Payloads e resultados passam por `core.redact` antes de persistir/publicar.
- Auth: `API_TOKEN`/`GATEWAY_API_TOKEN` (nunca `BACKUP_TOKEN`); flag OFF →
  503 `gateway_disabled`; `/health`, `/ready` e `/api/tasks` existentes não
  mudam de shape.

### 4.3 Tasks Celery (P1, fila `gateway`)

O `backup-drive` **não tem o workspace**. As tasks são orquestradores e chamam
um `GatewayExecutor` HTTP (sidecar no container `opencode`), nunca `git`,
Playwright ou shell no processo da API/worker. Sem executor configurado, o job
falha fechado (`executor_not_configured`); P1a usa `FakeExecutor` nos testes.

| Task | Função | Executa shell? |
|---|---|---|
| `gateway.repo_read` | status/diff/arquivos via executor HTTP | não |
| `gateway.session_prompt` | prompt em sessão canônica via sidecar | não; HTTP autenticado |
| `gateway.browser_job` | job de browser com escopo/aprovação (P2) | não; executor/CDP |
| `gateway.job_finalize` | status, redaction, evento, auditoria | não |
| `gateway.watchdog` | alerta/limpeza (P2, fila `observability`) | não |

Regras: fila `gateway` no worker existente; `task_acks_late`, retries
limitados/backoff, `idempotency_key`, time limits, sem argumento arbitrário de
shell; `gateway.session_prompt`/`browser_job` são at-most-once
(`SET NX gateway:job:<id>:dispatched`) e timeout após dispatch vira `uncertain`;
erros redigidos; `tasks.py` do backup-drive não é alterado (teste AST);
`/api/tasks` e `/ready` mantêm o shape exato.

## 5. Matriz de permissões

Escopos canônicos: `repo:read`, `repo:diff`, `docs:read`, `session:list`,
`session:read`, `session:handoff`, `job:read`, `event:read`, `bridge:read`,
`session:prompt`, `session:create`, `job:enqueue`, `browser:job`, `repo:write`,
`deploy`, `shell`.

| Operação/adapter | Leitura | Execução | Aprovação |
|---|---|---|---|
| `ProjectRegistry` list/get | sim (metadados) | não | não |
| `RepoAdapter.status/diff` | sim (git fixo) | não | não |
| `RepoAdapter.list/read` | sim (allowlist + redaction) | não | não |
| `StubSessionAdapter` list/get/handoff | sim (metadados) | não | não |
| `StubSessionAdapter` create/prompt | não | **não no P0** (`NotSupported`) | P1 |
| `TelegramBridge` render/send | sim (capability read-only) | não | pode solicitar aprovação (P1) |
| `PolicyEngine` | decide | só com `read_only=False` + aprovação exata | obrigatória |
| `ApprovalStore` | cria/aprova/consome | não executa nada | TTL/escopo/single-use |

Regras:

- `read_only=True` (default): qualquer escopo de execução é negado, mesmo com
  aprovação (`reason=read_only`). `read_only=False` ainda exige aprovação
  válida e escopo exato.
- `shell` é **sempre negado**; `deploy` só em política explícita futura.
- Bridge desabilitada ou sem a capability do escopo: nega, mesmo com aprovação.
- Projeto excluído/inexistente: nega em qualquer escopo e não vaza conteúdo.
- O LLM/bridge não escolhe comandos; escolhe adapters e escopos determinísticos.

## 6. Aprovação e auditoria

Fluxo P1:

1. Requester pede aprovação para `scope + project/session + razão`.
2. Store gera `approval_id` e nonce criptográfico; devolve nonce **uma vez**.
3. Aprovador (painel/Telegram operador) chama `approve` ou `deny`.
4. Job/execução chama `consume` com `approval_id + nonce + escopo + projeto +
   sessão`; store verifica hash, status, TTL, binding e single-use.
5. Auditoria append-only registra request/approve/deny/consume/expire, sem
   nonce bruto, segredo ou conteúdo.

TTL, status e escopo são verificados antes de qualquer efeito. Não há
autoaprovação silenciosa; o comportamento de requester == approver deve ser
documentado e auditado (recomendado exigir aprovador diferente).

## 7. Sessões e sidecar (P1)

O P0 só lista/resume metadados via `StubSessionAdapter`; não cria sessão, não
envia prompt e não acessa o banco do OpenCode.

Pesquisa verificada no runtime local (OpenCode `v2.4.3`): o servidor canônico
escuta em loopback `127.0.0.1:49374` com HTTP Basic (`opencode` + senha de
`service.json` 0600 ou `OPENCODE_SERVER_PASSWORD`). A API é experimental e não
declara `securitySchemes`. Endpoints relevantes: `GET/POST /api/session`,
`GET /api/session/{id}/message`, `POST /api/session/{id}/prompt` (enfileira),
`POST /api/experimental/session/{id}/wait`, `/api/event` (SSE live-only) e
`/api/experimental/session/{id}/log?after=<seq>` (replay durável).

Arquitetura P1 recomendada:

- sidecar **dentro do container `opencode`**, em `0.0.0.0:8788` na rede privada
  Railway, com Bearer `SESSION_BRIDGE_TOKEN` (distinto de `BACKUP_TOKEN`);
- o sidecar fala com o loopback via `service.json` e expõe apenas rotas de
  projeto/sessão (nunca shell, fs, config, credentials ou proxy genérico);
- nunca expor `49374`/`8788` publicamente; verificar se o link-helper `8787`
  está público antes de adicionar rotas;
- **não** usar `opencode service set hostname|port|password|remote` nem
  redeployar `opencode` na primeira versão: ambos reiniciam o servidor;
- P1a read-only (listar/ler mensagens redigidas/handoff) primeiro; P1b
  create/prompt só com flags (`SESSION_BRIDGE_ALLOW_PROMPT=1`,
  `GATEWAY_READ_ONLY=0`) + aprovação + idempotência;
- fallback read-only/cache quando o sidecar estiver down; write falha e exige
  nova aprovação, nunca retry cego de prompt.

Riscos: a senha local é admin-equivalente; prompt injection; PII/segredos em
títulos/mensagens/tool output; concorrência com sessões diretas; API
experimental e Dockerfile sem pin (`@opencode/cli@2.4.3` recomendado). Nada de
shell/execução arbitrária via sessão. Detalhes em `docs/session-bridge.md`.

## 8. Eventos, fan-out e isolamento

- P0: eventos locais em memória para o facade/testes; sem broker novo.
- P1: publicar eventos redigidos no Redis existente (`gateway:events`) e/ou
  persistir status no result backend; consumidores usam `since`/sequence.
- Fan-out: cada bridge recebe uma cópia; falha de uma bridge é isolada e não
  impede as demais. Sem retry infinito; entrega no máximo uma vez por evento
  no adapter, com dedupe por `event.id`.
- API/Celery/Redis indisponíveis: jobs ficam `queued`/pendentes; chat read-only
  e sessões diretas continuam; alertas do `backup-drive` seguem seu fluxo.
- Nenhuma task publica segredo/PII; `core.redact` antes de persistir/publicar.
- `tasks.py` do backup-drive permanece intocado; a fila `gateway` é adicionada
  em `celery_app.py`/worker com roteamento explícito, sem duplicar
  `notifications/`/`core.redact`.

Matriz de isolamento:

| Falha | Leitura | Enqueue/aprovação | Sessão direta | Chat read-only |
|---|---|---|---|---|
| API backup-drive down | gateway HTTP indisponível | 503 | não bloqueia | comandos antigos continuam |
| worker Celery down | ok | 202; job fica `queued` | não bloqueia | ok |
| Redis/broker down | leitura local ok | 503, sem job órfão | não bloqueia | ok |
| sidecar OpenCode down | sessões stub/stale | prompt 503/erro | sessão direta fora do gateway | ok |
| repo individual ilegível | item `unreadable`; demais ok | 404/422 para aquele repo | não bloqueia | ok |
| Telegram API down | ok | ok, bridge só não entrega | não bloqueia | sem chat |
| event store down | ok | aprovação 503 (fail closed); read job com warning | não bloqueia | ok |

Execução com efeito colateral (`session_prompt`, `browser_job`) é
**at-most-once**: antes de chamar o executor, o worker grava um marker
`SET NX gateway:job:<job_id>:dispatched`; se o marker já existe, marca
`uncertain` e não reenvia. Prompt/browser não usam retry cego; read jobs
idempotentes podem ter retry limitado.

## 9. Feature flags e ambiente

| Variável | Default | Efeito |
|---|---|---|
| `GATEWAY_ENABLED` | `0` | liga o gateway/bridges; OFF mantém o bot atual idêntico |
| `GATEWAY_READ_ONLY` | `1` | nega execução mesmo com aprovação; P1 exige `0` |
| `GATEWAY_WORKSPACE_ROOT` | `/workspace` | raiz do workspace (local: `<workspace-root>`) |
| `GATEWAY_PROJECTS_FILE` | `<root>/PROJECTS.md` | índice de projetos |
| `GATEWAY_EXCLUDED_PROJECTS` | vazio (extra) | ids extras excluídos; `z2/distributed-config` sempre |
| `GATEWAY_MAX_READ_BYTES` | `262144` | limite de leitura |
| `GATEWAY_MAX_LIST_ENTRIES` | `200` | limite de listagem |
| `GATEWAY_MAX_DIFF_LINES` | `80` | limite do diff resumido |
| `GATEWAY_GIT_TIMEOUT_SECONDS` | `5` | timeout de git |
| `GATEWAY_APPROVAL_TTL_SECONDS` | `300` | TTL de aprovação |
| `GATEWAY_APPROVAL_DB` | vazio | SQLite de aprovações; vazio = memória |
| `GATEWAY_SESSION_STUB_FILE` | vazio | snapshot JSON read-only de sessões |
| `GATEWAY_API_TOKEN` | vazio | token P1; fallback `API_TOKEN`, nunca `BACKUP_TOKEN` |
| `GATEWAY_PROJECTS` | vazio | allowlist server-side de projetos no backup-drive |
| `GATEWAY_KINDS` | `repo_read` | kinds habilitados em P1a |
| `GATEWAY_EXECUTOR_URL` | vazio | sidecar HTTP P1b; vazio = fail closed |
| `GATEWAY_EXECUTOR_TOKEN` | vazio | Bearer server-to-server do executor |
| `GATEWAY_QUEUE_MAX_AGE_SECONDS` | `3600` | expires da task na fila |

O bot atual não exige nenhuma dessas variáveis quando `GATEWAY_ENABLED=0` e não
importa `gateway` nesse caminho. Detalhes de API/fila/executor em
`docs/gateway-api-celery.md`.

## 10. Segurança operacional

- **Nunca** reiniciar/redeployar `opencode`/`browser` para aplicar o gateway.
- **Nunca** commitar tokens, PEM, AWS keys, CPF, senhas, e-mails pessoais ou
  chat ids. Usar placeholders `<TOKEN>`, `<GROUP_ID>`, `<PHONE_E164>`.
- `z2/distributed-config` não é listado, lido nem copiado.
- Git: argv fixo, `shell=False`, sem fetch/rede, timeout, `safe.directory`
  explícito para repos de outro UID (processo root), `--no-ext-diff`,
  `--no-textconv`, `--no-color`, `LC_ALL=C`.
- Arquivos: allowlist + denylist, path resolvido dentro do workspace, sem
  symlink escape, limite de bytes, detecção de binário, redaction.
- Respostas públicas: sem path absoluto, remote com userinfo, nonce ou conteúdo
  negado.

## 11. Roadmap

### P0 (este ciclo)
- `docs/gateway.md`.
- `gateway/` read-only: registry, repo adapter, session stub, bridge protocol,
  TelegramBridge fino, policy/approvals, facade.
- Testes com workspace fake, sem rede/shell; flag `GATEWAY_ENABLED=0`.
- Bot atual intocado quando OFF; integração Telegram atrás de flag.

### P1
- Sidecar de sessões e `SessionBridge` real; handoff resumo + deep link.
- HTTP `/api/gateway/*` no `backup-drive`; fila `gateway`; jobs read-only e
  aprovação no painel/Telegram; eventos Redis.
- Testes com FakeRedis/fila fake; nenhum broker novo.

### P2
- `BrowserAdapter` (LinkedIn) com escopo, aprovação, screenshot e status.
- Métricas de custo/tokens, orçamento e kill switch.
- Bridges adicionais (painel/CLI/app) usando o mesmo contrato.

## 12. Critérios de aceite P0

Bloqueantes:

1. `GATEWAY_ENABLED=0` default; bot atual com 96+ testes, sem import/rede de
   gateway no caminho OFF.
2. `ProjectRegistry` lê `PROJECTS.md` + descobre repos; IDs canônicos;
   `z2/distributed-config` excluído; remote sanitizado.
3. Path traversal/symlink escape negados; nenhuma leitura fora do workspace.
4. `RepoAdapter` retorna status/branch/último commit/diff resumido; git fixo,
   `shell=False`, timeout, `safe.directory`.
5. Arquivos com allowlist/denylist, redaction, truncation e binário seguro.
6. `StubSessionAdapter` só lista/resume; create/prompt `NotSupported`.
7. `Bridge`/`TelegramBridge` read-only, sem rede; falha isolada.
8. `PolicyEngine` default deny para execução; `read_only=True` nega mesmo com
   aprovação; bridge sem capability é negada.
9. `ApprovalStore`: nonce único/hash, TTL, single-use, escopo, replay e
   auditoria; SQLite opcional.
10. Facade read-only integra tudo com isolamento de falhas.
11. `pytest` gateway + bot + backup-drive verdes; `compileall`;
    `git diff --check`; gitleaks 0; `tasks.py` inalterado.
12. `opencode`/`browser` não reiniciados; bot atual online; sem deploy/restart
    não autorizado; nenhum segredo/PII commitado.

Desejáveis: smoke no workspace real (`real_workspace`, skip se ausente),
persistência SQLite/concorrência de approvals, teste de headings do doc,
`/api/gateway/*` fino com TestClient se entrar no P1.
