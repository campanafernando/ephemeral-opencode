# Deploy / replication

These are instructions only: **do not** deploy or push automatically from this
repo. Real values live in the host secret store (see the reference profile at
the end of this file); `.env` is gitignored. See
[docs/security.md](security.md). Domain names below are examples. Do not copy
an instance's `HANDOFF.md`/`PROJECTS.md` (personal data) into a new instance;
start fresh from this repo. Service contracts, ports, and trust boundaries are
defined in [docs/architecture.md](architecture.md) (Portability contract);
this file covers only the deploy delta. `.env.example` is the canonical env
list ([../.env.example](../.env.example)).

## Generic deploy contract

### Prerequisites

Any Docker-compatible host (VPS + container runtime, another PaaS,
Kubernetes) that can:

- build the listed contexts (a `Dockerfile` in each subdirectory) and run
  long-lived processes (OpenCode server/watchdog loop, bot polling, Celery
  worker/beat, Redis);
- provide persistent volumes at the paths in the services table below, with
  lifecycle surviving redeploys;
- reach services privately by the env-configured URLs (private DNS, mesh,
  overlay network, or explicit host:port) — no hardcoded hostname is required
  by application code;
- terminate TLS at the edge for public endpoints (panel, browser UI, helper
  where needed for pairing) — the panel `Secure` cookie depends on it;
- inject secrets via env/secret store, never committed files.

Generate secrets with `openssl rand -hex 32`. Start from
`cp .env.example .env`, fill in the placeholders, and never commit `.env`.

### Services, volumes, and ports (single table)

Create one service per build context below, attach its volume, and set its
essential vars. This is the only per-service env/volume list in this file;
the reference profile only adds host-specific URL values for the same vars.

| Service | Build context | Volume | Ports | Essential vars |
|---|---|---|---|---|
| `opencode` | `opencode/` | `opencode-data`→`/root` | `8787` helper (private); OpenCode server (internal) | `BACKUP_TOKEN`,`BACKUP_URL`,`OPENCODE_TOKEN`,`NODE_ENV=production` (+ reference-profile API token, see below) |
| `opencode-backup` | `backup/` | `opencode-backup-volume`→`/data` | `8080` (private) | `BACKUP_TOKEN`,`PORT=8080`,`DATA_DIR=/data`,`BACKUP_RETENTION`,`WORKSPACE_RETENTION=14` |
| `opencode-panel` | `panel/` | — | `8080` (public, behind TLS) | `PANEL_CPF`,`PANEL_PASSWORD`,`PANEL_SECRET`,`BACKUP_TOKEN`,`BACKUP_URL`,`HELPER_URL`,`BROWSER_*` (incl. `BROWSER_PASSWORD`,`BROWSER_CDP_URL`,`BROWSER_PUBLIC_URL`) |
| `browser` | `browser/` | `browser-volume`→`/config` | `9223` CDP proxy (private only); Selkies UI (public, behind TLS) | `CDP_TOKEN`,`PASSWORD`,`CUSTOM_USER`,`PUID`,`PGID` |
| `bridge` | `bridge/` | — (external Postgres) | `8080` (private) | `DATABASE_URL`,`INTERNAL_TOKEN`,`SALES_API_TOKEN`,`PANEL_SALES_TOKEN`,`OPENCODE_URL`,`OPENCODE_PASSWORD`; poller processes (separate services, cutover only) add `TELEGRAM_BOT_TOKEN`,`BOT_SLUG`,`TELEGRAM_GROUP_ID`,`TELEGRAM_ALLOWED_USER_IDS` |
| `backup-drive` | `backup-drive/` | — | `8080` (private) | `REDIS_URL`,`BACKUP_URL`,`BACKUP_TOKEN`,`API_TOKEN`,`RCLONE_*` (incl. `RCLONE_CONFIG_DRIVE_TOKEN`,`RCLONE_CONFIG_DRIVE_CLIENT_SECRET`,`RCLONE_CONFIG_DRIVE_ROOT_FOLDER_ID`),`GDRIVE_FOLDER`,`PORT=8080`,`CRON_*`,`WORKSPACE_*`,`NOTIFY_PROVIDER`,`TELEGRAM_*` |
| `telegram-bot` | `telegram-bot/` | `telegram-bot-volume`→`/data` | `8080` health (private/internal) | `TELEGRAM_BOT_TOKEN`,`TELEGRAM_GROUP_ID`,`TELEGRAM_ALLOWED_USER_IDS`,`OPENCODE_API_KEY`,`OPENCODE_API_BASE`,`OPENCODE_MODEL`,`OPENCODE_SESSION_ID`,`TELEGRAM_ACCEPT_PLAIN`,`BOT_FREELANCER_*` |
| `backup-redis` | (Redis image) | — | `6379` (private) | `REDIS_PASSWORD` (optional) |

### Secrets (deploy delta)

Names only here; canonical list in `../.env.example` and the Portability
contract in [docs/architecture.md](architecture.md). Never commit real
tokens, cloud token prefixes, PEM keys, `service.json`, `rclone.conf`,
`hosts.yml`, `*.pem`/`*.key`, CPF, or personal email — `.env.example` holds
placeholders only. See [docs/security.md](security.md).

- `BACKUP_TOKEN` must be **identical** in `opencode`, `opencode-backup`,
  `opencode-panel`, `backup-drive`, and the helpers; at runtime it is also
  written to `/root/.opencode-backup-token` (600).
- `CDP_TOKEN` is shared by `browser` and `opencode-panel`: the browser proxy
  renders `__CDP_TOKEN__` from it at runtime, and the panel sends it as
  `X-CDP-Token`.
- `API_TOKEN` is the `backup-drive` trigger secret; `OPENCODE_TOKEN` is the
  `opencode` service token.
- Bridge sales auth (names only): the bridge accepts its own
  `SALES_API_TOKEN` **and** `PANEL_SALES_TOKEN` (the panel's existing sales
  token) on `/api/sales/summary`, so a later panel flip needs no token
  change on the panel side. `INTERNAL_TOKEN` stays distinct. Values live
  only in the host secret store.

### Deploy steps (dependency order)

1. Create the services from the build contexts in the table above, attach
   the volumes, and set the envs from `../.env.example`.
2. Deploy in this order:
   1. `backup-redis`
   2. `opencode-backup` (volume `/data`; `BACKUP_TOKEN`)
   3. `opencode` (volume `/root`; `BACKUP_TOKEN` + `BACKUP_URL`; first boot
      restores a snapshot, marker `/root/.opencode-migration-v1`)
   4. `opencode-panel`
   5. `browser`
   6. `bridge` (Postgres reachable via `DATABASE_URL` first; API only — the
      image CMD starts the API and never the poller. Poller processes
      `python -m app.poller`, one per bot token, are separate
      services/processes started only at cutover, one token at a time)
   7. `backup-drive` (rclone remote; `API_TOKEN`; beat) — legacy, transition
   8. `telegram-bot` — legacy, transition, last

   The default profile is 6 services (`opencode`, `bridge`, Postgres,
   `opencode-backup`, `opencode-panel`, `browser`); steps 7/8 and the
   legacy gateway/session-bridge modules are optional migration/reference
   only. A new install does not need Celery or Redis.
3. Expose only the intended public endpoints (panel, browser UI, helper
   where needed for pairing) behind TLS; keep CDP private.
4. Run an on-demand pairing flow (below) to learn the durable address.

`backup-drive` setup (operator-run): `rclone authorize drive`, inject the
`RCLONE_CONFIG_DRIVE_TOKEN` JSON as a secret, do not commit `rclone.conf`,
and keep folder `GDRIVE_FOLDER` private.

### First boot and subsequent boots

`opencode` boot: `BACKUP_TOKEN` is required; `BACKUP_URL` points at
`opencode-backup`; it fetches the helpers, runs `opencode service start`,
publishes the base address (+ backup), and starts the watchdog; loop every
180s.

- **First boot** (empty volume): restores the latest snapshot, removes
  `service.json`, writes the `/root/.opencode-migration-v1` marker.
- **Subsequent boots**: skips restore; start, publish link, backup, watchdog.
- `scripts/bootstrap.sh` rebuilds after a redeploy. `scripts/restore.mjs`
  runs only with the service stopped (`opencode service stop`; optional
  `FORCE=1`).

### Pairing and durable address

- `GET {BACKUP_URL}/link` (Bearer `BACKUP_TOKEN`) returns the durable
  address; the panel shows it. Pairing codes never replace this address.
- Pairing codes are issued on demand by the panel (`POST /api/new-link` →
  helper, one-time code + QR, `/auth/connect/<code>`), expire in ~5 min, and
  are not written to the registry. Panel login uses `PANEL_*`.
- Prefer the `Bearer` header: `?token=` on `/link?redirect=1` exposes
  `BACKUP_TOKEN` in query/logs. `HELPER_PUBLIC_URL` is the fallback when
  `HELPER_URL` is unreachable.

### Cost and sleep (generic)

Keep the total within budget — see [docs/cost.md](cost.md) for suggested
sizing. Stateful services must be always-on or have carefully managed
wake/restore behavior (OpenCode state, backup storage, Redis, bot polling).
Sleep/scale-to-zero is a platform optimization for stateless or on-demand
services, not an architectural requirement.

### Pre-deploy validation (do not start production in tests)

```sh
sh -n opencode/boot.sh
node --check backup/server.js
node --check scripts/backup.mjs scripts/restore.mjs scripts/workspace-backup.mjs \
            scripts/link-helper.mjs
sh -n scripts/watchdog.sh scripts/bootstrap.sh
python -m compileall panel backup-drive bridge
pytest backup-drive
(cd bridge && python -m pytest tests -q)
```

Then run a secret scan and review the diff; never commit secrets. Shell
dialects: `boot.sh` and `svc-cdp-proxy-run` are bash;
`watchdog.sh`/`bootstrap.sh` are sh/bash; `backup-drive` `entrypoint.sh` is sh.

### Post-deploy checks (manual)

- `GET /health` on the backup service; `GET /api/status`.
- Verify the durable address in the panel, generate one pairing code on
  demand, and confirm snapshots at `/snapshots` and workspace state at
  `/workspace/snapshots`. Workspace backups are state-only (no `.git`, no
  binaries; see [docs/architecture.md](architecture.md)).
- `backup-drive`: run `dry_run`, then test a real archive of snapshots older
  than 7 days to Drive; `WORKSPACE_RETENTION=14` (table above).
- `bridge`: `GET /health` and `GET /ready` = 200 (private network);
  `GET /v1/admin/status` poller list must match expectation (empty before
  cutover — the API never starts a poller).
- Clean up duplicated MCPs with a controlled restart outside activity.
- Rotate secrets (`BACKUP_TOKEN`, OpenCode OAuth, Google/X password,
  AWS/EC2 from `distributed-config` [not copied], `gh`, SSH); never commit
  `service.json`. Rotation policy:
  [docs/security.md](security.md).
- Do not change production without authorization.

## Reference deployment profile: Railway

Profile values/defaults, not architectural contracts. Everything
host-specific is concentrated in this section; the generic contract above
stays unchanged on other hosts.

### Account, project, and CLI

- Railway account; new project; environment `production`.
- CLI logged in: `railway link` (operator-run). `RAILWAY_API_TOKEN` is a
  secret for the CLI/MCP, and the `opencode` service takes it in this
  profile (table above, "reference-profile API token").
- Real values live in Railway/GitHub secrets; `.env` stays gitignored.

### Services, URLs, and domains

Create one service per subdirectory (Dockerfile in each; `backup-redis` from
the Redis image), attach the volumes named in the table above, and deploy in
the order listed in the generic contract (`backup-redis` first,
`telegram-bot` last in the legacy-inclusive profile). Set the essential vars
from that single table, with these profile URL values:

- `BACKUP_URL=http://<backup-service>.railway.internal:8080`
- `HELPER_URL=http://<opencode-service>.railway.internal:8787`
- `BROWSER_CDP_URL=http://<browser-service>.railway.internal:9223`
- `BROWSER_PUBLIC_URL=https://<browser-public>.up.railway.app`
- `REDIS_URL=redis://<redis-service>.railway.internal:6379/0`
- Bridge private DNS follows the same pattern:
  `http://<bridge-service>.railway.internal:8080` (no public domain needed;
  Postgres is a separate host-managed service).

The legacy-inclusive profile may add `backup-drive`, `backup-redis`,
a legacy coordinator and legacy Telegram bots alongside the bridge; a new
install should start with the 6-service profile and skip Celery/Redis.
Deployment-specific ids/state live in the private orchestrator workspace.

Generated public domains (customizable), with TLS terminated by the
platform — the panel `Secure` cookie relies on this:

- `https://<opencode-public>.up.railway.app`
- `https://<panel-public>.up.railway.app`
- `https://<browser-public>.up.railway.app`

CDP on `:9223` is **not** public. Serverless sleep is enabled on `browser`
and `opencode-panel` in this profile only.

### Caps and post-deploy in this profile

Cap ~US$ 20/month. Suggested memory (P1, set in the dashboard):
`opencode` 1 GB, `browser` 2 GB, `opencode-backup`/`opencode-panel`/
`backup-drive` 256 MB, `backup-redis` 128 MB; usage soft 15 / hard 20.
Sizing rationale: [docs/cost.md](cost.md).

Run the post-deploy checks above, plus `railway logs` for service output.
