#!/bin/sh
# Smoke test: one panel run and one NATIVE (inline) run with a short script.
# Fails if the app crashes, stats are missing, shots are missing, or shot sizes
# are wrong.  Keeps its logs under a fresh unique directory and prints the path.
#
#   smoke.sh [--music DIR] [--cache DIR] [--out DIR]
#
# Music defaults like run_pc.sh (ZJ_MUSIC, tools/fps60/media, ~/djmusic).
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
MUSIC=${ZJ_MUSIC:-}
CACHE=${ZJ_CACHE_SRC:-}
OUT=""

while [ $# -gt 0 ]; do
    case "$1" in
        --music) MUSIC=$2; shift 2 ;;
        --cache) CACHE=$2; shift 2 ;;
        --out) OUT=$2; shift 2 ;;
        -h|--help) awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done

if [ -z "$OUT" ]; then
    OUT=$(mktemp -d "${TMPDIR:-/tmp}/zj60-smoke.XXXXXX") || exit 2
fi
mkdir -p "$OUT"

FAIL=0
ARGS=""
[ -n "$MUSIC" ] && ARGS="--music $MUSIC"
[ -n "$CACHE" ] && ARGS="$ARGS --cache $CACHE"

check_png() {
    python - "$1" "$2" "$3" <<'PY'
import sys
from PIL import Image
path, w, h = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
try:
    im = Image.open(path)
except OSError as exc:
    print(f"FAIL shot {path}: {exc}")
    sys.exit(1)
ok = im.size == (w, h)
print(f"{'PASS' if ok else 'FAIL'} shot {path}: {im.size[0]}x{im.size[1]} (want {w}x{h})")
sys.exit(0 if ok else 1)
PY
}

echo "== smoke: panel Twin"
# shellcheck disable=SC2086
sh "$HERE/run_pc.sh" "$OUT/panel" --panel --view 1 --keys smoke $ARGS || FAIL=1
check_png "$OUT/panel/shots/smoke.png" 640 340 || FAIL=1

echo
echo "== smoke: NATIVE Twin, inline compose"
# shellcheck disable=SC2086
sh "$HERE/run_pc.sh" "$OUT/native" --native --view 1 --inline 1 --keys smoke $ARGS || FAIL=1
check_png "$OUT/native/shots/smoke.png" 1920 1020 || FAIL=1
check_png "$OUT/native/shots/smoke_panel.png" 640 340 || FAIL=1

echo
if [ "$FAIL" -eq 0 ]; then
    echo "SMOKE PASS: $OUT"
    exit 0
fi
echo "SMOKE FAIL: see $OUT"
exit 1
