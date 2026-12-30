#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

export DISPLAY=:99
export ENABLE_CLOUD_SCHEDULER="${ENABLE_CLOUD_SCHEDULER:-true}"
export HEADLESS_BROWSER="false"

PID_FILE="/tmp/copilot-vnc.pids"

# Stop previous watchdog loops cleanly so duplicate processes never fight over ports
if [ -f "$PID_FILE" ]; then
  while read -r old_pid; do
    if [ -n "$old_pid" ] && kill -0 "$old_pid" 2>/dev/null; then
      kill -9 "$old_pid" 2>/dev/null || true
    fi
  done < "$PID_FILE"
  rm -f "$PID_FILE"
fi

pkill -9 -x nginx || true
pkill -9 -x Xvfb || true
pkill -9 -x x11vnc || true
pkill -9 -x websockify || true
pkill -9 -x fluxbox || true
pkill -9 -f "python.*run\.py" || true
rm -f /tmp/.X99-lock /tmp/.X11-unix/X99 /tmp/copilot-nginx.pid
rm -f "$SCRIPT_DIR/data/browser_profile/SingletonLock" "$SCRIPT_DIR/data/browser_profile/SingletonSocket" "$SCRIPT_DIR/data/browser_profile/SingletonCookie"
sleep 1

# Start virtual X screen so Chrome runs as a real headed browser (anti-bot safe)
Xvfb :99 -screen 0 1366x900x24 -ac +extension GLX +extension RANDR +render -noreset >/tmp/xvfb.log 2>&1 &
echo $! >> "$PID_FILE"
sleep 2

fluxbox >/tmp/fluxbox.log 2>&1 &
echo $! >> "$PID_FILE"

# Keep x11vnc bound cleanly on IPv4 127.0.0.1:5900 with -xkb for full virtual Xvfb keyboard/password typing & mouse input
(
  while true; do
    x11vnc -display :99 -listen 127.0.0.1 -rfbport 5900 -forever -shared -nopw -xkb -skip_lockkeys -repeat -noxdamage -noxfixes -wait 20 -defer 20 || true
    sleep 1
  done
) >/tmp/x11vnc.log 2>&1 &
echo $! >> "$PID_FILE"

# Keep websockify proxying :6080 -> 127.0.0.1:5900 cleanly with heartbeat
(
  while true; do
    websockify --heartbeat=20 --web=/usr/share/novnc/ 6080 127.0.0.1:5900 || true
    sleep 1
  done
) >/tmp/websockify.log 2>&1 &
echo $! >> "$PID_FILE"

# Start nginx single-port router (7860 -> Dashboard 8765 + Live Cloud Browser /vnc/)
mkdir -p /tmp/nginx-client-body /tmp/nginx-proxy /tmp/nginx-fastcgi /tmp/nginx-uwsgi /tmp/nginx-scgi
cp "$SCRIPT_DIR/nginx.conf" /tmp/copilot-nginx.conf
nginx -c /tmp/copilot-nginx.conf

# Start Daily Job Apply Studio server
exec python run.py --host 127.0.0.1 --port 8765 --no-browser
