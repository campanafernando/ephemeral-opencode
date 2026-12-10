# Architecture

Replicable; no secrets in the repo. This document describes the system by its
**requirements and contracts** (services, ports, volumes, env-configured URLs,
trust boundaries). Concrete host wiring is isolated in the labeled reference
deployment profile section so the same architecture can be hosted on other
Docker-compatible platforms without changing service contracts.

## Services

| Service | Build context / image | Role | Persistent volume | Exposed port(s) |
|---|---|---|---|---|
| `opencode` | `opencode/` (`node:22-slim`, `@opencode-ai/cli`; optional host-CLI for the reference profile MCP) | OpenCode server + MCPs + backup/link-helper | `opencode-data` → `/root` | `8787` link-helper (private HTTP); OpenCode server (private listener/proxy; see `OPENCODE_URL` topology) |
| `opencode-backup` | `backup/` (`node:22-slim`, `node:sqlite`) | snapshots + link registry + artifacts + workspace state | `opencode-backup-volume` → `/data` | `8080` (private HTTP) |
| `opencode-panel` (optional) | `panel/` (`python:3.12-slim`, FastAPI/Uvicorn) | login/link/QR/status/browser card | — | `8080` (public HTTP) |
| `browser` | `browser/` (`lscr.io/linuxserver/chromium`, Selkies, nginx) | headed Chromium + web UI + private CDP proxy | `browser-volume` → `/config` | `9223` CDP proxy (private HTTP); Selkies web UI (public HTTP) |
| `bridge` | `bridge/` (`python:3.12-slim`, FastAPI/Uvicorn) | thin API: notify/outbox (**store-only**, no consumer in repo), bot registry + session prompt/wait/messages, admin status, sales summary; Telegram poller is a separate `python -m app.poller` process per token (API never starts it) | — (external Postgres) | `8080` (private HTTP) |
| Postgres | host-managed Postgres image/service (no build context in this repo) | bridge database (`front`/`bot` registry, sessions, poll offsets/history, `alert`/`outbox`, sales events) | host-managed Postgres data volume (profile choice) | `5432` (private TCP only) |

The profile counts as **6 logical services = 5 repo images + Postgres**:
`opencode`, `opencode-backup` (always-on), `browser` (on-demand), `bridge`,
plus the optional `opencode-panel` and host-managed Postgres (`5432`, private
only; no build context in this repo). The panel is optional: the bridge's
mobile surface covers login/link/status/sales/backup when enabled; a
reference deployment may remove it after parity. Bridge Telegram pollers are
**not** part of the 6: add `+1` separate `python -m app.poller` process per
bot token at cutover (no port; the API image never starts one). A fresh
install may run zero pollers. A new install does not need Celery or Redis.

Legacy and operator-specific modules from the maintainer's private
deployment are not included in this public repo; they live in the
operator's private workspace.

The old `gregarious-motivation` service was removed (see history).

## Network and trust boundaries

Services discover each other through **env-configured URLs** (not hardcoded hostnames). The required connectivity is:

- `opencode` → `opencode-backup` via `BACKUP_URL` (snapshots, workspace state, link registry, artifacts).
- `opencode-panel` → `opencode-backup` via `BACKUP_URL` and → `opencode` link-helper via `HELPER_URL` (fallback `HELPER_PUBLIC_URL`); it reads browser status via `BROWSER_CDP_URL` and links to `BROWSER_PUBLIC_URL`.
- `bridge` → Postgres via `DATABASE_URL` (private `5432` only) and → the
  OpenCode server via `OPENCODE_URL`; its poller processes → Telegram API
  (`getUpdates` long-poll) and → Postgres offsets/history.
- `opencode-panel` → `bridge` sales summary via `SALES_API_URL` +
  `SALES_API_TOKEN`. The code default is `http://bridge:8080`; on the
  reference profile set it explicitly to the bridge's private URL after
  bridge is deployed (see Panel).
- Browser MCP/clients → browser CDP proxy via the configured CDP URL (`BROWSER_CDP_URL`) with `X-CDP-Token`.

### `OPENCODE_URL` topology and auth (one truth)

`OPENCODE_URL` is the base URL of the **OpenCode server itself** as reachable
**from the bridge container/process** — not the link-helper (`:8787`), not a
pairing URL, and not the panel. Pick the form that matches how your
`opencode` service actually runs, and verify it from the bridge network
(`GET {OPENCODE_URL}/api/info`; bridge `/ready` fails `503` until Postgres
ping **and** this call both pass):

- **Shipped `boot.sh` topology:** `boot.sh` runs `opencode service start`.
  That server binds loopback inside the `opencode` container
  (`127.0.0.1:49374` in the verified profile). A separate bridge container
  cannot reach that loopback. The default Docker profile therefore needs a
  **private reachability layer that this repo does not ship**: either an
  opt-in private bind/proxy inside the `opencode` container, or a direct
  private-server profile. Until you add one, the bridge `/ready` will stay
  `503`; the generic contract cannot pretend otherwise.
- **Direct private-server topology:** if your profile runs the OpenCode
  server itself on a private address reachable by DNS name from the bridge
  (for example a private listener on `0.0.0.0:4096`), use
  `OPENCODE_URL=http://opencode:4096` — the code default
  (`bridge/app/config.py`). The shipped `boot.sh` does not do this; that is
  a deployment decision, not a doc default.
- **Do not point the bridge at the public tunnel.** It exposes the admin API
  on the internet and the server password rotates with `service.json`; the
  tunnel is for clients/pairing, not for bridge-to-OpenCode.


Auth, bridge → OpenCode (`bridge/app/opencode.py`): if `OPENCODE_PASSWORD`
is set, the bridge sends HTTP Basic `opencode:<OPENCODE_PASSWORD>`; else if
`OPENCODE_TOKEN` is set, it sends `Authorization: Bearer <OPENCODE_TOKEN>`.
Password wins when both are set — set exactly one, matching how your
OpenCode server expects auth (password from the server's own config/secret
store on the host; never committed). `OPENCODE_TOKEN` on the bridge is a
client credential presented to OpenCode, not the `BACKUP_TOKEN`.

Public exposure is limited to the panel, the browser web UI, and the helper/OpenCode endpoint as needed for pairing. The CDP proxy (`:9223`) must remain **private-network only** and requires `X-CDP-Token`. TLS termination is required for any public endpoint.

## Portability contract

| Service | Build context | Exposed port(s) | Persistent volume (path, why) | Required envs (secret/non-secret) | Private egress to |
|---|---|---|---|---|---|
| `opencode` | `opencode/` | `8787` helper (private); OpenCode server (private listener/proxy per topology above) | `/root` — OpenCode state (`.local/share/opencode` SQLite/shell/repos/config/state), helper artifacts, boot marker | `BACKUP_TOKEN` (secret), `BACKUP_URL`; optional `RAILWAY_API_TOKEN` (reference profile MCP) and the server-side OpenCode auth secret matched by the bridge (`OPENCODE_PASSWORD` or `OPENCODE_TOKEN`) | `opencode-backup` |
| `opencode-backup` | `backup/` | `8080` (private) | `/data` — snapshot/archive/link/artifact SQLite + files | `BACKUP_TOKEN` (secret); `PORT`, `DATA_DIR`, retention vars | none (receives calls) |
| `opencode-panel` | `panel/` | `8080` (public, behind TLS) | none | `PANEL_CPF`,`PANEL_PASSWORD`,`PANEL_SECRET`,`BACKUP_TOKEN` (secrets); `BACKUP_URL`,`HELPER_URL`, optional `HELPER_PUBLIC_URL`,`BROWSER_CDP_URL`,`BROWSER_PUBLIC_URL`; `SALES_API_URL` (default `http://bridge:8080`),`SALES_API_TOKEN` | `opencode-backup`, opencode helper, browser CDP, bridge (sales) |
| `browser` | `browser/` | `9223` CDP (private), Selkies UI (public, behind TLS) | `/config` — browser profile/session state | `CDP_TOKEN` (secret; `BROWSER_CDP_TOKEN` fallback) + `BROWSER_INTERNAL_HOST` (private CDP rewrite host, default bare `browser`) + Selkies auth vars (`PASSWORD`/`CUSTOM_USER` as used by image) | none (receives calls) |
| `bridge` | `bridge/` | `8080` (private); poller processes have no port | none (external Postgres via `DATABASE_URL`) | `DATABASE_URL`,`INTERNAL_TOKEN`,`SALES_API_TOKEN`,`PANEL_SALES_TOKEN`,`OPENCODE_URL` + exactly one of `OPENCODE_PASSWORD`/`OPENCODE_TOKEN` (password wins if both set); poller processes additionally `TELEGRAM_BOT_TOKEN`,`BOT_SLUG`,`TELEGRAM_GROUP_ID`,`TELEGRAM_ALLOWED_USER_IDS` | Postgres, `opencode`, Telegram API (poller only) |
| Postgres | host-managed image/service | `5432` (private TCP only) | host-managed data volume (survives redeploys; included in host backup plan) | provisioned by host; `DATABASE_URL` is issued to bridge/pollers only | none (receives calls) |

Env names above reflect the code and the per-service example files (root
`.env.example` for shared must-match values; `opencode/`, `backup/`,
`bridge/`, `panel/`, `browser/` and `scripts/.env.example` for the rest);
bridge `/ready` only checks Postgres ping + OpenCode
`/api/info` — it does **not** check that `bridge/schema.sql` was applied or
that any `front`/`bot` row was seeded (see [deploy](deploy.md) step 0).

## Hosting it elsewhere

Any Docker-compatible host (VPS + Docker Compose, another PaaS, Kubernetes) can run this architecture if it provides:

- **Persistent volumes** mounted at the paths above (`/root`, `/data`, `/config`, Postgres data). Volume lifecycle must survive redeploys. Postgres must be provisioned, schema applied, and `front`/`bot` seeded before bridge is called ready-to-use (deploy step 0).
- **Private service discovery or equivalent env-based URLs.** Services must be able to reach each other by the URLs you set in env (private DNS, mesh, overlay network, or explicit host:port). No `.internal` hostname is required by application code.
- **TLS termination and routing** for public endpoints (panel, browser web UI, and helper/OpenCode only where needed). Keep CDP and Postgres private.
- **Ability to build/run the listed contexts/images** and run long-lived processes (OpenCode server/watchdog, bot polling). No Celery or Redis is needed. **Backup snapshots are scheduled externally** (host cron/systemd or OpenCode automations calling `scripts/backup.mjs` / `scripts/workspace-backup.mjs`); the repo ships no scheduler and `boot.sh` has no periodic loop.
- **Secret injection** via env/secret store (never committed files).

Changing host changes only the deployment profile (DNS names, volume provisioning, TLS/routing, scaling/sleep knobs, cost controls). It must not change service contracts or env semantics. Process sleep/scale-to-zero is a deployment-profile optimization (used by some PaaS profiles), not an architectural requirement; stateful services need always-on or carefully managed wake/restore behavior.

## Reference deployment: Railway

The original instance uses Railway as one reference profile. Names below are **profile values/defaults**, not architectural contracts.

| Generic requirement | Reference profile (Railway) satisfies it via |
|---|---|
| Private service discovery / stable service URLs | Private DNS `<service>.railway.internal`; set envs to those addresses (e.g. `BACKUP_URL=http://<backup-service>.railway.internal:8080`, `HELPER_URL=http://<opencode-service>.railway.internal:8787`, `BROWSER_CDP_URL=http://<browser-service>.railway.internal:9223`). Bridge/Postgres: `DATABASE_URL` points at the host-managed Postgres private address (`5432`, private only). For the shipped `boot.sh` topology, the OpenCode server is loopback-only; add a private bind/proxy and set `OPENCODE_URL=http://<opencode-service>:4096` (or the private listener you provide). **Do not use the public tunnel for the bridge.** |
| Persistent volumes | Volumes attached per service: `opencode-data`→`/root`, `opencode-backup-volume`→`/data`, `browser-volume`→`/config`, host-managed Postgres data. |
| Public HTTPS endpoints + TLS | Generated service domains (or custom domains) with platform TLS; expose only panel/browser/helper as needed. |
| Build/run + secrets + optional cost control | One service per build context (`opencode/`, `backup/`, `panel/`, `browser/`, `bridge/`) plus Postgres; env/secret injection via service variables; optional sleep/usage caps (see `docs/deploy.md`, `docs/cost.md`). |

## OpenCode (`opencode/`)

- `boot.sh`: `BACKUP_TOKEN` required; writes `/root/.opencode-backup-token` (600);
  writes a default MCP entry (`railway mcp local`, reference-profile) in `/root/.config/opencode/opencode.json` when missing (does not overwrite);
  first boot restores latest snapshot from `opencode-backup`, removes tunnel identity
  (`service.json`), marks `/root/.opencode-migration-v1`; fetches helpers `restore.mjs`,
  `backup.mjs`, `watchdog.sh` from the backup; starts the service; publishes base address + backup;
  republishes sessions; writes `/root/HANDOFF.md` when present in the image; starts the watchdog;
  then ends with `exec tail -f /dev/null`. **There is no 180s loop in `boot.sh`** and no periodic
  snapshot is run by boot: periodic DB/workspace snapshots are owned by an **external scheduler**
  the operator configures (host cron/systemd or OpenCode automations invoking
  `scripts/backup.mjs` / `scripts/workspace-backup.mjs`; a typical profile
  cadence is 15m DB / 1h workspace — a profile choice, not shipped scheduler code). On a fresh
  `opencode-backup` volume the backup image seeds the helper artifacts
  (`restore.mjs`, `backup.mjs`, `watchdog.sh`, `link-helper.mjs`) only if
  missing — see [deploy](deploy.md); if an older image is used, seed via
  the artifact endpoints or the first-boot `curl` fails.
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
`workspace_snapshots`, `kv`. Auth is **Bearer-only by default**
(`Authorization: Bearer ${BACKUP_TOKEN}`); `?token=` is rejected (`401`)
unless `ALLOW_QUERY_TOKEN=1` is set temporarily during a caller migration
(deprecated — tokens in URLs leak via logs/history; remove the flag once
callers send the header). The bridge applies the same rule: query tokens
are never accepted there either.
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

Sales summary wiring: the panel code default is
`SALES_API_URL=http://bridge:8080`. On the reference profile, set it
explicitly to the bridge's private URL (`SALES_API_URL=http://bridge:8080`
as a bare service name, or
`http://<bridge-service>.railway.internal:8080` on Railway) plus
`SALES_API_TOKEN` set to a value the bridge accepts for sales
(`SALES_API_TOKEN`/`PANEL_SALES_TOKEN` on the bridge; see
[deploy](deploy.md)). If the bridge is unreachable the sales card shows
empty/zero — that is expected, not a bridge bug.

## Browser (`browser/`)

`lscr.io/linuxserver/chromium` + Selkies. Chromium 136+ forces CDP on loopback `127.0.0.1:9222`.
CDP proxy `:9223` only on the private network. **CDP requires `X-CDP-Token`.** Template `cdp-proxy.conf`
keeps the literal placeholders `__CDP_TOKEN__` and `__CDP_HOST__`; s6 `svc-cdp-proxy-run` renders
`__CDP_TOKEN__` from `CDP_TOKEN` (fallback `BROWSER_CDP_TOKEN`) and `__CDP_HOST__` from `BROWSER_INTERNAL_HOST` (default: bare
service name `browser`; the reference profile sets its private DNS name) at runtime (does not print
the secret). The panel likewise reads `CDP_TOKEN` or `BROWSER_CDP_TOKEN`. There are no
`CDP_PROXY_PORT`/`CDP_UPSTREAM_PORT`/`CDP_PUBLIC_HOST` envs in the code — the proxy port is the
template's `:9223` and Chromium stays on loopback `:9222`; `BROWSER_INTERNAL_HOST` is only the
private host name rewritten into `ws://` URLs. `sub_filter` rewrites
`ws://127.0.0.1:9222`/`ws://localhost:9222` → `ws://<private-host>:9223`. Selkies login
via env (`PASSWORD`, `CUSTOM_USER`…). `browser-volume` `/config`. Run it **on demand**: stop the
deployment when idle (`scripts/browser-on-demand.sh stop`); the service, `/config` volume, and
public Selkies domain stay, so logins survive. Do not commit `CDP_TOKEN`. (The origin had
`X-CDP-Token` required but without enforcement in the proxy;
the template adds `if ($http_x_cdp_token != "__CDP_TOKEN__") return 403`.)

Two transports share the one Chromium, and they must not be confused:

- **Browse MCP** never uses `:9223`. A pinned browser extension inside Chromium issues
  `chrome.debugger` per tab and streams results over a relay WebSocket to a relay process in the
  `opencode` container (loopback `:19988`). Nearly every page tool gates on `chrome.debugger`
  attaching; the visual desktop is needed only by the human, never by the MCP.
- **CDP proxy `:9223`** serves Playwright/automation clients only, unchanged by any browser-image
  variant below.

### Selkies-only (L0), on demand

The shipped `browser/` image (call it **L0**) is a real Selkies desktop beside Chromium. Keep it:
the phone uses that desktop to clear login/captcha/passkey gates in the **same tab and profile**,
and the agent keeps full MCP/CDP parity. A lighter design (**L2**: headed Chromium under Xvfb
plus an on-demand noVNC/VNC sidecar) was evaluated and **rejected** — the phone UX is worse, and
it adds a second desktop stack to maintain without a duty win. No noVNC/VNC service, domain or
secret remains.

The cost lever is **duty**, not image size. Two L0-safe habits: (1) treat the relay as
**on-demand** — an `ensure` step before browser/MCP use starts it (identical to the keep-alive
guard `scripts/browse-relay-guard.sh`), and an opt-in, idle-gated `park` stops it so the browser
can sleep, with the guard kept as the one-line fallback; (2) wake the browser over the **private
network** (connect to the CDP URL and retry `/json/version`, bounded loop) — no public web-UI
probe, so wake is not pinned to the visual desktop.

Then run the browser **on demand**: `scripts/browser-on-demand.sh stop` removes the active
deployment only (service, `/config` volume and Selkies domain stay);
`scripts/browser-on-demand.sh start` rebuilds the same `browser/` stage when someone needs it;
`status` reports up/down. The `browser-idle-stop` automation stops it after ~30 min with no
busy/lent/handoff tab. Headless is not the default for logged-in sessions: it changes the
fingerprint (`HeadlessChrome` UA, software GL) and removes the human channel (`handoff`,
`demonstrate`, `show`).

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

Prerequisites the API does **not** self-provision: Postgres must exist,
`bridge/schema.sql` must be applied (`bridge/scripts/apply_schema.sh`), and
at least one `front` + `bot` row must be seeded (deploy step 0). `/ready`
only pings Postgres and OpenCode `/api/info`, so it can pass on an
unseeded database — verify `GET /v1/bots` (Bearer `INTERNAL_TOKEN`) lists
the seeded slug before treating the bridge as usable.

Notify/outbox is **store-and-forward only**: `POST /v1/notify` inserts an
`alert` row plus an `outbox` row (`topic=alert.notify`, deduped by
`dedupe_key`) in one transaction and returns `202`. **No consumer in this
repo reads or delivers outbox rows** (no Telegram/email fan-out from the
bridge); a future/external consumer must poll `outbox` where
`published_at IS NULL` and mark rows published. Do not expect alerts to be
delivered.

## Data & backups

Persistent OpenCode (SQLite + shell + config + state + HANDOFF); full tar.gz snapshots;
*state-only* workspace; link registry `kv`; artifacts. Off-host archiving
is operator-configured outside this repo (no archive service is shipped). **Secrets never in backups**: `.opencode-backup-token`,
`service.json`, `.env`, keys, `rclone.conf`, `hosts.yml` excluded; redaction. Do not restore
secrets blindly.

## MCPs

The host-platform MCP (`railway mcp local`) is reference-profile specific (see Reference deployment). Browser MCP (Playwright via CDP, configured by `BROWSER_CDP_URL` / the browser service's private CDP endpoint, header `X-CDP-Token`) is referenced in the setup; not included as code. Duplicates to clean up (P1). Do not commit tokens.
