# Handoff — generic template

> Read this file first. It describes the replicable setup, how the pieces fit
> together, and the rules for continuing work safely. This template stays
> generic: deployment-specific state (hosts, ids, accounts, live flags) lives
> in a private orchestrator workspace, never in this repository.

## 1. Mission

Provide a replicable recipe for a persistent remote OpenCode instance:

- OpenCode server with persistent state and a boot/restore script;
- a mobile panel for login and one-time pairing;
- a cloud browser with a private CDP proxy;
- state-only backups (snapshots off the server, archive to object storage);
- a thin bridge API (`bridge/`: notify/outbox, bot session prompt/wait,
  sales summary over Postgres) with Telegram polling as separate
  `python -m app.poller` processes, one per bot token — the API never
  starts the poller, and bot cutover is one token at a time;
- optional legacy modules for migration (see the README's legacy profile).

This repository is the recipe. Real values and instance state live in the
deployment's secret store/private workspace, never in version control.

## 2. Services

| Service | Build context | Role |
|---|---|---|
| `opencode` | `opencode/` | OpenCode server, MCPs, backup/link helpers, optional session sidecar |
| `opencode-backup` | `backup/` | Snapshots, link registry, artifacts, workspace state |
| `opencode-panel` | `panel/` | Login, pairing link/QR, status, browser card |
| `browser` | `browser/` | Headed Chromium, web UI, private CDP proxy |
| `bridge` | `bridge/` | Thin API over Postgres (notify/outbox, bots, sales); poller is separate `python -m app.poller` processes, one per token |
| `postgres` | managed/managed image | Bridge database (bots, sessions, offsets, sales, outbox) |
| `backup-drive` | `backup-drive/` | Optional legacy archive service (FastAPI + Celery + rclone) |
| `telegram-bot` | `telegram-bot/` | Optional legacy chat bridge (long polling, read-only by default) |
| `backup-redis` | Redis image | Optional legacy Celery broker |

The default profile is 6 services (`opencode`, `bridge`, Postgres,
`opencode-backup`, `opencode-panel`, `browser`). The `backup-drive`,
`backup-redis`, `telegram-bot`, `gateway` and `session-bridge` modules are
kept for migration/reference only; a new install does not need Celery or
Redis.

Services discover each other through env-configured URLs on a private
network. Public exposure is limited to the panel, the browser web UI, and
the helper/OpenCode endpoint where needed for pairing. See
`docs/architecture.md` for the portability contract and
`docs/deploy.md` for a reference deployment profile.

## 3. Design pointers

- Current design: `docs/architecture.md`.
- Deployment/replication: `docs/deploy.md`.
- Secrets and sanitization rules: `docs/security.md`.
- Gateway contract: `docs/gateway.md`, `docs/gateway-api-celery.md`.
- Session sidecar: `docs/session-bridge.md`.
- Agent rules: `AGENTS.md`.

## 4. Repository layout

```
opencode/       Dockerfile, boot script, default config
panel/          FastAPI app, requirements, Dockerfile
browser/        Dockerfile, CDP proxy template, service definitions
backup/         Node server, package manifest, Dockerfile
backup-drive/   FastAPI + Celery + rclone; tests
bridge/         Thin FastAPI/Postgres API + Telegram poller (app.poller); tests
telegram-bot/   Chat bot service; tests
gateway/        Bridge-neutral Python library (see docs/gateway.md)
session-bridge/ Read-only Node sidecar (see docs/session-bridge.md)
scripts/        Backup/restore/workspace/watchdog/link helpers
docs/           Architecture, deploy, security, cost, gateway, session-bridge
.env.example    Placeholder variable names (NOT secrets)
HANDOFF.md      This generic template
```

## 5. Secrets — names only, never values

Variable/secret **names** used by the recipe (values are injected by the
host secret store — your hosting platform's service variables / secret
manager; see `.env.example`):

Default profile (6 services — bridge/Postgres/poller first):

- `DATABASE_URL` (managed Postgres DSN)
- `INTERNAL_TOKEN`
- `SALES_API_TOKEN`, `PANEL_SALES_TOKEN`
- `ADMIN_TOKEN`
- `OPENCODE_PASSWORD` (or `OPENCODE_TOKEN`)
- Poller: `BOT_SLUG`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_GROUP_ID`,
  `TELEGRAM_ALLOWED_USER_IDS`
- `PANEL_CPF`, `PANEL_PASSWORD`, `PANEL_SECRET`
- `BACKUP_TOKEN`
- `CDP_TOKEN` (sent as the `X-CDP-Token` header; the panel also accepts
  `BROWSER_CDP_TOKEN`)
- `BROWSER_PASSWORD`

Legacy profile (optional, migration only):

- `RAILWAY_API_TOKEN`
- `API_TOKEN`
- `REDIS_URL`
- `RCLONE_CONFIG_DRIVE_TOKEN`, `RCLONE_CONFIG_DRIVE_CLIENT_SECRET`
- The OpenCode OAuth token, the `gh` CLI token, and SSH keys

Use `.env.example` with placeholders. Do not copy a configured instance's
secret-bearing files (for example `rclone.conf`, PEM/key files, or
instance handoff files with personal data) into this repo.

## 6. Validation

Run the canonical validation block in `README.md` (§ Validation) from a
clean clone before committing — it is the single source of truth
(`compileall` over the Python dirs, per-service venvs for the `panel` and
`bridge` test suites, a `node --check` loop over every JS file, a secret
scan, `git diff --check`). Legacy suites run only when the legacy profile
is used. Review the staged diff as well.

## 7. Operating rules

- **Never commit secrets** — no tokens, passwords, keys, PEM files, or
  `.env` files with real values.
- **Never touch server state directories** when working in this repo: the
  running server's data/config directories on its deployment volume are
  live state. Do not move, delete, or edit them from a repo checkout.
- Do not restart, redeploy, or change production without authorization.
- Do not print secrets in logs, HTML, or chat output.
- Keep subagent handoffs generic: no instance hosts, ids, or accounts.
  Instance ids/state belong only in a private orchestrator workspace, never
  in this repository.
- Replace instance-specific values with placeholders
  (for example `<workspace-root>`, `<service>.railway.internal`,
  `<deployment-id>`) in all generic committed docs.

## 8. Next steps for an adopter

1. Copy `.env.example` to `.env` locally and fill in your own values.
2. Follow `docs/deploy.md` to create the services and volumes.
3. Run the canonical validation block in `README.md` (§ Validation).
4. Record your own instance's status in your own private tracking system —
   never secret values and never this repository.
