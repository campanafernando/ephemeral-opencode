# Cost

Target: ~US$ 20/month. Cap it in the host dashboard. No GPU. Everything runs
on the profile host (reference: Railway); off-host archiving belongs to the
operator, outside this repo. The browser runs on demand (stop/start); the
optional panel can sleep. This repo adds no cost and does not deploy. Numbers
below are suggested sizing, not an invoice. The profile is **6 services
(panel optional) + 1 poller process per token**.

## Services and resources (suggested default)

| Service | Memory | CPU | Sleep | Disk/volume | Notes |
|---|---|---|---|---|---|
| `opencode` | 1 GB | ~0.5 | no | `opencode-data` (e.g. 5 GB) | persistent; 3 local snapshots |
| Postgres (managed) | provider plan | — | no | included in the plan | schema in `bridge/schema.sql`; access via `DATABASE_URL` |
| `bridge` | 256 MB | ~0.25 | no | — | API; PG pool 1–5 (`PG_POOL_MIN`/`PG_POOL_MAX`) |
| poller (`bridge` process) | 128–256 MB | ~0.25 | no | — | 1 per bot/token; 25s long-poll; no Celery/Redis |
| `opencode-backup` | 256 MB | ~0.25 | no | `opencode-backup-volume` 5 GB | retention 100 + workspace 14; `*.db` |
| `opencode-panel` (optional) | 256 MB | ~0.25 | yes (serverless) | — | login/link/QR/status; removable after mobile-bridge parity (the reference profile removed it) |
| `browser` | 2 GB | ~0.5–1 | on-demand (stop/start) | `browser-volume` | Chromium + Selkies; keep it only while in use |

No Redis/Celery in the default profile: the poller (`python -m app.poller`,
a separate process; the API never starts it) long-polls the Telegram API
directly — 25s timeout (`TELEGRAM_POLL_TIMEOUT_S`), 10s backoff on a 409
conflict, offset persisted in Postgres. Its cost is essentially the idle
process; never scale 2 pollers for the same token (the second sits in 409
backoff).

P1: apply in the dashboard — usage **soft 15 / hard 20**; `opencode` 1 GB;
`browser` 2 GB; `bridge`/`opencode-backup` 256 MB (optional panel 256 MB);
poller 128–256 MB; Postgres on the smallest plan that fits the cap. Total
limit ~US$ 20/month.

**Browser on-demand:** the `browser` is the most expensive item per awake hour.
Instead of 24/7, `scripts/browser-on-demand.sh stop` removes only the active
deployment (the service, `/config` volume, and Selkies domain stay) and
`start` rebuilds the same stage when someone needs it. An optional
`browser-idle-stop` automation (reference: zero tabs for ~60 minutes) only
stops when no tab is busy/lent/handoff. Duty of 2–4 h/day (~8–17%) lands
around US$ 5–10/month at reference rates; 24/7 costs several times that.
Selkies (L0) is kept — noVNC/VNC was rejected.

## Lean profile (P1) — usage ranges, not an invoice

Generic ranges estimated with the reference profile's unit prices
(RAM ~US$ 10/GB-month · CPU ~US$ 20/vCPU-month · egress ~US$ 0.05/GB · volume
~US$ 0.15/GB-month). On hosts with a different price card, use the formula:
add `average RAM (GB) × 10 + average CPU (vCPU) × 20 + public egress × 0.05`.
Numbers below are sizing estimates, not a measurement of any instance.

Where the cost lives in the always-on `opencode` service (~2/3 to 3/4 is RAM):

- Idle server ~0.9–1.2 GB (floor ~US$ 11–12/month for the service alone, with
  low CPU, small egress, and a few GB of volume);
- each per-session MCP adds tens of MB permanently — several concurrent
  sessions mean hundreds of MB with nobody using them. Turning off the
  platform MCP in the lean profile is the largest single cut;
- the resident browse MCP + relay cost little (tens of MB): keep them; the
  browser is the main front;
- a watchdog that spawns a full CLI process every 20s costs continuous CPU;
  a `curl` probe every 60s removes that;
- a DB snapshot every 15 min generates tens of GB/month of traffic (usually
  free on a private network); hourly reduces CPU and churn at the cost of a
  worse RPO;
- heavy sessions spike memory well above idle: the ~3 GB lean cap is a
  guardrail against unbounded growth, not an allocation — a session that goes
  past the cap dies by OOM.

For the `opencode` service alone, at reference rates: **P1 lean always-on
~US$ 12–19/month**; P2 sleepable behind a thin gateway ~US$ 5.5–9/month (cold
start and loss of in-process cron — future project, see
[opencode/README.md](../opencode/README.md)); P3 on-demand ~US$ 3.5–5/month.
The project total also depends on the `browser` duty (separate, on-demand) and
the other services — add the ranges; do not copy a single total. Profile and
env details: [opencode/README.md](../opencode/README.md) and
[docs/deploy.md](deploy.md) (lean section).

## What reduces cost

- **On-demand/sleep** on the `browser` (stop/start; service/volume/domain stay)
  and the optional panel (serverless); `opencode` must stay persistent.
- **State-only backups**: workspace *manifest + diffs + small untracked*, no
  `.git`/binaries; cap `WORKSPACE_MAX_BYTES` 100MB; `MAX_*`; do not copy media;
  `.gitignore` in repos. OpenCode snapshot `VACUUM INTO`, retention 100
  local+remote; 3 local.
- **Retention**: `BACKUP_RETENTION=100`; `WORKSPACE_RETENTION=14` (recommended;
  the code default is 100) applied by the backup service and configured at the
  source that produces the state. Off-host archiving (if any) belongs to the
  operator, outside this repo.
- **Cadence**: OpenCode backup ~3–5 min (link) + snapshot; workspace hourly
  (producer). Poller: continuous long-poll, no queue or broker.
- **Slim images**: `node:22-slim`, `python:3.12-slim`, `no-cache`.
  `node_modules`/`.venv` not versioned.
- **Memory/volumes** per the table; `browser` is larger (Chromium); the
  `opencode` DB can grow — monitor the volume; `VACUUM INTO`; prune
  `shell`/`tool-output`.
- **Duplicate MCPs** cleaned up in P1 reduce restarts; the local platform MCP
  has no external cost.
- **Off-host archive cost**: state-only is small; no public egress if the
  destination is private. No extra object storage (evaluate in P2).

## What to cut if it overruns

- Reduce `browser` memory to 1 GB (with on-demand), `opencode` to 512MB if it
  fits.
- Reduce backup/sync/archive frequency; `WORKSPACE_RETENTION`↓;
  `BACKUP_RETENTION`↓.
- Sleep the optional panel; remove it after mobile-bridge parity; scale the
  poller to 0 only if the bot is unused; never 2 pollers for the same token.
- `P2`: merge the panel into `opencode`; object storage instead of a volume;
  no `browser` when unused; managed Postgres on the smallest plan.

## Cap and observability

Cap US$ 20; host logs (`railway logs` on the reference); `GET /health`;
`GET /api/status`; snapshot counts; backup.log; watchdog. No secrets in logs.
Do not start production in tests. See `docs/deploy.md`, `docs/security.md`.
The operational P1 is not implemented by this repo.
