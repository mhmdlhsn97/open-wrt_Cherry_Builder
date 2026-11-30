#!/usr/bin/env bash
# Install OpenWrt Builder as a systemd service
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
SERVICE_NAME="openwrt-builder"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
SERVICE_USER="${SUDO_USER:-$(id -un)}"
PORT="${PORT:-5000}"
BIND_HOST="${HOST:-0.0.0.0}"
PYTHON_BIN="${APP_DIR}/venv/bin/python3"

if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: this installer writes to ${SERVICE_FILE}; run it with sudo." >&2
    echo "       sudo ${APP_DIR}/install_service.sh" >&2
    exit 1
fi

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
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
ExecStart=${PYTHON_BIN} ${APP_DIR}/app.py --host ${BIND_HOST} --port ${PORT}
Restart=always
RestartSec=5
User=${SERVICE_USER}
Environment=PYTHONUNBUFFERED=1
Environment=HOST=${BIND_HOST}
Environment=PORT=${PORT}
Environment=DEBUG=false
Environment=LANG=C.UTF-8

[Install]
WantedBy=multi-user.target
EOF

# Open the port when a supported firewall is present so LAN clients can connect.
if command -v ufw >/dev/null 2>&1; then
    ufw allow "${PORT}/tcp" >/dev/null 2>&1 || true
elif command -v firewall-cmd >/dev/null 2>&1; then
    firewall-cmd --permanent --add-port="${PORT}/tcp" >/dev/null 2>&1 || true
    firewall-cmd --reload >/dev/null 2>&1 || true
fi

systemctl daemon-reload
systemctl enable "${SERVICE_NAME}"
systemctl restart "${SERVICE_NAME}"

LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
if [ -z "${LAN_IP}" ]; then
    LAN_IP="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "src") {print $(i + 1); exit}}')"
fi

echo "=== OpenWrt Builder installed as systemd service ==="
echo "Service: ${SERVICE_NAME} (user: ${SERVICE_USER})"
echo "Bind:    ${BIND_HOST}:${PORT}"
echo "Status:  systemctl status ${SERVICE_NAME}"
echo "Logs:    journalctl -u ${SERVICE_NAME} -f"
echo "URL:     http://${LAN_IP:-<host-ip>}:${PORT}"
if [ "${BIND_HOST}" = "127.0.0.1" ] || [ "${BIND_HOST}" = "localhost" ]; then
    echo "WARNING: bound to loopback only (HOST=${BIND_HOST}); LAN clients cannot connect."
fi
