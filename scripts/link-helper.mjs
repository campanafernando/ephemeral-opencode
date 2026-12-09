#!/usr/bin/env node
// Local helper: mint a fresh one-time OpenCode pairing link on demand.
// Listens on the Railway private network so the backup service can proxy it.

import http from "node:http";
import fs from "node:fs";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const PORT = Number(process.env.LINK_HELPER_PORT || 8787);
const TOKEN = process.env.BACKUP_TOKEN || "";
// Legacy ?token= auth is OFF by default (tokens in URLs leak via logs/history).
// Set ALLOW_QUERY_TOKEN=1 only temporarily during a caller migration.
const ALLOW_QUERY_TOKEN = process.env.ALLOW_QUERY_TOKEN === "1";
const LOG = "/root/.local/share/opencode/log/link-helper.log";

function log(line) {
  const msg = `[${new Date().toISOString()}] ${line}`;
  try {
    fs.appendFileSync(LOG, msg + "\n");
  } catch {}
  console.log(msg);
}

if (!TOKEN) {
  log("BACKUP_TOKEN missing");
  process.exit(1);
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
      log("WARNING ALLOW_QUERY_TOKEN=1: ?token= auth enabled (deprecated, leaks in logs)");
    }
    return true;
  }
  return false;
}

function baseUrl() {
  const info = JSON.parse(
    execFileSync("opencode", ["api", "get", "/api/info"], {
      encoding: "utf8",
      timeout: 20000,
    })
  );
  const base = (info.urls || []).find((u) => u.startsWith("https://"));
  if (!base) throw new Error("no https tunnel URL in /api/info");
  return base.replace(/\/+$/, "");
}

function serverInfo() {
  return {
    base_url: baseUrl(),
    one_time: false,
    created_at: new Date().toISOString(),
  };
}

function newLink() {
  const base = baseUrl();
  const pair = JSON.parse(
    execFileSync("opencode", ["api", "post", "/api/pair"], {
      encoding: "utf8",
      timeout: 20000,
    })
  );
  if (!pair.code) throw new Error("no pairing code returned");

  const expiresIn = Number(pair.expires_in) || 300;
  const createdAt = new Date();
  return {
    url: `${base}/auth/connect/${pair.code}`,
    base_url: base,
    code: pair.code,
    expires_in: expiresIn,
    expires_at: new Date(createdAt.getTime() + expiresIn * 1000).toISOString(),
    created_at: createdAt.toISOString(),
    one_time: true,
  };
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url, `http://${req.headers.host || "localhost"}`);

  if (req.method === "GET" && url.pathname === "/health") {
    return json(res, 200, { ok: true, service: "opencode-link-helper" });
  }

  if (!authorized(req, url)) return json(res, 401, { error: "unauthorized" });

  if (req.method === "GET" && url.pathname === "/server-info") {
    try {
      log("server-info requested");
      return json(res, 200, serverInfo());
    } catch (error) {
      log(`ERROR ${error.stack || error}`);
      return json(res, 500, { error: String(error.message || error) });
    }
  }

  if (req.method === "POST" && url.pathname === "/new-link") {
    try {
      const link = newLink();
      log(`pairing code minted (expires_in=${link.expires_in}s)`);
      return json(res, 200, link);
    } catch (error) {
      log(`ERROR ${error.stack || error}`);
      return json(res, 500, { error: String(error.message || error) });
    }
  }

  return json(res, 404, { error: "not found" });
});

server.listen(PORT, "0.0.0.0", () => {
  log(`link-helper listening on :${PORT}`);
});
