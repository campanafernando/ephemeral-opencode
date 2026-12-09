// Fire-and-forget handoff notification. No BROWSE_NOTIFY_URL means a no-op.
// The POST is never awaited by the request path: a slow or dead endpoint must
// not delay or fail the blocking handoff call.

import { createHash } from "node:crypto";

function clamp(value, min, max, fallback) {
  const number = Number.parseInt(value ?? "", 10);
  return Number.isInteger(number) ? Math.min(max, Math.max(min, number)) : fallback;
}

export function createNotifier(env = process.env, log = { warn() {} }) {
  const url = (env.BROWSE_NOTIFY_URL ?? "").trim();
  const token = (env.BROWSE_NOTIFY_TOKEN ?? "").trim();
  const dedupeMs = clamp(env.BROWSE_NOTIFY_DEDUPE_MS, 0, 24 * 60 * 60 * 1000, 60_000);
  const timeoutMs = clamp(env.BROWSE_NOTIFY_TIMEOUT_MS, 100, 5_000, 1_500);
  const maxChars = clamp(env.BROWSE_NOTIFY_MAX_CHARS, 32, 2_000, 500);
  const seen = new Map();
  const inflight = new Set();

  const prune = (now) => {
    if (seen.size < 256) return;
    for (const [key, at] of seen) if (now - at >= dedupeMs) seen.delete(key);
  };

  /**
   * `tab` is display text (never trusted), `message` is the handoff card text.
   * Returns synchronously; the network work is detached.
   */
  function handoff({ tag, tab, message }) {
    if (!url) return;
    const text = String(message ?? "");
    const dedupe = `${tag}\u0000${tab}\u0000${text}`;
    const now = Date.now();
    const previous = seen.get(dedupe);
    if (previous !== undefined && now - previous < dedupeMs) return;
    seen.set(dedupe, now);
    prune(now);

    const body = JSON.stringify({
      text: `Handoff waiting for ${tag} on tab ${tab}: ${text}`.slice(0, maxChars),
      dedupe_key: createHash("sha256").update(dedupe).digest("hex").slice(0, 32),
    });
    const controller = new AbortController();
    inflight.add(controller);
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    timer.unref?.();
    const headers = { "content-type": "application/json" };
    if (token) headers.authorization = `Bearer ${token}`;
    fetch(url, {
      method: "POST",
      headers,
      body,
      signal: controller.signal,
    })
      .then((response) => {
        if (!response.ok) {
          // Release the dedupe reservation so a later retry can send.
          if (seen.get(dedupe) === now) seen.delete(dedupe);
          log.warn("handoff notify rejected", { status: response.status });
        }
      })
      .catch((error) => {
        if (seen.get(dedupe) === now) seen.delete(dedupe);
        log.warn("handoff notify failed", { reason: error?.name ?? "error" });
      })
      .finally(() => {
        clearTimeout(timer);
        inflight.delete(controller);
      });
  }

  function close() {
    for (const controller of inflight) controller.abort();
    inflight.clear();
  }

  return { handoff, close, get enabled() { return Boolean(url); } };
}
