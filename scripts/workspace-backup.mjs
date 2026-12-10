#!/usr/bin/env node
// State-only workspace backup for the configured workspace root.
// Captures git state (manifest, diffs, untracked files, stashes, refs) without
// copying .git or tracked binaries. Designed to be small and safe.

import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const ROOT = process.env.WORKSPACE_ROOT || "/root/workspace";
const BACKUP_URL = (process.env.BACKUP_URL || "http://opencode-backup:8080").replace(/\/$/, "");
const TOKEN_FILE = "/root/.opencode-backup-token";
const TOKEN = process.env.BACKUP_TOKEN || (fs.existsSync(TOKEN_FILE) ? fs.readFileSync(TOKEN_FILE, "utf8").trim() : "");
const LOG = "/root/.local/share/opencode/log/workspace-backup.log";
const MAX_STATE_BYTES = Number(process.env.WORKSPACE_MAX_BYTES || 100 * 1024 * 1024);
const MAX_UNTRACKED_BYTES = Number(process.env.WORKSPACE_MAX_UNTRACKED_BYTES || 10 * 1024 * 1024);
const MAX_PATCH_BYTES = Number(process.env.WORKSPACE_MAX_PATCH_BYTES || 2 * 1024 * 1024);

const SENSITIVE = [
  /(^|\/)\.env(\.|$)/i,
  /(^|\/)id_(rsa|ed25519|ecdsa)(\.|$)/i,
  /\.(pem|key|p12|pfx|jks|keystore)$/i,
  /(^|\/)(credentials|secrets?|tokens?)(\.|$)/i,
  /(^|\/)\.opencode-backup-token$/,
  /(^|\/)hosts\.yml$/,
];
const HEAVY = [
  /(^|\/)(node_modules|\.venv|venv|dist|build|target|\.next|__pycache__|\.cache|\.git)(\/|$)/i,
  /\.(zip|tar|tgz|gz|7z|rar|iso|mp4|mov|avi|mkv|pdf|png|jpe?g|gif|webp|woff2?|ttf|otf|so|dll|exe|bin)$/i,
];
const SECRET_PATTERNS = [
  /AKIA[0-9A-Z]{16}/g,
  /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----/g,
  /gh[pousr]_[A-Za-z0-9_]{20,}/g,
  /xox[baprs]-[A-Za-z0-9-]{10,}/g,
];

function log(line) {
  const msg = `[${new Date().toISOString()}] ${line}`;
  try {
    fs.mkdirSync(path.dirname(LOG), { recursive: true });
    fs.appendFileSync(LOG, msg + "\n");
  } catch {}
  console.log(msg);
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function errLabel(error) {
  const code = error?.cause?.code;
  return `${error?.name || "Error"}${code ? ` (${code})` : ""}: ${error?.message || error}`;
}

async function fetchBounded(url, options, timeoutMs) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

// Bounded cold-wake probe: a sleeping backup service may refuse the first
// connections while it wakes, so retry GET /health before uploading.
async function wakeProbe() {
  const delays = [2000, 4000, 8000, 8000];
  for (let attempt = 1; attempt <= delays.length + 1; attempt++) {
    try {
      const res = await fetchBounded(`${BACKUP_URL}/health`, { method: "GET" }, 5000);
      if (res.ok) {
        if (attempt > 1) log(`backup wake probe ok on attempt ${attempt}`);
        return true;
      }
      log(`backup wake probe attempt ${attempt}: HTTP ${res.status}`);
    } catch (error) {
      log(`backup wake probe attempt ${attempt}: ${errLabel(error)}`);
    }
    if (attempt <= delays.length) await sleep(delays[attempt - 1]);
  }
  log("backup wake probe exhausted; attempting upload anyway");
  return false;
}

function run(cmd, args, cwd) {
  try {
    return execFileSync(cmd, args, {
      cwd,
      encoding: "utf8",
      timeout: 30000,
      maxBuffer: 8 * 1024 * 1024,
      stdio: ["ignore", "pipe", "ignore"],
    }).trim();
  } catch {
    return "";
  }
}

function isSensitive(rel) {
  return SENSITIVE.some((re) => re.test(rel));
}

function isHeavy(rel) {
  return HEAVY.some((re) => re.test(rel));
}

function redact(text) {
  let out = text;
  for (const re of SECRET_PATTERNS) out = out.replace(re, "[REDACTED]");
  return out;
}

function listRepos() {
  const out = execFileSync(
    "find",
    [ROOT, "-maxdepth", "4", "-type", "d", "-name", ".git"],
    { encoding: "utf8", timeout: 30000 }
  );
  return out
    .split("\n")
    .map((p) => p.trim())
    .filter(Boolean)
    .map((p) => path.dirname(p))
    .sort();
}

function relSlug(repo) {
  return path.relative(ROOT, repo).replaceAll(path.sep, "__") || "root";
}

function repoState(repo, stage) {
  const slug = relSlug(repo);
  const dir = path.join(stage, "repos", slug);
  fs.mkdirSync(dir, { recursive: true });

  const meta = {
    path: path.relative(ROOT, repo),
    remote: run("git", ["remote", "get-url", "origin"], repo),
    branch: run("git", ["rev-parse", "--abbrev-ref", "HEAD"], repo),
    head: run("git", ["rev-parse", "HEAD"], repo),
    upstream: run("git", ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], repo),
    aheadBehind: run("git", ["rev-list", "--left-right", "--count", "@{u}...HEAD"], repo),
    status: run("git", ["status", "--porcelain"], repo).split("\n").filter(Boolean).slice(0, 500),
    stashes: run("git", ["stash", "list"], repo).split("\n").filter(Boolean).slice(0, 100),
    refs: run("git", ["for-each-ref", "--format=%(refname) %(objectname)", "refs/heads", "refs/tags"], repo)
      .split("\n")
      .filter(Boolean)
      .slice(0, 500),
  };
  fs.writeFileSync(path.join(dir, "meta.json"), JSON.stringify(meta, null, 2) + "\n");

  let patchBytes = 0;
  for (const [name, args] of [
    ["tracked.patch", ["diff", "--binary", "--no-color"]],
    ["staged.patch", ["diff", "--cached", "--binary", "--no-color"]],
  ]) {
    const patch = redact(run("git", args, repo));
    if (patch) {
      const buf = Buffer.from(patch + "\n");
      if (buf.length <= MAX_PATCH_BYTES) {
        fs.writeFileSync(path.join(dir, name), buf);
        patchBytes += buf.length;
      } else {
        fs.writeFileSync(path.join(dir, name + ".too-large"), `${buf.length} bytes skipped\n`);
      }
    }
  }

  const untracked = run("git", ["ls-files", "--others", "--exclude-standard", "-z"], repo)
    .split("\0")
    .filter(Boolean);
  let untrackedBytes = 0;
  const skipped = [];
  for (const rel of untracked) {
    if (isSensitive(rel) || isHeavy(rel)) {
      skipped.push(rel);
      continue;
    }
    const src = path.join(repo, rel);
    let stat;
    try {
      stat = fs.statSync(src);
    } catch {
      continue;
    }
    if (!stat.isFile()) continue;
    if (stat.size > 1024 * 1024) {
      skipped.push(`${rel} (>1MB)`);
      continue;
    }
    if (untrackedBytes + stat.size > MAX_UNTRACKED_BYTES) {
      skipped.push(`${rel} (quota)`);
      continue;
    }
    const dst = path.join(dir, "untracked", rel);
    fs.mkdirSync(path.dirname(dst), { recursive: true });
    fs.copyFileSync(src, dst);
    untrackedBytes += stat.size;
  }
  if (skipped.length) {
    fs.writeFileSync(path.join(dir, "skipped.txt"), skipped.join("\n") + "\n");
  }

  return {
    slug,
    meta,
    patchBytes,
    untrackedBytes,
    untrackedCount: untracked.length - skipped.length,
    skipped: skipped.length,
  };
}

async function main() {
  if (!TOKEN) throw new Error("BACKUP_TOKEN is not set");
  if (!fs.existsSync(ROOT)) throw new Error(`workspace root not found: ${ROOT}`);

  const stamp = new Date().toISOString().replace(/[:.]/g, "-");
  const tmp = fs.mkdtempSync("/tmp/workspace-state-");
  const stage = path.join(tmp, "workspace-state");
  fs.mkdirSync(stage, { recursive: true });

  const repos = listRepos();
  const summary = [];
  for (const repo of repos) {
    try {
      summary.push(repoState(repo, stage));
    } catch (error) {
      summary.push({ path: path.relative(ROOT, repo), error: String(error.message || error) });
    }
  }

  const manifest = {
    schema: "workspace-state/v1",
    created_at: new Date().toISOString(),
    workspace_root: ROOT,
    git_version: run("git", ["--version"], ROOT),
    repo_count: repos.length,
    repos: summary,
    excluded: {
      sensitive: SENSITIVE.map(String),
      heavy: HEAVY.map(String),
      note: "State-only: .git and tracked binaries are not copied; GitHub is the source of truth.",
    },
  };
  fs.writeFileSync(path.join(stage, "manifest.json"), JSON.stringify(manifest, null, 2) + "\n");
  fs.writeFileSync(
    path.join(stage, "README.md"),
    [
      "# Workspace state backup",
      "",
      "This is a state-only snapshot. It contains:",
      "- manifest.json with remotes, branches, HEAD, upstream, ahead/behind, status, stashes and refs",
      "- tracked/staged patches for uncommitted changes",
      "- small untracked text files (sensitive/heavy files excluded)",
      "",
      "Restore: clone each repo from its remote, checkout the recorded branch/HEAD,",
      "apply the patches, then copy the untracked files. Never restore secrets blindly.",
    ].join("\n") + "\n"
  );

  const tarPath = path.join(tmp, "workspace-state.tar.gz");
  execFileSync("tar", ["-czf", tarPath, "-C", stage, "."], { stdio: "ignore" });
  const gz = fs.readFileSync(tarPath);
  if (gz.length > MAX_STATE_BYTES) {
    throw new Error(`state archive too large: ${gz.length} > ${MAX_STATE_BYTES}`);
  }
  const sha256 = crypto.createHash("sha256").update(gz).digest("hex");

  // Same stamp/body across retries: a retry re-sends the identical snapshot.
  const uploadUrl = `${BACKUP_URL}/workspace?note=state-only&created=${encodeURIComponent(stamp)}`;
  await wakeProbe();
  let uploaded = null;
  let lastError = null;
  for (let attempt = 1; attempt <= 3; attempt++) {
    try {
      const res = await fetchBounded(
        uploadUrl,
        {
          method: "POST",
          headers: {
            authorization: `Bearer ${TOKEN}`,
            "content-type": "application/gzip",
          },
          body: gz,
        },
        30000
      );
      if (!res.ok) {
        const text = (await res.text()).slice(0, 200);
        // 4xx (except 408/429) will not heal by retrying; surface immediately.
        if (res.status >= 400 && res.status < 500 && res.status !== 408 && res.status !== 429) {
          const fatal = new Error(`upload failed: ${res.status} ${text}`);
          fatal.retryable = false;
          throw fatal;
        }
        throw new Error(`HTTP ${res.status} ${text}`);
      }
      uploaded = await res.json();
      break;
    } catch (error) {
      lastError = error;
      if (attempt === 3 || error.retryable === false) break;
      const delay = [2000, 4000][attempt - 1];
      log(`upload attempt ${attempt} failed (${errLabel(error)}); retrying in ${delay}ms (stamp=${stamp})`);
      await sleep(delay);
    }
  }
  if (!uploaded) throw new Error(`upload failed after 3 attempts: ${lastError?.message || lastError}`);
  log(`workspace state ${uploaded.id} uploaded (${gz.length} bytes, ${repos.length} repos, sha256=${sha256})`);
  console.log(JSON.stringify({ ...uploaded, sha256, repos: repos.length, bytes: gz.length }));

  fs.rmSync(tmp, { recursive: true, force: true });
}

main().catch((error) => {
  log(`ERROR ${error.stack || error}`);
  try {
    // best effort cleanup of the most recent temp dir
    for (const name of fs.readdirSync("/tmp")) {
      if (name.startsWith("workspace-state-")) {
        fs.rmSync(path.join("/tmp", name), { recursive: true, force: true });
      }
    }
  } catch {}
  process.exit(1);
});
