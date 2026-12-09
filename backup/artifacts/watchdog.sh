#!/bin/bash
# Conservative watchdog: never restarts a server that still reports healthy.
LOG=/root/.local/share/opencode/log/watchdog.log
mkdir -p "$(dirname "$LOG")"
fails=0
while true; do
  if timeout 10 opencode api get /api/info >/dev/null 2>&1; then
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
  sleep 20
done
