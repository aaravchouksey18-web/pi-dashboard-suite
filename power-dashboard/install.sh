#!/usr/bin/env bash
# Install an unprivileged monitoring service for the current Linux user.
set -euo pipefail
[[ "$(uname -s)" == Linux && "$(id -u)" != 0 ]] || { echo "Run as a normal Linux user." >&2; exit 1; }
command -v systemctl >/dev/null
[[ -x /usr/bin/python3 ]] || { echo "/usr/bin/python3 is required." >&2; exit 1; }
app="$HOME/.local/share/pi-power-dashboard"
units="$HOME/.config/systemd/user"
src="$(cd -- "$(dirname -- "$0")" && pwd)"
umask 077
mkdir -p "$app" "$units"
install -m 700 "$src/power-dash.py" "$app/power-dash.py"
cat > "$units/pi-power-dashboard.service" <<'UNIT'
[Unit]
Description=Raspberry Pi local health dashboard
[Service]
ExecStart=/usr/bin/python3 "%h/.local/share/pi-power-dashboard/power-dash.py"
Environment=POWER_DASH_ENABLE_POWER=0
Environment=POWER_DASH_CONTAINERS=
NoNewPrivileges=yes
UMask=0077
Restart=on-failure
[Install]
WantedBy=default.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now pi-power-dashboard.service
echo "Local dashboard installed. To stop: systemctl --user disable --now pi-power-dashboard.service"
