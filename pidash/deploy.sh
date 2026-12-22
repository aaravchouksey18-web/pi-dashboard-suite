#!/usr/bin/env bash
# Explicit user-local install; does not start a service or modify the SSH config.
set -euo pipefail
if [[ $# != 1 || -z "$1" || "$1" == -* ]]; then
  echo "Usage: bash deploy.sh SSH_HOST" >&2
  exit 2
fi
src="$(cd -- "$(dirname -- "$0")" && pwd)/pidash.py"
ssh -- "$1" 'set -eu
umask 077
dir="$HOME/.local/bin"
mkdir -p "$dir"
tmp=$(mktemp "$dir/.pidash.XXXXXX")
trap '\''rm -f -- "$tmp"'\'' EXIT
cat > "$tmp"
chmod 755 "$tmp"
mv -f -- "$tmp" "$dir/pidash"
trap - EXIT' < "$src"
echo "Installed ~/.local/bin/pidash on the requested host."
