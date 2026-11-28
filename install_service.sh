#!/usr/bin/env bash
# Install OpenWrt Builder as a systemd service
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
SERVICE_NAME="openwrt-builder"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
USER="$(whoami)"

if [ ! -f "${APP_DIR}/app.py" ]; then
    echo "ERROR: ${APP_DIR}/app.py not found"
    exit 1
fi

cat > "${SERVICE_FILE}" <<EOF
[Unit]
Description=OpenWrt Custom Firmware Builder
After=network.target
Wants=network.target

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
ExecStart=${APP_DIR}/venv/bin/python3 ${APP_DIR}/app.py
Restart=always
RestartSec=5
User=${USER}
Environment=PYTHONUNBUFFERED=1
Environment=PORT=5000
Environment=HOST=0.0.0.0

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "${SERVICE_NAME}"
systemctl start "${SERVICE_NAME}"

echo "=== OpenWrt Builder installed as systemd service ==="
echo "Service: ${SERVICE_NAME}"
echo "Status:  systemctl status ${SERVICE_NAME}"
echo "Logs:    journalctl -u ${SERVICE_NAME} -f"
echo "URL:     http://$(hostname -I | awk '{print $1}'):5000"
