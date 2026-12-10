# Deployment profiles

The service contracts are stable; the profile is how you run them. This page
separates the **generic recipe** (what this repo ships) from the maintainer's
**reference deployment** (one way to run it). Neither profile includes operator
data in this repository.

## Default recipe

- 6 logical services: `opencode`, `bridge` + managed Postgres,
  `opencode-backup`, optional `opencode-panel`, `browser`.
- One `python -m app.poller` process per Telegram token at cutover
  (`+1` process per bot; not counted in the 6).
- Browser is Selkies L0; run it always-on or on demand, per your budget.
- Panel is optional: use it for login/link/QR/status, or use the bridge mobile
  surface when enabled.
- No Celery/Redis; backups are scheduled externally (host cron or OpenCode
  automations).

## Reference deployment

The maintainer's instance is a **profile**, not a fork:

| Choice | Default recipe | Reference profile |
|---|---|---|
| Panel | optional standalone service | removed after mobile-bridge parity; `panel/` stays as rollback |
| Browser | always-on or on-demand | **on-demand** `stop`/`start`; service, `/config` volume, and Selkies domain stay |
| `opencode` | default profile | **lean P1** (`OPENCODE_LEAN_PROFILE=1`): platform MCP removed, browse resident, authenticated `curl` watchdog, hourly DB backup, 3 local backups |
| Backups | external scheduler | hourly DB + workspace; wake/retry/backoff; off-host archive by the operator |
| Legacy bots | none needed | old standalone bots are stopped/removed; the bridge pollers own the tokens |
| Content/accounts | none | operator-specific modules, site content, and credentials live in the private workspace, never here |

The reference profile uses the same ports, volumes, env names, and service
boundaries. A profile change that alters a contract is a code change, not a
deployment choice.

## Choosing a profile

- **Smallest / cheapest:** keep the panel optional and stop the browser when
  idle; use the lean `opencode` profile if you accept its trade-offs.
- **Most compatible:** keep the panel and browser always-on while evaluating;
  move to on-demand/optional after parity and measured duty.
- **Hosted/multi-tenant:** keep one deployment per operator; do not share the
  OpenCode volume, browser profile, or Postgres between unrelated operators.

See [architecture.md](architecture.md), [deploy.md](deploy.md),
[opencode/README.md](../opencode/README.md), and
[cost.md](cost.md).
