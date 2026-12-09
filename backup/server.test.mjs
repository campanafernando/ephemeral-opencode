import assert from "node:assert/strict";
import test, { after, before } from "node:test";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const DATA_DIR = fs.mkdtempSync(path.join(os.tmpdir(), "backup-test-"));
process.env.DATA_DIR = DATA_DIR;
process.env.BACKUP_TOKEN = "test-token";
process.env.BACKUP_RETENTION = "3";
process.env.KEEP_MIN = "1";

const { server } = await import("./server.js");
const SNAP_DIR = path.join(DATA_DIR, "snapshots");
const AUTH = { authorization: "Bearer test-token" };
let base;

before(async () => {
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  base = `http://127.0.0.1:${server.address().port}`;
});

after(() => {
  server.close();
  fs.rmSync(DATA_DIR, { recursive: true, force: true });
});

async function upload(count = 1) {
  const ids = [];
  for (let i = 0; i < count; i += 1) {
    const res = await fetch(`${base}/snapshot`, {
      method: "POST",
      headers: { ...AUTH, "content-type": "application/gzip" },
      body: Buffer.alloc(256, i + 1),
    });
    assert.equal(res.status, 201);
    ids.push((await res.json()).id);
    await new Promise((resolve) => setTimeout(resolve, 2));
  }
  return ids;
}

async function listIds() {
  const res = await fetch(`${base}/snapshots`, { headers: AUTH });
  assert.equal(res.status, 200);
  return (await res.json()).snapshots.map((row) => row.id);
}

async function prune(body) {
  const res = await fetch(`${base}/admin/prune`, {
    method: "POST",
    headers: { ...AUTH, "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  return { status: res.status, body: await res.json() };
}

test("admin prune requires auth", async () => {
  for (const headers of [{}, { authorization: "Bearer wrong" }]) {
    const res = await fetch(`${base}/admin/prune`, {
      method: "POST",
      headers: { ...headers, "content-type": "application/json" },
      body: JSON.stringify({ keep: 1 }),
    });
    assert.equal(res.status, 401);
  }
  const del = await fetch(`${base}/snapshot/1`, { method: "DELETE" });
  assert.equal(del.status, 401);
});

test("upload keeps BACKUP_RETENTION and latest", async () => {
  const ids = await upload(5);
  const kept = await listIds();
  assert.equal(kept.length, 3);
  assert.deepEqual(kept, ids.slice(-3).reverse());
  assert.equal(fs.readdirSync(SNAP_DIR).length, 3);
  const health = await (await fetch(`${base}/health`)).json();
  assert.deepEqual(health, { ok: true, service: "opencode-backup" });
});

test("prune honors requested retention and drops oldest", async () => {
  const before = await listIds();
  const { status, body } = await prune({ keep: 2 });
  assert.equal(status, 200);
  assert.equal(body.dry_run, false);
  assert.equal(body.latest, before[0]);
  assert.deepEqual(body.deleted, [before.at(-1)]);
  assert.equal(body.kept, 2);
  assert.deepEqual(await listIds(), before.slice(0, 2));
});

test("prune is idempotent", async () => {
  const before = await listIds();
  const { status, body } = await prune({ keep: 2 });
  assert.equal(status, 200);
  assert.deepEqual(body.deleted, []);
  assert.equal(body.kept, 2);
  assert.deepEqual(await listIds(), before);
});

test("prune never deletes the latest even with keep=0", async () => {
  const before = await listIds();
  const { status, body } = await prune({ keep: 0 });
  assert.equal(status, 200);
  assert.equal(body.kept, 1);
  assert.equal(body.latest, before[0]);
  assert.deepEqual(await listIds(), [before[0]]);
});

test("delete by id works and refuses the latest", async () => {
  const ids = await upload(2);
  const before = await listIds();
  const old = before.at(-1);
  const del = await fetch(`${base}/snapshot/${old}`, {
    method: "DELETE",
    headers: AUTH,
  });
  assert.equal(del.status, 200);
  assert.deepEqual(await listIds(), before.filter((id) => id !== old));
  const latest = ids.at(-1);
  const refused = await fetch(`${base}/snapshot/${latest}`, {
    method: "DELETE",
    headers: AUTH,
  });
  assert.equal(refused.status, 409);
  assert.deepEqual(await listIds(), before.filter((id) => id !== old));
});

test("dry run reports ids without deleting", async () => {
  const before = await listIds();
  const { status, body } = await prune({ keep: 1, dry_run: true });
  assert.equal(status, 200);
  assert.equal(body.dry_run, true);
  assert.deepEqual(body.deleted, before.slice(1));
  assert.deepEqual(await listIds(), before);
});
