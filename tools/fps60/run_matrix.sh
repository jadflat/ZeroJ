#!/bin/sh
# Run the standard PC baseline matrix: panel 0/1, NATIVE inline 0/1, mix/busy.
#
#   run_matrix.sh [--out DIR] [--music DIR] [--cache DIR] [--fps N]
#                 [--keys mix,busy] [--strict] [--force]
#
# Each run gets its own OUT/cfg.json, OUT/cache copy and OUT/shots.  Results:
#   DIR/<run>/run.out, stats.json, shots/...
#   DIR/summary.csv, DIR/summary.md
#
# --cache is a *source* cache copied per run; it is never written.
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
OUT=$HERE/baseline/$(date -u '+%Y%m%d-%H%M%S')
MUSIC=${ZJ_MUSIC:-}
CACHE=${ZJ_CACHE_SRC:-}
FPS=60
KEYS=mix,busy
STRICT=""
FORCE=""

while [ $# -gt 0 ]; do
    case "$1" in
        --out) OUT=$2; shift 2 ;;
        --music) MUSIC=$2; shift 2 ;;
        --cache) CACHE=$2; shift 2 ;;
        --fps) FPS=$2; shift 2 ;;
        --keys) KEYS=$2; shift 2 ;;
        --strict) STRICT="--strict"; shift ;;
        --force) FORCE="--force"; shift ;;
        -h|--help) awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done

if [ -e "$OUT" ] && [ -n "$(ls -A "$OUT" 2>/dev/null)" ] && [ -z "$FORCE" ]; then
    echo "OUT is not empty: $OUT (use a new dir or --force)" >&2
    exit 2
fi
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)

RUNS="panel-v0 panel-v1 native-inline-v0 native-inline-v1 native-async-v0 native-async-v1"
FAILS=0
TOTAL=0
: > "$OUT/matrix.txt"

for keys in $(echo "$KEYS" | tr ',' ' '); do
    for run in $RUNS; do
        view=${run##*-v}
        INLINE=""
        case "$run" in
            panel-*) MODE=--panel ;;
            native-inline-*) MODE=--native; INLINE="--inline 1" ;;
            native-async-*) MODE=--native; INLINE="--inline 0" ;;
        esac
        label="$run-$keys"
        dir="$OUT/$label"
        set -- "$dir" "$MODE" --view "$view" --keys "$keys" --fps "$FPS"
        [ -n "$INLINE" ] && set -- "$@" $INLINE
        [ -n "$MUSIC" ] && set -- "$@" --music "$MUSIC"
        [ -n "$CACHE" ] && set -- "$@" --cache "$CACHE"
        [ -n "$STRICT" ] && set -- "$@" $STRICT
        [ -n "$FORCE" ] && set -- "$@" $FORCE
        echo "sh run_pc.sh $*" >> "$OUT/matrix.txt"
        sh "$HERE/run_pc.sh" "$@"
        rc=$?
        TOTAL=$((TOTAL + 1))
        [ "$rc" -ne 0 ] && FAILS=$((FAILS + 1))
    done
done

echo
python "$HERE/summarize.py" "$OUT"
SRC=$?
echo
if [ "$FAILS" -eq 0 ] && [ "$SRC" -eq 0 ]; then
    echo "MATRIX PASS: $TOTAL/$TOTAL runs"
    echo "results: $OUT"
    exit 0
fi
echo "MATRIX FAIL: $FAILS/$TOTAL run(s) failed"
echo "results: $OUT"
exit 1
