# Pi Dashboard Suite

Three ways to check the same Raspberry Pi: on its terminal, from another machine over SSH, or in a browser. Each runs independently; none requires a cloud account.

![Three independent interfaces: local terminal overview, remote snapshots and history, or private browser status.](docs/figures/interface-map.svg)

| Interface | Runs on | Best for |
| --- | --- | --- |
| [PiDash](pidash/) | Raspberry Pi (or a local demo) | An interactive terminal overview of temperature, Wi-Fi signal, memory, storage and processes |
| [PiMon](pimon/) | A machine with Node.js and SSH | A remote health snapshot, periodic polling, history, and an optional macOS popup |
| [Power Dashboard](power-dashboard/) | Raspberry Pi | A private web status page with optional, explicitly enabled administrative actions |

**Try it without hardware:** `python3 pidash/pidash.py --demo status`. Omit `status` for the interactive demo; press **q** to quit. The demo does not query a Pi or change any radio settings.

**Run the offline checks:** `bash test.sh` (Python 3.9+, Node.js 18+, Bash). No network connection, real SSH session, device, root access or power-control command is needed.

## Privacy and deployment

The live tools display device and network information. Before sharing output, replace hostnames, network names, addresses, paired devices and mount paths. Do not commit tokens, SSH keys, raw status snapshots or history. The web server binds only to loopback and starts with all control actions disabled.

PiMon's package metadata declares MIT. No repository-wide license is asserted for the other components.
