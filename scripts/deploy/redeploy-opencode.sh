#!/usr/bin/env bash
# redeploy-opencode.sh — safe image-only redeploy of Railway service `opencode`.
#
# RUN THIS FROM OUTSIDE THE TARGET CONTAINER (workstation / another service).
# Running it inside an OpenCode session kills the process that is deploying.
#
# What it does: preflight -> verified local backup (+ optional remote snapshot)
# -> pause watchdog -> `railway up` from opencode/ -> wait for boot -> gates
# -> automatic rollback to the previous deployment on failure.
#
# No secrets are read or printed: the API password is read inside the container
# and used in the same SSH command. Status is appended as JSONL.
#
# Env overrides:
#   OPENCODE_REPO   repo root (default: derived from this script's location)
#   STATUS_FILE     JSONL status path (default ./redeploy-opencode-status.json)
#   ALLOW_LOCAL_ONLY=1  proceed when the remote backup service is full (ENOSPC)
#   FORCE_INSIDE=1      allow running inside an OpenCode session (dangerous)
set -Eeuo pipefail
umask 077

PROJECT_ID="${PROJECT_ID:-}"
[ -n "$PROJECT_ID" ] || { echo "FAIL: PROJECT_ID env required (set it locally, never commit it)" >&2; exit 2; }
ENVIRONMENT="${ENVIRONMENT:-production}"
SERVICE="${SERVICE:-opencode}"
REPO="${OPENCODE_REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
APP_DIR="$REPO/opencode"
STATUS_FILE="${STATUS_FILE:-$PWD/redeploy-opencode-status.json}"
ALLOW_LOCAL_ONLY="${ALLOW_LOCAL_ONLY:-0}"
FORCE_INSIDE="${FORCE_INSIDE:-0}"

TMP="$(mktemp -d "${TMPDIR:-/tmp}/opencode-redeploy.XXXXXX")"
PHASE=preflight
PREV_DEPLOY=""
NEW_DEPLOY=""
TUNNEL=""
DEPLOYED=0

cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT
trap 'rc=$?; if [ "$rc" -ne 0 ]; then status 0 "aborted rc=$rc line=$LINENO"; fi; exit "$rc"' ERR

now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
log() { printf '[%s] %s\n' "$(now)" "$*" >&2; }

status() { # ok note [extra-json]
  PHASE="$PHASE" OK="$1" NOTE="$2" EXTRA="${3:-}" PREV="$PREV_DEPLOY" NEW="$NEW_DEPLOY" TUNNEL="$TUNNEL" \
    node -e '
      const o={at:new Date().toISOString(),phase:process.env.PHASE,ok:process.env.OK==="1",note:process.env.NOTE};
      for(const k of ["prev","new","tunnel"]){const v=process.env[k.toUpperCase()];if(v)o[k]=v}
      if(process.env.EXTRA){try{Object.assign(o,JSON.parse(process.env.EXTRA))}catch{}}
      console.log(JSON.stringify(o));' >>"$STATUS_FILE" 2>/dev/null || true
}

die() { status 0 "$1" '{"fatal":true}'; log "FAIL: $1"; exit "${2:-1}"; }

usage() { sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; }

case "${1:-}" in -h|--help) usage; exit 0 ;; esac

# ---------------------------------------------------------------- preflight
mkdir -p "$(dirname "$STATUS_FILE")"
: >>"$STATUS_FILE"

if [ -n "${OPENCODE_SESSION_ID:-}" ] && [ "$FORCE_INSIDE" != "1" ]; then
  die "refusing to run inside an OpenCode session (the deploy would kill it); run from a workstation or set FORCE_INSIDE=1" 2
fi

for bin in railway node tar git sha256sum; do
  command -v "$bin" >/dev/null 2>&1 || die "missing required tool: $bin" 3
done

[ -f "$APP_DIR/Dockerfile" ] || die "not found: $APP_DIR/Dockerfile (set OPENCODE_REPO)" 3
[ -f "$APP_DIR/boot.sh" ] || die "not found: $APP_DIR/boot.sh" 3
bash -n "$APP_DIR/boot.sh" || die "boot.sh syntax error" 3

grep -q '@opencode/cli@2.4.6' "$APP_DIR/Dockerfile" || die "Dockerfile does not pin @opencode/cli@2.4.6" 3
grep -q '@opencode/browse@0.3.1' "$APP_DIR/Dockerfile" || die "Dockerfile does not pin @opencode/browse@0.3.1" 3
grep -q 'tini' "$APP_DIR/Dockerfile" || die "Dockerfile does not install tini" 3

if ! grep -Eq '^ENTRYPOINT[[:space:]]*\[.*tini.*opencode-boot.*\]' "$APP_DIR/Dockerfile"; then
  cat >&2 <<'EOF'
BLOCKING: tini is installed but is NOT PID 1 (ENTRYPOINT still starts boot.sh).
Apply to opencode/Dockerfile before deploying:

  -ENTRYPOINT ["/usr/local/bin/opencode-boot"]
  +ENTRYPOINT ["/usr/bin/tini","-g","-s","--","/usr/local/bin/opencode-boot"]
  +STOPSIGNAL SIGTERM

Without this the redeploy will not fix the zombie/pids leak.
EOF
  die "Dockerfile entrypoint does not wrap boot.sh with tini" 3
fi

grep -Eq '^STOPSIGNAL[[:space:]]+SIGTERM' "$APP_DIR/Dockerfile" || die "Dockerfile missing STOPSIGNAL SIGTERM" 3

PIN_COMMIT="$(git -C "$REPO" rev-parse HEAD 2>/dev/null || echo unknown)"
PIN_HASH="$(sha256sum "$APP_DIR/Dockerfile" "$APP_DIR/boot.sh" "$APP_DIR/opencode.default.json" | sha256sum | cut -d' ' -f1)"

# ---------------------------------------------------------------- helpers
list_deploys() {
  timeout 60 railway deployment list -s "$SERVICE" -p "$PROJECT_ID" -e "$ENVIRONMENT" --limit "${1:-10}" --json
}

rows() { # file -> [{id,createdAt,status,digest,instances}]
  node -e '
    const fs=require("fs");
    const j=JSON.parse(fs.readFileSync(process.argv[1],"utf8"));
    const a=Array.isArray(j)?j:(j.deployments||(j.edges||[]).map(e=>e.node||e));
    console.log(JSON.stringify(a.map(d=>({
      id:d.id,createdAt:d.createdAt,status:d.status,
      digest:d.meta?.imageDigest||""
    }))));' "$1"
}

# Emits one JSON line with runtime facts. Secrets stay inside the SSH session.
collect() {
  timeout 180 railway ssh -s "$SERVICE" -p "$PROJECT_ID" -e "$ENVIRONMENT" -- bash -s <<'EOS'
set -u
SJ=/root/.local/state/opencode/service.json
URL=""; PW=""; INFO="{}"; B="{}"
if [ -f "$SJ" ]; then
  URL=$(node -p "require('$SJ').url" 2>/dev/null || true)
  PW=$(node -p "require('$SJ').password" 2>/dev/null || true)
fi
if [ -n "$URL" ] && [ -n "$PW" ]; then
  A=$(printf 'opencode:%s' "$PW" | base64 -w0)
  INFO=$(curl -fsS --max-time 6 -H "Authorization: Basic $A" "$URL/api/info" 2>/dev/null || echo '{}')
fi
B=$(browse status --json 2>/dev/null || echo '{}')
SESS=$(node --no-warnings -e 'const {DatabaseSync}=require("node:sqlite");try{const d=new DatabaseSync("/root/.local/share/opencode/opencode.db",{readOnly:true});console.log(d.prepare("select count(*) c from session_v2").get().c)}catch(e){console.log(-1)}' 2>/dev/null || echo -1)
DB=$(stat -c%s /root/.local/share/opencode/opencode.db 2>/dev/null || echo 0)
FREE=$(df -k --output=avail /root 2>/dev/null | tail -1 | tr -d ' ')
Z=$(ps -eo stat= | awk '$1 ~ /^Z/{c++} END{print c+0}')
WD=$(pgrep -fc '/root/.local/share/opencode/watchdog.sh' 2>/dev/null || true); WD=${WD:-0}
CLI=$(opencode --version 2>/dev/null | head -1 | tr -dc '0-9.')
BRP=$(node -p "require('/usr/local/lib/node_modules/@opencode/browse/package.json').version" 2>/dev/null || true)
PIDS=$(cat /sys/fs/cgroup/pids.current 2>/dev/null || echo 0)
PID1=$(cat /proc/1/comm 2>/dev/null || echo unknown)
MARK=$(test -f /root/.opencode-migration-v1 && echo 1 || echo 0)
INFO="$INFO" B="$B" SESS="$SESS" DB="$DB" FREE="$FREE" Z="$Z" WD="$WD" CLI="$CLI" BRP="$BRP" PIDS="$PIDS" PID1="$PID1" MARK="$MARK" node -e '
  const info=JSON.parse(process.env.INFO||"{}"); const b=JSON.parse(process.env.B||"{}");
  console.log(JSON.stringify({
    pid1:process.env.PID1, pids:Number(process.env.PIDS), zombies:Number(process.env.Z),
    cli:process.env.CLI||"", browsePkg:process.env.BRP||"",
    connected:!!b.connected, relay:b.relay||null, extension:b.extension||null,
    serviceVersion:info.version||null,
    tunnel:(info.urls||[]).find(u=>String(u).startsWith("https://"))||null,
    hostname:info.hostname||null, sessions:Number(process.env.SESS), dbBytes:Number(process.env.DB),
    freeKB:Number(process.env.FREE), watchdog:Number(process.env.WD), marker:process.env.MARK==="1"
  }));'
EOS
}

cat >"$TMP/gates.js" <<'NODE'
const fs=require('fs');
const s=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
const mode=process.argv[3]||'full';
const want=JSON.parse(process.env.WANT||'{}');
const fatal=[],warn=[];
if(mode==='full'){
  if(s.pid1!=='tini') fatal.push(`pid1=${s.pid1} want tini`);
  if(!(s.pids>0&&s.pids<400)) fatal.push(`pids=${s.pids} want <400`);
  if(!(s.zombies<10)) fatal.push(`zombies=${s.zombies} want <10`);
  if(!(s.watchdog>=1)) warn.push('watchdog not running');
  if(!(s.freeKB>102400)) warn.push(`disk free ${s.freeKB}KB <100MB`);
  if(!s.connected) fatal.push('browse not connected');
  if(s.relay?.version!=='0.3.1') fatal.push(`browse relay=${s.relay?.version}`);
  if(s.extension&&s.extension.protocolCompatible!==true) fatal.push('extension protocol incompatible');
}
if(String(s.cli)!=='2.4.6') fatal.push(`cli=${s.cli} want 2.4.6`);
if(String(s.browsePkg)!=='0.3.1') fatal.push(`browse=${s.browsePkg} want 0.3.1`);
if(String(s.serviceVersion)!=='2.4.6') fatal.push(`service=${s.serviceVersion} want 2.4.6`);
if(want.tunnel&&s.tunnel!==want.tunnel) fatal.push(`tunnel changed: ${s.tunnel} != ${want.tunnel}`);
if(typeof want.sessions==='number'&&want.sessions>=0&&!(s.sessions>=want.sessions)) fatal.push(`sessions ${s.sessions} < ${want.sessions}`);
if(typeof want.dbBytes==='number'&&want.dbBytes>0&&!(s.dbBytes>=want.dbBytes*0.95)) fatal.push(`db ${s.dbBytes} < 95% of ${want.dbBytes}`);
console.log(JSON.stringify({ok:fatal.length===0,fatal,warn,state:s}));
process.exit(fatal.length?1:0);
NODE

wait_state() { # max_tries sleep_s
  local i out
  for i in $(seq 1 "$1"); do
    out=$(collect 2>/dev/null | sed -n '/^{/p' | tail -1 || true)
    if [ -n "$out" ]; then printf '%s' "$out"; return 0; fi
    sleep "$2"
  done
  return 1
}

rollback() { # reason
  PHASE=rollback
  log "ROLLBACK: $1 -> $PREV_DEPLOY"
  status 0 "rollback: $1" "{\"target\":\"$PREV_DEPLOY\"}"
  if ! railway api 'mutation($id:String!){deploymentRollback(id:$id)}' --raw-var id="$PREV_DEPLOY" >/dev/null 2>&1; then
    log "API rollback failed. Dashboard: Deployments -> $PREV_DEPLOY -> Rollback"
    exit 7
  fi
  local s i
  for i in $(seq 1 30); do
    s=$(collect 2>/dev/null | sed -n '/^{/p' | tail -1 || true)
    if [ -n "$s" ]; then
      printf '%s' "$s" >"$TMP/rb.json"
      if WANT="{\"tunnel\":\"$TUNNEL\"}" node "$TMP/gates.js" "$TMP/rb.json" pre >"$TMP/rb.out" 2>/dev/null; then
        status 1 "rollback verified" "{\"target\":\"$PREV_DEPLOY\"}"
        log "rollback verified; tunnel=$TUNNEL"
        exit 6
      fi
    fi
    sleep 10
  done
  log "rollback issued but health not confirmed; inspect: railway logs -s $SERVICE -d -n 200"
  exit 6
}

# ---------------------------------------------------------------- capture
PHASE=preflight
log "reading current deployment"
list_deploys 5 >"$TMP/d.json" || die "railway deployment list failed (auth/link?)" 3
PREV_DEPLOY=$(rows "$TMP/d.json" | node -e 'const fs=require("fs");const a=JSON.parse(fs.readFileSync(0,"utf8"));process.stdout.write(a[0]?.id||"")')
[ -n "$PREV_DEPLOY" ] || die "could not determine current deployment id" 3
log "previous deployment: $PREV_DEPLOY"

log "collecting pre-deploy state over SSH"
STATE_PRE=$(wait_state 6 5) || die "cannot collect state via 'railway ssh' (SSH key missing?)" 3
printf '%s' "$STATE_PRE" >"$TMP/pre.json"
WANT='{}' node "$TMP/gates.js" "$TMP/pre.json" pre >"$TMP/pre.out" || { cat "$TMP/pre.out" >&2; die "pre-deploy state already unhealthy" 3; }
TUNNEL=$(node -p 'JSON.parse(process.argv[1]).tunnel||""' "$STATE_PRE")
PRE_SESSIONS=$(node -p 'JSON.parse(process.argv[1]).sessions??-1' "$STATE_PRE")
PRE_DB=$(node -p 'JSON.parse(process.argv[1]).dbBytes||0' "$STATE_PRE")
PRE_FREE=$(node -p 'JSON.parse(process.argv[1]).freeKB||0' "$STATE_PRE")
log "tunnel=$TUNNEL sessions=$PRE_SESSIONS free=${PRE_FREE}KB"
[ -n "$TUNNEL" ] || die "no tunnel URL in /api/info; refusing to redeploy blind" 3
node -e 'process.exit(JSON.parse(process.argv[1]).marker?0:1)' "$STATE_PRE" \
  || die "first-boot marker missing: boot.sh would restore an old snapshot and delete service.json" 3
[ "$PRE_FREE" -ge 307200 ] || die "less than 300MB free on /root ($PRE_FREE KB); free space first" 3

status 1 "preflight ok" "{\"prev\":\"$PREV_DEPLOY\",\"tunnel\":\"$TUNNEL\",\"sessions\":$PRE_SESSIONS,\"pin\":{\"commit\":\"$PIN_COMMIT\",\"files\":\"$PIN_HASH\"}}"

# ---------------------------------------------------------------- backup
PHASE=backup
log "creating verified local snapshot (DB VACUUM INTO + config bundle with service.json)"
BACKUP_OUT=$(timeout 900 railway ssh -s "$SERVICE" -p "$PROJECT_ID" -e "$ENVIRONMENT" -- bash -s <<'EOS'
set -euo pipefail
TS=$(date -u +%Y%m%dT%H%M%SZ)
OUT=/root/.redeploy
mkdir -p "$OUT"; chmod 700 "$OUT"
tar -czf "$OUT/config-$TS.tar.gz" -C /root .config/opencode .local/state/opencode
ST=$(mktemp -d /tmp/predeploy-XXXXXX)
trap 'rm -rf "$ST"' EXIT
mkdir -p "$ST/.local/share/opencode"
DB="$ST/.local/share/opencode/opencode.db"
node --no-warnings -e '
  const {DatabaseSync}=require("node:sqlite");
  const p=process.argv[1];
  const db=new DatabaseSync("/root/.local/share/opencode/opencode.db");
  db.exec("VACUUM INTO \x27"+p.replace(/\x27/g,"\x27\x27")+"\x27");
  db.close();
  const c=new DatabaseSync(p,{readOnly:true});
  const r=c.prepare("PRAGMA integrity_check").get().integrity_check;
  const n=c.prepare("select count(*) c from session_v2").get().c;
  c.close();
  if(r!=="ok") throw new Error("integrity_check="+r);
  console.log("sessions="+n);
' "$DB"
tar -czf "$OUT/predeploy-$TS.tar.gz" -C "$ST" .
tar -tzf "$OUT/predeploy-$TS.tar.gz" | grep -q '.local/share/opencode/opencode.db'
sha256sum "$OUT/predeploy-$TS.tar.gz"
ls -l "$OUT"/predeploy-*.tar.gz | tail -1
EOS
) || die "local snapshot failed" 4

echo "$BACKUP_OUT" >"$TMP/backup.out"
BACKUP_FILE=$(printf '%s\n' "$BACKUP_OUT" | grep -o '/root/\.redeploy/predeploy-[^ ]*\.tar\.gz' | tail -1 || true)
BACKUP_SHA=$(printf '%s\n' "$BACKUP_OUT" | grep -oE '^[0-9a-f]{64}' | tail -1 || true)
[ -n "$BACKUP_FILE" ] || die "local snapshot path not reported" 4
log "local snapshot: $BACKUP_FILE sha256=${BACKUP_SHA:-?}"
status 1 "local snapshot ok" "{\"file\":\"$BACKUP_FILE\",\"sha256\":\"${BACKUP_SHA:-}\"}"

log "attempting remote snapshot (may fail: backup service is full)"
REMOTE_OUT=$(timeout 900 railway ssh -s "$SERVICE" -p "$PROJECT_ID" -e "$ENVIRONMENT" -- bash -s <<'EOS' 2>&1 || true
node --no-warnings /root/.local/share/opencode/backup.mjs || true
tail -n 4 /root/.local/share/opencode/log/backup.log 2>/dev/null || true
EOS
)
if printf '%s' "$REMOTE_OUT" | grep -Eq 'snapshot [0-9]+ uploaded'; then
  status 1 "remote snapshot ok" '{}'
else
  if [ "$ALLOW_LOCAL_ONLY" = "1" ]; then
    log "WARN: remote snapshot failed (backup service ENOSPC); continuing because ALLOW_LOCAL_ONLY=1"
    status 1 "remote snapshot failed, local-only accepted" '{"warn":"remote_backup_failed"}'
  else
    die "remote snapshot failed (backup service ENOSPC). Fix/expand backup, or re-run with ALLOW_LOCAL_ONLY=1 to accept the verified local snapshot" 4
  fi
fi

# ---------------------------------------------------------------- pause watchdog
PHASE=deploy
log "pausing watchdog in the running container"
railway ssh -s "$SERVICE" -p "$PROJECT_ID" -e "$ENVIRONMENT" -- bash -s <<'EOS' >/dev/null 2>&1 || true
pkill -STOP -f '/root/.local/share/opencode/watchdog.sh' 2>/dev/null || true
pgrep -af '/root/.local/share/opencode/watchdog.sh' 2>/dev/null || true
EOS

# ---------------------------------------------------------------- deploy
START_EPOCH=$(date +%s)
status 1 "build+deploy started" "{\"pin\":{\"commit\":\"$PIN_COMMIT\",\"files\":\"$PIN_HASH\"}}"
log "railway up from $APP_DIR (build context must be opencode/ only)"
( cd "$APP_DIR" && railway up --ci -s "$SERVICE" -p "$PROJECT_ID" -e "$ENVIRONMENT" ) 2>&1 | tee "$TMP/up.log"
DEPLOYED=1

log "locating new deployment"
for _ in $(seq 1 60); do
  list_deploys 10 >"$TMP/d.json" 2>/dev/null || true
  NEW_DEPLOY=$(rows "$TMP/d.json" 2>/dev/null | PREV="$PREV_DEPLOY" START="$START_EPOCH" node -e '
    const fs=require("fs");let a=[];try{a=JSON.parse(fs.readFileSync(0,"utf8"))}catch{}
    const prev=process.env.PREV,start=Number(process.env.START)-120;
    const hit=a.find(r=>r.id!==prev&&Date.parse(r.createdAt)/1000>=start);
    process.stdout.write(hit?.id||"");' || true)
  [ -n "$NEW_DEPLOY" ] && break
  sleep 5
done
[ -n "$NEW_DEPLOY" ] || rollback "new deployment not found after build"
log "new deployment: $NEW_DEPLOY"
status 1 "deployment created" "{\"deployment\":\"$NEW_DEPLOY\"}"

log "waiting for boot (ready in logs)"
READY=0
for _ in $(seq 1 90); do
  list_deploys 10 >"$TMP/d.json" 2>/dev/null || true
  ROW=$(rows "$TMP/d.json" 2>/dev/null | ID="$NEW_DEPLOY" node -e '
    const fs=require("fs");let a=[];try{a=JSON.parse(fs.readFileSync(0,"utf8"))}catch{}
    const r=a.find(x=>x.id===process.env.ID);
    process.stdout.write(r?`${r.status}|${r.digest}`:"unknown|");' || true)
  DSTATUS=${ROW%%|*}
  case "$DSTATUS" in FAILED|CRASHED|REMOVED) rollback "deployment status=$DSTATUS" ;; esac
  if [ "$DSTATUS" = "SUCCESS" ]; then
    LOGS=$(timeout 60 railway logs "$NEW_DEPLOY" -s "$SERVICE" -p "$PROJECT_ID" -e "$ENVIRONMENT" -d -n 300 2>/dev/null || true)
    if printf '%s' "$LOGS" | grep -q 'ready'; then READY=1; break; fi
  fi
  sleep 10
done
[ "$READY" = "1" ] || rollback "boot never logged 'ready'"
log "boot reported ready; resuming watchdog if a stopped instance survived"
railway ssh -s "$SERVICE" -p "$PROJECT_ID" -e "$ENVIRONMENT" -- bash -s <<'EOS' >/dev/null 2>&1 || true
pkill -CONT -f '/root/.local/share/opencode/watchdog.sh' 2>/dev/null || true
EOS
log "running gates"

# ---------------------------------------------------------------- gates
PHASE=verify
GATE_OK=0
for _ in $(seq 1 12); do
  S=$(collect 2>/dev/null | sed -n '/^{/p' | tail -1 || true)
  if [ -n "$S" ]; then
    printf '%s' "$S" >"$TMP/new.json"
    if WANT="{\"tunnel\":\"$TUNNEL\",\"sessions\":$PRE_SESSIONS,\"dbBytes\":$PRE_DB}" node "$TMP/gates.js" "$TMP/new.json" full >"$TMP/gate.out" 2>/dev/null; then
      GATE_OK=1; break
    fi
  fi
  sleep 15
done

if [ "$GATE_OK" != "1" ]; then
  cat "$TMP/gate.out" >&2 || true
  rollback "health gates failed"
fi

IMG_DIGEST=$(list_deploys 10 2>/dev/null | ID="$NEW_DEPLOY" node -e 'const fs=require("fs");const j=JSON.parse(fs.readFileSync(0,"utf8"));const a=Array.isArray(j)?j:(j.deployments||(j.edges||[]).map(e=>e.node||e));const r=a.find(x=>x.id===process.env.ID);process.stdout.write(r?.meta?.imageDigest||"")' || true)
PHASE=done
status 1 "redeploy verified" "{\"deployment\":\"$NEW_DEPLOY\",\"digest\":\"$IMG_DIGEST\",\"gate\":$(cat "$TMP/gate.out")}"
log "SUCCESS deployment=$NEW_DEPLOY image=$IMG_DIGEST tunnel=$TUNNEL"
log "status file: $STATUS_FILE"
