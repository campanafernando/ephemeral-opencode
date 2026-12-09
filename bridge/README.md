# Bridge — thin API + Telegram poller

Minimal FastAPI + Postgres + OpenCode proxy. See `docs/deploy.md` and the
routes below for the full contract.

Routes: `/health`, `/ready`, `/v1/notify`, `/v1/bots`, `/v1/bots/{slug}`,
`/v1/bots/{slug}/session/resolve`, `/v1/bots/{slug}/prompt`,
`/v1/bots/{slug}/prompt/wait`, `/v1/bots/{slug}/messages`,
`/v1/admin/status`, `/api/sales/summary`, `/api/sales/webhook/{platform}`,
`/v1/sales/events`. No Celery, no Redis.

Sales ingestion: `POST /api/sales/webhook/{platform}` is the public checkout
webhook (per-platform `X-Sales-Secret` header or HMAC-SHA256 hex in
`X-Sales-Signature` over the raw body, optional `sha256=` prefix; gated by
`SALES_WEBHOOK_ENABLED`, off by default, and per-platform
`<PLATFORM>_WEBHOOK_SECRET` env names — see `.env.example`).
`POST /v1/sales/events` is the internal Bearer-only twin for trusted
callers that already hold a normalized sale (`platform`, `event_id`,
`product`, `amount_cents`, `currency`, `status`, `utm`). Both write to
`sales_event` on primary key `(platform, event_id)`: first delivery
inserts, exact replays are `duplicate`, and a refund flips the existing
row's status in place (`updated`). Inserted/updated sales enqueue a
notify/outbox alert. Buyer fields are never stored. Full contract,
gates and rollout: [`docs/bridge-wrapper.md`](../docs/bridge-wrapper.md).

Telegram poller (separate process, one token per `BOT_SLUG`):

```bash
python -m app.poller
```

The API never starts the poller. Poller config names are in `.env.example`
(this directory, mirrored in the root `.env.example` bridge section); the
poller also requires a seeded `front`/`bot` row for its `BOT_SLUG` (see the
root README quick start). Offsets live in `bot_poll_offsets` and history in
`bot_messages`.

From this directory:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests -q
```

Config by env only; names in `.env.example`. Deploy the API as its own
service; each poller is a separate process/service and is never started by
the API image. Deployment-specific state lives outside this repository.
