# OpenCode-only CI/CD (zero cost)

No paid CI runner and no GitHub Actions. The pipeline is local + OpenCode
automations on the existing instance.

## 1. Pre-push gate (local, free)

Install once per clone:

```sh
bash scripts/install-git-hooks.sh
```

`core.hooksPath=scripts/git-hooks`; `pre-push` runs `scripts/check.sh`
whenever a push targets `main` or `develop`. A failing check blocks the push.
Use `git push --no-verify` only for an emergency, and record why.

## 2. Branch flow

- `develop` — integration; checks before push/PR.
- `main` — stable/release; deploy only from here; tag `vX.Y.Z`.

## 3. Deploy watcher (OpenCode automation)

`railway-deploy-watch` (OpenCode automation, 10 min) watches the deployments
of the core services and other hosted projects and prompts the orchestrator
when a deployment id changes. It never deploys automatically. Rollback and
release decisions stay with the orchestrator.

## 4. Daily validation (OpenCode automation)

`ephemeral-ci-daily` prompts the orchestrator once a day to fetch
`develop`/`main`, run `scripts/check.sh` in the public worktree, and report
failures. It is a check, not a deploy; zero extra infrastructure.

## 5. Release

1. Merge into `develop`; `pre-push` runs checks.
2. Merge `develop` → `main`; checks run again.
3. Tag `vX.Y.Z` on `main`.
4. Deploy only from `main` with the normal Railway/opencode procedure and
   rollback plan.

No CI project, no runner, no extra billing.
