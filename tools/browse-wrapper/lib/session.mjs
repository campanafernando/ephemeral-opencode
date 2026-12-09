// Stable, per-session tags and the chosen-id prefix they produce.
//
// This is the same namespace the active `browse-scope` plugin writes:
//   s + first 16 lowercase alphanumerics of the raw session id (after `ses_`)
// so plugin + wrapper compose instead of rejecting each other's prefix.
// The raw OpenCode session id never leaves this module.

import { createHash } from "node:crypto";

const MAX_SESSION = 256;
const TAGGED = /^s([a-z0-9]{8,16})-(.+)$/;
const BASE_TAG = /^s[a-z0-9]{8,16}$/;
const SAFE_SESSION = /^[A-Za-z0-9._:-]+$/;

/** A raw session id is usable when it is a short, printable token. */
export function isValidSession(raw) {
  if (typeof raw !== "string") return false;
  const id = raw.trim();
  return id.length > 0 && id.length <= MAX_SESSION && SAFE_SESSION.test(id);
}

/** Same sanitizing as the plugin: drop `ses_`, keep alphanumerics, lowercase. */
export function sessionBody(session) {
  return String(session ?? "")
    .replace(/^ses_/, "")
    .replace(/[^a-zA-Z0-9]/g, "")
    .toLowerCase();
}

/** The `_meta` session on a request, or `shared` for legacy/headerless callers. */
export function sessionFromMessage(message) {
  const raw = message?.params?._meta?.["ai.opencode/sessionID"];
  return isValidSession(raw) ? raw.trim() : "shared";
}

export function tagFor(session) {
  if (session === "shared") {
    // Headerless callers get one stable 16-hex namespace, not the plugin's
    // (which would be `s` + "shared" and collide across connections).
    const hex = createHash("sha256").update("shared").digest("hex");
    return `s${hex.slice(0, 16)}`;
  }
  return `s${sessionBody(session).slice(0, 16)}`;
}

/** `{ tag, rest }` for `s<tag>-<rest>`, else null. Matches the plugin format. */
export function parseTagged(value) {
  if (typeof value !== "string") return null;
  const match = TAGGED.exec(value);
  return match ? { tag: `s${match[1]}`, rest: match[2] } : null;
}

/** A bare session namespace (`s<tag>`), as the plugin sets for a default group. */
export function isBaseTag(value) {
  return typeof value === "string" && BASE_TAG.test(value);
}

export function prefixFor(tag) {
  return `${tag}-`;
}

export function addTag(value, tag) {
  return `${tag}-${value}`;
}

/** Strip this session's dashed prefix; a bare base tag is left alone. */
export function stripTag(value, tag) {
  const prefix = prefixFor(tag);
  return typeof value === "string" && value.startsWith(prefix) ? value.slice(prefix.length) : value;
}
