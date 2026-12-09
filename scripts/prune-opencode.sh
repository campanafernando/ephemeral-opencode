#!/bin/bash
# prune-opencode.sh — safe, dry-run-first prune for the opencode service.
#
# Default (no flags): reports only. It prints volume sizes, runs the
# read-only session-hygiene report and the session-retention dry-run when a
# database is present, and lists local backup tarballs beyond the keep count.
# Nothing is deleted.
#
# --apply: deletes only what the two explicit steps below allow, and only
# when OPENCODE_PRUNE_APPLY=1 is also set (human-approved window):
#   1. Sessions past the retention window, via scripts/session-retention.mjs
#      `--apply`. That script keeps its own guards: it refuses without a
#      protected current session (SESSION_RETENTION_PROTECTED or
#      OPENCODE_SESSION_ID), refuses busy/suspended/protected subtrees, and
#      refuses --apply against a non-default --db. This wrapper therefore
#      runs the session apply step only against retention's default live DB
#      (~/.local/share/opencode/opencode.db); a custom OPENCODE_PRUNE_DB is
#      reported and skipped, never forced.
#   2. Oldest local backup tarballs (backups/opencode-*.tar.gz) beyond
#      OPENCODE_BACKUP_KEEP_LOCAL (default 3, the lean value). No other file
#      is touched.
#
# This script never VACUUMs the live DB, never restarts the service, and
# never touches the browser profile, service.json, tunnel identity, config,
# logs, or the off-host backup volume. Reclaiming DB pages needs the
# operator's idle-window procedure (backup first, then the approved
# retention/VACUUM path), not this wrapper.
#
# Env overrides (tests and non-default layouts):
#   OPENCODE_PRUNE_DATA_DIR   data dir (default /root/.local/share/opencode)
#   OPENCODE_PRUNE_DB         DB path (default $OPENCODE_PRUNE_DATA_DIR/opencode.db)
#   OPENCODE_PRUNE_KEEP_HOURS retention window hours (default 24)
#   OPENCODE_BACKUP_KEEP_LOCAL local tarballs kept (default 3)
#   OPENCODE_PRUNE_APPLY      must be 1 together with --apply
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_DIR="${OPENCODE_PRUNE_DATA_DIR:-/root/.local/share/opencode}"
DB="${OPENCODE_PRUNE_DB:-$DATA_DIR/opencode.db}"
KEEP_HOURS="${OPENCODE_PRUNE_KEEP_HOURS:-24}"
KEEP_LOCAL="${OPENCODE_BACKUP_KEEP_LOCAL:-3}"
BACKUPS_DIR="$DATA_DIR/backups"
DEFAULT_LIVE_DB="$HOME/.local/share/opencode/opencode.db"
APPLY=0

say() { echo "[prune-opencode] $*"; }
die() { echo "[prune-opencode] ERROR: $*" >&2; exit 2; }

usage() {
  cat <<'EOF'
usage: prune-opencode.sh [--apply] [--keep-hours N] [--keep-local N]
  (no flags)   dry-run report only; deletes nothing
  --apply      with OPENCODE_PRUNE_APPLY=1: retention --apply on the live DB
               (its own guards still apply) + prune excess local tarballs
Env: OPENCODE_PRUNE_DATA_DIR, OPENCODE_PRUNE_DB, OPENCODE_PRUNE_KEEP_HOURS,
     OPENCODE_BACKUP_KEEP_LOCAL, OPENCODE_PRUNE_APPLY,
     SESSION_RETENTION_PROTECTED / OPENCODE_SESSION_ID (apply step)
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --apply) APPLY=1; shift ;;
    --keep-hours) [ $# -ge 2 ] || die "--keep-hours needs a value"; KEEP_HOURS="$2"; shift 2 ;;
    --keep-local) [ $# -ge 2 ] || die "--keep-local needs a value"; KEEP_LOCAL="$2"; shift 2 ;;
    --help|-h) usage; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
done
case "$KEEP_HOURS" in ''|*[!0-9]*) die "bad --keep-hours: $KEEP_HOURS" ;; esac
case "$KEEP_LOCAL" in ''|*[!0-9]*) die "bad --keep-local: $KEEP_LOCAL" ;; esac

if [ "$APPLY" = "1" ] && [ "${OPENCODE_PRUNE_APPLY:-0}" != "1" ]; then
  die "--apply refused: set OPENCODE_PRUNE_APPLY=1 in an approved window (dry-run is the default)"
fi

mode="dry-run"
[ "$APPLY" = "1" ] && mode="apply"
say "mode=$mode data_dir=$DATA_DIR db=$DB keep_hours=$KEEP_HOURS keep_local=$KEEP_LOCAL"

echo "== volume sizes (top level of data dir) =="
du -sh "$DATA_DIR"/* 2>/dev/null | sort -h || say "(data dir not present: $DATA_DIR)"

if [ -f "$DB" ]; then
  echo "== session hygiene report (read-only, top 5) =="
  HYGIENE_DB="$DB" HYGIENE_LOG="$DATA_DIR/log/session-hygiene.log" \
    node --no-warnings "$SCRIPT_DIR/session-hygiene.mjs" --report --top 5 2>&1 | head -n 40 \
    || say "hygiene report failed (above); continuing"
  echo "== session retention ($mode) =="
  if [ "$APPLY" = "1" ]; then
    if [ "$DB" = "$DEFAULT_LIVE_DB" ]; then
      SESSION_RETENTION_LOG="$DATA_DIR/log/session-retention.log" \
        node --no-warnings "$SCRIPT_DIR/session-retention.mjs" --apply --keep-hours "$KEEP_HOURS" \
        || die "session-retention --apply failed; no files pruned"
    else
      say "session apply skipped: OPENCODE_PRUNE_DB is not the live default DB ($DEFAULT_LIVE_DB); retention refuses non-default --apply by design"
    fi
  else
    SESSION_RETENTION_LOG="$DATA_DIR/log/session-retention.log" \
      node --no-warnings "$SCRIPT_DIR/session-retention.mjs" --keep-hours "$KEEP_HOURS" --db "$DB" \
      || say "retention dry-run failed (above); continuing"
  fi
else
  say "no database at $DB; session steps skipped"
fi

echo "== local backup tarballs ($BACKUPS_DIR) =="
shopt -s nullglob
tarballs=( "$BACKUPS_DIR"/opencode-*.tar.gz )
shopt -u nullglob
count=${#tarballs[@]}
excess=$(( count > KEEP_LOCAL ? count - KEEP_LOCAL : 0 ))
say "found $count tarball(s), keep_local=$KEEP_LOCAL, excess=$excess"
if [ "$excess" -gt 0 ]; then
  # Sorted lexically; timestamps in filenames make oldest sort first.
  printf '%s\n' "${tarballs[@]}" | sort | head -n "$excess" | while IFS= read -r f; do
    if [ "$APPLY" = "1" ]; then
      rm -f -- "$f" && say "pruned $f"
    else
      say "would prune $f"
    fi
  done
fi

if [ "$APPLY" = "1" ]; then
  say "done (apply). Verify sessions, link and browse before closing the window."
else
  say "dry-run only: nothing deleted. Re-run with --apply + OPENCODE_PRUNE_APPLY=1 in an approved window."
fi
