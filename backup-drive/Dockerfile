# backup-drive - pluggable state-only backup microservice
# python:3.12-slim + rclone + Celery + FastAPI
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    RCLONE_REMOTE=gdrive \
    GDRIVE_FOLDER="backups/workspace" \
    QUEUE_PROVIDER=celery \
    DESTINATION_PROVIDER=gdrive \
    SOURCE_PROVIDER=opencode_backup \
    WORKSPACE_MAX_AGE_DAYS=7 \
    WORKSPACE_RETENTION=14 \
    PORT=8080

WORKDIR /app

# rclone (Google Drive + any other remote) + CA certs
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl rclone libatomic1 \
    && rm -rf /var/lib/apt/lists/* \
    && rclone version

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# API port for Railway; health server also available on :8080 via health.py
EXPOSE 8080

# Run API + worker + beat in one container (separate entrypoints; see README).
# health.py is NOT started here because the FastAPI app already serves
# /health + /ready on $PORT.  Set RUN_HEALTH_ONLY=1 to run just the health server.
CMD ["sh", "entrypoint.sh"]
