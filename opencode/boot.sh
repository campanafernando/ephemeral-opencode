#!/bin/bash
set -euo pipefail
export PATH="/usr/local/bin:$PATH"
cd /root

DATA="/root/.local/share/opencode"
CONFIG="/root/.config/opencode/opencode.json"
BACKUP_URL="${BACKUP_URL:-http://opencode-backup:8080}"
TOKEN="${BACKUP_TOKEN:-}"
MARKER="/root/.opencode-migration-v1"

log() { echo "[boot $(date -Is)] $*"; }

# Router-only profile (default OFF): this host is never operated by a human,
# so shed update/telemetry/log noise only. The background service (which owns
# the public tunnel identity in service.json) is started exactly as before;
# never switch to `opencode serve` here (see docs/restructure-2026-12-09/
# opencode-router-profile.md). No config file on the volume is mutated.
ROUTER_ONLY="${OPENCODE_ROUTER_ONLY:-0}"
if [ "$ROUTER_ONLY" = "1" ]; then
  export OPENCODE_DISABLE_AUTOUPDATE=1
  export DISABLE_TELEMETRY=1
fi

# Dry-run: print the plan (no secrets, no network, no service start) and exit.
if [ "${OPENCODE_BOOT_PLAN_ONLY:-0}" = "1" ]; then
  if [ "$ROUTER_ONLY" = "1" ]; then
    echo "plan router_only=1 start='opencode service start --log-level warn' autoupdate=disabled telemetry=disabled"
  else
    echo "plan router_only=0 start='opencode service start'"
  fi
  exit 0
fi

if [ -z "$TOKEN" ]; then
  log "BACKUP_TOKEN missing"
  exit 1
fi

mkdir -p "$DATA" "$(dirname "$CONFIG")"
echo "$TOKEN" > /root/.opencode-backup-token
chmod 600 /root/.opencode-backup-token

# Railway MCP as the root default (hidden by the volume on later boots).
if [ ! -f "$CONFIG" ]; then
  cp /etc/opencode/opencode.json "$CONFIG"
  log "wrote default Railway MCP config to $CONFIG"
fi

# First boot on a fresh volume: restore the latest snapshot from the backup service.
if [ ! -f "$MARKER" ]; then
  log "first boot: restoring latest snapshot"
  curl -fsS -H "Authorization: Bearer $TOKEN" \
    "$BACKUP_URL/artifact/restore.mjs" -o "$DATA/restore.mjs"
  opencode service stop >/dev/null 2>&1 || true
  node --no-warnings "$DATA/restore.mjs"
  # Do not reuse the old container's tunnel identity.
  rm -f /root/.local/state/opencode/service.json /root/.config/opencode/service.json
  touch "$MARKER"
  log "restore complete"
fi

# Refresh helper scripts from the backup service.
curl -fsS -H "Authorization: Bearer $TOKEN" \
  "$BACKUP_URL/artifact/backup.mjs" -o "$DATA/backup.mjs" || true
curl -fsS -H "Authorization: Bearer $TOKEN" \
  "$BACKUP_URL/artifact/watchdog.sh" -o "$DATA/watchdog.sh" || true
chmod +x "$DATA/backup.mjs" "$DATA/watchdog.sh" 2>/dev/null || true

# Start OpenCode.
if ! opencode service status >/dev/null 2>&1; then
  if [ "$ROUTER_ONLY" = "1" ]; then
    log "starting opencode service (router-only: warn logs, no autoupdate/telemetry)"
    opencode service start --log-level warn
  else
    log "starting opencode service"
    opencode service start
  fi
fi

# Publish the durable server address + first backup (pairing codes are on demand).
log "publishing server address and backup"
node --no-warnings "$DATA/backup.mjs" || true

# Report the restored sessions for verification.
opencode session list --max-count 10 --format json > /tmp/sessions.json 2>/dev/null || true
if [ -s /tmp/sessions.json ]; then
  curl -fsS -H "Authorization: Bearer $TOKEN" -X POST \
    --data-binary @/tmp/sessions.json "$BACKUP_URL/artifact/sessions.json" || true
  log "sessions: $(head -c 500 /tmp/sessions.json)"
fi

# Write a handoff note with runtime metadata (no link/credential included).
cp /etc/opencode/HANDOFF.md /root/HANDOFF.md 2>/dev/null || true
if [ -f /root/HANDOFF.md ]; then
  {
    echo
    echo "## Current runtime"
    echo
    echo "- Started: $(date -Is)"
    echo "- Volume: /root (opencode-data)"
  } >> /root/HANDOFF.md
fi

# Watchdog.
if [ -f "$DATA/watchdog.sh" ]; then
  setsid nohup bash "$DATA/watchdog.sh" >/dev/null 2>&1 < /dev/null &
  log "watchdog started"
fi

# Periodic DB/workspace snapshots and link publication are owned by the
# OpenCode automations (15m DB, 1h workspace). Do not duplicate them here.

log "ready"
exec tail -f /dev/null
