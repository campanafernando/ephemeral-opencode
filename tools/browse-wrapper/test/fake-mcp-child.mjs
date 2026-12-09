#!/usr/bin/env node
// A tiny newline-JSON-RPC stand-in for `browse mcp`, used by wrapper tests.
// State is intentionally global (like the real relay): the wrapper must scope
// it per session on its own.

import { createInterface } from "node:readline";

const tabs = new Map(); // numeric id -> row
let nextTab = 10;

const TOOLS = [
  "tabs",
  "navigate",
  "snapshot",
  "handoff",
  "status",
  "eval",
  "upload",
  "settings",
  "recording",
];

function send(message) {
  const line = `${JSON.stringify(message)}\n`;
  // Two writes, so the wrapper has to buffer a partial stdout line.
  const cut = Math.min(7, Math.max(1, line.length - 1));
  process.stdout.write(line.slice(0, cut));
  setTimeout(() => process.stdout.write(line.slice(cut)), 1);
}

function sendResult(id, payload, { error = false } = {}) {
  send({
    jsonrpc: "2.0",
    id,
    result: {
      content: [{ type: "text", text: JSON.stringify(payload) }],
      ...(error ? { isError: true } : {}),
      ...(payload && typeof payload === "object" ? { structuredContent: payload } : {}),
    },
  });
}

function resolveTab(value) {
  if (typeof value === "number" && Number.isInteger(value)) return tabs.has(value) ? value : null;
  if (typeof value === "string") {
    if (/^\d+$/.test(value)) return tabs.has(Number(value)) ? Number(value) : null;
    for (const [tab, row] of tabs) if (row.id === value) return tab;
  }
  return null;
}

function rows() {
  return [...tabs.values()].map((row) => ({ ...row }));
}

function open(args) {
  if (typeof args.id === "string") {
    for (const row of tabs.values()) {
      if (row.id === args.id) return { ...row, existed: true };
    }
  }
  const tab = nextTab++;
  const row = { tab, url: args.url ?? "about:blank", title: "fake tab" };
  if (typeof args.id === "string") row.id = args.id;
  if (typeof args.group === "string") row.group = args.group;
  if (args.lent === true) row.lent = true;
  tabs.set(tab, row);
  return row;
}

function call(name, args) {
  switch (name) {
    case "tabs": {
      const action = args.action ?? "list";
      if (action === "new") return open(args);
      if (action === "close") {
        const selected = new Set();
        if (args.tab !== undefined) {
          const tab = resolveTab(args.tab);
          if (tab !== null) selected.add(tab);
        }
        if (Array.isArray(args.tabs)) {
          for (const value of args.tabs) {
            const tab = resolveTab(value);
            if (tab !== null) selected.add(tab);
          }
        }
        if (typeof args.group === "string") {
          for (const [tab, row] of tabs) if (row.group === args.group) selected.add(tab);
        }
        for (const tab of selected) tabs.delete(tab);
        return { closed: [...selected] };
      }
      const group = typeof args.group === "string" ? args.group : null;
      return { tabs: rows().filter((row) => group === null || row.group === group) };
    }
    case "navigate": {
      if (args.tab !== undefined) {
        const tab = resolveTab(args.tab);
        if (tab === null) return { error: `no tab ${args.tab}` };
        return { tab, url: args.url ?? "about:blank" };
      }
      return open(args);
    }
    case "snapshot": {
      const tab = resolveTab(args.tab);
      return tab === null ? { error: `no tab ${args.tab}` } : { tab, snapshot: "fake" };
    }
    case "handoff":
      return { outcome: "continued", tab: resolveTab(args.tab) ?? 0 };
    case "status":
      return { connected: true, pid: process.pid, tabs: rows() };
    case "echo-token":
      process.stderr.write(`echo token=${process.env.BROWSE_NOTIFY_TOKEN ?? ""}\n`);
      return { ok: true };
    case "crash":
      setTimeout(() => process.exit(7), 10);
      return { ok: true };
    default:
      return { ok: true, tool: name };
  }
}

const reader = createInterface({ input: process.stdin, crlfDelay: Infinity });
reader.on("line", (line) => {
  let message;
  try {
    message = JSON.parse(line);
  } catch {
    send({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "parse error" } });
    return;
  }
  const { id, method, params = {} } = message;
  if (id === undefined || id === null) return; // notifications
  if (method === "initialize") {
    send({
      jsonrpc: "2.0",
      id,
      result: {
        protocolVersion: "2025-06-18",
        capabilities: { tools: {} },
        serverInfo: { name: "fake-browse", version: "0.0.0" },
      },
    });
    return;
  }
  if (method === "ping") {
    send({ jsonrpc: "2.0", id, result: {} });
    return;
  }
  if (method === "tools/list") {
    send({
      jsonrpc: "2.0",
      id,
      result: {
        tools: TOOLS.map((name) => ({
          name,
          description: `fake ${name}`,
          inputSchema: { type: "object", properties: {} },
        })),
      },
    });
    return;
  }
  if (method === "tools/call") {
    if (params.name === "crash") {
      // No response: the process is about to exit.
      call(params.name, params.arguments ?? {});
      return;
    }
    sendResult(id, call(params.name, params.arguments ?? {}));
    return;
  }
  send({ jsonrpc: "2.0", id, error: { code: -32601, message: `no method ${method}` } });
});
