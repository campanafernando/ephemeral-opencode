# OpenCode automation for backup-drive

> **Legacy/optional — not part of the default 6-service profile; see [docs/architecture.md §Services](../docs/architecture.md#services). The bridge owns the new bot/session contract; Celery/Redis/backup-drive are migration-only.**
>
> **Outdated plan — do not implement as the current default.** This file is an old design note. Corrections: (1) the repo ships **no scheduler** and `opencode/boot.sh` has no periodic loop — snapshots are scheduled externally (host cron/systemd or OpenCode automations calling `scripts/backup.mjs` for DB and `scripts/workspace-backup.mjs` for workspace state; reference cadence 15m DB / 1h workspace), not this file's daily `0 3 * * *` producer; (2) repo paths are `scripts/workspace-backup.mjs`, `backup/server.js` and `backup-drive/` — the `/root/...` and `/tmp/...` paths below are stale host paths from the original plan; (3) the `03:15`/`03:45` beat times are this legacy service's own `backup-drive/clocks.py` defaults, active only when `backup-drive` (Celery/Redis) is deployed.

Wires the **state-only producer**, this **backup-drive** service, and
**OpenCode** (model `opencode/big-pickle` as a *review operator*) together.
**No OAuth is run. No deploy is performed.** Secrets are referenced by name;
nothing secret is printed. This document is a plan; it does not itself create
live automations or call production.

Context recap:
- Workspace `/root/workspace`, **state-only** backups.
- Producer: `/root/.local/share/opencode/workspace-backup.mjs`
  (builds `workspace-state.tar.gz`, `POST`s to `opencode-backup` `/workspace`,
  `Authorization: Bearer $BACKUP_TOKEN`, `note=state-only`).
- Source service `opencode-backup` (`/tmp/backup-service-workspace/server.js`):
  `GET /workspace/snapshots`, `/workspace/latest`, `/workspace/:id`,
  `DELETE /workspace/:id`, `WORKSPACE_RETENTION`.
- This service `backup-drive` (`/tmp/backup-drive`): Celery + FastAPI +
  rclone Google Drive (`backups/workspace`).

---

## 1) Daily producer automation (state-only -> opencode-backup)

Run producer once per day. It POSTs a fresh state-only snapshot to
`opencode-backup`. Order it **before** backup-drive's `sync`/`archive`
schedules (backup-drive defaults: sync `15 3 * * *`, archive `45 3 * * *`;
run producer earlier, e.g. `0 3 * * *`).

### Option A — OpenCode automation (this harness)

```js
// tools.automation.create({ ... })  — DOCUMENTED, not executed here
{
  name: "daily-workspace-state-producer",
  trigger: { type: "cron", cron: "0 3 * * *", tz: "UTC" },   // or { type:"every", every:"24 hours" }
  action: {
    type: "shell",
    command: "node /root/.local/share/opencode/workspace-backup.mjs"
  }
  // env on the automation host (secrets, not in this file):
  //   WORKSPACE_ROOT=/root/workspace
  //   BACKUP_URL=http://opencode-backup:8080   (or internal URL)
  //   BACKUP_TOKEN=<secret>            // reads /root/.opencode-backup-token if unset
  //   WORKSPACE_MAX_BYTES=... etc.
}
```
OpenCode automation `prompt` variant (let the model run it + verify):
```js
{
  name: "daily-workspace-state-producer",
  trigger: { type: "cron", cron: "0 3 * * *", tz: "UTC" },
  action: {
    type: "prompt",
    prompt:
      "Run the daily state-only producer: `node /root/.local/share/opencode/workspace-backup.mjs`. " +
      "Workspace root /root/workspace. Do NOT modify any repo. On success, report snapshot id, " +
      "bytes, repos count, sha256 from the JSON output. On failure, show the error WITHOUT printing " +
      "BACKUP_TOKEN. Then POST-trigger backup-drive sync (see section 2) only if you have API_TOKEN."
  }
}
```
### Option B — system cron / systemd (equivalent)
```cron
0 3 * * *  WORKSPACE_ROOT=/root/workspace BACKUP_URL=http://opencode-backup:8080 \
           node /root/.local/share/opencode/workspace-backup.mjs >> /var/log/workspace-backup.log 2>&1
```

**Do not** let the producer run as a destructive agent; it only reads repos
and POSTs. `BACKUP_TOKEN` is a secret (`/root/.opencode-backup-token` or env).

---

## 2) Trigger archive via backup-drive API

backup-drive **Celery beat** already schedules `archive_old_workspace_state`
daily (`45 3 * * *`, `WORKSPACE_MAX_AGE_DAYS=7`, `WORKSPACE_RETENTION=14`).
You can also trigger on demand via API. API **only enqueues**; the worker
executes; source `DELETE` happens **only after verified Drive upload**; never
`latest`. No secrets in responses.

```bash
# safe dry-run first (selection only, no upload, no delete)
curl -sS -X POST "$BACKUP_DRIVE/api/tasks/archive_old_workspace_state/trigger" \
  -H "Authorization: Bearer $API_TOKEN" -H 'content-type: application/json' \
  -d '{"dry_run": true, "max_age_days": 7}'

# real run
curl -sS -X POST "$BACKUP_DRIVE/api/tasks/archive_old_workspace_state/trigger" \
  -H "Authorization: Bearer $API_TOKEN" -H 'content-type: application/json' \
  -d '{"max_age_days": 7, "retention": 14}'

# sync latest only
curl -sS -X POST "$BACKUP_DRIVE/api/tasks/sync_latest_state_to_drive/trigger" \
  -H "Authorization: Bearer $API_TOKEN"
```
- `Authorization: Bearer $API_TOKEN` required; `401` otherwise; `503` if
  `API_TOKEN` unset; `404` unknown task; `202` + `job_id` on success.
- Payload allow-listed; unknown keys ignored; can't smuggle a delete.
- Job result in Celery result backend / worker logs (secret-free).

---

## 3) OpenCode `big-pickle` as **review operator** (no direct destructive power)

Run OpenCode with model **`opencode/big-pickle`** as an operator that
*reviews*, *reports*, and *requests* — it does **not** have destructive
capability over backups.

```bash
opencode run --model opencode/big-pickle "$(cat <<'PROMPT'
You are a REVIEW OPERATOR for backup-drive. You have NO destructive power.
Goals: confirm daily producer ran; confirm opencode-backup has a fresh
latest snapshot; confirm backup-drive synced + archived; flag anomalies.
Rules:
- READ-ONLY on opencode-backup and Drive. Never call DELETE. Never delete source.
- You MAY call backup-drive read endpoints: /health /ready /api/providers /api/schedules /api/tasks.
- You MAY trigger backup-drive tasks via POST /api/tasks/{name}/trigger with Bearer API_TOKEN,
  ALWAYS first with {"dry_run": true}. You may NOT delete snapshots, purge Drive, change retention,
  or pass keys outside the allow-list. Source removal happens ONLY inside the verified task.
- You do NOT have BACKUP_TOKEN (source admin), rclone credentials, or RCLONE_CONFIG_DRIVE_*; don't ask to print secrets.
- On any failure: stop, summarize evidence (no secrets), recommend a human action; do not retry destructively.
Output: concise review + what you triggered + recommended human next step.
PROMPT
)"
```

### Why this operator is safe ("sem poder destrutivo direto")
- backup-drive API exposes **no source-DELETE**; only read endpoints + a
  **single trigger** for two **safe-by-design** tasks; unknown keys dropped.
- Source `DELETE /workspace/:id` is issued **only** by
  `archive_old_workspace_state`, **after** SHA-256+size verified Drive
  upload; **never `latest`**; server `409` backstop; not reachable by the
  operator.
- **Dry-run first** (`dry_run=true`): selection-only, no upload/no delete.
- Separate credentials: review agent needs only `API_TOKEN` for trigger;
  **not** `BACKUP_TOKEN`, **not** rclone/Drive secrets, **not** source admin.
- **Human in the loop**: operator recommends; human owns `API_TOKEN`, rclone
  setup, retention changes, and any manual cleanup. Prefer splitting beat /
  worker / API and giving the operator read-only + trigger scope.
- No secrets printed; `core.redact`; logs secret-free.

### Suggested daily operator schedule (documented, not created)
```js
{
  name: "backup-drive-review-operator",
  trigger: { type: "cron", cron: "50 3 * * *", tz: "UTC" },   // after sync + archive
  action: {
    type: "prompt",
    prompt:
      "As opencode/big-pickle REVIEW OPERATOR (no destructive power): check producer + opencode-backup latest + " +
      "backup-drive /ready /api/providers; verify a sync + archive job for today exists in results/logs; " +
      "report anomalies; DO NOT trigger anything destructive; DO NOT print secrets."
  }
}
```

---

## Wiring summary
```
cron/OpenCode automation (daily 03:00)
   -> node workspace-backup.mjs -> POST opencode-backup /workspace (state-only)
backup-drive beat (03:15 sync, 03:45 archive)  +  optional API trigger
   -> Celery worker -> tasks.* -> opencode-backup (read/verified-delete-after-archive)
   -> rclone -> Google Drive "backups/workspace"  (latest + archive; never delete latest)
OpenCode big-pickle review operator (after; read-only + safe trigger + dry-run; no secrets; human approves)
```

No OAuth performed; no deploy performed; source server unmodified.
