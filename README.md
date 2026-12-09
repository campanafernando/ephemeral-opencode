# ephemeral-opencode

![ephemeral-opencode in a terminal: copy the env template, services come online on persistent volumes over private networking, then open the panel and pair your phone](docs/assets/ephemeral-terminal.svg)

A thin, host-portable recipe for a persistent remote OpenCode instance:
OpenCode with its state on one volume, a mobile panel for login and pairing,
a cloud browser, state-only backups archived off-host, a thin bridge API
over Postgres, and Telegram polling as separate processes. Change the host
and only the deployment profile changes; the service contracts stay the
same (Portability contract in [docs/architecture.md](docs/architecture.md)).

This repository is the generic recipe. Deployment-specific state (hosts,
deployment ids, accounts, live flags, personal data) belongs in a private
orchestrator workspace, never here.

Language note: this README (the recipe and quick start) is in English. Some
linked operational docs and service READMEs are in Portuguese; where a
translation lags the code, the code and the env names in `.env.example` /
`bridge/.env.example` are canonical.

## Default shape — 6 services

| Service | Build context | Role | Persistent volume |
|---|---|---|---|
| `opencode` | `opencode/` | OpenCode server + MCPs + backup/link helpers | `opencode-data` → `/root` |
| `bridge` | `bridge/` | Thin FastAPI over Postgres: notify/outbox, bot registry, session prompt/wait, sales summary; the Telegram poller is a separate process | — (external Postgres) |
| `postgres` | host-managed Postgres | Single durable store for the bridge (bots, sessions, messages, offsets, sales) | host-managed |
| `opencode-backup` | `backup/` | Snapshots, link registry, artifacts, workspace state | `opencode-backup-volume` → `/data` |
| `opencode-panel` | `panel/` | Login, pairing link/QR, status, browser card; sleepable | — |
| `browser` | `browser/` | Headed Chromium, Selkies web UI, private CDP proxy; sleepable | `browser-volume` → `/config` |

The bridge API never starts a Telegram poller. At bot cutover, start one
`python -m app.poller` process per token (`BOT_SLUG`, offset in
`bot_poll_offsets`), never two pollers for the same token.

## Requirements

- A Docker-compatible host that builds the listed contexts and runs
  long-lived processes (OpenCode server and watchdog loop, bridge API,
  optional poller processes).
- Persistent volumes that survive redeploys, mounted at the paths above.
- A managed Postgres reachable from the bridge, with the schema in
  `bridge/schema.sql` applied and a minimal seeded `front`/`bot` row (see
  Quick start; an empty database passes `/ready` but serves no bots).
- Private networking or service discovery, addressed through env-configured
  URLs (`BACKUP_URL`, `HELPER_URL`, `BROWSER_CDP_URL`, `DATABASE_URL`, ...).
- TLS termination at the edge for the public endpoints (panel, browser web
  UI, and the helper/OpenCode endpoint only where needed for pairing). The
  browser CDP proxy stays on the private network, token required.
- Optional: a Google Drive folder plus rclone credentials for off-host
  archives, a Telegram bot token, and model credentials for the OpenCode
  server.

## Quick start

```sh
git clone <repository-url> ephemeral-opencode
cd ephemeral-opencode
cp .env.example .env       # fill placeholders; .env stays uncommitted
openssl rand -hex 32       # repeat per secret; store values in the host secret store
```

1. Provision a managed Postgres reachable from the bridge and set
   `DATABASE_URL` in the host secret store. Apply the schema (needs `psql`
   and `DATABASE_URL` in the environment):

   ```sh
   DATABASE_URL='<postgres-dsn>' bridge/scripts/apply_schema.sh bridge/schema.sql
   ```

   Then seed the minimal `front` + `bot` rows the bridge serves (replace
   the placeholders; `BOT_SLUG` in the poller envs must match):

   ```sql
   INSERT INTO front(slug, display_name) VALUES ('<bot-slug>', '<display name>')
     ON CONFLICT (slug) DO NOTHING;
   INSERT INTO bot(slug) VALUES ('<bot-slug>')
     ON CONFLICT (slug) DO NOTHING;
   ```

   These steps are manual on purpose: nothing in this repo provisions
   Postgres, applies the schema, or seeds rows for you.
2. Deploy in dependency order: `postgres` → `opencode-backup` (`backup/`) →
   `opencode` (`opencode/`) → `bridge` (`bridge/`) → `opencode-panel`
   (`panel/`) → `browser` (`browser/`).
3. Attach the persistent volumes before first boot and set each service's
   envs from [.env.example](.env.example) (bridge/Postgres/poller names are
   in its bridge section; the panel's sales/CDP names are in its panel
   section). For the default shape the panel must set
   `SALES_API_URL=http://bridge:8080` explicitly.
4. First boot of `opencode` restores the latest snapshot (empty volume:
   starts fresh), removes any tunnel identity artifact, and marks the
   migration done; later boots skip the restore.
5. Verify the bridge against the seeded database (an empty `{"bots": []}`
   means the seed in step 1 did not land; `/ready` alone is not proof):

   ```sh
   curl -H "Authorization: Bearer <INTERNAL_TOKEN>" http://<bridge-host>:8080/v1/bots
   ```
6. Open the panel, log in, and generate a one-time pairing code (QR, about
   5 minutes). The panel also shows the durable address, which pairing codes
   never replace.

There is no compose file and no one-click install: each platform maps the
build contexts, volumes, and envs itself, per [docs/deploy.md](docs/deploy.md).

## Optional legacy profile (migration only)

The simplified 6-service path above is the default. The repository still
contains the previous mesh for migration and reference; it is **not**
required for a new deployment:

| Component | Why it is optional |
|---|---|
| `backup-drive/`, `backup-redis` | Legacy Celery/Redis archive + alert provider; replaced by the thin bridge/outbox and state-only backups |
| `telegram-bot/` | Legacy long-polling bot service; replaced by the bridge + one `python -m app.poller` per token |
| `gateway/`, `session-bridge/` | Legacy gateway planes and read-only sidecar; bridge owns the new bot/session contracts |

A legacy-inclusive profile is documented in [docs/deploy.md](docs/deploy.md)
for migrating an existing deployment. New installs should start with the
6-service shape and skip Celery/Redis.

## Operations

| Action | Purpose |
|---|---|
| Log in to the panel (`PANEL_*`) | Status, durable address, browser card |
| Generate a pairing code (`POST /api/new-link`) | One-time code + QR, about 5 minutes; does not replace the durable address |
| Open the browser web UI | Selkies UI behind TLS; CDP proxy private and token-gated |
| Start a poller (`python -m app.poller`) | One token per process, for a bot cutover; stop the old poller first |
| Trigger a backup | Snapshots/artifacts through `opencode-backup` on its `/data` volume |

## Persistence and security

State lives on the volumes above; everything else is stateless or remote.
`opencode-backup` stores full snapshots, workspace snapshots and artifacts
on its `/data` volume, with retention controlled by `BACKUP_RETENTION` /
`WORKSPACE_RETENTION`. Secrets are never inside a backup: token files,
tunnel identity, `.env` files and keys are excluded.

Never commit secrets. `.env.example` is names/placeholders only; real values
live in the host secret store. See [docs/security.md](docs/security.md).

## Validation

Canonical, reproducible check for the default profile (panel + bridge):

```sh
bash scripts/check.sh
```

`docs/validation.md` is the single source of truth (compileall, per-service
venvs/pytest, per-file `node --check`, gitleaks when available,
`git diff --check`). GitHub CI is intentionally not included; run the script
locally (a separate Railway-hosted CI/CD project is the intended runner).
Legacy modules
(`backup-drive`, `telegram-bot`, `gateway`, `session-bridge`) keep their own
suites when that profile is used — do not add them to the default block.

## More

- [docs/architecture.md](docs/architecture.md) — services, portability
  contract, reference deployment, backups, MCPs.
- [docs/deploy.md](docs/deploy.md) — generic deploy contract and the
  Railway reference profile.
- [docs/security.md](docs/security.md) — secrets, sanitization, permissions.
- [docs/cost.md](docs/cost.md) — sizing and cost caps.
- [HANDOFF.md](HANDOFF.md) — generic handoff template.
- Legacy detail: [docs/gateway.md](docs/gateway.md),
  [docs/session-bridge.md](docs/session-bridge.md),
  [docs/telegram-multibot.md](docs/telegram-multibot.md),
  [backup-drive/README.md](backup-drive/README.md).
