# opencode-backup — snapshots + link registry + artifacts + workspace state
# Node 22 (node:sqlite DatabaseSync). No secrets baked in; BACKUP_TOKEN is
# required at runtime via env. Persistent volume expected at /data.
FROM node:22-slim

ENV NODE_ENV=production \
    PORT=8080 \
    DATA_DIR=/data

WORKDIR /app

COPY package.json ./
COPY server.js ./
COPY link-payload.js ./
COPY artifacts ./artifacts
COPY entrypoint.sh ./entrypoint.sh

# Runtime needs tar/gzip for snapshot packing; ca-certs for TLS.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates tar gzip \
 && rm -rf /var/lib/apt/lists/*

# The Railway volume is mounted root-owned; the current production service runs
# as root. If you want to drop privileges, add an entrypoint that chowns /data
# before switching user (the image alone cannot change the mounted volume).
# Railway rejects Dockerfile VOLUME; the service mounts its volume at /data.
EXPOSE 8080

ENTRYPOINT ["sh", "/app/entrypoint.sh"]
