#!/usr/bin/env bash
# Canonical validation for this repo (panel + bridge + Node scripts).
# Documented in docs/validation.md; run locally (no CI in this repo).
# Steps: compileall -> pytest (per-service venvs) -> node --check loop ->
# gitleaks (if installed) -> git diff --check.
set -euo pipefail

cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-python3}"

# -x skips the per-service .venv directories created below on re-runs.
echo "==> compileall (panel, bridge)"
"$PYTHON" -m compileall -q -x '/\.venv/' panel bridge

echo "==> panel tests"
"$PYTHON" -m venv panel/.venv
panel/.venv/bin/pip install --disable-pip-version-check -q \
  -r panel/requirements.txt 'pytest>=8,<9'
(cd panel && .venv/bin/python -m pytest tests -q)

echo "==> bridge tests"
"$PYTHON" -m venv bridge/.venv
bridge/.venv/bin/pip install --disable-pip-version-check -q \
  -r bridge/requirements-dev.txt
(cd bridge && .venv/bin/python -m pytest tests -q)

# node --check accepts a single file, so loop over every JavaScript file.
echo "==> node --check (per file)"
checked=0
for f in scripts/*.mjs backup/*.js backup/*.mjs; do
  [ -e "$f" ] || continue
  node --check "$f"
  checked=$((checked + 1))
done
if [ "$checked" -eq 0 ]; then
  echo "node --check: no JavaScript files found" >&2
  exit 1
fi
echo "    checked $checked files"

echo "==> env examples"
bash scripts/check-env-examples.sh

echo "==> gitleaks"
if command -v gitleaks >/dev/null 2>&1; then
  gitleaks detect --source . --redact
else
  echo "    gitleaks not installed; skipping secret scan"
fi

echo "==> git diff --check"
git diff --check

echo "All checks passed."
