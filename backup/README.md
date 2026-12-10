# opencode-backup

Snapshots, link registry, artifacts (`/artifact/*`) and workspace state.
Build context is this directory (`backup/`). Environment names:
[`.env.example`](.env.example) (subset; `BACKUP_TOKEN` is shared with the
root file).

## Artifact seed

`artifacts/` holds byte-identical copies of `scripts/restore.mjs`,
`scripts/backup.mjs`, `scripts/watchdog.sh` and `scripts/link-helper.mjs`
(keep them in sync with `scripts/`; verify locally with `diff`).
On an empty volume, `entrypoint.sh` seeds
them into `${DATA_DIR:-/data}/artifacts/` — only if missing, never
overwriting an existing (personal) artifact — then runs `node server.js`.
This closes the fresh-install case where `opencode/boot.sh` fetches
`restore.mjs` from an empty `opencode-backup` volume.
