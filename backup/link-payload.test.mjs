import assert from "node:assert/strict";
import test from "node:test";

import { normalizeLinkPayload } from "./link-payload.js";

test("accepts a legacy base URL string", () => {
  const out = normalizeLinkPayload("https://example.com");
  assert.equal(out.url, "https://example.com");
  assert.equal(out.kind, "server");
  assert.equal(out.one_time, false);
});

test("accepts a legacy pairing URL string", () => {
  const out = normalizeLinkPayload("https://example.com/auth/connect/code");
  assert.equal(out.url, "https://example.com/auth/connect/code");
  assert.equal(out.kind, "pairing");
  assert.equal(out.one_time, true);
});

test("accepts a server object", () => {
  const out = normalizeLinkPayload({
    url: "https://example.com",
    kind: "server",
    one_time: false,
    created_at: "2026-12-02T19:00:00Z",
  });
  assert.equal(out.kind, "server");
  assert.equal(out.one_time, false);
  assert.equal(out.created_at, "2026-12-02T19:00:00.000Z");
});

test("accepts a pairing object and forces one_time", () => {
  const out = normalizeLinkPayload({
    url: "https://example.com/auth/connect/code",
    kind: "server",
    one_time: false,
  });
  assert.equal(out.kind, "pairing");
  assert.equal(out.one_time, true);
});

test("accepts a JSON string object", () => {
  const raw = JSON.stringify({
    url: "https://example.com",
    kind: "server",
    one_time: false,
  });
  const out = normalizeLinkPayload(raw);
  assert.equal(out.kind, "server");
  assert.equal(out.one_time, false);
});

test("unwraps a { link } payload", () => {
  const out = normalizeLinkPayload({ link: { url: "https://example.com" } });
  assert.equal(out.url, "https://example.com");
  assert.equal(out.kind, "server");
});

test("rejects invalid and empty payloads", () => {
  assert.equal(normalizeLinkPayload(""), null);
  assert.equal(normalizeLinkPayload("ftp://example.com"), null);
  assert.equal(normalizeLinkPayload("not a url"), null);
  assert.equal(normalizeLinkPayload(null), null);
  assert.equal(normalizeLinkPayload({}), null);
});

test("rejects credentials in the URL and oversized URLs", () => {
  assert.equal(normalizeLinkPayload("https://user:pass@example.com"), null);
  assert.equal(
    normalizeLinkPayload(`https://example.com/${"a".repeat(2048)}`),
    null,
  );
});

test("invalid timestamps become null", () => {
  const out = normalizeLinkPayload({
    url: "https://example.com",
    created_at: "not-a-date",
    expires_at: "also-bad",
  });
  assert.equal(out.created_at, null);
  assert.equal(out.expires_at, null);
});
