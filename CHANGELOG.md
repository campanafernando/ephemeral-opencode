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
  - Minimal CI workflow template `docs/ci-workflow.yml` (Ubuntu, Python 3.12,
    Node 20, pinned gitleaks CLI) running the same script.
  - `CODE_OF_CONDUCT.md` (Contributor Covenant 2.1) and a GitHub bug
    report issue template (`.github/ISSUE_TEMPLATE/`).

### Changed

- `CONTRIBUTING.md` rewritten around the single canonical validation
  flow (`bash scripts/check.sh` -> `docs/validation.md`).
