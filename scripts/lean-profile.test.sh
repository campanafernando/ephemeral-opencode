#!/bin/bash
# Targeted checks for the opt-in lean profile (P1). No service is started,
# no network is used, and nothing outside a mktemp dir is written.
# Run: bash scripts/lean-profile.test.sh
set -uo pipefail

cd "$(dirname "$0")/.."
fail=0
ok() { echo "ok - $1"; }
bad() { echo "FAIL - $1" >&2; fail=1; }
contains() { # contains <label> <haystack> <needle>
  case "$2" in *"$3"*) ok "$1" ;; *) bad "$1 (missing: $3)" ;; esac
}

# --- boot plan (dry-run) ----------------------------------------------------
plan_default="$(OPENCODE_BOOT_PLAN_ONLY=1 bash opencode/boot.sh)"
contains "default plan is lean=0" "$plan_default" "lean=0"
contains "default plan keeps railway MCP" "$plan_default" "railway_mcp=enabled"
contains "default plan watchdog is legacy cli20" "$plan_default" "watchdog=cli20"

plan_lean="$(OPENCODE_LEAN_PROFILE=1 OPENCODE_BOOT_PLAN_ONLY=1 bash opencode/boot.sh)"
contains "lean plan flips lean=1" "$plan_lean" "lean=1"
contains "lean plan disables railway MCP" "$plan_lean" "railway_mcp=disabled"
contains "lean plan keeps browse resident" "$plan_lean" "browse=resident"
contains "lean plan keeps link-helper by default" "$plan_lean" "link_helper=enabled"
contains "lean plan watchdog is curl60" "$plan_lean" "watchdog=curl60"
contains "lean plan DB backup is 60m" "$plan_lean" "db_backup_min=60"
contains "lean plan memory guardrail is 3GB" "$plan_lean" "memory_cap_gb=3"

plan_no_helper="$(OPENCODE_LEAN_PROFILE=1 OPENCODE_DISABLE_LINK_HELPER=1 OPENCODE_BOOT_PLAN_ONLY=1 bash opencode/boot.sh)"
contains "link-helper flag flips plan" "$plan_no_helper" "link_helper=disabled"

# --- shipped configs ---------------------------------------------------------
node -e '
const fs = require("fs");
const dflt = JSON.parse(fs.readFileSync("opencode/opencode.default.json", "utf8"));
const lean = JSON.parse(fs.readFileSync("opencode/opencode.lean.json", "utf8"));
const assert = require("assert");
assert.equal(dflt.mcp.railway.enabled, true, "default keeps railway MCP on");
assert.equal(lean.mcp.railway.enabled, false, "lean disables railway MCP");
assert.equal(lean.mcp.browse.enabled, true, "lean keeps browse MCP on");
assert.equal(lean.mcp.browse.command.join(" "), "browse mcp");
assert.equal(lean.update, "disable");
assert.equal(lean.share, "disabled");
console.log("ok - lean/default JSON expectations");
' || bad "lean/default JSON expectations"

# --- watchdog + backup artifact behaviour -----------------------------------
wd="$(cat scripts/watchdog.sh)"
contains "watchdog lean probe reads service password" "$wd" "/root/.local/state/opencode/service.json"
contains "watchdog lean probe uses basic auth" "$wd" 'opencode:$pw'
contains "watchdog lean probe captures http code" "$wd" "%{http_code}"
contains "watchdog treats 401/403 as alive" "$wd" "401|403"
contains "watchdog lean interval is 60s" "$wd" "INTERVAL=60"
contains "watchdog legacy probe kept" "$wd" "opencode api get /api/info"
diff -q scripts/watchdog.sh backup/artifacts/watchdog.sh >/dev/null \
  && ok "watchdog artifact in sync" || bad "watchdog artifact drift"

bk="$(cat scripts/backup.mjs)"
contains "backup.mjs honours link-helper flag" "$bk" "OPENCODE_DISABLE_LINK_HELPER"
contains "backup.mjs honours keep-local env" "$bk" "OPENCODE_BACKUP_KEEP_LOCAL"
diff -q scripts/backup.mjs backup/artifacts/backup.mjs >/dev/null \
  && ok "backup.mjs artifact in sync" || bad "backup.mjs artifact drift"

boot="$(cat opencode/boot.sh)"
contains "boot has lean patch function" "$boot" "apply_lean_patch()"
contains "lean-backup is written once only" "$boot" '[ -f "${cfg}.lean-backup" ] || cp'
contains "lean patch re-applied after restore" "$boot" "re-apply"
contains "lean patch handles v2 servers shape" "$boot" 'servers.get("railway")'
bash -n opencode/boot.sh && ok "boot.sh syntax" || bad "boot.sh syntax"
bash -n scripts/watchdog.sh && ok "watchdog.sh syntax" || bad "watchdog.sh syntax"
bash -n scripts/prune-opencode.sh && ok "prune-opencode.sh syntax" || bad "prune-opencode.sh syntax"

# --- prune script (temp data dir, no DB) --------------------------------------
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/backups"

# --- lean patch vs live-shaped (v2) and v1 configs ----------------------------
# Extract the function from boot.sh (sourcing boot.sh itself would run it)
# and run it against fixture configs shaped like the live volume config.
awk '/^apply_lean_patch\(\) \{/,/^\}/' opencode/boot.sh > "$tmp/apply_lean_patch.sh"
if [ -s "$tmp/apply_lean_patch.sh" ]; then
  ok "lean patch function extractable for fixture test"
else
  bad "lean patch function extractable for fixture test"
fi

cat > "$tmp/v2.json" <<'JSON'
{
  "mcp": {
    "servers": {
      "browse": {"type": "local", "command": ["/usr/local/bin/browse", "mcp"], "cwd": "/root", "pool": true, "timeout": 120000},
      "railway": {"type": "local", "command": ["railway", "mcp", "local"], "cwd": "/root", "pool": true}
    },
    "timeout": 30000
  }
}
JSON
( log() { echo "$*"; }; . "$tmp/apply_lean_patch.sh"; apply_lean_patch "$tmp/v2.json" ) >/dev/null \
  && ok "lean patch runs on v2-shaped config" || bad "lean patch runs on v2-shaped config"
node -e '
const fs = require("fs");
const cfg = JSON.parse(fs.readFileSync(process.argv[1], "utf8"));
const assert = require("assert");
assert.equal(cfg.mcp.servers.railway.enabled, false, "v2 servers.railway disabled");
assert.deepStrictEqual(cfg.mcp.servers.browse, {
  type: "local", command: ["/usr/local/bin/browse", "mcp"],
  cwd: "/root", pool: true, timeout: 120000,
}, "v2 servers.browse preserved untouched");
assert.equal(cfg.mcp.servers.railway.pool, true, "v2 servers.railway other keys preserved");
assert.equal(cfg.mcp.browse, undefined, "no spurious top-level mcp.browse on v2");
assert.equal(cfg.mcp.railway, undefined, "no spurious top-level mcp.railway on v2");
assert.equal(cfg.mcp.timeout, 30000, "unrelated mcp keys preserved");
assert.equal(cfg.update, "disable");
assert.equal(cfg.share, "disabled");
console.log("ok - v2 patch disables servers.railway, preserves servers.browse");
' "$tmp/v2.json" || bad "v2 patch disables servers.railway and preserves servers.browse"
if [ -f "$tmp/v2.json.lean-backup" ]; then
  ok "v2 patch writes .lean-backup"
else
  bad "v2 patch writes .lean-backup"
fi
( log() { echo "$*"; }; . "$tmp/apply_lean_patch.sh"; apply_lean_patch "$tmp/v2.json" ) >/dev/null 2>&1
bak_railway_enabled="$(node -p "JSON.parse(require('fs').readFileSync('$tmp/v2.json.lean-backup','utf8')).mcp.servers.railway.enabled" 2>/dev/null || echo missing)"
[ "$bak_railway_enabled" = "undefined" ] && ok "lean-backup written once only (pre-patch copy kept)" \
  || bad "lean-backup overwritten on second patch (enabled=$bak_railway_enabled)"

cat > "$tmp/v1.json" <<'JSON'
{
  "mcp": {
    "railway": {"command": ["railway", "mcp", "local"], "type": "local", "enabled": true}
  }
}
JSON
( log() { echo "$*"; }; . "$tmp/apply_lean_patch.sh"; apply_lean_patch "$tmp/v1.json" ) >/dev/null \
  && ok "lean patch runs on v1-shaped config" || bad "lean patch runs on v1-shaped config"
node -e '
const fs = require("fs");
const cfg = JSON.parse(fs.readFileSync(process.argv[1], "utf8"));
const assert = require("assert");
assert.equal(cfg.mcp.railway.enabled, false, "v1 top-level railway disabled");
assert.equal(cfg.mcp.browse.enabled, true, "v1 plain browse added");
assert.equal(cfg.mcp.browse.command.join(" "), "browse mcp");
console.log("ok - v1 patch disables top-level railway, adds plain browse");
' "$tmp/v1.json" || bad "v1 patch disables top-level railway, adds plain browse"
for n in 01 02 03 04 05; do : > "$tmp/backups/opencode-2026-01-${n}.tar.gz"; done
: > "$tmp/backups/keepme.txt"
: > "$tmp/backups/other.tar.gz"

dry="$(OPENCODE_PRUNE_DATA_DIR="$tmp" bash scripts/prune-opencode.sh)"
contains "prune dry-run announces itself" "$dry" "dry-run only: nothing deleted"
contains "prune dry-run lists excess" "$dry" "excess=2"
left="$(ls "$tmp/backups" | wc -l | tr -d ' ')"
[ "$left" = "7" ] && ok "prune dry-run deletes nothing" || bad "prune dry-run deleted files (left=$left)"

if OPENCODE_PRUNE_DATA_DIR="$tmp" bash scripts/prune-opencode.sh --apply >/dev/null 2>&1; then
  bad "prune --apply without OPENCODE_PRUNE_APPLY=1 must refuse"
else
  ok "prune --apply without env refuses"
fi
left="$(ls "$tmp/backups" | wc -l | tr -d ' ')"
[ "$left" = "7" ] && ok "refused apply deletes nothing" || bad "refused apply deleted files (left=$left)"

applied="$(OPENCODE_PRUNE_APPLY=1 OPENCODE_PRUNE_DATA_DIR="$tmp" bash scripts/prune-opencode.sh --apply)"
contains "prune apply reports kept count" "$applied" "keep_local=3"
[ ! -e "$tmp/backups/opencode-2026-01-01.tar.gz" ] && [ ! -e "$tmp/backups/opencode-2026-01-02.tar.gz" ] \
  && ok "prune apply removes oldest excess only" || bad "prune apply removed wrong files"
[ -e "$tmp/backups/opencode-2026-01-05.tar.gz" ] && [ -e "$tmp/backups/keepme.txt" ] && [ -e "$tmp/backups/other.tar.gz" ] \
  && ok "prune apply keeps newest + non-matching files" || bad "prune apply kept wrong files"

bash scripts/prune-opencode.sh --help >/dev/null && ok "prune --help exits 0" || bad "prune --help"

if [ "$fail" -ne 0 ]; then
  echo "lean-profile tests FAILED" >&2
  exit 1
fi
echo "lean-profile tests passed"
