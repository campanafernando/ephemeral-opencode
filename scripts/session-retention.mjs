#!/usr/bin/env -S node --no-warnings
/**
 * session-retention.mjs — delete old top-level sessions past a retention window.
 * Dry-run by default: selection only, no deletes. `--apply` + live DB only.
 * Protected: current session, PDF study session (+ its descendants), any
 * session referenced by an active automation or a running/queued job.
 * Busy (time_busy after time_idle) or suspended subtrees are skipped.
 * Logs JSONL (ids/counts only, no titles/bodies/secrets) to
 * /root/.local/share/opencode/log/session-retention.log
 */
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { execFileSync } from 'node:child_process';
import { DatabaseSync } from 'node:sqlite';

const DEFAULT_DB = path.join(os.homedir(), '.local/share/opencode/opencode.db');
const LOG_PATH = process.env.SESSION_RETENTION_LOG
  || path.join(os.homedir(), '.local/share/opencode/log/session-retention.log');
const PROTECTED_SEED = new Set([
  ...(process.env.SESSION_RETENTION_PROTECTED || '')
    .split(',').map((s) => s.trim()).filter(Boolean),
  ...(process.env.OPENCODE_SESSION_ID ? [process.env.OPENCODE_SESSION_ID] : []),
]);
const PDF_ID = (process.env.SESSION_RETENTION_PDF || '').trim();

function fail(msg, code = 2) { process.stderr.write(`session-retention: ${msg}\n`); process.exit(code); }

function parseArgs(argv) {
  const o = { apply: false, keepHours: 24, db: DEFAULT_DB, dbExplicit: false, json: false };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    const next = () => { const v = argv[++i]; if (v === undefined) fail(`missing value for ${a}`); return v; };
    if (a === '--apply') o.apply = true;
    else if (a === '--keep-hours') { o.keepHours = Number(next()); if (!Number.isFinite(o.keepHours) || o.keepHours < 0) fail('bad --keep-hours'); }
    else if (a === '--db') { o.db = path.resolve(next()); o.dbExplicit = true; }
    else if (a === '--json') o.json = true;
    else if (a === '--help' || a === '-h') {
      process.stdout.write('usage: session-retention.mjs [--apply] [--keep-hours N] [--db PATH] [--json]\nDry-run default. --apply refuses non-default --db.\n');
      process.exit(0);
    } else fail(`unknown option ${a}`);
  }
  return o;
}

function logLine(obj) {
  try {
    fs.mkdirSync(path.dirname(LOG_PATH), { recursive: true });
    fs.appendFileSync(LOG_PATH, JSON.stringify({ ts: new Date().toISOString(), ...obj }) + '\n');
  } catch { /* logging must never block retention */ }
}

const opts = parseArgs(process.argv.slice(2));
if (opts.apply && opts.dbExplicit && opts.db !== DEFAULT_DB) {
  fail('refusing --apply with non-default --db (snapshot safety)');
}
if (opts.apply && PROTECTED_SEED.size === 0) {
  fail('refusing --apply without SESSION_RETENTION_PROTECTED/OPENCODE_SESSION_ID');
}
if (!fs.existsSync(opts.db)) fail(`db not found: ${opts.db}`);

const now = Date.now();
const cutoff = now - opts.keepHours * 3600000;
const db = new DatabaseSync(opts.db, { readOnly: true });
const sessions = db.prepare(`SELECT id, parent_id, time_created, time_updated,
  time_busy, time_idle, time_archived, time_suspended FROM session_v2`).all();
db.close();

const byId = new Map(sessions.map(s => [s.id, s]));
const children = new Map();
for (const s of sessions) {
  if (!s.parent_id) continue;
  if (!children.has(s.parent_id)) children.set(s.parent_id, []);
  children.get(s.parent_id).push(s.id);
}
function subtreeIds(rootId) {
  const ids = [], stack = [rootId];
  while (stack.length) { const id = stack.pop(); ids.push(id); for (const c of children.get(id) || []) stack.push(c); }
  return ids;
}
const isBusy = s => !!s.time_busy && (!s.time_idle || s.time_busy > s.time_idle);

// Protected set: seeds + PDF descendants + active-automation / live-job sessions.
const protectedIds = new Set(PROTECTED_SEED);
for (const id of subtreeIds(PDF_ID)) protectedIds.add(id);
try {
  const ro = new DatabaseSync(opts.db, { readOnly: true });
  for (const t of ['automation', 'job']) {
    try {
      const q = t === 'automation'
        ? `SELECT session_id AS id FROM automation WHERE status='active' AND session_id IS NOT NULL`
        : `SELECT session_id AS id FROM job WHERE status IN ('running','queued','pending') AND session_id IS NOT NULL`;
      for (const r of ro.prepare(q).all()) if (r.id) protectedIds.add(r.id);
    } catch {}
  }
  try { for (const r of ro.prepare(`SELECT child_session_id AS id FROM job WHERE status IN ('running','queued','pending') AND child_session_id IS NOT NULL`).all()) if (r.id) protectedIds.add(r.id); } catch {}
  ro.close();
} catch {}

const roots = sessions.filter(s => !s.parent_id || !byId.has(s.parent_id));
const counts = { totalSessions: sessions.length, roots: roots.length, candidateRoots: 0, candidateSessions: 0,
  skippedProtected: 0, skippedRecent: 0, skippedBusy: 0, skippedSuspended: 0, skippedArchived: 0 };
const candidates = [];
for (const r of roots) {
  const ids = subtreeIds(r.id);
  const sub = ids.map(id => byId.get(id)).filter(Boolean);
  if (ids.some(id => protectedIds.has(id))) { counts.skippedProtected++; continue; }
  if (r.time_archived) { counts.skippedArchived++; continue; }
  if (sub.some(isBusy)) { counts.skippedBusy++; continue; }
  if (sub.some(s => s.time_suspended)) { counts.skippedSuspended++; continue; }
  const maxUpdated = Math.max(...sub.map(s => s.time_updated || 0));
  if (maxUpdated >= cutoff) { counts.skippedRecent++; continue; }
  counts.candidateRoots++; counts.candidateSessions += ids.length;
  candidates.push({ id: r.id, sessions: ids.length, maxUpdated });
}

const summary = { mode: opts.apply ? 'apply' : 'dry-run', keepHours: opts.keepHours, cutoff: new Date(cutoff).toISOString(),
  db: opts.dbExplicit ? opts.db : 'live-default', ...counts, candidateIds: candidates.map(c => c.id) };
logLine({ event: 'run', ...summary });

let deleted = 0, failed = 0;
if (opts.apply) {
  for (const c of candidates) {
    try {
      execFileSync('opencode', ['session', 'delete', c.id], { stdio: ['ignore', 'pipe', 'pipe'], timeout: 60000 });
      deleted++; logLine({ event: 'deleted', id: c.id, sessions: c.sessions });
    } catch (e) {
      failed++; logLine({ event: 'delete-failed', id: c.id, status: e.status ?? null });
    }
  }
  summary.deletedRoots = deleted; summary.failedRoots = failed;
  logLine({ event: 'run-complete', mode: 'apply', deletedRoots: deleted, failedRoots: failed });
}

if (opts.json) process.stdout.write(JSON.stringify(summary, null, 2) + '\n');
else process.stdout.write(
  `session-retention mode=${summary.mode} keepHours=${opts.keepHours} cutoff=${summary.cutoff}\n` +
  `sessions=${counts.totalSessions} roots=${counts.roots} candidates=${counts.candidateRoots} roots/${counts.candidateSessions} sessions\n` +
  `skipped protected=${counts.skippedProtected} recent=${counts.skippedRecent} busy=${counts.skippedBusy} suspended=${counts.skippedSuspended} archived=${counts.skippedArchived}\n` +
  (opts.apply ? `deleted=${deleted} failed=${failed}\n` : 'dry-run: no deletions\n'));
