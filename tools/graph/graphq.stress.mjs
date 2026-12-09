// Stress harness for the graphq index: concurrent mixed batches, rebuilds during
// queries, a SIGSTOP/SIGKILL mid-write rebuild, read-only/lock checks, peak RSS.
//   node tools/graph/graphq.stress.mjs [--index PATH] [--rebuilds N] [--json]
// Writes nothing except the index under test (default tools/graph/graph.index.db).
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

const SCRIPT_DIR = import.meta.dirname;
const GRAPHQ = path.join(SCRIPT_DIR, "graphq.mjs");
const argv = process.argv.slice(2);
const opt = (k, d) => { const i = argv.indexOf(k); return i === -1 ? d : argv[i + 1]; };
const INDEX = opt("--index", process.env.GRAPH_INDEX || path.join(SCRIPT_DIR, "graph.index.db"));
const REBUILDS = Number(opt("--rebuilds", "2"));
const TC = "sym:ephemeral-opencode:backup-drive/notifications/telegram.py#TelegramConfig";
const env = { ...process.env, GRAPH_INDEX: INDEX };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const live = new Set();
let peakRssKiB = 0, peakAt = 0;
const meter = setInterval(() => {
  let sum = 0;
  for (const pid of live) {
    try {
      const s = fs.readFileSync(`/proc/${pid}/status`, "utf8");
      sum += Number(s.match(/VmRSS:\s+(\d+)/)?.[1] || 0);
    } catch {}
  }
  if (sum > peakRssKiB) { peakRssKiB = sum; peakAt = Date.now(); }
}, 5);

function run(args, { track = false } = {}) {
  const t0 = performance.now();
  return new Promise((resolve) => {
    const child = spawn(process.execPath, [GRAPHQ, ...args], { env });
    if (track) live.add(child.pid);
    let out = "", err = "";
    child.stdout.on("data", (d) => { out += d; });
    child.stderr.on("data", (d) => { err += d; });
    child.on("error", (e) => {
      if (track) live.delete(child.pid);
      resolve({ args, status: -1, signal: null, out, err: String(e.code || e.message), ms: performance.now() - t0 });
    });
    child.on("close", (status, signal) => {
      if (track) live.delete(child.pid);
      resolve({ args, status, signal, out, err, ms: performance.now() - t0 });
    });
  });
}
const pct = (sorted, p) => sorted[Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1))];
function summarize(results) {
  const times = results.map((r) => r.ms).sort((a, b) => a - b);
  const byType = {};
  for (const r of results) {
    const k = r.args[0];
    (byType[k] ||= []).push(r.ms);
  }
  const errs = results.filter((r) => r.status !== 0);
  return {
    n: results.length, errors: errs.length,
    p50_ms: +pct(times, 50).toFixed(1), p95_ms: +pct(times, 95).toFixed(1),
    max_ms: +times[times.length - 1].toFixed(1),
    by_type_p95: Object.fromEntries(Object.entries(byType).map(([k, v]) => [k, +pct([...v].sort((a, b) => a - b), 95).toFixed(1)])),
  };
}
const CONC = Number(opt("--conc", "6")); // bounded: server cgroup pids.max is shared (see report)
async function pool(jobs) {
  const out = new Array(jobs.length);
  let next = 0;
  async function worker() {
    while (next < jobs.length) { const i = next++; out[i] = await jobs[i](); }
  }
  await Promise.all(Array.from({ length: Math.min(CONC, jobs.length) }, worker));
  return out;
}
function batch(nSearch = 20, nNeighbors = 20, nRead = 10) {
  const jobs = [];
  for (let i = 0; i < nSearch; i++) jobs.push(() => run(["search", "telegram", "config", "--limit", "3"], { track: true }));
  for (let i = 0; i < nNeighbors; i++) jobs.push(() => run(["neighbors", TC, "--limit", "10"], { track: true }));
  for (let i = 0; i < nRead; i++) jobs.push(() => run(["read", TC, "--radius", "3"], { track: true }));
  return jobs;
}

// Baselines for parity checks.
const baseSearch = await run(["search", "telegram", "config", "--limit", "5"]);
const baseNeigh = await run(["neighbors", TC, "--limit", "10"]);

// Cold-ish batch: first batch right after a rebuild, no warmup queries for this batch.
const coldRebuild = await run(["index", "--rebuild", "--out", INDEX]);
const tCold0 = performance.now();
const coldResults = await pool(batch());
const coldWall = performance.now() - tCold0;
const cold = { ...summarize(coldResults), wall_ms: +coldWall.toFixed(1), qps: +(50 / (coldWall / 1000)).toFixed(1) };

// Warm batch with rebuilds running concurrently.
peakRssKiB = 0;
const tWarm0 = performance.now();
const warmPromise = pool(batch());
const rebuildJobs = [];
for (let i = 0; i < REBUILDS; i++) rebuildJobs.push(run(["index", "--rebuild", "--out", INDEX], { track: true }));
const [warmResults, rebuildResults] = await Promise.all([warmPromise, Promise.all(rebuildJobs)]);
const warmWall = performance.now() - tWarm0;
const warm = { ...summarize(warmResults), wall_ms: +warmWall.toFixed(1), qps: +(50 / (warmWall / 1000)).toFixed(1) };
const peakRssWarmKiB = peakRssKiB;

// Post-rebuild parity.
const postSearch = await run(["search", "telegram", "config", "--limit", "5"]);
const postNeigh = await run(["neighbors", TC, "--limit", "10"]);
const parityAfterRebuild = postSearch.out === baseSearch.out && postNeigh.out === baseNeigh.out && postSearch.status === 0;

// Kill a rebuild mid-write: SIGSTOP shortly after spawn, confirm a temp file exists, SIGKILL.
let killTest = { attempted: false };
for (const delay of [55, 65, 50, 75, 45]) {
  const child = spawn(process.execPath, [GRAPHQ, "index", "--rebuild", "--out", INDEX], { env });
  await sleep(delay);
  let stopped = false;
  try { process.kill(child.pid, "SIGSTOP"); stopped = true; } catch {}
  if (!stopped) { await new Promise((r) => child.on("close", r)); continue; }
  const tmpFiles = fs.readdirSync(path.dirname(INDEX)).filter((f) => f.startsWith(`${path.basename(INDEX)}.tmp-`));
  killTest = { attempted: true, delay_ms: delay, tmp_present_at_stop: tmpFiles };
  if (!tmpFiles.length) { // stopped too early (still parsing): let it finish, retry later
    process.kill(child.pid, "SIGCONT");
    await new Promise((r) => child.on("close", r));
    continue;
  }
  process.kill(child.pid, "SIGKILL");
  await new Promise((r) => child.on("close", r));
  break;
}
const afterKillSearch = await run(["search", "telegram", "config", "--limit", "5"]);
killTest.old_index_valid_after_kill = afterKillSearch.status === 0 && afterKillSearch.out === baseSearch.out;
const residueAfterKill = fs.readdirSync(path.dirname(INDEX)).filter((f) => f.startsWith(`${path.basename(INDEX)}.tmp-`));
killTest.tmp_residue_after_kill = residueAfterKill;
// Next rebuild reaps dead-pid temp files.
const reaper = await run(["index", "--rebuild", "--out", INDEX]);
const afterReapSearch = await run(["search", "telegram", "config", "--limit", "5"]);
killTest.rebuild_after_kill_status = reaper.status;
killTest.tmp_residue_after_next_rebuild = fs.readdirSync(path.dirname(INDEX)).filter((f) => f.startsWith(`${path.basename(INDEX)}.tmp-`));
killTest.parity_after_recovery = afterReapSearch.out === baseSearch.out;

// Lock model: read-only open refuses writes; no WAL/journal sidecars on the live index.
const ro = await new Promise((resolve) => {
  const code = `const {DatabaseSync}=require("node:sqlite");const db=new DatabaseSync(${JSON.stringify(INDEX)},{readOnly:true});try{db.exec("INSERT INTO meta VALUES('x','y')");console.log("WRITE-ALLOWED")}catch(e){console.log("WRITE-DENIED")}console.log("journal="+db.prepare("PRAGMA journal_mode").get().journal_mode)`;
  const c = spawn(process.execPath, ["-e", code], { env });
  let out = "", err = "";
  c.stdout.on("data", (d) => { out += d; }); c.stderr.on("data", (d) => { err += d; });
  c.on("close", () => resolve({ out: out.trim(), err: err.trim() }));
});
const sidecars = fs.readdirSync(path.dirname(INDEX)).filter((f) => f.startsWith(path.basename(INDEX)) && !f.startsWith(`${path.basename(INDEX)}.tmp-`) && f !== path.basename(INDEX));

clearInterval(meter);
const report = {
  index: INDEX, concurrency_cap: CONC,
  pids_cgroup: (() => { try { return { max: fs.readFileSync("/sys/fs/cgroup/pids.max", "utf8").trim(), current: fs.readFileSync("/sys/fs/cgroup/pids.current", "utf8").trim() }; } catch { return null; } })(),
  nodes_edges_from_rebuild: coldRebuild.out.trim(),
  cold, warm, peak_rss_warm_mib: +(peakRssWarmKiB / 1024).toFixed(1),
  rebuilds_during_warm: rebuildResults.map((r) => ({ status: r.status, ms: +r.ms.toFixed(1) })),
  parity_after_rebuild: parityAfterRebuild,
  kill_mid_write: killTest,
  readonly_check: ro,
  live_index_sidecars: sidecars,
};
process.stdout.write(JSON.stringify(report, null, 1) + "\n");
const bad = cold.errors + warm.errors > 0 || !parityAfterRebuild || !killTest.old_index_valid_after_kill || !killTest.parity_after_recovery || ro.out.includes("WRITE-ALLOWED");
process.exitCode = bad ? 1 : 0;
