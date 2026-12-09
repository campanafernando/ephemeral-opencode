#!/usr/bin/env bash
# link-preserving-runner.sh — run the OpenCode redeploy from OUTSIDE, with the
# link identity exported off-volume first and re-proved afterwards.
#
#   ./link-preserving-runner.sh            # foreground (use tmux/systemd-run)
#   ./link-preserving-runner.sh --detach   # setsid+nohup, survives SSH logout
#
# Requires, in the same directory (copy them off the target first):
#   redeploy-opencode.sh   (preflight/backup/deploy/gates/rollback)
#   link-bundle.sh         (identity export/verify/restore)
#   opencode/              (build context: Dockerfile, boot.sh, default json)
#
# State/logs go to $OC_STATE_DIR (default ./oc-deploy-state), never to the
# target's /tmp. No secret is written to the status file.
set -Eeuo pipefail
umask 077

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE_DIR="${OC_STATE_DIR:-$PWD/oc-deploy-state}"
REPO="${OPENCODE_REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
BUNDLES="$STATE_DIR/bundles"
LOG="$STATE_DIR/runner.log"
STATUS="$STATE_DIR/runner-status.jsonl"

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%SZ)" "$*" | tee -a "$LOG" >&2; }
die() { status 0 "$1"; log "FAIL: $*"; exit "${2:-1}"; }

inside_target() {
  [ -n "${OPENCODE_SESSION_ID:-}" ] && return 0
  [ "${RAILWAY_SERVICE_NAME:-}" = "opencode" ] && return 0
  [ "$(cat /proc/1/comm 2>/dev/null || true)" = "tail" ] && return 0
  return 1
}

status() { # ok note [extra json]
  local ok="$1" note="$2" extra="${3:-}"
  mkdir -p "$STATE_DIR"
  OK="$ok" NOTE="$note" EXTRA="$extra" BUNDLE="${BUNDLE:-}" FP="${FP:-}" \
    DEPLOY_RC="${DEPLOY_RC:-}" LINK_RC="${LINK_RC:-}" \
    node -e '
      const o={at:new Date().toISOString(),ok:process.env.OK==="1",note:process.env.NOTE};
      for(const k of ["bundle","fp","deploy_rc","link_rc"]){
        const v=process.env[k.toUpperCase()]; if(v) o[k]=v;
      }
      try{Object.assign(o,JSON.parse(process.env.EXTRA||"{}"))}catch{}
      console.log(JSON.stringify(o));' >>"$STATUS" 2>/dev/null || true
}

if inside_target; then
  echo "refusing: this looks like the target opencode container." >&2
  echo "run from a workstation or a separate Railway service; the deploy kills this process." >&2
  exit 2
fi

case "$HERE" in /tmp/*) log "WARN: scripts are under /tmp; copy them off-box, /tmp dies with the container";; esac
case "$STATE_DIR" in /tmp/*) log "WARN: state is under /tmp; use OC_STATE_DIR on a durable disk";; esac

if [ "${1:-}" = "--detach" ] && [ "${OC_RUNNER_DETACHED:-0}" != "1" ]; then
  mkdir -p "$STATE_DIR"
  OC_RUNNER_DETACHED=1 setsid nohup "$0" >>"$LOG" 2>&1 </dev/null &
  echo "$!" >"$STATE_DIR/runner.pid"
  echo "detached pid=$! log=$LOG state=$STATE_DIR"
  exit 0
fi

mkdir -p "$STATE_DIR" "$BUNDLES"
: >>"$LOG"; : >>"$STATUS"

for f in "$HERE/link-bundle.sh" "$HERE/redeploy-opencode.sh"; do
  [ -x "$f" ] || die "missing/not executable: $f (copy it off-box first)" 3
done
[ -f "$REPO/opencode/Dockerfile" ] || [ -f "$HERE/opencode/Dockerfile" ] \
  || die "build context not found (set OPENCODE_REPO to the dir containing opencode/)" 3
[ -f "$REPO/opencode/Dockerfile" ] || REPO="$HERE"

log "runner start: host=$(hostname) repo=$REPO state=$STATE_DIR"
status 1 "runner started" "{\"repo\":\"$REPO\"}"

# 1) identity off-volume BEFORE touching production
log "exporting link identity (service.json + opentunnel + browse + DB)"
set +e
OUT="$(bash "$HERE/link-bundle.sh" export "$BUNDLES" 2>>"$LOG")"
EXPORT_RC=$?
set -e
[ "$EXPORT_RC" -eq 0 ] || die "identity export failed; not deploying" 4
BUNDLE="$(printf '%s\n' "$OUT" | sed -n 's/^BUNDLE=//p' | tail -1)"
FP="$(printf '%s\n' "$OUT" | sed -n 's/^FINGERPRINT=//p' | tail -1)"
[ -n "$BUNDLE" ] && [ -n "$FP" ] || die "export returned no bundle/fingerprint" 4
log "bundle=$BUNDLE fingerprint=$FP"
status 1 "identity exported" "{\"bundle\":\"$BUNDLE\",\"fp\":\"$FP\"}"

# 2) baseline: the public link must work BEFORE the deploy
log "proving current public link before deploy"
if ! PROVE_TRIES=3 bash "$HERE/link-bundle.sh" prove "$BUNDLE" 2>>"$LOG"; then
  die "current link is not reachable; fix connectivity before deploying" 10
fi
status 1 "baseline link ok" '{}'

# 3) record the deployment we would roll back to (read-only)
( cd "$REPO" && railway deployment list -s "${SERVICE:-opencode}" \
    -p "${PROJECT_ID:-00000000-0000-4000-8000-f2b796d41b99}" \
    -e "${ENVIRONMENT:-production}" --limit 3 --json ) \
  >"$STATE_DIR/deploys.pre.json" 2>>"$LOG" || true

# 4) deploy; the redeploy script does backup, gates and automatic rollback
log "starting redeploy (it owns gates + rollback)"
set +e
OPENCODE_REPO="$REPO" STATUS_FILE="$STATE_DIR/redeploy-status.jsonl" \
  ALLOW_LOCAL_ONLY="${ALLOW_LOCAL_ONLY:-0}" \
  bash "$HERE/redeploy-opencode.sh" >>"$LOG" 2>&1
DEPLOY_RC=$?
set -e
log "redeploy exit=$DEPLOY_RC"
status 1 "redeploy finished" "{\"deploy_rc\":\"$DEPLOY_RC\"}"

# 5) the link is the success criterion, even if the deploy failed/rolled back
log "re-verifying link identity (route+password+hostname, public auth)"
set +e
VERIFY_TRIES="${VERIFY_TRIES:-12}" bash "$HERE/link-bundle.sh" verify "$BUNDLE" 2>>"$LOG"
LINK_RC=$?
set -e

if [ "$LINK_RC" -ne 0 ]; then
  status 0 "LINK CHANGED: stop" "{\"deploy_rc\":\"$DEPLOY_RC\",\"link_rc\":\"$LINK_RC\"}"
  cat >&2 <<EOF
STOP — the link is not the same one in $BUNDLE.
Do NOT continue, do NOT deploy again, do NOT delete service.json or the volume.
  1. rollback to the previous deployment (redeploy script should have done it)
  2. restore the bundle:  ./link-bundle.sh restore "$BUNDLE" --yes
  3. if it still differs, the tunnel route was reissued server-side:
     human must re-pair / reissue; announce a new link only with approval.
EOF
  exit 11
fi

if [ "$DEPLOY_RC" -ne 0 ]; then
  status 0 "deploy failed but link preserved" "{\"deploy_rc\":\"$DEPLOY_RC\",\"link_rc\":\"$LINK_RC\"}"
  log "deploy failed (exit $DEPLOY_RC) but the link is intact; inspect redeploy-status.jsonl"
  exit "$DEPLOY_RC"
fi

status 1 "SUCCESS: link preserved" "{\"deploy_rc\":\"0\",\"link_rc\":\"0\"}"
log "SUCCESS: deploy verified and link preserved (fingerprint $FP)"
