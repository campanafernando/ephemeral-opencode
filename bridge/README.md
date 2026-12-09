# Bridge — thin API + Telegram poller

Minimal FastAPI + Postgres + OpenCode proxy. See `docs/deploy.md` and the
routes below for the full contract.

Routes: `/health`, `/ready`, `/v1/notify`, `/v1/bots`, `/v1/bots/{slug}`,
`/v1/bots/{slug}/session/resolve`, `/v1/bots/{slug}/prompt`,
`/v1/bots/{slug}/prompt/wait`, `/v1/bots/{slug}/messages`,
`/v1/admin/status`, `/api/sales/summary`. No Celery, no Redis.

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
