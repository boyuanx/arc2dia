#!/bin/bash
# Run from the checkout against an unpacked app, including paths with spaces.
set -euo pipefail
APP="${1:-build/release/Arc to Dia.app}"
RES="$APP/Contents/Resources"
codesign --verify --strict --all-architectures "$APP"
cmp run-bundled.sh "$RES/run.sh"
cmp arc2dia.py "$RES/arc2dia.py"
for arch in arm64 x86_64; do
  lipo "$APP/Contents/MacOS/Arc2Dia" -verify_arch "$arch"
  root="$RES/runtime/$arch"
  test -x "$root/bin/python3.13"
  test -f "$root/lib/python3.13/LICENSE.txt"
  test -f "$root/lib/python3.13/site-packages/cryptography/hazmat/bindings/_rust.abi3.so"
  find "$root" -type f \( -name '*.so' -o -name '*.dylib' -o -name python3.13 \) -print0 |
    while IFS= read -r -d '' file; do
      lipo "$file" -verify_arch "$arch"
      codesign --verify --strict "$file"
    done
done
TEMP="$(mktemp -d)"
trap 'rm -rf "$TEMP"' EXIT
mkdir "$TEMP/home"
clean_env() {
  /usr/bin/env -i HOME="$TEMP/home" PATH=/usr/bin:/bin:/usr/sbin:/sbin \
    PYTHONHOME=/missing PYTHONPATH=/missing "$@"
}
clean_env "$RES/run.sh" --help >/dev/null
if clean_env "$RES/run.sh" --dry-run >"$TEMP/log" 2>&1; then exit 1; fi
grep -qF "no Arc data found at $TEMP/home/" "$TEMP/log"
test ! -e "$TEMP/home/.cache"
clean_env "$RES/runtime/$(uname -m)/bin/python3.13" -I -B -c '
import pathlib, sys, sysconfig, unittest
import cryptography, cffi, _cffi_backend, pycparser, sqlite3
prefix = pathlib.Path(sys.executable).resolve().parents[1]
assert pathlib.Path(sysconfig.get_config_var("prefix")) == prefix
assert all(pathlib.Path(p).resolve().is_relative_to(prefix) for p in sys.path)
sys.path.insert(0, sys.argv[1])
import arc2dia
assert pathlib.Path(arc2dia.__file__).resolve().parent == pathlib.Path(sys.argv[1]).resolve()
suite = unittest.defaultTestLoader.discover(".", pattern="test_*.py")
assert suite.countTestCases()
sys.exit(not unittest.TextTestRunner().run(suite).wasSuccessful())
' "$RES"
codesign --verify --strict --all-architectures "$APP"
