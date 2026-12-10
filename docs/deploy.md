# Deploy / replication

These are instructions only: **do not** deploy or push automatically from this
repo. Real values live in the host secret store (see the reference profile at
the end of this file); `.env` is gitignored. See
[docs/security.md](security.md). Domain names below are examples. Do not copy
an instance's `HANDOFF.md`/`PROJECTS.md` (personal data) into a new instance;
start fresh from this repo. Service contracts, ports, and trust boundaries are
defined in [docs/architecture.md](architecture.md) (Portability contract);
this file covers only the deploy delta. Env names are listed per service:
the root `.env.example` for shared must-match values, plus the per-service
examples (`opencode/`, `backup/`, `bridge/`, `panel/`, `browser/`) and
`scripts/.env.example` for operator scripts. The profile is **6 logical
services = 5 repo images + Postgres** (`+1` bridge poller process per bot
token at cutover, not counted in the 6). Legacy and operator-specific modules
from the maintainer's private
deployment are not included in this public repo; they live in the
operator's private workspace.

## Generic deploy contract

### Prerequisites

Any Docker-compatible host (VPS + container runtime, another PaaS,
Kubernetes) that can:

- build the listed contexts (a `Dockerfile` in each subdirectory) and run
  long-lived processes (OpenCode server/watchdog, bot polling);
- provision **Postgres** (step 0 below): a private database on `5432` with
  a persistent, backed-up data volume — the bridge does not embed or
  self-provision it, and a fresh empty database is not usable until the
  schema is applied and `front`/`bot` are seeded;
- provide persistent volumes at the paths in the services table below, with
  lifecycle surviving redeploys;
- reach services privately by the env-configured URLs (private DNS, mesh,
  overlay network, or explicit host:port) — no hardcoded hostname is required
  by application code;
- terminate TLS at the edge for public endpoints (panel, browser UI, helper
  where needed for pairing) — the panel `Secure` cookie depends on it;
- inject secrets via env/secret store, never committed files.

Generate secrets with `openssl rand -hex 32`. Start from the root
`cp .env.example .env` for the shared must-match values, then fill each
service from its own example (`opencode/`, `backup/`, `bridge/`, `panel/`,
`browser/`; scripts in `scripts/.env.example`). Add the bridge/poller
names from `bridge/.env.example` (`DATABASE_URL`, `INTERNAL_TOKEN`,
`SALES_API_TOKEN`/`PANEL_SALES_TOKEN`, `OPENCODE_URL` + auth — see step 0
and the topology note), and never commit `.env`.

### Services, volumes, and ports (single table)

Create one service per build context below, attach its volume, and set its
essential vars. This is the only per-service env/volume list in this file;
the reference profile only adds host-specific URL values for the same vars.

| Service | Build context | Volume | Ports | Essential vars |
|---|---|---|---|---|
| `opencode` | `opencode/` | `opencode-data`→`/root` | `8787` helper (private); OpenCode server (private listener/proxy, see topology note) | `BACKUP_TOKEN`,`BACKUP_URL`, server-side OpenCode auth secret matching the bridge (`OPENCODE_PASSWORD` or `OPENCODE_TOKEN`),`NODE_ENV=production` (+ reference-profile API token, see below) |
| `opencode-backup` | `backup/` | `opencode-backup-volume`→`/data` | `8080` (private) | `BACKUP_TOKEN`,`PORT=8080`,`DATA_DIR=/data`,`BACKUP_RETENTION`,`WORKSPACE_RETENTION` (recommended 14; code default 100) |
| `opencode-panel` (optional) | `panel/` | — | `8080` (public, behind TLS) | `PANEL_CPF`,`PANEL_PASSWORD`,`PANEL_SECRET`,`BACKUP_TOKEN`,`BACKUP_URL`,`HELPER_URL`,`BROWSER_*` (incl. `BROWSER_PASSWORD`,`BROWSER_CDP_URL`,`BROWSER_PUBLIC_URL`,`CDP_TOKEN`/`BROWSER_CDP_TOKEN`); `SALES_API_URL`,`SALES_API_TOKEN` (sales wiring step below) |
| `browser` | `browser/` | `browser-volume`→`/config` | `9223` CDP proxy (private only); Selkies UI (public, behind TLS) | `CDP_TOKEN` (fallback `BROWSER_CDP_TOKEN`),`BROWSER_INTERNAL_HOST`,`PASSWORD`,`CUSTOM_USER`,`PUID`,`PGID` |
| `bridge` | `bridge/` | — (host-managed Postgres, step 0) | `8080` (private) | `DATABASE_URL`,`INTERNAL_TOKEN`,`SALES_API_TOKEN`,`PANEL_SALES_TOKEN`,`OPENCODE_URL` + exactly one of `OPENCODE_PASSWORD`/`OPENCODE_TOKEN`; poller processes (separate services, cutover only) add `TELEGRAM_BOT_TOKEN`,`BOT_SLUG`,`TELEGRAM_GROUP_ID`,`TELEGRAM_ALLOWED_USER_IDS` |
| Postgres | host-managed image/service (no repo context) | host-managed data volume (backed up by host) | `5432` (private TCP only) | host-provisioned; issue `DATABASE_URL` to bridge/pollers only |
Counting: 6 logical (panel optional) = `opencode`, `opencode-backup`, `opencode-panel`,
`browser`, `bridge`, Postgres; `+1` poller process per bot token at
cutover.

### Secrets (deploy delta)

Names only here; per-service lists in the root `.env.example` (shared) and
the service examples (`opencode/`, `backup/`, `bridge/`, `panel/`,
`browser/`) plus `scripts/.env.example`; contracts in
[docs/architecture.md](architecture.md). Never commit real
tokens, cloud token prefixes, PEM keys, `service.json`, `rclone.conf`,
`hosts.yml`, `*.pem`/`*.key`, CPF, or personal email — `.env.example` holds
placeholders only. See [docs/security.md](security.md).

- `BACKUP_TOKEN` must be **identical** in `opencode`, `opencode-backup`,
  `opencode-panel`, and the helpers; at runtime it is also written to
  `/root/.opencode-backup-token` (600).
- `CDP_TOKEN` is shared by `browser` and `opencode-panel`: the browser proxy
  renders `__CDP_TOKEN__` from it at runtime, and the panel sends it as
  `X-CDP-Token`. Both sides also accept `BROWSER_CDP_TOKEN` as the fallback
  name; `BROWSER_INTERNAL_HOST` (browser service) is the private hostname
  rewritten into CDP `ws://` URLs (default bare `browser`). There are no
  `CDP_PROXY_PORT`/`CDP_UPSTREAM_PORT`/`CDP_PUBLIC_HOST` envs in code.
- Bridge → OpenCode auth:
  set exactly one of `OPENCODE_PASSWORD` (sends HTTP Basic
  `opencode:<password>`, takes precedence) or `OPENCODE_TOKEN` (sends
  `Authorization: Bearer …`), matching how your OpenCode server expects
  auth; see the topology note in [docs/architecture.md](architecture.md).
- Bridge sales auth (names only): the bridge accepts its own
  `SALES_API_TOKEN`, the panel alias `PANEL_SALES_TOKEN`, `BACKUP_TOKEN` and
  `INTERNAL_TOKEN` on `/api/sales/summary`; the code adds the internal token
  to the sales set, so “internal stays distinct” is **not** true by default.
  Use distinct SALES/PANEL values; if you need strict
  separation, change the bridge config in a separate code change. Values
  live only in the host secret store.
- Tokens are **Bearer-header only** by default (`BACKUP_TOKEN` on backup,
  `INTERNAL_TOKEN` on bridge): `?token=` is rejected (`401`) unless the
  backup service's `ALLOW_QUERY_TOKEN=1` migration flag is set temporarily
  (deprecated — query tokens leak in logs/history; remove after callers
  migrate). The bridge never accepts query tokens.

### Step 0 — Postgres, schema, and seed (before bridge)

The bridge does not provision its database. On a fresh install, in order:

1. **Provision Postgres**: host-managed Postgres (image/service of your
   host), private network only (`5432` never public), persistent data
   volume included in the host backup plan. Create the database/user and
   capture `DATABASE_URL` in the host secret store; issue it only to
   `bridge` (and poller processes sharing it).
2. **Apply the schema** (requires a `psql` client; run from a host/tool
   that has one, with `DATABASE_URL` in env — never committed):

   ```sh
   DATABASE_URL=<from-secret-store> bridge/scripts/apply_schema.sh bridge/schema.sql
   ```

   (`apply_schema.sh` runs `psql "$DATABASE_URL" -f bridge/schema.sql`;
   the schema is `CREATE … IF NOT EXISTS`, so re-running is safe.)
3. **Seed the minimum registry** — one `front` and its `bot`, using a
   placeholder slug you will replace/extend per bot (example `demo`):

   ```sql
   INSERT INTO front (slug, display_name) VALUES ('demo', 'Demo')
     ON CONFLICT (slug) DO NOTHING;
   INSERT INTO bot (slug) VALUES ('demo')
     ON CONFLICT (slug) DO NOTHING;
   ```

   Before the first session/prompt for a bot, also set its
   `directory` to an absolute workspace path that exists in the
   `opencode` service (and `default_model`/`default_agent` if wanted):
   `UPDATE bot SET directory = '/…' WHERE slug = 'demo';`
4. **Verify after bridge is up** (step "Default (6)" below): bridge
   `/ready` only pings Postgres + OpenCode `/api/info` and can pass on an
   empty database, so additionally require
   `GET {bridge}/v1/bots` (header `Authorization: Bearer $INTERNAL_TOKEN`)
   to list the seeded slug. `GET /v1/bots/{slug}` must return it (no 404).

### Deploy steps (dependency order)

Create the services from the build contexts in the table above, attach
the volumes, and set the envs from the root `.env.example` plus each
service's `.env.example`, in this dependency order:

**Default (6)** — no Celery, no Redis:

0. Postgres + schema + seed (step 0 above).
1. `opencode-backup` (volume `/data`; `BACKUP_TOKEN`). On a fresh volume,
   the image seeds the helper artifacts (`restore.mjs`, `backup.mjs`,
   `watchdog.sh`, `link-helper.mjs`) only if missing. Verify with
   `GET {BACKUP_URL}/artifacts` (Bearer); if the deployment uses an older
   image, upload them from `scripts/` via
   `POST {BACKUP_URL}/artifact/<name>` (Bearer, raw body).
2. `opencode` (volume `/root`; `BACKUP_TOKEN` + `BACKUP_URL`; first boot
   restores a snapshot, marker `/root/.opencode-migration-v1`).
3. `bridge` (API only — the image CMD starts the API and never the
   poller) with `DATABASE_URL`, `INTERNAL_TOKEN`, `OPENCODE_URL` set
   explicitly per the topology note in
   [docs/architecture.md](architecture.md) (`OPENCODE_URL` topology and
   auth), plus exactly one of `OPENCODE_PASSWORD`/`OPENCODE_TOKEN`.
   Poller processes `python -m app.poller` (one per bot token) are
   separate services/processes started only at cutover, one token at a
   time (`BOT_SLUG` matching a seeded `bot` row).
4. `opencode-panel` (optional; skip it when the mobile bridge is your surface).
5. `browser` (Selkies, **on demand**: stop/start; see below).
6. **Panel sales wiring** (skip when no panel): the panel code defaults
   `SALES_API_URL=http://bridge:8080`. On the reference profile, set the
   panel's `SALES_API_URL` explicitly to the bridge's private URL and
   `SALES_API_TOKEN` to a value the bridge accepts for sales (set the
   same value as `PANEL_SALES_TOKEN` — or `SALES_API_TOKEN` — on the
   bridge), then apply per your host's env procedure (redeploy/restart
   of the panel only).
7. Expose only the intended public endpoints (panel, browser UI, helper
   where needed for pairing) behind TLS; keep CDP and Postgres private.
8. Configure the **external backup scheduler** (see First boot), then
   run the on-demand pairing flow (below) to learn the durable address.

### First boot and subsequent boots

`opencode` boot: `BACKUP_TOKEN` is required; `BACKUP_URL` points at
`opencode-backup`; it fetches the helpers, runs `opencode service start`,
publishes the base address (+ backup), starts the watchdog, and then ends
with `exec tail -f /dev/null`. **There is no 180s (or any periodic) loop in
`boot.sh`.**

- **First boot** (empty volume): restores the latest snapshot, removes
  `service.json`, writes the `/root/.opencode-migration-v1` marker. The
  helper artifacts (`restore.mjs` etc.) must already exist in
  `opencode-backup` (seeded in step 1 of the default order) or the
  first-boot fetch fails.
- **Subsequent boots**: skips restore; start, publish link, backup, watchdog.
- **Backup scheduling is external.** This repo ships no scheduler:
  periodic snapshots run only if the operator configures one — host
  cron/systemd or OpenCode automations invoking `scripts/backup.mjs`
  (DB snapshots) and `scripts/workspace-backup.mjs` (workspace state) at
  the profile's cadence (a typical profile choice: 15m DB / 1h workspace;
  the lean profile below uses 60m DB / 1h workspace).
  A fresh install is not backed up periodically until these entries
  exist; verify new snapshots actually appear in `opencode-backup`.
  `scripts/workspace-backup.mjs` first probes `GET /health` with bounded
  retries (2/4/8s backoff, 5s per attempt) so a sleeping `opencode-backup`
  can cold-wake, then POSTs with up to 3 attempts (2s/4s backoff, 30s
  timeout per attempt), re-sending the identical archive and snapshot
  stamp on every retry; 4xx other than 408/429 fails fast. If a run still
  fails, the previous snapshot is untouched — check the script log and
  the next scheduled slot before intervening.
- `scripts/bootstrap.sh` rebuilds after a redeploy. `scripts/restore.mjs`
  runs only with the service stopped (`opencode service stop`; optional
  `FORCE=1`).

### Pairing and durable address

- `GET {BACKUP_URL}/link` (Bearer `BACKUP_TOKEN`) returns the durable
  address; the panel shows it. Pairing codes never replace this address.
- Pairing codes are issued on demand by the panel (`POST /api/new-link` →
  helper, one-time code + QR, `/auth/connect/<code>`), expire in ~5 min, and
  are not written to the registry. Panel login uses `PANEL_*`.
- **Bearer header only:** send `Authorization: Bearer …`. `?token=` is
  rejected by default on the backup service (and always on the bridge);
  the backup `ALLOW_QUERY_TOKEN=1` flag exists only as a temporary
  migration escape hatch — tokens in query strings leak via logs/history,
  so remove the flag once callers send the header. `HELPER_PUBLIC_URL` is
  the fallback when `HELPER_URL` is unreachable.

### Cost and sleep (generic)

Keep the total within budget — see [docs/cost.md](cost.md) for suggested
sizing. Stateful services must be always-on or have carefully managed
wake/restore behavior (OpenCode state, backup storage, bot polling).
Sleep/scale-to-zero is a platform optimization for stateless or on-demand
services, not an architectural requirement.

### Lightweight (lean) profile for `opencode`

An opt-in, always-on trim of the `opencode` service. Service contracts,
ports, and volumes are unchanged; with the gate off the default behaviour
above applies byte for byte. Full rationale and rollback:
[opencode/README.md](../opencode/README.md). Env names (values in the host
secret store only):

| Name | Lean value | Note |
|---|---|---|
| `OPENCODE_LEAN_PROFILE` | `1` | Master gate (default `0`) |
| `OPENCODE_DISABLE_LINK_HELPER` | leave `0` | Set `1` only in the panel-removal window; pairing then uses `opencode pair` |
| `OPENCODE_SERVER_PORT` | port from `opencode service status` (default `49374`) | Loopback port for the watchdog curl probe |
| `OPENCODE_DB_BACKUP_INTERVAL_MIN` | `60` | Operator DB automation cadence under lean |
| `OPENCODE_BACKUP_KEEP_LOCAL` | `3` | Local backup copies kept |
| `OPENCODE_LEAN_MEMORY_CAP_GB` | `3` | Host dashboard guardrail, not enforced in-container |

Steps (one controlled window, quiet period — no running prompts):

1. Backup first: confirm a fresh snapshot in `opencode-backup`; record the
   durable address (`/api/info`) and session count. Run a prune dry-run
   (`bash scripts/prune-opencode.sh`) and review the retention candidates;
   do not apply deletions in the same window unless approved separately.
2. Dry-run the boot plan with the exact target envs:
   `OPENCODE_LEAN_PROFILE=1 OPENCODE_BOOT_PLAN_ONLY=1 bash opencode/boot.sh`
   — expect `railway_mcp=disabled`, `browse=resident`,
   `watchdog=curl60`, `db_backup_min=60`, `memory_cap_gb=3`.
3. Confirm `OPENCODE_SERVER_PORT` matches the loopback listener reported
   by `opencode service status`; a wrong port makes every probe fail (the
   watchdog still will not restart a service that reports running).
4. Set the envs on the `opencode` service, update the operator DB backup
   automation from 15m to 60m (workspace stays 1h), and set the ~3 GB
   dashboard memory cap for this service.
5. Restart/redeploy only `opencode`, then verify: same durable address and
   login, session count not lower, browse tools work (relay connected),
   panel `200` while it exists, watchdog log shows the 60s curl probe, and
   a manual backup succeeds and appears in `opencode-backup`.
6. Watch memory through the first heavy sessions: the 3 GB cap is a
   guardrail — a session spiking past it will OOM. Raise the cap (or size
   the service up) rather than disabling the watchdog.

Effect on health checks: only the watchdog probe changes (loopback
`GET /api/info` via curl every 60s; restart only if the service reports
down after 3 failures). Bridge `/ready`, panel, and backup health
semantics are unchanged. The browse MCP/relay stays resident in all cases.

Rollback: unset `OPENCODE_LEAN_PROFILE` (and
`OPENCODE_DISABLE_LINK_HELPER`/`OPENCODE_SERVER_PORT` if set), restore the
DB automation to 15m if desired, redeploy `opencode`. If the volume config
must be reverted, copy back the `opencode.json.lean-backup` boot kept next
to it. Snapshots are profile-independent.

### Pre-deploy validation (do not start production in tests)

Canonical default-profile check (panel + bridge, per-file Node loop,
gitleaks when installed, diff check):

```sh
bash scripts/check.sh          # see docs/validation.md
```

Then run a secret scan and review the diff; never commit secrets. Shell
dialects: `boot.sh` and `svc-cdp-proxy-run` are bash;
`watchdog.sh`/`bootstrap.sh` are sh/bash.

### Post-deploy checks (manual)

- `GET /health` on the backup service; `GET /api/status`.
- Verify the durable address in the panel, generate one pairing code on
  demand, and confirm snapshots at `/snapshots` and workspace state at
  `/workspace/snapshots`. Workspace backups are state-only (no `.git`, no
  binaries; see [docs/architecture.md](architecture.md)).
- `bridge`: `GET /health` and `GET /ready` = 200 (private network) **and**
  `GET /v1/bots` (Bearer `INTERNAL_TOKEN`) lists the seeded slug — `/ready`
  alone passes on an unseeded database and does not prove schema/seed;
  `GET /v1/admin/status` poller list must match expectation (empty before
  cutover — the API never starts a poller). `POST /v1/notify` storing an
  `alert`/`outbox` row (202) is the expected end state: no consumer in
  this repo delivers it, so do not treat "no message arrived" as a deploy
  failure.
- `opencode-panel`: confirm the sales card reads from `bridge` via
  `SALES_API_URL`; if the bridge is unreachable an empty/zero sales card
  is expected.
- External backup scheduler: confirm a scheduled run actually creates new
  snapshots/workspace state in `opencode-backup` (boot alone schedules
  nothing).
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

Create one service per subdirectory (Dockerfile in each; Postgres as a
separate host-managed service), attach the volumes named in the table
above, and deploy in the generic-contract order: step 0
Postgres/schema/seed first, then `opencode-backup`, `opencode`, `bridge`,
`opencode-panel` (sales wiring after bridge), `browser`. Set the
essential vars from that single table, with these profile URL values:

- `BACKUP_URL=http://<backup-service>.railway.internal:8080`
- `HELPER_URL=http://<opencode-service>.railway.internal:8787`
- `BROWSER_CDP_URL=http://<browser-service>.railway.internal:9223`
- `BROWSER_PUBLIC_URL=https://<browser-public>.up.railway.app`
- Bridge private DNS follows the same pattern:
  `http://<bridge-service>.railway.internal:8080` (no public domain needed;
  panel sales wiring after bridge: `SALES_API_URL=http://<bridge-service>.railway.internal:8080`).
- Postgres: `DATABASE_URL` = the host-managed Postgres private connection
  string (`5432`, private only; value from the secret store, name only here).
- Bridge → OpenCode: the shipped `boot.sh` binds the server to loopback
  inside the `opencode` container, so a separate bridge cannot reach it.
  Add a private reachability layer (opt-in private bind/proxy or a direct
  private-server profile) and set `OPENCODE_URL` to that private address
  (`http://<opencode-service>:4096` only if that listener exists). **Do not
  use the public tunnel for the bridge** — it exposes the admin API and the
  password rotates with `service.json`. Until the private layer exists,
  bridge `/ready` fails `503`; this is a documented deploy step, not a code
  default.

Deployment-specific ids/state live in the private orchestrator workspace.

Generated public domains (customizable), with TLS terminated by the
platform — the panel `Secure` cookie relies on this:

- `https://<opencode-public>.up.railway.app`
- `https://<panel-public>.up.railway.app`
- `https://<browser-public>.up.railway.app`

CDP on `:9223` is **not** public. Run the browser **on demand** in this
profile: `scripts/browser-on-demand.sh stop` removes the active deployment
only (service, `/config` volume and Selkies domain stay),
`scripts/browser-on-demand.sh start` rebuilds the same `browser/` stage when
someone needs it, and the `browser-idle-stop` automation stops it after
~30 min with no busy/lent/handoff tab. The panel is optional and sleepable;
the reference instance removed it after mobile-bridge parity.

### Caps and post-deploy in this profile

Cap ~US$ 20/month. Suggested memory (P1, set in the dashboard):
`opencode` ~1 GB as a starting allocation, `browser` 2 GB,
`opencode-backup`/`bridge` 256 MB (panel optional, 256 MB); usage soft 15 /
hard 20. Under the lean profile a ~3 GB cap acts as the `opencode`
guardrail instead of a tight allocation: heavy sessions spike well above
idle and can OOM against a 1 GB cap, so size near measured idle and cap
the spike. Sizing rationale: [docs/cost.md](cost.md).

Run the post-deploy checks above, plus `railway logs` for service output.
