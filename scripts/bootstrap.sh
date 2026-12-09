#!/bin/sh
# Rebuild this OpenCode server after a redeploy or container restart.
# Requires BACKUP_TOKEN (and optionally BACKUP_URL) in the environment.
set -eu

export PATH="/usr/local/bin:$PATH"
BACKUP_URL="${BACKUP_URL:-http://opencode-backup:8080}"
TOKEN="${BACKUP_TOKEN:-}"
DATA="/root/.local/share/opencode"
CONFIG="/root/.config/opencode/opencode.json"

if [ -z "$TOKEN" ]; then
  echo "BACKUP_TOKEN is required" >&2
  exit 1
fi

echo "[bootstrap] installing opencode if needed"
command -v opencode >/dev/null 2>&1 || npm install -g @opencode/cli@2.4.6

echo "[bootstrap] installing railway cli if needed"
command -v railway >/dev/null 2>&1 || npm install -g @railway/cli@5.78.0

mkdir -p "$DATA" "$(dirname "$CONFIG")"
echo "$TOKEN" > /root/.opencode-backup-token
chmod 600 /root/.opencode-backup-token

echo "[bootstrap] fetching restore helper"
curl -fsS -H "Authorization: Bearer $TOKEN" \
  "$BACKUP_URL/artifact/restore.mjs" -o "$DATA/restore.mjs"

echo "[bootstrap] stopping any running opencode service"
opencode service stop >/dev/null 2>&1 || true

echo "[bootstrap] restoring latest snapshot"
node --no-warnings "$DATA/restore.mjs"

echo "[bootstrap] writing railway MCP config"
cat > "$CONFIG" <<'JSON'
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "railway": {
      "command": ["railway", "mcp", "local"],
      "enabled": true,
      "type": "local"
    }
  }
}
JSON

echo "[bootstrap] starting opencode"
opencode service start

echo "[bootstrap] publishing server address + first backup"
curl -fsS -H "Authorization: Bearer $TOKEN" \
  "$BACKUP_URL/artifact/backup.mjs" -o "$DATA/backup.mjs"
node --no-warnings "$DATA/backup.mjs" || true

echo "[bootstrap] starting watchdog"
if [ -f "$DATA/tools/watchdog.sh" ]; then
  setsid nohup bash "$DATA/tools/watchdog.sh" >/dev/null 2>&1 < /dev/null &
fi

echo "[bootstrap] done"
