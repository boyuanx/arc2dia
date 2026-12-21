#!/bin/bash
# Build a relocatable runtime for each architecture in a fresh app bundle.
set -euo pipefail
CACHE="$1"
OUT="$2"
VERSION=3.13.11
command -v uv >/dev/null || { echo "Install uv to build the bundled app." >&2; exit 1; }

for arch in arm64 x86_64; do
  target="$arch"
  crypto=48.0.1  # Last compatible Intel wheel in the supported range.
  if [[ "$arch" == arm64 ]]; then
    target=aarch64
    crypto=51.0.1
  fi
  key="cpython-$VERSION-macos-$target-none"
  uv python install --no-bin --install-dir "$CACHE" "$key"
  src="$CACHE/$key"
  dest="$OUT/$arch"
  stdlib="$dest/lib/python3.13"
  mkdir -p "$dest/bin" "$stdlib"
  cp "$src/bin/python3.13" "$dest/bin/"
  cp "$src/lib/libpython3.13.dylib" "$dest/lib/"
  # uv records its installation directory in the dylib ID.
  install_name_tool -id @rpath/libpython3.13.dylib "$dest/lib/libpython3.13.dylib"
  rsync -a --exclude site-packages --exclude __pycache__ --exclude ensurepip \
    --exclude tkinter --exclude '_tkinter.*' --exclude idlelib --exclude 'config-*' \
    "$src/lib/python3.13/" "$stdlib/"
  # Resolve uv's build-time prefix against the installed bundle after relocation.
  /usr/bin/python3 - "$stdlib/_sysconfigdata__darwin_darwin.py" "$src" <<'PYTHON'
from pathlib import Path
import sys
config = Path(sys.argv[1])
text = config.read_text().replace(str(Path(sys.argv[2]).resolve()), "@APP_PREFIX@")
config.write_text(text + """
import sys
for key, value in build_time_vars.items():
    if isinstance(value, str):
        build_time_vars[key] = value.replace("@APP_PREFIX@", sys.base_prefix)
""")
PYTHON
  MACOSX_DEPLOYMENT_TARGET=13.0 uv pip install --no-config --target "$stdlib/site-packages" \
    --python-version 3.13 --python-platform "$target-apple-darwin" --only-binary :all: \
    --link-mode copy "cryptography==$crypto" cffi==2.1.1 pycparser==3.12
  # The cffi build helper embeds the developer's interpreter in its shebang.
  rm -f "$stdlib/site-packages/bin/cffi-gen-src"
  find "$dest" -type f \( -name '*.so' -o -name '*.dylib' -o -name python3.13 \) -print0 |
    while IFS= read -r -d '' file; do
      lipo "$file" -verify_arch "$arch"
      codesign --force --sign - "$file"
    done
done
