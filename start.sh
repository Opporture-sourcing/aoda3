#!/bin/bash
# Start the AODA Shield backend (FastAPI + frontend) with gunicorn in the background.
# Host and port come from APP_HOST / APP_PORT in .env (defaults 127.0.0.1:8000).
# Usage: ./start.sh                  (uses .env)
#        APP_PORT=9000 ./start.sh    (one-off override)

cd "$(dirname "$0")" || exit 1

# Read one KEY=value from .env without sourcing it (other values may contain special characters).
env_value() {
    [ -f .env ] || return
    grep -E "^[[:space:]]*$1[[:space:]]*=" .env | tail -n 1 | cut -d= -f2- \
        | sed -E 's/[[:space:]]+#.*$//; s/^[[:space:]]+|[[:space:]]+$//g; s/^"(.*)"$/\1/; s/^'"'"'(.*)'"'"'$/\1/'
}

APP_NAME="AODA Shield"
HOST="${APP_HOST:-$(env_value APP_HOST)}"; HOST="${HOST:-127.0.0.1}"
PORT="${APP_PORT:-$(env_value APP_PORT)}"; PORT="${PORT:-8000}"
if ! [[ "$PORT" =~ ^[0-9]+$ ]] || [ "$PORT" -lt 1 ] || [ "$PORT" -gt 65535 ]; then
    echo "Invalid APP_PORT '$PORT' in .env"; exit 1
fi
PID_FILE="gunicorn.pid"
LOG_FILE="gunicorn.log"

# Virtualenv: "venv" on the server, ".venv" locally.
if [ -d venv ]; then VENV="venv"; elif [ -d .venv ]; then VENV=".venv"; else
    echo "No virtualenv found (venv/ or .venv/). Create it and run: pip install -r backend/requirements.txt"
    exit 1
fi

if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    echo "$APP_NAME is already running (PID $(cat "$PID_FILE"))"
    exit 0
fi
rm -f "$PID_FILE"

source "$VENV/bin/activate"

# IMPORTANT: keep --workers 1. Scan queue, rate limit and egress proxy live in process memory, and a
# worker restart marks in-progress scans as failed – multiple workers would interfere with each other.
# One async worker still handles many requests and scans concurrently.
"./$VENV/bin/gunicorn" backend.main:app \
  -k uvicorn.workers.UvicornWorker \
  --workers 1 \
  --bind "$HOST:$PORT" \
  --timeout 300 \
  --graceful-timeout 300 \
  --keep-alive 75 \
  --daemon \
  --log-file "$LOG_FILE" \
  --pid "$PID_FILE"

# Wait for the PID file and a healthy response.
for _ in $(seq 1 30); do
    if [ -f "$PID_FILE" ] && curl -fsS "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then
        echo "$APP_NAME started on http://$HOST:$PORT (PID $(cat "$PID_FILE"))"
        exit 0
    fi
    sleep 1
done

echo "$APP_NAME did not become healthy within 30 s – check $LOG_FILE and data/logs/aoda_shield.log"
exit 1
