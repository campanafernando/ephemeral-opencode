#!/bin/bash
# Keep the browse relay alive without touching the Chromium profile or pairing.
# Safe to run every minute: exits immediately if the loopback relay answers.
set -u

export OPENCODE_BROWSER_HOME="${OPENCODE_BROWSER_HOME:-/root/.local/share/browse}"
export OPENCODE_BROWSER_PORT="${OPENCODE_BROWSER_PORT:-19988}"
export OPENCODE_BROWSER_AUTO_UPDATE=off
export OPENCODE_BROWSER_DEBUG=0

if curl -fsS -m 2 "http://127.0.0.1:${OPENCODE_BROWSER_PORT}/version" >/dev/null 2>&1; then
  exit 0
fi

LOG="${OPENCODE_BROWSER_HOME}/relay-guard.log"
mkdir -p "${OPENCODE_BROWSER_HOME}"
echo "[browse-relay-guard $(date -u +%FT%TZ)] relay down; starting" >>"${LOG}"
setsid nohup /usr/local/bin/browse serve >>"${LOG}" 2>&1 &
sleep 2
if curl -fsS -m 2 "http://127.0.0.1:${OPENCODE_BROWSER_PORT}/version" >/dev/null 2>&1; then
  echo "[browse-relay-guard $(date -u +%FT%TZ)] relay up" >>"${LOG}"
  exit 0
fi
echo "[browse-relay-guard $(date -u +%FT%TZ)] relay failed to start" >>"${LOG}"
exit 1
