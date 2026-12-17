#!/bin/bash
# Sets up a private Python environment with the one dependency, then runs arc2dia.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
VENV="$HOME/.cache/arc2dia-venv"
if [ ! -x "$VENV/bin/python" ] || ! "$VENV/bin/python" -c "import cryptography" 2>/dev/null; then
  echo "Setting up (one time)..."
  if command -v uv >/dev/null; then
    uv venv -q "$VENV" && uv pip install -q --python "$VENV/bin/python" cryptography
  else
    /usr/bin/python3 -m venv "$VENV" && "$VENV/bin/pip" install -q cryptography
  fi
fi
exec "$VENV/bin/python" -I "$HERE/arc2dia.py" "$@"
