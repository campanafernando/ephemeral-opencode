import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import net from "node:net";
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
  const child = spawn("node", [path.join(here, "link-helper.mjs")], {
    env: {
      ...process.env,
      LINK_HELPER_PORT: String(port),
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
      if (r.ok) return { child, base };
    } catch {}
    await new Promise((r) => setTimeout(r, 100));
  }
  child.kill("SIGKILL");
  throw new Error(`link-helper did not start: ${out}`);
}

async function stop({ child }) {
  child.kill("SIGKILL");
  await new Promise((r) => child.once("exit", r));
}

test("?token= rejected (401); Bearer accepted (404 on unknown route, not 401)", async () => {
  const srv = await start();
  try {
    let r = await fetch(`${srv.base}/server-info?token=${TOKEN}`);
    assert.equal(r.status, 401);
    r = await fetch(`${srv.base}/nope`, {
      headers: { Authorization: `Bearer ${TOKEN}` },
    });
    assert.equal(r.status, 404);
    r = await fetch(`${srv.base}/nope`);
    assert.equal(r.status, 401);
  } finally {
    await stop(srv);
  }
});

test("?token= works only when ALLOW_QUERY_TOKEN=1 (legacy, default off)", async () => {
  const srv = await start({ ALLOW_QUERY_TOKEN: "1" });
  try {
    const r = await fetch(`${srv.base}/nope?token=${TOKEN}`);
    assert.equal(r.status, 404);
  } finally {
    await stop(srv);
  }
});
