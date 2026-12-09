import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import http from "node:http";
import { createInterface } from "node:readline";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { parseTagged, tagFor } from "../lib/session.mjs";

const HERE = fileURLToPath(new URL(".", import.meta.url));
const WRAPPER = fileURLToPath(new URL("../browse-wrapper.mjs", import.meta.url));
const FAKE = fileURLToPath(new URL("./fake-mcp-child.mjs", import.meta.url));
const SESSION_A = "ses_lane_b_alpha_0001";
const SESSION_B = "ses_lane_b_beta_0002";
const TAG_A = tagFor(SESSION_A);
const TAG_B = tagFor(SESSION_B);
const pluginPrefix = (id) =>
  `s${String(id).replace(/^ses_/, "").replace(/[^a-zA-Z0-9]/g, "").toLowerCase().slice(0, 16)}-`;
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function waitFor(predicate, timeout = 5_000, interval = 50) {
  const deadline = Date.now() + timeout;
  let last;
  while (Date.now() < deadline) {
    try {
      const value = await predicate();
      if (value) return value;
    } catch (error) {
      last = error;
    }
    await delay(interval);
  }
  throw new Error(`timed out${last ? `: ${last.message}` : ""}`);
}

function payload(response) {
  assert.ok(response.result, `expected a result, got ${JSON.stringify(response)}`);
  const text = response.result.content?.find((item) => item.type === "text")?.text;
  assert.equal(typeof text, "string", `expected text content, got ${JSON.stringify(response)}`);
  return JSON.parse(text);
}

class Wrapper {
  constructor(env = {}) {
    this.next = 1;
    this.waiters = new Map();
    this.notifications = [];
    this.stderr = "";
    this.stdoutErrors = [];
    this.stopped = false;
    this.proc = spawn(process.execPath, [WRAPPER], {
      stdio: ["pipe", "pipe", "pipe"],
      env: {
        ...process.env,
        BROWSE_CHILD: process.execPath,
        BROWSE_CHILD_ARGS: JSON.stringify([FAKE]),
        BROWSE_WRAPPER_LOG: "1",
        ...env,
      },
    });
    this.spawned = new Promise((resolve, reject) => {
      this.proc.once("spawn", resolve);
      this.proc.once("error", reject);
    });
    this.spawned.catch(() => {});
    createInterface({ input: this.proc.stdout, crlfDelay: Infinity }).on("line", (line) => {
      let message;
      try {
        message = JSON.parse(line);
      } catch {
        this.stdoutErrors.push(line);
        return;
      }
      if (message?.id !== undefined && message?.id !== null && this.waiters.has(String(message.id))) {
        const resolve = this.waiters.get(String(message.id));
        this.waiters.delete(String(message.id));
        resolve(message);
      } else {
        this.notifications.push(message);
      }
    });
    createInterface({ input: this.proc.stderr, crlfDelay: Infinity }).on("line", (line) => {
      this.stderr += `${line}\n`;
    });
    this.proc.on("exit", () => {
      for (const resolve of this.waiters.values()) {
        resolve({ error: { code: -32099, message: "wrapper exited" } });
      }
      this.waiters.clear();
    });
  }

  request(method, params = {}, session) {
    const id = this.next++;
    const message = { jsonrpc: "2.0", id, method, params: { ...params } };
    if (session) message.params._meta = { "ai.opencode/sessionID": session };
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.waiters.delete(String(id));
        reject(new Error(`timeout waiting for ${method}`));
      }, 12_000);
      this.waiters.set(String(id), (response) => {
        clearTimeout(timer);
        resolve(response);
      });
      this.proc.stdin.write(`${JSON.stringify(message)}\n`);
    });
  }

  async ready(session = SESSION_A) {
    await waitFor(
      async () => {
        const response = await this.request("ping", {}, session);
        return !response.error;
      },
      20_000,
      100,
    );
  }

  static async create(env = {}) {
    let last;
    for (let attempt = 0; attempt < 30; attempt += 1) {
      const wrapper = new Wrapper(env);
      try {
        await wrapper.spawned;
        return wrapper;
      } catch (error) {
        last = error;
        wrapper.proc.kill("SIGKILL");
        if (error.code !== "EAGAIN" && error.code !== "ENOMEM") throw error;
        await delay(100 + attempt * 50);
      }
    }
    throw last;
  }

  call(name, args, session) {
    return this.request("tools/call", { name, arguments: args }, session);
  }

  async stop() {
    if (this.stopped) return;
    this.stopped = true;
    if (this.proc.exitCode !== null) return;
    this.proc.kill("SIGTERM");
    await Promise.race([once(this.proc, "exit"), delay(2_000)]);
    if (this.proc.exitCode === null) this.proc.kill("SIGKILL");
  }
}

async function notifyServer({ delayMs = 0 } = {}) {
  const hits = [];
  let completed = 0;
  const server = http.createServer((req, res) => {
    let body = "";
    req.setEncoding("utf8");
    req.on("data", (chunk) => {
      body += chunk;
    });
    req.on("end", () => {
      hits.push({ body, authorization: req.headers.authorization ?? null });
      const finish = () => {
        completed += 1;
        if (!res.writableEnded) {
          res.writeHead(202, { "content-type": "application/json" });
          res.end('{"ok":true}');
        }
      };
      if (delayMs > 0) setTimeout(finish, delayMs);
      else finish();
    });
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const { port } = server.address();
  return {
    url: `http://127.0.0.1:${port}/notify`,
    hits,
    get completed() {
      return completed;
    },
    async close() {
      server.closeAllConnections?.();
      server.close();
      await Promise.race([once(server, "close"), delay(1_000)]);
    },
  };
}

test("A sees its tab; B does not; chosen ids and numeric ids are scoped", async (t) => {
  assert.equal(TAG_A, "slanebalpha0001", "same 16-lowercase namespace as browse-scope");
  assert.equal(`${TAG_A}-`, pluginPrefix(SESSION_A), "byte-identical to the plugin prefix");
  assert.equal(parseTagged(`${TAG_A}-work-mail`).tag, TAG_A);

  const wrapper = await Wrapper.create();
  t.after(() => wrapper.stop());
  await wrapper.ready();

  const initialized = await wrapper.request(
    "initialize",
    { protocolVersion: "2025-06-18", clientInfo: { name: "wrapper-test" } },
    SESSION_A,
  );
  assert.equal(initialized.result.serverInfo.name, "fake-browse");

  const created = payload(
    await wrapper.call("tabs", { action: "new", id: "work-mail" }, SESSION_A),
  );
  assert.equal(created.tab, 10);
  assert.equal(created.id, `${TAG_A}-work-mail`, "results keep the plugin-visible prefix");

  const listA = payload(await wrapper.call("tabs", { action: "list" }, SESSION_A));
  assert.deepEqual(listA.tabs.map((row) => row.tab), [10]);
  assert.equal(listA.tabs[0].id, `${TAG_A}-work-mail`);

  const listB = payload(await wrapper.call("tabs", { action: "list" }, SESSION_B));
  assert.deepEqual(listB.tabs, [], "B must not see A's tab");

  const cross = await wrapper.call("snapshot", { tab: 10 }, SESSION_B);
  assert.ok(cross.error, "B's numeric access to A's tab must fail");
  assert.match(cross.error.message, /another agent session|isn't yours/);

  const ownB = payload(await wrapper.call("tabs", { action: "new", id: "work-mail" }, SESSION_B));
  assert.equal(ownB.tab, 11, "the same chosen id is independent per session");
  assert.equal(ownB.id, `${TAG_B}-work-mail`);

  const listB2 = payload(await wrapper.call("tabs", { action: "list" }, SESSION_B));
  assert.deepEqual(listB2.tabs.map((row) => row.tab), [11]);
  const listA2 = payload(await wrapper.call("tabs", { action: "list" }, SESSION_A));
  assert.deepEqual(listA2.tabs.map((row) => row.tab), [10], "B's tab stayed private");

  const foreign = await wrapper.call(
    "tabs",
    { action: "new", id: `${TAG_A}-work-mail` },
    SESSION_B,
  );
  assert.ok(foreign.error, "a foreign chosen id must be rejected");
  assert.match(foreign.error.message, /another agent session/);

  assert.equal(payload(await wrapper.call("snapshot", { tab: 11 }, SESSION_B)).tab, 11);
  const crossBack = await wrapper.call("snapshot", { tab: 11 }, SESSION_A);
  assert.ok(crossBack.error, "A must not use B's tab");

  // The active plugin prefixes args before the wrapper sees them: a bare
  // re-prefix or a foreign-prefix rejection would break this composition.
  assert.equal(
    payload(await wrapper.call("snapshot", { tab: `${TAG_A}-work-mail` }, SESSION_A)).tab,
    10,
  );
  const pluginOwn = payload(
    await wrapper.call("tabs", { action: "new", id: `${TAG_A}-plugin`, group: TAG_A }, SESSION_A),
  );
  assert.equal(pluginOwn.id, `${TAG_A}-plugin`, "an already-prefixed id is not prefixed again");
  assert.equal(pluginOwn.group, TAG_A, "the plugin's bare base tag is a valid group");
  const grouped = payload(await wrapper.call("tabs", { action: "list", group: TAG_A }, SESSION_A));
  assert.deepEqual(grouped.tabs.map((row) => row.tab), [pluginOwn.tab]);

  const foreignGroup = await wrapper.call(
    "tabs",
    { action: "new", id: "foreign-group", group: TAG_B },
    SESSION_A,
  );
  assert.ok(foreignGroup.error, "another session's bare base tag is foreign");
});

test("bot tools/list hides denied tools and tools/call enforces it; admin is unscoped", async (t) => {
  const bot = await Wrapper.create();
  t.after(() => bot.stop());
  await bot.ready();

  const listed = await bot.request("tools/list", {}, SESSION_B);
  const names = listed.result.tools.map((tool) => tool.name);
  for (const denied of ["eval", "upload", "settings", "recording"]) {
    assert.ok(!names.includes(denied), `${denied} must be hidden from a bot`);
  }
  for (const allowed of ["tabs", "navigate", "snapshot", "handoff", "status"]) {
    assert.ok(names.includes(allowed), `${allowed} must stay available`);
  }

  const deniedCall = await bot.call("eval", { script: "1" }, SESSION_B);
  assert.equal(deniedCall.error.code, -32601);
  assert.match(deniedCall.error.message, /not available/);

  const admin = await Wrapper.create({ BROWSE_ADMIN_SESSIONS: SESSION_B });
  t.after(() => admin.stop());
  await admin.ready();

  const adminList = await admin.request("tools/list", {}, SESSION_B);
  const adminNames = adminList.result.tools.map((tool) => tool.name);
  assert.ok(adminNames.includes("eval"), "an admin session sees every tool");

  assert.equal(payload(await admin.call("eval", { script: "1" }, SESSION_B)).ok, true);

  payload(await admin.call("tabs", { action: "new", id: "alpha" }, SESSION_A));
  const adminTabs = payload(await admin.call("tabs", { action: "list" }, SESSION_B));
  assert.deepEqual(adminTabs.tabs.map((row) => row.tab), [10], "an admin list is not scoped");
  const adminCross = payload(await admin.call("snapshot", { tab: 10 }, SESSION_B));
  assert.equal(adminCross.tab, 10, "an admin session may use any tab");
});

test("handoff posts once per dedupe window and never blocks the call", async (t) => {
  const notify = await notifyServer({ delayMs: 1_500 });
  t.after(() => notify.close());
  const wrapper = await Wrapper.create({
    BROWSE_NOTIFY_URL: notify.url,
    BROWSE_NOTIFY_TOKEN: "dummy-notify-token-123",
    BROWSE_NOTIFY_TIMEOUT_MS: "3000",
  });
  t.after(() => wrapper.stop());
  await wrapper.ready();

  payload(await wrapper.call("tabs", { action: "new", id: "signin" }, SESSION_A));

  const started = Date.now();
  const first = payload(
    await wrapper.call("handoff", { tab: 10, message: "Sign in, then Continue." }, SESSION_A),
  );
  const elapsed = Date.now() - started;
  assert.equal(first.outcome, "continued");
  assert.ok(elapsed < 1_000, `handoff returned in ${elapsed} ms; notify must not block`);
  assert.equal(notify.completed, 0, "the notify POST was still in flight");

  await waitFor(() => notify.hits.length === 1);
  const hit = notify.hits[0];
  assert.equal(hit.authorization, "Bearer dummy-notify-token-123");
  const body = JSON.parse(hit.body);
  assert.match(body.text, /Handoff waiting/);
  assert.match(body.text, new RegExp(TAG_A));
  assert.ok(body.dedupe_key);
  assert.ok(!hit.body.includes("dummy-notify-token-123"));

  payload(await wrapper.call("handoff", { tab: 10, message: "Sign in, then Continue." }, SESSION_A));
  await delay(150);
  assert.equal(notify.hits.length, 1, "a repeated handoff inside the window is deduped");
});

test("a child crash fails pending calls and the wrapper respawns", async (t) => {
  const wrapper = await Wrapper.create();
  t.after(() => wrapper.stop());
  await wrapper.ready();

  payload(await wrapper.call("tabs", { action: "new", id: "doomed" }, SESSION_A));
  const before = payload(await wrapper.call("status", {}, SESSION_A));

  const crashed = await wrapper.call("crash", {}, SESSION_A);
  assert.equal(crashed.error.code, -32000);
  assert.match(crashed.error.message, /exited|reconnecting/);

  let after;
  await waitFor(async () => {
    const response = await wrapper.call("status", {}, SESSION_A);
    if (response.error) return false;
    after = payload(response);
    return after.pid !== before.pid;
  });
  assert.notEqual(after.pid, before.pid, "a fresh child serves the next call");
});

test("logs redact tokens and never print the raw session id", async (t) => {
  const notify = await notifyServer();
  t.after(() => notify.close());
  const wrapper = await Wrapper.create({
    BROWSE_NOTIFY_URL: notify.url,
    BROWSE_NOTIFY_TOKEN: "dummy-notify-token-123",
    BROWSE_RELAY_TOKEN: "dummy-relay-token-456",
  });
  t.after(() => wrapper.stop());
  await wrapper.ready();

  payload(await wrapper.call("tabs", { action: "new", id: "logs" }, SESSION_A));
  payload(await wrapper.call("handoff", { tab: 10, message: "Continue." }, SESSION_A));
  payload(await wrapper.call("echo-token", {}, SESSION_A));

  await waitFor(() => wrapper.stderr.includes("token=[redacted]"));
  assert.ok(wrapper.stderr.includes("[browse-wrapper]"), "wrapper lifecycle logs are present");
  assert.ok(!wrapper.stderr.includes("dummy-notify-token-123"));
  assert.ok(!wrapper.stderr.includes("dummy-relay-token-456"));
  assert.ok(!wrapper.stderr.includes(SESSION_A), "raw session ids stay out of logs");
  assert.deepEqual(wrapper.stdoutErrors, []);
});
