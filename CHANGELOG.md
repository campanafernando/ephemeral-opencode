# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Initial entry — **whitelabel hardening**: reproducible open-source
  hygiene for the default profile.
  - Canonical validation script `scripts/check.sh` and its documentation
    in `docs/validation.md`: `compileall` for `panel`/`bridge`, pytest
    for both services with dev dependencies installed explicitly, a
    per-file `node --check` loop, `gitleaks detect` when available, and
    `git diff --check`.
  - Local validation only; no CI is included in this repository.
  - `CODE_OF_CONDUCT.md` (Contributor Covenant 2.1).
  - Legacy and operator-specific modules are not part of this public
    snapshot; they live in the maintainer's private workspace.
- **Browser:** Selkies-only L0 lifecycle, with `scripts/browser-on-demand.sh`
  (`stop`/`start`/`status`) and a documented on-demand profile. The noVNC/L2
  design is rejected/removed; the phone uses the Selkies web UI.
- **Bridge/mobile:** `/api/mobile/*` surface (login, link, status, browser,
  sales, backup) as an optional panel replacement; bridge sales ingestion and
  summary contract with platform webhooks.
- **Lean profile:** v2 `opencode.json` patch removes the host-platform MCP
  entry instead of only disabling it; authenticated watchdog probe; hourly DB
  backup expectation; workspace-backup wake/retry/backoff; 3 local backups.
- **Docs:** `docs/README.md` index, `docs/configuration.md` (env model),
  `docs/deployment-profiles.md` (recipe vs reference profile), open-source
  section in the README, corrected `SECURITY.md` branch/release model,
  service `.env.example` files (root + per service), an env-example drift
  guard in `scripts/check.sh`, and GitHub issue/PR templates.

### Changed

- `CONTRIBUTING.md` rewritten around the single canonical validation
  flow (`bash scripts/check.sh` -> `docs/validation.md`).
- `README.md` now separates the reusable whitelabel recipe from the
  maintainer's reference deployment and links license/governance.
- Browser/architecture/deploy/cost docs updated for Selkies-only on-demand
  and the lean profile; outdated browser L2/noVNC references removed.
