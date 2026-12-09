#!/usr/bin/env bash
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
git config core.hooksPath scripts/git-hooks
echo "git hooks installed: core.hooksPath=scripts/git-hooks (pre-push validates main/develop)"
