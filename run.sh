#!/bin/bash
# Sets up a private Python environment with the one dependency, then runs arc2dia.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
VENV="$HOME/.cache/arc2dia-venv"
CRYPTOGRAPHY="cryptography>=42,<52"

if ! "$VENV/bin/python" -c "import cryptography" >/dev/null 2>&1; then
  echo "Setting up (one time)..."
  rm -rf "$VENV"
  if command -v uv >/dev/null 2>&1; then
    uv venv -q "$VENV" || { echo "Could not create the Python environment." >&2; exit 1; }
    uv pip install -q --python "$VENV/bin/python" "$CRYPTOGRAPHY" || { echo "Could not install $CRYPTOGRAPHY." >&2; exit 1; }
  else
    if ! /usr/bin/python3 -c "import sys" >/dev/null 2>&1; then
      echo "Python 3 is needed. Run: xcode-select --install   (or install uv: https://docs.astral.sh/uv/)" >&2
      exit 1
    fi
    /usr/bin/python3 -m venv "$VENV" || { echo "Could not create the Python environment." >&2; exit 1; }
    "$VENV/bin/pip" install -q "$CRYPTOGRAPHY" || { echo "Could not install $CRYPTOGRAPHY." >&2; exit 1; }
  fi
fi
exec "$VENV/bin/python" -X utf8 -I "$HERE/arc2dia.py" "$@"
