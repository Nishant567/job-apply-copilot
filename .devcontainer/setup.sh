#!/usr/bin/env bash
set -e

echo "=== Installing system packages for Cloud Browser Screen ==="
sudo rm -f /etc/apt/sources.list.d/yarn.list || true
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  nginx \
  xvfb \
  fluxbox \
  x11vnc \
  novnc \
  websockify

echo "=== Installing Python dependencies & Chromium ==="
pip install --no-cache-dir -r requirements.txt
PW_BIN="$(which playwright || echo "$HOME/.local/bin/playwright")"
"$PW_BIN" install chromium
sudo env "PATH=$PATH" "$PW_BIN" install-deps chromium || true

mkdir -p data/resumes data/browser_profile
chmod +x entrypoint.sh
echo "=== Setup complete ==="
