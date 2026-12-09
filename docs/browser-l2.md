# Browser L2 — compatibility, gates, cost shape

L2 = **headed Chromium under Xvfb, no Selkies/Wayland/encoder**, on-demand
VNC for human handoff, same `/config` profile and same `:9223` CDP proxy.
It is the recommended target because it is the furthest dissection that
keeps same-tab/same-profile remote unlock and full MCP parity. Headless
(L3) is not the default for logged-in sessions. See
[`browser/README.md`](../browser/README.md) for transports, relay
on-demand, private-network wake, migration and rollback.

## Dissection ladder

| Rung | What runs | Human gate | Profile/fingerprint |
|---|---|---|---|
| L0 (shipped) | Chromium + Selkies desktop + encoder | full web desktop, always on | baseline |
| L1 | Same image, Selkies features reduced, no public domain | same, leaner | baseline |
| **L2 (recommended)** | Headed Chromium under Xvfb; VNC started on demand | same tab via VNC, only while handing off | **preserved** (headed path unchanged) |
| L3 | `--headless=new` + CDP only | **breaks** (see below) | cookies preserved; UA/GL fingerprint changes |
| L4 | L3 + human uses their own paired browser | perfect on the human's machine | **split**: logins live in two profiles |

Reading: the desktop stack is most of L0's awake footprint, so L0→L2 is
the big step; L2→L3 buys only a small further RAM reduction and costs the
human channel plus fingerprint drift. Duty (actually sleeping when idle)
is worth more than any rung: see Cost.

## Compatibility matrix (summary)

Legend: **OK** = no visual desktop needed; **OK\*** = needs
`chrome.debugger` to attach in that mode (prove it in a spike); **BREAKS**
= functionally lost for the human, independent of rendering mode.

| Area | L2 (Xvfb headed) | L3 (headless) |
|---|---|---|
| Status/pairing, tab list/new/close, tab groups, cleanup timers | OK | OK |
| Navigate, snapshot, click/fill/type/press/select/hover/drag/scroll, `wait_for`, dialog, upload, network, console, `webmcp`, `execute` | OK (same headed code path as L0) | OK\* (all ride `chrome.debugger` + `Input.*`/`DOM.*`, which work headless when the debugger attaches) |
| Screenshot / screenshot_diff / recording (CDP screencast to file) | OK | OK |
| `emulate` (viewport/UA/touch) | OK | OK — and **required**: headless UA carries `HeadlessChrome` and must be overridden to keep device trust |
| `eval`, `upload`, `settings`, `recording` | policy-gated for bot sessions, same as L0 | same |
| `handoff` (human interaction) | OK via on-demand VNC on the same display | **BREAKS**: the tool stops the agent, but no human can see/type |
| `demonstrate` (record a human-driven flow) | OK while VNC input exists | **BREAKS** |
| `show` (raise a waiting tab) | OK (window manager present) | **BREAKS** (no window; replace with a link that opens the view) |
| Lent tabs (human owns a tab) | OK; keep a minimal window manager so tab bars are visible in VNC | flag sets, feature hollow without a view |
| Playwright via `:9223` | unchanged contract | unchanged contract |

Count for headless: most tools survive outright, a handful ride the single
`chrome.debugger` spike, and three human-facing features break. No MCP tool
needs Selkies, Wayland, or an encoder — the visual channel exists for the
human only, which is exactly why L2 keeps it as an on-demand sidecar
against the same browser instead of a second desktop.

## What breaks / changes headless (why L3 is not the default)

- **Fingerprint:** `HeadlessChrome` UA and software GL (SwiftShader) can
  trigger re-auth or bot walls on specific origins; headed-under-Xvfb
  preserves both. Expect to re-verify device trust per origin after any
  headless cutover.
- **Human channel:** live view/input disappears unless you build a CDP
  screencast+input viewer (real engineering: frame transport, IME/focus/
  scroll edge cases) or VNC — at which point you have rebuilt L2's sidecar
  on a worse base.
- **Profile split (L4):** a human working in their own paired browser is
  perfect UX but writes cookies to the wrong profile; sessions do not
  transfer to the remote automations without a deliberate import step.
- **Extension risk:** MV3 extension page tools generally work headless,
  but `chrome.debugger` attach under `--headless=new` with a specific
  pinned extension build is a spike, not an assumption. Pin by digest;
  `--load-extension` availability varies by build/channel.
- **Passkeys:** platform credentials live in an OS keyring/phone
  authenticator, not the Chromium profile — headless neither fixes nor
  breaks them, and a container without a keyring likely never had them.

## Acceptance gates G1–G5

Do not flip consumers before G1+G2; do not remove L0 before G5. Rollback at
any point: flip `BROWSER_CDP_URL` back and scale L0 up (its volume was
never written by L2).

| Gate | Pass criterion | Deciding test |
|---|---|---|
| G1 MCP under Xvfb | Extension loads, `chrome.debugger` attaches, navigate+snapshot+click+type work | Throwaway L2 container; one full tool round on a neutral page |
| G2 Profile/fingerprint | Logins survive; UA identical to L0; no new re-auth wall | Restore profile snapshot; open already-logged-in origins; compare UA + WebGL/canvas probe |
| G3 Remote unlock | Phone VNC shows the waiting tab; human clears a real gate; agent resumes **same tab** | End-to-end handoff from a phone; verify VNC auto-stops after idle; notifier link works |
| G4 Relay/duty | Browser sleeps with relay parked; both-asleep wake works | Cold-trigger both services, time wake→first action; observe idle memory/usage floor over ≥1 sleep cycle |
| G5 Concurrency + soak | Playwright + browse share the browser; 7-day soak clean | Same-minute Playwright automation + browse actions; ≥2 restarts with logins intact |

Failure modes: relay parked but extension never reconnects (G4 decides;
fallback: guard-only relay, budget the always-awake cost); VNC wrong tab
or broken phone input (G3; keep a window manager, pin display size);
profile path mismatch → login loss (G2; keep the L0 profile path
zero-copy); VNC left running or exposed (loopback bind + auth for any
non-loopback exposure + idle auto-stop, verify after G3); notifier still
linking the old web UI (update before cutover step 3).

## Cost shape (generic model, not an invoice)

Usage-priced hosts bill roughly `RAM-GB × rate × duty + CPU × rate × duty
+ volume + egress`. Substitute your host's rates; as a worked example at
common PaaS usage rates (RAM ≈ $10/GB-mo, CPU ≈ $20/vCPU-mo):

| Profile | Awake class | 10 % duty | 25 % duty | 100 % duty |
|---|---|---|---|---|
| L0 (Selkies stack) | ~2–3 GB RAM | low single digits | mid single digits | tens of $/mo |
| L2 (Xvfb headed) | ~0.6–1 GB RAM | **~$1–2/mo** | **~$3–4/mo** | ~$11–12/mo |
| L3 (headless) | ~0.5–0.8 GB RAM | ~$1–2/mo | ~$2–3/mo | ~$8–9/mo |

These are order-of-magnitude planning ranges from the formula, not a
measurement of any deployment. Two lessons survive any rate card: (1)
removing the desktop stack cuts the awake rate by roughly 3× (L0→L2);
(2) duty dominates — L2 at 10–25 % duty lands in low single digits, while
any profile pinned awake by a permanent relay WebSocket pays full rate.
That is why relay-on-demand + private wake (G4) matters more than the
last rung: if the relay stays always-on, budget L2 at its 100 % row.
Plan on realistic duty (sessions leave tabs open; profiles are read on
every boot), not on the theoretical minimum.
