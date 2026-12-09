// Index tests for graphq: build/rebuild, parity vs JSON fallback, corrupt/missing
// fallback, .env/outside denials, concurrent read/write. Run:
//   node --test tools/graph/graphq.index.test.mjs
import { test, before } from "node:test";
import assert from "node:assert/strict";
import { spawnSync, spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const GRAPHQ = new URL("./graphq.mjs", import.meta.url).pathname;
const TC = "sym:ephemeral-opencode:backup-drive/notifications/telegram.py#TelegramConfig";
const FACTORY_FN = "sym:ephemeral-opencode:backup-drive/notifications/factory.py#telegram_configured";
const HEALTH = "route:ephemeral-opencode:panel/app.py#GET /health";

let dir, db, jsonIdx, missing;
const q = (args, extra = {}) =>
  spawnSync("node", [GRAPHQ, ...args], { encoding: "utf8", timeout: 30000, env: { ...process.env, ...extra } });
const qIdx = (args) => q(args, { GRAPH_INDEX: db });
const qLegacy = (args) => q(args, { GRAPH_INDEX: missing });

before(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "graphq-index-test-"));
  db = path.join(dir, "graph.index.db");
  jsonIdx = path.join(dir, "graph.index.json");
  missing = path.join(dir, "does-not-exist.db");
  const r = q(["index", "--rebuild", "--out", db]);
  assert.equal(r.status, 0, r.stderr);
  assert.ok(fs.existsSync(db));
});

test("index build: sqlite file exists, plain index is a fresh no-op, --rebuild works", () => {
  const again = q(["index", "--out", db]);
  assert.equal(again.status, 0, again.stderr);
  assert.match(again.stdout, /"fresh":true/);
  const rebuilt = q(["index", "--rebuild", "--out", db]);
  assert.equal(rebuilt.status, 0, rebuilt.stderr);
  assert.match(rebuilt.stdout, /"rebuilt":true/);
  assert.ok(fs.statSync(db).size > 100000);
});

test("parity: search output identical sqlite vs JSON fallback", () => {
  for (const args of [
    ["search", "telegram", "config", "--limit", "5"],
    ["search", "panel", "--kind", "route", "--limit", "5"],
    ["search", "elegram", "--limit", "5"],
    ["search", "backup", "prune", "--limit", "5"],
    ["search", "telegram", "--limit", "5", "--json"],
  ]) {
    const a = qIdx(args), b = qLegacy(args);
    assert.equal(a.status, 0, a.stderr);
    assert.equal(a.stdout, b.stdout, args.join(" "));
  }
});

test("parity: node/neighbors/callers/path/read identical", () => {
  for (const args of [
    ["node", TC],
    ["neighbors", TC, "--limit", "10"],
    ["callers", TC, "--limit", "10", "--json"],
    ["neighbors", HEALTH, "--limit", "10"],
    ["path", TC, FACTORY_FN],
    ["read", TC, "--radius", "2"],
  ]) {
    const a = qIdx(args), b = qLegacy(args);
    assert.equal(a.status, 0, a.stderr);
    assert.equal(a.stdout, b.stdout, args.join(" "));
  }
});

test("compact JSON index: build + parity subset", () => {
  const r = q(["index", "--rebuild", "--out", jsonIdx]);
  assert.equal(r.status, 0, r.stderr);
  const a = q(["search", "telegram", "config", "--limit", "3"], { GRAPH_INDEX: jsonIdx });
  const b = qLegacy(["search", "telegram", "config", "--limit", "3"]);
  assert.equal(a.stdout, b.stdout);
  const c = q(["node", TC], { GRAPH_INDEX: jsonIdx });
  assert.equal(JSON.parse(c.stdout).label, "TelegramConfig");
});

test("missing index falls back to JSON graph", () => {
  const r = qLegacy(["search", "telegram", "config", "--limit", "2"]);
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /telegram-bot\/config\.py/);
});

test("corrupt index falls back to JSON graph", () => {
  const bad = path.join(dir, "corrupt.db");
  fs.writeFileSync(bad, "not a database at all");
  const r = q(["search", "telegram", "config", "--limit", "2"], { GRAPH_INDEX: bad });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /telegram-bot\/config\.py/);
  const badJson = path.join(dir, "corrupt.json");
  fs.writeFileSync(badJson, "{broken");
  const r2 = q(["node", TC], { GRAPH_INDEX: badJson });
  assert.equal(r2.status, 0, r2.stderr);
  assert.equal(JSON.parse(r2.stdout).label, "TelegramConfig");
});

test("stale index (source changed) falls back to JSON graph", () => {
  const srcDir = path.join(dir, "vault");
  fs.mkdirSync(srcDir);
  const srcCopy = path.join(srcDir, "graph.enriched.json");
  // Source candidates: GRAPH_PATH first, then <root>/docs/vault/...; use GRAPH_PATH.
  const realSrc = process.env.GRAPH_PATH || path.join(path.resolve(new URL(".", import.meta.url).pathname, "../../../.."), "docs/vault/graph.enriched.json");
  fs.copyFileSync(realSrc, srcCopy);
  const staleDb = path.join(dir, "stale.db");
  const env = { GRAPH_PATH: srcCopy, GRAPH_INDEX: "" };
  const build = q(["index", "--rebuild", "--out", staleDb], env);
  assert.equal(build.status, 0, build.stderr);
  const ok = q(["search", "telegram", "config", "--limit", "2"], { ...env, GRAPH_INDEX: staleDb });
  assert.equal(ok.status, 0, ok.stderr);
  assert.match(ok.stdout, /telegram-bot\/config\.py/);
  // Mutate the source copy: size/mtime no longer match the index meta.
  fs.appendFileSync(srcCopy, " ");
  const after = q(["search", "telegram", "config", "--limit", "2"], { ...env, GRAPH_INDEX: staleDb });
  assert.equal(after.status, 0, after.stderr);
  assert.match(after.stdout, /telegram-bot\/config\.py/);
});

test("denial: read .env refused, no leak (sqlite path)", () => {
  for (const ref of [".env:1", "personal/ephemeral-opencode/.env:1"]) {
    const r = qIdx(["read", ref, "--radius", "1"]);
    assert.equal(r.status, 3, ref);
    assert.match(r.stderr, /refusing to read secrets file/);
    assert.doesNotMatch(r.stdout, /[A-Za-z0-9_]+=[^\s]/);
  }
});

test("denial: read outside workspace refused (sqlite path)", () => {
  const r = qIdx(["read", "/etc/hostname:1", "--radius", "1"]);
  assert.equal(r.status, 3);
  assert.match(r.stderr, /refusing to read outside workspace/);
});

// Bounded pool: this host's shared cgroup pids budget fits only ~9 concurrent Node
// processes (7 tasks each); unbounded spawns fail with EAGAIN before graph code runs.
async function pool(jobs, cap = 4) {
  const out = new Array(jobs.length);
  let next = 0;
  async function worker() { while (next < jobs.length) { const i = next++; out[i] = await jobs[i](); } }
  await Promise.all(Array.from({ length: Math.min(cap, jobs.length) }, worker));
  return out;
}
function spawnRun(args, envExtra = {}) {
  return new Promise((resolve) => {
    const child = spawn("node", [GRAPHQ, ...args], { env: { ...process.env, ...envExtra } });
    let out = "", err = "", done = false;
    const finish = (status) => { if (!done) { done = true; resolve({ status, out, err }); } };
    child.stdout.on("data", (d) => { out += d; });
    child.stderr.on("data", (d) => { err += d; });
    child.on("error", (e) => { err += String(e.code || e); finish(-1); });
    child.on("close", (status) => finish(status));
  });
}

test("concurrent rebuilds + queries: readers never see a partial index", async () => {
  const jobs = [];
  for (let i = 0; i < 3; i++) jobs.push(() => spawnRun(["index", "--rebuild", "--out", db], { GRAPH_INDEX: db }));
  for (let i = 0; i < 12; i++) jobs.push(() => spawnRun(["search", "telegram", "config", "--limit", "2"], { GRAPH_INDEX: db }));
  for (let i = 0; i < 4; i++) jobs.push(() => spawnRun(["callers", TC, "--limit", "10"], { GRAPH_INDEX: db }));
  const results = await pool(jobs);
  for (const r of results) assert.equal(r.status, 0, r.err);
  for (const r of results.slice(3, 15)) assert.match(r.out, /telegram-bot\/config\.py/);
  // No temp residue left behind.
  assert.equal(fs.readdirSync(dir).filter((f) => f.includes(".tmp-")).length, 0);
});

test("kill a rebuild mid-write: old index stays valid, next rebuild reaps temp residue", async () => {
  const victim = path.join(dir, "kill.db");
  const build = q(["index", "--rebuild", "--out", victim]);
  assert.equal(build.status, 0, build.stderr);
  const legacy = qLegacy(["search", "telegram", "config", "--limit", "3"]).stdout;
  const child = spawn("node", [GRAPHQ, "index", "--rebuild", "--out", victim], { env: { ...process.env } });
  child.stdout.on("data", () => {}); child.stderr.on("data", () => {});
  const closed = new Promise((r) => { child.on("error", () => r(-1)); child.on("close", r); });
  await new Promise((r) => setTimeout(r, 25));
  try { if (child.pid) process.kill(child.pid, "SIGKILL"); } catch {}
  await closed;
  // Whether the kill landed before, during, or after the rename, queries are correct:
  // atomic rename means readers see either the old complete index or the new one.
  const after = q(["search", "telegram", "config", "--limit", "3"], { GRAPH_INDEX: victim });
  assert.equal(after.status, 0, after.stderr);
  assert.equal(after.stdout, legacy);
  const again = q(["index", "--rebuild", "--out", victim]);
  assert.equal(again.status, 0, again.stderr);
  assert.equal(fs.readdirSync(dir).filter((f) => f.startsWith("kill.db.tmp-")).length, 0);
});

test("read-only open refuses writes; journal=delete; no WAL sidecars on live index", () => {
  const code = `const {DatabaseSync}=require("node:sqlite");const db=new DatabaseSync(${JSON.stringify(db)},{readOnly:true});try{db.exec("INSERT INTO meta VALUES('x','y')");console.log("WRITE-ALLOWED")}catch{console.log("WRITE-DENIED")}console.log("journal="+db.prepare("PRAGMA journal_mode").get().journal_mode);`;
  const r = spawnSync("node", ["-e", code], { encoding: "utf8", timeout: 30000 });
  assert.equal(r.status, 0, r.error ? String(r.error) : r.stderr);
  assert.match(r.stdout || "", /WRITE-DENIED/);
  assert.match(r.stdout, /journal=delete/);
  const names = fs.readdirSync(dir);
  assert.equal(names.some((f) => f === "graph.index.db-wal" || f === "graph.index.db-shm" || f === "graph.index.db-journal"), false);
});

test("fallback during rebuild storm: queries against a constantly rebuilt index stay correct", async () => {
  const storm = path.join(dir, "storm.db");
  assert.equal(q(["index", "--rebuild", "--out", storm]).status, 0);
  const legacy = qLegacy(["search", "telegram", "config", "--limit", "3"]).stdout;
  const jobs = [];
  for (let i = 0; i < 2; i++) jobs.push(() => spawnRun(["index", "--rebuild", "--out", storm], { GRAPH_INDEX: storm }));
  for (let i = 0; i < 3; i++) jobs.push(() => spawnRun(["neighbors", TC, "--limit", "10"], { GRAPH_INDEX: storm }));
  for (let i = 0; i < 6; i++) jobs.push(() => spawnRun(["search", "telegram", "config", "--limit", "3"], { GRAPH_INDEX: storm }));
  const results = await pool(jobs);
  for (const r of results) assert.equal(r.status, 0, r.err);
  for (const r of results.slice(5)) assert.equal(r.out, legacy);
});
