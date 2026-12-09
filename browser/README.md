# Browser service

One Chromium carries both agent automation and human gate-clearing. Logins
live in the profile volume (`/config`); tabs are disposable, the profile is
durable — never clear cookies/site data/profile to "fix" a browser problem.

## Transports

| Consumer | Path | Needs a visual desktop? |
|---|---|---|
| Browse MCP (agents) | extension in Chromium → `chrome.debugger` per tab → relay WebSocket to the relay in the `opencode` container (loopback `:19988`) | No for work; **yes** for `handoff` (a human must see and type into the page) |
| Playwright / automations | private CDP proxy `:9223` (`X-CDP-Token`) → loopback `:9222` | No |
| Panel status | `GET {BROWSER_CDP_URL}/json/version`; the "Browser" card links the web UI | Status: no; the card: yes |
| Human login / captcha / 2FA / passkey | web UI (L0) or on-demand VNC (L2), same tab | **Yes** |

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
clock. The two L0-safe fixes below apply to L0 today and are prerequisites
for L2.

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

## L2 design (target)

Chromium, not a desktop: **headed Chromium under Xvfb**, no
Selkies/Wayland/labwc/pixelflux/encoder/audio. Same `/config` volume (keep
the profile path identical to L0 — e.g. `HOME=/config` with
`--user-data-dir` under it — so migration is zero-copy), same pinned
extension, same `:9223` proxy contract, so consumers need no changes.
Human viewing is `x11vnc`+noVNC **started by the handoff hook** against
the same display: loopback bind only, reached through your private tunnel,
auto-stopped after an idle timeout. Remote unlock therefore stays
same-tab/same-profile: agent stops → human clears the gate → agent resumes.

**Headless is not the default for logged-in sessions.** `--headless=new`
changes the fingerprint (`HeadlessChrome` UA, software GL) and breaks the
human channel (`handoff` interaction, `demonstrate`, tab `show`); the
RAM/duty saving over headed-under-Xvfb is small. Consider headless only
behind a throwaway spike (prove `chrome.debugger` + navigate + snapshot +
click, and UA/device-trust survival) for provably unattended automation,
ideally as a second service — never as the logged-in profile's home.

Pinning rules that are now load-bearing: pin the base image **by digest**
(`--load-extension` support varies by build/channel), keep extension and
relay versions in lockstep, and pin the virtual display size deliberately
(a silent resolution change alters layout and screenshots).

## Migration / rollback (summary)

Full gates: [`docs/browser-l2.md`](../docs/browser-l2.md).

1. Build L2 as a **new** service with its own `/config` volume; snapshot
   the L0 profile (read-only, minus cache) first. Keep L0 scaled to 0,
   not deleted.
2. Pass gates G1 (MCP under Xvfb) and G2 (profile/fingerprint) before
   flipping any consumer; flip consumers one at a time via
   `BROWSER_CDP_URL`, one real automation each.
3. Pass G3 (phone same-tab unlock end-to-end), then point the handoff
   notifier at the VNC tunnel URL and drop L0's public domain.
4. G4 (relay park + both-asleep wake, measured duty) and G5 (Playwright +
   browse concurrency, 7-day soak) before removing L0.

**Rollback** is one env flip per consumer back to the L0 CDP URL plus
scaling L0 to 1; the L0 volume was never written by L2. Caveat: logins
created after cutover live only on the L2 profile — a late rollback loses
them, so keep the soak deliberate and short. Removing L0 is the only
irreversible step (and hosts typically retain removed images briefly).

See also: [`docs/architecture.md`](../docs/architecture.md) (Browser
section) and [`docs/browser-l2.md`](../docs/browser-l2.md).
