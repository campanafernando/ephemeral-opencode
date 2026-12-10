#!/bin/bash
# Conservative watchdog: never restarts a server that still reports healthy.
# Default probe spawns the full CLI every 20s. Lean profile
# (OPENCODE_LEAN_PROFILE=1) probes the loopback HTTP API with curl every 60s
# instead — same failure semantics, no CLI process per probe. The port comes
# from OPENCODE_SERVER_PORT (default 49374, the verified loopback port);
# confirm it from `opencode service status` before enabling lean. The API
# requires auth, so the lean probe sends the service password from
# service.json (never logged); a 401/403 still counts as alive (the server
# answered its auth challenge) so a missing/stale password cannot restart
# a healthy service — only no answer at all is a failure.
LOG=/root/.local/share/opencode/log/watchdog.log
mkdir -p "$(dirname "$LOG")"
fails=0
LEAN="${OPENCODE_LEAN_PROFILE:-0}"
PORT="${OPENCODE_SERVER_PORT:-49374}"
INTERVAL=20
[ "$LEAN" = "1" ] && INTERVAL=60

probe() {
  if [ "$LEAN" = "1" ]; then
    local code pw="" sj=/root/.local/state/opencode/service.json
    if [ -f "$sj" ]; then
      pw=$(node -p "try{require('$sj').password||''}catch{''}" 2>/dev/null || true)
    fi
    if [ -n "$pw" ]; then
      code=$(curl -s -o /dev/null -w '%{http_code}' -m 5 -u "opencode:$pw" "http://127.0.0.1:${PORT}/api/info" 2>/dev/null || true)
    else
      code=$(curl -s -o /dev/null -w '%{http_code}' -m 5 "http://127.0.0.1:${PORT}/api/info" 2>/dev/null || true)
    fi
    case "${code:-000}" in
      2*|401|403) return 0 ;;
      *) return 1 ;;
    esac
  else
    timeout 10 opencode api get /api/info >/dev/null 2>&1
  fi
}

while true; do
  if probe; then
    fails=0
  else
    fails=$((fails + 1))
    echo "$(date -Is) health probe failed ($fails/3)" >> "$LOG"
    if [ "$fails" -ge 3 ]; then
      if ! timeout 10 opencode service status >/dev/null 2>&1; then
        echo "$(date -Is) service is down; starting" >> "$LOG"
        timeout 60 opencode service start >> "$LOG" 2>&1 || true
        sleep 5
        node --no-warnings /root/.local/share/opencode/backup.mjs >> "$LOG" 2>&1 || true
      else
        echo "$(date -Is) api failing but service reports running; not restarting" >> "$LOG"
      fi
      fails=0
    fi
  fi
  sleep "$INTERVAL"
done
