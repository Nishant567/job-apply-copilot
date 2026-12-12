#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

export DISPLAY=:99
export ENABLE_CLOUD_SCHEDULER="${ENABLE_CLOUD_SCHEDULER:-true}"
export HEADLESS_BROWSER="false"

# Stop old background services cleanly on restart
pkill -f "Xvfb :99" || true
pkill -f "x11vnc" || true
pkill -f "websockify" || true
pkill -f "copilot-nginx.conf" || true
pkill -f "python run.py" || true
sleep 1

# Start virtual X screen so Chrome runs as a real headed browser (anti-bot safe)
Xvfb :99 -screen 0 1366x900x24 -ac +extension GLX +render -noreset &
sleep 1
fluxbox &
x11vnc -display :99 -forever -shared -nopw -rfbport 5900 -quiet &
websockify --web=/usr/share/novnc/ 6080 localhost:5900 &

# Start nginx single-port router (7860 -> Dashboard 8765 + Live Cloud Browser /vnc/)
mkdir -p /tmp/nginx-client-body /tmp/nginx-proxy /tmp/nginx-fastcgi /tmp/nginx-uwsgi /tmp/nginx-scgi
cp "$SCRIPT_DIR/nginx.conf" /tmp/copilot-nginx.conf
nginx -c /tmp/copilot-nginx.conf

# Start Daily Job Apply Studio server
exec python run.py --host 127.0.0.1 --port 8765 --no-browser
