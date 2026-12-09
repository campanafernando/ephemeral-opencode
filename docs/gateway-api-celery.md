# Gateway API/Celery — contrato P1 sobre a malha existente

> **Legacy/optional — not part of the default 6-service profile; see [docs/architecture.md §Services](architecture.md#services). The bridge owns the new bot/session contract; Celery/Redis/backup-drive are migration-only.**
>
> The `/api/gateway/*` + Celery `gateway` queue contract below is the legacy/migration path. A new install needs no Celery or Redis: bot/session/sales go through `bridge/` + Postgres.

Status: **P1a implementado e deployado com `GATEWAY_ENABLED=0`**
(deployment `<deployment-id>`; rollback
`<rollback-id>`). O P0 entrega a biblioteca read-only
(`gateway/`); este documento define e o P1a implementa a camada
API/store/tasks sobre o `backup-drive`/`backup-redis` existentes. P1b (sidecar
e executor real) ainda depende de autorização e validação.

> Regra central: **um único** FastAPI/Celery/Redis. A fila `gateway` é uma
> routing key nova no mesmo broker; não há serviço, broker, Redis ou beat
> paralelo. `backup-drive/tasks.py` não é alterado.

## 1. Topologia

```
Telegram / painel / CLI
        │ HTTPS + Bearer (API_TOKEN ou GATEWAY_API_TOKEN)
        ▼
backup-drive FastAPI — /api/gateway/*
        │ send_task(queue="gateway")
        ▼
backup-redis — broker + result backend + store gateway:*
        │ consume
        ▼
Celery worker — gateway.repo_read / gateway.session_prompt /
                gateway.browser_job / gateway.job_finalize
        │ HTTP + executor token (workspace não está no backup-drive)
        ▼
sidecar no container opencode (P1b) — workspace/sessões/CDP
```

Achado crítico: o `backup-drive` não monta o workspace e o servidor OpenCode
escuta em loopback dentro do container `opencode`. As tasks **não podem** rodar
`git`, ler `<workspace-root>` ou chamar o OpenCode diretamente. Elas orquestram um
`GatewayExecutor` HTTP; sem executor configurado, falham fechado
(`executor_not_configured`), nunca caem para shell.

## 2. Endpoints `/api/gateway/*`

| Método | Rota | Onda | Função |
|---|---|---|---|
| `POST` | `/api/gateway/jobs` | P1 | cria/enfileira job idempotente |
| `GET` | `/api/gateway/jobs/{id}` | P1 | status, resultado redigido, erro |
| `GET` | `/api/gateway/jobs` | P1 | lista paginada |
| `GET` | `/api/gateway/events?since=` | P1 | eventos por cursor (polling) |
| `POST` | `/api/gateway/approvals` | P1 | cria aprovação com nonce/escopo/TTL |
| `GET` | `/api/gateway/approvals/{id}` | P1 | consulta sem nonce |
| `POST` | `/api/gateway/approvals/{id}/approve` | P1 | aprova (nonce) |
| `POST` | `/api/gateway/approvals/{id}/deny` | P1 | nega |
| `GET` | `/api/gateway/health` | P1 | health público sem segredos |
| `GET` | `/api/gateway/status` | P1 | contadores/fila/worker |
| `POST` | `/api/gateway/jobs/{id}/cancel` | P2 | cancela |
| `POST` | `/api/gateway/jobs/{id}/retry` | P2 | novo job/nova aprovação |
| `GET` | `/api/gateway/audit` | P2 | auditoria |

- Base privada: `http://<backup-drive-service>.railway.internal:8080`.
- `Authorization: Bearer <API_TOKEN ou GATEWAY_API_TOKEN>`; **nunca**
  `BACKUP_TOKEN` (401). Sem token em query.
- `Cache-Control: no-store`; corpo máx. 128 KiB; campos desconhecidos → 422.
- Envelope de erro: `{error, message, request_id, retryable}`; mensagem curta e
  redigida.
- Flag OFF: endpoints autenticados → **503 `gateway_disabled`**; health público
  informa `gateway.enabled=false`. `/health`, `/ready`, `/api/tasks` existentes
  mantêm o shape exato.

## 3. Job

### 3.1 Request

```json
{
  "kind": "repo_read",
  "project_id": "personal/ephemeral-opencode",
  "session_id": null,
  "scope": "repo:read",
  "params": {
    "paths": ["README.md"],
    "include_status": true,
    "include_diff": false,
    "include_content": true,
    "max_bytes": 131072,
    "max_files": 10,
    "max_diff_lines": 80
  },
  "input": {},
  "approval_id": null,
  "approval_nonce": null,
  "idempotency_key": "tg:<chat-hash>:<update-id>:<action-hash>",
  "requested_by": "telegram:user:<hash>",
  "reason": "status do repositório"
}
```

- `kind`: `repo_read` em P1; `session_prompt`/`browser_job` somente com flags +
  aprovação.
- `project_id` precisa estar em `GATEWAY_PROJECTS` (allowlist server-side); o
  executor revalida path/symlink/allowlist.
- `scope` é string canônica (`repo:read`, `repo:diff`, `docs:read`,
  `session:prompt`, `browser:job`), não objeto.
- `session_id` é obrigatório para `session_prompt` e proibido em `repo_read`.
- `input` (prompt/params sensíveis) não é persistido no job record; fica em
  `gateway:job:<id>:payload` com TTL curto e é apagado no finalize.
- Execução exige `approval_id` **e** `approval_nonce`; leitura não exige
  aprovação por default.
- `idempotency_key` é obrigatória; replay devolve o mesmo `job_id` (200) e não
  reenfileira. Mesma key + corpo diferente → 409 `idempotency_conflict`.

### 3.2 Response e estados

`202` com `{job_id, kind, project_id, scope, status:"queued", created_at,
expires_at, deduplicated:false, poll_url, events_url}`.

Estados canônicos: `queued`, `running`, `succeeded`, `failed`, `canceled`,
`needs_approval`; extensões P1: `uncertain`, `expired`.

- `queued` além de `expires_at` → `expired`.
- `running` além de `expires_at` → `uncertain` (pode ter havido efeito).
- `session_prompt`/`browser_job` são **at-most-once**: marker
  `SET NX gateway:job:<id>:dispatched` antes do executor; se já existe e não há
  outcome → `uncertain`, sem reenvio.
- Resultado redigido/truncado; nunca devolve prompt, transcript, token, path
  absoluto ou nonce.

### 3.3 Ordem transacional

1. autenticar/validar schema/allowlist/política;
2. aprovação de execução: verificar `approved`, TTL, nonce e binding exato
   (`scope + project_id + session_id + params_hash + input_sha256`), **sem
   consumir ainda**;
3. criar job idempotente;
4. se novo e execução: `ApprovalStore.consume(...)` marca `used` atomicamente;
5. enfileirar `gateway.<kind>` com `task_id=job_id`, `queue="gateway"`,
   `expires=GATEWAY_QUEUE_MAX_AGE_SECONDS`;
6. se o enqueue falhar após o consumo, job fica `failed` e a aprovação
   permanece `used` (fail-closed); nova tentativa exige nova aprovação.

## 4. Aprovação

- `POST /approvals`: nonce 256-bit (`secrets.token_urlsafe(32)`), retornado
  **uma vez**; só SHA-256 é persistido; TTL default 300s (30–3600).
- Binding: `scope + project_id + session_id + params_hash + input_sha256`;
  `scope_hash` é hash canônico desse conjunto.
- `approve`/`deny` são decisão single-use (`SET NX`); `consume` é single-use e
  valida nonce/escopo/projeto/sessão/expiração.
- Nonce nunca aparece em `GET`, evento, log, chat ou result backend.
- P2: `panel_token` HMAC em fragmento de URL para aprovação no painel; P1 usa
  o bridge/painel com token server-side.

## 5. Store Redis (namespace `gateway:`)

| Chave | Tipo/TTL | Uso |
|---|---|---|
| `gateway:job:<id>` | JSON; 24h pendente / 7d terminal | job canônico |
| `gateway:job:<id>:payload` | JSON; 2h | input sensível, apagado no finalize |
| `gateway:job:<id>:dispatched` | NX; 24h | at-most-once de side effect |
| `gateway:job:<id>:outcome` | JSON; 24h | resultado da task |
| `gateway:jobs:index` | ZSET; trim 50k | lista/ordenação |
| `gateway:idempotency:<hash>` | JSON; 24h | key + request hash |
| `gateway:approval:<id>` | JSON; TTL+300s | aprovação sem nonce cru |
| `gateway:approval:<id>:nonce` | hash; TTL+300s | verifier |
| `gateway:approval:<id>:decision` | NX; 7d | decisão única |
| `gateway:approval:<id>:used` | NX; 7d | uso único |
| `gateway:events` | Stream; 10k/7d | fan-out |
| `gateway:event:sequence` | counter | cursor monotônico |
| `gateway:deadletter` | ZSET; trim 7d | failed/uncertain |
| `gateway:audit` | list; 10k/30d | auditoria resumida |
| `gateway:rl:<bucket>:<window>` | counter; 60s | rate limit |

- Mesmo `REDIS_URL`/DB; prefixos `obs:`/`waha:`/Celery intocados.
- O result backend do Celery **não** é fonte de verdade; tasks gateway usam
  `ignore_result=True`.
- Redis sem persistência pode perder jobs/aprovações em restart: fail-closed,
  TTL curto e nenhum efeito irreversível. AOF/volume é decisão de infra fora
  deste contrato.

## 6. Tasks Celery (fila `gateway`)

| Task | Efeito | Retries | Timeouts | Idempotência |
|---|---|---:|---|---|
| `gateway.repo_read` | leitura via executor | 3 (2/4/8s+jitter) | 20s/30s | lock; reexecução segura |
| `gateway.session_prompt` | prompt no sidecar | 1 só se `dispatched=false` | 90s/120s | `dispatched` + outcome |
| `gateway.browser_job` | browser (P2) | 1 só se `dispatched=false` | 120s/180s | `dispatched` + outcome |
| `gateway.job_finalize` | estado/evento terminal | 5 (1/2/4/8/16s) | 10s/15s | `finalize` + event NX |
| `gateway.watchdog` | alerta/limpeza (P2) | 0 | 20s/30s | dedupe por assinatura |

- Payload do broker: `{schema:"gateway/task/v1", job_id, kind}`; prompt/resultado
  ficam no Redis, nunca no broker/result backend.
- `gateway_tasks.py` não importa Celery/FastAPI/httpx/redis/subprocess/socket;
  wrapper Celery fica em `celery_app.py` com imports lazy.
- `gateway.job_finalize` grava estado terminal e evento uma única vez; se não
  houver outcome, `failed`/`result_missing` (nunca inventa sucesso).
- `gateway.watchdog` usa a fila `observability` existente para detectar worker
  gateway morto; alertas usam `send_alert`/provider existente, sem duplicar
  `notifications/`.

### 6.1 Executor

```python
class GatewayExecutor(Protocol):
    def repo_read(self, *, job_id, project_id, scope, params) -> ExecutorResult: ...
    def session_prompt(self, *, job_id, project_id, session_id, prompt,
                       max_output_tokens) -> ExecutorResult: ...
    def browser_job(self, *, job_id, project_id, scope, params,
                    input_params) -> ExecutorResult: ...
```

- P1a: `FakeExecutor` nos testes; produção sem executor falha fechado.
- P1b: `HttpGatewayExecutor` para sidecar no container `opencode`; URL fixa por
  env, Bearer `GATEWAY_EXECUTOR_TOKEN`, `follow_redirects=False`, sem SSRF por
  URL de job. Preferir estender o link-helper existente a criar nova porta.
- `ExecutorResult` informa `dispatched`; `true`/desconhecido impede retry cego.

## 7. Flags e rollout

| Flag | Default | Efeito |
|---|---|---|
| `GATEWAY_ENABLED` | `0` | endpoints/fila; OFF = 503 e worker não consome |
| `GATEWAY_READ_ONLY` | `1` | `0` só em P1b com aprovação |
| `GATEWAY_KINDS` | `repo_read` | kinds habilitados |
| `GATEWAY_ALLOW_EXECUTE` | `0` | libera prompt/browser |
| `GATEWAY_PROJECTS` | vazio (deny all) | allowlist server-side |
| `GATEWAY_EXECUTOR_URL` | vazio | sidecar; vazio = fail closed |
| `GATEWAY_EXECUTOR_TOKEN` | vazio | segredo server-to-server |
| `GATEWAY_API_TOKEN` | vazio | fallback `API_TOKEN`; nunca `BACKUP_TOKEN` |
| `GATEWAY_APPROVAL_TTL_SECONDS` | `300` | TTL de aprovação |
| `GATEWAY_IDEMPOTENCY_TTL_SECONDS` | `86400` | dedupe de jobs |
| `GATEWAY_PAYLOAD_TTL_SECONDS` | `7200` | prompt/input sensível |
| `GATEWAY_QUEUE_MAX_AGE_SECONDS` | `3600` | expires do Celery |

Rollout: P1a código + testes com flag OFF; P1b sidecar e executor real somente
com autorização; P2 browser/painel/SSE/watchdog. Rollback: `GATEWAY_ENABLED=0`
e redeploy; jobs expiram por TTL; backup/observability intocados.

## 8. Testes e aceite P1a

- `FakeGatewayStore`, `GatewayFakeRedis`, `FakeQueueProvider`, `FakeExecutor`,
  `FakeClock`; sem rede/Redis/Celery reais.
- Auth: sem token 401; `BACKUP_TOKEN` 401; bridge sem capability 403; flag OFF
  503; worker não consome.
- Jobs: 202/replay 200/409; enqueue falha → 503 sem job órfão; aprovação
  expirada/usada/escopo errado; nenhum executor chamado sem aprovação.
- Tasks: repo_read sucesso/erro transitório/permanente; prompt timeout antes/
  depois de dispatch; finalize duplicado; `uncertain` sem retry cego.
- Regressão: `backup-drive` 163 + novos; `telegram-bot` 96; `/api/tasks` com
  exatamente 2 nomes; `/ready` com exatamente 3 checks; `tasks.py` diff vazio;
  gitleaks 0.

## 9. O que não fazer

- Não criar segundo Redis/broker/fila/serviço/beat.
- Não tocar `tasks.py`, `TASK_NAMES`, `/api/tasks` ou `/ready`.
- Não colocar `BACKUP_TOKEN` no bot/painel/gateway.
- Não executar shell/git/Playwright/LLM no processo da API ou do bot.
- Não persistir prompt/resultado em log, evento ou result backend.
- Não reexecutar side effect após `dispatched=true`; usar `uncertain`.
- Não expor endpoint sem Bearer (exceto `/health` secret-free).
- Não reiniciar/deployar `opencode`/`browser` sem autorização.
