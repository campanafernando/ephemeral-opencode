# Telegram bot — long polling, non-root, SQLite history on /data.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data \
    HEALTH_PORT=0 \
    BOT_DRY_RUN=0

WORKDIR /app

RUN groupadd --system --gid 10001 bot \
    && useradd --system --uid 10001 --gid bot --home-dir /app --shell /bin/false bot \
    && mkdir -p /data \
    && chown -R bot:bot /data

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && apt-get update \
    && apt-get install -y --no-install-recommends gosu \
    && rm -rf /var/lib/apt/lists/*

COPY --chown=bot:bot . .
RUN chmod +x /app/entrypoint.sh

# Entrypoint drops privileges to uid/gid 10001 after fixing /data ownership.

# Railway mounts the persistent volume at /data.  The Dockerfile creates it
# owned by the bot user; if the platform pre-creates it as root, the deploy
# runbook documents how to fix the volume ownership (see README).
# NOTE: do not declare Dockerfile VOLUME; Railway manages volumes and rejects it.

# Long polling needs no inbound port.  If HEALTH_PORT is set, /health and
# /ready are served for platform checks; with HEALTH_PORT=0 the check is a
# no-op and the process is supervised by logs/restart policy.
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import os,sys,urllib.request; p=int(os.environ.get('HEALTH_PORT','0') or 0); sys.exit(0 if not p else (0 if urllib.request.urlopen('http://127.0.0.1:%d/health' % p, timeout=3).status == 200 else 1))"

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["python", "app.py"]
