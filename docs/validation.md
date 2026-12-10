# Validation

One canonical, reproducible check block for this repo
(`panel` + `bridge`, plus the Node scripts). Run it locally; there is no
CI in this repository. See [CONTRIBUTING.md](../CONTRIBUTING.md) for how
to contribute.

## Prerequisites

- Python 3.12 with `venv`/`ensurepip` (Debian/Ubuntu: `python3-venv`;
  `python3` on `PATH`; override with `PYTHON=...`)
- Node 20 (`node` on `PATH`)
- git
- Optional locally: `gitleaks` (when it is absent the local run skips the
  secret scan and says so)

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
5. **Env examples** — `scripts/check-env-examples.sh` checks that every
   env name read by Python/JS code appears in at least one `.env.example`
   (root or per-service), with a small allowlist for platform/image-only
   names. New code envs fail the check until the examples catch up.
6. **Secret scan** — `gitleaks detect --source . --redact` when gitleaks
   is installed. Findings fail the run; allowlist entries in
   `.gitleaks.toml` are only for confirmed test-fixture false positives,
   never for a real credential (rotate a real leak instead).
7. **Whitespace** — `git diff --check` catches whitespace errors and
   unresolved conflict markers in the working tree.

The venvs (`.venv/`, `__pycache__/`, `.pytest_cache/`) are gitignored,
so running the script does not dirty the tree.

## Scope

This block covers everything in this public repo. Run
`scripts/check.sh` locally; there is no hosted CI runner here. The
maintainer's OpenCode-only automation runs the same checks daily (see
[docs/opencode-ci.md](opencode-ci.md)).
