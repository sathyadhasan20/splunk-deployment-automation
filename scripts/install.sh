#!/usr/bin/env bash
# Installs Splunk Deployer for the current user on Linux, macOS or WSL.
#
#   scripts/install.sh                 install from this checkout
#   scripts/install.sh path/to/file.whl   install from a downloaded release file
#
# It makes a private Python environment in ~/.splunk-deployer/venv and a
# 'splunk-deployer' command in ~/.local/bin. Nothing is installed system-wide.
# Run it again to upgrade. To remove: delete ~/.splunk-deployer/venv and the command.
set -euo pipefail

source="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
home="${SPLUNK_DEPLOYER_HOME:-$HOME/.splunk-deployer}"
python="${PYTHON:-python3}"

if ! command -v "$python" >/dev/null; then
  echo "Python 3.11 or later is needed and '$python' was not found." >&2
  exit 1
fi
if ! "$python" -c 'import sys; raise SystemExit(sys.version_info < (3, 11))'; then
  echo "Python 3.11 or later is needed. Found: $("$python" --version)" >&2
  exit 1
fi

mkdir -p "$home"
if ! "$python" -m venv "$home/venv"; then
  echo "Could not create a Python environment. On Debian or Ubuntu, install the python3-venv package first." >&2
  exit 1
fi
"$home/venv/bin/python" -m pip install --quiet --upgrade pip
"$home/venv/bin/python" -m pip install --quiet --upgrade "$source"

mkdir -p "$HOME/.local/bin"
ln -sf "$home/venv/bin/splunk-deployer" "$HOME/.local/bin/splunk-deployer"

echo "Installed: $("$home/venv/bin/splunk-deployer" --version)"
echo "Start it with:  splunk-deployer"
case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *) echo "Note: $HOME/.local/bin is not on your PATH. Use the full path, or add it to PATH." ;;
esac
