#!/usr/bin/env bash
# graph-refresh.sh — vault changed-scan -> enrich -> graphq index rebuild.
# Lock-protected and cron-safe. Clears its own log/status at start, then
# writes a fresh status line. GRAPH_REFRESH_DRYRUN=1 prints commands only.
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
WORKSPACE_ROOT="${WORKSPACE_ROOT:-$(cd "$SCRIPT_DIR/../../.." && pwd)}"
FEFO_BIN="${FEFO_BIN:-}"
if [ -z "$FEFO_BIN" ]; then
  FEFO_BIN="$(command -v fefo || true)"
fi
if [ -z "$FEFO_BIN" ] && [ -x "$WORKSPACE_ROOT/personal/FEFO/bin/fefo" ]; then
  FEFO_BIN="$WORKSPACE_ROOT/personal/FEFO/bin/fefo"
fi
if [ -z "$FEFO_BIN" ]; then
  echo "graph-refresh: FEFO_BIN required (set FEFO_BIN, put fefo on PATH, or provide \$WORKSPACE_ROOT/personal/FEFO/bin/fefo)" >&2
  exit 1
fi
REPO="${REPO:-$(cd "$SCRIPT_DIR/.." && pwd)}"
PYTHON="${PYTHON:-python3}"
NODE="${NODE:-node}"
GRAPH_DIR="$REPO/tools/graph"
LOG_DIR="${GRAPH_REFRESH_LOG_DIR:-/root/.local/share/opencode/log}"
LOG_FILE="$LOG_DIR/graph-refresh.log"
STATUS_FILE="$LOG_DIR/graph-refresh.status"
LOCK_FILE="${GRAPH_REFRESH_LOCK:-/tmp/graph-refresh.lock}"
DRYRUN="${GRAPH_REFRESH_DRYRUN:-0}"

mkdir -p "$LOG_DIR"
# Single-instance lock; a concurrent cron fire exits cleanly.
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "graph-refresh: another run holds $LOCK_FILE, skipping" >&2
  exit 0
fi

# Clear stale status/log from any previous run.
: > "$LOG_FILE"
rm -f "$STATUS_FILE"
log() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" >>"$LOG_FILE"; }
fail() { log "FAIL $*"; printf 'fail %s\n' "$*" >"$STATUS_FILE"; echo "graph-refresh: $*" >&2; exit 1; }

run() {
  log "+ $*"
  if [ "$DRYRUN" = "1" ]; then echo "[dryrun] $*"; return 0; fi
  "$@" >>"$LOG_FILE" 2>&1 || fail "command failed: $*"
}

cd "$WORKSPACE_ROOT"
run "$FEFO_BIN" vault --changed
run "$PYTHON" "$GRAPH_DIR/graph-enrich.py" --root "$WORKSPACE_ROOT" --out "$WORKSPACE_ROOT/docs/vault/graph.enriched.json"
run "$NODE" "$GRAPH_DIR/graphq.mjs" index --rebuild

if [ "$DRYRUN" = "1" ]; then
  echo "[dryrun] would write status ok to $STATUS_FILE"
  exit 0
fi
printf 'ok %s\n' "$(date -u +%FT%TZ)" >"$STATUS_FILE"
log "OK done"
