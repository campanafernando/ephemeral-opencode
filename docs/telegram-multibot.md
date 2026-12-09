# Telegram multi-bot — um bot por grupo

> **Legacy/optional — not part of the default 6-service profile; see [docs/architecture.md §Services](architecture.md#services). The bridge owns the new bot/session contract; Celery/Redis/backup-drive are migration-only.**
>
> **Cutover (supersedes the recipe below):** the default is `bridge/` + poller — the bot registry lives in Postgres (`front`/`bot` tables) and each token runs as a separate `python -m app.poller` process, not one Railway `telegram-bot` service per group. **One token, one poller at a time:** stop the legacy `telegram-bot` instance (or any other poller) before starting the bridge poller for the same token, otherwise Telegram answers `409 Conflict` on `getUpdates`. The sections below describe the legacy `telegram-bot/` recipe only.

O Assistant deixa de ser um bot único e passa a ser uma **receita de instância**:
cada grupo Telegram tem seu próprio bot (token BotFather), seu próprio serviço
Railway (mesma imagem do `telegram-bot/`), seu próprio volume/SQLite, sua
própria sessão OpenCode e seus próprios arquivos de persona/conhecimento.
Apenas as envs mudam entre instâncias.

Sem nenhuma env nova, o comportamento atual permanece idêntico (Assistant, um
grupo, `OPENCODE_SESSION_ID`): compatibilidade total, sem migração forçada.

## Arquitetura: grupo → bot → sessão → persona

```
Grupo Telegram (supergroup)
  └─ Bot (token próprio, 1 serviço Railway always-on, long polling)
       ├─ TELEGRAM_GROUP_ID ......... só este grupo é processado
       ├─ TELEGRAM_ALLOWED_USER_IDS . só estes usuários mandam comandos
       ├─ BOT_SESSION_ID ....... sessão OpenCode da instância
       │                              (header x-opencode-session)
       ├─ BOT_PERSONA_FILE ..... persona.md da instância
       ├─ BOT_KNOWLEDGE_FILE ... knowledge.md da instância
       ├─ BOT_NAME/DOMAIN .. identidade exibida/telemetria
       └─ DATA_DIR=/data (volume próprio)
            └─ telegram-bot.sqlite3 .. histórico/memória/offsets DESTE bot
```

Regras que **não mudam** em nenhuma instância:

- Só mensagens do grupo cujo `chat.id` é exatamente `TELEGRAM_GROUP_ID` e tipo
  `group`/`supergroup` são processadas. DM, canal e grupo errado: ignorados.
- Comandos só de usuários em `TELEGRAM_ALLOWED_USER_IDS` (allowlist por instância).
- Rate limit, sanitização, filtro anti-injection e respostas curtas idênticos.
- `/id` (somente allowlist, somente no grupo certo) responde `chat_id`, tipo do
  chat, nome do bot e session id — **nunca token** — para o onboarding abaixo.
- Persona/conhecimento configurados ausentes (`BOT_*_FILE` apontando para
  arquivo inexistente) caem para os defaults do pacote (`persona.md` /
  `knowledge.md`) com warning em log; o bot não derruba.

Caminhos de `BOT_PERSONA_FILE`/`BOT_KNOWLEDGE_FILE`: absoluto
(ex.: `/data/persona-meta.md`, arquivo no volume da instância) ou relativo ao
pacote `telegram-bot/` (ex.: `bots/meta/persona.md`).

### Envs de identidade (todas opcionais)

| Env | Default | Efeito |
|---|---|---|
| `BOT_NAME` | `Assistant` | nome em `/id`, `/help` e logs de boot |
| `BOT_PERSONA_FILE` | `persona.md` | persona desta instância |
| `BOT_KNOWLEDGE_FILE` | `knowledge.md` | conhecimento desta instância |
| `BOT_SESSION_ID` | fallback `OPENCODE_SESSION_ID`, depois `telegram-bot` | sessão OpenCode (`x-opencode-session`) |
| `BOT_DOMAIN` | vazio | rótulo/telemetria: `infra\|meta\|finance\|loja` |

Personas/conhecimentos prontos no pacote: `bots/meta/`, `bots/finance/`, `bots/loja/`
(`persona.md` + `knowledge.md`). A frente `infra` usa os arquivos da raiz
(`telegram-bot/persona.md` e `knowledge.md`). No onboarding, aponte
`BOT_PERSONA_FILE=bots/<front>/persona.md` e
`BOT_KNOWLEDGE_FILE=bots/<front>/knowledge.md` (ou copie para o volume).
| `BOT_FRONT` | vazio | frente (`infra\|meta\|finance\|loja`); no boot (fora do dry-run) o bot resolve `bot_name`, `session_id`, emoji e domínio via `GET /api/gateway/fronts` do gateway (Bearer existente, timeout ≤2s, cache em memória). Best-effort: gateway fora/sem a frente → mapa local embutido (ADR-fronts) + warning sanitizado, sem bloquear o boot. Precedência por campo: env explícita > gateway > mapa local. Sem `BOT_FRONT`: comportamento atual (Assistant, um grupo) intacto; `/id` mostra `frente: <slug>` quando setada |

## Convenção de nomes/símbolos

Um emoji + nome genérico por domínio (ex.: `Assistant`, `Meta Assistant`). O emoji vai no display name
do Telegram e em `BOT_NAME`; o username do BotFather segue o padrão
`*_bot` (minúsculas, sem emoji).

| Símbolo | `BOT_NAME` | Domínio (`BOT_DOMAIN`) | Sessão sugerida | Escopo |
|---|---|---|---|---|
| 📡 | Assistant | `infra` | `assistant-infra` | workspace, Railway, backup, gateway |
| 🎯 | Meta Assistant | `meta` | `assistant-meta` | operações de mídia definidas pela implantação |
| 💰 | Finance Assistant | `finance` | `assistant-finance` | operações financeiras definidas pela implantação |
| 🛍️ | Store Assistant | `loja` | `assistant-store` | catálogo/produto definido pela implantação |

## Onboarding de um bot novo (Railway)

1. **Criar o grupo** Telegram (supergroup) do domínio e adicionar o operador.
2. **Criar o bot no BotFather**: `/newbot`, anotar token (secret) e username;
   desativar Group Privacy se quiser texto livre (`TELEGRAM_ACCEPT_PLAIN=1`),
   senão só `/comando`, menção `@bot` ou reply ao bot funcionam.
3. **Adicionar o bot ao grupo** (membro comum basta; admin só se precisar ler
   histórico antigo). Enviar qualquer mensagem no grupo.
4. **Descobrir o `chat_id` via `getUpdates`**: com o bot já no grupo, envie
   qualquer mensagem nele e chame a Bot API fora do bot —
   `GET https://api.telegram.org/bot<TOKEN>/getUpdates` — lendo
   `message.chat.id` da resposta (número negativo, `-100…` para supergroup).
   Depois que o serviço subir com esse id, o `/id` no grupo confirma o valor
   (grupo divergente é ignorado em silêncio: se `/id` não responde, o id
   configurado não é o daquele grupo). Não usar DM para descobrir o id —
   DM é ignorada pelo bot por design.
5. **Configurar as envs no Railway** do novo serviço (clone do serviço
   `telegram-bot`): `TELEGRAM_BOT_TOKEN` (do bot novo), `TELEGRAM_GROUP_ID`
   (do passo 4), `TELEGRAM_ALLOWED_USER_IDS`, `OPENCODE_API_KEY`,
   `BOT_NAME`, `BOT_DOMAIN`, `BOT_SESSION_ID` (único por
   bot), `BOT_PERSONA_FILE`/`BOT_KNOWLEDGE_FILE` se forem arquivos
   específicos no volume, e desligar flags que não fazem sentido para o
   domínio (ex.: personal-ops do Assistant) — default OFF preserva o mínimo.
6. **Criar o serviço** clonando o `telegram-bot` (mesma imagem/repo), com
   **volume próprio** montado em `/data` e `restartPolicy: always`.
   `BOT_DRY_RUN=1` na primeira vez valida as envs sem rede; depois `0`.
7. **Colocar persona/conhecimento específicos** no volume (`/data/...`) ou no
   pacote, e apontar `BOT_PERSONA_FILE`/`BOT_KNOWLEDGE_FILE`.
   Conferir o log de boot (`bot identity name=... domain=... session=...`):
   warning de fallback significa caminho errado — corrigir antes de uso real.
8. **Validar no grupo**: `/id` (chat/bot/sessão batem com o esperado), `/help`,
   `/ask <pergunta de smoke do domínio>`. Testar também o negativo: usuário
   fora da allowlist e outro grupo devem ser ignorados.
9. Repetir por bot. Nunca reutilizar token nem volume entre instâncias.

## Custo/operação

- **1 serviço Railway por bot** (always-on, long polling — CPU/RAM mínimos,
  sem porta pública; `HEALTH_PORT` opcional como no Assistant atual).
- **1 volume por bot** em `/data`.
- **1 DB por bot**: o SQLite `telegram-bot.sqlite3` dentro do volume
  (histórico, memória durável, offsets de polling) — sem banco externo.
- Custo marginal por bot = 1 serviço always-on pequeno + 1 volume pequeno +
  chamadas do modelo das suas perguntas (idem ao Assistant hoje).

## Riscos

- **Token por bot**: vazou, compromete só aquele bot/grupo. Rotacionar no
  BotFather + trocar a env do serviço; nunca commitar token (placeholders em
  `telegram-bot/.env.example`).
- **Allowlist por grupo**: `TELEGRAM_ALLOWED_USER_IDS` é por instância;
  reusar a lista do Assistant em todo bot novo é aceitável, mas esquecer de
  revisar significa operador errado (ou ninguém) com comando em grupo novo.
  `/id` fora da allowlist não responde nada.
- **Não compartilhar volume entre bots**: mistura histórico/memória/offsets e
  corrompe SQLite (WAL) sob concorrência. Volume é exclusivo da instância.
- **Mesmo token em dois processos**: Telegram responde `409 Conflict` no
  `getUpdates`; rode exatamente uma instância por token.
- **Sessão OpenCode compartilhada**: reutilizar `BOT_SESSION_ID` entre
  bots mistura contexto entre domínios. Uma sessão por bot.
- **Fallback silencioso de persona/conhecimento**: arquivo configurado
  ausente volta ao default do pacote com warning — bot continua falando, mas
  falando como Assistant. Sempre checar o log de boot no onboarding.
- **`chat_id` via `/id`**: só vai para allowlist dentro do grupo certo, mas
  trate-o como identificador sensível (não logar, não commitar).
