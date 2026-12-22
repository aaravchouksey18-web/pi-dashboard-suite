# Power Dashboard

A Python standard-library web dashboard for a Raspberry Pi. Read-only by default, it serves status on **127.0.0.1:8127**. Seeing the sign-in page does not grant access to readings or actions.

## Run locally

```sh
python3 power-dash.py
```

On the first run a random token is created at `~/.local/state/pi-power-dashboard/token`. Retrieve it privately on the Pi and enter it in the page. Never put a token in a URL or post a screenshot of it. If the token is missing, unreadable or has unsafe permissions, protected requests are refused. Rotate it offline with an owner-only random hex token; it is read on each request.

For access from a laptop, use an authenticated SSH tunnel:

```sh
ssh -N -L 8127:127.0.0.1:8127 raspberrypi
```

Open **http://127.0.0.1:8127** on the laptop. Running the web server alone does not publish a network interface. Do not expose it on a public endpoint.

## Options

| Setting | Purpose |
| --- | --- |
| `PORT` | Loopback listener port; defaults to 8127 |
| `TOKEN_FILE` | Optional alternative token file, private to the service account |
| `POWER_DASH_MOUNTS` | Up to two optional absolute mount points separated by a colon |
| `POWER_DASH_ENABLE_POWER=1` | Allow authenticated reboot/power-off requests, only with separately provisioned local permissions |
| `POWER_DASH_CONTAINERS` | Comma-separated names that authenticated users may restart; empty disables container restarts |

Leave actions off for ordinary monitoring. For power administration, the service user must be permitted to run only the fixed shutdown commands required by the operator's policy; no privilege rules are installed here. Docker access is highly privileged: do not add a dashboard user to the Docker group solely to see container status. Restart controls reject names outside the configured allowlist. Reboot and shutdown interrupt the device.

`bash install.sh` installs an **optional read-only, user-level systemd service** on a Linux host with a working user service manager. It does not configure a firewall, publish a proxy, add sudoers entries, enable container control, or print the token. Skip installation to run in the foreground.
