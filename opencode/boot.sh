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
# never switch to `opencode serve` here. No config file on the volume is
# mutated.
ROUTER_ONLY="${OPENCODE_ROUTER_ONLY:-0}"
if [ "$ROUTER_ONLY" = "1" ]; then
  export OPENCODE_DISABLE_AUTOUPDATE=1
  export DISABLE_TELEMETRY=1
fi

# Lean always-on profile (P1, default OFF): opt-in via OPENCODE_LEAN_PROFILE=1
# in a controlled window only. With lean=0 nothing below changes behaviour:
# the shipped default config, the 20s CLI watchdog probe (fetched watchdog.sh),
# the operator-set DB backup cadence, and the link-helper all stay as before.
# Lean keeps the browse MCP/relay resident (the browser is the main front;
# this profile never removes a browse entry) while disabling the per-session
# Railway MCP, turning update/share/autoupdate/telemetry off, expecting the
# DB backup automation at 60m instead of 15m, and keeping 3 local backups.
# The link-helper is removed only by its own flag (set it after the panel
# itself is removed; pairing then goes through `opencode pair`). The 3 GB
# cap is a host-dashboard guardrail (OPENCODE_LEAN_MEMORY_CAP_GB), not
# enforced here: a heavy session can still OOM above it.
LEAN_PROFILE="${OPENCODE_LEAN_PROFILE:-0}"
DISABLE_LINK_HELPER="${OPENCODE_DISABLE_LINK_HELPER:-0}"
export OPENCODE_SERVER_PORT="${OPENCODE_SERVER_PORT:-49374}"
if [ "$LEAN_PROFILE" = "1" ]; then
  export OPENCODE_DISABLE_AUTOUPDATE=1
  export DISABLE_TELEMETRY=1
  export OPENCODE_DISABLE_MODELS_FETCH=1
  export OPENCODE_DB_BACKUP_INTERVAL_MIN="${OPENCODE_DB_BACKUP_INTERVAL_MIN:-60}"
  export OPENCODE_BACKUP_KEEP_LOCAL="${OPENCODE_BACKUP_KEEP_LOCAL:-3}"
  export OPENCODE_LEAN_MEMORY_CAP_GB="${OPENCODE_LEAN_MEMORY_CAP_GB:-3}"
fi

# Dry-run: print the plan (no secrets, no network, no service start) and exit.
if [ "${OPENCODE_BOOT_PLAN_ONLY:-0}" = "1" ]; then
  link_helper_state="enabled"
  [ "$DISABLE_LINK_HELPER" = "1" ] && link_helper_state="disabled"
  watchdog_mode="cli20"
  [ "$LEAN_PROFILE" = "1" ] && watchdog_mode="curl60"
  db_backup_min="operator"
  [ "$LEAN_PROFILE" = "1" ] && db_backup_min="${OPENCODE_DB_BACKUP_INTERVAL_MIN:-60}"
  if [ "$LEAN_PROFILE" = "1" ]; then
    echo "plan lean=1 router_only=$ROUTER_ONLY start='opencode service start --log-level warn' railway_mcp=disabled browse=resident link_helper=$link_helper_state watchdog=$watchdog_mode server_port=$OPENCODE_SERVER_PORT db_backup_min=$db_backup_min memory_cap_gb=${OPENCODE_LEAN_MEMORY_CAP_GB:-3} autoupdate=disabled telemetry=disabled"
  elif [ "$ROUTER_ONLY" = "1" ]; then
    echo "plan lean=0 router_only=1 start='opencode service start --log-level warn' railway_mcp=enabled browse=operator link_helper=$link_helper_state watchdog=$watchdog_mode server_port=$OPENCODE_SERVER_PORT db_backup_min=$db_backup_min autoupdate=disabled telemetry=disabled"
  else
    echo "plan lean=0 router_only=0 start='opencode service start' railway_mcp=enabled browse=operator link_helper=$link_helper_state watchdog=$watchdog_mode server_port=$OPENCODE_SERVER_PORT db_backup_min=$db_backup_min"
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
# Lean profile: seed the lean config on a fresh volume, or patch an existing
# volume config in place. The patch only disables railway + update/share and
# adds a plain browse entry when absent; an existing browse entry (e.g. a
# wrapper command) is preserved untouched. Both config shapes are handled:
# v1 top-level mcp.railway/mcp.browse and v2 mcp.servers.{railway,browse}
# (the live volume shape — servers.browse is left byte-for-byte intact).
# The pre-patch copy is kept at $CONFIG.lean-backup and never overwritten
# by later lean boots.
apply_lean_patch() {
  local cfg="$1"
  [ -f "${cfg}.lean-backup" ] || cp "$cfg" "${cfg}.lean-backup"
  if python3 - "$cfg" <<'PY' && python3 -m json.tool "${cfg}.lean-tmp" >/dev/null
import json, sys
path = sys.argv[1]
with open(path) as fh:
    cfg = json.load(fh)
cfg["update"] = "disable"
cfg["share"] = "disabled"
mcp = cfg.setdefault("mcp", {})
servers = mcp.get("servers")
if isinstance(servers, dict):
    # v2 shape (live volume): disable mcp.servers.railway, preserve
    # mcp.servers.browse untouched; no spurious top-level entries.
    srv = servers.get("railway")
    if not isinstance(srv, dict):
        srv = {"command": ["railway", "mcp", "local"], "type": "local"}
    srv["enabled"] = False
    servers["railway"] = srv
    if isinstance(mcp.get("railway"), dict):
        mcp["railway"]["enabled"] = False
else:
    # v1 shape: disable top-level mcp.railway, add plain browse if absent.
    railway = mcp.get("railway", {"command": ["railway", "mcp", "local"], "type": "local"})
    railway["enabled"] = False
    mcp["railway"] = railway
    if "browse" not in mcp:
        mcp["browse"] = {"command": ["browse", "mcp"], "enabled": True, "type": "local"}
with open(path + ".lean-tmp", "w") as fh:
    json.dump(cfg, fh, indent=2)
    fh.write("\n")
PY
  then
    mv "${cfg}.lean-tmp" "$cfg"
    log "lean profile: railway MCP disabled, update/share off, browse kept (pre-patch copy at ${cfg}.lean-backup)"
  else
    rm -f "${cfg}.lean-tmp"
    log "lean config patch failed; keeping existing $cfg"
  fi
}

if [ ! -f "$CONFIG" ]; then
  if [ "$LEAN_PROFILE" = "1" ]; then
    cp /etc/opencode/opencode.lean.json "$CONFIG"
    log "wrote lean default config to $CONFIG (railway MCP disabled, browse kept)"
  else
    cp /etc/opencode/opencode.json "$CONFIG"
    log "wrote default Railway MCP config to $CONFIG"
  fi
elif [ "$LEAN_PROFILE" = "1" ]; then
  apply_lean_patch "$CONFIG"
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
  # A restored snapshot may have overwritten the seeded lean config; re-apply
  # the (idempotent) patch so lean intent survives first boot.
  if [ "$LEAN_PROFILE" = "1" ] && [ -f "$CONFIG" ]; then
    apply_lean_patch "$CONFIG"
  fi
fi

# Refresh helper scripts from the backup service.
curl -fsS -H "Authorization: Bearer $TOKEN" \
  "$BACKUP_URL/artifact/backup.mjs" -o "$DATA/backup.mjs" || true
curl -fsS -H "Authorization: Bearer $TOKEN" \
  "$BACKUP_URL/artifact/watchdog.sh" -o "$DATA/watchdog.sh" || true
chmod +x "$DATA/backup.mjs" "$DATA/watchdog.sh" 2>/dev/null || true

# Start OpenCode.
if ! opencode service status >/dev/null 2>&1; then
  if [ "$ROUTER_ONLY" = "1" ] || [ "$LEAN_PROFILE" = "1" ]; then
    log "starting opencode service (warn logs, no autoupdate/telemetry)"
    opencode service start --log-level warn
  else
    log "starting opencode service"
    opencode service start
  fi
fi

# Publish the durable server address + first backup (pairing codes are on demand).
# backup.mjs also starts the link-helper; OPENCODE_DISABLE_LINK_HELPER=1 is the
# only off-switch and belongs to the panel-removal window, not to lean alone.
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

# Watchdog. Inherits this environment: lean mode flips the fetched
# watchdog.sh to the 60s loopback curl probe (OPENCODE_SERVER_PORT).
if [ -f "$DATA/watchdog.sh" ]; then
  setsid nohup bash "$DATA/watchdog.sh" >/dev/null 2>&1 < /dev/null &
  if [ "$LEAN_PROFILE" = "1" ]; then
    log "watchdog started (lean: curl http://127.0.0.1:$OPENCODE_SERVER_PORT/api/info every 60s)"
  else
    log "watchdog started"
  fi
fi

# Periodic DB/workspace snapshots and link publication are owned by the
# OpenCode automations (15m DB by default, 60m DB under lean — the operator
# updates that automation in the lean window; 1h workspace). Do not duplicate
# them here. The browse relay guard stays an operator automation too: lean
# keeps the browse MCP/relay resident but does not start or stop it here.

log "ready"
exec tail -f /dev/null
