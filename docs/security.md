# Security

## Principles

- **Never commit secrets.** This repository is a recipe; real values live in
  the host secret store. `.env`/`.env.*` are gitignored (except
  `.env.example`); placeholders use `<...>`. Scan before committing.
- **Do not copy** `distributed-config`, repositories containing PEM/AWS keys,
  `PROJECTS.md`, instance handoffs with personal data, `service.json`,
  `rclone.conf`, `hosts.yml`, databases, or backups.
- **Sanitize** personal e-mails, CPF, passwords, real tokens, cloud token
  prefixes, PEM keys, a real `X-CDP-Token` value, personal identifiers, and
  unnecessary domains/IDs. Public domains may stay as examples without
  credentials. `__CDP_TOKEN__` stays a placeholder.
- **Permissions** (runtime): `/root` 711; tokens 600; config 700;
  `/root/.opencode-backup-token` 600; `service.json` removed; `.env` 600;
  `rclone.conf` 600. Do not delete `/root/.local/share/opencode`; do not move
  server data.
- **Do not print secrets** in logs/HTML/QR; redact at the source; logs carry
  type/status only.
- **Do not change production** without authorization; no automatic pushes;
  never rewrite `.git`/origins.

## Secrets (names only; never values in the repo)

`RAILWAY_API_TOKEN`, `BACKUP_TOKEN`, `CDP_TOKEN`/`X-CDP-Token`,
`BROWSER_CDP_TOKEN`, `PANEL_CPF`, `PANEL_PASSWORD`, `PANEL_SECRET`,
`BROWSER_PASSWORD` (panel-side only; never rendered), `OPENCODE_TOKEN`
(OpenCode OAuth), `OPENCODE_PASSWORD`, `DATABASE_URL` (bridge/poller
Postgres), `INTERNAL_TOKEN`, `SALES_API_TOKEN`, `PANEL_SALES_TOKEN`,
`ADMIN_TOKEN`, `TELEGRAM_BOT_TOKEN`, user `gh` token, SSH keys,
`*.pem`, `*.key`, `*.p12`, `*.pfx`, `service.json`, `rclone.conf`,
`hosts.yml`, `.opencode-backup-token`, AWS keys. See `.env.example`,
`docs/handoff-template.md`, and `AGENTS.md`.

## What the services already do

- **backup.mjs**: excludes `.opencode-backup-token` and `service.json` from the
  tar; the token comes from env/file and is never packed; the token file is
  read for auth; never restore secrets blindly.
- **workspace-backup.mjs**: redacts `AKIA[0-9A-Z]{16}`, PEM,
  `gh[pousr]_…`, `xox…`; excludes `.env`, keys, `id_rsa/ed25519/ecdsa`,
  `*.pem/key/p12/pfx/jks`, `credentials`/`secrets`/`tokens`,
  `.opencode-backup-token`, `hosts.yml`; heavy files excluded; state-only;
  never copies `.git`.
- **redaction (backup scripts)**: `workspace-backup.mjs` redacts known secret
  patterns (see the bullet above); secrets only via env; never log env values.
- **panel**: `BACKUP_TOKEN`/password never in HTML/JS; backend-only; HMAC
  `compare_digest`; CSRF `X-Requested-With`; secure headers; `Secure` cookie;
  QR only http/https. `PANEL_TRUST_X_FORWARDED_FOR=1` only behind a known proxy
  (Railway edge); by default the limiter uses the socket IP. `BROWSER_PASSWORD`
  is read server-side only and never rendered — the card says "configured in
  the host". Session nonce per login; logout revokes in memory (lost on
  restart).
- **bridge (API)**: Bearer-only (`bridge/app/auth.py`); `?token=` rejected.
  Internal routes require `INTERNAL_TOKEN` (min. 32 chars). Sales routes accept
  `INTERNAL_TOKEN`, `SALES_API_TOKEN`, `BACKUP_TOKEN`, or `PANEL_SALES_TOKEN`
  (`bridge/app/config.py`). Admin: `ADMIN_TOKEN`; without it, fallback to
  `INTERNAL_TOKEN` — prefer a dedicated `ADMIN_TOKEN`. `OPENCODE_TOKEN`/
  `OPENCODE_PASSWORD` are only for calling OpenCode; never log them.
- **poller**: separate process (`python -m app.poller`); the API never starts
  it. Requires `DATABASE_URL`, `INTERNAL_TOKEN`, `TELEGRAM_BOT_TOKEN`,
  `BOT_SLUG`. Offset persisted in `bot_poll_offsets`; Telegram 409 → backoff
  (10s on conflict). It answers only the configured group + allowlist;
  history is pruned (20 messages / 7 days by default).
- **panel (sales)**: `SALES_API_TOKEN` server-side only (fallback
  `BACKUP_TOKEN`). `SALES_DB_PATH` is read locally when the file exists;
  otherwise the panel proxies to `SALES_API_URL` (code default
  `http://bridge:8080`; on the reference profile point it explicitly at the
  bridge's private URL).
- **browser + panel**: CDP `:9223` private network only; requires
  `X-CDP-Token` == `CDP_TOKEN` (the panel sends the same value);
  `__CDP_TOKEN__` is a placeholder rendered at runtime; no real secret in the
  template. Chromium stays on loopback `:9222`.
- **opencode-backup**: `Bearer ${BACKUP_TOKEN}`; public `GET /health` carries
  no secrets; the token is never packed into snapshots.
- **`__CDP_TOKEN__`**: literal placeholder in `browser/cdp-proxy.conf`; never
  replace it with a real value in the repo; the value comes from `CDP_TOKEN` at
  runtime.

## Secret scan

Before committing (`gitleaks`/`trufflehog` or `grep -rInE`), check:

```
# real tokens: cloud prefixes + body; e.g. `AKIA[0-9A-Z]{16}`,
# `gho_`/`ghp_`/`ghs_`/`ghu_`/`glpat-` + body, `rlwy_` + body, `xox[baprs]-` + body,
# `gh[pousr]_[A-Za-z0-9_]{20,}`, `xox[baprs]-[A-Za-z0-9-]{10,}`
# PEM key: `BEGIN\s+(RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE KEY` ... `END ... PRIVATE KEY`
# `X-CDP-Token` followed by `:`/`=`/space + real value (placeholder __CDP_TOKEN__ is fine)
# sensitive personal identifiers; CPF heuristic `\b[0-9]{11}\b`
[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}   # personal e-mails
(^|/)\.env$
(^|/)service\.json$
(^|/)rclone\.conf$
(^|/)hosts\.yml$
(^|/)\.opencode-backup-token$
```

CAUTION: do not commit `PROJECTS.md`, instance handoffs, `distributed-config`,
`*.pem`, `*.key`, `__pycache__`, `.venv`, `.pytest_cache`, `node_modules`,
`*.db`, `*.log`, `backups/`, `snapshots/`, `artifacts/`. See `.gitignore`.

## Rotation (P1; manual)

Safe order: generate the new value → update every caller and the service →
restart → revoke the old value. Never commit the new value.

- **Bridge tokens**: `INTERNAL_TOKEN` (≥32 chars; internal callers + poller),
  `SALES_API_TOKEN`/`PANEL_SALES_TOKEN` (bridge + panel `SALES_API_TOKEN`),
  `ADMIN_TOKEN` (bridge admin; without it `INTERNAL_TOKEN` applies).
- **`DATABASE_URL`**: rotate the Postgres password and update bridge + poller.
- **`TELEGRAM_BOT_TOKEN`**: revoke and reissue in BotFather; update the poller.
- **`OPENCODE_TOKEN`/`OPENCODE_PASSWORD`**: rotate on the `opencode` service and
  in the bridge/poller env.
- **`CDP_TOKEN`/`BROWSER_CDP_TOKEN`**: rotate both sides together (browser +
  panel).
- `BACKUP_TOKEN`, OpenCode OAuth, `PANEL_SECRET` (invalidates every panel
  session), `PANEL_PASSWORD`, Google/X password, `gh`, SSH, AWS/EC2 from
  `distributed-config` (not copied). Regenerate `service.json`; never commit
  it. Clean local secrets/logs; 600/700. Duplicate MCPs restart in a controlled
  window outside active work.

## Residual risk

- `__CDP_TOKEN__` is a placeholder; security depends on a strong `CDP_TOKEN` +
  private network.
- `BROWSER_PASSWORD` is never rendered by the panel (server-side read only);
  the card says "configured in the host (not shown)". Recover the value from the
  host console; never commit it.
- The maintainer's legacy/personal modules are not part of this public repo;
  off-host archive credentials belong to the operator and stay outside it.
- The `/link` registry stores the server's durable address; `/auth/connect/<code>`
  pairing codes are one-time, expire in ~5 minutes, and never replace the
  durable address. `?token=` on the registry `/link?redirect=1` exposes
  `BACKUP_TOKEN` in queries/logs; prefer the `Bearer` header. The bridge rejects
  `?token=` (Bearer-only). Never commit.
- `workspace-backup` redacts known patterns but does not guarantee the absence
  of secrets in patches/untracked files; review; never restore blindly.
  `distributed-config` is excluded.
- Without `BACKUP_TOKEN`, services do not start. Without `INTERNAL_TOKEN`, the
  bridge does not start.
