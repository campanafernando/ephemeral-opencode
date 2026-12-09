#!/usr/bin/env node
// Restore the newest snapshot from the backup service.
// Supports both full tar.gz snapshots and legacy DB-only .db.gz snapshots.
// Run this ONLY while OpenCode is stopped (the guard refuses otherwise).

import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";
import { execFileSync } from "node:child_process";

const ROOT = process.env.RESTORE_ROOT || "/root";
const DATA = process.env.OPENCODE_DATA_DIR || path.join(ROOT, ".local/share/opencode");
const DB = path.join(DATA, "opencode.db");
const TOKEN_FILE = path.join(ROOT, ".opencode-backup-token");
const BACKUP_URL = process.env.BACKUP_URL || "http://opencode-backup:8080";
const TOKEN = process.env.BACKUP_TOKEN || (fs.existsSync(TOKEN_FILE) ? fs.readFileSync(TOKEN_FILE, "utf8").trim() : "");

if (!TOKEN) throw new Error("BACKUP_TOKEN is not set");

if (!process.env.OPENCODE_DATA_DIR && process.env.FORCE !== "1") {
  try {
    execFileSync("opencode", ["service", "status"], { stdio: "ignore", timeout: 10000 });
    throw new Error("OpenCode service is running; stop it first or set FORCE=1");
  } catch (error) {
    if (String(error.message).includes("stop it first")) throw error;
  }
}

const res = await fetch(`${BACKUP_URL}/snapshot/latest`, {
  headers: { authorization: `Bearer ${TOKEN}` },
});
if (!res.ok) throw new Error(`download failed: ${res.status} ${await res.text()}`);
const gz = Buffer.from(await res.arrayBuffer());
const raw = zlib.gunzipSync(gz);

fs.mkdirSync(DATA, { recursive: true });
for (const suffix of ["-wal", "-shm"]) {
  try {
    fs.unlinkSync(DB + suffix);
  } catch {}
}

const isTar = raw.length > 262 && raw.subarray(257, 262).toString("utf8") === "ustar";
if (isTar) {
  const tmp = "/tmp/opencode-restore.tar.gz";
  fs.writeFileSync(tmp, gz);
  execFileSync("tar", ["-xzf", tmp, "-C", ROOT], { stdio: "ignore" });
  fs.rmSync(tmp, { force: true });
  console.log(`restored full snapshot ${res.headers.get("x-snapshot-id")} into ${ROOT}`);
} else {
  fs.writeFileSync(DB, raw);
  console.log(`restored DB-only snapshot ${res.headers.get("x-snapshot-id")} into ${DB}`);
}
