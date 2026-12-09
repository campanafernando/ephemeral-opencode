#!/bin/bash
set -euo pipefail

# Template for /root/.local/share/opencode/browser-mcp.sh.
# Secrets stay in /root/.browser-cdp-token and /root/.browser-password.
TOKEN="$(cat /root/.browser-cdp-token)"
BPW="$(cat /root/.browser-password)"

# CDP base URL is env-configured for portability (default is host-neutral).
CDP_URL="${BROWSER_CDP_URL:-http://browser:9223}"

# Wake the serverless browser through its public Selkies endpoint.
# A 401 still wakes the service; ignore the result.
# Skip the wake quietly when BROWSER_PUBLIC_URL is unset.
if [ -n "${BROWSER_PUBLIC_URL:-}" ]; then
  curl -sS -o /dev/null -m 25 -u "opencode:${BPW}" \
    "${BROWSER_PUBLIC_URL}/" || true
fi

# Wait for the private CDP proxy to answer with the token.
for _ in $(seq 1 30); do
  if curl -fsS -m 2 -H "X-CDP-Token: ${TOKEN}" \
    "${CDP_URL}/json/version" >/dev/null 2>&1; then
    break
  fi
  sleep 2
done

exec npx -y @playwright/mcp@0.0.86 \
  --cdp-endpoint "${CDP_URL}" \
  --cdp-header "X-CDP-Token: ${TOKEN}"
