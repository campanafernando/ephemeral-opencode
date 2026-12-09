# Gateway ↔ Assistant/LinkedIn — mapeamento de arquitetura

> **Legacy/optional — not part of the default 6-service profile; see [docs/architecture.md §Services](architecture.md#services). The bridge owns the new bot/session contract; Celery/Redis/backup-drive are migration-only.**
>
> The LinkedIn/personal-ops mapping below is an operator-specific legacy module (`backup-drive/personal_api.py`, `telegram-bot` persona), not part of the default profile installs.

Status: **documento de arquitetura/contrato de intenção**. Consolida a bridge
Assistant (Telegram, linguagem livre) com o contrato hexagonal do Gateway sem
introduzir broker, fila, Redis ou serviço novo. Complementa
`docs/gateway.md` (P0 read-only) e `docs/gateway-api-celery.md` (P1 sobre a
malha existente).

> Regra central: a malha é **uma** — `backup-drive` FastAPI/Celery +
> `backup-redis`. O facade do Gateway permanece **read-only**; escrita
> (`session_prompt`, `browser_job`, submit) só acontece por um execute kind com
> aprovação explícita. O Assistant é **uma** bridge entre várias (painel, CLI,
> app), não um control plane paralelo.

Legenda de estado: **[exists]** = código/doc presentes neste repositório;
**[conceitual]** = contrato desejado, ainda sem implementação. Nenhuma seção
descreve endpoint inventado: as rotas citadas abaixo existem em
`backup-drive/personal_api.py` ou `docs/gateway-api-celery.md`.

## 1. Fronteiras

```
Assistant (Telegram, free-form PT-BR/EN)  ── bridge de entrada ──┐
painel / CLI / app (futuro)              ── bridge de entrada ──┤
                                                               ▼
                                      Gateway facade / ports (seam determinística)
                                                               │
   ┌───────────────────────────────┬─────────────────────────────┬────────────────────────────┐
   │ LinkedInPort                  │ OpportunityPort             │ WorkspacePort (conceitual)  │ ApplicationChannel [exists]
   │ search/search_posts/          │ new/applied/mark            │ RepoAdapter [exists]        │ prepare/submit [exists]
   │ prepare/submit/health         │                             │ + session_prompt (P1b)      │ Easy Apply/ATS/Gupy/email
   └───────────────┬───────────────┴──────────────┬──────────────┴──────────────┬─────────────┘
                   ▼                              ▼                             ▼                          ▼
   PersonalApiLinkedInAdapter        OpportunityStore (SQLite)          RepoAdapter / sidecar      LinkedInOps / AtsOps
   [exists]                          [exists]                           [exists/P1b]               + BrowserAutomation (CDP)
                   └──────────────────────────────┬─────────────────────────────┘
                                                  ▼
                    backup-drive: /api/personal/* · /api/gateway/* · fila `gateway` · backup-redis
```

O núcleo não importa FastAPI, Celery, Playwright, Redis, Telegram ou SDK de
LLM; a direção é `bridge → porta → adapter`, conforme
`docs/personal-ops-architecture.md`. O LLM escolhe adapters/escopos
determinísticos — nunca shell, URL arbitrária ou credencial.

## 2. Ports

| Porta | Estado | Contrato | Implementação |
|---|---|---|---|
| `LinkedInPort` | [exists] (`gateway/ports.py`) | `search(query, limit, posted_within_days)`, `search_posts(query, limit)`, `prepare(job_url, profile, answers)`, `submit(token)`, `health()` | `PersonalApiLinkedInAdapter` (`gateway/adapters/linkedin.py`) sobre `/api/personal/*` |
| `OpportunityPort` | [exists] | `new()`, `applied()`, `mark(url, status)` | `OpportunityStore` (`telegram-bot/opportunities.py`) no SQLite do bot |
| `WorkspacePort` | conceitual | leitura de repos/diff/arquivos; futura escrita em sessões | `RepoAdapter` em `gateway/adapters/repo.py` [exists]; escrita via `session_prompt` (P1b) |
| `ApplicationChannel` | [exists] `backup-drive/application_channels.py` | `prepare(job, profile, cv_ref) -> ApplicationPreview` (com `confirmation_token` one-time) e `submit(confirmation_token) -> ApplicationResult` | `GenericFormAdapter`, `GupyAdapter`, escolha por `ApplicationOrchestrator` conforme `apply_channel` |

`LinkedInPort` é uma porta **write-capable** usada pelo Assistant/backup-drive;
o facade `gateway.facade.Gateway` continua read-only. Essa distinção deve
permanecer explícita: a adapter escreve no domínio personal-ops, não transforma
o Gateway P0 em executor.

Canais de candidatura já previstos em `docs/personal-ops-architecture.md`:
`linkedin_easy_apply`, `external_ats`, `gupy`, `email`. Campo obrigatório
desconhecido → `needs_human` (label seguro), nunca chute.

## 3. Adapters

- **Personal API** (`backup-drive/personal_api.py`, [exists]): rotas
  `POST /api/personal/linkedin/search`, `POST /api/personal/posts/search`,
  `POST /api/personal/linkedin/apply/prepare`,
  `POST /api/personal/linkedin/apply/submit`; health/CV em
  `GET /api/personal/health`, `GET /api/personal/cv`, `GET /api/personal/cv/{name}`.
  Gate: `PERSONAL_OPS_ENABLED` + `PERSONAL_OPS_TOKEN` (Bearer) e
  `PERSONAL_OPS_LINKEDIN_ENABLED` para as rotas LinkedIn; fail-closed quando
  desconfigurado. `Cache-Control: no-store`.
- **LinkedInOps/AtsOps** ([exists]): `build_linkedin_ops()` monta
  `LinkedInOps` (`personal_linkedin.py`) de forma lazy; a automação de browser
  (`BrowserAutomation`: `goto`/`fill`/`upload`/`click`/`screenshot`/
  `detect_challenge`) é genérica, não específica de LinkedIn. Nenhum
  Playwright/LLM/shell roda no processo da API por decisão do LLM.
- **`PersonalApiLinkedInAdapter`** [exists]: httpx lazy, Bearer,
  `follow_redirects=False`, `trust_env=False`, respostas limitadas, erros
  sanitizados (sem URL/token/body), cliente injetável em testes, sem PII em
  `repr`. É a seam para adapters `browser_job`/workspace.
- **OpportunityStore** [exists]: SQLite do bot (0600, WAL), URL canônica
  (sem query/fragment), status `new|seen|applied|skipped|failed`, `source`
  `bot|operator|digest`; filtro durável de já aplicados entre restarts.
- **Telegram digest** [exists]: `maybe_run_digest()` chamado após cada poll
  do `run_loop`; flags `PERSONAL_OPS_DIGEST_ENABLED` (default off),
  `PERSONAL_OPS_DIGEST_INTERVAL_SECONDS` (default 7200, mín. 1800) e
  `PERSONAL_OPS_DIGEST_LIMIT` (default 5).

## 4. Fluxo ponta a ponta (implementado; flags de produção)

1. **Ingestão livre**: o operador escreve naturalmente ("Ei, essas
   oportunidades: <links>"). A bridge extrai URLs http(s), faz
   `OpportunityStore.upsert(..., source="operator")` e dedupe contra
   `applied_urls()`. Posts (`linkedin.com/posts|pulse`) são listados como
   publicações, nunca candidaturas. Sem pergunta ao operador.
2. **Busca/digest**: varredura agendada ou `maybe_run_digest()` usa a intenção
   durável (7 dias → fallback 30) via `search`/`search_posts`; resultados entram
   como `source="bot|digest"`, são marcados `seen` e enviados como
   "Ei, separei estas oportunidades novas: …". O digest **não** aplica sozinho.
3. **Preparo**: "aplica"/"preenche"/"manda bala" dispara `prepare(...)` no
   `ApplicationChannel` escolhido (`ApplicationOrchestrator`), com perfil
   durável (`telegram-bot/profile.py`), CV EN e `answers` já conhecidos
   (notice/salary). O comando "preenche o form" consulta
   `GET /api/personal/ats/current` para agir na **aba já aberta** no browser
   compartilhado; se não houver aba, busca a vaga. Formulário longo é
   preenchido até o limite do perfil; perguntas obrigatórias desconhecidas
   viram `needs_human` com o label e o bot pergunta uma por uma — sem inventar
   resposta. A página fica aberta no gate humano para o operador ver/interagir.
4. **Auto-submit**: com `PERSONAL_OPS_AUTO_SUBMIT=1`, o submit usa o
   `confirmation_token` **one-time gerado por `prepare`** — token interno de
   efeito colateral, não uma rodada de confirmação no chat. Um 502/503/timeout
   transitório é reexecutado uma vez; se o token já tiver sido consumido, o
   resultado é `uncertain` (não “não enviado”), e o operador confere no
   LinkedIn. Após sucesso:
   `mark_applied(url)` durável; cards mortos/ambíguos são `skipped`/`failed` e
   o fluxo segue para o próximo card. A política vigente (brief v2) é
   auto-submit; o handoff anterior ("nunca submit sem confirmação explícita")
   ficou superado — ver risco em §7.
5. **Gate humano**: CAPTCHA, senha/login/2FA/consentimento e dúvidas
   obrigatórias do formulário interrompem o operador. A aba permanece aberta e
   em primeiro plano no browser compartilhado. Dados básicos (nome, e-mail,
   telefone, LinkedIn, salário, país) vêm do perfil durável; o bot só pergunta
   o que não consegue derivar e nunca inventa resposta.
6. **Evidência**: URL/canal/timestamp/status, sem PII, sem bytes de CV, sem
   token.

## 5. Mapeamento para o Gateway existente

| Conceito Assistant/personal-ops | Contrato Gateway existente | Como se liga |
|---|---|---|
| Bridge Telegram | `gateway/bridges/base.py` (`Bridge`, capabilities read-only) + `telegram.py` | [exists] bridge fina, sem rede no adapter; capabilities de execução não são P0 |
| `LinkedInPort.search/prepare/submit` | facade **read-only** + adapters write-capable separados | submit não é método do facade; usa `/api/personal/*` |
| Ação de browser via Gateway | kind `browser_job` (`gateway_contract.validate_kind`; `gateway_tasks.py`; `GatewayExecutor.browser_job`) | hoje **P2**, fail-closed (`executor_not_supported`); é o ponto de entrada futuro que impõe aprovação |
| Ação em sessão/workspace | kind `session_prompt` (`gateway_contract`; `GatewayExecutor.session_prompt`) | P1b via sidecar no container `opencode`; mesmo padrão de aprovação |
| Leitura de repo/sessão | kind `repo_read` + `RepoAdapter` | P1 implementado; executor HTTP, sem git/shell na API |
| Fila/eventos | fila `gateway` no worker existente; namespace Redis `gateway:*` | `send_task(queue="gateway")`; `backup-drive/tasks.py` inalterado; `/api/tasks` e `/ready` com shape exato |
| Aprovação | `POST /api/gateway/approvals` + `/approve`/`/deny`; `consume` no `POST /api/gateway/jobs` | binding exato: `scope + project_id + session_id + params_hash + input_sha256` |
| Idempotência | `idempotency_key` + `gateway:idempotency:<sha256>` (24h) | replay devolve o mesmo `job_id`; CORPO diferente → 409 |
| Efeito colateral | `SET NX gateway:job:<id>:dispatched` | at-most-once; timeout após dispatch → `uncertain`, sem retry cego |

Flags que controlam a fronteira de execução (defaults em
`docs/gateway-api-celery.md`): `GATEWAY_ENABLED=0`, `GATEWAY_READ_ONLY=1`,
`GATEWAY_ALLOW_EXECUTE=0`, `GATEWAY_KINDS=repo_read`,
`GATEWAY_PROJECTS` vazio (deny all), `GATEWAY_API_TOKEN` (fallback `API_TOKEN`,
nunca `BACKUP_TOKEN`). `GATEWAY_ALLOW_EXECUTE=1` **não basta sozinho**: é
necessário `GATEWAY_ENABLED=1`, `GATEWAY_READ_ONLY=0`, kind habilitado, projeto
na allowlist, aprovação válida e idempotency key. `shell` é sempre negado.

## 6. Controle de workspace no futuro

As mesmas portas servem para repos e sessões: leitura por `RepoAdapter`
(`status`/`diff`/arquivos com allowlist e redaction); escrita em sessão canônica
por `session_prompt` com aprovação e idempotência; job de browser por
`browser_job`. O sidecar fica no container `opencode` (link-helper ou
equivalente) com Bearer `GATEWAY_EXECUTOR_TOKEN`, sem expor `49374`/`8788`
publicamente e sem reiniciar `opencode`/`browser` na primeira versão. O
Assistant continua sendo apenas uma das bridges que anexam a sessões — o gateway
não cria uma "sessão única" paralela (`docs/gateway.md`, princípio 3).

## 7. Migração e riscos

- **Caminhos duplos de escrita**: hoje o submit vai do bot direto ao
  `/api/personal/linkedin/apply/submit`; amanhã pode entrar por
  `POST /api/gateway/jobs` (`browser_job`). Durante a migração, definir um dono
  por efeito: URL canônica no `OpportunityStore` + `idempotency_key` do job;
  marcar `applied` uma única vez; nunca reenviar após `dispatched=true`.
- **Fronteira de aprovação**: auto-submit do Assistant **não** passa hoje pelo
  Gateway e portanto não é "aprovado" por ele. Não confundir o token one-time
  de `prepare` com `approval_id`/`approval_nonce`. Duas trilhas de auditoria
  devem ser correlacionadas por URL/canal/timestamp sem PII.
- **Política de submit divergente**: handoff antigo exigia confirmação no chat;
  brief v2 e este fluxo adotam auto-submit por flag. Registrar a mudança antes
  de habilitar em produção; se a política voltar a exigir flag off, o gate
  humano passa a incluir a confirmação por vaga/lote.
- **PII/segredos**: perfil, CV, `PERSONAL_OPS_TOKEN`, `CDP_TOKEN`, nonce e URLs
  com tracking não entram em log, evento, resultado do job, chat ou persistência;
  usar `core.redact`/`gateway.redact`, DB 0600, tokens one-time, limiares de
  bytes. A auditoria do Gateway nunca grava nonce bruto.
- **CAPTCHA/senha**: único gate humano legítimo; falha de transição/estado
  ambíguo vira `needs_human`/`uncertain`, nunca submit duplo.
- **LLM sem shell**: `shell` é escopo sempre negado; tasks `gateway_tasks.py`
  não importam Celery/httpx/Playwright/subprocess, e adapters determinísticos
  escolhem ações.
- **Defaults seguros**: com `GATEWAY_ENABLED=0` o bot atual permanece idêntico;
  nenhum deploy/restart de `opencode`/`browser`, nenhum broker/Redis/fila/beat
  paralelo, nenhuma alteração a `backup-drive/tasks.py`, `/api/tasks` ou `/ready`.
- **Publicações**: `POST /api/personal/posts/search` são evidência, não
  candidatura; falha de busca é soft (`results: []`), sem PII.

## 8. Referências

- `docs/gateway.md` — princípios, P0 read-only, modelo de dados, permissões.
- `docs/gateway-api-celery.md` — endpoints `/api/gateway/*`, Redis, tasks,
  aprovação e flags de execução.
- `docs/personal-ops-architecture.md` — hexágono, eventos, canais de
  candidatura e migração.
- `gateway/README.md`, `gateway/adapters/repo.py`, `gateway/models.py`.
- `backup-drive/personal_api.py`, `backup-drive/application_channels.py`,
  `backup-drive/gateway_contract.py`, `backup-drive/gateway_executors.py`.
