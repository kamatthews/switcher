#!/usr/bin/env bash
# Install the switcher with uv and seed an empty roster. Safe to run again.
# Usage: install.sh [--seed-roster FILE]
#   --seed-roster FILE   start the roster from FILE instead of empty (an existing roster is never overwritten)
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)

seed=""
while [ $# -gt 0 ]; do
  case "$1" in
    --seed-roster)
      [ $# -ge 2 ] || { echo "--seed-roster needs a file" >&2; exit 2; }
      seed=$2; shift ;;
    *) echo "usage: install.sh [--seed-roster FILE]" >&2; exit 2 ;;
  esac
  shift
done

# Checked before anything is changed, so a refusal leaves the machine as it was.
command -v uv >/dev/null 2>&1 || { echo "install uv first: https://docs.astral.sh/uv/" >&2; exit 1; }
[ -z "$seed" ] || [ -f "$seed" ] || { echo "no such roster file: $seed" >&2; exit 1; }

uv tool install --editable "$HERE"

# The per-user part (roster, Ghostty keybinds, status-line snippet) lives in the package, so a wheel install gets it too.
# Tests point SWITCHER_SETUP_CMD at the repo's code, since their stub uv installs nothing.
if [ -n "${SWITCHER_SETUP_CMD:-}" ]; then
  read -ra setup_cmd <<<"$SWITCHER_SETUP_CMD"
else
  setup_cmd=("$(uv tool dir --bin)/switcher")
fi
"${setup_cmd[@]}" setup ${seed:+--seed-roster "$seed"}

echo
echo "installed from $HERE. Start it with: switcher up"
