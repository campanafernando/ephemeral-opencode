#!/bin/sh
set -eu
ART_DIR="${DATA_DIR:-/data}/artifacts"
mkdir -p "$ART_DIR"
for f in restore.mjs backup.mjs watchdog.sh link-helper.mjs; do
  if [ ! -e "$ART_DIR/$f" ] && [ -f "/app/artifacts/$f" ]; then
    cp "/app/artifacts/$f" "$ART_DIR/$f"
    echo "seeded artifact $f"
  fi
done
exec node server.js
