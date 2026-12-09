# Personal modules — operator examples, not the default

> **Operator examples:** the paths below belong to the operator's personal
> setup (LinkedIn/personal-ops job automation, FEFO tooling, agent
> definitions). They are **not part of the default whitelabel profile**
> (the 6-service default described in [architecture.md](architecture.md):
> `opencode`, `bridge`, `backup`, `panel`, `browser`, + managed Postgres).
> They stay in this repo, labelled, because the personal setup uses them.
> Remove them only in a clean fork — see [Removal](#removal-clean-fork).

## Inventory

| Area | Paths | What it is |
|---|---|---|
| Telegram persona + personal-ops client | [telegram-bot/persona.md](../telegram-bot/persona.md), `telegram-bot/persona.py`, `telegram-bot/personal_client.py`, `telegram-bot/personal_intent.py` | Operator's chat persona/style layer and the LinkedIn/personal-ops intent + API client. `handlers.py` imports `persona`, `personal_client` and `personal_intent`; `app.py` only initialises the client when the `PERSONAL_OPS_*` config flags are set. |
| LinkedIn job automation (legacy `backup-drive`) | `backup-drive/linkedin_provider.py`, `backup-drive/linkedin_apply.py` | LinkedIn search/apply providers for the operator's job hunt. Part of the legacy service, not the default 6. |
| `backup-drive/personal_*` modules | `personal_alert.py`, `personal_api.py`, `personal_ats.py`, `personal_cv.py`, `personal_linkedin.py`, `personal_monitor.py`, `personal_notify.py`, `personal_posts_browser.py`, `personal_providers.py`, `personal_quick_check.py`, `personal_tasks.py`, `personal_web_search.py` (all under [`backup-drive/`](../backup-drive/)) | Personal-ops API, monitor/quick-check tasks, CV/ATS handling and alerting. Referenced from `backup-drive/api.py` and `backup-drive/celery_app.py` (task routes/queues) — not standalone. |
| Personal-ops architecture doc | [personal-ops-architecture.md](personal-ops-architecture.md) | Hexagonal/event-driven design contract for the modules above. Example/legacy banner at the top; the `personal_ops/` package it describes is a target layout, not present in the tree. |
| Operator agent definitions | [`.opencode/agents/`](../.opencode/agents/) (`arch-unifier`, `cutover-risk`, `exec-deep`, `exec-deep-paid`, `exec-free`, `exec-paid`, `exec-safe`, `linkedin-session`, `personal-ops-designer`) | Subagent prompts for the operator's own workflow (incl. LinkedIn/personal-ops). Each file carries an "Operator example" banner after its frontmatter. |
| FEFO graph tooling | [`tools/graph/`](../tools/graph/) (`graphq.mjs`, `graph-enrich.py`, sample agent/config, plugin) | Internal tooling that depends on the private FEFO workspace (vault/graph). Not installed by the default profile; see its [README](../tools/graph/README.md). |

Out of scope here, labelled by other lanes: `telegram-bot` and
`backup-drive` as a whole (legacy services), and the bridge sales summary.

## Removal (clean fork)

In the personal repo these paths are kept and functional. In a published
fork that should contain only the whitelabel default, remove them in this
order — standalone paths first, wired-in code last:

1. **Standalone paths** (no runtime imports from the default services):

   ```bash
   rm -rf .opencode/agents tools/graph
   rm docs/personal-ops-architecture.md docs/personal-modules.md
   ```

2. **`backup-drive/personal_*` + LinkedIn providers** — wired in, so grep
   before deleting and remove references together with the files
   (routes in `api.py`, task registrations/queues in `celery_app.py`):

   ```bash
   grep -rn "personal_\|linkedin_provider\|linkedin_apply" backup-drive --include='*.py'
   ```

   Note `backup-drive` itself is a legacy service outside the default 6;
   a clean fork may drop the whole service instead of pruning modules.

3. **Telegram persona/personal-ops** — `telegram-bot/handlers.py` imports
   `persona`, `personal_client` and `personal_intent` unconditionally, so
   deleting only those files breaks startup. Either drop `telegram-bot`
   (legacy, not in the default 6) or remove the imports/handlers with them.

4. **Sweep leftovers:** grep the fork for `personal-ops`, `personal_`,
   `LinkedIn` and `persona` in docs and code, fix or remove what remains,
   then run the repo validation from the README and check that no relative
   Markdown link points at a removed path.
