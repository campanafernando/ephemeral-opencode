#!/usr/bin/env node
// Read-only OpenCode sessions sidecar (P1b).
//
// The sidecar runs inside the `opencode` container, listens on the private
// network and proxies a strict allowlist of read-only session endpoints to the
// loopback OpenCode server. It never creates sessions, sends prompts, reads
// files or exposes shell/config/credential routes.
//
// Auth:
//   inbound  : Authorization: Bearer $SESSION_BRIDGE_TOKEN
//   upstream : Authorization: Basic opencode:<password from service.json>
//
// No external dependencies. Node >= 22 (global fetch / node:test).

import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { pathToFileURL } from "node:url";

export const SERVICE_NAME = "opencode-session-bridge";
export const VERSION = "0.1.0";

const DEFAULT_HOST = "0.0.0.0";
const DEFAULT_PORT = 8788;
const MAX_BODY_BYTES = 64 * 1024;
const MAX_UPSTREAM_BYTES = 8 * 1024 * 1024;
const MAX_CURSOR_CHARS = 512;
const MAX_PROJECT_ID_CHARS = 256;
const MAX_SESSION_ID_CHARS = 120;
const SESSION_ID_RE = new RegExp(`^ses[A-Za-z0-9_-]{1,${MAX_SESSION_ID_CHARS}}$`);

const REDACTED = "[REDACTED]";
const PEM_RE =
  /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----/gi;
const SECRET_ASSIGNMENT_RE =
  /\b(password|passwd|secret|client[_-]?secret|api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|authorization)\b(\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;]+)/gi;
const AUTH_SCHEME_RE = /\b(Bearer|Basic)[ \t]+[A-Za-z0-9._~+/=-]{4,}/gi;
const TOKEN_PATTERNS = [
  /\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}\b/g,
  /\boc_sk_[A-Za-z0-9_-]{8,}\b/g,
  /\bgh[pousr]_[A-Za-z0-9]{20,}\b/g,
  /\bxox[baprs]-[A-Za-z0-9-]{10,}\b/g,
  /\bAKIA[0-9A-Z]{16}\b/g,
  /\bAIza[0-9A-Za-z_-]{35}\b/g,
];
const EMAIL_RE = /\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b/gi;
const HOME_PATH_RE = /\/(?:root|home)\/[^\s"'`<>{}\[\]]+/g;
const SAFE_VERSION_RE = /^[A-Za-z0-9._+-]{1,64}$/;

const LEVELS = { debug: 10, info: 20, warn: 30, error: 40, silent: 99 };

export class ServiceConfigError extends Error {
  constructor(code) {
    super(code);
    this.name = "ServiceConfigError";
    this.code = code;
  }
}

export class UpstreamError extends Error {
  constructor(kind, status = null) {
    super(kind);
    this.name = "UpstreamError";
    this.kind = kind;
    this.status = status;
  }
}

class ClientError extends Error {
  constructor(status, code) {
    super(code);
    this.name = "ClientError";
    this.status = status;
    this.code = code;
  }
}

function envInt(value, fallback, min, max) {
  const parsed = Number.parseInt(String(value ?? ""), 10);
  if (!Number.isInteger(parsed)) return fallback;
  return Math.min(max, Math.max(min, parsed));
}

export function resolveServicePath(env = process.env) {
  if (env.OPENCODE_SERVICE_JSON) return env.OPENCODE_SERVICE_JSON;
  if (env.XDG_STATE_HOME) {
    return path.join(env.XDG_STATE_HOME, "opencode", "service.json");
  }
  return "/root/.local/state/opencode/service.json";
}

export function createLogger(env = process.env, sink = console) {
  const configured = String(env.SESSION_BRIDGE_LOG_LEVEL || "info").toLowerCase();
  const threshold = LEVELS[configured] ?? LEVELS.info;
  const write = (level, event, fields) => {
    if (LEVELS[level] < threshold) return;
    const record = { ts: new Date().toISOString(), level, event };
    if (fields && typeof fields === "object") {
      for (const [key, value] of Object.entries(fields)) {
        const type = typeof value;
        if (type === "string" || type === "number" || type === "boolean" || value === null) {
          record[key] = value;
        }
      }
    }
    try {
      sink.log(JSON.stringify(record));
    } catch {
      // Logging must never take the sidecar down.
    }
  };
  return {
    debug: (event, fields) => write("debug", event, fields),
    info: (event, fields) => write("info", event, fields),
    warn: (event, fields) => write("warn", event, fields),
    error: (event, fields) => write("error", event, fields),
  };
}

export function safeEqual(left, right) {
  const a = crypto.createHash("sha256").update(String(left)).digest();
  const b = crypto.createHash("sha256").update(String(right)).digest();
  return crypto.timingSafeEqual(a, b);
}

function truncateText(text, maxChars) {
  const limit = Math.max(1, Math.trunc(maxChars));
  const chars = Array.from(text);
  if (chars.length <= limit) return { text, truncated: false };
  return {
    text: chars.slice(0, Math.max(0, limit - 1)).join("") + "\u2026",
    truncated: true,
  };
}

export function sanitizeText(value, maxChars = 2000) {
  let text = typeof value === "string" ? value : "";
  if (!text) return { text: "", truncated: false };

  text = text.replace(PEM_RE, "[REDACTED_PEM]");
  text = text.replace(
    SECRET_ASSIGNMENT_RE,
    (_match, key, separator) => `${key}${separator}${REDACTED}`,
  );
  text = text.replace(AUTH_SCHEME_RE, (_match, scheme) => `${scheme} ${REDACTED}`);
  for (const pattern of TOKEN_PATTERNS) {
    text = text.replace(pattern, "[REDACTED_TOKEN]");
  }
  text = text.replace(EMAIL_RE, "[REDACTED_EMAIL]");
  text = text.replace(HOME_PATH_RE, "[REDACTED_PATH]");
  return truncateText(text, maxChars);
}

function toIso(value) {
  const millis = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(millis) || millis < 0) return null;
  const date = new Date(millis);
  if (Number.isNaN(date.getTime())) return null;
  return date.toISOString();
}

function numericOrNull(value) {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function stringOrNull(value, maxChars = 128) {
  if (typeof value !== "string" || value.length === 0 || value.length > maxChars) return null;
  return value;
}

function normalizeServiceUrl(raw) {
  let parsed;
  try {
    parsed = new URL(raw);
  } catch {
    throw new ServiceConfigError("invalid_service_url");
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new ServiceConfigError("invalid_service_url");
  }
  const host = parsed.hostname.replace(/^\[|\]$/g, "").toLowerCase();
  if (host !== "127.0.0.1" && host !== "::1" && host !== "localhost") {
    throw new ServiceConfigError("non_loopback_service_url");
  }
  parsed.username = "";
  parsed.password = "";
  parsed.search = "";
  parsed.hash = "";
  return parsed.toString().replace(/\/+$/, "");
}

export class ServiceCredentials {
  constructor({ filePath, logger = createLogger({ SESSION_BRIDGE_LOG_LEVEL: "silent" }) }) {
    this.filePath = filePath;
    this.logger = logger;
    this.cached = null;
    this.signature = null;
  }

  invalidate() {
    this.cached = null;
    this.signature = null;
  }

  get() {
    let stat;
    try {
      stat = fs.statSync(this.filePath);
    } catch {
      this.invalidate();
      throw new ServiceConfigError("service_config_missing");
    }
    if (!stat.isFile()) {
      this.invalidate();
      throw new ServiceConfigError("service_config_not_file");
    }

    const signature = `${stat.mtimeMs}:${stat.size}`;
    if (this.cached && this.signature === signature) return this.cached;

    let parsed;
    try {
      parsed = JSON.parse(fs.readFileSync(this.filePath, "utf8"));
    } catch {
      this.invalidate();
      throw new ServiceConfigError("service_config_invalid");
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      this.invalidate();
      throw new ServiceConfigError("service_config_invalid");
    }
    const rawUrl = typeof parsed.url === "string" ? parsed.url.trim() : "";
    const password = typeof parsed.password === "string" ? parsed.password : "";
    if (!rawUrl || !password) {
      this.invalidate();
      throw new ServiceConfigError("service_config_incomplete");
    }

    const credentials = {
      baseUrl: normalizeServiceUrl(rawUrl),
      password,
    };
    this.cached = credentials;
    this.signature = signature;
    return credentials;
  }
}

function basicAuthHeader(password) {
  return `Basic ${Buffer.from(`opencode:${password}`, "utf8").toString("base64")}`;
}

function discardResponse(response) {
  try {
    response.body?.cancel().catch(() => {});
  } catch {
    // Ignore.
  }
}

async function readJsonCapped(response) {
  if (!response.body) throw new UpstreamError("bad_body");
  const reader = response.body.getReader();
  const chunks = [];
  let total = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > MAX_UPSTREAM_BYTES) {
        await reader.cancel().catch(() => {});
        throw new UpstreamError("too_large");
      }
      chunks.push(Buffer.from(value));
    }
  } catch (error) {
    if (error instanceof UpstreamError) throw error;
    throw new UpstreamError("read_failed");
  }
  try {
    return JSON.parse(Buffer.concat(chunks).toString("utf8"));
  } catch {
    throw new UpstreamError("bad_json");
  }
}

export class UpstreamClient {
  constructor({
    credentials,
    timeoutMs = 10_000,
    fetchImpl = globalThis.fetch,
    logger = createLogger({ SESSION_BRIDGE_LOG_LEVEL: "silent" }),
  }) {
    this.credentials = credentials;
    this.timeoutMs = timeoutMs;
    this.fetchImpl = fetchImpl;
    this.logger = logger;
  }

  async getJson(pathAndQuery, { timeoutMs = this.timeoutMs } = {}) {
    let credentials = this.credentials.get();
    let response = await this.#fetch(credentials, pathAndQuery, timeoutMs);

    // Password rotation / service restart: re-read service.json exactly once.
    if (response.status === 401) {
      discardResponse(response);
      this.credentials.invalidate();
      credentials = this.credentials.get();
      response = await this.#fetch(credentials, pathAndQuery, timeoutMs);
    }

    if (response.status === 401) {
      discardResponse(response);
      throw new UpstreamError("auth", 401);
    }
    if (response.status === 404) {
      discardResponse(response);
      throw new UpstreamError("not_found", 404);
    }
    if (!response.ok) {
      discardResponse(response);
      throw new UpstreamError("http", response.status);
    }
    return readJsonCapped(response);
  }

  async #fetch(credentials, pathAndQuery, timeoutMs) {
    const url = new URL(pathAndQuery, `${credentials.baseUrl}/`).toString();
    try {
      return await this.fetchImpl(url, {
        method: "GET",
        headers: {
          accept: "application/json",
          authorization: basicAuthHeader(credentials.password),
        },
        redirect: "error",
        signal: AbortSignal.timeout(timeoutMs),
      });
    } catch {
      throw new UpstreamError("unreachable");
    }
  }
}

function deriveStatus(session) {
  const time = session && typeof session.time === "object" ? session.time : {};
  const busy = numericOrNull(time.busy);
  const idle = numericOrNull(time.idle);
  // Without calling /api/session/active we cannot prove a session is running;
  // only report idle when the last known transition was to idle.
  if (idle !== null && (busy === null || idle >= busy)) return "idle";
  return "unknown";
}

export function mapSession(session, { titleMaxChars = 120 } = {}) {
  if (!session || typeof session !== "object" || Array.isArray(session)) return null;
  const id = stringOrNull(session.id, 160);
  if (!id) return null;
  return {
    id,
    parent_id: stringOrNull(session.parentID, 160),
    project_id: stringOrNull(session.projectID, MAX_PROJECT_ID_CHARS),
    title: sanitizeText(session.title, titleMaxChars).text,
    status: deriveStatus(session),
    outcome: stringOrNull(session.outcome, 32),
    time: {
      created: numericOrNull(session.time?.created),
      updated: numericOrNull(session.time?.updated),
    },
    created_at: toIso(session.time?.created),
    updated_at: toIso(session.time?.updated),
    read_only: true,
    source: "opencode",
  };
}

function mapTokens(tokens) {
  if (!tokens || typeof tokens !== "object" || Array.isArray(tokens)) return null;
  const result = {};
  for (const key of ["input", "output", "reasoning"]) {
    const value = numericOrNull(tokens[key]);
    if (value !== null) result[key] = value;
  }
  if (tokens.cache && typeof tokens.cache === "object" && !Array.isArray(tokens.cache)) {
    const read = numericOrNull(tokens.cache.read);
    const write = numericOrNull(tokens.cache.write);
    if (read !== null) result.cache_read = read;
    if (write !== null) result.cache_write = write;
  }
  return Object.keys(result).length > 0 ? result : null;
}

export function mapSessionDetail(session, options = {}) {
  const base = mapSession(session, options);
  if (!base) return null;
  return {
    ...base,
    cost: numericOrNull(session.cost),
    tokens: mapTokens(session.tokens),
  };
}

function extractMessageText(message) {
  // Only user/assistant text is exposed. System prompts, compaction payloads,
  // shell records and unknown message kinds are deliberately omitted.
  if (message.type === "user" && typeof message.text === "string") {
    return message.text;
  }
  if (message.type === "assistant" && Array.isArray(message.content)) {
    const parts = [];
    for (const part of message.content) {
      if (part && part.type === "text" && typeof part.text === "string") {
        parts.push(part.text);
      }
    }
    return parts.join("\n");
  }
  return "";
}

function countToolParts(message) {
  if (message.type !== "assistant" || !Array.isArray(message.content)) return 0;
  let count = 0;
  for (const part of message.content) {
    if (part && part.type === "tool") count += 1;
  }
  return count;
}

export function mapMessage(message, { maxChars = 2000 } = {}) {
  if (!message || typeof message !== "object" || Array.isArray(message)) return null;
  const role = stringOrNull(message.type, 32) || "unknown";
  const safe = sanitizeText(extractMessageText(message), maxChars);
  return {
    id: stringOrNull(message.id, 160),
    role,
    created_at: toIso(message.time?.created),
    text: safe.text,
    truncated: safe.truncated,
    tool_count: countToolParts(message),
  };
}

function readDataArray(body) {
  if (!body || typeof body !== "object" || !Array.isArray(body.data)) {
    throw new UpstreamError("bad_shape");
  }
  return body.data;
}

function readCursors(body) {
  const cursor = body && typeof body.cursor === "object" ? body.cursor : null;
  return {
    next_cursor: cursor && typeof cursor.next === "string" ? cursor.next : null,
    previous_cursor: cursor && typeof cursor.previous === "string" ? cursor.previous : null,
  };
}

function readLimit(url) {
  const raw = url.searchParams.get("limit");
  if (raw === null || raw === "") return 50;
  if (!/^\d{1,3}$/.test(raw)) throw new ClientError(400, "invalid_limit");
  const limit = Number(raw);
  if (limit < 1 || limit > 100) throw new ClientError(400, "invalid_limit");
  return limit;
}

function readOpaqueParam(url, name, maxChars) {
  const value = url.searchParams.get(name);
  if (value === null || value === "") return null;
  if (value.length > maxChars || /[\u0000-\u001f\u007f]/.test(value)) {
    throw new ClientError(400, `invalid_${name}`);
  }
  return value;
}

function isValidSessionId(id) {
  return typeof id === "string" && SESSION_ID_RE.test(id);
}

function extractBearer(req) {
  const header = req.headers.authorization;
  if (typeof header !== "string") return null;
  const match = /^Bearer[ \t]+(.+)$/i.exec(header.trim());
  if (!match) return null;
  const token = match[1].trim();
  return token.length > 0 ? token : null;
}

function isAuthorized(req, expectedToken) {
  const presented = extractBearer(req);
  if (!presented || !expectedToken) return false;
  return safeEqual(presented, expectedToken);
}

function sendJson(res, status, body, extraHeaders = {}) {
  if (res.headersSent) {
    res.destroy();
    return status;
  }
  const data = JSON.stringify(body);
  res.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "content-length": Buffer.byteLength(data),
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    ...extraHeaders,
  });
  res.end(data);
  return status;
}

function sendError(res, error) {
  if (res.headersSent) {
    res.destroy();
    return 500;
  }
  if (error instanceof ClientError) {
    return sendJson(res, error.status, { error: error.code });
  }
  if (error instanceof ServiceConfigError) {
    return sendJson(res, 503, { error: "upstream_unavailable" });
  }
  if (error instanceof UpstreamError) {
    if (error.kind === "not_found") return sendJson(res, 404, { error: "not_found" });
    if (error.kind === "unreachable" || error.kind === "auth") {
      return sendJson(res, 503, { error: "upstream_unavailable" });
    }
    return sendJson(res, 502, { error: "upstream_error" });
  }
  return sendJson(res, 500, { error: "internal_error" });
}

async function probeUpstream(upstream, timeoutMs) {
  try {
    const info = await upstream.getJson("/api/info", { timeoutMs });
    const version =
      info && typeof info.version === "string" && SAFE_VERSION_RE.test(info.version)
        ? info.version
        : null;
    return { reachable: true, version };
  } catch {
    return { reachable: false, version: null };
  }
}

async function listSessions(res, url, context) {
  const { upstream, config } = context;
  const limit = readLimit(url);
  const cursor = readOpaqueParam(url, "cursor", MAX_CURSOR_CHARS);
  const projectId = readOpaqueParam(url, "project_id", MAX_PROJECT_ID_CHARS);

  const params = new URLSearchParams({ limit: String(limit) });
  if (cursor !== null) params.set("cursor", cursor);
  if (projectId !== null) params.set("project", projectId);

  const body = await upstream.getJson(`/api/session?${params.toString()}`);
  const data = readDataArray(body)
    .map((session) => mapSession(session, config))
    .filter(Boolean);
  return sendJson(res, 200, {
    data,
    ...readCursors(body),
    read_only: true,
    source: "opencode",
  });
}

async function getSession(res, id, context) {
  const { upstream, config } = context;
  const body = await upstream.getJson(`/api/session/${encodeURIComponent(id)}`);
  const session = body && typeof body === "object" ? body.data : null;
  const mapped = mapSessionDetail(session, config);
  if (!mapped) throw new UpstreamError("bad_shape");
  return sendJson(res, 200, mapped);
}

async function listMessages(res, id, url, context) {
  const { upstream, config } = context;
  const limit = readLimit(url);
  const cursor = readOpaqueParam(url, "cursor", MAX_CURSOR_CHARS);
  const params = new URLSearchParams({ limit: String(limit) });
  if (cursor !== null) params.set("cursor", cursor);

  const body = await upstream.getJson(
    `/api/session/${encodeURIComponent(id)}/message?${params.toString()}`,
  );
  const data = readDataArray(body)
    .map((message) => mapMessage(message, { maxChars: config.messageMaxChars }))
    .filter(Boolean);
  return sendJson(res, 200, {
    data,
    ...readCursors(body),
    read_only: true,
  });
}

async function getHandoff(res, id, context) {
  const { upstream, config } = context;
  const sessionBody = await upstream.getJson(`/api/session/${encodeURIComponent(id)}`);
  const session = sessionBody && typeof sessionBody === "object" ? sessionBody.data : null;
  const mappedSession = mapSessionDetail(session, config);
  if (!mappedSession) throw new UpstreamError("bad_shape");

  // A short, bounded sample is used to build a curated summary; the transcript
  // is never returned. Tool arguments/results are discarded by mapMessage.
  const params = new URLSearchParams({ limit: "10", order: "desc" });
  const messageBody = await upstream.getJson(
    `/api/session/${encodeURIComponent(id)}/message?${params.toString()}`,
  );
  const messages = readDataArray(messageBody)
    .map((message) => mapMessage(message, { maxChars: 500 }))
    .filter(Boolean);

  const excerpt =
    messages.find((message) => message.role === "assistant" && message.text)?.text ||
    messages.find((message) => message.text)?.text ||
    "";
  const title = mappedSession.title || mappedSession.id;
  const summarySource = excerpt
    ? `${title} \u2014 ${excerpt}`
    : `${title} (${mappedSession.status})`;

  return sendJson(res, 200, {
    session_id: mappedSession.id,
    project_id: mappedSession.project_id,
    title: mappedSession.title,
    status: mappedSession.status,
    summary: sanitizeText(summarySource, 500).text,
    deep_link: null,
    created_at: new Date().toISOString(),
    session_updated_at: mappedSession.updated_at,
    messages_sampled: messages.length,
    tool_count: messages.reduce((total, message) => total + message.tool_count, 0),
    read_only: true,
  });
}

async function route(req, res, url, context) {
  if (url.pathname === "/health") {
    if (req.method !== "GET") {
      return sendJson(res, 405, { error: "method_not_allowed" }, { allow: "GET" });
    }
    const health = await probeUpstream(context.upstream, Math.min(context.config.timeoutMs, 2000));
    return sendJson(res, 200, {
      ok: true,
      service: SERVICE_NAME,
      version: VERSION,
      read_only: true,
      opencode_reachable: health.reachable,
      opencode_version: health.version,
    });
  }

  if (url.pathname !== "/v1" && !url.pathname.startsWith("/v1/")) {
    return sendJson(res, 404, { error: "not_found" });
  }

  // Every /v1 route requires the Bearer token, including rejected writes.
  if (!isAuthorized(req, context.token)) {
    return sendJson(res, 401, { error: "unauthorized" }, {
      "www-authenticate": 'Bearer realm="session-bridge"',
    });
  }

  const contentLength = Number(req.headers["content-length"]);
  if (Number.isFinite(contentLength) && contentLength > MAX_BODY_BYTES) {
    req.resume();
    return sendJson(res, 413, { error: "payload_too_large" });
  }

  if (req.method === "POST" || req.method === "PATCH" || req.method === "DELETE" || req.method === "PUT") {
    req.resume();
    return sendJson(res, 403, { error: "read_only" });
  }
  if (req.method !== "GET") {
    req.resume();
    return sendJson(res, 405, { error: "method_not_allowed" }, { allow: "GET" });
  }

  try {
    if (url.pathname === "/v1/sessions" || url.pathname === "/v1/sessions/") {
      return await listSessions(res, url, context);
    }

    const match = /^\/v1\/sessions\/([^/]+)(?:\/(messages|handoff))?\/?$/.exec(url.pathname);
    if (!match) return sendJson(res, 404, { error: "not_found" });

    let id;
    try {
      id = decodeURIComponent(match[1]);
    } catch {
      return sendJson(res, 404, { error: "not_found" });
    }
    if (!isValidSessionId(id)) return sendJson(res, 404, { error: "not_found" });

    if (!match[2]) return await getSession(res, id, context);
    if (match[2] === "messages") return await listMessages(res, id, url, context);
    return await getHandoff(res, id, context);
  } catch (error) {
    return sendError(res, error);
  }
}

export function createBridge(options = {}) {
  const env = options.env ?? process.env;
  const logger = options.logger ?? createLogger(env);
  const token = String(options.token ?? env.SESSION_BRIDGE_TOKEN ?? "");
  if (!token || token.trim().length === 0) {
    const error = new Error("SESSION_BRIDGE_TOKEN is required");
    error.code = "missing_session_bridge_token";
    throw error;
  }

  const config = {
    host: options.host ?? env.HOST ?? DEFAULT_HOST,
    port: options.port ?? envInt(env.PORT, DEFAULT_PORT, 0, 65535),
    timeoutMs: envInt(env.SESSION_BRIDGE_TIMEOUT_SECONDS, 10, 1, 30) * 1000,
    titleMaxChars: envInt(env.SESSION_BRIDGE_TITLE_MAX_CHARS, 120, 16, 500),
    messageMaxChars: envInt(env.SESSION_BRIDGE_MESSAGE_MAX_CHARS, 2000, 64, 20000),
  };
  const servicePath = options.servicePath ?? resolveServicePath(env);

  const credentials = new ServiceCredentials({ filePath: servicePath, logger });
  const upstream = new UpstreamClient({
    credentials,
    timeoutMs: config.timeoutMs,
    fetchImpl: options.fetchImpl ?? globalThis.fetch,
    logger,
  });
  const context = { token, upstream, config, logger };

  const server = http.createServer((req, res) => {
    const started = Date.now();
    let pathname = "/";
    let parsed;
    try {
      parsed = new URL(req.url || "/", "http://bridge.invalid");
      pathname = parsed.pathname;
    } catch {
      sendJson(res, 400, { error: "bad_request" });
      return;
    }

    route(req, res, parsed, context)
      .catch((error) => {
        logger.error("request_failed", { code: error?.code || error?.name || "error" });
        if (!res.headersSent) {
          sendError(res, error);
        } else {
          res.destroy();
        }
      })
      .finally(() => {
        // Method + pathname only: no query, headers, body, token or upstream URL.
        logger.info("request", {
          method: req.method,
          path: pathname,
          status: res.statusCode,
          ms: Date.now() - started,
        });
      });
  });
  server.headersTimeout = 10_000;
  server.requestTimeout = 15_000;
  server.keepAliveTimeout = 5_000;

  const start = async () => {
    if (server.listening) return server.address();
    await new Promise((resolve, reject) => {
      const onError = (error) => {
        server.off("listening", onListening);
        reject(error);
      };
      const onListening = () => {
        server.off("error", onError);
        resolve();
      };
      server.once("error", onError);
      server.once("listening", onListening);
      server.listen(config.port, config.host);
    });
    return server.address();
  };

  const stop = async () => {
    if (!server.listening) return;
    await new Promise((resolve) => {
      server.close(() => resolve());
      server.closeIdleConnections?.();
    });
  };

  return { server, config, credentials, upstream, start, stop };
}

async function main() {
  const logger = createLogger(process.env);
  let bridge;
  try {
    bridge = createBridge({ logger });
  } catch (error) {
    logger.error("startup_failed", { code: error?.code || "config_error" });
    process.exitCode = 1;
    return;
  }

  try {
    const address = await bridge.start();
    logger.info("listening", {
      host: address.address,
      port: address.port,
      read_only: true,
      version: VERSION,
    });
  } catch (error) {
    logger.error("listen_failed", { code: error?.code || "listen_error" });
    process.exitCode = 1;
    return;
  }

  if (String(process.env.SESSION_BRIDGE_TOKEN || "").length < 32) {
    logger.warn("weak_token", { recommended_min_length: 32 });
  }

  let shuttingDown = false;
  const shutdown = async (signal) => {
    if (shuttingDown) return;
    shuttingDown = true;
    logger.info("shutdown", { signal });
    const timer = setTimeout(() => process.exit(1), 5000);
    timer.unref?.();
    try {
      await bridge.stop();
      process.exit(0);
    } catch {
      process.exit(1);
    }
  };
  process.on("SIGTERM", () => shutdown("SIGTERM"));
  process.on("SIGINT", () => shutdown("SIGINT"));
}

const entrypoint = process.argv[1]
  ? pathToFileURL(path.resolve(process.argv[1])).href
  : null;
if (entrypoint && import.meta.url === entrypoint) {
  main();
}
