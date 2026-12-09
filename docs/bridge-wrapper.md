# Bridge wrapper — scope, gates, rollout

The bridge (`bridge/`, FastAPI + Postgres, no Celery, no Redis) is the
thin always-on edge: it owns bot/session state, alert enqueueing, poller
offsets/history and sales events in Postgres, and proxies prompts to the
agent backend. This document fixes the **wrapper scope** — what belongs
in the bridge versus the heavier services — and the gates that must pass
before each piece replaces a legacy component.

Status matters: some pieces below are implemented in the bridge today,
others are design targets. Nothing here is deployed by writing this
document.

## Scope and status

| Capability | Status | Notes |
|---|---|---|
| Sales ingestion + summary | **Implemented (prepared)** | Webhook + internal events + summary; see contract below. Flip of consumers is gated (G-SALES). |
| Telegram poller transport | Implemented | One process per bot token (`python -m app.poller`); offsets in `bot_poll_offsets`, history in `bot_messages`. The API never starts it. |
| Telegram webhook + durable inbox | Planned | `POST /v1/telegram/webhook/{slug}` with a per-bot secret header, ACK only after a durable insert keyed by `(bot_slug, update_id)`. Webhook and `getUpdates` polling must never both own a token. |
| Outbox consumer | Planned | `POST /v1/notify` already writes `alert` + `outbox` rows in one transaction; a consumer still has to drain unpublished rows and deliver them. Until it exists, alerts are recorded, not delivered, by the bridge. |
| Mobile API / PWA | Planned | A single static page (status, link actions, sales today/total, browser wake, backup freshness) behind cookie or internal Bearer auth. No dashboard, no stored tokens in browser storage, no streaming. |
| Backup status | Planned | Read-only status proxy (health + latest snapshot metadata). Snapshot creation stays with the agent backend's automations; **no restore route is ever exposed** on the mobile surface. |
| Browser wake/status | Planned | Status via the browser's version endpoint; wake triggers the platform wake then waits bounded. The wrapper must never poll the browser on a timer — that would defeat service sleep; automations request a wake with lead time instead. |

Explicitly out of scope: dashboard charts, a gateway HTTP host,
Celery/Redis anywhere, and any route that returns tokens, chat ids or
secret values.

## Sales contract (implemented)

### Routes

| Route | Auth | Purpose |
|---|---|---|
| `POST /api/sales/webhook/{platform}` | Public. `X-Sales-Secret` **or** `X-Sales-Signature` (HMAC-SHA256 hex of the raw body, optional `sha256=` prefix) against `<PLATFORM>_WEBHOOK_SECRET` | Checkout webhook ingress. Body limit 64 KiB. Never returns 5xx to the checkout. |
| `POST /v1/sales/events` | `Authorization: Bearer $INTERNAL_TOKEN` (query tokens rejected) | Internal ingestion of a **pre-normalized** sale: `platform`, `event_id`, `product`, `amount_cents`, `currency`, `status`, `utm`. This is the dual-write target for trusted callers. |
| `GET /api/sales/summary` | Sales token set (see `bridge/.env.example`) | Panel-compatible today/total aggregates by platform and status. |

### Semantics

- **Platforms** are the fixed set in `PLATFORMS` (`bridge/app/sales.py`):
  the supported checkout platforms. Unknown platform: webhook `404`,
  internal `400`, both with an `unknown_platform` body.
- **Feature flag**: `SALES_WEBHOOK_ENABLED` off (default) ⇒ the public
  webhook answers `200 {"status": "not_configured"}` and records nothing.
  Flag on but the per-platform secret env missing ⇒ `403 not_configured`;
  bad secret/signature ⇒ `403 invalid_signature`. The internal route is
  **not** gated by the flag — its Bearer token is the gate.
- **Normalization** (webhook): event id, product, amount, currency,
  status and `utm_*` fields are extracted from each platform's payload
  shape. Amounts: explicit `*_cents` keys and bare integers under generic
  amount keys are already cents; floats and decimal strings are reais
  and are multiplied by 100 (`19.9` → `1990`, `"1.234,56"` → `123456`).
  A refund marker in status or event name wins over a plain "paid".
- **Storage**: primary key `(platform, event_id)` in `sales_event`.
  First delivery inserts; exact replays are `duplicate` (no second row,
  no second alert); a refund for an existing event flips that row's
  status to `refunded` in place (`updated`) — amount untouched, and the
  summary already excludes refunded rows from revenue. A refund seen
  before any sale inserts a `refunded` row directly.
- **Summary**: revenue excludes `refunded`/`refused`/`cancelled`/
  `pending`. "Today" is the UTC day boundary on `created_at`, with an
  exclusive upper bound (future-dated rows stay out of today).
- **Alert**: on `inserted`/`updated` only, the bridge enqueues a
  notify/outbox alert deduped on `sale:{platform}:{event_id}:{status}`
  (`SALES_NOTIFY_BOT_SLUG`, when set, must be a seeded bot slug). Alert
  failure never breaks ingestion — the sale is already recorded.
- **Privacy**: buyer fields (e.g. email) are never extracted, stored,
  logged or forwarded. Responses carry only
  `status`/`action`/`platform`/`event_id`.

Webhook responses keep the legacy checkout-facing shape:
`200 recorded|duplicate` with `action` = `inserted|updated|duplicate`,
plus `400 invalid_json|invalid_payload`, `403`, `404` and `413 too_large`
above, and `200 {"status": "internal_error"}` as the never-5xx fallback.

### Env names (values only in the host secret store)

`SALES_WEBHOOK_ENABLED`, one `<PLATFORM>_WEBHOOK_SECRET` per supported
platform, and optional `SALES_NOTIFY_BOT_SLUG` — see
`bridge/.env.example`.

## Gates

- **G-SALES** (before consumers point at the bridge): deploy with the
  flag off; run dual-write from the current sales owner into
  `POST /v1/sales/events` (fire-and-forget after its own commit);
  verify count/revenue parity **including at least one real sale and
  one refund** (today + total, by platform/status); only then flip the
  consumer's sales URL (one env) and repoint checkout webhooks to the
  bridge host (path unchanged). Migrate any legacy sales rows into
  Postgres with a count-parity check before the old store is retired.
- **G-TEL** (per bot token): stop the token's current owner first, then
  enable the bridge transport; never both. Soak, watch offsets/errors,
  then remove the legacy bot. Rollback per token (below).
- **G-MOB** (before any panel/dashboard replacement): phone checklist —
  login/logout, link copy/open, new-link, status, browser open + wake,
  sales numbers equal to the legacy summary. The old surface stays
  available (sleeping) as rollback until the checklist passes.
- **Outbox delivery gate**: a test notify must be observed delivered
  end-to-end before alerts are considered migrated.

## Rollout and rollback

1. Deploy the bridge only (previous deployment retained). Verify
   `/health`, `/ready`, `/v1/bots` and the sales summary; keep
   `SALES_WEBHOOK_ENABLED=0` until G-SALES dual-write is running.
2. One gate per window; never combine a deploy with a token/secret
   rotation or a consumer flip.
3. Rollbacks are one setting or one redeploy each:
   sales flip → consumer URL back + webhook host back (bridge rows are
   a superset; the legacy store stays authoritative until the flip is
   verified); Telegram token → stop the bridge transport, restart the
   legacy bot from its persisted offset; bridge deploy → redeploy the
   previous bridge deployment.

## Invariants

- Two transports never own the same bot token at once (webhook ⊕ polling).
- The webhook ACK follows the durable write, never precedes it.
- Internal routes accept Bearer headers only; query tokens are rejected.
- Secrets live only in host env vars (names in `.env.example`); they are
  never logged, returned, or stored in Postgres.
- `/health` stays dependency-free; `/ready` is the Postgres + agent
  backend check and is not a keep-alive healthcheck.
