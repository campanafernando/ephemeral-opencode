#!/bin/sh
# backup-drive container entrypoint.
# Runs API (uvicorn) + Celery worker + Celery beat in one container.
# Separate entrypoints remain available: `python worker.py`, `python beat.py`,
# `uvicorn api:app`, `python health.py`.  No secrets are printed.
set -eu

PORT="${PORT:-8080}"

if [ "${RUN_HEALTH_ONLY:-0}" = "1" ]; then
    exec python health.py
fi

# Optional private CV materialization.  The source and destination are
# environment-provided; neither path nor file content is logged.  A missing
# CV must not prevent the API/worker from starting (apply fails closed).
if [ -n "${LINKEDIN_CV_DRIVE_PATH:-}" ] && [ -n "${LINKEDIN_CV_PATH:-}" ]; then
    # Download in the background: rclone/Drive can be slow and must not block
    # the API healthcheck.  Apply fails closed with missing_cv until the file
    # is ready; no path or content is logged.
    (
        mkdir -p "$(dirname "$LINKEDIN_CV_PATH")"
        if rclone copyto "$LINKEDIN_CV_DRIVE_PATH" "$LINKEDIN_CV_PATH" >/dev/null 2>&1; then
            chmod 600 "$LINKEDIN_CV_PATH" 2>/dev/null || true
        fi
    ) &
fi

# 1) API (enqueues only) on $PORT, exposing /health + /ready
uvicorn api:app --host 0.0.0.0 --port "$PORT" &
API_PID=$!

# 2) Celery worker (executes tasks)
python worker.py &
WORKER_PID=$!

# 3) Celery beat (enqueues schedules)
python beat.py &
BEAT_PID=$!

term() {
    echo "shutting down..."
    kill "$API_PID" "$WORKER_PID" "$BEAT_PID" 2>/dev/null || true
}
trap term TERM INT

# wait for any child to exit; then shut the rest down
wait "$API_PID" "$WORKER_PID" "$BEAT_PID" 2>/dev/null || true
term
wait 2>/dev/null || true
