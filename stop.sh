#!/bin/bash
# Stop the AODA Shield backend started by start.sh.

cd "$(dirname "$0")" || exit 1

APP_NAME="AODA Shield"
PID_FILE="gunicorn.pid"
WAIT_SECONDS=60

if [ ! -f "$PID_FILE" ]; then
    echo "No PID file found – $APP_NAME is not running"
    exit 0
fi

PID="$(cat "$PID_FILE")"
if ! kill -0 "$PID" 2>/dev/null; then
    echo "$APP_NAME was not running (stale PID $PID) – cleaned up"
    rm -f "$PID_FILE"
    exit 0
fi

echo "Stopping $APP_NAME (PID $PID)…"
kill -TERM "$PID"

# Helper processes started by scans (Playwright driver, Node engine runners, ai-scan) that could be left
# behind if a scan was stuck. Only processes running from this project folder are matched.
cleanup_helpers() {
    local dir; dir="$(pwd)"
    pkill -TERM -f "$dir/(venv|\.venv)/lib/.*/playwright/driver/" 2>/dev/null
    pkill -TERM -f "$dir/node_engines/" 2>/dev/null
}

# Graceful shutdown: running scans are cancelled and marked as interrupted.
for _ in $(seq 1 "$WAIT_SECONDS"); do
    if ! kill -0 "$PID" 2>/dev/null; then
        rm -f "$PID_FILE"
        cleanup_helpers
        echo "$APP_NAME stopped"
        exit 0
    fi
    sleep 1
done

echo "$APP_NAME did not stop within ${WAIT_SECONDS}s – forcing"
pkill -KILL -P "$PID" 2>/dev/null   # workers first, before they get re-parented
kill -KILL "$PID" 2>/dev/null
rm -f "$PID_FILE"
cleanup_helpers
echo "$APP_NAME stopped (forced)"
