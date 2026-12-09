# graph-only sugar: sample scope for LANE G3

> **Operator tooling (FEFO), not the default:** internal tooling that depends on the
> private FEFO workspace; not part of the default 6-service profile. Remove for a
> clean whitelabel fork. See [docs/personal-modules.md](../../docs/personal-modules.md).

Design and rationale: operator-local; not shipped in the default profile.
Nothing here is installed. `graphq.mjs` is owned by LANE G1.

## Files

| File | Purpose |
| --- | --- |
| `graph-only.agent.md` | agent definition; copy to `<location>/.opencode/agents/graph-only.md` |
| `opencode.graph-only.jsonc` | config fragment: plugin registration only |
| `tasks.schema.json` | contract for `tasks.json` |
| `tasks.json` | task registry consumed by `graphq task <name>` |
| `plugin/graph-shell-guard/index.ts` | V2 plugin: argv allowlist + pin cwd/env + optional metrics |
| `out/` | only writable dir for graph-refresh (create at install time) |
| `graphq.mjs`, `graph-enrich.py` | owned by LANE G1; not part of this sample |

## Install (not done here)

```sh
cp graph-only.agent.md <location>/.opencode/agents/graph-only.md
mkdir -p <location>/.opencode/plugins && cp -r plugin/graph-shell-guard <location>/.opencode/plugins/
# merge opencode.graph-only.jsonc into <location>/opencode.json, then /reload
```

Rollback: remove those two paths and the `plugins` entry, `/reload`.
