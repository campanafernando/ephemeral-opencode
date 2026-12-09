// Evidence runner: 10+ representative graphq queries + latency/context-size
// comparison vs a git-grep baseline for 3 questions.
// Run: node tools/graph/canary/evidence.mjs   (writes canary/queries.txt)
import { spawnSync } from "node:child_process";
import fs from "node:fs";

const REPO = new URL("../../..", import.meta.url).pathname.replace(/\/$/, "");
const GRAPHQ = `${REPO}/tools/graph/graphq.mjs`;
const TC = "sym:ephemeral-opencode:backup-drive/notifications/telegram.py#TelegramConfig";
const PANEL_HEALTH = "route:ephemeral-opencode:panel/app.py#GET /health";

const queries = [
  ["search", "telegram", "config", "--limit", "5"],
  ["node", TC],
  ["callers", TC, "--limit", "10"],
  ["search", "panel", "health", "--limit", "5"],
  ["neighbors", PANEL_HEALTH, "--limit", "10"],
  ["search", "gateway", "--kind", "route", "--limit", "8"],
  ["search", "backup", "prune", "--limit", "5"],
  ["search", "prune", "--limit", "5"],
  ["path", TC, "sym:ephemeral-opencode:backup-drive/notifications/factory.py#telegram_configured"],
  ["read", TC, "--radius", "3"],
  ["search", "telegram", "--kind", "file", "--limit", "3"],
  ["tasks"],
  ["stale"],
];

const out = [];
for (const args of queries) {
  const r = spawnSync("node", [GRAPHQ, ...args], { encoding: "utf8", timeout: 30000 });
  out.push(`## node graphq.mjs ${args.join(" ")}  (exit ${r.status}, ${r.stdout.length} bytes)`);
  out.push(r.stdout.trim() || "(no stdout)");
  if (r.stderr.trim()) out.push(`stderr: ${r.stderr.trim()}`);
  out.push("");
}
fs.writeFileSync(new URL("queries.txt", import.meta.url), out.join("\n"));
console.log(out.join("\n"));

function timed(fn, reps = 3) {
  const times = [], sizes = [];
  for (let i = 0; i < reps; i++) {
    const t0 = performance.now();
    const bytes = fn();
    times.push(performance.now() - t0);
    sizes.push(bytes);
  }
  times.sort((a, b) => a - b);
  return { ms: Math.round(times[Math.floor(reps / 2)]), bytes: sizes[0] };
}
const graph = (...seqs) => () => {
  let n = 0;
  for (const a of seqs) n += spawnSync("node", [GRAPHQ, ...a], { encoding: "utf8", timeout: 30000 }).stdout.length;
  return n;
};
const grep = (pattern, pathspec) => () => {
  const a = ["grep", "-n", "-E", pattern];
  if (pathspec) a.push("--", pathspec);
  const r = spawnSync("git", ["-C", REPO, ...a], { encoding: "utf8", timeout: 30000, maxBuffer: 1 << 24 });
  return (r.stdout || "").length;
};

const rows = [
  ["Q1 telegram config (TelegramConfig)",
    graph(["search", "telegram", "config", "--limit", "5"], ["node", TC], ["read", TC, "--radius", "5"]),
    grep("TelegramConfig")],
  ["Q2 panel health route",
    graph(["search", "panel", "health", "--limit", "5"], ["node", PANEL_HEALTH], ["neighbors", PANEL_HEALTH, "--limit", "10"]),
    grep("def health|/health", "panel/")],
  ["Q3 gateway routes",
    graph(["search", "gateway", "--kind", "route", "--limit", "20"], ["neighbors", "mod:ephemeral-opencode:gateway", "--limit", "20"]),
    grep("@(app|router)\\.(get|post|put|delete|patch)", "backup-drive/gateway_api.py")],
];
console.log("\n## latency (median of 3) / context bytes");
for (const [name, g, e] of rows) {
  const tg = timed(g), te = timed(e);
  console.log(`| ${name} | graph ${tg.ms}ms ${tg.bytes}B | grep ${te.ms}ms ${te.bytes}B |`);
}
