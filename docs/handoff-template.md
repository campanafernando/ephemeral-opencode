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
  starts the poller, and bot cutover is one token at a time.

Legacy and operator-specific modules from the maintainer's private
deployment are not part of this repository; they live in the operator's
private workspace.

This repository is the recipe. Real values and instance state live in the
deployment's secret store/private workspace, never in version control.

## 2. Services

| Service | Build context | Role |
|---|---|---|
| `opencode` | `opencode/` | OpenCode server, MCPs, backup/link helpers |
| `opencode-backup` | `backup/` | Snapshots, link registry, artifacts, workspace state |
| `opencode-panel` | `panel/` | Login, pairing link/QR, status, browser card |
| `browser` | `browser/` | Headed Chromium, web UI, private CDP proxy |
| `bridge` | `bridge/` | Thin API over Postgres (notify/outbox, bots, sales); poller is separate `python -m app.poller` processes, one per token |
| `postgres` | host-managed Postgres | Bridge database (bots, sessions, offsets, sales, outbox) |

The profile is 6 services (`opencode`, `bridge`, Postgres,
`opencode-backup`, `opencode-panel`, `browser`); a new install does not
need Celery or Redis.

Services discover each other through env-configured URLs on a private
network. Public exposure is limited to the panel, the browser web UI, and
the helper/OpenCode endpoint where needed for pairing. See
`docs/architecture.md` for the portability contract and
`docs/deploy.md` for a reference deployment profile.

## 3. Design pointers

- Current design: `docs/architecture.md`.
- Deployment/replication: `docs/deploy.md`.
- Secrets and sanitization rules: `docs/security.md`.
- Agent rules: `AGENTS.md`.

## 4. Repository layout

```
opencode/       Dockerfile, boot script, default config
panel/          FastAPI app, requirements, Dockerfile
browser/        Dockerfile, CDP proxy template, service definitions
backup/         Node server, package manifest, Dockerfile
bridge/         Thin FastAPI/Postgres API + Telegram poller (app.poller); tests
scripts/        Backup/restore/workspace/watchdog/link helpers
docs/           Architecture, deploy, security, cost, validation
.env.example    Placeholder variable names (NOT secrets); root + per service
docs/handoff-template.md  This generic template
```

## 5. Secrets — names only, never values

Variable/secret **names** used by the recipe (values are injected by the
host secret store — your hosting platform's service variables / secret
manager; see the root and per-service `.env.example` files):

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

Reference-profile extras (only when using the Railway reference profile):

- `RAILWAY_API_TOKEN`
- The OpenCode OAuth token, the `gh` CLI token, and SSH keys

Use the root and per-service `.env.example` files with placeholders. Do not
copy a configured instance's secret-bearing files (for example
`rclone.conf`, PEM/key files, or instance handoff files with personal data)
into this repo.

## 6. Validation

Run the canonical validation block in `README.md` (§ Validation) from a
clean clone before committing — it is the single source of truth
(`compileall` over the Python dirs, per-service venvs for the `panel` and
`bridge` test suites, a `node --check` loop over every JS file, a secret
scan, `git diff --check`). Review the staged diff as well.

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

1. Copy the root `.env.example` and the relevant service examples to
   `.env` locally and fill in your own values.
2. Follow `docs/deploy.md` to create the services and volumes.
3. Run the canonical validation block in `README.md` (§ Validation).
4. Record your own instance's status in your own private tracking system —
   never secret values and never this repository.
