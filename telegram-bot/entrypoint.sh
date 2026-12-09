#!/bin/sh
# Railway mounts the volume as root; the bot runs as uid/gid 10001.
# Fix ownership on boot, then drop privileges before exec.
set -e
if [ "$(id -u)" = "0" ]; then
  mkdir -p /data
  chown -R 10001:10001 /data 2>/dev/null || true
  exec gosu 10001:10001 "$@"
fi
exec "$@"
