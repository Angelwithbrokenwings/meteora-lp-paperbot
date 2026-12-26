#!/usr/bin/env bash
set -euo pipefail

# Installs and starts the Meteora DLMM Paper Trading Bot as a systemd service on Ubuntu VPS.
# Usage (on VPS):
#   DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..." bash install_vps.sh [strategy] [capital_sol] [interval_sec]

STRATEGY="${1:-swing}"
CAPITAL_SOL="${2:-20}"
INTERVAL_SEC="${3:-60}"
SUMMARY_EVERY_MIN="${4:-60}"
APP_DIR="/opt/meteora-lp-paperbot"

if [[ -z "${DISCORD_WEBHOOK_URL:-}" ]]; then
  echo "ERROR: DISCORD_WEBHOOK_URL env var is required."
  echo "Example: DISCORD_WEBHOOK_URL='https://discord.com/api/webhooks/...' bash install_vps.sh swing 20 60"
  exit 1
fi

echo "==> Installing Meteora DLMM PaperBot to ${APP_DIR}..."
sudo mkdir -p "${APP_DIR}"
sudo cp -r ./* "${APP_DIR}/"
sudo chown -R ubuntu:ubuntu "${APP_DIR}"

cat <<EOF > "${APP_DIR}/.env"
DISCORD_WEBHOOK_URL=${DISCORD_WEBHOOK_URL}
STRATEGY=${STRATEGY}
CAPITAL_SOL=${CAPITAL_SOL}
INTERVAL_SEC=${INTERVAL_SEC}
SUMMARY_EVERY_MIN=${SUMMARY_EVERY_MIN}
EOF
chmod 600 "${APP_DIR}/.env"

sudo cp "${APP_DIR}/deploy/meteora-paperbot.service" /etc/systemd/system/meteora-paperbot.service
sudo systemctl daemon-reload
sudo systemctl enable meteora-paperbot.service
sudo systemctl restart meteora-paperbot.service

sleep 2
sudo systemctl --no-pager status meteora-paperbot.service || true
echo ""
echo "==> Done! Live logs command:"
echo "    journalctl -u meteora-paperbot -f"
echo "==> Check portfolio status command:"
echo "    python3 ${APP_DIR}/bot.py --status"
