# PiMon

Read-only Raspberry Pi monitoring over SSH. Node.js 18+ and OpenSSH must be installed on the **client**. On the Pi, collection uses Bash and ordinary Linux utilities. If a sensor, service or optional tool is missing, inspect the underlying reading rather than assuming a healthy device.

Set `PIMON_HOST` to your own SSH host or alias. Confirm the host key and configure your normal key-based login first; do not put passwords or keys in this repository.

```sh
node bin/pimon --host raspberrypi
node bin/pimon watch --host raspberrypi
node bin/pimon history
node bin/pimon raw --host raspberrypi --json
```

The collector is sent to remote Bash on standard input; no package is installed on the Pi. The monitor stores history on the client under `$XDG_STATE_HOME/pimon` (default: `~/.local/state/pimon`). The daemon publishes a status file there; use `node bin/pimon status-file` to print its location.

**Optional macOS popup:** run `node bin/pimon daemon --host raspberrypi` in a terminal. Copy `widget/pi-popup.lua` into your Hammerspoon configuration and load it with `require("pi-popup")`. Reload Hammerspoon; press Option-P. No personal launch agent is required or included. Stop the foreground daemon with Ctrl-C.

Run `npm test` for offline fixture and CLI tests. No npm dependencies. Live measurements, widget interaction and SSH reachability are separate integration checks.
