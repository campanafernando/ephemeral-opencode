#!/usr/bin/env -S node --no-warnings
/**
 * session-hygiene.mjs — read-only inspection, export and safe maintenance for
 * the OpenCode SQLite database.
 *
 * Default action is ALWAYS `--report`: no database writes, no deletes,
 * no VACUUM, no service restart. Transcript bodies are never printed to
 * stdout/stderr; `--export`/`--archive` require an explicit output path and
 * write mode 0600 (files) / 0700 (directories).
 *
 * Usage:
 *   session-hygiene.mjs --report [--json] [--out FILE] [--top N]
 *   session-hygiene.mjs --export <sid> --out FILE [--format md|json]
 *   session-hygiene.mjs --archive <sid> --out DIR
 *   session-hygiene.mjs --checkpoint [--mode passive|truncate] --yes
 *   session-hygiene.mjs --integrity [--full]
 *
 * Checkpoint is the only DB-writing action. It requires BOTH `--yes` and
 * HYGIENE_ALLOW_WRITE=1. Without them the script refuses and exits 2.
 * --archive is a PLAN ONLY: it writes a JSON plan, never a transcript copy,
 * never deletes/moves a session and never changes session_v2.time_archived.
 *
 * Environment:
 *   HYGIENE_DB           database path (default ~/.local/share/opencode/opencode.db)
 *   HYGIENE_LOG          JSONL log path (default <db dir>/log/session-hygiene.log)
 *   HYGIENE_ALLOW_WRITE   must equal "1" for --checkpoint
 *   HYGIENE_ARCHIVE_DIR   default root for --archive
 */

import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { DatabaseSync } from 'node:sqlite';

const VERSION = '1.0.0';
const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_DB = path.join(os.homedir(), '.local/share/opencode/opencode.db');
const DB_PATH = process.env.HYGIENE_DB || DEFAULT_DB;
const DATA_DIR = path.dirname(DB_PATH);
const DEFAULT_LOG = process.env.HYGIENE_LOG || path.join(SCRIPT_DIR, 'session-hygiene.log');
const DEFAULT_ARCHIVE = process.env.HYGIENE_ARCHIVE_DIR || path.join(DATA_DIR, 'archive/sessions');
const TEST_RE = /(^|[^a-z0-9])(test|teste|tests|testing|stress|smoke|demo|fixture|sandbox)([^a-z0-9]|$)/i;
const TEST_DIR_RE = /(^|\/)(tmp|temp|stress[^/]*|smoke[^/]*|fixtures?)(\/|$)/i;

function usage(code = 0) {
  const txt = `session-hygiene ${VERSION}

  --report                 read-only report (default)
  --json                   machine-readable JSON (report/export)
  --out PATH               write report/export/archive under PATH
  --top N                  top rows (default 20)
  --active-hours N         "active" window (default 24)
  --min-age-days N         archive-candidate age floor (default 7)
  --export SID             export one transcript (requires --out)
  --archive SID            write archive PLAN only; no copy/delete/move
  --checkpoint             WAL checkpoint; requires --yes + HYGIENE_ALLOW_WRITE=1
  --mode passive|truncate  checkpoint mode (default passive)
  --integrity [--full]     quick_check (default) or full integrity_check
  --log PATH               JSONL audit log (default <script dir>/session-hygiene.log)
  --max-export-bytes N     hard cap per export (default 52428800)
  --max-part-chars N       truncate each part in exports (default 4000)
  --no-redact              do not mask common secret patterns in exports
  --yes                    required for checkpoint
  --help

No message or tool-output body is printed to the terminal.`;
  process.stdout.write(txt + '\n');
  process.exit(code);
}

function fail(msg, code = 2) {
  process.stderr.write(`session-hygiene: ${msg}\n`);
  process.exit(code);
}

function parseArgs(argv) {
  const o = {
    action: 'report', json: false, out: null, top: 20, activeHours: 24,
    minAgeDays: 7, export: null, archive: null, checkpoint: false,
    mode: 'passive', integrity: false, full: false, log: DEFAULT_LOG,
    maxExportBytes: 50 * 1024 * 1024, maxPartChars: 4000, redact: true,
    yes: false,
  };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    const next = () => {
      const v = argv[++i];
      if (v === undefined) fail(`missing value for ${a}`);
      return v;
    };
    switch (a) {
      case '--report': o.action = 'report'; break;
      case '--json': o.json = true; break;
      case '--out': o.out = path.resolve(next()); break;
      case '--top': o.top = Math.max(1, Math.min(200, Number(next()) || 20)); break;
      case '--active-hours': o.activeHours = Math.max(1, Number(next()) || 24); break;
      case '--min-age-days': o.minAgeDays = Math.max(0, Number(next()) || 0); break;
      case '--export': o.action = 'export'; o.export = next(); break;
      case '--archive': o.action = 'archive'; o.archive = next(); break;
      case '--checkpoint': o.action = 'checkpoint'; o.checkpoint = true; break;
      case '--mode': o.mode = next(); if (!['passive', 'truncate'].includes(o.mode)) fail('bad --mode'); break;
      case '--integrity': o.integrity = true; break;
      case '--full': o.full = true; break;
      case '--log': o.log = path.resolve(next()); break;
      case '--max-export-bytes': o.maxExportBytes = Math.max(1024, Number(next()) || 0); break;
      case '--max-part-chars': o.maxPartChars = Math.max(200, Number(next()) || 4000); break;
      case '--no-redact': o.redact = false; break;
      case '--yes': o.yes = true; break;
      case '--help': case '-h': usage(0); break;
      default: fail(`unknown option ${a}`);
    }
  }
  return o;
}

function humanBytes(n) {
  if (!Number.isFinite(n) || n < 0) return '?';
  if (n < 1024) return `${n} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let v = n / 1024, u = 0;
  while (v >= 1024 && u < units.length - 1) { v /= 1024; u++; }
  return `${v.toFixed(v >= 100 ? 0 : v >= 10 ? 1 : 2)} ${units[u]}`;
}

function iso(ms) { return ms ? new Date(ms).toISOString().replace('.000Z', 'Z') : null; }
function ageDays(ms, now) { return Number(((now - ms) / 86400000).toFixed(2)); }
function pct(part, total) { return total ? `${((part / total) * 100).toFixed(1)}%` : '0%'; }

function ensureDir(dir, mode = 0o700) {
  fs.mkdirSync(dir, { recursive: true, mode });
  try { fs.chmodSync(dir, mode); } catch {}
}

function writeFile0600(file, content) {
  ensureDir(path.dirname(file));
  fs.writeFileSync(file, content, { mode: 0o600 });
  try { fs.chmodSync(file, 0o600); } catch {}
}

function logEvent(opts, event) {
  try {
    ensureDir(path.dirname(opts.log), 0o750);
    fs.appendFileSync(opts.log, JSON.stringify({ ts: new Date().toISOString(), v: VERSION, ...event }) + '\n', { mode: 0o600 });
  } catch (e) {
    process.stderr.write(`session-hygiene: log warning: ${e.message}\n`);
  }
}

function statSafe(p) {
  try { const s = fs.statSync(p); return { exists: true, bytes: s.size, mtime: s.mtime.toISOString() }; }
  catch { return { exists: false, bytes: 0, mtime: null }; }
}

function dirSize(root) {
  let bytes = 0, files = 0;
  const stack = [root];
  try {
    while (stack.length) {
      const cur = stack.pop();
      let entries;
      try { entries = fs.readdirSync(cur, { withFileTypes: true }); } catch { continue; }
      for (const e of entries) {
        const p = path.join(cur, e.name);
        if (e.isSymbolicLink()) continue;
        if (e.isDirectory()) { stack.push(p); continue; }
        if (!e.isFile()) continue;
        try { bytes += fs.statSync(p).size; files++; } catch {}
        if (files > 200000) return { bytes, files, capped: true };
      }
    }
  } catch {}
  return { bytes, files, capped: false };
}

// Secret patterns masked by default in exports. Never used on report metadata.
const SECRET_RULES = [
  [/-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----[\s\S]*?-----END (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----/g, '[REDACTED_PRIVATE_KEY]'],
  [/\b(sk|rk)-[A-Za-z0-9_-]{16,}\b/g, '[REDACTED_KEY]'],
  [/\bgh[pousr]_[A-Za-z0-9]{20,}\b/g, '[REDACTED_GITHUB_TOKEN]'],
  [/\bxox[baprs]-[A-Za-z0-9-]{10,}\b/g, '[REDACTED_SLACK_TOKEN]'],
  [/\bAKIA[0-9A-Z]{16}\b/g, '[REDACTED_AWS_KEY]'],
  [/\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{16,}/g, '$1 [REDACTED]'],
  [/((?:password|passwd|secret|token|api[_-]?key|authorization)\s*[:=]\s*["']?)[^\s"'`,;]{8,}/gi, '$1[REDACTED]'],
];
function redactText(s) {
  if (!s) return s;
  let out = String(s), hits = 0;
  for (const [re, repl] of SECRET_RULES) {
    out = out.replace(re, (...args) => { hits++; return typeof repl === 'string' ? repl.replace(/\$(\d)/g, (_, d) => args[Number(d)] || '') : repl; });
  }
  return { text: out, hits };
}

function openDb(readOnly = true) {
  if (!fs.existsSync(DB_PATH)) fail(`database not found: ${DB_PATH}`);
  const db = new DatabaseSync(DB_PATH, { readOnly });
  if (readOnly) {
    try { db.exec('PRAGMA query_only = ON'); } catch {}
    try { db.exec('PRAGMA busy_timeout = 5000'); } catch {}
  }
  return db;
}

function loadSessions(db) {
  const rows = db.prepare(`
    WITH m AS (
      SELECT session_id, COUNT(*) AS cnt, COALESCE(SUM(LENGTH(data)),0) AS bytes
      FROM session_message GROUP BY session_id
    ), p AS (
      SELECT session_id, COUNT(*) AS cnt, COALESCE(SUM(LENGTH(data)),0) AS bytes
      FROM session_part GROUP BY session_id
    )
    SELECT s.id, s.parent_id, s.project_id, s.slug, s.title, s.directory, s.agent,
           s.model, s.version, s.cost, s.tokens_input, s.tokens_output,
           s.tokens_reasoning, s.tokens_cache_read, s.tokens_cache_write,
           s.time_created, s.time_updated, s.time_archived, s.time_suspended,
           s.time_busy, s.time_idle, s.revert,
           COALESCE(m.cnt,0) AS messages, COALESCE(m.bytes,0) AS message_bytes,
           COALESCE(p.cnt,0) AS parts, COALESCE(p.bytes,0) AS part_bytes
    FROM session_v2 s
    LEFT JOIN m ON m.session_id = s.id
    LEFT JOIN p ON p.session_id = s.id
  `).all();
  return rows.map(r => ({ ...r, bytes: Number(r.message_bytes) + Number(r.part_bytes) }));
}

function buildTree(sessions) {
  const byId = new Map(sessions.map(s => [s.id, s]));
  const children = new Map();
  for (const s of sessions) {
    if (!s.parent_id) continue;
    if (!children.has(s.parent_id)) children.set(s.parent_id, []);
    children.get(s.parent_id).push(s.id);
  }
  const memo = new Map();
  function subtree(id) {
    if (memo.has(id)) return memo.get(id);
    const ids = [id];
    let bytes = byId.get(id)?.bytes || 0;
    let maxUpdated = byId.get(id)?.time_updated || 0, suspended = false;
    const stack = [...(children.get(id) || [])];
    while (stack.length) {
      const cid = stack.pop();
      const c = byId.get(cid);
      if (!c) continue;
      ids.push(cid); bytes += c.bytes;
      maxUpdated = Math.max(maxUpdated, c.time_updated);
      if (c.time_suspended) suspended = true;
      for (const g of children.get(cid) || []) stack.push(g);
    }
    const r = { ids, bytes, maxUpdated, suspended };
    memo.set(id, r);
    return r;
  }
  function rootOf(id) {
    let cur = byId.get(id), guard = 0;
    while (cur && cur.parent_id && byId.get(cur.parent_id) && guard++ < 100) cur = byId.get(cur.parent_id);
    return cur || null;
  }
  return { byId, children, subtree, rootOf };
}

function isTest(s, root) {
  return TEST_RE.test(s.title || '') || TEST_DIR_RE.test(s.directory || '') ||
    (root && (TEST_RE.test(root.title || '') || TEST_DIR_RE.test(root.directory || '')));
}

function aggregate(rows, keyFn, bytesKey = 'bytes') {
  const map = new Map();
  for (const r of rows) {
    const k = keyFn(r) || '(none)';
    const v = map.get(k) || { key: k, sessions: 0, bytes: 0, messages: 0, parts: 0, cost: 0 };
    v.sessions++; v.bytes += Number(r[bytesKey]) || 0;
    v.messages += Number(r.messages) || 0; v.parts += Number(r.parts) || 0;
    v.cost += Number(r.cost) || 0;
    map.set(k, v);
  }
  return [...map.values()].sort((a, b) => b.bytes - a.bytes);
}

function findDuplicates(rows) {
  const map = new Map();
  for (const r of rows) {
    const title = (r.title || '').trim().toLowerCase();
    if (!title) continue;
    const k = `${title}\u0000${r.directory}`;
    if (!map.has(k)) map.set(k, []);
    map.get(k).push(r);
  }
  return [...map.values()].filter(g => g.length > 1)
    .map(g => ({
      title: g[0].title, directory: g[0].directory, count: g.length,
      bytes: g.reduce((a, r) => a + r.bytes, 0),
      ids: g.map(r => r.id), last_updated: Math.max(...g.map(r => r.time_updated)),
    }))
    .sort((a, b) => b.bytes - a.bytes);
}

function collectReport(opts) {
  const now = Date.now();
  const activeCutoff = now - opts.activeHours * 3600000;
  const dbStatInfo = statSafe(DB_PATH);
  const wal = statSafe(DB_PATH + '-wal');
  const shm = statSafe(DB_PATH + '-shm');
  const db = openDb(true);
  const sessions = loadSessions(db);
  const { byId, subtree, rootOf } = buildTree(sessions);

  const pragmas = {
    page_count: db.prepare('PRAGMA page_count').get()?.page_count ?? null,
    page_size: db.prepare('PRAGMA page_size').get()?.page_size ?? null,
    freelist_count: db.prepare('PRAGMA freelist_count').get()?.freelist_count ?? null,
    journal_mode: db.prepare('PRAGMA journal_mode').get()?.journal_mode ?? null,
    wal_autocheckpoint: db.prepare('PRAGMA wal_autocheckpoint').get()?.wal_autocheckpoint ?? null,
  };
  let integrity = null;
  if (opts.integrity || opts.action === 'report') {
    const pragma = opts.full ? 'integrity_check' : 'quick_check';
    try {
      const res = db.prepare(`PRAGMA ${pragma}`).all();
      const rows = res.map(r => Object.values(r)[0]);
      integrity = { pragma, ok: rows.length === 1 && rows[0] === 'ok', findings: rows.filter(x => x !== 'ok').slice(0, 20) };
    } catch (e) { integrity = { pragma, ok: false, error: e.message }; }
  }

  let tableSizes = [];
  try {
    tableSizes = db.prepare(`SELECT name, SUM(pgsize) AS bytes, COUNT(*) AS pages
      FROM dbstat GROUP BY name ORDER BY bytes DESC`).all()
      .map(r => ({ name: r.name, bytes: Number(r.bytes), pages: Number(r.pages) }));
  } catch {}

  const roots = sessions.filter(s => !s.parent_id);
  const active = sessions.filter(s => s.time_updated >= activeCutoff);
  const suspended = sessions.filter(s => s.time_suspended);
  const testSessions = sessions.filter(s => isTest(s, rootOf(s.id)));

  // Sessions referenced by an active automation or a live job must never be
  // archive candidates: pruning them would cascade/break scheduling state.
  const protectedRows = [
    ...db.prepare(`SELECT session_id AS id FROM automation WHERE status = 'active' AND session_id IS NOT NULL`).all(),
    ...db.prepare(`SELECT session_id AS id FROM job WHERE status IN ('running','queued','pending') AND session_id IS NOT NULL`).all(),
    ...db.prepare(`SELECT child_session_id AS id FROM job WHERE status IN ('running','queued','pending') AND child_session_id IS NOT NULL`).all(),
  ];
  const protectedIds = new Set(protectedRows.map(r => r.id));

  const candidates = [];
  let candidateSessions = 0, candidateBytes = 0;
  for (const r of roots) {
    if (r.time_archived) continue;
    if (isTest(r, r)) continue;
    if (r.time_updated >= activeCutoff) continue;
    const sub = subtree(r.id);
    if (sub.maxUpdated >= activeCutoff || sub.suspended) continue;
    if (r.time_updated >= now - opts.minAgeDays * 86400000) continue;
    if (sub.ids.some(id => protectedIds.has(id))) continue;
    if (sub.ids.some(id => isTest(byId.get(id), r))) continue;
    candidates.push({ id: r.id, title: r.title, directory: r.directory, agent: r.agent,
      last_updated: r.time_updated, age_days: ageDays(r.time_updated, now),
      sessions: sub.ids.length, bytes: sub.bytes });
    candidateSessions += sub.ids.length; candidateBytes += sub.bytes;
  }
  candidates.sort((a, b) => b.bytes - a.bytes);

  const byAgent = aggregate(sessions, s => s.agent || '(none)');
  const byDirectory = aggregate(sessions, s => s.directory);
  const byVersion = aggregate(sessions, s => s.version);
  const topSize = [...sessions].sort((a, b) => b.bytes - a.bytes).slice(0, opts.top)
    .map(s => ({ ...s, age_days: ageDays(s.time_updated, now), root_id: rootOf(s.id)?.id || null, test: isTest(s, rootOf(s.id)) }));
  const oldest = [...sessions].sort((a, b) => a.time_created - b.time_created).slice(0, opts.top)
    .map(s => ({ ...s, age_days: ageDays(s.time_updated, now) }));

  const ageBuckets = { '<=24h': { sessions: 0, bytes: 0 }, '1-3d': { sessions: 0, bytes: 0 }, '3-7d': { sessions: 0, bytes: 0 }, '>7d': { sessions: 0, bytes: 0 } };
  for (const s of sessions) {
    const d = (now - s.time_updated) / 86400000;
    const k = d <= 1 ? '<=24h' : d <= 3 ? '1-3d' : d <= 7 ? '3-7d' : '>7d';
    ageBuckets[k].sessions++; ageBuckets[k].bytes += s.bytes;
  }

  const external = {};
  for (const [label, p] of Object.entries({
    shell: path.join(DATA_DIR, 'shell'),
    'tool-output': path.join(DATA_DIR, 'tool-output'),
    log: path.join(DATA_DIR, 'log'),
    snapshot: path.join(DATA_DIR, 'snapshot'),
    backups: path.join(DATA_DIR, 'backups'),
    worktree: path.join(DATA_DIR, 'worktree'),
  })) {
    const s = dirSize(p);
    external[label] = { path: p, bytes: s.bytes, files: s.files };
  }

  const totals = {
    sessions: sessions.length, roots: roots.length, children: sessions.length - roots.length,
    active: active.length, suspended: suspended.length, test_sessions: testSessions.length,
    test_bytes: testSessions.reduce((a, s) => a + s.bytes, 0),
    protected_ids: protectedIds.size,
    archived: sessions.filter(s => s.time_archived).length,
    bytes: sessions.reduce((a, s) => a + s.bytes, 0),
    messages: sessions.reduce((a, s) => a + Number(s.messages), 0),
    parts: sessions.reduce((a, s) => a + Number(s.parts), 0),
  };

  db.close();
  return {
    generated_at: new Date(now).toISOString(), version: VERSION, db_path: DB_PATH,
    files: { db: dbStatInfo, wal, shm }, pragmas, integrity, table_sizes: tableSizes,
    totals, by_agent: byAgent, by_directory: byDirectory, by_version: byVersion,
    age_buckets: ageBuckets,
    top_by_size: topSize, oldest,
    duplicates: findDuplicates(sessions).slice(0, 20),
    policy: { active_hours: opts.activeHours, min_age_days: opts.minAgeDays,
      test_pattern: String(TEST_RE), test_dir_pattern: String(TEST_DIR_RE) },
    archive_candidates: { roots: candidates.length, sessions: candidateSessions, bytes: candidateBytes, items: candidates },
    external_dirs: external,
  };
}

function renderReport(r) {
  const L = [];
  const add = (...x) => L.push(...x);
  add(`# session-hygiene report — ${r.generated_at}`);
  add(`db: ${r.db_path}`);
  add('');
  add('## Files');
  add(`- db: ${humanBytes(r.files.db.bytes)} (${r.files.db.bytes} bytes), mtime ${r.files.db.mtime}`);
  add(`- wal: ${humanBytes(r.files.wal.bytes)} (${r.files.wal.bytes} bytes)`);
  add(`- shm: ${humanBytes(r.files.shm.bytes)} (${r.files.shm.bytes} bytes)`);
  add(`- pages: ${r.pragmas.page_count} x ${r.pragmas.page_size} B, freelist ${r.pragmas.freelist_count} pages (${humanBytes((r.pragmas.freelist_count || 0) * (r.pragmas.page_size || 0))}), journal ${r.pragmas.journal_mode}`);
  add(`- integrity: ${r.integrity ? (r.integrity.ok ? 'ok' : 'FAIL') : 'not run'} (${r.integrity?.pragma || '-'})`);
  add('');
  add('## Storage by table (dbstat)');
  for (const t of r.table_sizes.slice(0, 10)) add(`- ${t.name}: ${humanBytes(t.bytes)} (${pct(t.bytes, r.files.db.bytes)})`);
  add('');
  add('## Sessions');
  add(`- total ${r.totals.sessions} (root ${r.totals.roots}, child ${r.totals.children}), payload ${humanBytes(r.totals.bytes)}`);
  add(`- messages ${r.totals.messages}, parts ${r.totals.parts}`);
  add(`- active <=${r.policy.active_hours}h: ${r.totals.active}; suspended: ${r.totals.suspended}; archived: ${r.totals.archived}`);
  add(`- test-like: ${r.totals.test_sessions} sessions, ${humanBytes(r.totals.test_bytes)}; protected by automation/live job: ${r.totals.protected_ids}`);
  add(`- age buckets: ${Object.entries(r.age_buckets).map(([k, v]) => `${k}=${v.sessions}/${humanBytes(v.bytes)}`).join(', ')}`);
  add('');
  add('## By agent');
  for (const a of r.by_agent) add(`- ${a.key}: ${a.sessions} sessions, ${humanBytes(a.bytes)}`);
  add('');
  add('## By directory (top 15)');
  for (const d of r.by_directory.slice(0, 15)) add(`- ${d.key}: ${d.sessions} sessions, ${humanBytes(d.bytes)}`);
  add('');
  add(`## Top ${r.top_by_size.length} sessions by payload`);
  add('| sid | MB | msgs/parts | updated | agent | title |');
  add('|---|---:|---:|---|---|---|');
  for (const s of r.top_by_size) add(`| ${s.id} | ${(s.bytes / 1048576).toFixed(1)} | ${s.messages}/${s.parts} | ${iso(s.time_updated)} | ${s.agent || '-'} | ${(s.title || '').slice(0, 70)} |`);
  add('');
  add(`## Oldest ${r.oldest.length} sessions`);
  add('| sid | created | last update | age d | MB | title |');
  add('|---|---|---|---:|---:|---|');
  for (const s of r.oldest) add(`| ${s.id} | ${iso(s.time_created)} | ${iso(s.time_updated)} | ${s.age_days} | ${(s.bytes / 1048576).toFixed(1)} | ${(s.title || '').slice(0, 60)} |`);
  add('');
  add('## Duplicate title+directory groups');
  if (!r.duplicates.length) add('- none');
  for (const d of r.duplicates) add(`- ${d.count}x "${(d.title || '').slice(0, 60)}" @ ${d.directory}: ${humanBytes(d.bytes)} (${d.ids.join(', ')})`);
  add('');
  add(`## Archive candidates (policy: inactive >${r.policy.active_hours}h, root age >${r.policy.min_age_days}d, no active/test/suspended descendant)`);
  add(`- ${r.archive_candidates.roots} roots / ${r.archive_candidates.sessions} sessions / ${humanBytes(r.archive_candidates.bytes)}`);
  for (const c of r.archive_candidates.items) add(`- ${c.id} ${(c.bytes / 1048576).toFixed(1)} MB, ${c.sessions} sess, age ${c.age_days}d — ${(c.title || '').slice(0, 60)}`);
  add('');
  add('## External data dirs');
  for (const [k, v] of Object.entries(r.external_dirs)) add(`- ${k}: ${humanBytes(v.bytes)} (${v.files} files)`);
  add('');
  add('> Report contains metadata only. Message bodies and tool outputs are never printed.');
  return L.join('\n') + '\n';
}

function emit(opts, obj, text) {
  const payload = opts.json ? JSON.stringify(obj, null, 2) + '\n' : text;
  if (opts.out) {
    writeFile0600(opts.out, payload);
    process.stdout.write(`wrote ${opts.out} (${Buffer.byteLength(payload)} bytes)\n`);
  } else {
    process.stdout.write(payload);
  }
}

function getSession(db, sid) {
  return db.prepare(`SELECT * FROM session_v2 WHERE id = ?`).get(sid);
}

function modelLabel(m) {
  if (!m) return '-';
  try { const o = JSON.parse(m); return [o.providerID, o.id].filter(Boolean).join('/') || String(m); }
  catch { return String(m); }
}

function jsonText(data) {
  try {
    const o = JSON.parse(data);
    if (typeof o === 'string') return o;
    return o;
  } catch { return data; }
}

function extractPartText(part, maxChars) {
  const o = jsonText(part.data);
  if (!o || typeof o !== 'object') return String(o ?? '');
  if (part.type === 'text' || part.type === 'reasoning') return String(o.text || '');
  if (part.type === 'tool') {
    const st = o.state || {};
    const input = st.input && Object.keys(st.input).length ? `\ninput: ${JSON.stringify(st.input)}` : '';
    let out = '';
    if (Array.isArray(st.content)) out = st.content.map(c => c?.text || '').filter(Boolean).join('\n');
    else if (typeof st.output === 'string') out = st.output;
    else if (typeof st.error === 'string') out = st.error;
    return `[tool ${o.name || '?'} ${st.status || ''}]${input}\n${out}`;
  }
  return JSON.stringify(o);
}

function exportSession(opts) {
  if (!opts.out) fail('refusing to print transcript; use --export <sid> --out FILE');
  const db = openDb(true);
  const s = getSession(db, opts.export);
  if (!s) fail(`session not found: ${opts.export}`, 3);
  const messages = db.prepare(`SELECT id, type, seq, time_created, data FROM session_message
    WHERE session_id = ? ORDER BY seq, time_created, id`).all(opts.export);
  const parts = db.prepare(`SELECT message_id, ordinal, type, call_id, data FROM session_part
    WHERE session_id = ? ORDER BY message_id, ordinal LIMIT 20000`).all(opts.export);
  const byMsg = new Map();
  for (const p of parts) {
    if (!byMsg.has(p.message_id)) byMsg.set(p.message_id, []);
    byMsg.get(p.message_id).push(p);
  }
  const redactions = { count: 0 };
  const clean = (text) => {
    if (!opts.redact) return text;
    const r = redactText(text);
    redactions.count += r.hits;
    return r.text;
  };
  const isJson = opts.out.toLowerCase().endsWith('.json') || opts.json;
  const lines = [];
  let rendered = 0, truncated = false;
  const push = (txt) => {
    if (rendered >= opts.maxExportBytes) { truncated = true; return; }
    const b = Buffer.byteLength(txt);
    const room = opts.maxExportBytes - rendered;
    const val = b > room ? Buffer.from(txt).subarray(0, room).toString('utf8') : txt;
    lines.push(val); rendered += Buffer.byteLength(val);
    if (b > room) truncated = true;
  };
  const truncatedPart = (txt) => {
    if (txt.length <= opts.maxPartChars) return txt;
    truncated = true;
    return txt.slice(0, opts.maxPartChars) + `\n[... truncated ${txt.length - opts.maxPartChars} chars]`;
  };

  const meta = {
    id: s.id, title: s.title, directory: s.directory, agent: s.agent, model: s.model,
    version: s.version, created: iso(s.time_created), updated: iso(s.time_updated),
    messages: messages.length, parts: parts.length,
  };

  if (isJson) {
    const out = { meta, transcript: [] };
    for (const m of messages) {
      const md = jsonText(m.data);
      const item = {
        type: m.type, seq: m.seq, created: iso(m.time_created),
        text: clean(String(md?.text || md?.summary || '') || ''),
        parts: (byMsg.get(m.id) || []).map(p => ({
          type: p.type, call_id: p.call_id, ordinal: p.ordinal,
          text: clean(truncatedPart(extractPartText(p, opts.maxPartChars))),
        })),
      };
      out.transcript.push(item);
    }
    const payload = JSON.stringify(out, null, 2);
    writeFile0600(opts.out, payload);
  } else {
    push(`# ${s.title || s.id}\n\n`);
    push(`- session: ${s.id}\n- directory: ${s.directory}\n- agent: ${s.agent || '-'}\n`);
    push(`- model: ${modelLabel(s.model)}\n- created: ${iso(s.time_created)}\n- updated: ${iso(s.time_updated)}\n`);
    push(`- messages: ${messages.length}; parts: ${parts.length}\n\n`);
    for (const m of messages) {
      const md = jsonText(m.data);
      push(`\n## ${m.type} — ${iso(m.time_created)} (seq ${m.seq})\n\n`);
      const head = md?.text || md?.summary || '';
      if (head) push(clean(truncatedPart(String(head))) + '\n\n');
      for (const p of byMsg.get(m.id) || []) {
        if (p.type === 'reasoning') {
          push(`<details><summary>reasoning</summary>\n\n${clean(truncatedPart(extractPartText(p, opts.maxPartChars)))}\n\n</details>\n\n`);
        } else {
          push(clean(truncatedPart(extractPartText(p, opts.maxPartChars))) + '\n\n');
        }
      }
    }
    writeFile0600(opts.out, lines.join(''));
  }
  const st = statSafe(opts.out);
  const sha = crypto.createHash('sha256').update(fs.readFileSync(opts.out)).digest('hex');
  db.close();
  const summary = { action: 'export', sid: opts.export, out: opts.out, bytes: st.bytes, sha256: sha,
    messages: messages.length, parts: parts.length, redactions: redactions.count, truncated };
  if (!opts.quiet) process.stdout.write(JSON.stringify(summary) + '\n');
  if (!opts.skipLog) logEvent(opts, summary);
  return summary;
}

function archiveSession(opts) {
  // PLAN ONLY. Never copies the transcript, deletes/moves a session, writes the
  // DB or sets time_archived. A human later decides whether to run --export and
  // whether a separate, approved prune/retention job should run.
  if (!opts.out) fail('archive plan needs --out DIR');
  const dir = path.resolve(opts.out);
  ensureDir(dir, 0o700);
  const db = openDb(true);
  const s = getSession(db, opts.archive);
  if (!s) fail(`session not found: ${opts.archive}`, 3);
  const counts = db.prepare(`SELECT
      (SELECT COUNT(*) FROM session_message WHERE session_id = ?) AS messages,
      (SELECT COUNT(*) FROM session_part WHERE session_id = ?) AS parts,
      (SELECT COALESCE(SUM(LENGTH(data)),0) FROM session_message WHERE session_id = ?) +
      (SELECT COALESCE(SUM(LENGTH(data)),0) FROM session_part WHERE session_id = ?) AS payload_bytes
    `).get(opts.archive, opts.archive, opts.archive, opts.archive);
  db.close();
  const plan = {
    ts: new Date().toISOString(), action: 'archive-plan', status: 'planned',
    sid: s.id, title: s.title, directory: s.directory, agent: s.agent,
    last_updated: iso(s.time_updated), messages: counts.messages, parts: counts.parts,
    payload_bytes: Number(counts.payload_bytes), target: path.join(dir, `${s.id}.md.gz`),
    db_writes: 0, delete: false, move: false, time_archived_changed: false,
    requires_human_approval: true,
    steps: [
      'review payload and ownership (no test/active/suspended/protected session)',
      'run --export to a 0600 staging file; verify SHA-256',
      'only after explicit approval, run a separate prune job in a window; this script never does it',
    ],
  };
  const file = path.join(dir, `${s.id}.archive-plan.json`);
  writeFile0600(file, JSON.stringify(plan, null, 2) + '\n');
  fs.appendFileSync(path.join(dir, 'archive-plans.jsonl'),
    JSON.stringify({ ts: plan.ts, sid: plan.sid, payload_bytes: plan.payload_bytes, plan: file, delete: false }) + '\n',
    { mode: 0o600 });
  const summary = { action: 'archive-plan', sid: opts.archive, plan: file,
    payload_bytes: plan.payload_bytes, db_writes: 0, delete: false };
  process.stdout.write(JSON.stringify(summary) + '\n');
  logEvent(opts, summary);
}

function checkpoint(opts) {
  if (!opts.yes || process.env.HYGIENE_ALLOW_WRITE !== '1') {
    fail('checkpoint refused: requires --yes AND HYGIENE_ALLOW_WRITE=1 (human authorization)', 2);
  }
  const db = openDb(false);
  db.exec('PRAGMA busy_timeout = 5000');
  const mode = opts.mode === 'truncate' ? 'TRUNCATE' : 'PASSIVE';
  let res;
  try { res = db.prepare(`PRAGMA wal_checkpoint(${mode})`).get(); }
  finally { db.close(); }
  const out = { action: 'checkpoint', mode, result: res, ts: new Date().toISOString() };
  process.stdout.write(JSON.stringify(out) + '\n');
  logEvent(opts, out);
}

function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (opts.action === 'export') return exportSession(opts);
  if (opts.action === 'archive') return archiveSession(opts);
  if (opts.action === 'checkpoint') return checkpoint(opts);
  if (opts.integrity && opts.action === 'report') { /* included below */ }
  const report = collectReport(opts);
  const text = renderReport(report);
  emit(opts, report, text);
  logEvent(opts, { action: 'report', db_bytes: report.files.db.bytes, wal_bytes: report.files.wal.bytes,
    sessions: report.totals.sessions, bytes: report.totals.bytes,
    archive_roots: report.archive_candidates.roots, archive_bytes: report.archive_candidates.bytes,
    integrity_ok: report.integrity?.ok ?? null });
}

try { main(); }
catch (e) {
  process.stderr.write(`session-hygiene: ${e?.stack || e}\n`);
  process.exit(1);
}
