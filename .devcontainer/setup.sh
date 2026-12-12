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
  websockify \
  libatk1.0-0 \
  libatk-bridge2.0-0 \
  libcups2 \
  libdrm2 \
  libxkbcommon0 \
  libxcomposite1 \
  libxdamage1 \
  libxfixes3 \
  libxrandr2 \
  libgbm1 \
  libasound2 \
  libpango-1.0-0 \
  libcairo2 \
  libnss3 \
  libnspr4 \
  fonts-liberation

echo "=== Installing Python dependencies & Chromium ==="
pip install --no-cache-dir -r requirements.txt
PW_BIN="$(which playwright || echo "$HOME/.local/bin/playwright")"
"$PW_BIN" install chromium
sudo env "PATH=$PATH" "$PW_BIN" install-deps chromium || true

mkdir -p data/resumes data/browser_profile
chmod +x entrypoint.sh
echo "=== Setup complete ==="
