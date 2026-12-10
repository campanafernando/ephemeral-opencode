# Browser service

One Chromium carries both agent automation and human gate-clearing. Logins
live in the profile volume (`/config`); tabs are disposable, the profile is
durable — never clear cookies/site data/profile to "fix" a browser problem.
Environment names: [`.env.example`](.env.example) (subset; the CDP token is
shared with the root file).

## Transports

| Consumer | Path | Needs a visual desktop? |
|---|---|---|
| Browse MCP (agents) | extension in Chromium → `chrome.debugger` per tab → relay WebSocket to the relay in the `opencode` container (loopback `:19988`) | No for work; **yes** for `handoff` (a human must see and type into the page) |
| Playwright / automations | private CDP proxy `:9223` (`X-CDP-Token`) → loopback `:9222` | No |
| Panel status | `GET {BROWSER_CDP_URL}/json/version`; the "Browser" card links the web UI | Status: no; the card: yes |
| Human login / captcha / 2FA / passkey | Selkies web UI, same tab | **Yes** |

Browse MCP does **not** use `:9223`; the CDP proxy exists for
Playwright-class clients. Nearly every page tool gates on one capability:
the extension's `chrome.debugger` attaching. If it attaches, snapshot/click/
fill/screenshot/eval/network all ride the same CDP path as today.

## Shipped image (L0)

`Dockerfile` pins a linuxserver Chromium (Selkies desktop) by digest and adds
nginx for the CDP proxy (`cdp-proxy.conf`, rendered at start by
`svc-cdp-proxy-run` from `CDP_TOKEN`/`BROWSER_CDP_TOKEN` and
`BROWSER_INTERNAL_HOST`). Chromium 136+ pins CDP to loopback, so the proxy
is the only network surface and must stay private-network only.

Env names (values never committed): `CDP_TOKEN` (or `BROWSER_CDP_TOKEN`),
`BROWSER_INTERNAL_HOST`, `BROWSER_CDP_URL` (consumers), `BROWSER_PUBLIC_URL`
(panel card, L0 only), Selkies auth vars (`PASSWORD`/`CUSTOM_USER` as the
image expects), `CHROME_CLI` if you override the upstream launch flags.

Known L0 cost shape: Selkies + Wayland + software encode dominate awake
RAM/CPU, and the extension's persistent relay WebSocket (plus Chromium
background networking) can keep a sleep-capable host awake around the
clock. The L0-safe fixes below apply to L0 today and cut awake time.

## Relay on-demand + private wake (L0-safe)

- **Ensure before use:** starting the relay is idempotent — if the loopback
  relay answers, do nothing; otherwise start it. The keep-alive guard
  (`scripts/browse-relay-guard.sh`, run every minute) is today's behaviour
  and remains the fallback.
- **Park after idle (opt-in):** when no session has used the relay for a
  configurable idle window, stop it. Parking is disabled by default, gated
  on a fresh "last used" stamp, dry-runnable, and signals only a verified
  relay PID. Reverting is calling the guard again.
- **Wake privately:** connect to the private CDP URL first; on hosts with
  sleep-on-idle private networking that connect is the wake. Retry
  `/json/version` with `X-CDP-Token` in a bounded loop (~60 s covers cold
  boot). Do not probe a public web-UI URL to wake the browser — it pins
  wake to the visual desktop and adds a public surface.

Wake order for a cold start: ensure relay → connect/wake browser over the
private network → extension re-discovers the relay → verify pairing/status
before the first page action.

## On-demand lifecycle (Selkies only)

The shipped image is Selkies (L0): a real desktop in the browser, which is
what the phone uses to clear logins, captcha, 2FA and passkey gates in the
**same tab and profile**. Keep it. A lighter "headed Chromium under Xvfb +
on-demand VNC" design (L2) was evaluated and **rejected**: on a phone the
VNC UX is worse than Selkies, and it adds a second desktop stack to
maintain without a duty win. The noVNC/VNC service and its secrets were
removed; do not reintroduce them.

The expensive part is awake time, not the image. Run the browser **on
demand** instead of 24/7:

- `scripts/browser-on-demand.sh stop` removes the active deployment only;
  the service, the `/config` volume (profile/logins) and the public Selkies
  domain stay.
- `scripts/browser-on-demand.sh start` rebuilds the `browser/` stage onto
  the same service (CLI `railway up --ci`; on hosts where the CLI upload
  fails, deploy the same stage via the Railway MCP/API), then confirm
  `browse` is connected and reopen working tabs.
- `scripts/browser-on-demand.sh status` prints up/down and the active
  deployment.
- The `browser-idle-stop` automation (every 15 min) calls `stop` only when
  no tab is busy, lent or waiting on a human handoff, and nothing was used
  for ~30 min; a manual `stop` is operator intent.

Duty dominates the bill: at 2–4 h/day the browser is ~8–17% awake and
lands around US$5–10/mo at common PaaS rates; 24/7 costs several times
that. Parking the relay helps, but stopping the deployment is the reliable
lever. Keep the profile volume and domain across stop/start; tabs are
disposable and logins live in `/config`.

See also: [`docs/architecture.md`](../docs/architecture.md) (Browser
section) and [`docs/cost.md`](../docs/cost.md).
