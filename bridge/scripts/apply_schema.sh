#!/usr/bin/env bash
# Apply the canonical schema to the database in DATABASE_URL.
# Usage: scripts/apply_schema.sh /path/to/schema.sql
set -euo pipefail

: "${DATABASE_URL:?DATABASE_URL is required}"
SCHEMA="${1:?usage: apply_schema.sh path/to/schema.sql}"

test -f "$SCHEMA" || { echo "schema not found: $SCHEMA" >&2; exit 2; }

psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f "$SCHEMA"
