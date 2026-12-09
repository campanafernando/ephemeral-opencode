// Bot/admin policy. Admin means the old, unscoped browse behaviour: every tab
// is visible and every tool is callable. Bot is scoped to the session's own
// tabs and hides tools that can escape that scope or touch machine settings.

import { tagFor } from "./session.mjs";

export const DEFAULT_DENY = ["eval", "upload", "settings", "recording"];

/** OpenCode exposes MCP tools as `browse_eval`; the child sees `eval`. */
export function bareToolName(name) {
  return typeof name === "string" ? name.replace(/^browse_/, "") : "";
}

function denySet(env) {
  const raw = env.BROWSE_DENY_TOOLS;
  const names = raw === undefined ? DEFAULT_DENY : raw.split(",").map((name) => name.trim()).filter(Boolean);
  return new Set(names.map(bareToolName));
}

function adminList(env) {
  return (env.BROWSE_ADMIN_SESSIONS ?? "")
    .split(",")
    .map((value) => value.trim())
    .filter(Boolean);
}

/**
 * Resolve the policy for one request. `raw` must already be a validated
 * session id; `shared` is the headerless pseudo-session.
 */
export function makePolicy(raw, env = process.env) {
  const tag = tagFor(raw);
  const globalAdmin = (env.BROWSE_POLICY ?? "bot").trim().toLowerCase() === "admin";
  const allowed = adminList(env);
  const admin =
    globalAdmin || allowed.includes(raw) || allowed.includes(tag);
  return { session: raw, tag, admin, deny: denySet(env) };
}

export function isDenied(policy, name) {
  return !policy.admin && policy.deny.has(bareToolName(name));
}
