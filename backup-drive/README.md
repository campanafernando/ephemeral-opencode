# backup-drive

> **Legacy/optional — not part of the default 6-service profile; see [docs/architecture.md §Services](../docs/architecture.md#services). The bridge owns the new bot/session contract; Celery/Redis/backup-drive are migration-only.**
>
> Default backup is `backup/` (`opencode-backup`) driven by an **external scheduler** (host cron/systemd or OpenCode automations invoking `scripts/backup.mjs` / `scripts/workspace-backup.mjs`; reference cadence 15m DB / 1h workspace — a profile choice, not shipped code). The Celery beat schedules below (`15 3 * * *` sync, `45 3 * * *` archive) run only if you deploy this legacy service.

Pluggable, **state-only** backup microservice.

Copies workspace state backups (git manifest, diffs, small untracked files,
stashes, refs — **not** full source, no `.git`, no tracked binaries, no
secrets) produced by `workspace-backup.mjs` and served by the **`opencode-backup`**
source service, to a private **Google Drive** folder, and archives snapshots
older than `WORKSPACE_MAX_AGE_DAYS=7` in Drive **and only then removes them
from `opencode-backup`**.

* **Simple**: 2 tasks, 2 entrypoints, no ORM, no magic.
* **Pluggable**: swap executor + destination + source + scheduler by env or by
  registering an adapter. Tasks never change. Framework-agnostic core
  (no Celery/FastAPI/rclone import in `tasks.py`); FastAPI API included.
* **Safe**: verify SHA-256 + size after upload; **never delete a source
  snapshot before verified archive**; **never delete `latest`**; idempotent
  by SHA-256; no secrets in logs.

---

## Architecture

```
                 POST /workspace            (producer: workspace-backup.mjs)
                        |
                        v
            +-----------------------+   GET /workspace/snapshots, /latest, /:id
            |  opencode-backup      |   DELETE /workspace/:id  (never latest)
            |  (SourceProvider)     |   "opencode-backup"
            +-----------+-----------+
                        | read
                        v
   FastAPI (api.py) --enqueue--> QueueProvider (Celery/Redis)  ...  swap: RQ/...
   POST /api/tasks/{name}/trigger (Bearer API_TOKEN)                     |
        |                                                                v
        |                                                   worker.py (Celery worker)
        |                                                                |
   beat.py (Celery beat) --schedules--> tasks.py (pure, interfaces only) |
   clocks.py + ScheduleProvider                                          |
                                                                         v
                                                  DestinationProvider (Google Drive via rclone)
                                                  RCLONE_REMOTE + GDRIVE_FOLDER
                                                  "backups/workspace"
                                                  ... swap: S3/R2/Dropbox/OneDrive
```

* **API only enqueues.** No backup work happens in `api.py`.
* **worker.py** and **beat.py** are separate entrypoints (can share a
  container; see `entrypoint.sh`).
* Providers implement `core.interfaces` ABCs; `registry.py` builds them from
  env and supports dynamic registration.

### Files

| Path | Purpose |
|---|---|
| `core/interfaces.py` | `QueueProvider`, `DestinationProvider`, `SourceProvider`, `ScheduleProvider` (ABCs) |
| `core/models.py` | `SnapshotMeta`, `DownloadedArtifact`, `RemoteArtifact`, `VerificationResult`, `Schedule`, `TaskResult`, `ProviderInfo` |
| `core/exceptions.py` | `BackupError`, `IntegrityError`, `VerificationError`, `SourceDeleteError`, `QueueError`, ... |
| `core/redact.py` | secret scrubbing for logs/errors |
| `tasks.py` | `sync_latest_state_to_drive`, `archive_old_workspace_state` (pure, interfaces-only) |
| `providers/celery_queue.py` | `CeleryQueueProvider` (Redis broker; `send_task`) |
| `providers/gdrive_destination.py` | `GDriveDestination` / `RcloneDestination` (rclone CLI) |
| `providers/opencode_backup_source.py` | `HttpOpencodeBackupSource` (httpx; `opencode-backup`) |
| `providers/static_schedule.py` | `StaticScheduleProvider` |
| `registry.py` | env factory + `register_*` dynamic adapters |
| `celery_app.py` | Celery app + thin wrappers named like the tasks |
| `worker.py` | Celery worker entrypoint |
| `beat.py` | Celery beat entrypoint |
| `api.py` | FastAPI app |
| `clocks.py` | schedules + Celery `beat_schedule` |
| `health.py` | standalone health server `:8080` (`python health.py`) |
| `Dockerfile` | python:3.12-slim + rclone + celery[redis] + fastapi + uvicorn + httpx |
| `entrypoint.sh` | API + worker + beat in one container |
| `tests/` | pytest; `tests/fakes.py` `FakeQueueProvider`/`FakeDestinationProvider`/`FakeSourceProvider` |

---

## Tasks

### `sync_latest_state_to_drive(source, destination, ...)`
1. `GET /workspace/latest` -> temp file.
2. Verify local **SHA-256 + size** against source-reported values (header +
   snapshot meta); raise `IntegrityError` otherwise.
3. Upload to `<remote_folder>/workspace-state-latest.tar.gz` (default folder
   `latest`) + `.meta.json` sidecar.
4. **Re-read destination object and verify SHA-256 + size**; raise
   `VerificationError` otherwise.
5. **Idempotent by SHA-256**: if a verified object with identical SHA-256 +
   size already exists, skip upload. Never deletes anything.

### `archive_old_workspace_state(source, destination, ...)`
1. `GET /workspace/snapshots`.
2. Select snapshots **older than `max_age_days`** (strictly; default
   `WORKSPACE_MAX_AGE_DAYS=7`), **never `latest`**, oldest-first; optional
   per-run cap `retention` (`WORKSPACE_RETENTION=14`, `0`/None = no cap).
3. Per snapshot, strictly in order: download -> verify SHA-256/size ->
   upload -> **verify SHA-256/size** -> **only then `DELETE /workspace/:id`**.
4. **Nothing is removed from source if download integrity or destination
   verification fails**; per-snapshot failures are isolated; `ok=false` +
   `failed[]`. Idempotent (already-archived remote is verified, not
   re-uploaded). `dry_run=true` selects only.
5. Destination layout: `<GDRIVE_FOLDER>/archive/workspace-<id>-<sha12>.tar.gz`
   (+ `.meta.json`).

**Never delete `latest`.** Enforced 3x: selection excludes it; re-checked
against freshly re-listed source before `DELETE`; and the source server itself
returns `409`. No secrets in logs.

---

## Environment variables

| Var | Default | Notes |
|---|---|---|
| `REDIS_URL` | `redis://localhost:6379/0` | Celery broker + result backend (`BROKER_URL` alias) |
| `BACKUP_URL` | – (**required** for source) | `opencode-backup` base URL, e.g. `http://opencode-backup:8080` (internal). Trailing slash ok |
| `BACKUP_TOKEN` | `""` | **secret**; `Authorization: Bearer` to source. Never logged |
| `API_TOKEN` | – | **secret**; required for `POST /api/tasks/{name}/trigger`. If unset -> 503. Never returned |
| `QUEUE_PROVIDER` | `celery` | executor adapter |
| `DESTINATION_PROVIDER` | `gdrive` | destination adapter |
| `SOURCE_PROVIDER` | `opencode_backup` | source adapter |
| `SCHEDULE_PROVIDER` | `static` | scheduler adapter |
| `RCLONE_REMOTE` | `gdrive` | rclone remote name (configured remote, not a secret itself) |
| `GDRIVE_FOLDER` | `backups/workspace` | destination root folder inside remote. **Note the space**; passed as one argv |
| `WORKSPACE_MAX_AGE_DAYS` | `7` | archive snapshots strictly older than N days |
| `WORKSPACE_RETENTION` | `14` | optional per-run archive cap; `0`=no cap. **Also** set matching `WORKSPACE_RETENTION=14` on `opencode-backup` server (its own prune backstop) — see Safety note |
| `RCLONE_CONFIG_DRIVE_TYPE` | `drive` | rclone Drive backend (set on your side) |
| `RCLONE_CONFIG_DRIVE_TOKEN` | – | **secret**; rclone OAuth token JSON (see below). Never printed |
| `RCLONE_CONFIG_DRIVE_CLIENT_ID` / `RCLONE_CONFIG_DRIVE_CLIENT_SECRET` | – | **secret**; optional own OAuth app |
| `RCLONE_CONFIG_DRIVE_SCOPE` | `drive` | `drive` / `drive.file`. Private = not shared publicly |
| `RCLONE_CONFIG_DRIVE_ROOT_FOLDER_ID` | – | optional Drive folder id |
| `RCLONE_TIMEOUT_SECONDS` | `300` | per rclone call |
| `PORT` | `8080` | API port (Railway) |
| `HEALTH_PORT` | `8080` | standalone `health.py` port |
| `RUN_HEALTH_ONLY` | `0` | `1` -> run only `health.py` |
| `CELERY_CONCURRENCY` / `CELERY_QUEUES` / `CELERY_LOG_LEVEL` | `2` / `backup` / `INFO` | worker tuning |
| `TZ` / `BACKUP_TZ` | `UTC` | beat timezone |
| `CRON_SYNC_LATEST_STATE` | `15 3 * * *` | sync schedule (5-field cron) |
| `CRON_ARCHIVE_OLD_WORKSPACE` | `45 3 * * *` | archive schedule (5-field cron) |
| `SYNC_LATEST_INTERVAL_SECONDS` / `ARCHIVE_OLD_INTERVAL_SECONDS` | – | interval instead of cron |
| `DISABLE_SYNC_LATEST` / `DISABLE_ARCHIVE_OLD` | `0` | disable schedule |
| `SCHEDULES_JSON` | – | full schedule override (see `clocks.py`) |
| `WORKSPACE_MAX_AGE_DAYS`/`WORKSPACE_RETENTION` | also fed into archive payload by beat | see `clocks.py` |

### Safety note: `WORKSPACE_RETENTION`
Our archiver removes a snapshot **only after** verified Drive archive, and
**never** `latest`. The `opencode-backup` source itself *also* has a
`WORKSPACE_RETENTION` (server.js, default 100) that prunes old snapshots
**without** Drive archiving. Set source `WORKSPACE_RETENTION=14` **and** run
`archive_old_workspace_state` daily (`WORKSPACE_MAX_AGE_DAYS=7`); order day-8
snapshots out **before** the source's own backstop could prune them. (This
service never modifies the source server.)

---

## Google Drive (rclone) — setup, no execution performed here

Destination: private Drive folder `backups/workspace`. We **do not** run
OAuth here.

### 1. Create an rclone `gdrive` remote (do this yourself, once)

On a machine **with a browser**:

```bash
rclone authorize "drive"
# ...complete the Google consent flow in the browser...
# rclone prints a token JSON like {"access_token":"...","refresh_token":"...","expiry":"..."}
# COPY it. This is a SECRET.
```

### 2. Inject config as environment / secrets (no rclone.conf needed)

```bash
RCLONE_REMOTE=gdrive
RCLONE_CONFIG_DRIVE_TYPE=drive
RCLONE_CONFIG_DRIVE_SCOPE=drive            # or drive.file
RCLONE_CONFIG_DRIVE_TOKEN='{"access_token":"...","refresh_token":"...","token_type":"Bearer","expiry":"..."}'   # SECRET
# optional own OAuth app:
# RCLONE_CONFIG_DRIVE_CLIENT_ID=...        # SECRET
# RCLONE_CONFIG_DRIVE_CLIENT_SECRET=...    # SECRET
# optional: RCLONE_CONFIG_DRIVE_ROOT_FOLDER_ID=...
GDRIVE_FOLDER="backups/workspace"
```

* `RCLONE_CONFIG_DRIVE_TOKEN` (and client secrets) **must be stored as
  secrets** (Railway secret / Docker secret / k8s Secret / `.env` NOT
  committed). We pass the process env through to rclone and **never print
  it**; `core.redact` scrubs token-like strings from logs/errors.
* Keep Drive **private** (don't share the folder publicly); `drive.file`
  scope limits rclone to files it created.
* Refresh token persistence: rclone refreshes `access_token`; provide a
  writable rclone config dir or let it re-auth from `refresh_token`.
* Equivalent to a local `rclone.conf` `[drive]` section; env `RCLONE_CONFIG_DRIVE_*`
  avoids a file. **Do not commit `rclone.conf`.**

---

## API

FastAPI. Base `/`. Secret-free introspection. `Authorization: Bearer $API_TOKEN`
required for trigger only.

| Method | Path | Notes |
|---|---|---|
| GET | `/health` | liveness `{"ok":true}` |
| GET | `/ready` | readiness: queue + source + destination reachable -> 200 else 503 |
| GET | `/api/providers` | registered + active providers (no secrets) |
| GET | `/api/schedules` | schedules + Celery beat keys |
| GET | `/api/tasks` | task names + allowed payload keys |
| POST | `/api/tasks/{name}/trigger` | **202**; enqueue only; Bearer `API_TOKEN`; unknown -> 404 |

`name` = `sync_latest_state_to_drive` | `archive_old_workspace_state`.
Optional JSON body payload (unknown keys ignored):

* sync: `remote_folder`, `remote_name`, `dry_run`
* archive: `max_age_days`, `retention`, `remote_folder`, `dry_run`

```bash
curl -X POST "$API/api/tasks/archive_old_workspace_state/trigger" \
  -H "Authorization: Bearer $API_TOKEN" -H 'content-type: application/json' \
  -d '{"max_age_days":7,"retention":14}'
```

### Gateway P1a (additive, default OFF)

`gateway_api.py` mounts `/api/gateway/*` in the same FastAPI app; `gateway_*`
modules add the job/approval store and Celery queue `gateway`. Nothing changes
when `GATEWAY_ENABLED=0` (default): the existing `/health`, `/ready`,
`/api/tasks` and backup tasks keep the same shape, and the worker consumes only
`backup,observability`.

| Method | Path | Notes |
|---|---|---|
| GET | `/api/gateway/health` | public; `gateway.enabled=false` when OFF |
| POST | `/api/gateway/jobs` | **202**; `repo_read` only in P1a; Bearer `API_TOKEN`/`GATEWAY_API_TOKEN` |
| GET | `/api/gateway/jobs/{id}` | job status/redacted result |
| GET | `/api/gateway/jobs` | filtered list |
| GET | `/api/gateway/events?since=` | polling cursor |
| POST/GET | `/api/gateway/approvals...` | nonce/TTL/single-use metadata |

When enabled, `GATEWAY_PROJECTS` is the server-side allowlist and
`GATEWAY_EXECUTOR_URL` points to the private sidecar (P1b). Without an
executor, jobs fail closed (`executor_not_configured`); no shell/git runs in
this service. `tasks.py`, `/api/tasks` and `/ready` are untouched. Tests use
`MemoryGatewayStore`, `FakeQueueProvider` and fake executors; see
`tests/test_gateway_*.py` and `docs/gateway-api-celery.md`.

### Pluggable into FastAPI
`tasks.*` are pure functions; mount them anywhere, or reuse `api.app`. The
queue is injected. See "Swap executor / destination".

---

## Swap executor (other "Celery") — a few lines

```python
import registry
from core.interfaces import QueueProvider

class RQQueue(QueueProvider):
    name = "rq"
    def __init__(self, conn): self.conn = conn
    def enqueue(self, task, payload=None, *, queue=None, countdown_seconds=None):
        from rq import Queue
        q = Queue(queue or "backup", connection=self.conn)
        job = q.enqueue(f"celery_shim.run", task, payload or {})   # any callable
        return job.id
    def healthcheck(self): 
        try: self.conn.ping(); return True
        except Exception: return False

registry.register_queue("rq", lambda env: RQQueue(my_redis))
```
`QUEUE_PROVIDER=rq`. **Tasks are unchanged.** (Shipped fake in tests:
`tests.fakes.FakeQueueProvider`.)

## Swap destination (S3 / R2 / Dropbox / OneDrive / ...) — a few lines

```python
import registry
from core.interfaces import DestinationProvider

class S3Destination(DestinationProvider): ...
    # implement put/info/verify; verify re-reads bytes & re-hashes

registry.register_destination("s3", lambda env: S3Destination(env["S3_BUCKET"], ...))
```
`DESTINATION_PROVIDER=s3`. **Tasks are unchanged.**

* **S3/R2**: same `RcloneDestination` adapter with `RCLONE_REMOTE=s3` /
  `r2` + `RCLONE_CONFIG_S3_*` / `RCLONE_CONFIG_R2_*` env, `DESTINATION_PROVIDER=gdrive`
  unchanged (it's rclone), OR `DESTINATION_PROVIDER=s3` with a native adapter.
* **Dropbox**: `RCLONE_REMOTE=dropbox`, `RCLONE_CONFIG_DROPBOX_TOKEN=...`.
* **OneDrive**: `RCLONE_REMOTE=onedrive`, `RCLONE_CONFIG_ONEDRIVE_TOKEN=...`.
Any rclone remote works through `RcloneDestination`. Register `*` factories
via `registry.register_destination(name, fn)`.

### `WORKSPACE_RETENTION=14` semantic here
`retention` = optional per-run cap on snapshots archived+removed per run
(0/None = no cap). It does NOT reduce the age-only selection below; it only
limits batch size. (And it is the recommended source-server retention.)

---

## Schedules (`clocks.py` + `ScheduleProvider`)
Default daily UTC: sync `15 3 * * *`, archive `45 3 * * *`. Override env
(`TZ`, `CRON_*`, `*_INTERVAL_SECONDS`, `DISABLE_*`, `SCHEDULES_JSON`).
Beat builds `beat_schedule`; worker executes; API can always trigger manually.

---

## Run

```bash
docker build -t backup-drive .
docker run --rm -p 8080:8080 \
  -e REDIS_URL=redis://redis:6379/0 \
  -e BACKUP_URL=http://opencode-backup:8080 \
  -e BACKUP_TOKEN=...           \
  -e API_TOKEN=...              \
  -e RCLONE_REMOTE=gdrive       \
  -e RCLONE_CONFIG_DRIVE_TYPE=drive \
  -e RCLONE_CONFIG_DRIVE_TOKEN='...' \
  -e GDRIVE_FOLDER="backups/workspace" \
  backup-drive
# entrypoint.sh: uvicorn api + python worker.py + python beat.py
```

Separate processes: `uvicorn api:app`, `python worker.py`, `python beat.py`.
Standalone health: `python health.py` on `:8080`. No OAuth is performed; no
deploy is performed.

### Railway
Set envs above (secrets for `BACKUP_TOKEN`, `API_TOKEN`, `RCLONE_CONFIG_DRIVE_*`,
`REDIS_URL`); attach Redis; expose `PORT`; healthcheck `GET /health`
(or `/ready`); CMD default. Single container runs API+worker+beat; or split
into 3 services sharing `REDIS_URL`. **No secrets printed.**

---

## Tests

```bash
python -m compileall .
python -m pytest -q
```
Pure tasks tested with `FakeQueueProvider`, `FakeDestinationProvider`,
`FakeSourceProvider` (no Celery/rclone). HTTP source tested with
`httpx.MockTransport`. Proves tasks work **without Celery/rclone**, that
**delete happens only after upload + verification**, and that **`latest` is
preserved**.

---

## State-only & secrets
Backups contain git state + small untracked; sensitive/heavy files excluded
by producer; `.git`/tracked binaries not copied; GitHub is source of truth.
This service never prints `BACKUP_TOKEN`, `API_TOKEN`, rclone token,
`REDIS_URL`, etc.; never logs secret values; never exposes them in API.
It **does not** run `rclone authorize`, OAuth, or any deploy.

## `opencode-backup` source
Requires `GET /workspace/snapshots`, `GET /workspace/latest`,
`GET /workspace/:id`, `DELETE /workspace/:id`, `Authorization: Bearer`.
Honors server `x-workspace-sha256`, `x-workspace-id`, `content-length`;
treats `409` as not-deleted; re-checks `latest`. Source-side
`WORKSPACE_RETENTION` recommended `14`.
