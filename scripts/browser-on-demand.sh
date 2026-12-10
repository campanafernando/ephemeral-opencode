#!/bin/bash
# browser-on-demand.sh — stop | start | status for the Selkies browser (L0).
#
# The browser service (linuxserver Chromium + Selkies, volume /config) is the
# expensive always-on piece: keep it scaled down unless someone is driving it.
# `stop` removes the active deployment only — service, volume (/config
# profile + logins) and the public Selkies domain are kept. `start` rebuilds
# the L0 stage (browser/) onto the same service; variables, volume and domain
# are untouched because the service itself is never deleted.
#
# Manual start runbook:
#   1. scripts/browser-on-demand.sh start
#      (portable path: `railway up --ci` of the browser/ stage. On hosts
#      where the CLI upload fails — e.g. "Indexing... prefix not found" —
#      start via the Railway MCP instead: tools.railway.deploy with
#      path=<repo>/browser and service_id=<browser service>; same stage,
#      same service/volume/domain.)
#   2. Wait for browse to report connected=true (the extension in the fresh
#      Chromium re-discovers the local relay on its own; cold start ~1 min).
#   3. Reopen the working tabs if the profile session did not restore them
#      (tabs are disposable; logins live in /config and survive).
#
# The browser-idle-stop automation (every 15 min) is the only automatic
# caller of `stop`: it re-checks browse status first and refuses while any
# tab is busy, lent or waiting on a human handoff, or used in the last
# 30 min. A manual `stop` here is operator intent and skips that guard.
#
# Usage:
#   browser-on-demand.sh [stop|start|status]
# Env:
#   BROWSER_SERVICE       service name (default: browser)
#   BROWSER_ENVIRONMENT   environment name (default: production)
#   RAILWAY_PROJECT_ID    optional; passed as -p when set (else CLI link)
#   BROWSER_STAGE         L0 build context (default: <repo>/browser)
#   BROWSER_ONDEMAND_DRY_RUN  1 to print stop/start commands instead of running
set -u

MODE="${1:-status}"
SERVICE="${BROWSER_SERVICE:-browser}"
ENVIRONMENT="${BROWSER_ENVIRONMENT:-production}"
DRY_RUN="${BROWSER_ONDEMAND_DRY_RUN:-0}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
STAGE="${BROWSER_STAGE:-${REPO_ROOT}/browser}"

PROJECT_ARGS=()
[ -n "${RAILWAY_PROJECT_ID:-}" ] && PROJECT_ARGS=(-p "${RAILWAY_PROJECT_ID}")

log() { echo "[browser-on-demand $(date -u +%FT%TZ)] $*"; }

# Active deployment id (first SUCCESS row), empty when scaled down/none.
active_deployment() {
  railway deployment list -s "${SERVICE}" -e "${ENVIRONMENT}" "${PROJECT_ARGS[@]}" --limit 5 2>/dev/null \
    | awk -F'|' '$2 ~ /SUCCESS/ {gsub(/^[ \t]+|[ \t]+$/, "", $1); print $1; exit}'
}

run() {
  if [ "${DRY_RUN}" = "1" ]; then
    log "dry-run: $*"
  else
    log "run: $*"
    "$@"
  fi
}

cmd_status() {
  local dep
  dep="$(active_deployment)"
  if [ -n "${dep}" ]; then
    echo "service=${SERVICE} env=${ENVIRONMENT} state=up deployment=${dep}"
  else
    echo "service=${SERVICE} env=${ENVIRONMENT} state=down deployment=none"
  fi
  echo "stage=${STAGE}"
}

cmd_stop() {
  local dep
  dep="$(active_deployment)"
  if [ -z "${dep}" ]; then
    log "stop: no active deployment; already down"
    exit 0
  fi
  run railway down -s "${SERVICE}" -e "${ENVIRONMENT}" "${PROJECT_ARGS[@]}" -y
  [ "${DRY_RUN}" = "1" ] && exit 0
  log "stop: service ${SERVICE} scaled down (service/volume/domain kept); start with: $0 start"
}

cmd_start() {
  local dep
  dep="$(active_deployment)"
  if [ -n "${dep}" ]; then
    log "start: already up (deployment ${dep}); nothing to do"
    exit 0
  fi
  [ -f "${STAGE}/Dockerfile" ] || { log "start: L0 stage not found at ${STAGE} (need Dockerfile)"; exit 1; }
  if [ "${DRY_RUN}" = "1" ]; then
    run railway up "${STAGE}" -s "${SERVICE}" -e "${ENVIRONMENT}" "${PROJECT_ARGS[@]}" -c -y
    exit 0
  fi
  log "run: railway up ${STAGE} -s ${SERVICE} -e ${ENVIRONMENT} -c -y"
  if ! railway up "${STAGE}" -s "${SERVICE}" -e "${ENVIRONMENT}" "${PROJECT_ARGS[@]}" -c -y; then
    log "start: CLI deploy failed; fallback: Railway MCP tools.railway.deploy path=${STAGE} service=${SERVICE} (then re-run status)"
    exit 1
  fi
  # CI mode streams the build; poll briefly for the deployment to go live.
  local waited=0
  while [ "${waited}" -lt 180 ]; do
    dep="$(active_deployment)"
    [ -n "${dep}" ] && break
    sleep 10
    waited=$((waited + 10))
  done
  if [ -n "${dep}" ]; then
    log "start: up (deployment ${dep}). Next: confirm browse connected=true, reopen tabs if the session did not restore."
  else
    log "start: no SUCCESS deployment after ${waited}s; check: railway deployment list -s ${SERVICE} -e ${ENVIRONMENT}; fallback: Railway MCP tools.railway.deploy path=${STAGE} service=${SERVICE}"
    exit 1
  fi
}

case "${MODE}" in
  stop) cmd_stop ;;
  start) cmd_start ;;
  status) cmd_status ;;
  *) echo "usage: $0 [stop|start|status]" >&2; exit 64 ;;
esac
