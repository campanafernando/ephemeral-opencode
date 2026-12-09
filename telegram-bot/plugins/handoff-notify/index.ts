// Handoff -> Telegram notifier.  Snippet only: not enabled by default.
//
// Install: copy this directory to <workspace>/.opencode/plugins/handoff-notify/
// or add { "package": "/path/to/plugins/handoff-notify" } to opencode.jsonc.
//
// Env (read-only; no secrets in this file):
//   NOTIFY_URL     http(s)://telegram-bot:8080/notify  (the bot health server)
//   NOTIFY_TOKEN   same value as the bot's NOTIFY_TOKEN
//   SELKIES_URL    phone/browser stream URL put in the alert
//
// Off unless both NOTIFY_URL and NOTIFY_TOKEN are set.  Failures are swallowed:
// the notification must never delay or block the handoff call itself.

import { createHash } from "node:crypto"
import { Plugin } from "@opencode/plugin"

const HANDOFF_TOOL = "browse_handoff"

function env(name: string): string {
  return (process.env[name] ?? "").trim()
}

function short(value: unknown, limit: number): string {
  const text = typeof value === "string" ? value.trim() : value == null ? "" : String(value).trim()
  return text.length > limit ? `${text.slice(0, limit - 3)}...` : text
}

function buildPayload(input: Record<string, unknown>, sessionID: string): string {
  const tab = short(input.tab ?? input.tabID ?? input.tabId, 80)
  const group = short(input.group ?? input.groupID ?? input.groupId, 80)
  const message = short(input.message ?? input.prompt ?? input.reason ?? input.what, 400)
  const dedupeKey = createHash("sha256")
    .update([sessionID, tab, group, message].join("\n"))
    .digest("hex")
    .slice(0, 32)

  const lines = ["Handoff waiting"]
  if (group) lines.push(`group: ${group}`)
  if (tab) lines.push(`tab: ${tab}`)
  if (message) lines.push(`message: ${message}`)
  const selkies = env("SELKIES_URL")
  if (selkies) lines.push(`open: ${selkies}`)

  return JSON.stringify({ text: lines.join("\n"), dedupe_key: dedupeKey })
}

async function notify(input: Record<string, unknown>, sessionID: string): Promise<void> {
  const url = env("NOTIFY_URL")
  const token = env("NOTIFY_TOKEN")
  if (!url || !token) return
  try {
    await fetch(url, {
      method: "POST",
      headers: {
        authorization: `Bearer ${token}`,
        "content-type": "application/json",
      },
      body: buildPayload(input, sessionID),
      signal: AbortSignal.timeout(1500),
    })
  } catch {
    // Best effort.  Do not log the URL, token or message.
  }
}

export default Plugin.define({
  id: "handoff-notify",
  async setup(ctx) {
    if (!env("NOTIFY_URL") || !env("NOTIFY_TOKEN")) return
    await ctx.tool.hook("execute.before", async (event) => {
      if (event.tool !== HANDOFF_TOOL) return
      const input = (event.input ?? {}) as Record<string, unknown>
      const sessionID = (event as { sessionID?: string }).sessionID ?? ""
      await notify(input, sessionID)
    })
  },
})
