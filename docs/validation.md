# Validation

One canonical, reproducible check block for the default profile
(`panel` + `bridge`, plus the default Node scripts). CI runs the same
script, so local and CI results match. See
[CONTRIBUTING.md](../CONTRIBUTING.md) for how to contribute.

## Prerequisites

- Python 3.12 (`python3` on `PATH`; override with `PYTHON=...`)
- Node 20 (`node` on `PATH`)
- git
- Optional locally: `gitleaks` (CI installs a pinned version; when it is
  absent the local run skips the secret scan and says so)

On Debian/Ubuntu, if venv creation fails, install the venv support
package first (e.g. `sudo apt install python3-venv python3-pip`).

## Run it

From the repository root, on a clean clone:

```sh
bash scripts/check.sh
```

`scripts/check.sh` is the single source of truth — do not copy a
diverging variant into other docs; link here instead.

## What it does

1. **Compile** — `python3 -m compileall -q panel bridge` (skips the
   per-service `.venv` directories `step 2` creates, so re-runs stay
   fast).
2. **Panel tests** — creates/reuses `panel/.venv`, installs
   `panel/requirements.txt` plus `pytest>=8,<9` (`panel/` has no
   `requirements-dev.txt`, so pytest is installed explicitly), then runs
   `pytest tests -q`.
3. **Bridge tests** — creates/reuses `bridge/.venv`, installs
   `bridge/requirements-dev.txt` (which includes `requirements.txt` and
   pytest), then runs `pytest tests -q`.
4. **Syntax-check JavaScript** — `node --check` takes a single file, so
   the script loops over every file in `scripts/*.mjs`, `backup/*.js`,
   and `backup/*.mjs` and checks them one by one. (Passing a glob to a
   single `node --check` invocation would only check the first file.)
5. **Secret scan** — `gitleaks detect --source . --redact` when gitleaks
   is installed. Findings fail the run; allowlist entries in
   `.gitleaks.toml` are only for confirmed test-fixture false positives,
   never for a real credential (rotate a real leak instead).
6. **Whitespace** — `git diff --check` catches whitespace errors and
   unresolved conflict markers in the working tree.

The venvs (`.venv/`, `__pycache__/`, `.pytest_cache/`) are gitignored,
so running the script does not dirty the tree.

## Scope

This block covers the default profile only. Legacy/optional components
(`backup-drive`, `gateway`, `telegram-bot`, `session-bridge`) keep their
own suites and are not part of the canonical block; run those separately
when working on them. The CI workflow is kept as
[`docs/ci-workflow.yml`](ci-workflow.yml) (pushing to `.github/workflows/`
needs GitHub `workflow` scope); copy it there when your token/account has
that scope. It runs this same script on Python 3.12 + Node 20 with
gitleaks installed, and fails on any step error.
