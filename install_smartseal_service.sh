#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
    echo "Run with sudo: sudo bash install_smartseal_service.sh" >&2
    exit 1
fi

service_user="${SUDO_USER:-}"
if [[ -z "${service_user}" || "${service_user}" == "root" ]]; then
    echo "Run this script with sudo from the normal Pi user account." >&2
    exit 1
fi

project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Prefer the repository virtual environment so the service uses its installed
# BLE, camera, database, and dashboard dependencies after boot.
python_bin="${project_dir}/.venv/bin/python"
if [[ ! -x "${python_bin}" ]]; then
    python_bin="/usr/bin/python3"
fi

unit_file="/etc/systemd/system/smartseal.service"
cat > "${unit_file}" <<EOF
[Unit]
Description=SmartSeal dashboard (always on) and BLE gateway (started with the button or dashboard)
After=network-online.target bluetooth.target
Wants=network-online.target bluetooth.target
# Stop a broken deployment from restarting forever and filling the system log.
StartLimitIntervalSec=60
StartLimitBurst=5

[Service]
Type=simple
User=${service_user}
WorkingDirectory=${project_dir}
# Keep files created by the gateway private and prevent privilege escalation.
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
Environment=SMARTSEAL_DASHBOARD_HOST=0.0.0.0
Environment=SMARTSEAL_DASHBOARD_PORT=5000
Environment=SMARTSEAL_SIMULATION=0
# Starts the dashboard at boot; a gateway session starts with the push button
# on GPIO 2 (pin 3) or the dashboard's Start session button. The user must be
# in the "gpio" group for the button.
ExecStart=${python_bin} ${project_dir}/run_smartseal.py
Restart=on-failure
RestartSec=5
# Stop only run_smartseal.py; it stops the gateway cleanly so the session
# is archived before anything is killed.
KillMode=mixed
TimeoutStopSec=60

[Install]
WantedBy=multi-user.target
EOF

chmod 0644 "${unit_file}"
systemctl daemon-reload
systemctl enable --now smartseal.service
echo "SmartSeal is enabled at boot and running now: open http://<pi-ip-address>:5000 on the local network."
echo "To keep LAN viewing and optionally configure Tailscale HTTPS, run enable_smartseal_tailscale.sh."
echo "Start a session with the button on GPIO 2 (pin 3) or the dashboard's Start session button."
