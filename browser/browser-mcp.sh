#!/bin/bash
set -euo pipefail

# Template for /root/.local/share/opencode/browser-mcp.sh.
# Secret stays in /root/.browser-cdp-token (never printed).
TOKEN="$(cat /root/.browser-cdp-token)"

# CDP base URL is env-configured for portability (default is host-neutral).
CDP_URL="${BROWSER_CDP_URL:-http://browser:9223}"

# Private-network wake only: there is no public-URL probe. On hosts that can
# sleep a service when it is idle (e.g. PaaS private networking), the TCP/HTTP
# connect to CDP_URL below is itself the wake — the first request may 502 or
# refuse while the container boots, so keep the bounded retry loop (30 x 2 s
# = 60 s). Do not add a public Selkies/web-UI probe here: it re-creates a
# public attack surface and re-pins wake to the visual desktop, which L2
# (headed Chromium under Xvfb) removes entirely.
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
