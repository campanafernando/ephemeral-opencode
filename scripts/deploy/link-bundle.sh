#!/usr/bin/env bash
# link-bundle.sh — capture / verify the OpenCode tunnel identity OFF the volume.
#
# Runs from OUTSIDE the target container (workstation or another Railway
# service) and talks to it through short `railway ssh` calls. The target is
# read-only except for `restore`, which requires --yes.
#
#   link-bundle.sh export  [dir]   # pull service.json + opentunnel + browse + DB
#   link-bundle.sh verify  [dir]   # live fingerprint + public reachability gate
#   link-bundle.sh prove   [dir]   # public-only proof (no SSH), for after swap
#   link-bundle.sh restore [dir] --yes [--with-db]
#
# The bundle MUST include /root/.local/share/opentunnel/: it holds the tunnel
# hostname, account token, certificate and private key. backup.mjs does not
# copy it, so snapshots alone cannot restore the link.
#
# No secret is ever printed: route/password/token/key stay inside the bundle
# (mode 600) and only sha256 fingerprints reach stdout.
set -Eeuo pipefail
umask 077

SERVICE="${SERVICE:-opencode}"
PROJECT_ID="${PROJECT_ID:-}"
[ -n "$PROJECT_ID" ] || { echo "FAIL: PROJECT_ID env required (set it locally, never commit it)" >&2; exit 2; }
ENVIRONMENT="${ENVIRONMENT:-production}"
BUNDLE_ROOT="${BUNDLE_ROOT:-$PWD/link-bundles}"
VERIFY_TRIES="${VERIFY_TRIES:-12}"
VERIFY_SLEEP="${VERIFY_SLEEP:-15}"
SSH=(railway ssh -s "$SERVICE" -p "$PROJECT_ID" -e "$ENVIRONMENT" --)

log()  { printf '[%s] %s\n' "$(date -u +%H:%M:%SZ)" "$*" >&2; }
die()  { log "FAIL: $*"; exit "${2:-1}"; }

# Running this inside the target adds pids to a 936/1000 cgroup and the
# upload/swap would kill it. Refuse unless explicitly forced.
inside_target() {
  [ -n "${OPENCODE_SESSION_ID:-}" ] && return 0
  [ "${RAILWAY_SERVICE_NAME:-}" = "opencode" ] && return 0
  [ "$(cat /proc/1/comm 2>/dev/null || true)" = "tail" ] && return 0
  return 1
}
if inside_target && [ "${FORCE_INSIDE:-0}" != "1" ] && [ "${1:-}" != "-h" ] && [ "${1:-}" != "--help" ]; then
  die "run this from OUTSIDE the opencode container (FORCE_INSIDE=1 to override)" 2
fi

need() { command -v "$1" >/dev/null 2>&1 || die "missing tool: $1" 3; }
need railway; need node; need tar; need base64; need sha256sum

# ------------------------------------------------------------------ remote
remote_stage() { # ts skip_db  -> prints "FACTS {json}" and SHA lines
  local ts="$1" skip="$2"
  "${SSH[@]}" bash -s "$ts" "$skip" <<'EOS'
set -Eeuo pipefail
TS="$1"; SKIP_DB="$2"
D="/tmp/link-bundle-$TS"
rm -rf "$D"; mkdir -p "$D/small/.config/opencode" "$D/small/.local/state/opencode" \
  "$D/small/.local/share/browse" "$D/db"
cp -a /root/.config/opencode/service.json        "$D/small/.config/opencode/service.json"
cp -a /root/.config/opencode/opencode.json      "$D/small/.config/opencode/opencode.json" 2>/dev/null || true
cp -a /root/.local/state/opencode/service.json  "$D/small/.local/state/opencode/service.json" 2>/dev/null || true
cp -a /root/.local/share/opentunnel             "$D/small/.local/share/opentunnel"
for f in browser-tokens.json browsers.json config.json relay-token; do
  cp -a "/root/.local/share/browse/$f" "$D/small/.local/share/browse/$f" 2>/dev/null || true
done
opencode api get /api/info > "$D/small/info.json" 2>/dev/null || true
tar -czf "$D/small.tgz" -C "$D/small" .
if [ "$SKIP_DB" != "1" ]; then
  node --no-warnings -e '
    const {DatabaseSync}=require("node:sqlite");
    const out=process.argv[1];
    const db=new DatabaseSync("/root/.local/share/opencode/opencode.db");
    db.exec("VACUUM INTO \x27"+out.replace(/\x27/g,"\x27\x27")+"\x27");
    db.close();
    const c=new DatabaseSync(out,{readOnly:true});
    const r=c.prepare("PRAGMA integrity_check").get().integrity_check;
    const n=c.prepare("select count(*) c from session_v2").get().c;
    c.close();
    if(r!=="ok"){console.error("integrity="+r);process.exit(1)}
    console.log("db integrity=ok sessions="+n);
  ' "$D/db/opencode.db"
  tar -czf "$D/db.tgz" -C "$D/db" .
fi
FACTS=$(D="$D" node --no-warnings -e '
  const fs=require("fs"),c=require("crypto"),p=require("path");
  const D=process.env.D;
  const rd=f=>{try{return JSON.parse(fs.readFileSync(f,"utf8"))}catch{return null}};
  const svc=rd("/root/.config/opencode/service.json")||{};
  const tun=rd("/root/.local/share/opentunnel/default/tunnel.json")||{};
  const info=rd(p.join(D,"small/info.json"))||{};
  const h=x=>c.createHash("sha256").update(String(x)).digest("hex");
  const route=(svc.remote||{}).route||"";
  let sessions=-1, dbBytes=0;
  try{const {DatabaseSync}=require("node:sqlite");
    const d=new DatabaseSync("/root/.local/share/opencode/opencode.db",{readOnly:true});
    sessions=d.prepare("select count(*) c from session_v2").get().c; d.close();
    dbBytes=fs.statSync("/root/.local/share/opencode/opencode.db").size;
  }catch{}
  console.log(JSON.stringify({
    route_sha256:h(route), route_len:String(route).length,
    password_sha256:h(svc.password||""), password_len:String(svc.password||"").length,
    hostname_sha256:h(tun.hostname||""), hostname_len:String(tun.hostname||"").length,
    tunnel_id:tun.id||"", cert_expiry:tun.certificateExpiry||"",
    url:(info.urls||[]).find(u=>String(u).startsWith("https://"))||
        (route&&tun.hostname?`https://${route}.${tun.hostname}`:""),
    version:info.version||"", sessions, db_bytes:dbBytes,
    fingerprint:h(route+"\0"+(tun.hostname||"")+"\0"+(svc.password||""))
  }));')
  echo "FACTS $FACTS"
  sha256sum "$D/small.tgz"
  if [ -f "$D/db.tgz" ]; then sha256sum "$D/db.tgz"; fi
EOS
}

pull() { # remote local
  local remote="$1" dst="$2" tmp="$2.part"
  if [ "${PULL_MODE:-b64}" = "cat" ]; then
    "${SSH[@]}" "cat '$remote'" >"$tmp" 2>/dev/null || { rm -f "$tmp"; return 1; }
  else
    "${SSH[@]}" "base64 -w0 '$remote'" 2>/dev/null | tr -d '\r\n ' | base64 -d >"$tmp" \
      || { rm -f "$tmp"; return 1; }
  fi
  [ -s "$tmp" ] && mv "$tmp" "$dst"
}

remote_facts() { # output -> "FACTS {json}" line
  printf '%s\n' "$1" | sed -n 's/^FACTS //p' | tail -1
}

manifest_from_dir() { # dir [facts.json] -> one JSON line (no plaintext secrets)
  node --no-warnings -e '
    const fs=require("fs"),c=require("crypto"),p=require("path");
    const d=process.argv[1];
    let facts={}; try{facts=JSON.parse(fs.readFileSync(process.argv[2]||"/dev/null"))}catch{}
    const rd=f=>{try{return JSON.parse(fs.readFileSync(p.join(d,f),"utf8"))}catch{return {}}};
    const h=x=>c.createHash("sha256").update(String(x)).digest("hex");
    const svc=rd(".config/opencode/service.json");
    const tun=rd(".local/share/opentunnel/default/tunnel.json");
    const info=rd("info.json");
    const route=(svc.remote||{}).route||"";
    const url=(info.urls||[]).find(u=>String(u).startsWith("https://"))||"";
    const files={};
    for(const f of [".config/opencode/service.json",".config/opencode/opencode.json",
      ".local/share/opentunnel/default/tunnel.json",".local/share/opentunnel/default/token",
      ".local/share/browse/browser-tokens.json",".local/share/browse/browsers.json"]){
      try{files[f]=h(fs.readFileSync(p.join(d,f)))}catch{}
    }
    console.log(JSON.stringify({
      created_at:new Date().toISOString(),
      route_sha256:h(route), route_len:String(route).length,
      password_sha256:h(svc.password||""), password_len:String(svc.password||"").length,
      hostname_sha256:h(tun.hostname||""), hostname_len:String(tun.hostname||"").length,
      tunnel_id:tun.id||"", cert_expiry:tun.certificateExpiry||"",
      url, url_sha256:h(url), version:info.version||facts.version||"",
      sessions:facts.sessions??-1, db_bytes:facts.db_bytes??0,
      fingerprint:h(route+"\0"+(tun.hostname||"")+"\0"+(svc.password||"")),
      files
    },null,1));
  ' "$1" "${2:-}"
}

# ------------------------------------------------------------------ commands
cmd_export() {
  local out="${1:-$BUNDLE_ROOT}" ts dir facts
  mkdir -p "$out"; out="$(cd "$out" && pwd)"
  chmod 700 "$out" 2>/dev/null || true
  ts="$(date -u +%Y%m%dT%H%M%SZ)"; dir="$out/link-$ts"; mkdir -p "$dir"; chmod 700 "$dir"
  log "staging identity on target (/tmp only, no volume writes)"
  local raw; raw="$(remote_stage "$ts" "${SKIP_DB:-0}")" || die "remote staging failed (pids/EAGAIN or ssh)" 4
  facts="$(remote_facts "$raw")"; [ -n "$facts" ] || die "target did not return facts" 4
  printf '%s' "$facts" >"$dir/facts.target.json"

  log "pulling small bundle"
  pull "/tmp/link-bundle-$ts/small.tgz" "$dir/small.tgz" || die "pull small.tgz failed (retry PULL_MODE=cat)" 5
  tar -tzf "$dir/small.tgz" >/dev/null || die "small.tgz corrupt" 5
  tar -xzf "$dir/small.tgz" -C "$dir"

  if [ "${SKIP_DB:-0}" != "1" ]; then
    log "pulling DB snapshot (~185 MB; may take minutes)"
    pull "/tmp/link-bundle-$ts/db.tgz" "$dir/db.tgz" || die "pull db.tgz failed" 5
    tar -tzf "$dir/db.tgz" >/dev/null || die "db.tgz corrupt" 5
    local want got
    want="$(printf '%s\n' "$raw" | awk -v f="/tmp/link-bundle-$ts/db.tgz" '$2==f{print $1}')"
    got="$(sha256sum "$dir/db.tgz" | cut -d' ' -f1)"
    [ -z "$want" ] || [ "$want" = "$got" ] || die "db.tgz sha mismatch" 5
  fi

  manifest_from_dir "$dir" "$dir/facts.target.json" >"$dir/manifest.json"
  local fp tgt; fp="$(node -p 'require(process.argv[1]).fingerprint' "$dir/manifest.json")"
  tgt="$(node -p 'require(process.argv[1]).fingerprint' "$dir/facts.target.json")"
  [ "$fp" = "$tgt" ] || die "fingerprint mismatch after transport" 5
  node -e 'const m=require(process.argv[1]);
    if(!m.route_len||!m.password_len||!m.hostname_len||!m.url) process.exit(1)' \
    "$dir/manifest.json" || die "bundle incomplete (route/password/hostname/url missing)" 5
  "${SSH[@]}" "rm -rf '/tmp/link-bundle-$ts'" >/dev/null 2>&1 || true
  ( cd "$dir" && find . -type f ! -name SHA256SUMS -print0 | xargs -0 sha256sum >SHA256SUMS )
  chmod -R go-rwx "$dir"
  cat >"$dir/README.txt" <<EOF
OpenCode link identity bundle. KEEP PRIVATE (mode 700).
Created: $ts
Restore: ./link-bundle.sh restore $dir --yes
Verify:  ./link-bundle.sh verify  $dir
Do not restore this over a volume whose .opencode-migration-v1 marker is missing.
EOF
  log "bundle: $dir"
  log "fingerprint: $fp"
  printf 'BUNDLE=%s\nFINGERPRINT=%s\n' "$dir" "$fp"
}

cmd_prove() { # public-only, no ssh
  local dir="${1:?bundle dir}"; local tries="${PROVE_TRIES:-6}" i
  [ -f "$dir/.config/opencode/service.json" ] || die "not a bundle: $dir" 3
  for i in $(seq 1 "$tries"); do
    if node --no-warnings -e '
      const fs=require("fs"),p=require("path");
      const d=process.argv[1];
      const svc=JSON.parse(fs.readFileSync(p.join(d,".config/opencode/service.json")));
      const tun=JSON.parse(fs.readFileSync(p.join(d,".local/share/opentunnel/default/tunnel.json")));
      const url="https://"+svc.remote.route+"."+tun.hostname;
      const auth="Basic "+Buffer.from("opencode:"+svc.password).toString("base64");
      (async()=>{
        const r=await fetch(url+"/api/info",{headers:{authorization:auth},signal:AbortSignal.timeout(15000)});
        const j=r.ok?await r.json():{};
        const a=await fetch(url+"/api/info",{signal:AbortSignal.timeout(10000)});
        const out={url,auth:r.status,anon:a.status,version:j.version||null,
          same_url:(j.urls||[]).includes(url)};
        console.log(JSON.stringify(out));
        process.exit(r.status===200&&a.status===401&&out.same_url?0:1);
      })().catch(e=>{console.log(JSON.stringify({error:e.message}));process.exit(1)});
    ' "$dir"; then
      log "public link proof OK"; return 0
    fi
    sleep "${PROVE_SLEEP:-10}"
  done
  die "public link proof failed (URL changed, auth rejected, or tunnel down)" 10
}

cmd_verify() {
  local dir="${1:?bundle dir}" i live lf raw
  [ -f "$dir/manifest.json" ] || die "not a bundle: $dir" 3
  local old; old="$(cat "$dir/manifest.json")"
  for i in $(seq 1 "$VERIFY_TRIES"); do
    if raw="$(remote_stage "verify-$$-$i" 1 2>/dev/null)"; then
      lf="$(remote_facts "$raw")"
      if [ -n "$lf" ] && printf '%s' "$lf" >"$dir/facts.live.json" && \
         node --no-warnings -e '
           const fs=require("fs");
           const old=JSON.parse(fs.readFileSync(process.argv[1]));
           const live=JSON.parse(fs.readFileSync(process.argv[2]));
           const keys=["route_sha256","password_sha256","hostname_sha256","tunnel_id","fingerprint","url"];
           let bad=0;
           for(const k of keys){
             const ok=old[k]===live[k];
             if(!ok) bad++;
             console.log(`${k.replace(/_sha256$/,"")}: ${ok?"OK":"CHANGED"}`);
           }
           const sk=old.sessions, lk=live.sessions;
           const sok=lk>=sk;
           console.log(`sessions: ${lk} >= ${sk} ${sok?"OK":"FAIL"}`);
           const dok=live.db_bytes>=Math.floor(old.db_bytes*0.95);
           console.log(`db_bytes: ${live.db_bytes} >= 95% ${dok?"OK":"FAIL"}`);
           if(!sok||!dok) bad++;
           process.exit(bad?1:0);
         ' "$dir/manifest.json" "$dir/facts.live.json"; then
        PROVE_TRIES=1 cmd_prove "$dir" && { log "LINK PRESERVED (fingerprint + public auth)"; return 0; }
      fi
    fi
    log "link not confirmed yet ($i/$VERIFY_TRIES); retrying in ${VERIFY_SLEEP}s"
    sleep "$VERIFY_SLEEP"
  done
  die "LINK CHANGED or unverifiable — STOP, do not continue, rollback" 11
}

cmd_restore() {
  local dir="${1:?bundle dir}"; shift || true
  local yes=0 with_db=0
  for a in "$@"; do case "$a" in --yes) yes=1;; --with-db) with_db=1;; esac; done
  [ "$yes" = 1 ] || die "restore is destructive: pass --yes (add --with-db for the DB)" 3
  [ -f "$dir/manifest.json" ] || die "not a bundle: $dir" 3
  local files=() f b64
  for f in .config/opencode/service.json .local/share/opentunnel \
           .local/share/browse/browser-tokens.json .local/share/browse/browsers.json \
           .local/share/browse/config.json .local/share/browse/relay-token; do
    [ -e "$dir/$f" ] && files+=("$f")
  done
  [ "${#files[@]}" -gt 0 ] || die "bundle has no identity files" 3
  b64="$(tar -C "$dir" -czf - "${files[@]}" | base64 -w0)"
  "${SSH[@]}" bash -s "$b64" <<'EOS'
set -Eeuo pipefail
B64="$1"
test -f /root/.opencode-migration-v1 || { echo "marker missing: refusing"; exit 9; }
opencode service stop >/dev/null 2>&1 || true
mkdir -p /root/.config/opencode /root/.local/state/opencode /root/.local/share/browse
printf '%s' "$B64" | base64 -d > /tmp/oc-link-restore.tgz
tar -xzf /tmp/oc-link-restore.tgz -C /root --no-same-owner
rm -f /tmp/oc-link-restore.tgz
chmod 600 /root/.config/opencode/service.json 2>/dev/null || true
chmod -R go-rwx /root/.local/share/opentunnel
# runtime state: drop stale pid, keep password
if [ -f /root/.local/state/opencode/service.json ]; then
  node --no-warnings -e '
    const fs=require("fs"),p="/root/.local/state/opencode/service.json";
    const j=JSON.parse(fs.readFileSync(p)); delete j.pid;
    fs.writeFileSync(p,JSON.stringify(j));' || true
fi
opencode service start >/dev/null 2>&1 || true
echo "restored; waiting for tunnel"
EOS
  [ "$with_db" = 1 ] && die "--with-db is intentionally manual: stop the service, restore db.tgz, restart, then verify" 12
  sleep "${RESTORE_WAIT:-20}"
  cmd_verify "$dir"
}

usage() { sed -n '2,23p' "$0" | sed 's/^# \{0,1\}//'; }

case "${1:-}" in
  export)  shift; cmd_export "$@" ;;
  verify)  shift; cmd_verify "$@" ;;
  prove)   shift; cmd_prove  "$@" ;;
  restore) shift; cmd_restore "$@" ;;
  -h|--help|"") usage ;;
  *) die "unknown command: $1" 3 ;;
esac
