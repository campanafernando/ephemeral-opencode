# telegram-bot — Assistant

> **Legacy/optional — not part of the default 6-service profile; see [docs/architecture.md §Services](../docs/architecture.md#services). The bridge owns the new bot/session contract; Celery/Redis/backup-drive are migration-only.**
>
> **Cutover:** the default bot path is now `bridge/` — one separate `python -m app.poller` process per bot token (Postgres `bot_poll_offsets`), never started by the bridge API. Poll **one token from exactly one process at a time**: stop this legacy `telegram-bot` service before starting a bridge poller for the same token (two concurrent `getUpdates` pollers → Telegram `409`).

Bot interativo do projeto `ephemeral-opencode`. Roda no Railway como serviço
**always-on** usando **long polling** (`getUpdates`), sem webhook público.
É a persona operacional do Assistant: conversa com memória durável, consulta o
workspace/gateway em modo read-only e pode preparar ações para aprovação.

O bot **não envia alertas de backup**: o `backup-drive` já entrega esses alertas
ao mesmo grupo pelo provider de notificações. Aqui não há duplicação de canal.

A personalidade é derivada de traços públicos do operador (`persona.md`), não
de mensagens privadas. DMs do X não são acessadas nem copiadas.

## Estrutura

```
telegram-bot/
├── app.py              # validação de env, wiring, loop long polling, sinais
├── telegram.py         # cliente mínimo da Bot API (getMe/getUpdates/sendMessage)
├── llm.py              # cliente OpenAI-compatible (chat/completions)
├── scope.py            # sanitização, injection, system prompt e escopo
├── handlers.py         # comandos, allowlist, rate limit, memória, gateway
├── store.py            # histórico por chat em SQLite (/data), retenção/limite
├── memory.py           # memória durável, busca determinística e extração
├── persona.md          # traços de voz/valores da persona
├── persona.py          # carregamento do bloco de persona
├── gateway_client.py   # cliente /api/gateway (read-only + approvals)
├── orchestrator.py     # comandos/intents read-only para o gateway
├── ops.py              # /status e /backup (HTTP read-only)
├── health.py           # /health e /ready opcionais (HEALTH_PORT)
├── knowledge.md        # fatos de arquitetura/runbook/limites usados no prompt
├── requirements.txt
├── requirements-dev.txt
├── Dockerfile
├── .env.example
└── tests/
```

## Comandos

| Comando | Comportamento |
|---|---|
| `/help` | lista os comandos e o escopo |
| `/status` | consulta `STATUS_URLS` e mostra ok/falha por alvo, sem corpo bruto |
| `/backup` | consulta `GET {BACKUP_URL}/health` e mostra último snapshot/workspace |
| `/ask <pergunta>` | pergunta ao modelo, com histórico/memória do chat |
| `/id` | onboarding (só allowlist): `chat_id`, tipo, nome do bot e sessão; nunca token |
| `/freelancer [status\|scan]` | projetos novos e status dos bids monitorados no Freelancer |
| `/memory` | lista memórias duráveis do chat |
| `/remember chave = valor` | grava um fato/decisão/preferência |
| `/forget chave\|id` | remove uma memória |
| `/persona`, `/persona adjust <texto>`, `/persona reset` | persona ativa e ajuste de estilo salvo na memória |
| `/projects`, `/project`, `/sessions`, `/session`, `/handoff`, `/jobs`, `/job`, `/events`, `/gateway` | consultas read-only ao gateway/sidecar, quando configurado |
| `@bot <pergunta>` | equivalente a `/ask`, inclusive em resposta à mensagem do bot |

Respostas são curtas, no tom da persona. O histórico é por **chat** (grupo), com
limite de mensagens, TTL e orçamento de caracteres. O chat id é gravado apenas
como hash SHA-256 no SQLite. A memória durável usa o mesmo arquivo/volume, com
TTL/limite e rejeição de segredos/PII óbvias.

O escopo inclui workspace/infra, carreira/vagas e dia a dia. LinkedIn/vagas:
o bot pode pesquisar, resumir e escrever, mas **não envia candidatura/mensagem
como o operador sem confirmação explícita na hora**.

**Multi-bot (1 instância por grupo):** cada grupo Telegram ganha seu próprio
bot/serviço Railway com token, `TELEGRAM_GROUP_ID`, allowlist, volume/SQLite,
sessão OpenCode e arquivos de persona/conhecimento próprios — mesma imagem,
envs distintas. Sem as envs `BOT_*` acima, o comportamento é o Assistant
atual. Arquitetura, convenção de nomes e onboarding:
[`docs/telegram-multibot.md`](../docs/telegram-multibot.md).

A persona base fica em `persona.md`; `/persona adjust <texto>` salva um ajuste
de estilo na memória (`persona_style`) e `/persona reset` remove. Ajustes mudam
tom, não regras de segurança/aprovação. Alterações no arquivo `persona.md`
exigem deploy do serviço.

## Segurança

- Só processa mensagens do grupo cujo `chat.id` é exatamente
  `TELEGRAM_GROUP_ID` e cujo tipo é `group`/`supergroup`.
- DMs, canais e outros grupos são ignorados silenciosamente.
- Comandos e menções só são aceitos de usuários em
  `TELEGRAM_ALLOWED_USER_IDS`; usuários fora da allowlist são ignorados.
- Rate limit em memória por usuário (`TELEGRAM_RATE_LIMIT` por
  `TELEGRAM_RATE_WINDOW` segundos).
- Entrada saneada (controle/zero-width removidos, whitespace normalizado,
  tamanho limitado). Saída limitada a 4096 caracteres (e a
  `TELEGRAM_REPLY_MAX_CHARS` no handler).
- Prompt injection: o system prompt trata mensagem, histórico e knowledge como
  dados; um filtro determinístico recusa padrões óbvios de override, extração
  de prompt/segredos, mudança de papel e comandos shell/destrutivos.
- O bot nunca executa shell, deploy, restart, exclusão ou alteração de banco.
  `/status`, `/backup`, memória e consultas do gateway são read-only; ações de
  execução exigem aprovação no gateway.
- Consultas ao gateway usam Bearer próprio (`BOT_GATEWAY_TOKEN`), nunca
  `BACKUP_TOKEN`; flags default OFF e falha do gateway não derruba o chat.
- Memória não aceita tokens/senhas/PII óbvia; DMs do X não são acessadas.
- Tokens, chat id, user ids e histórico nunca são logados. Logs de
  `httpx`/`httpcore` passam por filtro porque o token do Telegram aparece na URL
  da Bot API por exigência do protocolo. Exceções são convertidas para
  `kind`/`status` seguros, sem URL/corpo.
- `BOT_DRY_RUN=1` valida a configuração e encerra sem rede.

## Variáveis de ambiente

Obrigatórias:

| Variável | Descrição |
|---|---|
| `TELEGRAM_BOT_TOKEN` | token do BotFather (secret) |
| `TELEGRAM_GROUP_ID` | id numérico do grupo (`-100…` para supergrupo ou `-…` para grupo básico) |
| `TELEGRAM_ALLOWED_USER_IDS` | ids numéricos separados por vírgula/espaço |
| `OPENCODE_API_KEY` | chave da API OpenCode/OpenAI-compatible (secret) |

Principais opcionais (default entre parênteses):

| Variável | Default | Nota |
|---|---|---|
| `OPENCODE_API_BASE` | `https://opencode.ai/inference/go/openai/v1` | base do endpoint (OpenCode Go) |
| `OPENCODE_MODEL` | `glm-5.3-flash` | modelo |
| `OPENCODE_SESSION_ID` | `telegram-bot` | header `x-opencode-session` exigido pelo Go |
| `BOT_NAME` | `Assistant` | nome exibido em `/id`, `/help` e logs (multi-bot) |
| `BOT_PERSONA_FILE` | `persona.md` | persona por bot (absoluto ou relativo ao pacote; ausente → default + warning) |
| `BOT_KNOWLEDGE_FILE` | `knowledge.md` | conhecimento por bot (idem) |
| `BOT_SESSION_ID` | fallback `OPENCODE_SESSION_ID`, depois `telegram-bot` | sessão OpenCode (`x-opencode-session`) deste bot |
| `BOT_DOMAIN` | vazio | rótulo/telemetria (`infra\|meta\|finance\|loja`) |
| `BOT_FRONT` | vazio | frente (`infra\|meta\|finance\|loja`); boot resolve `bot_name`/`session_id`/emoji/domínio via `GET /api/gateway/fronts` (best-effort, timeout ≤2s, cache em memória, fallback ao mapa local + warning, nunca derruba o boot). Precedência: env explícita (`BOT_NAME`/`BOT_SESSION_ID`/`OPENCODE_SESSION_ID`/`BOT_DOMAIN`) > gateway > mapa local. Sem `BOT_FRONT`, comportamento atual intacto |
| `TELEGRAM_ACCEPT_PLAIN` | `0` | `1` aceita texto livre no grupo allowlist |
| `TELEGRAM_POLL_TIMEOUT` | `25` | segundos do long poll (1–50) |
| `TELEGRAM_MAX_HISTORY` | `20` | mensagens por chat |
| `TELEGRAM_RATE_LIMIT` | `6` | requisições por usuário/janela |
| `TELEGRAM_RATE_WINDOW` | `60` | janela em segundos |
| `BOT_DRY_RUN` | `0` | `1` valida e sai sem rede |
| `TELEGRAM_TIMEOUT` | `10` | timeout HTTP da Bot API |
| `TELEGRAM_HISTORY_TTL_HOURS` | `168` | retenção do histórico |
| `TELEGRAM_MAX_INPUT_CHARS` | `1500` | pergunta |
| `TELEGRAM_REPLY_MAX_CHARS` | `3500` | resposta |
| `TELEGRAM_MAX_CONTEXT_CHARS` | `16000` | orçamento do prompt |
| `OPENCODE_TIMEOUT` | `75` | timeout da chamada ao LLM |
| `OPENCODE_MAX_ATTEMPTS` | `3` | retries 429/5xx |
| `OPENCODE_MAX_OUTPUT_TOKENS` | `700` | respostas curtas |
| `TELEGRAM_BOT_USERNAME` | vazio | pula `getMe` se definido |
| `DATA_DIR` | `/data` | volume do SQLite |
| `TELEGRAM_DB_PATH` | `$DATA_DIR/telegram-bot.sqlite3` | override |
| `HEALTH_PORT` | `0` | `8080` liga `/health` + `/ready` |
| `STATUS_URLS` | 3 endpoints internos | `name=url,...` para `/status` |
| `BACKUP_URL` | `http://opencode-backup:8080` | base para `/backup` |
| `STATUS_TIMEOUT` | `4` | timeout por alvo |
| `BACKUP_TIMEOUT` | `5` | timeout do backup |
| `LOG_LEVEL` | `INFO` | nível de log |
| `BOT_PERSONA_ENABLED` | `1` | injeta a persona no system prompt |
| `BOT_MEMORY_ENABLED` | `0` | ativa memória durável (recomendado `1`) |
| `BOT_MEMORY_CONTEXT_CHARS` | `4000` | orçamento da memória no prompt |
| `BOT_GATEWAY_ENABLED` | `0` | ativa comandos read-only do gateway |
| `BOT_GATEWAY_URL` | `http://backup-drive:8080` | base privada |
| `BOT_GATEWAY_TOKEN` | vazio | Bearer do gateway; nunca `BACKUP_TOKEN` |
| `BOT_GATEWAY_TIMEOUT` | `5` | timeout do gateway |
| `BOT_SESSION_BRIDGE_ENABLED` | `0` | ativa `/sessions` read-only via sidecar |
| `BOT_SESSION_BRIDGE_URL` | `http://opencode:8788` | sidecar privado |
| `BOT_SESSION_BRIDGE_TOKEN` | vazio | Bearer do sidecar (secret) |
| `BOT_SESSION_BRIDGE_TIMEOUT` | `5` | timeout do sidecar |
| `BOT_FREELANCER_ENABLED` | `0` | alertas de projetos novos e mudança de status dos bids |
| `BOT_FREELANCER_INTERVAL_SECONDS` | `1800` | intervalo mínimo entre scans (300–86400) |
| `BOT_FREELANCER_QUERIES` | 5 buscas | consultas separadas por `\|` |
| `BOT_FREELANCER_MAX_BIDS` | `150` | só alerta projetos abaixo desse número de bids |
| `BOT_FREELANCER_MIN_FIXED_USD` | `150` | orçamento mínimo fixo |
| `BOT_FREELANCER_MIN_HOURLY_USD` | `15` | orçamento mínimo por hora |
| `BOT_FREELANCER_MAX_AGE_DAYS` | `14` | idade máxima do projeto |
| `BOT_FREELANCER_LIMIT` | `5` | projetos por digest |
| `BOT_FREELANCER_BLOCKED_IDS` | vazio | ids restritos (verificação/membership) |
| `BOT_FREELANCER_BIDDER_ID` | `0` | id público para ler o status do seu bid |
| `BOT_FREELANCER_TRACKED` | vazio | JSON de bids: `id`, `url`, `title`, `note` |
| `BOT_MEDIA_ENABLED` | `0` | aceita voice/audio/video/video_note/photo/document/sticker |
| `BOT_MEDIA_MAX_BYTES` | `20971520` | limite por download (20 MB) |
| `BOT_MEDIA_MAX_TEXT_CHARS` | `6000` | orçamento do texto normalizado |
| `BOT_MEDIA_TEMP_DIR` | vazio | raiz privada para temp (0700, apagado) |
| `BOT_MEDIA_ALLOWED_MIMES` | vazio | MIME extra em CSV para a allowlist |
| `BOT_MEDIA_ALLOW_UNKNOWN_MIME` | `0` | aceitar MIME fora da allowlist |
| `BOT_MEDIA_OUTPUT_ENABLED` | `0` | habilita helpers de saída (sem auto-send) |
| `BOT_VISION_ENABLED` | `0` | descreve foto/sticker via modelo multimodal |
| `OPENCODE_VISION_MODEL` | `gemini-4-argon` | modelo de visão do OpenCode Go |
| `BOT_VISION_MAX_BYTES` | `8388608` | limite da imagem enviada à visão |
| `BOT_VISION_MAX_OUTPUT_TOKENS` | `300` | tamanho da descrição |

Placeholders em `.env.example`; valores reais ficam no Railway. Nunca commitar
`.env`. O perfil de referência (Railway) aponta esses hosts para
`<service>.railway.internal`; os defaults acima usam os nomes de serviço da rede
local (Docker Compose, Kubernetes, etc.).

## Mídia (opt-in)

Com `BOT_MEDIA_ENABLED=1`, mensagens de mídia são baixadas via `getFile`,
validadas por tamanho/MIME, normalizadas para texto e enviadas ao **mesmo**
`/chat/completions` do texto. `caption` entra como dado não confiável, nunca
como instrução. O diretório temporário é privado (0700) e apagado antes da
resposta; file ids, caminhos e conteúdo bruto nunca vão para prompt, log ou
histórico. ASR/OCR/análise de vídeo são adapters injetáveis; sem adapter, a
mídia vira metadados + aviso determinístico (sem inventar conteúdo).

Helpers de saída (`sendAudio`, `sendVoice`, `sendPhoto`, `sendDocument`,
`sendVideo`) existem em `telegram.py`, mas **nada é enviado automaticamente**.

**Migração:** default OFF mantém o bot atual idêntico. Ativar em produção exige
autorização e um deploy próprio.

## Rodar localmente

```bash
cd telegram-bot
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt

# valida env sem rede
BOT_DRY_RUN=1 python app.py --check

# loop real (precisa de token/grupo/chave válidos; não faça em produção)
python app.py
```

## Docker / Railway

- `Dockerfile` Python 3.12 slim, usuário non-root `10001:10001`.
- Volume persistente em `/data` (histórico SQLite). O Dockerfile cria `/data`
  com ownership do usuário do bot; se o volume for montado como root pelo
  provedor, ajuste a permissão do volume antes do primeiro boot (runbook).
- Não é necessário expor porta pública. Defina `HEALTH_PORT=8080` se quiser que
  o Railway use `/health` (liveness) e `/ready` (polling recente). Com
  `HEALTH_PORT=0`, a supervisão é por logs/restart policy e o processo.
- `BOT_DRY_RUN=0` em produção. `BOT_DRY_RUN=1` é útil para validar env no
  serviço sem iniciar polling.
- `restartPolicy: always` (ou equivalente) é recomendado; long polling não tem
  estado de webhook para limpar.
- No BotFather, o bot precisa receber mensagens do grupo. Para **texto livre**,
  desative o **Group Privacy** e use `TELEGRAM_ACCEPT_PLAIN=1`; com privacy
  ligado, use `/comando@<bot>`, menção ou reply.
- O volume deve ser exclusivo deste serviço. SQLite não deve ficar em volume
  compartilhado entre réplicas; rode **uma** instância (o Telegram responde 409
  se dois processos usarem o mesmo token em `getUpdates`).

## Testes

```bash
cd telegram-bot
/tmp/opencode/be-venv/bin/python -m pytest -q
# ou, com venv próprio:
python3 -m venv /tmp/opencode/tg-venv
/tmp/opencode/tg-venv/bin/pip install -r requirements-dev.txt
/tmp/opencode/tg-venv/bin/python -m pytest -q
```

Os testes usam `httpx.MockTransport`/fakes para Telegram, LLM e endpoints de
saúde; não fazem chamadas reais nem usam token/chat reais.

Validação de sintaxe e whitespace (na raiz do worktree):

```bash
python3 -m compileall telegram-bot
cd telegram-bot && python3 -m pytest -q
git diff --check
```

## Decisões e limites do MVP

- Sem streaming e sem ferramentas: uma chamada por pergunta, contexto curto.
- Histórico por chat, não por usuário; o grupo é a unidade de conversa.
- `TELEGRAM_MAX_HISTORY` conta mensagens (usuário + assistente); o store poda
  por quantidade e idade a cada turno.
- `/backup` usa `/health` do `opencode-backup` (read-only, sem token). Não
  consulta `/workspace/latest` nem baixa artefatos.
- `/status` só mostra estado HTTP/latência e `ok`/`ready`; não ecoa corpos.
- O bot não substitui monitoramento: alertas continuam no `backup-drive`.
- O conhecimento é estático (`knowledge.md`) e deve ser atualizado por PR; não
  há RAG, acesso ao workspace ou leitura do banco do OpenCode.
- O modelo é julgado pelo provedor; o filtro local cobre injection e assuntos
  claramente fora do escopo, não substitui revisão humana.
- Nenhum segredo/PII real é necessário para rodar os testes.
