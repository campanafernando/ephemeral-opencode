# Bridge — thin API + Telegram poller

Minimal FastAPI + Postgres + OpenCode proxy. See `docs/deploy.md` and the
routes below for the full contract.

Routes: `/health`, `/ready`, `/v1/notify`, `/v1/bots/{slug}`,
`/v1/bots/{slug}/session/resolve`, `/v1/bots/{slug}/prompt`,
`/v1/bots/{slug}/prompt/wait`, `/v1/bots/{slug}/messages`,
`/v1/admin/status`, `/api/sales/summary`. No Celery, no Redis.

Telegram poller (separate process, one token per `BOT_SLUG`):

```bash
python -m app.poller
```

The API never starts the poller. Poller config names are in `.env.example`;
offsets live in `bot_poll_offsets` and history in `bot_messages`.

```bash
python3 -m venv /tmp/opencode/bridge-venv
/tmp/opencode/bridge-venv/bin/pip install -r requirements-dev.txt
/tmp/opencode/bridge-venv/bin/python -m pytest -q
```

Config by env only; names in `.env.example`. Deployed as a shadow API; the
poller is a separate process and is not started here. Deployment-specific
state lives outside this repository.
