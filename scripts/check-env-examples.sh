#!/usr/bin/env bash
# Env-example drift guard: every env name read by Python/JS code must appear in
# at least one `.env.example` (root or per-service), unless it is platform-
# injected or image-only. This keeps the examples honest as the code grows.
set -euo pipefail
cd "$(dirname "$0")/.."

python3 - <<'PY'
from pathlib import Path
import re
import sys

ROOT = Path(".")
SKIP_PARTS = {".git", ".venv", "node_modules", "tests", "__pycache__", ".pytest_cache"}
ALLOW = {
    # image/runtime internals, not operator configuration
    "NODE_ENV", "PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED", "PIP_NO_CACHE_DIR",
    # set by boot.sh for the downstream binary
    "OPENCODE_DISABLE_AUTOUPDATE", "DISABLE_TELEMETRY", "OPENCODE_DISABLE_MODELS_FETCH",
    # injected by the platform
    "OPENCODE_SESSION_ID", "RAILWAY_SERVICE_NAME",
}

patterns = [
    re.compile(r"os\.environ(?:\.get)?\(\s*['\"]([A-Z][A-Z0-9_]+)['\"]"),
    re.compile(r"os\.getenv\(\s*['\"]([A-Z][A-Z0-9_]+)['\"]"),
    re.compile(r"process\.env\.([A-Z][A-Z0-9_]+)"),
    re.compile(r"process\.env\[\s*['\"]([A-Z][A-Z0-9_]+)['\"]\s*\]"),
]

def code_files():
    for p in ROOT.rglob("*"):
        if p.suffix not in {".py", ".js", ".mjs"}:
            continue
        if SKIP_PARTS & set(p.parts):
            continue
        yield p

used = set()
for p in code_files():
    text = p.read_text(errors="ignore")
    for rx in patterns:
        used.update(rx.findall(text))

examples = set()
for p in ROOT.rglob(".env.example"):
    for line in p.read_text(errors="ignore").splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            line = line.lstrip("#").strip()
        if "=" not in line:
            continue
        key = line.split("=", 1)[0].strip()
        if re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            examples.add(key)

missing = sorted(used - examples - ALLOW)
if missing:
    print("env examples missing for code-read names:")
    for name in missing:
        print(f"  - {name}")
    print("Add each name to the owning service `.env.example` (or the allowlist")
    print("in scripts/check-env-examples.sh if it is platform/image-only).")
    sys.exit(1)

print(f"env examples: {len(used)} code-read names covered; "
      f"{len(examples)} names documented")
PY
