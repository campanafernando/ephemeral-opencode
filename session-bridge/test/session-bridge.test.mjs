import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { createBridge } from "../session-bridge.mjs";

const TOKEN = "test-token-0123456789abcdef0123456789abcdef";
const PASSWORD = "test-opencode-password";
// Built at runtime so secret scanners do not flag a contiguous fake key.
const SECRET = ["sk", "test", "REDACTIONFIXTURE1234567890"].join("-");
const EMAIL = "person@example.com";
const LONG_TEXT = "z".repeat(300);
const SESSION_TITLE = `Fix ${SECRET} mail ${EMAIL} ${"x".repeat(200)}`;

function jsonResponse(res, status, body) {
  const data = JSON.stringify(body);
  res.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "content-length": Buffer.byteLength(data),
    connection: "close",
  });
  res.end(data);
}

function sessionFixture(overrides = {}) {
  return {
    id: "ses_alpha",
    parentID: null,
    projectID: "prj_demo",
    title: SESSION_TITLE,
    time: {
      created: 1700000000000,
      updated: 1700000100000,
      busy: 1700000050000,
      idle: 1700000060000,
    },
    outcome: "succeeded",
    location: { directory: "/home/user/personal/demo" },
    cost: 0.0123,
    tokens: { input: 10, output: 20, reasoning: 3, cache: { read: 5, write: 1 } },
    metadata: { note: "must-not-be-exposed" },
    agent: "build",
    model: { id: "model-x", providerID: "provider-y" },
    ...overrides,
  };
}

const SESSIONS = [
  sessionFixture(),
  sessionFixture({
    id: "ses_beta",
    projectID: "prj_other",
    title: "Second session",
    time: { created: 1700000200000, updated: 1700000300000, busy: 1700000250000 },
    outcome: null,
    cost: 0,
    tokens: undefined,
    location: { directory: "/home/user/z2/other" },
  }),
];

const MESSAGES = {
  ses_alpha: [
    {
      id: "msg_user_1",
      type: "user",
      time: { created: 1700000001000 },
      text: `Use ${SECRET}, mail ${EMAIL}, path /home/user/secret-project. ${LONG_TEXT}`,
    },
    {
      id: "msg_assistant_1",
      type: "assistant",
      time: { created: 1700000002000 },
      content: [
        { type: "text", text: "All done. Bearer abcdefghijklmnop" },
        {
          type: "tool",
          name: "bash",
          state: {
            input: {
              command:
                "curl -H '" +
                "Authorization: Bearer " +
                "tool-secret" +
                "' https://example.com",
            },
            output: "TOOL OUTPUT SECRET",
          },
        },
        {
          type: "tool",
          name: "read",
          state: { input: { path: "/root/.ssh/id_rsa" } },
        },
      ],
      cost: 0.01,
    },
    {
      id: "msg_system_1",
      type: "system",
      time: { created: 1700000003000 },
      text: "SYSTEM PROMPT MUST NOT LEAK",
    },
  ],
};

function createFakeOpenCode() {
  const state = { password: PASSWORD, requests: [] };
  const server = http.createServer((req, res) => {
    const url = new URL(req.url || "/", "http://fake.invalid");
    state.requests.push({
      method: req.method,
      pathname: url.pathname,
      search: url.search,
      authorization: req.headers.authorization,
    });

    const expected = `Basic ${Buffer.from(`opencode:${state.password}`, "utf8").toString("base64")}`;
    if (req.headers.authorization !== expected) {
      return jsonResponse(res, 401, { _tag: "UnauthorizedError" });
    }
    if (req.method !== "GET") {
      return jsonResponse(res, 405, { error: "method_not_allowed" });
    }

    if (url.pathname === "/api/info") {
      return jsonResponse(res, 200, { version: "2.4.3", pid: 123 });
    }

    if (url.pathname === "/api/session") {
      const limit = Number(url.searchParams.get("limit") || 50);
      const project = url.searchParams.get("project");
      let data = SESSIONS;
      if (project) data = data.filter((session) => session.projectID === project);
      return jsonResponse(res, 200, {
        data: data.slice(0, limit),
        cursor: { next: "next-cursor", previous: "prev-cursor" },
      });
    }

    const detail = /^\/api\/session\/([^/]+)$/.exec(url.pathname);
    if (detail) {
      const id = decodeURIComponent(detail[1]);
      const session = SESSIONS.find((item) => item.id === id);
      if (!session) return jsonResponse(res, 404, { _tag: "SessionNotFoundError" });
      return jsonResponse(res, 200, { data: session });
    }

    const messages = /^\/api\/session\/([^/]+)\/message$/.exec(url.pathname);
    if (messages) {
      const id = decodeURIComponent(messages[1]);
      const limit = Number(url.searchParams.get("limit") || 50);
      const data = (MESSAGES[id] || []).slice(0, limit);
      return jsonResponse(res, 200, {
        data,
        cursor: { next: null, previous: null },
      });
    }

    return jsonResponse(res, 404, { error: "not_found" });
  });

  return { state, server };
}

function writeServiceFile(filePath, url, password, mtime = null) {
  fs.writeFileSync(filePath, JSON.stringify({ url, password }), { mode: 0o600 });
  if (mtime) fs.utimesSync(filePath, mtime, mtime);
}

async function startFake(fake) {
  await new Promise((resolve, reject) => {
    fake.server.once("error", reject);
    fake.server.listen(0, "127.0.0.1", () => {
      fake.server.off("error", reject);
      resolve();
    });
  });
  fake.url = `http://127.0.0.1:${fake.server.address().port}`;
  return fake;
}

async function stopFake(fake) {
  if (!fake.server.listening) return;
  fake.server.closeAllConnections?.();
  await new Promise((resolve) => fake.server.close(() => resolve()));
}

async function createHarness(t, overrides = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "session-bridge-test-"));
  const fake = await startFake(createFakeOpenCode());
  const servicePath = path.join(dir, "service.json");
  writeServiceFile(servicePath, fake.url, PASSWORD);
  const serviceMtime = new Date(1700000000000);
  fs.utimesSync(servicePath, serviceMtime, serviceMtime);

  const bridge = createBridge({
    env: {
      SESSION_BRIDGE_TOKEN: TOKEN,
      OPENCODE_SERVICE_JSON: servicePath,
      HOST: "127.0.0.1",
      PORT: "0",
      SESSION_BRIDGE_TIMEOUT_SECONDS: "2",
      SESSION_BRIDGE_TITLE_MAX_CHARS: String(overrides.titleMaxChars ?? 40),
      SESSION_BRIDGE_MESSAGE_MAX_CHARS: String(overrides.messageMaxChars ?? 80),
      SESSION_BRIDGE_LOG_LEVEL: "silent",
    },
    servicePath,
  });
  const address = await bridge.start();

  t.after(async () => {
    await bridge.stop();
    await stopFake(fake);
    fs.rmSync(dir, { recursive: true, force: true });
  });

  return {
    bridge,
    fake,
    dir,
    servicePath,
    serviceMtime,
    baseUrl: `http://127.0.0.1:${address.port}`,
    upstreamUrl: fake.url,
  };
}

async function request(baseUrl, pathname, { token = TOKEN, method = "GET" } = {}) {
  const headers = {};
  if (token !== null) headers.authorization = `Bearer ${token}`;
  const response = await fetch(`${baseUrl}${pathname}`, { method, headers });
  const body = await response.json();
  return { status: response.status, body, headers: response.headers };
}

test("health is public and exposes no URL, password or path", async (t) => {
  const harness = await createHarness(t);
  const result = await request(harness.baseUrl, "/health", { token: null });

  assert.equal(result.status, 200);
  assert.equal(result.body.ok, true);
  assert.equal(result.body.service, "opencode-session-bridge");
  assert.equal(result.body.read_only, true);
  assert.equal(result.body.opencode_reachable, true);
  assert.equal(result.body.opencode_version, "2.4.3");
  assert.match(result.body.version, /^\d+\.\d+\.\d+$/);

  const serialized = JSON.stringify(result.body);
  assert.ok(!serialized.includes(harness.upstreamUrl));
  assert.ok(!serialized.includes(PASSWORD));
  assert.ok(!serialized.includes("service.json"));
  assert.ok(!serialized.includes("/root/"));
});

test("v1 routes require a Bearer header and never accept a query token", async (t) => {
  const harness = await createHarness(t);

  const missing = await request(harness.baseUrl, "/v1/sessions", { token: null });
  assert.equal(missing.status, 401);
  assert.deepEqual(missing.body, { error: "unauthorized" });

  const wrong = await request(harness.baseUrl, "/v1/sessions", { token: "wrong-token" });
  assert.equal(wrong.status, 401);
  assert.deepEqual(wrong.body, { error: "unauthorized" });

  const queryOnly = await request(
    harness.baseUrl,
    `/v1/sessions?token=${encodeURIComponent(TOKEN)}&auth_token=${encodeURIComponent(TOKEN)}`,
    { token: null },
  );
  assert.equal(queryOnly.status, 401);
  assert.deepEqual(queryOnly.body, { error: "unauthorized" });

  const valid = await request(harness.baseUrl, "/v1/sessions");
  assert.equal(valid.status, 200);
});

test("lists sessions with safe fields, redaction, truncation and filters", async (t) => {
  const harness = await createHarness(t);
  const result = await request(
    harness.baseUrl,
    "/v1/sessions?project_id=prj_demo&limit=1",
  );

  assert.equal(result.status, 200);
  assert.equal(result.body.read_only, true);
  assert.equal(result.body.next_cursor, "next-cursor");
  assert.equal(result.body.previous_cursor, "prev-cursor");
  assert.equal(result.body.data.length, 1);

  const session = result.body.data[0];
  assert.equal(session.id, "ses_alpha");
  assert.equal(session.parent_id, null);
  assert.equal(session.project_id, "prj_demo");
  assert.equal(session.status, "idle");
  assert.equal(session.read_only, true);
  assert.equal(session.source, "opencode");
  assert.equal(session.time.created, 1700000000000);
  assert.equal(session.time.updated, 1700000100000);
  assert.match(session.created_at, /^\d{4}-\d{2}-\d{2}T/);
  assert.ok(session.title.length <= 40);
  assert.ok(!session.title.includes(SECRET));
  assert.ok(!session.title.includes(EMAIL));
  assert.ok(!("location" in session));
  assert.ok(!("metadata" in session));
  assert.ok(!("agent" in session));
  assert.ok(!("model" in session));
  assert.ok(!JSON.stringify(session).includes("/home/user"));

  const listRequest = harness.fake.state.requests.find(
    (item) => item.pathname === "/api/session",
  );
  assert.match(listRequest.search, /project=prj_demo/);
  assert.match(listRequest.search, /limit=1/);

  const invalidLimit = await request(harness.baseUrl, "/v1/sessions?limit=500");
  assert.equal(invalidLimit.status, 400);
  assert.deepEqual(invalidLimit.body, { error: "invalid_limit" });

  const emptyParams = await request(
    harness.baseUrl,
    "/v1/sessions?project_id=&limit=&cursor=",
  );
  assert.equal(emptyParams.status, 200);
  assert.equal(emptyParams.body.data.length, 2);
});

test("gets one session's safe metadata and handles missing or invalid ids", async (t) => {
  const harness = await createHarness(t);
  const result = await request(harness.baseUrl, "/v1/sessions/ses_alpha");

  assert.equal(result.status, 200);
  assert.equal(result.body.id, "ses_alpha");
  assert.equal(result.body.project_id, "prj_demo");
  assert.equal(result.body.cost, 0.0123);
  assert.deepEqual(result.body.tokens, {
    input: 10,
    output: 20,
    reasoning: 3,
    cache_read: 5,
    cache_write: 1,
  });
  assert.ok(!("location" in result.body));
  assert.ok(!("metadata" in result.body));
  assert.ok(!JSON.stringify(result.body).includes("/home/user"));
  assert.ok(!result.body.title.includes(SECRET));

  const missing = await request(harness.baseUrl, "/v1/sessions/ses_missing");
  assert.equal(missing.status, 404);
  assert.deepEqual(missing.body, { error: "not_found" });

  const before = harness.fake.state.requests.length;
  const traversal = await request(
    harness.baseUrl,
    "/v1/sessions/..%2F..%2Fapi%2Ffs",
  );
  assert.equal(traversal.status, 404);
  assert.equal(harness.fake.state.requests.length, before);
});

test("messages expose only roles, sanitized text and tool counts", async (t) => {
  const harness = await createHarness(t);
  const result = await request(
    harness.baseUrl,
    "/v1/sessions/ses_alpha/messages?limit=10",
  );

  assert.equal(result.status, 200);
  assert.equal(result.body.read_only, true);
  assert.equal(result.body.data.length, 3);
  assert.deepEqual(
    result.body.data.map((message) => message.role),
    ["user", "assistant", "system"],
  );

  const [user, assistant, system] = result.body.data;
  assert.equal(user.id, "msg_user_1");
  assert.equal(user.truncated, true);
  assert.ok(user.text.length <= 80);
  assert.ok(!user.text.includes(SECRET));
  assert.ok(!user.text.includes(EMAIL));

  assert.equal(assistant.truncated, false);
  assert.equal(assistant.tool_count, 2);
  assert.ok(!assistant.text.includes("abcdefghijklmnop"));

  assert.equal(system.text, "");
  assert.equal(system.tool_count, 0);

  const serialized = JSON.stringify(result.body);
  for (const forbidden of [
    SECRET,
    EMAIL,
    "abcdefghijklmnop",
    "TOOL OUTPUT",
    "/root/.ssh",
    "/home/user",
    "curl -H",
    "SYSTEM PROMPT",
    '"content"',
    '"state"',
  ]) {
    assert.ok(!serialized.includes(forbidden), `leaked: ${forbidden}`);
  }
});

test("handoff returns a curated summary without transcript or deep link", async (t) => {
  const harness = await createHarness(t);
  const result = await request(harness.baseUrl, "/v1/sessions/ses_alpha/handoff");

  assert.equal(result.status, 200);
  assert.equal(result.body.session_id, "ses_alpha");
  assert.equal(result.body.project_id, "prj_demo");
  assert.equal(result.body.deep_link, null);
  assert.equal(result.body.messages_sampled, 3);
  assert.equal(result.body.tool_count, 2);
  assert.equal(result.body.read_only, true);
  assert.ok(result.body.summary.length <= 500);
  assert.match(result.body.created_at, /^\d{4}-\d{2}-\d{2}T/);
  assert.ok(!("transcript" in result.body));
  assert.ok(!("messages" in result.body));

  const serialized = JSON.stringify(result.body);
  for (const forbidden of [
    SECRET,
    EMAIL,
    "abcdefghijklmnop",
    "TOOL OUTPUT",
    "/root/.ssh",
    "/home/user",
    "SYSTEM PROMPT",
  ]) {
    assert.ok(!serialized.includes(forbidden), `leaked: ${forbidden}`);
  }

  const handoffRequest = harness.fake.state.requests.find(
    (item) => item.pathname === "/api/session/ses_alpha/message" && item.search.includes("order=desc"),
  );
  assert.ok(handoffRequest, "handoff should sample messages with order=desc");
});

test("writes return 403 read_only and unknown routes are not proxied", async (t) => {
  const harness = await createHarness(t);

  for (const method of ["POST", "PATCH", "DELETE"]) {
    const result = await request(harness.baseUrl, "/v1/sessions", { method });
    assert.equal(result.status, 403);
    assert.deepEqual(result.body, { error: "read_only" });
  }

  const unauthenticatedWrite = await request(harness.baseUrl, "/v1/sessions", {
    method: "POST",
    token: null,
  });
  assert.equal(unauthenticatedWrite.status, 401);

  for (const pathname of [
    "/v1/fs",
    "/v1/shell",
    "/v1/config",
    "/v1/credentials",
    "/v1/sessions/ses_alpha/shell",
    "/v1/sessions/ses_alpha/message/msg_user_1",
  ]) {
    const result = await request(harness.baseUrl, pathname);
    assert.equal(result.status, 404, pathname);
    assert.deepEqual(result.body, { error: "not_found" });
  }
});

test("rejects request bodies over 64KB", async (t) => {
  const harness = await createHarness(t);
  const response = await fetch(`${harness.baseUrl}/v1/sessions`, {
    method: "POST",
    headers: {
      authorization: `Bearer ${TOKEN}`,
      "content-type": "application/json",
    },
    body: JSON.stringify({ padding: "x".repeat(70 * 1024) }),
  });

  assert.equal(response.status, 413);
  assert.deepEqual(await response.json(), { error: "payload_too_large" });
});

test("re-reads service.json once after an upstream 401", async (t) => {
  const harness = await createHarness(t);

  const first = await request(harness.baseUrl, "/v1/sessions");
  assert.equal(first.status, 200);
  const before = harness.fake.state.requests.length;

  harness.fake.state.password = "rotated-opencode-passw";
  // Same length and mtime as the cached file, so the sidecar must discover the
  // rotation through a 401 (not through the mtime cache).
  writeServiceFile(
    harness.servicePath,
    harness.upstreamUrl,
    "rotated-opencode-passw",
    harness.serviceMtime,
  );

  const rotated = await request(harness.baseUrl, "/v1/sessions");
  assert.equal(rotated.status, 200);
  assert.ok(
    harness.fake.state.requests.length >= before + 2,
    "expected a 401 followed by a successful retry",
  );

  // If the rotated password is not written to service.json, the sidecar must
  // stop after one re-read instead of looping.
  harness.fake.state.password = "unpublished-password";
  const stale = await request(harness.baseUrl, "/v1/sessions");
  assert.equal(stale.status, 503);
  assert.deepEqual(stale.body, { error: "upstream_unavailable" });
});

test("upstream down yields 503 and health reports it without failing", async (t) => {
  const harness = await createHarness(t);

  const healthy = await request(harness.baseUrl, "/v1/sessions");
  assert.equal(healthy.status, 200);

  await stopFake(harness.fake);

  const unavailable = await request(harness.baseUrl, "/v1/sessions");
  assert.equal(unavailable.status, 503);
  assert.deepEqual(unavailable.body, { error: "upstream_unavailable" });

  const health = await request(harness.baseUrl, "/health", { token: null });
  assert.equal(health.status, 200);
  assert.equal(health.body.ok, true);
  assert.equal(health.body.opencode_reachable, false);
  assert.equal(health.body.opencode_version, null);
});

test("missing or non-loopback service.json yields 503 without leaking details", async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "session-bridge-config-"));
  const servicePath = path.join(dir, "service.json");
  const bridge = createBridge({
    env: {
      SESSION_BRIDGE_TOKEN: TOKEN,
      OPENCODE_SERVICE_JSON: servicePath,
      HOST: "127.0.0.1",
      PORT: "0",
      SESSION_BRIDGE_TIMEOUT_SECONDS: "2",
      SESSION_BRIDGE_LOG_LEVEL: "silent",
    },
    servicePath,
  });
  const address = await bridge.start();
  t.after(async () => {
    await bridge.stop();
    fs.rmSync(dir, { recursive: true, force: true });
  });
  const baseUrl = `http://127.0.0.1:${address.port}`;

  const missing = await request(baseUrl, "/v1/sessions");
  assert.equal(missing.status, 503);
  assert.deepEqual(missing.body, { error: "upstream_unavailable" });

  writeServiceFile(servicePath, "http://192.0.2.1:49374", "external-password");
  const nonLoopback = await request(baseUrl, "/v1/sessions");
  assert.equal(nonLoopback.status, 503);
  assert.deepEqual(nonLoopback.body, { error: "upstream_unavailable" });
});
