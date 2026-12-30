#!/usr/bin/env bash
set -euo pipefail

# One-command zero-hassle setup for Oracle Cloud Always-Free Ubuntu VM (ARM64 or AMD).
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_DIR"

echo "=== 1. Ensuring 2GB Swap (prevents Chromium OOM on 1GB VMs) ==="
if [ ! -f /swapfile ] && [ "$(awk '/MemTotal/ {print $2}' /proc/meminfo)" -lt 3145728 ]; then
  sudo fallocate -l 2G /swapfile || sudo dd if=/dev/zero of=/swapfile bs=1M count=2048
  sudo chmod 600 /swapfile
  sudo mkswap /swapfile
  sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

echo "=== 2. Installing Docker + Compose Plugin (if missing) ==="
if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER" || true
fi

echo "=== 3. Opening Port 7860 in Ubuntu iptables Firewall ==="
if command -v iptables >/dev/null 2>&1; then
  if ! sudo iptables -C INPUT -p tcp --dport 7860 -j ACCEPT >/dev/null 2>&1; then
    sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 7860 -j ACCEPT || sudo iptables -I INPUT 1 -p tcp --dport 7860 -j ACCEPT
  fi
  if command -v netfilter-persistent >/dev/null 2>&1; then
    sudo netfilter-persistent save || true
  fi
fi

echo "=== 4. Preparing Persistent Data Folders ==="
mkdir -p "$REPO_DIR/data/resumes" "$REPO_DIR/data/browser_profile"
chmod -R u+rwX,go+rX "$REPO_DIR/data"

if [ ! -f "$REPO_DIR/.env" ]; then
  echo "=== 5. Configure .env Secrets (press Enter to keep optional blank) ==="
  read -r -p "Set Dashboard Access PIN (required for public IP security, e.g. 4829): " PIN_VAL
  while [ -z "${PIN_VAL// /}" ]; do
    read -r -p "PIN cannot be blank on a public cloud IP. Enter numeric PIN: " PIN_VAL
  done
  read -r -p "Gmail Address [nishantupadhya567@gmail.com]: " GMAIL_VAL
  GMAIL_VAL="${GMAIL_VAL:-nishantupadhya567@gmail.com}"
  read -r -s -p "Gmail 16-char App Password: " APPPW_VAL
  echo ""
  read -r -s -p "Gemini API Key (optional, AIza...): " GEMINI_VAL
  echo ""
  cat > "$REPO_DIR/.env" <<EOF
COPILOT_ACCESS_PIN=${PIN_VAL}
GMAIL_USER=${GMAIL_VAL}
GMAIL_APP_PASSWORD=${APPPW_VAL}
GEMINI_API_KEY=${GEMINI_VAL}
EOF
  chmod 600 "$REPO_DIR/.env"
fi

echo "=== 6. Building & Starting Always-On Container ==="
if sudo docker info >/dev/null 2>&1; then
  sudo docker compose up -d --build
else
  docker compose up -d --build
fi

echo "=== 7. Waiting for Live Healthcheck ==="
for _ in $(seq 1 30); do
  if curl -sf http://127.0.0.1:7860/api/auth-status >/dev/null 2>&1; then
    PUB_IP="$(curl -sf https://api.ipify.org || echo '<YOUR_ORACLE_PUBLIC_IP>')"
    echo ""
    echo "READY! Dashboard is live 24x7 at:"
    echo "  http://${PUB_IP}:7860/"
    echo "IMPORTANT: In Oracle Cloud Console -> Networking -> VCN -> Security List -> Add Ingress Rule:"
    echo "  Source CIDR: 0.0.0.0/0 | IP Protocol: TCP | Destination Port Range: 7860"
    exit 0
  fi
  sleep 2
done

echo "Container started, check logs with: sudo docker compose logs -f"
