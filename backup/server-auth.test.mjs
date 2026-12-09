import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const TOKEN = "test-backup-token-do-not-print";

function freePort() {
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.listen(0, "127.0.0.1", () => {
      const p = s.address().port;
      s.close(() => resolve(p));
    });
    s.on("error", reject);
  });
}

async function start(extraEnv = {}) {
  const port = await freePort();
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), "backup-test-"));
  const child = spawn("node", [path.join(here, "server.js")], {
    env: {
      ...process.env,
      PORT: String(port),
      DATA_DIR: dataDir,
      BACKUP_TOKEN: TOKEN,
      ALLOW_QUERY_TOKEN: "",
      ...extraEnv,
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let out = "";
  child.stdout.on("data", (d) => (out += d));
  child.stderr.on("data", (d) => (out += d));
  const base = `http://127.0.0.1:${port}`;
  for (let i = 0; i < 100; i++) {
    try {
      const r = await fetch(`${base}/health`);
      if (r.ok) return { child, base, dataDir, out: () => out };
    } catch {}
    await new Promise((r) => setTimeout(r, 100));
  }
  child.kill("SIGKILL");
  throw new Error(`backup server did not start: ${out}`);
}

async function stop({ child, dataDir }) {
  child.kill("SIGKILL");
  await new Promise((r) => child.once("exit", r));
  fs.rmSync(dataDir, { recursive: true, force: true });
}

test("health is liveness-only (no ids/sizes/counts/timestamps)", async () => {
  const srv = await start();
  try {
    const r = await fetch(`${srv.base}/health`);
    assert.equal(r.status_code ?? r.status, 200);
    const body = await r.json();
    assert.deepEqual(Object.keys(body).sort(), ["ok", "service"]);
    const text = JSON.stringify(body);
    for (const leak of ["snapshot", "latest", "created_at", "size", '"id"']) {
      assert.ok(!text.includes(leak), `health leaked: ${leak}`);
    }
  } finally {
    await stop(srv);
  }
});

test("?token= is rejected (401); Bearer header works on /snapshots", async () => {
  const srv = await start();
  try {
    let r = await fetch(`${srv.base}/snapshots?token=${TOKEN}`);
    assert.equal(r.status, 401);
    r = await fetch(`${srv.base}/snapshots`);
    assert.equal(r.status, 401);
    r = await fetch(`${srv.base}/snapshots`, {
      headers: { Authorization: `Bearer ${TOKEN}` },
    });
    assert.equal(r.status, 200);
    assert.deepEqual(await r.json(), { snapshots: [] });
  } finally {
    await stop(srv);
  }
});

test("?token= works only when ALLOW_QUERY_TOKEN=1 (legacy, default off)", async () => {
  const srv = await start({ ALLOW_QUERY_TOKEN: "1" });
  try {
    const r = await fetch(`${srv.base}/snapshots?token=${TOKEN}`);
    assert.equal(r.status, 200);
  } finally {
    await stop(srv);
  }
});
