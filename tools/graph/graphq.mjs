#!/usr/bin/env node
// graphq — query the operator enriched graph without grep.
//
// Loads docs/vault/graph.enriched.json (falls back to graph.json), then:
//   search <term...> [--kind K] [--limit N]
//   node <id>
//   neighbors <id> [--dir in|out|both] [--kind K] [--limit N]
//   path <from> <to> [--depth N]
//   read <id|path:line> [--radius N]
//   tasks
//   task <name> [--yes]
//
// Graph commands print compact TSV with a leading `#` header; `node` prints
// one JSON line. `task` runs a whitelisted argv array with a fixed cwd and
// timeout, without a shell. No dependencies.

import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
let DatabaseSync = null;
let sqliteTried = false;
function loadSqlite() {
  if (sqliteTried) return DatabaseSync;
  sqliteTried = true;
  const orig = process.emitWarning;
  process.emitWarning = () => {};
  try {
    ({ DatabaseSync } = require("node:sqlite"));
  } catch {
    DatabaseSync = null;
  } finally {
    process.emitWarning = orig;
  }
  return DatabaseSync;
}

const SCRIPT_DIR = import.meta.dirname;
const ROOT = process.env.operator_ROOT || path.resolve(SCRIPT_DIR, "../../../..");
const REPO = process.env.operator_REPO || path.resolve(SCRIPT_DIR, "../..");

for (const stream of [process.stdout, process.stderr]) {
  stream.on("error", (err) => {
    if (err.code === "EPIPE") process.exit(0);
    throw err;
  });
}
const GRAPH_CANDIDATES = [
  process.env.GRAPH_PATH,
  path.join(ROOT, "docs/vault/graph.enriched.json"),
  path.join(ROOT, "docs/vault/graph.json"),
].filter(Boolean);
const TASKS_CANDIDATES = [
  process.env.GRAPH_TASKS,
  path.join(SCRIPT_DIR, "tasks.json"),
  path.join(SCRIPT_DIR, "tasks.example.json"),
].filter(Boolean);

const INDEX_SCHEMA = 1;
const KIND_ORDER = { file: 0, module: 1, symbol: 2, route: 3, env: 4, commit: 5, note: 6, repo: 7, workspace: 8 };
const EXIT = { usage: 2, notfound: 1, approval: 3, admin: 4 };

let graph = null;

function fail(msg, code = EXIT.usage) {
  process.stderr.write(`graphq: ${msg}\n`);
  process.exit(code);
}

function loadGraph() {
  if (graph) return graph;
  const file = GRAPH_CANDIDATES.find((p) => fs.existsSync(p));
  if (!file) fail(`no graph found (looked for ${GRAPH_CANDIDATES.join(", ")})`, EXIT.notfound);
  const raw = JSON.parse(fs.readFileSync(file, "utf8"));
  const byId = new Map();
  const out = new Map();
  const inc = new Map();
  for (const n of raw.nodes || []) byId.set(n.id, n);
  for (const e of raw.edges || []) {
    if (!byId.has(e.s) || !byId.has(e.t)) continue;
    if (!out.has(e.s)) out.set(e.s, []);
    if (!inc.has(e.t)) inc.set(e.t, []);
    out.get(e.s).push({ kind: e.kind, other: e.t, dir: "out", line: e.line });
    inc.get(e.t).push({ kind: e.kind, other: e.s, dir: "in", line: e.line });
  }
  const hay = new Map();
  for (const n of byId.values()) {
    hay.set(n.id, `${n.label || ""} ${n.id} ${n.path || ""}`.toLowerCase());
  }
  graph = { file, raw, byId, out, inc, hay };
  return graph;
}

// --------------------------------------------------------------------------- //
// Compact index (SQLite preferred, compact JSON fallback). Read-only open;
// missing/corrupt/stale index falls back to the legacy JSON load above.
function sourceGraphFile() {
  return GRAPH_CANDIDATES.find((p) => fs.existsSync(p)) || null;
}
function indexCandidates(src) {
  const out = [];
  const add = (p) => { if (p && !out.includes(p)) out.push(p); };
  add(process.env.GRAPH_INDEX);
  add(path.join(SCRIPT_DIR, "graph.index.db"));
  if (src) add(path.join(path.dirname(src), "graph.index.db"));
  add(path.join(SCRIPT_DIR, "graph.index.json"));
  if (src) add(path.join(path.dirname(src), "graph.index.json"));
  return out;
}
function defaultIndexPath(src) {
  if (process.env.GRAPH_INDEX) return process.env.GRAPH_INDEX;
  return path.join(SCRIPT_DIR, "graph.index.db");
}
function metaFresh(meta, src) {
  if (!src || !meta) return false;
  try {
    const st = fs.statSync(src);
    return Number(meta.source_size) === st.size && Number(meta.source_mtime_ms) === Math.round(st.mtimeMs);
  } catch { return false; }
}
let storeCache;
function openStore() {
  if (storeCache !== undefined) return storeCache;
  storeCache = null;
  const src = sourceGraphFile();
  if (!src) return null;
  for (const cand of indexCandidates(src)) {
    if (!fs.existsSync(cand)) continue;
    try {
      const s = cand.endsWith(".json") ? openJsonStore(cand, src) : openSqliteStore(cand, src);
      if (s) { storeCache = s; return s; }
    } catch { /* corrupt -> try next / fall back to JSON graph */ }
  }
  return null;
}
function openSqliteStore(cand, src) {
  const DB = loadSqlite();
  if (!DB) return null;
  let db = null;
  try {
    db = new DB(cand, { readOnly: true });
    const meta = {};
    for (const r of db.prepare("SELECT k, v FROM meta").all()) meta[r.k] = r.v;
    if (Number(meta.schema) !== INDEX_SCHEMA || !metaFresh(meta, src)) { db.close(); return null; }
    return { kind: "sqlite", db, file: cand, meta, fts: meta.fts === "1" };
  } catch { try { db?.close(); } catch {} return null; }
}
function openJsonStore(cand, src) {
  const data = JSON.parse(fs.readFileSync(cand, "utf8"));
  if (data.format !== "graphq-index-json" || data.schema !== INDEX_SCHEMA || !metaFresh(data.meta, src)) return null;
  const byId = new Map(data.nodes.map((n) => [n.id, n]));
  const byPath = new Map(); const byLabel = new Map();
  const hay = new Map();
  for (const n of data.nodes) {
    hay.set(n.id, `${n.label || ""} ${n.id} ${n.path || ""}`.toLowerCase());
    if (n.path) { const a = byPath.get(n.path) || []; a.push(n); byPath.set(n.path, a); }
    const lk = (n.label || "").toLowerCase();
    const arr = byLabel.get(lk) || []; arr.push(n); byLabel.set(lk, arr);
  }
  return { kind: "json", file: cand, meta: data.meta, nodes: data.nodes, byId, byPath, byLabel, hay, out: data.out, inc: data.inc };
}
function prep(store, sql) {
  store.stmts ||= new Map();
  let s = store.stmts.get(sql);
  if (!s) { s = store.db.prepare(sql); store.stmts.set(sql, s); }
  return s;
}
function storeNodeById(store, id) {
  if (store.kind === "sqlite") {
    const r = prep(store, "SELECT raw FROM nodes WHERE id = ?").get(id);
    return r ? JSON.parse(r.raw) : null;
  }
  return store.byId.get(id) || null;
}
function resolveRefIdx(store, ref) {
  const direct = storeNodeById(store, ref);
  if (direct) return direct;
  let byPath = [];
  if (store.kind === "sqlite") {
    byPath = prep(store, "SELECT raw FROM nodes WHERE path = ? ORDER BY rowid").all(ref).map((r) => JSON.parse(r.raw));
  } else byPath = store.byPath.get(ref) || [];
  if (byPath.length === 1) return byPath[0];
  const needle = ref.toLowerCase();
  let matches = [];
  if (store.kind === "sqlite") {
    matches = prep(store, "SELECT raw FROM nodes WHERE label_lower = ? OR id_lower = ? ORDER BY rowid").all(needle, needle).map((r) => JSON.parse(r.raw));
  } else {
    const a = store.byLabel.get(needle) || [];
    const seen = new Set(a.map((n) => n.id));
    matches = [...a];
    for (const n of store.nodes) if (!seen.has(n.id) && n.id.toLowerCase() === needle) matches.push(n);
    // Preserve source order (byLabel rows are per-label; source order == nodes order filter).
    const order = new Map(store.nodes.map((n, i) => [n.id, i]));
    matches.sort((x, y) => order.get(x.id) - order.get(y.id));
    if (matches.length > 1) matches = matches.filter((n) => (n.label || "").toLowerCase() === needle || n.id.toLowerCase() === needle);
  }
  if (matches.length === 1) return matches[0];
  if (matches.length > 1) fail(`ambiguous ref "${ref}": ${matches.slice(0, 5).map((n) => n.id).join(", ")}`, EXIT.notfound);
  let partial = [];
  if (store.kind === "sqlite") {
    const pat = `%${needle.replace(/[%_\\]/g, "\\$&")}%`;
    partial = prep(store, "SELECT raw FROM nodes WHERE label_lower LIKE ? ESCAPE '\\' ORDER BY rowid").all(pat).map((r) => JSON.parse(r.raw));
  } else partial = store.nodes.filter((n) => (n.label || "").toLowerCase().includes(needle));
  if (partial.length === 1) return partial[0];
  fail(`not found: ${ref}`, EXIT.notfound);
}
function resolveAny(ref) {
  const s = openStore();
  return s ? resolveRefIdx(s, ref) : resolveRef(ref);
}
function hayOf(n) { return `${n.label || ""} ${n.id} ${n.path || ""}`.toLowerCase(); }
function rankOf(n, q) {
  const label = (n.label || "").toLowerCase();
  if (label === q) return 0;
  if (label.startsWith(q)) return 1;
  if (label.includes(q)) return 2;
  if ((n.id || "").toLowerCase().includes(q)) return 3;
  return 4;
}
function sortScored(scored) {
  scored.sort((a, b) => a.rank - b.rank || (KIND_ORDER[a.n.kind] ?? 9) - (KIND_ORDER[b.n.kind] ?? 9) || (a.n.label || "").length - (b.n.label || "").length || a.n.id.localeCompare(b.n.id));
  return scored;
}
function storeSearch(store, terms, kindOpt, q) {
  const lows = terms.map((t) => t.toLowerCase());
  const accept = (n, hay) => {
    if (kindOpt && n.kind !== kindOpt) return null;
    if (!lows.every((t) => hay.includes(t))) return null;
    return { n, rank: rankOf(n, q) };
  };
  let scored = [];
  if (store.kind === "sqlite") {
    const toks = [...new Set(lows.flatMap((t) => t.split(/[^a-z0-9]+/).filter(Boolean)))];
    let rows = [];
    if (store.fts && toks.length) {
      try {
        const m = toks.map((t) => `"${t}"*`).join(" AND ");
        rows = prep(store, "SELECT n.raw, n.hay FROM nodes_fts f JOIN nodes n ON n.rowid = f.rowid WHERE nodes_fts MATCH ?").all(m);
      } catch { rows = []; }
    }
    scored = rows.map((r) => accept(JSON.parse(r.raw), r.hay)).filter(Boolean);
    if (!scored.length) {
      const conds = []; const params = [];
      if (kindOpt) { conds.push("kind = ?"); params.push(kindOpt); }
      // One disjunctive LIKE per term across the haystack columns, ANDed.
      for (const t of lows) {
        const pat = `%${t.replace(/[%_\\]/g, "\\$&")}%`;
        conds.push(`(label_lower LIKE ? ESCAPE '\\' OR id_lower LIKE ? ESCAPE '\\' OR path_lower LIKE ? ESCAPE '\\')`);
        params.push(pat, pat, pat);
      }
      const sql = `SELECT raw, hay FROM nodes${conds.length ? " WHERE " + conds.join(" AND ") : ""} ORDER BY rowid`;
      scored = prep(store, sql).all(...params).map((r) => accept(JSON.parse(r.raw), r.hay)).filter(Boolean);
    }
  } else {
    for (const n of store.nodes) { const s = accept(n, store.hay.get(n.id) || ""); if (s) scored.push(s); }
  }
  return sortScored(scored);
}
function storeAdjacency(store, id) {
  // Returns [...out, ...inc] in source-edge order, other endpoints resolved.
  if (store.kind === "sqlite") {
    const out = prep(store, "SELECT e.kind, e.t AS other, e.line, n.raw FROM edges e JOIN nodes n ON n.id = e.t WHERE e.s = ? ORDER BY e.rowid").all(id);
    const inc = prep(store, "SELECT e.kind, e.s AS other, e.line, n.raw FROM edges e JOIN nodes n ON n.id = e.s WHERE e.t = ? ORDER BY e.rowid").all(id);
    const conv = (rows, dir) => rows.map((r) => ({ kind: r.kind, other: r.other, dir, line: r.line ?? undefined, node: JSON.parse(r.raw) }));
    return { out: conv(out, "out"), inc: conv(inc, "in") };
  }
  const conv = (list, dir) => (list || []).map(([kind, other, line]) => ({ kind, other, dir, line, node: store.byId.get(other) }));
  return { out: conv(store.out[id], "out"), inc: conv(store.inc[id], "in") };
}
function atomicRename(tmp, dest) { fs.renameSync(tmp, dest); }
function buildIndex(argv) {
  const opts = parseFlags(argv, new Set(["out", "format", "rebuild"]));
  const src = sourceGraphFile();
  if (!src) fail(`no graph found (looked for ${GRAPH_CANDIDATES.join(", ")})`, EXIT.notfound);
  const st = fs.statSync(src);
  const metaBase = { source_path: src, source_size: st.size, source_mtime_ms: Math.round(st.mtimeMs), generated: new Date().toISOString() };
  const dest = opts.out ? (path.isAbsolute(opts.out) ? opts.out : path.join(process.cwd(), opts.out)) : defaultIndexPath(src);
  const format = opts.format || (dest.endsWith(".json") ? "json" : "sqlite");
  if (!opts.rebuild && fs.existsSync(dest)) {
    // No-op when fresh; rebuild when stale/corrupt.
    const probe = format === "json" ? (() => { try { storeCache = undefined; const s = openJsonStore(dest, src); return s; } catch { return null; } })() : (() => { const DB = loadSqlite(); if (!DB) return null; let db; try { db = new DB(dest, { readOnly: true }); const m = {}; for (const r of db.prepare("SELECT k,v FROM meta").all()) m[r.k] = r.v; const ok = Number(m.schema) === INDEX_SCHEMA && metaFresh(m, src); db.close(); return ok ? true : null; } catch { try { db?.close(); } catch {} return null; } })();
    if (probe) { process.stdout.write(JSON.stringify({ index: dest, format, fresh: true }) + "\n"); return; }
  }
  const raw = JSON.parse(fs.readFileSync(src, "utf8"));
  const nodes = raw.nodes || []; const edges = raw.edges || [];
  fs.mkdirSync(path.dirname(dest), { recursive: true });
  // Reap temp files from killed rebuilds (dead pid in the name only; live builders keep theirs).
  try {
    const base = `${path.basename(dest)}.tmp-`;
    for (const f of fs.readdirSync(path.dirname(dest))) {
      if (!f.startsWith(base)) continue;
      const pid = Number(f.slice(base.length).split("-")[0]);
      if (!Number.isInteger(pid) || pid === process.pid) continue;
      let alive = true;
      try { process.kill(pid, 0); } catch (e) { alive = e.code === "EPERM"; }
      if (!alive) try { fs.rmSync(path.join(path.dirname(dest), f), { force: true }); } catch {}
    }
  } catch {}
  const tmp = `${dest}.tmp-${process.pid}-${Date.now()}`;
  try {
    if (format === "json") {
      const ids = new Set(nodes.map((n) => n.id));
      const out = {}; const inc = {};
      for (const e of edges) {
        if (!ids.has(e.s) || !ids.has(e.t)) continue;
        (out[e.s] ||= []).push([e.kind, e.t, e.line ?? null]);
        (inc[e.t] ||= []).push([e.kind, e.s, e.line ?? null]);
      }
      const payload = { format: "graphq-index-json", schema: INDEX_SCHEMA, meta: { ...metaBase, nodes: nodes.length, edges: edges.length }, nodes, edges, out, inc };
      fs.writeFileSync(tmp, JSON.stringify(payload));
      atomicRename(tmp, dest);
    } else if (format === "sqlite") {
      const DB = loadSqlite();
      if (!DB) fail("node:sqlite unavailable; use --format json", EXIT.notfound);
      let db = new DB(tmp);
      let fts = 0;
      try {
        db.exec("PRAGMA journal_mode = DELETE; PRAGMA synchronous = OFF;");
        db.exec("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT); CREATE TABLE nodes (id TEXT PRIMARY KEY, kind TEXT, label TEXT, path TEXT, label_lower TEXT, id_lower TEXT, path_lower TEXT, hay TEXT, raw TEXT); CREATE INDEX nodes_path ON nodes(path); CREATE INDEX nodes_label_lower ON nodes(label_lower); CREATE INDEX nodes_id_lower ON nodes(id_lower); CREATE INDEX nodes_kind ON nodes(kind); CREATE TABLE edges (s TEXT, t TEXT, kind TEXT, line INTEGER); CREATE INDEX edges_s ON edges(s); CREATE INDEX edges_t ON edges(t); CREATE INDEX edges_s_kind ON edges(s, kind); CREATE INDEX edges_t_kind ON edges(t, kind);");
        try { db.exec("CREATE VIRTUAL TABLE nodes_fts USING fts5(id, label, path)"); fts = 1; } catch { fts = 0; }
        const insN = db.prepare("INSERT INTO nodes (rowid, id, kind, label, path, label_lower, id_lower, path_lower, hay, raw) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)");
        const insF = fts ? db.prepare("INSERT INTO nodes_fts (rowid, id, label, path) VALUES (?, ?, ?, ?)") : null;
        const insE = db.prepare("INSERT INTO edges (s, t, kind, line) VALUES (?, ?, ?, ?)");
        const ids = new Set(nodes.map((n) => n.id));
        db.exec("BEGIN");
        nodes.forEach((n, i) => {
          const rowid = i + 1;
          insN.run(rowid, n.id, n.kind || null, n.label || "", n.path || null, (n.label || "").toLowerCase(), n.id.toLowerCase(), (n.path || "").toLowerCase(), hayOf(n), JSON.stringify(n));
          if (insF) insF.run(rowid, n.id, n.label || "", n.path || "");
        });
        for (const e of edges) { if (!ids.has(e.s) || !ids.has(e.t)) continue; insE.run(e.s, e.t, e.kind, e.line ?? null); }
        db.exec("COMMIT");
        const insM = db.prepare("INSERT INTO meta (k, v) VALUES (?, ?)");
        const meta = { ...metaBase, schema: String(INDEX_SCHEMA), nodes: String(nodes.length), edges: String(edges.length), fts: String(fts) };
        db.exec("BEGIN");
        for (const [k, v] of Object.entries(meta)) insM.run(k, String(v));
        db.exec("COMMIT");
      } finally { db.close(); }
      atomicRename(tmp, dest);
    } else fail(`unknown --format "${format}" (sqlite|json)`);
  } catch (err) {
    for (const suffix of ["", "-wal", "-shm", "-journal"]) try { fs.rmSync(tmp + suffix, { force: true }); } catch {}
    throw err;
  }
  process.stdout.write(JSON.stringify({ index: dest, format, nodes: nodes.length, edges: edges.length, rebuilt: true }) + "\n");
}

function where(node) {
  if (!node) return "-";
  if (!node.path) return "-";
  return node.line ? `${node.path}:${node.line}` : node.path;
}

function resolveRef(ref) {
  const g = loadGraph();
  if (g.byId.has(ref)) return g.byId.get(ref);
  const byPath = g.raw.nodes.filter((n) => n.path === ref);
  if (byPath.length === 1) return byPath[0];
  const needle = ref.toLowerCase();
  const matches = g.raw.nodes.filter(
    (n) => (n.label || "").toLowerCase() === needle || n.id.toLowerCase() === needle
  );
  if (matches.length === 1) return matches[0];
  if (matches.length > 1) {
    fail(`ambiguous ref "${ref}": ${matches.slice(0, 5).map((n) => n.id).join(", ")}`, EXIT.notfound);
  }
  const partial = g.raw.nodes.filter((n) => (n.label || "").toLowerCase().includes(needle));
  if (partial.length === 1) return partial[0];
  fail(`not found: ${ref}`, EXIT.notfound);
}

function parseFlags(argv, known) {
  const opts = { _: [] };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (!a.startsWith("--")) {
      opts._.push(a);
      continue;
    }
    const eq = a.indexOf("=");
    const key = eq === -1 ? a.slice(2) : a.slice(2, eq);
    const inline = eq === -1 ? undefined : a.slice(eq + 1);
    if (!known.has(key)) fail(`unknown flag --${key}`);
    if (key === "json" || key === "yes" || key === "verbose" || key === "rebuild") {
      opts[key] = true;
    } else if (inline !== undefined) {
      opts[key] = inline;
    } else {
      const v = argv[++i];
      if (v === undefined) fail(`--${key} needs a value`);
      opts[key] = v;
    }
  }
  return opts;
}

function intOr(v, def) {
  const n = parseInt(v ?? "", 10);
  return Number.isNaN(n) ? def : n;
}

function tsv(row) {
  process.stdout.write(row.join("\t") + "\n");
}

// --------------------------------------------------------------------------- //
function cmdSearch(argv) {
  const opts = parseFlags(argv, new Set(["kind", "limit", "json"]));
  const terms = opts._;
  if (!terms.length) fail("usage: graphq search <term...> [--kind K] [--limit N]");
  const q = terms.join(" ").toLowerCase();
  const limit = Math.max(1, intOr(opts.limit, 20));
  const store = openStore();
  let scored;
  if (store) {
    scored = storeSearch(store, terms, opts.kind, q);
  } else {
    const g = loadGraph();
    scored = [];
    for (const n of g.byId.values()) {
      if (opts.kind && n.kind !== opts.kind) continue;
      const hay = g.hay.get(n.id) || "";
      if (!terms.every((t) => hay.includes(t.toLowerCase()))) continue;
      scored.push({ n, rank: rankOf(n, q) });
    }
    sortScored(scored);
  }
  const rows = scored.slice(0, limit);
  if (opts.json) {
    process.stdout.write(JSON.stringify(rows.map(({ n }) => n)) + "\n");
    return;
  }
  tsv(["#id", "kind", "label", "where"]);
  for (const { n } of rows) tsv([n.id, n.kind, n.label || "", where(n)]);
}

function cmdNode(argv) {
  const opts = parseFlags(argv, new Set(["json"]));
  if (opts._.length !== 1) fail("usage: graphq node <id>");
  const store = openStore();
  const n = store ? resolveRefIdx(store, opts._[0]) : resolveRef(opts._[0]);
  let out, inc;
  if (store?.kind === "sqlite") {
    out = Number(prep(store, "SELECT COUNT(*) AS c FROM edges WHERE s = ?").get(n.id).c);
    inc = Number(prep(store, "SELECT COUNT(*) AS c FROM edges WHERE t = ?").get(n.id).c);
  } else if (store) {
    out = (store.out[n.id] || []).length;
    inc = (store.inc[n.id] || []).length;
  } else {
    const g = loadGraph();
    out = (g.out.get(n.id) || []).length;
    inc = (g.inc.get(n.id) || []).length;
  }
  process.stdout.write(JSON.stringify({ ...n, degree: { in: inc, out } }) + "\n");
}

function cmdNeighbors(argv) {
  const opts = parseFlags(argv, new Set(["dir", "kind", "limit", "json"]));
  if (opts._.length !== 1) fail("usage: graphq neighbors <id> [--dir in|out|both] [--kind K]");
  const dir = opts.dir || "both";
  if (!["in", "out", "both"].includes(dir)) fail("--dir must be in|out|both");
  const limit = Math.max(1, intOr(opts.limit, 100));
  const store = openStore();
  const n = store ? resolveRefIdx(store, opts._[0]) : resolveRef(opts._[0]);
  const rows = [];
  if (store) {
    const adj = storeAdjacency(store, n.id);
    const pushStore = (list, d) => {
      for (const x of list) {
        if (opts.kind && x.kind !== opts.kind) continue;
        rows.push({ dir: d, kind: x.kind, other: x.node, line: x.line });
      }
    };
    if (dir === "out" || dir === "both") pushStore(adj.out, "out");
    if (dir === "in" || dir === "both") pushStore(adj.inc, "in");
    // storeAdjacency filters edges to known endpoints (JOIN / byId maps), as legacy loadGraph does.
  } else {
    const g = loadGraph();
    const push = (list, d) => {
      for (const x of list || []) {
        if (opts.kind && x.kind !== opts.kind) continue;
        const other = g.byId.get(x.other);
        rows.push({ dir: d, kind: x.kind, other, line: x.line });
      }
    };
    if (dir === "out" || dir === "both") push(g.out.get(n.id), "out");
    if (dir === "in" || dir === "both") push(g.inc.get(n.id), "in");
  }
  rows.sort(
    (a, b) =>
      a.dir.localeCompare(b.dir) ||
      a.kind.localeCompare(b.kind) ||
      (a.other?.label || "").localeCompare(b.other?.label || "") ||
      (a.other?.id || "").localeCompare(b.other?.id || "")
  );
  const top = rows.slice(0, limit);
  if (opts.json) {
    process.stdout.write(
      JSON.stringify(top.map((r) => ({ dir: r.dir, kind: r.kind, node: r.other, line: r.line }))) + "\n"
    );
    return;
  }
  tsv(["#dir", "edge", "id", "label", "where"]);
  for (const r of top) tsv([r.dir, r.kind, r.other.id, r.other.label || "", where(r.other)]);
}

function cmdPath(argv) {
  const opts = parseFlags(argv, new Set(["depth", "limit", "json"]));
  if (opts._.length !== 2) fail("usage: graphq path <from> <to> [--depth N]");
  const store = openStore();
  const from = store ? resolveRefIdx(store, opts._[0]) : resolveRef(opts._[0]);
  const to = store ? resolveRefIdx(store, opts._[1]) : resolveRef(opts._[1]);
  const maxDepth = Math.max(1, intOr(opts.depth, 7));
  const g = store ? null : loadGraph();
  const adjOf = (id) => {
    if (store) {
      const a = storeAdjacency(store, id);
      return [...a.out, ...a.inc].map((x) => ({ kind: x.kind, other: x.other, dir: x.dir }));
    }
    return [...(g.out.get(id) || []), ...(g.inc.get(id) || [])];
  };
  const semantic = new Set(["calls", "imports", "handles", "uses_env", "tests"]);
  const search = (allowed) => {
    const prev = new Map([[from.id, null]]);
    let frontier = [from.id];
    let found = false;
    for (let depth = 0; depth < maxDepth && frontier.length && !found; depth++) {
      const next = [];
      for (const id of frontier) {
        const links = adjOf(id);
        for (const l of links) {
          if (allowed && !allowed.has(l.kind)) continue;
          if (prev.has(l.other)) continue;
          prev.set(l.other, { id, kind: l.kind, dir: l.dir });
          if (l.other === to.id) {
            found = true;
            break;
          }
          next.push(l.other);
        }
        if (found) break;
      }
      frontier = next;
    }
    return prev;
  };
  let prev = search(semantic);
  let mode = "semantic";
  if (!prev.has(to.id)) {
    prev = search(null);
    mode = "structural";
  }
  if (!prev.has(to.id)) fail(`no path within ${maxDepth} hops`, EXIT.notfound);
  const steps = [];
  let cur = to.id;
  while (cur !== from.id) {
    const p = prev.get(cur);
    steps.push({ from: p.id, to: cur, kind: p.kind, dir: p.dir });
    cur = p.id;
  }
  steps.reverse();
  if (opts.json) {
    process.stdout.write(JSON.stringify({ from: from.id, to: to.id, mode, steps }) + "\n");
    return;
  }
  tsv([`#mode ${mode}`]);
  tsv(["#dir", "edge", "from", "to"]);
  for (const s of steps) tsv([s.dir, s.kind, s.from, s.to]);
}

function resolveFsPath(p) {
  if (path.isAbsolute(p)) return p;
  for (const base of [ROOT, REPO, process.cwd()]) {
    const cand = path.join(base, p);
    if (fs.existsSync(cand)) return cand;
  }
  return path.join(ROOT, p);
}

function cmdRead(argv) {
  const opts = parseFlags(argv, new Set(["radius", "limit"]));
  if (opts._.length !== 1) fail("usage: graphq read <id|path:line> [--radius N]");
  const ref = opts._[0];
  let file = null;
  let line = 1;
  let node = null;
  const m = ref.match(/^(.*):(\d+)$/);
  if (m) {
    file = m[1];
    line = parseInt(m[2], 10);
  } else {
    node = resolveAny(ref);
    if (!node.path) fail(`node has no path: ${node.id}`, EXIT.notfound);
    file = node.path;
    line = node.line || 1;
  }
  if (file.split(/[\\/]/).some((seg) => /^\.env($|\.)/.test(seg))) {
    fail(`refusing to read secrets file: ${file}`, 3);
  }
  const full = resolveFsPath(file);
  const realRoot = fs.existsSync(ROOT) ? fs.realpathSync(ROOT) : ROOT;
  const realFull = fs.existsSync(full) ? fs.realpathSync(full) : path.resolve(full);
  if (realFull !== realRoot && !realFull.startsWith(realRoot + path.sep)) {
    fail(`refusing to read outside workspace: ${file}`, 3);
  }
  if (!fs.existsSync(full)) fail(`file not found: ${file}`, EXIT.notfound);
  const text = fs.readFileSync(full, "utf8").split(/\r?\n/);
  const radius = Math.min(60, Math.max(0, intOr(opts.radius, 12)));
  const start = Math.max(1, line - radius);
  const end = Math.min(text.length, line + radius);
  tsv([`# ${file}:${start}-${end}`]);
  for (let i = start; i <= end; i++) {
    process.stdout.write(`${String(i).padStart(6, " ")}  ${text[i - 1]}\n`);
  }
}

function loadTasks() {
  const file = TASKS_CANDIDATES.find((p) => fs.existsSync(p));
  if (!file) fail(`no tasks file (looked for ${TASKS_CANDIDATES.join(", ")})`, EXIT.notfound);
  const raw = JSON.parse(fs.readFileSync(file, "utf8"));
  const list = Array.isArray(raw) ? raw : Array.isArray(raw.tasks) ? raw.tasks : null;
  const tasks = {};
  if (list) {
    for (const t of list) tasks[t.name] = t;
  } else if (raw.tasks && typeof raw.tasks === "object") {
    Object.assign(tasks, raw.tasks);
  } else {
    Object.assign(tasks, raw);
  }
  return {
    file,
    tasks,
    schemaMode: list !== null,
    executables: new Set(Array.isArray(raw.executables) ? raw.executables : []),
  };
}

function cmdTasks(argv) {
  const opts = parseFlags(argv, new Set(["json"]));
  const { file, tasks } = loadTasks();
  if (opts.json) {
    process.stdout.write(JSON.stringify({ file, tasks }) + "\n");
    return;
  }
  tsv(["#name", "approval", "admin", "readonly", "timeout_ms", "cwd", "description"]);
  for (const [name, t] of Object.entries(tasks)) {
    tsv([
      name,
      t.approval && t.approval !== "none" ? "yes" : "-",
      t.admin ? "yes" : "-",
      t.readonly === true ? "yes" : t.readonly === false ? "no" : "-",
      String(t.timeout ?? 120000),
      t.cwd || ".",
      t.description || "",
    ]);
  }
}

function cmdTask(argv) {
  const opts = parseFlags(argv, new Set(["yes"]));
  if (opts._.length !== 1) fail("usage: graphq task <name> [--yes]");
  const name = opts._[0];
  if (!/^[a-z][a-z0-9-]{1,31}$/.test(name)) fail(`invalid task name "${name}"`);
  const { tasks, schemaMode, executables } = loadTasks();
  const t = tasks[name];
  if (!t) fail(`unknown task "${name}" (see: graphq tasks)`, EXIT.notfound);
  if (!Array.isArray(t.argv) || !t.argv.length || !t.argv.every((x) => typeof x === "string")) {
    fail(`task "${name}" has invalid argv`, EXIT.usage);
  }
  const expand = (s) => s.replace(/\$\{([A-Z_][A-Z0-9_]*)\}/g, (_, k) => process.env[k] ?? "");
  const [exe, ...args] = t.argv.map(expand);
  if (!path.isAbsolute(exe)) fail(`task "${name}" argv[0] must be an absolute path`, EXIT.usage);
  if (schemaMode && !executables.has(exe)) {
    fail(`task "${name}" argv[0] is not in the executables allowlist`, EXIT.usage);
  }
  if (t.approval && t.approval !== "none" && !opts.yes) {
    process.stderr.write(`graphq: task "${name}" needs human approval; re-run with --yes\n`);
    process.exit(EXIT.approval);
  }
  if (t.admin && process.env.GRAPHQ_ADMIN !== "1" && process.env.operator_ADMIN !== "1") {
    process.stderr.write(`graphq: task "${name}" is admin-only; set GRAPHQ_ADMIN=1\n`);
    process.exit(EXIT.admin);
  }
  const rel = t.cwd || ".";
  if (rel.includes("..") || (schemaMode && path.isAbsolute(rel))) {
    fail(`task "${name}" has unsafe cwd`, EXIT.usage);
  }
  const cwd = path.isAbsolute(rel) ? rel : path.join(ROOT, rel);
  if (!fs.existsSync(cwd)) fail(`cwd not found: ${cwd}`, EXIT.notfound);
  const timeout = Math.min(600000, Math.max(1000, Number(t.timeout ?? 120000) || 120000));

  let lock = null;
  if (t.idempotent === false) {
    const dir = path.join(SCRIPT_DIR, "run");
    fs.mkdirSync(dir, { recursive: true });
    lock = path.join(dir, `${name}.lock`);
    try {
      fs.writeFileSync(lock, String(process.pid), { flag: "wx" });
    } catch {
      fail(`task "${name}" is already running (${lock})`, 5);
    }
  }

  const baseEnv = schemaMode
    ? Object.fromEntries(
        ["PATH", "HOME", "LANG", "LC_ALL", "TMPDIR"].map((k) => [k, process.env[k]]).filter(([, v]) => v !== undefined)
      )
    : { ...process.env };
  if (schemaMode && !baseEnv.TMPDIR) baseEnv.TMPDIR = "/tmp/opencode";
  process.stderr.write(`graphq: ${exe} ${args.join(" ")} (cwd ${cwd}, timeout ${timeout / 1000}s)\n`);
  const res = spawnSync(exe, args, {
    cwd,
    env: { ...baseEnv, ...(t.env || {}) },
    shell: false,
    timeout,
    maxBuffer: 16 * 1024 * 1024,
    stdio: ["ignore", "pipe", "pipe"],
  });
  if (lock) fs.rmSync(lock, { force: true });
  if (res.stdout) process.stdout.write(res.stdout);
  if (res.stderr) process.stderr.write(res.stderr);
  if (res.error) {
    if (res.error.code === "ETIMEDOUT") fail(`task timed out after ${timeout / 1000}s`, 124);
    fail(`task failed: ${res.error.message}`, EXIT.notfound);
  }
  process.exit(res.status ?? 0);
}

function pct(sorted, p) {
  if (!sorted.length) return 0;
  const i = Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1));
  return sorted[i];
}
function cmdBench(argv) {
  const opts = parseFlags(argv, new Set(["iters", "json"]));
  const iters = Math.min(200, Math.max(1, intOr(opts.iters, 20)));
  const self = fileURLToPath(import.meta.url);
  const TC = "sym:ephemeral-opencode:backup-drive/notifications/telegram.py#TelegramConfig";
  const queries = [
    ["startup(help)", ["help"]],
    ["search", ["search", "telegram", "config", "--limit", "3"]],
    ["node", ["node", TC]],
    ["callers", ["callers", TC, "--limit", "10"]],
    ["neighbors", ["neighbors", TC, "--limit", "10"]],
    ["path", ["path", TC, "sym:ephemeral-opencode:backup-drive/notifications/factory.py#telegram_configured"]],
    ["read", ["read", TC, "--radius", "3"]],
    ["tasks", ["tasks"]],
  ];
  const results = [];
  for (const [name, args] of queries) {
    const times = [];
    let status = 0;
    for (let i = 0; i < iters; i++) {
      const t0 = performance.now();
      const r = spawnSync(process.execPath, [self, ...args], { encoding: "utf8", timeout: 30000, maxBuffer: 16 * 1024 * 1024 });
      times.push(performance.now() - t0);
      status = r.status ?? -1;
      if (r.error) fail(`bench ${name}: ${r.error.message}`, EXIT.notfound);
    }
    const sorted = [...times].sort((a, b) => a - b);
    results.push({
      query: name, iters, status,
      p50_ms: +pct(sorted, 50).toFixed(1), p95_ms: +pct(sorted, 95).toFixed(1),
      min_ms: +sorted[0].toFixed(1), max_ms: +sorted[sorted.length - 1].toFixed(1),
      mean_ms: +(times.reduce((a, b) => a + b, 0) / times.length).toFixed(1),
    });
  }
  if (opts.json) { process.stdout.write(JSON.stringify({ results }) + "\n"); return; }
  const store = openStore();
  tsv(["#query", "iters", "p50_ms", "p95_ms", "min_ms", "max_ms", "mean_ms", "status"]);
  if (store) tsv([`#index\t${store.file}\t${store.kind}`]);
  else tsv(["#index\t(none - JSON fallback)"]);
  for (const r of results) tsv([r.query, String(r.iters), String(r.p50_ms), String(r.p95_ms), String(r.min_ms), String(r.max_ms), String(r.mean_ms), String(r.status)]);
}

function cmdRefresh(argv) {
  const opts = parseFlags(argv, new Set(["out"]));
  const outArg = opts.out || null;
  const outDir = outArg
    ? path.isAbsolute(outArg)
      ? outArg
      : path.join(REPO, outArg)
    : path.join(SCRIPT_DIR, "out");
  const outFile = outDir.endsWith(".json") ? outDir : path.join(outDir, "graph.enriched.json");
  const resolved = path.resolve(outFile);
  if (resolved.includes(`${path.sep}docs${path.sep}vault${path.sep}`)) {
    fail("refresh refuses to write under docs/vault (use graph-enrich.py for that)", EXIT.usage);
  }
  fs.mkdirSync(path.dirname(resolved), { recursive: true });
  const enricher = path.join(REPO, "tools/graph/graph-enrich.py");
  const res = spawnSync("/usr/bin/python3", [enricher, "--root", ROOT, "--out", resolved], {
    cwd: ROOT,
    shell: false,
    timeout: 600000,
    maxBuffer: 16 * 1024 * 1024,
    stdio: ["ignore", "pipe", "pipe"],
  });
  if (res.stdout) process.stdout.write(res.stdout);
  if (res.stderr) process.stderr.write(res.stderr);
  if (res.error) fail(`refresh failed: ${res.error.message}`, EXIT.notfound);
  process.exit(res.status ?? 0);
}

function cmdStale() {
  const { raw } = loadGraph();
  tsv(["#repo", "graph_ref", "local_head", "state"]);
  for (const [repoName, ref] of Object.entries(raw.refs || {})) {
    const dir = path.join(ROOT, "personal", repoName);
    if (!fs.existsSync(dir)) {
      tsv([repoName, String(ref), "-", "missing"]);
      continue;
    }
    const head = spawnSync("git", ["-C", dir, "rev-parse", "--short", "HEAD"], {
      encoding: "utf8",
      timeout: 10000,
    });
    const local = (head.stdout || "").trim() || "-";
    const graphRef = String(ref).split("@").pop();
    const state = local === "-" ? "unknown" : local === graphRef ? "current" : "drift";
    tsv([repoName, graphRef, local, state]);
  }
}

function usage() {
  process.stdout.write(
    [
      "usage: graphq <command> [args]",
      "",
      "  search <term...> [--kind K] [--limit N]",
      "  node <id>",
      "  neighbors <id> [--dir in|out|both] [--kind K] [--limit N]",
      "  path <from> <to> [--depth N]",
      "  read <id|path:line> [--radius N]",
      "  tasks",
      "  task <name> [--yes]",
      "  index [--rebuild] [--out PATH] [--format sqlite|json]",
      "  bench [--iters N] [--json]",
      "  refresh [--out DIR]",
      "  stale",
      "",
      "aliases: query=search, callers/callees=neighbors --dir in/out",
      "",
      `graph: ${GRAPH_CANDIDATES.find((p) => fs.existsSync(p)) || "(none found)"}`,
      "tasks approved/admin tasks require --yes / operator_ADMIN=1",
    ].join("\n") + "\n"
  );
}

const [cmd, ...rest] = process.argv.slice(2);
const commands = {
  search: cmdSearch,
  query: cmdSearch,
  node: cmdNode,
  neighbors: cmdNeighbors,
  callers: (argv) => cmdNeighbors([...argv, "--dir", "in"]),
  callees: (argv) => cmdNeighbors([...argv, "--dir", "out"]),
  path: cmdPath,
  read: cmdRead,
  tasks: cmdTasks,
  task: cmdTask,
  index: buildIndex,
  bench: cmdBench,
  refresh: cmdRefresh,
  stale: cmdStale,
  help: usage,
};
if (!cmd || cmd === "-h" || cmd === "--help") usage();
else if (!commands[cmd]) fail(`unknown command "${cmd}" (try: graphq help)`);
else commands[cmd](rest);
