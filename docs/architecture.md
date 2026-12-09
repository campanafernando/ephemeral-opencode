# Architecture

Replicable; no secrets in the repo. This document describes the system by its
**requirements and contracts** (services, ports, volumes, env-configured URLs,
trust boundaries). Concrete host wiring is isolated in the labeled reference
deployment profile section so the same architecture can be hosted on other
Docker-compatible platforms without changing service contracts.

## Services

| Service | Build context / image | Role | Persistent volume | Exposed port(s) |
|---|---|---|---|---|
| `opencode` | `opencode/` (`node:22-slim`, `@opencode-ai/cli`; optional host-CLI for the reference profile MCP) | OpenCode server + MCPs + backup/link-helper; session-bridge sidecar (`:8788`) in the same service | `opencode-data` → `/root` | `8787` link-helper (private HTTP); OpenCode server (internal); `8788` session-bridge (private HTTP) |
| `opencode-backup` | `backup/` (`node:22-slim`, `node:sqlite`) | snapshots + link registry + artifacts + workspace state | `opencode-backup-volume` → `/data` | `8080` (private HTTP) |
| `opencode-panel` | `panel/` (`python:3.12-slim`, FastAPI/Uvicorn) | login/link/QR/status/browser card | — | `8080` (public HTTP) |
| `browser` | `browser/` (`lscr.io/linuxserver/chromium`, Selkies, nginx) | headed Chromium + web UI + private CDP proxy | `browser-volume` → `/config` | `9223` CDP proxy (private HTTP); Selkies web UI (public HTTP) |
| `bridge` | `bridge/` (`python:3.12-slim`, FastAPI/Uvicorn) | thin API: notify/outbox, bot registry + session prompt/wait/messages, admin status, sales summary; Telegram poller is a separate `python -m app.poller` process per token (API never starts it) | — (external Postgres) | `8080` (private HTTP) |
| `backup-drive` | `backup-drive/` (`python:3.12-slim`, FastAPI, Celery, rclone) | state-only archive → Google Drive + alert provider (legacy, transition) | — | `8080` (private HTTP) |
| `telegram-bot` | `telegram-bot/` (`python:3.12-slim`, httpx) | Assistant: long polling, Q&A, read-only commands (legacy, transition) | `telegram-bot-volume` → `/data` | `8080` health (private/internal) |
| `backup-redis` | Redis image | Celery broker (`backup` queue) + result backend (legacy, transition) | host-managed Redis data (optional, deployment choice) | `6379` (private TCP) |

The default profile is 6 services: `opencode`, `bridge`, Postgres,
`opencode-backup` (always-on) + `opencode-panel`, `browser` (sleepable).
`backup-drive`, `backup-redis`, `telegram-bot`, `gateway` and
`session-bridge` are optional migration/reference modules; a new install
does not need Celery or Redis.

The old `gregarious-motivation` service was removed (see history).

## Network and trust boundaries

Services discover each other through **env-configured URLs** (not hardcoded hostnames). The required connectivity is:

- `opencode` → `opencode-backup` via `BACKUP_URL` (snapshots, workspace state, link registry, artifacts).
- `opencode-panel` → `opencode-backup` via `BACKUP_URL` and → `opencode` link-helper via `HELPER_URL` (fallback `HELPER_PUBLIC_URL`); it reads browser status via `BROWSER_CDP_URL` and links to `BROWSER_PUBLIC_URL`.
- `backup-drive` → `opencode-backup` via `BACKUP_URL` and → Redis via `REDIS_URL` (or `BROKER_URL` alias); observability/gateway helpers may also call `OPENCODE_HELPER_URL`, `OPENCODE_BACKUP_URL`, `PANEL_URL`, `BROWSER_CDP_URL` when configured.
- `telegram-bot` → `backup-drive` gateway via `BOT_GATEWAY_URL`, → session-bridge via `BOT_SESSION_BRIDGE_URL`, and → status/backup endpoints via configured `STATUS_URLS`/`BACKUP_URL`.
- `bridge` → Postgres via `DATABASE_URL` and → `opencode` via `OPENCODE_URL` (Basic auth when `OPENCODE_PASSWORD` is set); its poller processes → Telegram API (`getUpdates` long-poll) and → Postgres offsets/history. The panel reads bridge sales only after the `SALES_API_URL` flip.
- Browser MCP/clients → browser CDP proxy via the configured CDP URL (`BROWSER_CDP_URL`) with `X-CDP-Token`.

Public exposure is limited to the panel, the browser web UI, and the helper/OpenCode endpoint as needed for pairing. The CDP proxy (`:9223`) must remain **private-network only** and requires `X-CDP-Token`. TLS termination is required for any public endpoint.

## Portability contract

| Service | Build context | Exposed port(s) | Persistent volume (path, why) | Required envs (secret/non-secret) | Private egress to |
|---|---|---|---|---|---|
| `opencode` | `opencode/` | `8787` helper, `8788` session-bridge (private); OpenCode server internal | `/root` — OpenCode state (`.local/share/opencode` SQLite/shell/repos/config/state), helper artifacts, boot marker | `BACKUP_TOKEN` (secret), `BACKUP_URL`; optional `RAILWAY_API_TOKEN`/OpenCode token for MCP/auth | `opencode-backup` |
| `opencode-backup` | `backup/` | `8080` (private) | `/data` — snapshot/archive/link/artifact SQLite + files | `BACKUP_TOKEN` (secret); `PORT`, `DATA_DIR`, retention vars | none (receives calls) |
| `opencode-panel` | `panel/` | `8080` (public, behind TLS) | none | `PANEL_CPF`,`PANEL_PASSWORD`,`PANEL_SECRET`,`BACKUP_TOKEN` (secrets); `BACKUP_URL`,`HELPER_URL`, optional `HELPER_PUBLIC_URL`,`BROWSER_CDP_URL`,`BROWSER_PUBLIC_URL` | `opencode-backup`, opencode helper, browser CDP |
| `browser` | `browser/` | `9223` CDP (private), Selkies UI (public, behind TLS) | `/config` — browser profile/session state | `CDP_TOKEN` (secret) + Selkies auth vars (`PASSWORD`/`CUSTOM_USER` as used by image) | none (receives calls) |
| `bridge` | `bridge/` | `8080` (private); poller processes have no port | none (external Postgres via `DATABASE_URL`) | `DATABASE_URL`,`INTERNAL_TOKEN`,`SALES_API_TOKEN`,`PANEL_SALES_TOKEN`,`OPENCODE_URL`,`OPENCODE_PASSWORD` (secrets where applicable); poller processes additionally `TELEGRAM_BOT_TOKEN`,`BOT_SLUG`,`TELEGRAM_GROUP_ID`,`TELEGRAM_ALLOWED_USER_IDS` | Postgres, `opencode`, Telegram API (poller only) |
| `backup-drive` | `backup-drive/` | `8080` (private) | none (stateless; uses remote object storage) | `BACKUP_URL`,`BACKUP_TOKEN`,`REDIS_URL`/broker, `API_TOKEN` (secrets); rclone `RCLONE_*`/`GDRIVE_FOLDER`; notify provider secrets as configured | `opencode-backup`, Redis, Drive API, optional observability targets |
| `telegram-bot` | `telegram-bot/` | `8080` health | `/data` — bot SQLite/history/memory | `TELEGRAM_BOT_TOKEN`,`TELEGRAM_ALLOWED_USER_IDS`,`OPENCODE_API_KEY` (secrets); `TELEGRAM_GROUP_ID`, `OPENCODE_API_BASE`,`OPENCODE_MODEL`; optional gateway/session-bridge URLs/tokens | Telegram API, OpenCode inference, `backup-drive` gateway, session-bridge, configured status endpoints |
| `backup-redis` | Redis image | `6379` (private) | optional host-managed Redis data | `REDIS_PASSWORD` only if your deployment requires auth | none (receives calls) |

Env names above reflect `.env.example` and the code defaults; treat `.env.example` as the canonical list.

## Hosting it elsewhere

Any Docker-compatible host (VPS + Docker Compose, another PaaS, Kubernetes) can run this architecture if it provides:

- **Persistent volumes** mounted at the paths above (`/root`, `/data`, `/config`, `/data` for telegram-bot). Volume lifecycle must survive redeploys.
- **Private service discovery or equivalent env-based URLs.** Services must be able to reach each other by the URLs you set in env (private DNS, mesh, overlay network, or explicit host:port). No `.internal` hostname is required by application code.
- **TLS termination and routing** for public endpoints (panel, browser web UI, and helper/OpenCode only where needed). Keep CDP private.
- **Ability to build/run the listed contexts/images** and run long-lived processes (OpenCode server/watchdog loop, bot polling, Celery worker/beat, Redis).
- **Secret injection** via env/secret store (never committed files).

Changing host changes only the deployment profile (DNS names, volume provisioning, TLS/routing, scaling/sleep knobs, cost controls). It must not change service contracts or env semantics. Process sleep/scale-to-zero is a deployment-profile optimization (used by some PaaS profiles), not an architectural requirement; stateful services need always-on or carefully managed wake/restore behavior.

## Reference deployment: Railway

The original instance uses Railway as one reference profile. Names below are **profile values/defaults**, not architectural contracts.

| Generic requirement | Reference profile (Railway) satisfies it via |
|---|---|
| Private service discovery / stable service URLs | Private DNS `<service>.railway.internal`; set envs to those addresses (e.g. `BACKUP_URL=http://<backup-service>.railway.internal:8080`, `HELPER_URL=http://<opencode-service>.railway.internal:8787`, `BROWSER_CDP_URL=http://<browser-service>.railway.internal:9223`, `REDIS_URL=redis://<redis-service>.railway.internal:6379/0`). |
| Persistent volumes | Volumes attached per service: `opencode-data`→`/root`, `opencode-backup-volume`→`/data`, `browser-volume`→`/config`, `telegram-bot-volume`→`/data`. |
| Public HTTPS endpoints + TLS | Generated service domains (or custom domains) with platform TLS; expose only panel/browser/helper as needed. |
| Build/run + secrets + optional cost control | One service per build context (`opencode/`, `backup/`, `panel/`, `browser/`, `bridge/`) plus Postgres; the legacy-inclusive profile adds `backup-drive/`, `telegram-bot/` and Redis; env/secret injection via service variables; optional sleep/usage caps (see `docs/deploy.md`, `docs/cost.md`). |

## OpenCode (`opencode/`)

- `boot.sh`: `BACKUP_TOKEN` required; writes `/root/.opencode-backup-token` (600);
  writes a default MCP entry (`railway mcp local`, reference-profile) in `/root/.config/opencode/opencode.json` when missing (does not overwrite);
  first boot restores latest snapshot from `opencode-backup`, removes tunnel identity
  (`service.json`), marks `/root/.opencode-migration-v1`; fetches helpers `restore.mjs`,
  `backup.mjs`, `watchdog.sh` from the backup; starts the service; publishes base address + backup;
  republishes sessions; writes `/root/HANDOFF.md`; starts the watchdog; loop every 180s.
- MCP note: the host-platform MCP (`railway mcp local`, `@railway/cli`) is reference-profile specific and requires that profile's API token (never committed).
- State in `/root/.local/share/opencode` (SQLite `opencode.db`, `shell`, `repos`, config,
  state, `backups`, `log`, `tools`, `link-helper.mjs`) and `/root/.config/opencode`.
  `/root` 711; tokens 600; config 700. **Do not move/delete `/root/.local/share/opencode`.**
- Watchdog (`scripts/watchdog.sh`): probes `opencode api get /api/info`; after 3 failures,
  if the service is down `opencode service start` + `pair --remote --yes` + backup; does not restart
  if the service reports running.
- Link-helper (`scripts/link-helper.mjs`, `:8787`): `GET /health`, `GET /server-info`,
  `POST /new-link` (Bearer `BACKUP_TOKEN`); `/server-info` returns only the durable HTTPS base;
  `/new-link` mints `/auth/connect/<code>` via `opencode api post /api/pair` with
  `expires_in` ~300s, `expires_at` and `one_time: true`; does not log the full URL. Panel uses
  `HELPER_URL` + `HELPER_PUBLIC_URL`.
- Snapshots `scripts/backup.mjs`: `VACUUM INTO` + `PRAGMA integrity_check`; pack tar.gz with
  DB + `shell` + `repos` + `.config/opencode` + `.local/state/opencode` + helpers + HANDOFF;
  excludes `.opencode-backup-token`, `service.json`; `POST /snapshot`; keeps 3 local;
  publishes the server's **base address** (not a pairing code). `scripts/restore.mjs`:
  only with the service stopped (or `FORCE=1`); supports tar.gz and legacy DB-only `.db.gz`.
  `scripts/bootstrap.sh`: rebuild after redeploy; `BACKUP_TOKEN`.
- Workspace state `scripts/workspace-backup.mjs`: *state-only* (no `.git`, no binaries):
  manifest (`schema workspace-state/v1`, remotes, branch, HEAD, upstream, ahead/behind,
  status, stashes, refs), `tracked.patch`/`staged.patch`, small untracked (≤1MB, quota,
  `MAX_*`); redacts `AKIA…`, PEM, `gh[pousr]_…`, `xox…`; excludes sensitive files (`.env`, keys,
  `id_rsa`, `hosts.yml`, `.opencode-backup-token`, secrets) and heavy ones (`node_modules`,
  `.venv`, `__pycache__`, `.git`, media…); `POST /workspace`. Root `WORKSPACE_ROOT`.

## opencode-backup (`backup/`)

`node:sqlite`. Volume `/data`. `BACKUP_TOKEN` required. Tables `snapshots`,
`workspace_snapshots`, `kv`. Auth `Authorization: Bearer ${BACKUP_TOKEN}` (or `?token=`).
Retention `BACKUP_RETENTION`/`WORKSPACE_RETENTION`. `MAX_BODY` 512MB. `GET /health` public
(no secrets). `/link` stores the durable address with metadata (`kind`, `one_time`,
`created_at`, `expires_at`), accepts a legacy string and returns normalized JSON.
Snapshot/workspace/link/artifact endpoints per the root README.
`Dockerfile` (new) `node:22-slim`, `/data` volume root-owned (runs as root; for
non-root, use an entrypoint that chowns the volume before switching user),
`CMD node server.js`.

## Panel (`panel/`)

FastAPI + Uvicorn; mobile-first inline HTML; no Jinja. `PANEL_CPF`/`PANEL_PASSWORD`/
`PANEL_SECRET` (HMAC-SHA256; `hmac.compare_digest`; rejects future/expired timestamps;
`Max-Age=604800`; `HttpOnly`,`SameSite=Lax`,`Secure`,`no-store`). Restrictive CSP,
`X-Content-Type-Options`,`X-Frame-Options: DENY`,`Referrer-Policy`,`HSTS`,`Permissions-Policy`.
`POST /api/new-link` requires `X-Requested-With: panel` and issues a one-time pairing
code (5 min) without writing it to the registry. `GET /api/current` exposes the durable address.
`BACKUP_TOKEN` never rendered; external calls in the backend. Server-side QR
`qrcode[pil]`, http/https only, ≤2048. `BROWSER_PASSWORD`/`BROWSER_USER`;
`BROWSER_CDP_URL` `/json/version`; `BROWSER_PUBLIC_URL`. Routes and contract in
`panel/README.md`. `PANEL_*` required for login; without `BACKUP_TOKEN` → 502
(no insecure default).

## Browser (`browser/`)

`lscr.io/linuxserver/chromium` + Selkies. Chromium 136+ forces CDP on loopback `127.0.0.1:9222`.
CDP proxy `:9223` only on the private network. **CDP requires `X-CDP-Token`.** Template `cdp-proxy.conf`
keeps the literal placeholders `__CDP_TOKEN__` and `__CDP_HOST__`; s6 `svc-cdp-proxy-run` renders
`__CDP_TOKEN__` from `CDP_TOKEN` and `__CDP_HOST__` from `BROWSER_INTERNAL_HOST` (default: bare
service name `browser`; the reference profile sets its private DNS name) at runtime (does not print
the secret). `sub_filter` rewrites
`ws://127.0.0.1:9222`/`ws://localhost:9222` → `ws://<private-host>:9223`. Selkies login
via env (`PASSWORD`, `CUSTOM_USER`…). `browser-volume` `/config`. Serverless sleep allowed.
Do not commit `CDP_TOKEN`. (The origin had `X-CDP-Token` required but without enforcement in the proxy;
the template adds `if ($http_x_cdp_token != "__CDP_TOKEN__") return 403`.)

## backup-drive (`backup-drive/`)

FastAPI + Celery worker + beat + rclone. `entrypoint.sh` starts API+worker+beat; `RUN_HEALTH_ONLY=1`.
`QUEUE_PROVIDER=celery`, `DESTINATION_PROVIDER=gdrive`, `SOURCE_PROVIDER=opencode_backup`,
`SCHEDULE_PROVIDER=static`. Broker `REDIS_URL`. `API_TOKEN` for trigger; `BACKUP_TOKEN`
for source; `BACKUP_URL`. rclone `RCLONE_REMOTE=gdrive`, `GDRIVE_FOLDER`, `RCLONE_CONFIG_DRIVE_*`
(secrets); `RCLONE_TIMEOUT_SECONDS`. `core.redact` redacts tokens; secrets via env; no
`rclone.conf` committed. `CRON_SYNC_LATEST_STATE`/`CRON_ARCHIVE_OLD_WORKSPACE`; `BACKUP_TZ`.
Tasks: `sync_latest_state_to_drive` (`GET /workspace/latest`, verify SHA-256+size, upload+verify,
`latest.*` + `.meta.json`, idempotent; `DISABLE_SYNC_LATEST`) and `archive_old_workspace_state`
(`GET /workspace/snapshots`, older than `WORKSPACE_MAX_AGE_DAYS=7`, never `latest`,
cap `WORKSPACE_RETENTION=14`, per snapshot download→verify→upload→verify→`DELETE`,
`<GDRIVE_FOLDER>/archive/...`; `DISABLE_ARCHIVE_OLD`; `dry_run`). Nothing removed from the source
if verification fails. `WORKSPACE_RETENTION=14` also in the `opencode-backup` source.
**Actual cadence (not implemented here):** hourly producer; `WORKSPACE_MAX_AGE_DAYS=7` +
daily archive `45 3 * * *`. See `backup-drive/opencode-automation.md`. `tests/` pytest.

## telegram-bot (`telegram-bot/`)

**Assistant** bot on long polling (`getUpdates`, no public webhook), 1 replica, always-on.
`TELEGRAM_BOT_TOKEN`, `TELEGRAM_GROUP_ID` (basic group or supergroup), `TELEGRAM_ALLOWED_USER_IDS`
(numeric allowlist), `TELEGRAM_ACCEPT_PLAIN=1` for free text (requires Group Privacy off).
Base commands `/help`, `/status`, `/backup`, `/freelancer`, `/ask`; with memory/persona active also
`/memory`, `/remember`, `/forget`, `/persona`, `/persona adjust`, `/persona reset`;
with gateway/sidecar configured, `/projects`, `/project`, `/sessions`, `/session`,
`/handoff`, `/jobs`, `/job`, `/events`, `/gateway`. History and memory live in SQLite on the
`/data` volume (chat hash, TTL/limit; memory rejects obvious secrets/PII). The persona
(`persona.md`/`persona.py`) is derived from the operator's public traits, not from DMs. The bot can
prepare career/jobs/resume, but does not send an application as the operator without explicit confirmation
in the chat. The current application submit uses the `confirmation_token` from the `backup-drive`
prepare/submit flow (confirmation in chat + capability token), does not go through the HTTP gateway. Gateway
nonce/scope approvals are for future `session_prompt`/`browser_job` (P1b). Never shell. LLM via
OpenCode Go: `https://opencode.ai/inference/go/openai/v1`, header `x-opencode-session`, default primary
model `deepseek-v4.1-flash` (`OPENCODE_MODEL`, `telegram-bot/config.py`); vision separate
when enabled (`BOT_VISION_ENABLED`; see the `telegram-bot/` configuration for current settings). `OPENCODE_API_KEY` is injected by the deployment profile's secret store (never committed).

General alerts are sent by `backup-drive` via the `telegram` provider
(`NOTIFY_PROVIDER=telegram`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`) to the same group. The monitor
`BOT_FREELANCER_ENABLED=1` is a known exception: it reads the public Freelancer API, sends `[FL]`
directly via the bot's Telegram client (`telegram-bot/freelancer_monitor.py`) and tracks the bids'
cycle via `/freelancer [status|scan]`; it does not log in, does not send proposals and does not read the inbox.
Migrating this send to the NotificationPort/taxonomy is pending (`docs/notification-taxonomy.md`).

Flags `BOT_PERSONA_ENABLED`, `BOT_MEMORY_ENABLED`, `BOT_GATEWAY_ENABLED` (gateway
default OFF). The sessions sidecar (`session-bridge/`, P1b read-only) is enabled in the
`opencode` service at `0.0.0.0:8788` (GET list/read/messages/handoff); prompt/create remain gated in P1b.
Instance status: deployment-specific state lives in the private orchestrator
workspace, not in this repo. WAHA remains as an alternative provider, off by
default. `tests/` pytest.

## Bridge — thin API + Telegram poller (`bridge/`)

FastAPI + Postgres + OpenCode proxy; no Celery, no Redis. The service image
starts the API only (`uvicorn app.main:app`); **import/lifespan never starts
the poller**. Routes: `/health`, `/ready`, `/v1/notify`, `/v1/bots`,
`/v1/bots/{slug}`, `/v1/bots/{slug}/session/resolve`,
`/v1/bots/{slug}/prompt`, `/v1/bots/{slug}/prompt/wait`,
`/v1/bots/{slug}/messages`, `/v1/admin/status`, `/api/sales/summary`.

The Telegram poller is a separate process (`python -m app.poller`), one
process per bot token (`BOT_SLUG`): `getUpdates` long-poll (25 s), offset in
`bot_poll_offsets`, allowlist/group gating, 409 conflict → 10 s backoff
without advancing the offset, `/id` + `/help` answered locally, `/ask`/free
text via session prompt + wait, history in `bot_messages` (20 rows / 7 days
per chat, chat key hashed). Fail-fast on missing env; token/chat redaction
in logs. Deploying the API therefore deploys **no** poller: a poller service
per token is added only at cutover (stop old bot before starting its poller,
one token at a time). `tests/` pytest with fakes; no real
token/`getUpdates` in tests.

## Gateway (`gateway/`, P0 read-only)

Bridge-neutral Python library; not a new service. `GATEWAY_ENABLED=0`
default keeps the current bot identical. Components: `ProjectRegistry` (reads
`PROJECTS.md` + discovers repos in `personal/`, `z2/`, `infra/`), `RepoAdapter`
(git status/log/diff with fixed argv, `shell=False`, timeout, `safe.directory`;
file reads with allowlist/redaction), `StubSessionAdapter` (read-only metadata),
`Bridge`/`TelegramBridge` (no network), `Policy`, `ApprovalStore`
(nonce/hash/TTL/single-use/audit) and `Gateway` facade with an in-memory event bus.
`z2/distributed-config` is excluded. P1a adds `/api/gateway/*`, a Redis store
`gateway:` and a Celery queue `gateway` to the existing `backup-drive`, with
`GATEWAY_ENABLED=0` default; the real executor/sidecar and the session prompt are
P1b. See `docs/gateway.md`, `docs/gateway-api-celery.md` and
`docs/session-bridge.md`.

## Data & backups

Persistent OpenCode (SQLite + shell + config + state + HANDOFF); full tar.gz snapshots;
*state-only* workspace; link registry `kv`; artifacts; Drive `backups/workspace` +
`archive/`. First sync verified with SHA-256. **Secrets never in backups**: `.opencode-backup-token`,
`service.json`, `.env`, keys, `rclone.conf`, `hosts.yml` excluded; redaction. Do not restore
secrets blindly.

## MCPs

The host-platform MCP (`railway mcp local`) is reference-profile specific (see Reference deployment). Browser MCP (Playwright via CDP, configured by `BROWSER_CDP_URL` / the browser service's private CDP endpoint, header `X-CDP-Token`) is referenced in the setup; not included as code. Duplicates to clean up (P1). Do not commit tokens.
