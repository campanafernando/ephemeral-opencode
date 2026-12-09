#!/usr/bin/env node
// Safe browse tab hygiene for the shared remote Chromium.
// Closes only stale agent tabs: not lent, no handoff, not keepOpen, not busy.
// Never clears cookies, site data, the Chromium profile, or logins.
//
// Env: OPENCODE_BROWSER_HOME (default /root/.local/share/browse),
//      OPENCODE_BROWSER_PORT (default 19988),
//      BROWSE_CLEANUP_MAX_IDLE_MIN (default 45), DRY_RUN=1 for a report.
import { execFileSync } from "node:child_process";

const HOME = process.env.OPENCODE_BROWSER_HOME || "/root/.local/share/browse";
const PORT = process.env.OPENCODE_BROWSER_PORT || "19988";
const MAX_IDLE_MIN = Number(process.env.BROWSE_CLEANUP_MAX_IDLE_MIN || 45);
const DRY = process.env.DRY_RUN === "1";
const env = { ...process.env, OPENCODE_BROWSER_HOME: HOME, OPENCODE_BROWSER_PORT: PORT };
const log = (line) => console.log(`[browse-cleanup ${new Date().toISOString()}] ${line}`);

function browse(args) {
  return execFileSync("/usr/local/bin/browse", args, { env, encoding: "utf8", timeout: 20000 });
}

let tabs = [];
try {
  const parsed = JSON.parse(browse(["tabs", "--action", "list"]));
  tabs = Array.isArray(parsed.tabs) ? parsed.tabs : [];
} catch (error) {
  log(`list failed: ${error.message}`);
  process.exit(0);
}

const cutoff = Date.now() - Math.max(5, MAX_IDLE_MIN) * 60_000;
const stale = tabs.filter((tab) => {
  if (tab.lent || tab.handoff || tab.keepOpen || tab.busy) return false;
  const last = Date.parse(tab.lastUsed || "");
  return Number.isFinite(last) && last < cutoff;
});

if (stale.length === 0) {
  log(`tabs=${tabs.length} stale=0`);
  process.exit(0);
}

for (const tab of stale) {
  const label = tab.id || tab.tab;
  if (DRY) {
    log(`would close tab=${tab.tab} id=${label} group=${tab.group || ""} lastUsed=${tab.lastUsed}`);
    continue;
  }
  try {
    browse(["tabs", "--action", "close", "--tab", String(tab.tab)]);
    log(`closed tab=${tab.tab} id=${label} group=${tab.group || ""}`);
  } catch (error) {
    log(`close failed tab=${tab.tab}: ${error.message}`);
  }
}
log(`tabs=${tabs.length} candidates=${stale.length} dry=${DRY}`);
