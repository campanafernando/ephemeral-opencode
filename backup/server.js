import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { pathToFileURL } from "node:url";
import { DatabaseSync } from "node:sqlite";
import { normalizeLinkPayload } from "./link-payload.js";

const PORT = Number(process.env.PORT || 8080);
const DATA_DIR = process.env.DATA_DIR || "/data";
const SNAP_DIR = path.join(DATA_DIR, "snapshots");
const ART_DIR = path.join(DATA_DIR, "artifacts");
const WORKSPACE_DIR = path.join(DATA_DIR, "workspace");
const DB_PATH = path.join(DATA_DIR, "backups.db");
const TOKEN = process.env.BACKUP_TOKEN || "";
// Legacy ?token= auth is OFF by default (tokens in URLs leak via logs/history).
// Set ALLOW_QUERY_TOKEN=1 only temporarily during a caller migration.
const ALLOW_QUERY_TOKEN = process.env.ALLOW_QUERY_TOKEN === "1";
const RETENTION = Number(process.env.BACKUP_RETENTION || 100);
const KEEP_MIN = Math.max(1, Math.floor(Number(process.env.KEEP_MIN)) || 1);
const WORKSPACE_RETENTION = Number(process.env.WORKSPACE_RETENTION || 100);
const MAX_BODY = 512 * 1024 * 1024;

if (!TOKEN) {
  console.error("BACKUP_TOKEN is required");
  process.exit(1);
}

fs.mkdirSync(SNAP_DIR, { recursive: true });
fs.mkdirSync(ART_DIR, { recursive: true });
fs.mkdirSync(WORKSPACE_DIR, { recursive: true });
const db = new DatabaseSync(DB_PATH);
db.exec(`
  PRAGMA journal_mode = WAL;
  CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    filename TEXT NOT NULL,
    note TEXT
  );
  CREATE TABLE IF NOT EXISTS workspace_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    filename TEXT NOT NULL,
    note TEXT
  );
  CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
  );
`);

function now() {
  return new Date().toISOString();
}

function tokenEquals(provided) {
  if (!provided || !TOKEN) return false;
  const a = crypto.createHash("sha256").update(String(provided)).digest();
  const b = crypto.createHash("sha256").update(TOKEN).digest();
  return crypto.timingSafeEqual(a, b);
}

let warnedQueryToken = false;
function authorized(req, url) {
  const header = req.headers.authorization || "";
  if (header.startsWith("Bearer ") && tokenEquals(header.slice(7))) return true;
  if (ALLOW_QUERY_TOKEN && tokenEquals(url.searchParams.get("token"))) {
    if (!warnedQueryToken) {
      warnedQueryToken = true;
      console.warn("WARNING ALLOW_QUERY_TOKEN=1: ?token= auth enabled (deprecated, leaks in logs)");
    }
    return true;
  }
  return false;
}

function json(res, status, body) {
  const data = JSON.stringify(body);
  res.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "content-length": Buffer.byteLength(data),
    "cache-control": "no-store",
  });
  res.end(data);
}

function text(res, status, body) {
  res.writeHead(status, {
    "content-type": "text/plain; charset=utf-8",
    "content-length": Buffer.byteLength(body),
    "cache-control": "no-store",
  });
  res.end(body);
}

async function readBody(req) {
  const chunks = [];
  let total = 0;
  for await (const chunk of req) {
    total += chunk.length;
    if (total > MAX_BODY) throw new Error("body too large");
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}

function latestSnapshot() {
  return db
    .prepare("SELECT * FROM snapshots ORDER BY id DESC LIMIT 1")
    .get();
}

function snapshotRows() {
  return db
    .prepare("SELECT id, filename, size FROM snapshots ORDER BY id DESC")
    .all();
}

function pruneTargets(rows, keep, ids) {
  if (rows.length === 0) return [];
  const latestId = rows[0].id;
  if (Array.isArray(ids)) {
    const wanted = new Set(ids.map(Number).filter(Number.isInteger));
    return rows.filter((row) => wanted.has(row.id) && row.id !== latestId);
  }
  const limit = Math.max(KEEP_MIN, 1, Math.floor(Number(keep)) || 0);
  return rows.slice(limit).filter((row) => row.id !== latestId);
}

function deleteRows(rows) {
  for (const row of rows) {
    try {
      fs.unlinkSync(path.join(SNAP_DIR, row.filename));
    } catch {}
    db.prepare("DELETE FROM snapshots WHERE id = ?").run(row.id);
  }
  return rows.map((row) => row.id);
}

// keep = snapshots to retain (oldest beyond that go); ids = explicit ids.
// The newest snapshot is never deleted and at least KEEP_MIN are kept.
function pruneSnapshots(keep = RETENTION, { ids, dryRun = false } = {}) {
  const rows = snapshotRows();
  const targets = pruneTargets(rows, keep, ids);
  const deleted = dryRun ? targets.map((row) => row.id) : deleteRows(targets);
  return {
    deleted,
    kept: rows.length - deleted.length,
    latest: rows.length ? rows[0].id : null,
  };
}

function freeBytes() {
  try {
    const stat = fs.statfsSync(DATA_DIR);
    return stat.bavail * stat.bsize;
  } catch {
    return Number.POSITIVE_INFINITY;
  }
}

// Free room for one upload by dropping oldest snapshots, never the newest.
function ensureSpace(bytes) {
  const deleted = [];
  while (freeBytes() < bytes) {
    const rows = snapshotRows();
    if (rows.length <= KEEP_MIN) break;
    deleted.push(...deleteRows([rows[rows.length - 1]]));
  }
  return { deleted, free: freeBytes() };
}

function sendFile(res, row) {
  const file = path.join(SNAP_DIR, row.filename);
  if (!fs.existsSync(file)) return json(res, 404, { error: "file missing" });
  res.writeHead(200, {
    "content-type": "application/gzip",
    "content-length": fs.statSync(file).size,
    "content-disposition": `attachment; filename="${row.filename}"`,
    "x-snapshot-id": String(row.id),
    "x-snapshot-sha256": row.sha256,
    "cache-control": "no-store",
  });
  fs.createReadStream(file).pipe(res);
}

function latestWorkspace() {
  return db
    .prepare("SELECT * FROM workspace_snapshots ORDER BY id DESC LIMIT 1")
    .get();
}

function pruneWorkspace() {
  const rows = db
    .prepare("SELECT id, filename FROM workspace_snapshots ORDER BY id DESC")
    .all();
  for (const row of rows.slice(WORKSPACE_RETENTION)) {
    try {
      fs.unlinkSync(path.join(WORKSPACE_DIR, row.filename));
    } catch {}
    db.prepare("DELETE FROM workspace_snapshots WHERE id = ?").run(row.id);
  }
}

function sendWorkspaceFile(res, row) {
  const file = path.join(WORKSPACE_DIR, row.filename);
  if (!fs.existsSync(file)) return json(res, 404, { error: "file missing" });
  res.writeHead(200, {
    "content-type": "application/gzip",
    "content-length": fs.statSync(file).size,
    "content-disposition": `attachment; filename="${row.filename}"`,
    "x-workspace-id": String(row.id),
    "x-workspace-sha256": row.sha256,
    "cache-control": "no-store",
  });
  fs.createReadStream(file).pipe(res);
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, `http://${req.headers.host || "localhost"}`);

  if (req.method === "GET" && url.pathname === "/health") {
    // Liveness only: no snapshot ids/sizes/timestamps/counts (see /snapshots, auth).
    return json(res, 200, { ok: true, service: "opencode-backup" });
  }

  if (!authorized(req, url)) return json(res, 401, { error: "unauthorized" });

  if (req.method === "POST" && url.pathname === "/snapshot") {
    try {
      const body = await readBody(req);
      if (body.length === 0) return json(res, 400, { error: "empty body" });
      const space = ensureSpace(body.length + 64 * 1024);
      if (space.deleted.length) {
        console.log(`pre-upload prune ${space.deleted.join(",")}`);
      }
      if (freeBytes() < body.length) {
        return json(res, 507, {
          error: "insufficient storage",
          needed: body.length,
          free: freeBytes(),
          deleted: space.deleted,
        });
      }
      const stamp = now().replace(/[:.]/g, "-");
      const filename = `opencode-${stamp}.db.gz`;
      const file = path.join(SNAP_DIR, filename);
      fs.writeFileSync(file, body);
      const sha256 = crypto.createHash("sha256").update(body).digest("hex");
      const note = url.searchParams.get("note") || null;
      const info = db
        .prepare(
          "INSERT INTO snapshots (created_at, size, sha256, filename, note) VALUES (?, ?, ?, ?, ?)"
        )
        .run(now(), body.length, sha256, filename, note);
      const pruned = pruneSnapshots(RETENTION);
      console.log(`snapshot ${info.lastInsertRowid} ${filename} ${body.length}b`);
      return json(res, 201, {
        id: Number(info.lastInsertRowid),
        filename,
        size: body.length,
        sha256,
        pruned,
      });
    } catch (error) {
      console.error("snapshot failed", error);
      if (error.code === "ENOSPC") {
        return json(res, 507, { error: "insufficient storage" });
      }
      return json(res, 500, { error: String(error.message || error) });
    }
  }

  if (req.method === "GET" && url.pathname === "/snapshots") {
    const rows = db
      .prepare(
        "SELECT id, created_at, size, sha256, note FROM snapshots ORDER BY id DESC LIMIT 200"
      )
      .all();
    return json(res, 200, { snapshots: rows });
  }

  if (req.method === "GET" && url.pathname === "/snapshot/latest") {
    const row = latestSnapshot();
    if (!row) return json(res, 404, { error: "no snapshots" });
    return sendFile(res, row);
  }

  const match = url.pathname.match(/^\/snapshot\/(\d+)$/);
  if (req.method === "GET" && match) {
    const row = db
      .prepare("SELECT * FROM snapshots WHERE id = ?")
      .get(Number(match[1]));
    if (!row) return json(res, 404, { error: "not found" });
    return sendFile(res, row);
  }

  if (req.method === "DELETE" && match) {
    const id = Number(match[1]);
    const row = db.prepare("SELECT * FROM snapshots WHERE id = ?").get(id);
    if (!row) return json(res, 404, { error: "not found" });
    const latest = latestSnapshot();
    if (latest && latest.id === id) {
      return json(res, 409, { error: "refusing to delete latest snapshot" });
    }
    deleteRows([row]);
    console.log(`snapshot ${id} deleted`);
    return json(res, 200, { ok: true, id, deleted: [id] });
  }

  // Admin prune: POST /admin/prune?keep=N&dry_run=1 or JSON
  // {"keep":N,"dry_run":true,"ids":[1,2]}. Never touches workspace snapshots.
  if (req.method === "POST" && url.pathname === "/admin/prune") {
    try {
      const raw = await readBody(req);
      const payload = raw.length ? JSON.parse(raw.toString("utf8") || "{}") : {};
      const keepParam = url.searchParams.get("keep");
      const hasKeep = keepParam !== null || payload.keep !== undefined;
      const keep = keepParam !== null ? Number(keepParam) : Number(payload.keep);
      if (hasKeep && (!Number.isFinite(keep) || keep < 0)) {
        return json(res, 400, { error: "keep must be a non-negative number" });
      }
      const ids = Array.isArray(payload.ids) ? payload.ids : undefined;
      const dryRun =
        url.searchParams.get("dry_run") === "1" || payload.dry_run === true;
      const result = pruneSnapshots(hasKeep ? keep : RETENTION, { ids, dryRun });
      console.log(
        `admin prune keep=${hasKeep ? keep : RETENTION} dry_run=${dryRun} deleted=${result.deleted.length}`
      );
      return json(res, 200, {
        ok: true,
        dry_run: dryRun,
        keep: hasKeep ? Math.max(KEEP_MIN, 1, Math.floor(keep)) : RETENTION,
        ...result,
      });
    } catch (error) {
      return json(res, 400, { error: String(error.message || error) });
    }
  }

  if (req.method === "POST" && url.pathname === "/workspace") {
    try {
      const body = await readBody(req);
      if (body.length === 0) return json(res, 400, { error: "empty body" });
      const stamp = now().replace(/[:.]/g, "-");
      const filename = `workspace-${stamp}.tar.gz`;
      const file = path.join(WORKSPACE_DIR, filename);
      fs.writeFileSync(file, body);
      const sha256 = crypto.createHash("sha256").update(body).digest("hex");
      const note = url.searchParams.get("note") || null;
      const info = db
        .prepare(
          "INSERT INTO workspace_snapshots (created_at, size, sha256, filename, note) VALUES (?, ?, ?, ?, ?)"
        )
        .run(now(), body.length, sha256, filename, note);
      pruneWorkspace();
      console.log(`workspace ${info.lastInsertRowid} ${filename} ${body.length}b`);
      return json(res, 201, {
        id: Number(info.lastInsertRowid),
        filename,
        size: body.length,
        sha256,
      });
    } catch (error) {
      console.error("workspace upload failed", error);
      return json(res, 500, { error: String(error.message || error) });
    }
  }

  if (req.method === "GET" && url.pathname === "/workspace/snapshots") {
    const rows = db
      .prepare(
        "SELECT id, created_at, size, sha256, note FROM workspace_snapshots ORDER BY id DESC LIMIT 500"
      )
      .all();
    return json(res, 200, { snapshots: rows });
  }

  if (req.method === "GET" && url.pathname === "/workspace/latest") {
    const row = latestWorkspace();
    if (!row) return json(res, 404, { error: "no workspace snapshots" });
    return sendWorkspaceFile(res, row);
  }

  const wsMatch = url.pathname.match(/^\/workspace\/(\d+)$/);
  if (req.method === "GET" && wsMatch) {
    const row = db
      .prepare("SELECT * FROM workspace_snapshots WHERE id = ?")
      .get(Number(wsMatch[1]));
    if (!row) return json(res, 404, { error: "not found" });
    return sendWorkspaceFile(res, row);
  }

  if (req.method === "DELETE" && wsMatch) {
    const id = Number(wsMatch[1]);
    const row = db
      .prepare("SELECT * FROM workspace_snapshots WHERE id = ?")
      .get(id);
    if (!row) return json(res, 404, { error: "not found" });
    const latest = latestWorkspace();
    if (latest && latest.id === id) {
      return json(res, 409, { error: "refusing to delete latest workspace snapshot" });
    }
    try {
      fs.unlinkSync(path.join(WORKSPACE_DIR, row.filename));
    } catch {}
    db.prepare("DELETE FROM workspace_snapshots WHERE id = ?").run(id);
    return json(res, 200, { ok: true, id });
  }

  if (req.method === "POST" && url.pathname === "/link") {
    try {
      const body = await readBody(req);
      const payload = JSON.parse(body.toString("utf8") || "{}");
      const normalized = normalizeLinkPayload(payload);
      if (!normalized) {
        return json(res, 400, { error: "valid http(s) url required" });
      }
      const previousRow = db.prepare("SELECT value FROM kv WHERE key = 'link'").get();
      const previous = previousRow ? normalizeLinkPayload(previousRow.value) : null;
      const same =
        previous && previous.url === normalized.url && previous.kind === normalized.kind;
      normalized.created_at =
        (same && previous.created_at) ||
        normalized.created_at ||
        now();
      if (normalized.kind === "pairing" && !normalized.expires_at) {
        normalized.expires_at = new Date(Date.now() + 5 * 60 * 1000).toISOString();
      }
      const stamp = now();
      db.prepare(
        "INSERT INTO kv (key, value, updated_at) VALUES ('link', ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at"
      ).run(JSON.stringify(normalized), stamp);
      console.log(`link updated kind=${normalized.kind} one_time=${normalized.one_time}`);
      return json(res, 200, { ok: true, ...normalized, updated_at: stamp });
    } catch (error) {
      return json(res, 400, { error: String(error.message || error) });
    }
  }

  if (req.method === "GET" && url.pathname === "/link") {
    const row = db.prepare("SELECT value, updated_at FROM kv WHERE key = 'link'").get();
    if (!row) return json(res, 404, { error: "no link stored" });
    const normalized = normalizeLinkPayload(row.value);
    if (!normalized) return json(res, 500, { error: "invalid link" });
    // Legacy values have no created_at; updated_at is the best available stamp.
    normalized.created_at = normalized.created_at || row.updated_at;
    if (url.searchParams.get("redirect") === "1") {
      res.writeHead(302, { location: normalized.url, "cache-control": "no-store" });
      return res.end();
    }
    return json(res, 200, { ...normalized, updated_at: row.updated_at });
  }

  if (req.method === "GET" && url.pathname === "/") {
    const latest = latestSnapshot();
    return text(
      res,
      200,
      [
        "opencode-backup",
        `snapshots: ${db.prepare("SELECT count(*) c FROM snapshots").get().c}`,
        latest
          ? `latest: #${latest.id} ${latest.created_at} ${latest.size} bytes`
          : "latest: none",
      ].join("\n")
    );
  }

  if (req.method === "POST" && url.pathname.startsWith("/artifact/")) {
    try {
      const name = url.pathname.slice("/artifact/".length);
      if (!/^[a-zA-Z0-9._-]+$/.test(name)) {
        return json(res, 400, { error: "invalid artifact name" });
      }
      const body = await readBody(req);
      fs.writeFileSync(path.join(ART_DIR, name), body);
      db.prepare(
        "INSERT INTO kv (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at"
      ).run(`artifact:${name}`, String(body.length), now());
      console.log(`artifact ${name} ${body.length}b`);
      return json(res, 201, { name, size: body.length });
    } catch (error) {
      return json(res, 500, { error: String(error.message || error) });
    }
  }

  if (req.method === "GET" && url.pathname.startsWith("/artifact/")) {
    const name = url.pathname.slice("/artifact/".length);
    if (!/^[a-zA-Z0-9._-]+$/.test(name)) {
      return json(res, 400, { error: "invalid artifact name" });
    }
    const file = path.join(ART_DIR, name);
    if (!fs.existsSync(file)) return json(res, 404, { error: "not found" });
    res.writeHead(200, {
      "content-type": "text/plain; charset=utf-8",
      "content-length": fs.statSync(file).size,
      "cache-control": "no-store",
    });
    return fs.createReadStream(file).pipe(res);
  }

  if (req.method === "GET" && url.pathname === "/artifacts") {
    const rows = db
      .prepare("SELECT key, value, updated_at FROM kv WHERE key LIKE 'artifact:%'")
      .all();
    return json(res, 200, { artifacts: rows });
  }

  return json(res, 404, { error: "not found" });
});

const isMain = Boolean(process.argv[1]) &&
  import.meta.url === pathToFileURL(process.argv[1]).href;

if (isMain) {
  const boot = pruneSnapshots(RETENTION);
  if (boot.deleted.length) {
    console.log(`pruned ${boot.deleted.length} snapshots at boot (${boot.deleted.join(",")})`);
  }
  server.listen(PORT, "0.0.0.0", () => {
    console.log(`opencode-backup listening on :${PORT}, data=${DATA_DIR}`);
  });
}

export { server, pruneSnapshots, ensureSpace };
