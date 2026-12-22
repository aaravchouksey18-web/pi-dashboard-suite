#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
tmp="$(mktemp -d)"
trap 'rm -r -- "$tmp"' EXIT
export PYTHONDONTWRITEBYTECODE=1 XDG_CACHE_HOME="$tmp/cache" XDG_STATE_HOME="$tmp/state"
python3 -B -m unittest discover -s pidash/tests -q
python3 -B -m unittest discover -s power-dashboard/tests -q
node pimon/test/run.js
node pimon/test/cli.js
bash -n power-dashboard/install.sh
bash -n pimon/lib/collect.sh
bash -n pidash/deploy.sh
