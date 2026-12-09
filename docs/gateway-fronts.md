# Gateway fronts (multi-bot, multi-domínio)

> **Legacy/optional — not part of the default 6-service profile; see [docs/architecture.md §Services](architecture.md#services). The bridge owns the new bot/session contract; Celery/Redis/backup-drive are migration-only.**
>
> In the default profile the front/bot registry lives in bridge Postgres (`front`/`bot` tables, seeded at deploy) and pollers resolve identity from there; `GET /api/gateway/fronts` on `backup-drive` is the legacy endpoint described below.

Complementa `docs/adr-gateway-winner.md`: o gateway de produção é o **plano B**
(`backup-drive/gateway_api.py` + store/Redis + Celery). Frente (`front`) é o
agrupamento de domínio que liga **evento → bot → grupo Telegram → sessão OpenCode**.

## Registro

`backup-drive/gateway_fronts.py` é a fonte única. Defaults em código; override
opcional e validado por `GATEWAY_FRONTS_JSON` (inválido → warning + defaults).

| slug | símbolo | bot | sessão | eventos |
|---|---|---|---|---|
| `infra` | 📡 | Assistant | `assistant-infra` | `backup.*`, `gateway.*`, `approval.*` |
| `meta` | 🎯 | Meta Assistant | `assistant-meta` | `ad.*` |
| `finance` | 💰 | Finance Assistant | `assistant-finance` | `sale.*` |
| `loja` | 🛍️ | Store Assistant | `assistant-store` | `product.*` |

`GET /api/gateway/fronts` (read-only, Bearer, 503 com `GATEWAY_ENABLED=0`)
retorna o registro **sem token**.

## Roteamento de eventos

```
checkout → POST /api/sales/webhook/{platform}
  → ledger SQLite (dedupe platform:event_id)
  → gateway_store.append_event("sale.approved"|"sale.refunded")
  → front_for_event() → finance
  → notifications provider (TELEGRAM_FINANCE_*) → grupo Caixa
```

- Falha de Redis/Telegram é **best-effort**: o webhook continua 200 e o ledger grava.
- `SALES_WEBHOOK_ENABLED=0` (default) → `200 {"status":"not_configured"}`.
- O store do plano B ainda não aceita `dedupe_key`; a idempotência de receita é do
  ledger SQLite. Evolução: `HSET NX` + TTL no store Redis.

## Destino por frente

`TELEGRAM_<FRONT>_BOT_TOKEN` e `TELEGRAM_<FRONT>_CHAT_ID`; fallback global
`TELEGRAM_BOT_TOKEN`/`TELEGRAM_CHAT_ID`. Nunca expor token em HTTP/log.

## Bot

`BOT_FRONT=<slug>` resolve nome/sessão em `GET /api/gateway/fronts`
(timeout 2s, cache, fallback local). Precedência:
env explícita > gateway > mapa local > default histórico.

## Nova frente

1. Entrada no registro (código ou `GATEWAY_FRONTS_JSON`).
2. Clonar o serviço `telegram-bot` no Railway com token/grupo/volume próprios.
3. `BOT_FRONT=<slug>` + allowlist + persona/conhecimento.
4. Validar com `/id` e um evento de teste.

Nenhum serviço de backend novo; a malha FastAPI/Celery/Redis é a existente.
