# `opencode` service — core, optional pieces, and profiles

This directory holds the `opencode` build context: `Dockerfile`, `boot.sh`,
and the shipped config defaults (`opencode.default.json`, plus the lean
profile's `opencode.lean.json`). State lives on the `opencode-data` volume
mounted at `/root`. See the top-level [README](../README.md) for the
6-service shape and [docs/deploy.md](../docs/deploy.md) for the generic
deploy contract; this file covers only what runs inside this container.

## What runs here

| Piece | Role | Class |
|---|---|---|
| OpenCode server (`opencode service start`) | v2 API + web server + tunnel/pairing + automation scheduler + MCP client + PTY client, in one process | **Core** — it is the service |
| PTY daemon | Shell/PTY backend for tool calls | Core for shell tools |
| SQLite state on the volume | Sessions, history, automations | Core (durable) |
| Browse MCP (`browse mcp`) + browse relay (`browse serve`) | Browser automation against the `browser` service | **Resident by design** — the browser is the main front; keep it in every profile below |
| Host-platform MCP (reference profile: `railway mcp local`) | Manage the hosting platform from inside a session | Optional — one process **per session**, never reclaimed while the session idles; the main avoidable always-on cost |
| Link/pairing helper (`:8787`) | Mints one-time pairing codes for the panel | Optional — only needed while the panel exists |
| Watchdog (fetched `watchdog.sh`) | Restarts the service only after repeated failed health probes | Optional resilience; probe style depends on profile (below) |
| Panel (`opencode-panel`, separate service) | Login, pairing link/QR, status, browser card | Optional UI — separate service, not part of this image |

There is no TUI, no separate web-UI process, and no session-bridge process
in the default runtime: the tunnel and web UI live inside the server
process, so leaving the UI unused costs no extra memory.

### Browse stays resident

Do not remove the browse MCP entry or stop the relay in the lean profile.
Browser automation is the primary front door of this setup; the saving from
dropping it (~tens of MB) is small next to the per-session platform MCPs,
and losing it breaks the main workflow. The relay guard
(`scripts/browse-relay-guard.sh`) remains an operator-owned automation:
boot does not start or stop the relay in any profile.

## Profiles

### P1 — Lean always-on (recommended starting profile)

Same usability as the default, trimmed. Enabled only by env, in a
controlled window:

- **Host-platform MCP disabled** (`mcp.railway.enabled: false` in the lean
  config). Use the platform CLI/API from a session when needed instead of a
  resident per-session MCP process.
- **Browse MCP kept enabled** (`browse mcp`), relay untouched.
- **Link helper kept** unless `OPENCODE_DISABLE_LINK_HELPER=1` is set — and
  that flag belongs to the panel-removal window only. With the helper off,
  mint pairing codes with `opencode pair` (or your wrapper).
- **Watchdog via curl**: `curl http://127.0.0.1:<port>/api/info` every 60 s
  instead of spawning a full CLI process every 20 s. Same semantics: after
  3 failed probes it restarts the service only if `service status` reports
  it down; a running-but-unhealthy service is logged, not restarted.
- **`update: "disable"`, `share: "disabled"`** in config, plus
  `OPENCODE_DISABLE_AUTOUPDATE=1` / `DISABLE_TELEMETRY=1` at boot. Updates
  stay manual and gated (backup → window → deploy → verify).
- **DB backup hourly** instead of every 15 minutes (operator automation;
  see below), 3 local backups kept.
- **Memory guardrail**: a host-dashboard cap of ~3 GB for this service (see
  [docs/cost.md](../docs/cost.md)). It is a cap, not an allocation: size the
  service near its measured idle (~1 GB) and let the cap bound spikes. A
  heavy session can still OOM above the cap.

With the flag off (`OPENCODE_LEAN_PROFILE` unset or `0`) the shipped
behaviour is unchanged byte for byte: default config, legacy watchdog
probe, operator-set backup cadence, link helper on.

### P2 — Sleepy server behind a thin gateway (future)

The server sleeps when idle; an always-on thin gateway owns the durable
public link, webhook ingestion, alerts, and the wake path. Cheapest
always-on option, but it is a wrapper project, not a toggle: the tunnel
identity and the in-process automation scheduler must move to the gateway,
the server needs a private listener the gateway can reach (the shipped
boot binds loopback only), and clients must tolerate a cold start
(estimate: 30–90 s, first request may 502) plus SSE reconnects. Do P1
first and measure; only then consider P2.

### P3 — On-demand only (aggressive)

Gateway and bridge own all automations; the server wakes only for a prompt.
Lowest cost, highest functional loss: no scheduled runs while asleep, every
use is cold. Not recommended as a starting point.

## Lean env names (names only; values in the host secret store)

| Name | Default | Lean value / note |
|---|---|---|
| `OPENCODE_LEAN_PROFILE` | `0` | `1` enables the whole profile |
| `OPENCODE_DISABLE_LINK_HELPER` | `0` | `1` only in the panel-removal window |
| `OPENCODE_SERVER_PORT` | `49374` | Loopback port probed by the lean watchdog; confirm from `opencode service status` |
| `OPENCODE_DB_BACKUP_INTERVAL_MIN` | — | `60` under lean (operator automation cadence) |
| `OPENCODE_BACKUP_KEEP_LOCAL` | `1` | `3` under lean |
| `OPENCODE_LEAN_MEMORY_CAP_GB` | — | `3` — host dashboard guardrail, not enforced in-container |
| `OPENCODE_ROUTER_ONLY` | `0` | `1` = warn logs + no autoupdate/telemetry (also exported by lean) |

Full list with comments: [`.env.example`](.env.example) in this directory
(shared must-match values in the root `.env.example`).

## Config files and boot behaviour

- Fresh volume, lean off: `opencode.default.json` is copied to the volume
  config (host-platform MCP on).
- Fresh volume, lean on: `opencode.lean.json` is copied instead
  (host-platform MCP off, browse on, update/share off).
- Existing volume, lean on: boot patches the volume config in place —
  disables the host-platform MCP, sets update/share off, and adds a plain
  `browse mcp` entry **only if none exists**. An existing browse entry
  (custom wrapper command included) is preserved untouched. The pre-patch
  copy is kept next to the config as `opencode.json.lean-backup`.
- Existing volume, lean off: the volume config is never mutated by boot.
- `OPENCODE_BOOT_PLAN_ONLY=1` prints the effective plan (lean on/off,
  watchdog mode, link-helper state, backup cadence, memory cap) and exits
  without secrets, network, or service start. Run it before every lean
  window.

Build option: `--build-arg OPENCODE_ROUTER_ONLY=1` minifies the image
(removes unused CLI variants; the binary is verified at build time). It is
opt-in and independent of the runtime lean flag; pair the runtime
`OPENCODE_ROUTER_ONLY=1` env with it only after staging verification.

## Backup cadence

This repo ships no scheduler: periodic snapshots run through host cron or
OpenCode automations invoking `scripts/backup.mjs` (DB) and
`scripts/workspace-backup.mjs` (workspace). Typical default profile:
15 min DB / 1 h workspace. **Lean changes the DB cadence to 60 min** — a
worse recovery-point objective in exchange for less snapshot churn (each
snapshot is tens of MB of mostly private-network traffic plus a
`VACUUM INTO`); the workspace cadence stays hourly. Boot does not edit the
automation definitions: update the DB automation in the same window, and
verify new snapshots actually appear in `opencode-backup`.

## Pruning

`scripts/prune-opencode.sh` is dry-run by default: volume sizes, the
read-only `session-hygiene` report, the `session-retention` dry-run, and
the list of excess local backup tarballs. Deletion requires both `--apply`
and `OPENCODE_PRUNE_APPLY=1`, and still only does two things: retention
deletions through `session-retention.mjs` (its own guards: protected
current session, no busy/suspended/protected subtrees, refuses non-default
DBs) and removal of the oldest local tarballs beyond the keep count. It
never VACUUMs the live DB, restarts the service, or touches the browser
profile, tunnel identity, or config. Archive/export decisions stay with
`session-hygiene.mjs --export/--archive` (plan-only) in a human-approved
window.

## Deploy / rollback (lean window)

1. Verify a fresh snapshot exists in `opencode-backup` (and, if you keep
   off-host archives, that the latest one is complete). Note the current
   durable address from `/api/info` and the session count.
2. Dry-run the plan: `OPENCODE_BOOT_PLAN_ONLY=1` with the exact envs you
   intend to set.
3. In a quiet window (no running prompts), set the lean envs on the
   `opencode` service and update the DB backup automation to 60 min.
   Set the ~3 GB dashboard memory cap in the same window — one change at
   a time is ideal; if combined, verify immediately after.
4. Restart/redeploy only this service, then verify: same durable address
   and login, sessions not lower, browse tools work (relay connected),
   panel 200 (while the panel still exists), watchdog log shows the curl
   probe, and a manual backup succeeds. Watch memory for the first heavy
   sessions — the cap can OOM a session that spikes past it.
5. Rollback: unset `OPENCODE_LEAN_PROFILE` (and
   `OPENCODE_DISABLE_LINK_HELPER` if set), redeploy this service. Boot
   stops patching the config; if the config itself must be reverted, copy
   `opencode.json.lean-backup` back in the same window. Snapshots taken
   under either profile restore the same way.

## Validation

```sh
OPENCODE_BOOT_PLAN_ONLY=1 bash opencode/boot.sh   # default plan
OPENCODE_LEAN_PROFILE=1 OPENCODE_BOOT_PLAN_ONLY=1 bash opencode/boot.sh
bash scripts/prune-opencode.sh                    # prune dry-run report
bash scripts/check.sh                             # canonical suite (panel + bridge)
```

See [docs/validation.md](../docs/validation.md). Nothing here starts
production services during checks.
