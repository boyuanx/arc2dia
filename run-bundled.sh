#!/bin/bash
# Installed as Resources/run.sh. Never bootstrap or download a missing runtime.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd -P)"
PYTHON="$HERE/runtime/$(/usr/bin/uname -m)/bin/python3.13"
if [[ ! -x "$PYTHON" ]]; then
  echo "ERROR: The bundled Python runtime is missing. Download a fresh copy of Arc to Dia." >&2
  exit 1
fi
exec "$PYTHON" -I -B -X utf8 "$HERE/arc2dia.py" "$@"
