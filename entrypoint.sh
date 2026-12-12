#!/usr/bin/env bash
set -e

export DISPLAY=:99
export ENABLE_CLOUD_SCHEDULER="${ENABLE_CLOUD_SCHEDULER:-true}"
export HEADLESS_BROWSER="false"

# Start virtual X screen so Chrome runs as a real headed browser (anti-bot safe)
Xvfb :99 -screen 0 1366x900x24 -ac +extension GLX +render -noreset &
sleep 1
fluxbox &
x11vnc -display :99 -forever -shared -nopw -rfbport 5900 -quiet &
websockify --web=/usr/share/novnc/ 6080 localhost:5900 &

# Start nginx single-port router (7860 -> Dashboard 8765 + Live Cloud Browser /vnc/)
nginx -c /app/nginx.conf

# Start Daily Job Apply Studio server
exec python run.py --host 127.0.0.1 --port 8765 --no-browser
