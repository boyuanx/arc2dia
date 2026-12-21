#!/bin/bash
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd -P)"
CHECKOUT="$(printf '%s' "$HERE" | /usr/bin/cksum | /usr/bin/cut -d ' ' -f 1)"
CACHE="$HOME/Library/Caches/arc2dia/$CHECKOUT"
BUNDLE_ID="local.arc2dia.assistant.$CHECKOUT"
if [[ "${1:-}" == --release ]]; then
  CACHE="$HERE/build/release"
  BUNDLE_ID="com.github.boyuanx.arc2dia"
elif [[ "${1:-}" == --build ]]; then
  CACHE="$HERE/build"
fi
mkdir -p "$CACHE"
BUILD="$(mktemp -d "$CACHE/.build.XXXXXX")"
trap 'rm -rf "$BUILD"' EXIT
APP="$CACHE/Arc to Dia.app"
if [[ "${1:-}" == --build || "${1:-}" == --release ]]; then
  APP="$BUILD/Arc to Dia.app"
fi
BINARY="$APP/Contents/MacOS/Arc2Dia"
ICON="$APP/Contents/Resources/AppIcon.icns"

if [[ ! -x "$BINARY" || ! -f "$APP/Contents/Info.plist" || ! -f "$ICON" || "$HERE/AppIcon.png" -nt "$ICON" || "$HERE/UI.swift" -nt "$BINARY" || "$HERE/Arc2Dia.command" -nt "$BINARY" ]]; then
  if ! /usr/bin/xcode-select -p >/dev/null 2>&1; then
    echo "Install Apple's Command Line Tools with xcode-select --install, then open Arc2Dia.command again." >&2
    exit 1
  fi

  echo "Building the Arc to Dia assistant…"
  compile_ui() {
    /usr/bin/swiftc -target "$1-apple-macosx13.0" -O -parse-as-library -module-cache-path "$BUILD/modules" "$HERE/UI.swift" -o "$2"
  }
  if [[ "${1:-}" == --release ]]; then
    compile_ui arm64 "$BUILD/arm64"
    compile_ui x86_64 "$BUILD/x86_64"
    /usr/bin/lipo -create "$BUILD/arm64" "$BUILD/x86_64" -output "$BUILD/Arc2Dia"
  else
    compile_ui "$(uname -m)" "$BUILD/Arc2Dia"
  fi

  SET="$BUILD/AppIcon.iconset"
  mkdir "$SET"
  for size in 16 32 128 256 512; do
    /usr/bin/sips -Z "$size" "$HERE/AppIcon.png" --out "$SET/icon_${size}x${size}.png" >/dev/null
    /usr/bin/sips -Z "$((size * 2))" "$HERE/AppIcon.png" --out "$SET/icon_${size}x${size}@2x.png" >/dev/null
  done
  /usr/bin/iconutil -c icns "$SET" -o "$BUILD/AppIcon.icns"

  cat > "$BUILD/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "https://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleExecutable</key>
  <string>Arc2Dia</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon.icns</string>
  <key>CFBundleIdentifier</key>
  <string>$BUNDLE_ID</string>
  <key>CFBundleShortVersionString</key>
  <string>0.2.0</string>
  <key>CFBundleVersion</key>
  <string>2</string>
  <key>CFBundleName</key>
  <string>Arc to Dia</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
</dict>
</plist>
PLIST

  mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
  mv -f "$BUILD/AppIcon.icns" "$ICON"
  mv -f "$BUILD/Info.plist" "$APP/Contents/Info.plist"
  mv -f "$BUILD/Arc2Dia" "$BINARY"
fi

if [[ "${1:-}" == --build || "${1:-}" == --release ]]; then
  RES="$APP/Contents/Resources"
  "$HERE/bundle-python.sh" "$HERE/build/python" "$RES/runtime"
  cp "$HERE/run-bundled.sh" "$RES/run.sh"
  cp "$HERE/arc2dia.py" "$RES/"
  "$RES/run.sh" --help >/dev/null
  /usr/bin/codesign --force --sign - "$APP"
  /usr/bin/codesign --verify --strict --all-architectures "$APP"
  DEST="$CACHE/Arc to Dia.app"
  # Serialize publication and keep the previous build outside the cleanup trap.
  /usr/bin/python3 - "$APP" "$DEST" <<'PYTHON'
import fcntl, shutil, sys, tempfile
from pathlib import Path

app, dest = map(Path, sys.argv[1:])
with (dest.parent / ".publish.lock").open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    if dest.exists():
        previous = Path(tempfile.mkdtemp(prefix=".previous.", dir=dest.parent))
        dest.rename(previous / dest.name)
        try:
            app.rename(dest)
        except BaseException:
            if not dest.exists():
                (previous / dest.name).rename(dest)
            raise
        shutil.rmtree(previous)
    else:
        app.rename(dest)
PYTHON
  echo "$DEST"
else
  /usr/bin/open "$APP" --args "$HERE" "$PATH"
fi
