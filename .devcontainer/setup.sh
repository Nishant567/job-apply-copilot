#!/usr/bin/env bash
set -e

sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  nginx \
  xvfb \
  fluxbox \
  x11vnc \
  novnc \
  websockify

pip install --no-cache-dir -r requirements.txt
playwright install chromium
sudo playwright install-deps chromium

mkdir -p data/resumes data/browser_profile
chmod +x entrypoint.sh
