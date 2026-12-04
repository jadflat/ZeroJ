#!/bin/sh
# Build and run the portable mirror hot-loop benchmark (no device, no dependencies).
# Same -O2/-std=gnu99 as the shipped aarch64 fb_mirror build.
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(dirname "$HERE")
SRC="$ROOT/src/native/fb_mirror_bench.c"
ZIG="${ZIG:-C:/Users/djcli/AppData/Local/Microsoft/WinGet/Packages/zig.zig_Microsoft.Winget.Source_8wekyb3d8bbwe/zig-x86_64-windows-0.17.0/zig.exe}"

case $(uname -s) in
  MINGW*|MSYS*|CYGWIN*|Windows*)
    [ -x "$ZIG" ] || { echo "zig not found at $ZIG (override ZIG=)" >&2; exit 1; }
    CC_CMD="$ZIG cc -target x86_64-windows-gnu"
    OUT="$HERE/fb_mirror_bench.exe"
    ;;
  *)
    CC_CMD="${CC:-cc}"
    OUT="$HERE/fb_mirror_bench"
    ;;
esac

$CC_CMD -O2 -std=gnu99 -Wall -Wextra -o "$OUT" "$SRC"
"$OUT"
