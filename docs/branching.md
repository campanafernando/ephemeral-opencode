# Branching and release flow

- **`develop`** — integration branch. Feature/fix branches merge here first.
  Every change must pass the local canonical check before merge:
  `bash scripts/check.sh`.
- **`main`** — stable/release branch. Only fast-forward/merge from `develop`
  after the check passes. Tag releases on `main` (`vX.Y.Z`).
- **No direct commits to `main`.** Hotfixes go through `develop` or a
  `hotfix/*` branch with the same check.
- **Deploy only from `main`.** The future Railway CI/CD runner (or the
  OpenCode deploy watcher) may observe deployment changes, but it never
  deploys from `develop` automatically.
- **CI is OpenCode-only and zero-cost**: see [opencode-ci.md](opencode-ci.md).
- **GitHub CI is intentionally not included** in this repo. The expected
  runner is a separate Railway-hosted CI/CD project; until it exists, run
  `scripts/check.sh` locally and record the result in the PR.
- Public repo: this `ephemeral-opencode`; private operator workspace:
  `EPHEMERAL` (personal data, instance state, handoffs). Do not add
  instance data to this repo.
