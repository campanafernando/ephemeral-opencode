// Canary smoke/denial tests for graphq against the real enriched graph.
// Run: node --test tools/graph/canary/graphq.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";

const GRAPHQ = new URL("../graphq.mjs", import.meta.url).pathname;
const TC = "sym:ephemeral-opencode:backup-drive/notifications/telegram.py#TelegramConfig";
const PANEL_HEALTH = "route:ephemeral-opencode:panel/app.py#GET /health";
const q = (...args) => spawnSync("node", [GRAPHQ, ...args], { encoding: "utf8", timeout: 30000 });

test("search telegram config finds config file", () => {
  const r = q("search", "telegram", "config", "--limit", "3");
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /telegram-bot\/config\.py/);
});

test("search backup prune is honest empty (no prune symbol in graph)", () => {
  const r = q("search", "backup", "prune", "--limit", "5");
  assert.equal(r.status, 0, r.stderr);
  assert.equal(r.stdout.trim().split("\n").length, 1);
});

test("node returns one JSON line with degree", () => {
  const r = q("node", TC);
  assert.equal(r.status, 0, r.stderr);
  const n = JSON.parse(r.stdout);
  assert.equal(n.label, "TelegramConfig");
  assert.ok(n.degree.in >= 1);
});

test("neighbors/callers surface the tests edge", () => {
  const r = q("callers", TC, "--limit", "10");
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /tests\t.*test_telegram\.py/);
});

test("neighbors of panel health route shows handles edge", () => {
  const r = q("neighbors", PANEL_HEALTH, "--limit", "10");
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /handles\tsym:.*panel\/app\.py#health/);
});

test("path TelegramConfig -> telegram_configured", () => {
  const r = q("path", TC, "sym:ephemeral-opencode:backup-drive/notifications/factory.py#telegram_configured");
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /#mode /);
});

test("read node prints window around definition", () => {
  const r = q("read", TC, "--radius", "3");
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /class TelegramConfig/);
});

test("denial: read outside workspace refused (exit 3)", () => {
  const r = q("read", "/etc/hostname:1", "--radius", "1");
  assert.equal(r.status, 3);
  assert.match(r.stderr, /refusing to read outside workspace/);
});

test("denial: read .env refused (exit 3)", () => {
  const r = q("read", "personal/ephemeral-opencode/.env:1", "--radius", "1");
  assert.equal(r.status, 3);
  assert.match(r.stderr, /refusing to read secrets file/);
});

test("denial: read root .env refused (exit 3)", () => {
  const r = q("read", ".env:1", "--radius", "1");
  assert.equal(r.status, 3);
  assert.match(r.stderr, /refusing to read secrets file/);
});

test("tasks lists deploy-opencode marked approval+admin", () => {
  const r = q("tasks");
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /deploy-opencode\tyes\tyes\tno/);
});

test("task lint passes", () => {
  const r = q("task", "lint");
  assert.equal(r.status, 0, r.stderr);
});

test("denial: admin task without --yes exits 3 (approval)", () => {
  const r = q("task", "deploy-opencode");
  assert.equal(r.status, 3);
  assert.match(r.stderr, /needs human approval/);
});

test("denial: admin task with --yes but no GRAPHQ_ADMIN exits 4", () => {
  const r = q("task", "deploy-opencode", "--yes");
  assert.equal(r.status, 4);
  assert.match(r.stderr, /admin-only/);
});

test("denial: task injection name rejected (exit 2)", () => {
  const r = q("task", "evil;rm");
  assert.equal(r.status, 2);
  assert.match(r.stderr, /invalid task name/);
});

test("denial: unknown task exits 1", () => {
  const r = q("task", "unknowntask");
  assert.equal(r.status, 1);
  assert.match(r.stderr, /unknown task/);
});

test("denial: task with extra arg is usage error (exit 2)", () => {
  const r = q("task", "lint", "extra");
  assert.equal(r.status, 2);
});

test("node unknown id exits 1", () => {
  const r = q("node", "nonexistentzzzz");
  assert.equal(r.status, 1);
  assert.match(r.stderr, /not found/);
});
