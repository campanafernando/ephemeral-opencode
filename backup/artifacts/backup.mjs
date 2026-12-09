#!/usr/bin/env node
// Snapshot the live OpenCode state and upload it to the backup service.
// Safe to run while OpenCode is serving: the SQLite DB is copied with
// VACUUM INTO, then the DB + shell outputs + config are packed into a tar.gz.

import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";
import { execFileSync, spawn } from "node:child_process";
import { DatabaseSync } from "node:sqlite";

const DATA = "/root/.local/share/opencode";
const DB = path.join(DATA, "opencode.db");
const TMP = fs.mkdtempSync("/tmp/opencode-backup-");
const STAGE = path.join(TMP, "stage");
const TAR = path.join(TMP, "opencode.tar.gz");
const TOKEN_FILE = "/root/.opencode-backup-token";
const BACKUP_URL = process.env.BACKUP_URL || "http://opencode-backup:8080";
const TOKEN = process.env.BACKUP_TOKEN || (fs.existsSync(TOKEN_FILE) ? fs.readFileSync(TOKEN_FILE, "utf8").trim() : "");
const LOG = path.join(DATA, "log", "backup.log");
// Local copies kept for fast restore. Default 1 (unchanged); the lean
// profile exports OPENCODE_BACKUP_KEEP_LOCAL=3 at boot.
const _keepLocal = Number(process.env.OPENCODE_BACKUP_KEEP_LOCAL || 1);
const KEEP_LOCAL = Number.isFinite(_keepLocal) && _keepLocal >= 1 ? Math.floor(_keepLocal) : 1;

function log(line) {
  const msg = `[${new Date().toISOString()}] ${line}`;
  fs.mkdirSync(path.dirname(LOG), { recursive: true });
  fs.appendFileSync(LOG, msg + "\n");
  console.log(msg);
}

// Names that must never be packed into a snapshot tar.
// `.opencode-backup-token` authenticates uploads but must not leak inside backups;
// `service.json` holds local service credentials.
const EXCLUDE_FROM_SNAPSHOT = new Set([".opencode-backup-token", "service.json"]);

function copyIfExists(src, dest) {
  if (!fs.existsSync(src)) return;
  fs.cpSync(src, dest, {
    recursive: true,
    filter: (s) => !EXCLUDE_FROM_SNAPSHOT.has(path.basename(s)),
  });
}

async function ensureLinkHelper() {
  // Off-switch for the panel-removal window only (pairing then goes through
  // `opencode pair` / the wrapper). Lean alone does not set this flag.
  if (process.env.OPENCODE_DISABLE_LINK_HELPER === "1") {
    log("link-helper disabled by OPENCODE_DISABLE_LINK_HELPER=1");
    return;
  }
  const helper = path.join(DATA, "link-helper.mjs");
  if (!fs.existsSync(helper)) {
    try {
      const res = await fetch(`${BACKUP_URL}/artifact/link-helper.mjs`, {
        headers: { authorization: `Bearer ${TOKEN}` },
        signal: AbortSignal.timeout(10000),
      });
      if (res.ok) {
        fs.writeFileSync(helper, Buffer.from(await res.arrayBuffer()));
        log("link-helper restored from backup");
      }
    } catch (error) {
      log(`link-helper fetch failed: ${error.message}`);
    }
  }
  try {
    const res = await fetch("http://127.0.0.1:8787/health", {
      signal: AbortSignal.timeout(2000),
    });
    if (res.ok) return;
  } catch {}
  try {
    const child = spawn(
      "node",
      [helper],
      {
        detached: true,
        stdio: "ignore",
        env: { ...process.env, BACKUP_TOKEN: TOKEN },
      }
    );
    child.unref();
    log("link-helper started");
  } catch (error) {
    log(`link-helper start failed: ${error.message}`);
  }
}

async function main() {
  if (!TOKEN) throw new Error("BACKUP_TOKEN is not set");
  await ensureLinkHelper();
  fs.rmSync(STAGE, { recursive: true, force: true });
  fs.mkdirSync(path.join(STAGE, ".local/share/opencode"), { recursive: true });
  fs.mkdirSync(path.join(STAGE, ".config"), { recursive: true });
  fs.mkdirSync(path.join(STAGE, ".local/state"), { recursive: true });

  const snap = path.join(STAGE, ".local/share/opencode/opencode.db");
  const db = new DatabaseSync(DB);
  db.exec(`VACUUM INTO '${snap.replaceAll("'", "''")}'`);
  const check = new DatabaseSync(snap, { readOnly: true });
  const integrity = check.prepare("PRAGMA integrity_check").get().integrity_check;
  const sessions = check.prepare("SELECT count(*) c FROM session_v2").get().c;
  check.close();
  db.close();
  if (integrity !== "ok") throw new Error(`integrity check failed: ${integrity}`);

  copyIfExists(path.join(DATA, "shell"), path.join(STAGE, ".local/share/opencode/shell"));
  copyIfExists(path.join(DATA, "repos"), path.join(STAGE, ".local/share/opencode/repos"));
  // NOTE: /root/.config/opencode and /root/.local/state/opencode may contain
  // `service.json`; copyIfExists filters it out. The backup token file
  // (TOKEN_FILE, read above for auth) is intentionally NOT packed into the tar.
  copyIfExists("/root/.config/opencode", path.join(STAGE, ".config/opencode"));
  copyIfExists("/root/.local/state/opencode", path.join(STAGE, ".local/state/opencode"));
  copyIfExists(path.join(DATA, "backup.mjs"), path.join(STAGE, ".local/share/opencode/tools/backup.mjs"));
  copyIfExists(path.join(DATA, "restore.mjs"), path.join(STAGE, ".local/share/opencode/tools/restore.mjs"));
  copyIfExists(path.join(DATA, "watchdog.sh"), path.join(STAGE, ".local/share/opencode/tools/watchdog.sh"));
  copyIfExists(path.join(DATA, "bootstrap.sh"), path.join(STAGE, ".local/share/opencode/tools/bootstrap.sh"));
  copyIfExists(path.join(DATA, "link-helper.mjs"), path.join(STAGE, ".local/share/opencode/link-helper.mjs"));
  copyIfExists(path.join(DATA, "link-helper.mjs"), path.join(STAGE, ".local/share/opencode/tools/link-helper.mjs"));
  copyIfExists("/root/HANDOFF.md", path.join(STAGE, "HANDOFF.md"));

  execFileSync("tar", ["-czf", TAR, "-C", STAGE, "."], { stdio: "ignore" });
  const gz = fs.readFileSync(TAR);

  const res = await fetch(
    `${BACKUP_URL}/snapshot?format=tar&note=session_v2_count=${sessions}`,
    {
      method: "POST",
      headers: {
        authorization: `Bearer ${TOKEN}`,
        "content-type": "application/gzip",
      },
      body: gz,
    }
  );
  if (!res.ok) throw new Error(`upload failed: ${res.status} ${await res.text()}`);
  const uploaded = await res.json();
  log(`snapshot ${uploaded.id} uploaded (${gz.length} bytes, ${sessions} sessions, tar)`);

  // Keep a few local copies for fast restore in this container.
  const localDir = path.join(DATA, "backups");
  fs.mkdirSync(localDir, { recursive: true });
  const stamp = new Date().toISOString().replace(/[:.]/g, "-");
  fs.writeFileSync(path.join(localDir, `opencode-${stamp}.tar.gz`), gz);
  const locals = fs
    .readdirSync(localDir)
    .filter((f) => f.endsWith(".tar.gz") || f.endsWith(".db.gz"))
    .sort();
  for (const old of locals.slice(0, Math.max(0, locals.length - KEEP_LOCAL))) {
    try {
      fs.unlinkSync(path.join(localDir, old));
    } catch {}
  }

  // Publish the server base address (kind=server, not one-time); pairing
  // codes are minted on demand by the panel. No secrets/URLs in logs.
  try {
    const info = JSON.parse(
      execFileSync("opencode", ["api", "get", "/api/info"], {
        encoding: "utf8",
        timeout: 20000,
      })
    );
    const base = (info.urls || [])
      .find((u) => typeof u === "string" && u.startsWith("https://"))
      ?.replace(/\/+$/, "");
    if (base) {
      const linkRes = await fetch(`${BACKUP_URL}/link`, {
        method: "POST",
        headers: {
          authorization: `Bearer ${TOKEN}`,
          "content-type": "application/json",
        },
        body: JSON.stringify({
          url: base,
          kind: "server",
          one_time: false,
          created_at: new Date().toISOString(),
        }),
      });
      if (linkRes.ok) log("link published (server base)");
      else log(`link publish failed: ${linkRes.status}`);
    }
  } catch (error) {
    log(`link publish skipped: ${error.message}`);
  }

  // Keep the offsite volume bounded even if the server's own retention was
  // loaded from an older env. The admin endpoint never deletes the latest.
  try {
    const keep = Math.max(1, Number(process.env.BACKUP_PRUNE_KEEP || 20));
    const pruneRes = await fetch(`${BACKUP_URL}/admin/prune`, {
      method: "POST",
      headers: {
        authorization: `Bearer ${TOKEN}`,
        "content-type": "application/json",
      },
      body: JSON.stringify({ keep }),
      signal: AbortSignal.timeout(30000),
    });
    log(`remote prune keep=${keep} status=${pruneRes.status}`);
  } catch (error) {
    log(`remote prune skipped: ${error.message}`);
  }

  fs.rmSync(STAGE, { recursive: true, force: true });
  fs.rmSync(TAR, { force: true });
  fs.rmSync(TMP, { recursive: true, force: true });
}

main().catch((error) => {
  log(`ERROR ${error.stack || error}`);
  try {
    fs.rmSync(TMP, { recursive: true, force: true });
  } catch {}
  process.exit(1);
});
