#!/usr/bin/env node
// browse-wrapper: a stdio MCP proxy in front of `browse mcp` that contains
// each OpenCode session to its own tabs and hides tools a bot should not use.
//
// It is containment, not a security boundary: the relay HTTP API is still
// reachable directly and this state is in memory. See docs/mcp-wrapper.md.

import { spawn } from "node:child_process";
import { createInterface } from "node:readline";

import { createNotifier } from "./lib/notify.mjs";
import { Ownership } from "./lib/own.mjs";
import { bareToolName, isDenied, makePolicy } from "./lib/policy.mjs";
import { createLogger } from "./lib/redact.mjs";
import { addTag, isBaseTag, parseTagged, sessionFromMessage, stripTag } from "./lib/session.mjs";
const env = process.env;
const log = createLogger(env);
const notifier = createNotifier(env, log);
const ownership = new Ownership();

/** @type {Map<string, object>} JSON-RPC id -> request state */
const pending = new Map();
/** Requests held while the child starts or restarts. */
const waiting = [];
let child = null;
let generation = 0;
let attempts = 0;
let restartTimer = null;
let stdinEnded = false;
let shuttingDown = false;
/** The client's last `initialize`, replayed into a replacement child. */
let lastInitialize = null;
/** Responses to the wrapper's own replay carry this id prefix and are dropped. */
const INTERNAL_ID = "browse-wrapper:init:";

// ---------------------------------------------------------------- protocol

function writeOut(message) {
  try {
    process.stdout.write(`${JSON.stringify(message)}\n`);
  } catch {
    // stdout is gone; the client stopped reading.
  }
}

function fail(id, code, message) {
  writeOut({ jsonrpc: "2.0", id, error: { code, message } });
}

function startGraceMs() {
  const value = Number.parseInt(env.BROWSE_START_GRACE_MS ?? "5000", 10);
  return Number.isInteger(value) ? Math.min(30_000, Math.max(100, value)) : 5_000;
}

const START_GRACE_MS = startGraceMs();

function writeNow(message) {
  const proc = child;
  if (!proc || !proc.ready || !proc.stdin.writable) return false;
  try {
    proc.stdin.write(`${JSON.stringify(message)}\n`);
    return true;
  } catch {
    return false;
  }
}

/** Hold a request until the child exists again; never drop it silently. */
function queueMessage(message, state) {
  if (shuttingDown || stdinEnded) return false;
  if (state) state.queued = true;
  const item = { message, state, timer: null };
  item.timer = setTimeout(() => {
    const index = waiting.indexOf(item);
    if (index < 0) return;
    waiting.splice(index, 1);
    if (state) {
      pending.delete(String(state.id));
      fail(state.id, -32000, "browse child did not start in time. Retry the call.");
    } else if (message.id !== undefined && message.id !== null) {
      fail(message.id, -32000, "browse child did not start in time. Retry the call.");
    }
  }, START_GRACE_MS);
  waiting.push(item);
  return true;
}

function sendOrQueue(message, state) {
  if (writeNow(message)) return true;
  return queueMessage(message, state);
}

function flushWaiting() {
  const items = waiting.splice(0, waiting.length);
  for (const item of items) {
    clearTimeout(item.timer);
    if (item.state) item.state.queued = false;
    if (writeNow(item.message)) continue;
    if (item.state) {
      pending.delete(String(item.state.id));
      fail(item.state.id, -32000, "browse child is not running; reconnecting.");
    } else if (item.message.id !== undefined && item.message.id !== null) {
      fail(item.message.id, -32000, "browse child is not running; reconnecting.");
    }
  }
}

function cancelWaiting(id) {
  for (let index = waiting.length - 1; index >= 0; index -= 1) {
    if (String(waiting[index].message.id) !== String(id)) continue;
    clearTimeout(waiting[index].timer);
    waiting.splice(index, 1);
  }
}

function clearWaiting() {
  for (const item of waiting) clearTimeout(item.timer);
  waiting.length = 0;
}

function childArgs() {
  const raw = env.BROWSE_CHILD_ARGS;
  if (raw === undefined) return ["mcp"];
  const text = raw.trim();
  if (!text) return [];
  if (text.startsWith("[")) {
    try {
      const parsed = JSON.parse(text);
      if (Array.isArray(parsed) && parsed.every((value) => typeof value === "string")) return parsed;
    } catch {
      // Fall through to whitespace splitting.
    }
  }
  return text.split(/\s+/).filter(Boolean);
}

// ------------------------------------------------------------- arguments

function foreign(value) {
  return new Error(
    `\`${String(value).slice(0, 80)}\` belongs to another agent session. Pick an id or group of your own.`,
  );
}

function checkTab(policy, value) {
  const { tag } = policy;
  const tagged = parseTagged(value);
  if (tagged) {
    if (tagged.tag !== tag) throw foreign(value);
    return value;
  }
  if (typeof value === "string" && isBaseTag(value)) {
    if (value === tag) {
      throw new Error(`Tab \`${value}\` is the session namespace, not a tab. Use \`${tag}-<name>\`.`);
    }
    throw foreign(value);
  }
  if (typeof value === "string" && !/^\d+$/.test(value) && value.startsWith(tag)) {
    throw new Error(`Tab \`${value}\` must use the chosen-id form \`${tag}-<name>\`.`);
  }
  const numeric =
    typeof value === "number"
      ? value
      : typeof value === "string" && /^\d+$/.test(value)
        ? Number(value)
        : null;
  if (numeric !== null) {
    if (!Number.isInteger(numeric) || numeric < 0) throw new Error(`Tab ${String(value)} is not a valid tab id.`);
    if (!ownership.isAllowed(numeric, tag)) {
      throw new Error(
        ownership.owner(numeric)
          ? `Tab ${numeric} belongs to another agent session, so it isn't yours. Use a tab from your own \`tabs\` list.`
          : `Tab ${numeric} isn't one you opened. Use \`tabs\` to list your tabs, or open one with \`tabs\` action "new".`,
      );
    }
    return value;
  }
  if (typeof value === "string" && value.length > 0) return addTag(value, tag);
  return value;
}

/** Prefix chosen ids/groups and reject foreign or unowned numeric tabs. */
function scopeArguments(policy, name, input) {
  const args =
    input && typeof input === "object" && !Array.isArray(input) ? structuredClone(input) : {};
  if (policy.admin) return args;
  const { tag } = policy;

  if (name === "tabs" && typeof args.id === "string" && args.id.length > 0) {
    const tagged = parseTagged(args.id);
    if (tagged) {
      if (tagged.tag !== tag) throw foreign(args.id);
    } else if (args.id === tag || isBaseTag(args.id) || args.id.startsWith(tag)) {
      throw new Error(`id must be \`${tag}-<name>\`, with a name after the session namespace.`);
    } else {
      if (/^\d+$/.test(args.id)) {
        throw new Error("id must be a lowercase slug like `work-mail`, not a number.");
      }
      args.id = addTag(args.id, tag);
    }
  }

  if (typeof args.group === "string" && args.group.length > 0) {
    const tagged = parseTagged(args.group);
    if (tagged) {
      if (tagged.tag !== tag) throw foreign(args.group);
    } else if (args.group === tag || args.group.startsWith(tag)) {
      // The plugin sets the bare tag as the default group; explicit groups
      // start with it too. Both already belong to this session.
    } else if (isBaseTag(args.group)) {
      throw foreign(args.group);
    } else {
      args.group = addTag(args.group, tag);
    }
  }

  if (args.tab !== undefined && args.tab !== null) args.tab = checkTab(policy, args.tab);
  if (args.windowOf !== undefined && args.windowOf !== null) {
    args.windowOf = checkTab(policy, args.windowOf);
  }
  if (Array.isArray(args.tabs)) args.tabs = args.tabs.map((value) => checkTab(policy, value));

  return args;
}

function displayTab(value, tag) {
  if (value === undefined || value === null) return "?";
  return String(stripTag(String(value), tag));
}

// --------------------------------------------------------------- results

function resultObjects(result) {
  const entries = [];
  const structured = result?.structuredContent;
  if (structured && typeof structured === "object" && !Array.isArray(structured)) {
    entries.push({ obj: structured, commit: null });
  }
  if (Array.isArray(result?.content)) {
    for (const item of result.content) {
      if (item?.type !== "text" || typeof item.text !== "string") continue;
      const text = item.text.trim();
      if (!text.startsWith("{") || !text.endsWith("}")) continue;
      try {
        const parsed = JSON.parse(text);
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          entries.push({ obj: parsed, commit: (value) => (item.text = JSON.stringify(value)) });
        }
      } catch {
        // Not JSON; leave the text untouched.
      }
    }
  }
  return entries;
}

function claimTab(tag, value) {
  const tab = typeof value === "number" ? value : Number(value);
  if (Number.isInteger(tab) && tab >= 0) ownership.claim(tab, tag);
}

function applyResult(state, obj, result) {
  const { tag } = state.policy;
  const failed = result?.isError === true;

  if (state.name === "tabs") {
    const action = typeof state.args.action === "string" ? state.args.action : "list";
    if (action === "list" && Array.isArray(obj.tabs)) {
      ownership.learnRows(tag, obj.tabs);
      const scoped = typeof state.args.group === "string" && state.args.group.length > 0;
      if (!scoped) ownership.reconcile(tag, obj.tabs);
      obj.tabs = ownership.filterRows(tag, obj.tabs);
    } else if (action === "new" && !failed) {
      claimTab(tag, obj.tab);
    } else if (action === "close" && !failed) {
      if (Array.isArray(obj.closed) && obj.closed.length > 0) {
        ownership.unclaimMany(obj.closed);
      } else {
        if (state.args.tab !== undefined && state.args.tab !== null) ownership.remove(state.args.tab);
        if (Array.isArray(state.args.tabs)) ownership.unclaimMany(state.args.tabs);
      }
    }
  }

  if (state.name === "navigate" && !failed) {
    // `navigate` without a tab opens one; with a chosen id it may open or use
    // one. Claiming is safe: an existing foreign tab is never stolen.
    claimTab(tag, obj.tab);
  }

  if (state.name === "status" && Array.isArray(obj.tabs)) {
    ownership.learnRows(tag, obj.tabs);
    ownership.reconcile(tag, obj.tabs);
    obj.tabs = ownership.filterRows(tag, obj.tabs);
  }
}

function transformCall(state, result) {
  if (state.policy.admin) return; // Admin keeps the old, unscoped browse view.
  if (!result || typeof result !== "object") return;
  for (const entry of resultObjects(result)) {
    applyResult(state, entry.obj, result);
    entry.commit?.(entry.obj);
  }
}

function filterList(state, result) {
  if (state.policy.admin || !result || !Array.isArray(result.tools)) return;
  result.tools = result.tools.filter((tool) => !isDenied(state.policy, tool?.name));
}

// ------------------------------------------------------------- requests

function handleCall(message) {
  const policy = makePolicy(sessionFromMessage(message), env);
  const name = bareToolName(message?.params?.name);
  if (isDenied(policy, name)) {
    log.warn("tool denied", { session: policy.tag, tool: name });
    fail(message.id, -32601, `Tool ${name} is not available to this session.`);
    return;
  }

  let args;
  try {
    args = scopeArguments(policy, name, message?.params?.arguments);
  } catch (error) {
    fail(message.id, -32000, error?.message ?? "Request rejected by browse-wrapper.");
    return;
  }

  message.params = { ...(message.params ?? {}), arguments: args };
  if (name === "handoff") {
    // Detached on purpose: a slow notifier must never delay the handoff.
    void notifier.handoff({
      tag: policy.tag,
      tab: displayTab(args.tab, policy.tag),
      message: String(args.message ?? ""),
    });
  }

  const key = String(message.id);
  const state = { kind: "call", id: message.id, policy, name, args };
  pending.set(key, state);
  if (!sendOrQueue(message, state)) {
    pending.delete(key);
    fail(message.id, -32000, "browse child is not running; reconnecting.");
  }
}

function handleClientMessage(message) {
  if (Array.isArray(message)) {
    // MCP has no batches; forwarding one would skip the per-request policy.
    fail(null, -32600, "Batch requests are not supported.");
    return;
  }
  const id = message?.id;
  const method = message?.method;
  if (typeof method !== "string") {
    writeNow(message);
    return;
  }
  if (id === undefined || id === null) {
    if (method === "notifications/cancelled") {
      const requestId = message?.params?.requestId;
      if (requestId !== undefined && requestId !== null) {
        pending.delete(String(requestId));
        cancelWaiting(requestId);
      }
      writeNow(message);
      return;
    }
    // A tool call without an id cannot be answered or tracked; never forward it.
    if (method === "tools/call") {
      log.warn("ignored a tools/call without an id");
      return;
    }
    if (method === "tools/list") return;
    writeNow(message);
    return;
  }
  if (method === "initialize") {
    // Replayed into a fresh child after a crash, so its client-specific tools
    // and instructions survive the restart.
    lastInitialize = structuredClone(message);
  }
  if (method === "tools/call") {
    handleCall(message);
    return;
  }
  if (method === "tools/list") {
    const policy = makePolicy(sessionFromMessage(message), env);
    const key = String(id);
    const state = { kind: "list", id, policy };
    pending.set(key, state);
    if (!sendOrQueue(message, state)) {
      pending.delete(key);
      fail(id, -32000, "browse child is not running; reconnecting.");
    }
    return;
  }
  if (!sendOrQueue(message, null)) fail(id, -32000, "browse child is not running; reconnecting.");
}

function handleChildLine(line) {
  const text = line.trim();
  if (!text) return;
  let message;
  try {
    message = JSON.parse(text);
  } catch {
    log.warn("child wrote a non-JSON line", { bytes: text.length });
    return;
  }
  if (message?.id === undefined || message?.id === null) {
    writeOut(message);
    return;
  }
  if (typeof message.id === "string" && message.id.startsWith(INTERNAL_ID)) return;
  const state = pending.get(String(message.id));
  if (state) {
    pending.delete(String(message.id));
    if (message.error === undefined) {
      try {
        if (state.kind === "list") filterList(state, message.result);
        else if (state.kind === "call") transformCall(state, message.result);
      } catch (error) {
        log.error("response transform failed", { tool: state.name, reason: error?.message });
        // Fail closed: never forward an unscoped result after a filter error.
        message.result = {
          content: [
            {
              type: "text",
              text: "browse-wrapper could not apply session scope to this result; nothing was returned. Retry the call.",
            },
          ],
          isError: true,
        };
      }
    }
  }
  writeOut(message);
}

// ---------------------------------------------------------------- child

function failPending() {
  // Requests still queued for the next child stay there until it spawns or
  // their grace period ends. Only calls already written to the dead child fail.
  for (const [key, entry] of pending) {
    if (entry.queued) continue;
    pending.delete(key);
    fail(entry.id, -32000, "browse child exited; reconnecting.");
  }
}

function scheduleRestart() {
  attempts += 1;
  const delay = Math.min(5_000, 100 * 2 ** (attempts - 1));
  log.info("child restart scheduled", { attempt: attempts, delayMs: delay });
  restartTimer = setTimeout(() => {
    restartTimer = null;
    if (!shuttingDown && !stdinEnded) spawnChild();
  }, delay);
}

function childGone(gen, reason) {
  if (gen !== generation) return;
  const proc = child;
  if (!proc || proc.gone) return;
  proc.gone = true;
  child = null;
  log.warn("child gone", { reason });
  failPending();
  if (shuttingDown || stdinEnded) {
    maybeFinish();
    return;
  }
  scheduleRestart();
}

function spawnChild() {
  if (shuttingDown || stdinEnded) return;
  const executable = env.BROWSE_CHILD?.trim() || "browse";
  const args = childArgs();
  const gen = ++generation;
  let proc;
  try {
    proc = spawn(executable, args, { stdio: ["pipe", "pipe", "pipe"], env: process.env });
  } catch (error) {
    log.error("child spawn failed", { reason: error?.code ?? "error" });
    scheduleRestart();
    return;
  }
  child = proc;
  proc.ready = false;
  log.info("child spawning", { generation: gen });

  proc.stdout.setEncoding("utf8");
  proc.stderr.setEncoding("utf8");
  createInterface({ input: proc.stdout, crlfDelay: Infinity }).on("line", handleChildLine);
  createInterface({ input: proc.stderr, crlfDelay: Infinity }).on("line", (line) => log.child(line));
  proc.stdin.on("error", (error) => log.warn("child stdin error", { reason: error?.code ?? "error" }));
  proc.on("error", (error) => {
    log.error("child error", { reason: error?.code ?? "error" });
    childGone(gen, "error");
  });
  proc.on("exit", (code, signal) => {
    childGone(gen, `exit ${code ?? signal ?? "?"}`);
  });

  proc.once("spawn", () => {
    proc.ready = true;
    log.info("child started", { pid: proc.pid, generation: gen });

    // A child that survived this long is healthy: a later crash starts at 100 ms.
    const healthy = setTimeout(() => {
      if (child === proc) attempts = 0;
    }, 2_000);
    healthy.unref?.();
    proc.once("exit", () => clearTimeout(healthy));

    // A fresh child has no client identity: replay the handshake the client
    // already did. Modern clients recover through their per-request `_meta`.
    // If the client's own initialize is queued, flush that one instead.
    const queuedInitialize = waiting.some((item) => item.message?.method === "initialize");
    if (lastInitialize && !queuedInitialize) {
      const id = `${INTERNAL_ID}${gen}`;
      proc.stdin.write(`${JSON.stringify({ ...lastInitialize, id })}\n`);
    }
    flushWaiting();
  });
}

function maybeFinish() {
  if (child) return;
  if (restartTimer) {
    clearTimeout(restartTimer);
    restartTimer = null;
  }
  if (stdinEnded) process.exitCode = 0;
}

// ------------------------------------------------------------- lifecycle

function shutdown() {
  if (shuttingDown) return;
  shuttingDown = true;
  notifier.close();
  if (restartTimer) clearTimeout(restartTimer);
  restartTimer = null;
  clearWaiting();
  const proc = child;
  if (proc) {
    try {
      proc.stdin.end();
    } catch {
      // Already closed.
    }
    proc.kill("SIGTERM");
  }
  setTimeout(() => process.exit(0), 500);
}

async function preflight() {
  const url = (env.BROWSE_PREFLIGHT_URL ?? "").trim();
  if (!url) return;
  let lastWake = 0;
  const wake = () => {
    const command = (env.BROWSE_WAKE_CMD ?? "").trim();
    const now = Date.now();
    if (!command || now - lastWake < 30_000) return;
    lastWake = now;
    let argv;
    if (command.startsWith("[")) {
      try {
        const parsed = JSON.parse(command);
        if (Array.isArray(parsed) && parsed.every((value) => typeof value === "string")) argv = parsed;
      } catch {
        // Fall through to whitespace splitting.
      }
    }
    argv ??= command.split(/\s+/).filter(Boolean);
    if (argv.length === 0) return;
    try {
      const proc = spawn(argv[0], argv.slice(1), { stdio: "ignore", shell: false });
      proc.on("error", (error) => log.warn("wake failed", { reason: error?.code ?? "error" }));
      proc.unref();
      log.info("wake started");
    } catch (error) {
      log.warn("wake failed", { reason: error?.code ?? "error" });
    }
  };

  for (let attempt = 1; attempt <= 3; attempt += 1) {
    try {
      const response = await fetch(url, { method: "GET", signal: AbortSignal.timeout(1_000) });
      if (response.status < 500) {
        log.info("preflight ok");
        return;
      }
    } catch {
      // Unreachable: try to wake it.
    }
    wake();
    await new Promise((resolve) => setTimeout(resolve, 300));
  }
  log.warn("preflight failed; starting child anyway");
}

function start() {
  const reader = createInterface({ input: process.stdin, crlfDelay: Infinity });
  reader.on("line", (line) => {
    const text = line.trim();
    if (!text) return;
    let message;
    try {
      message = JSON.parse(text);
    } catch {
      fail(null, -32700, "Parse error");
      return;
    }
    handleClientMessage(message);
  });
  reader.on("close", () => {
    stdinEnded = true;
    if (restartTimer) {
      clearTimeout(restartTimer);
      restartTimer = null;
    }
    clearWaiting();
    if (child) {
      try {
        child.stdin.end();
      } catch {
        // Already closed.
      }
    } else {
      maybeFinish();
    }
  });
  process.stdin.on("error", () => {
    stdinEnded = true;
    maybeFinish();
  });
  process.stdout.on("error", () => {
    // The client stopped reading; shut down instead of writing into a void.
    shutdown();
  });
  process.on("SIGTERM", shutdown);
  process.on("SIGINT", shutdown);
}

await preflight();
spawnChild();
start();
