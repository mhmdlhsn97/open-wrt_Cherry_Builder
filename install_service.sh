#!/usr/bin/env bash
# Install OpenWrt Builder as a systemd service
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
SERVICE_NAME="openwrt-builder"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
SERVICE_USER="${SUDO_USER:-$(id -un)}"
PYTHON_BIN="${APP_DIR}/venv/bin/python3"

if [ ! -f "${APP_DIR}/app.py" ]; then
    echo "ERROR: ${APP_DIR}/app.py not found"
    exit 1
fi
if [ ! -f "${APP_DIR}/requirements.txt" ]; then
    echo "ERROR: ${APP_DIR}/requirements.txt not found"
    exit 1
fi

SYSTEM_PYTHON="$(command -v python3 || true)"
if [ -z "${SYSTEM_PYTHON}" ]; then
    echo "ERROR: python3 is required to create the virtual environment"
    exit 1
fi

if [ ! -x "${PYTHON_BIN}" ]; then
    echo "Creating Python virtual environment..."
    if ! "${SYSTEM_PYTHON}" -m venv "${APP_DIR}/venv"; then
        echo "ERROR: Failed to create the virtual environment; service was not installed." >&2
        exit 1
    fi
fi

if ! "${PYTHON_BIN}" -m pip install --disable-pip-version-check -r "${APP_DIR}/requirements.txt"; then
    echo "ERROR: Failed to install Python requirements; service was not installed." >&2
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
ExecStart=${PYTHON_BIN} ${APP_DIR}/app.py
Restart=always
RestartSec=5
User=${SERVICE_USER}
Environment=PYTHONUNBUFFERED=1
Environment=PORT=5000
Environment=HOST=0.0.0.0
Environment=LANG=C.UTF-8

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
