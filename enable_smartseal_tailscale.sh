#!/usr/bin/env bash
set -euo pipefail

# Enable LAN viewing even when Tailscale is unavailable. If Tailscale is online,
# also configure its private HTTPS route for sign-in and management actions.
if [[ "${EUID}" -ne 0 ]]; then
    echo "Run with sudo: sudo bash enable_smartseal_tailscale.sh" >&2
    exit 1
fi

unit_file="/etc/systemd/system/smartseal.service"
dropin_dir="${unit_file}.d"
dropin_file="${dropin_dir}/10-tailscale-private-dashboard.conf"

if [[ ! -f "${unit_file}" ]]; then
    echo "${unit_file} is missing. Install the SmartSeal service first." >&2
    exit 1
fi
had_dropin=0
backup_file=""
if [[ -e "${dropin_file}" ]]; then
    if [[ "$(grep -vc '^[[:space:]]*$' "${dropin_file}")" -ne 3 ]] ||
       ! grep -Fxq '[Service]' "${dropin_file}" ||
       ! grep -Eq '^Environment=SMARTSEAL_DASHBOARD_HOST=(127\.0\.0\.1|0\.0\.0\.0)$' "${dropin_file}" ||
       ! grep -Fxq 'Environment=SMARTSEAL_DASHBOARD_HTTPS=1' "${dropin_file}"; then
        echo "${dropin_file} contains custom settings; refusing to overwrite it." >&2
        exit 1
    fi
    had_dropin=1
    backup_file="$(mktemp)"
    cp -p "${dropin_file}" "${backup_file}"
fi

mkdir -p "${dropin_dir}"
cat >"${dropin_file}" <<'EOF'
[Service]
Environment=SMARTSEAL_DASHBOARD_HOST=0.0.0.0
Environment=SMARTSEAL_DASHBOARD_HTTPS=1
EOF
chmod 0644 "${dropin_file}"

rollback() {
    if [[ "${had_dropin}" -eq 1 ]]; then
        cp -p "${backup_file}" "${dropin_file}"
    else
        rm -f "${dropin_file}"
    fi
    systemctl daemon-reload
    systemctl restart smartseal.service || true
}

systemctl daemon-reload
if ! systemctl restart smartseal.service; then
    rollback
    [[ -z "${backup_file}" ]] || rm -f "${backup_file}"
    echo "SmartSeal did not restart; restored the previous service configuration." >&2
    exit 1
fi

tailscale_message="Tailscale is unavailable; LAN viewing is enabled."
if command -v tailscale >/dev/null 2>&1 && tailscale ip -4 >/dev/null 2>&1; then
    if serve_status="$(tailscale serve status --json 2>/dev/null)"; then
        if python3 -c 'import json,sys; sys.exit(0 if not json.load(sys.stdin) else 1)' <<<"${serve_status}"; then
            if tailscale serve --bg 5000; then
                tailscale_message="Tailscale Serve is configured for private HTTPS."
            else
                tailscale_message="LAN viewing is enabled, but Tailscale Serve setup failed."
            fi
        elif [[ "${serve_status}" == *"127.0.0.1:5000"* || "${serve_status}" == *"localhost:5000"* ]]; then
            tailscale_message="The existing SmartSeal Tailscale route is retained."
        else
            tailscale_message="LAN viewing is enabled; an unrelated Tailscale Serve route was left unchanged."
        fi
    else
        tailscale_message="LAN viewing is enabled; Tailscale Serve status could not be read, so its configuration was left unchanged."
    fi
fi

[[ -z "${backup_file}" ]] || rm -f "${backup_file}"

echo
echo "LAN dashboard viewing is available at http://<pi-ip-address>:5000."
echo "${tailscale_message}"
if command -v tailscale >/dev/null 2>&1 && tailscale ip -4 >/dev/null 2>&1; then
    tailscale serve status || true
fi
echo
echo "Secure cookies prevent login over the plain-HTTP LAN address. Use HTTPS for management."
echo "Do not enable Funnel or forward port 5000 on your router."
