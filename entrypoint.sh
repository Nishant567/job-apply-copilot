#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

export DISPLAY=:99
export ENABLE_CLOUD_SCHEDULER="${ENABLE_CLOUD_SCHEDULER:-true}"
export HEADLESS_BROWSER="false"

# Cleanly stop any duplicate background services & release ports 5900/6080/7860/8765
pkill -9 -x nginx || true
pkill -9 -f "Xvfb :99" || true
pkill -9 -f "x11vnc" || true
pkill -9 -f "websockify" || true
pkill -9 -f "fluxbox" || true
pkill -9 -f "python run.py" || true
rm -f /tmp/.X99-lock /tmp/.X11-unix/X99 /tmp/copilot-nginx.pid
sleep 1

# Start virtual X screen so Chrome runs as a real headed browser (anti-bot safe)
Xvfb :99 -screen 0 1366x900x24 -ac +extension GLX +extension RANDR +render -noreset >/tmp/xvfb.log 2>&1 &
sleep 2
fluxbox >/tmp/fluxbox.log 2>&1 &

# Keep x11vnc resilient against XDamage/SHM crashes and auto-restart if needed
(
  while true; do
    x11vnc -display :99 -forever -shared -nopw -rfbport 5900 -noxdamage -noxfixes -noxrecord -wait 20 -defer 20 -quiet || true
    sleep 1
  done
) >/tmp/x11vnc.log 2>&1 &

# Keep websockify alive with heartbeat for Codespaces HTTPS proxy stability
(
  while true; do
    websockify --heartbeat=20 --web=/usr/share/novnc/ 6080 localhost:5900 || true
    sleep 1
  done
) >/tmp/websockify.log 2>&1 &

# Start nginx single-port router (7860 -> Dashboard 8765 + Live Cloud Browser /vnc/)
mkdir -p /tmp/nginx-client-body /tmp/nginx-proxy /tmp/nginx-fastcgi /tmp/nginx-uwsgi /tmp/nginx-scgi
cp "$SCRIPT_DIR/nginx.conf" /tmp/copilot-nginx.conf
nginx -c /tmp/copilot-nginx.conf

# Start Daily Job Apply Studio server
exec python run.py --host 127.0.0.1 --port 8765 --no-browser
