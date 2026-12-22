# PiDash

A dependency-free Python terminal dashboard for Linux/Raspberry Pi. Use it locally or on the Pi through an interactive SSH terminal. Some live readings depend on optional system utilities such as `vcgencmd`, `nmcli` and `bluetoothctl`.

```sh
python3 pidash.py --demo status       # no hardware access
python3 pidash.py --demo              # interactive demo
python3 pidash.py                     # live view on the Pi
python3 pidash.py --help
```

The overview shows temperature, memory, storage and Wi-Fi signal. Press **p** for Health, **d** for Details, **o** for Overview and **q** to quit. Unknown readings remain distinct from disconnected devices. Wi-Fi is display-only in the interactive dashboard. Explicit command-line radio controls are separate; changing Wi-Fi on an SSH session can disconnect it.

For a local user install on the Pi: `install -Dm755 pidash.py ~/.local/bin/pidash` (GNU install). Add that directory to your PATH. There is no automatic service or privileged install.

Alternatively run `bash deploy.sh SSH_HOST` from this folder on your laptop. It copies the script to the same user-local path on the selected Pi and replaces any existing user-local `pidash` there. No service is started.
