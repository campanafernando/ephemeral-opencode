# Configuration

This repository uses **one env file per service boundary**, with a small root
file for values that must match across services. The goal is that a name is
documented where it is read, and a secret is defined once.

## File map

| File | Scope |
|---|---|
| `.env.example` (root) | cross-service must-match secrets + pointers |
| `opencode/.env.example` | `opencode` service: backup URL/token, link-helper, lean/router flags |
| `backup/.env.example` | `opencode-backup`: token, port, data dir, retention |
| `bridge/.env.example` | bridge API + Telegram poller: Postgres, auth, sales, OpenCode, bot |
| `panel/.env.example` | optional panel: `PANEL_*`, backup/helper/browser, sales, CDP |
| `browser/.env.example` | browser: CDP token/host, upstream Selkies vars |
| `scripts/.env.example` | operator scripts: backup/restore, prune, sessions, browser guard/on-demand, deploy runner |

Copy the root file to `.env` for shared values, and the relevant service
examples to their service envs (or set the same names in the host secret
store). `.env` is gitignored; never commit real values.

## Required values (fail-fast)

| Service | Required | Notes |
|---|---|---|
| `opencode` | `BACKUP_TOKEN` | `boot.sh` exits without it; `BACKUP_URL` has a default |
| `opencode-backup` | `BACKUP_TOKEN` | server exits without it; `PORT`/`DATA_DIR` have defaults |
| `bridge` | `DATABASE_URL`, `INTERNAL_TOKEN` | `INTERNAL_TOKEN` ≥32 chars; `/ready` also needs Postgres + OpenCode |
| poller | `TELEGRAM_BOT_TOKEN`, `BOT_SLUG` | one process per token; group/allowlist should be set |
| `opencode-panel` (optional) | `PANEL_CPF`, `PANEL_PASSWORD`, `PANEL_SECRET`, `BACKUP_TOKEN` | login 503 without the first three; data routes 502 without backup token |
| `browser` | `CDP_TOKEN` (or `BROWSER_CDP_TOKEN`), Selkies `PASSWORD` | CDP proxy waits for a token; `BROWSER_INTERNAL_HOST` defaults to `browser` |

`bridge` creation does not seed `front`/`bot` rows. An empty database passes
`/ready` but serves no bots; apply `bridge/schema.sql` and seed the rows before
declaring cutover. See [deploy.md](deploy.md) step 0.

## Shared secrets

These values must match on both sides:

- `BACKUP_TOKEN` — `opencode`, `opencode-backup`, optional panel.
- `CDP_TOKEN` (fallback `BROWSER_CDP_TOKEN`) — browser proxy and panel.
- `SALES_API_TOKEN` / `PANEL_SALES_TOKEN` — panel sender and bridge acceptor
  (the bridge also accepts `BACKUP_TOKEN`/`INTERNAL_TOKEN` on sales routes).
- `OPENCODE_PASSWORD` or `OPENCODE_TOKEN` — bridge → OpenCode; password wins.

Generate secrets with `openssl rand -hex 32` (or the provider's generator) and
store them in the host secret store. Placeholders in the examples are not
credentials. See [security.md](security.md) for rotation and redaction rules.

## Optional and profile values

- `opencode`: `OPENCODE_LEAN_PROFILE`, `OPENCODE_ROUTER_ONLY`,
  `OPENCODE_DISABLE_LINK_HELPER`, `OPENCODE_SERVER_PORT`, backup cadence/keep.
  See [deployment-profiles.md](deployment-profiles.md) and
  [opencode/README.md](../opencode/README.md).
- `browser`: run on demand (`scripts/browser-on-demand.sh`); service, volume,
  and Selkies domain stay across stop/start.
- `panel`: optional; the bridge mobile surface covers login/link/status/sales
  when enabled. The reference profile may remove it after parity.
- `bridge`: `SALES_WEBHOOK_ENABLED` is off by default; each platform needs its
  `<PLATFORM>_WEBHOOK_SECRET`.

## Validation

`scripts/check-env-examples.sh` (run by `scripts/check.sh`) fails when a
Python/JS code-read env name is missing from every `.env.example`. Add new
names to the owning service example, or to the script's allowlist only when the
name is platform/image-internal.
