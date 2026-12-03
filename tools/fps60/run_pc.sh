#!/bin/sh
# Run one ZeroJ PC benchmark and parse its CZDJ_STATS output.
#
#   run_pc.sh OUT [--panel|--native] [--view 0|1] [--keys mix|busy|FILE]
#              [--inline 0|1] [--fps N] [--scale N] [--music DIR] [--cache DIR]
#              [--require a,b] [--no-shots] [--strict] [--force] [--timeout S]
#
# OUT must be new (or empty) unless --force: every run gets its own config,
# cache copy and shots, so runs cannot overwrite or warm each other.
#
# Paths (all optional, no repository absolute paths are baked in):
#   ZJ_APP        default <repo>/src/app/czdj.py
#   ZJ_PYTHON     default: python
#   ZJ_MUSIC      music folder; default <this dir>/media, else ~/djmusic
#   ZJ_CACHE_SRC  warm analysis cache copied into OUT/cache (the source is never written)
#
# Exit: 0 = PASS (no crash, stats present, shots present), 1 = FAIL, 2 = usage.
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)

OUT=""
HIRES=0
VIEW=1
KEYS="mix"
INLINE=1
FPS=60
SCALE=6
MUSIC=${ZJ_MUSIC:-}
CACHE_SRC=${ZJ_CACHE_SRC:-}
REQUIRE=""
SHOTS=1
STRICT=0
FORCE=0
TIMEOUT=120
LABEL=""
PYTHON=${ZJ_PYTHON:-python}
APP=${ZJ_APP:-$ROOT/src/app/czdj.py}

usage() {
    awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"
    exit 2
}

while [ $# -gt 0 ]; do
    case "$1" in
        --panel) HIRES=0; shift ;;
        --native) HIRES=1; shift ;;
        --hires) HIRES=$2; shift 2 ;;
        --view) VIEW=$2; shift 2 ;;
        --keys) KEYS=$2; shift 2 ;;
        --inline) INLINE=$2; shift 2 ;;
        --fps) FPS=$2; shift 2 ;;
        --scale) SCALE=$2; shift 2 ;;
        --music) MUSIC=$2; shift 2 ;;
        --cache) CACHE_SRC=$2; shift 2 ;;
        --require) REQUIRE=$2; shift 2 ;;
        --no-shots) SHOTS=0; shift ;;
        --strict) STRICT=1; shift ;;
        --force) FORCE=1; shift ;;
        --timeout) TIMEOUT=$2; shift 2 ;;
        --label) LABEL=$2; shift 2 ;;
        -h|--help) usage ;;
        -*) echo "unknown option: $1" >&2; usage ;;
        *) OUT=$1; shift ;;
    esac
done

[ -n "$OUT" ] || { echo "missing OUT directory" >&2; usage; }
[ -f "$APP" ] || { echo "app not found: $APP (set ZJ_APP)" >&2; exit 2; }
case "$HIRES" in 0|1) ;; *) echo "--hires/--panel/--native must give 0 or 1" >&2; exit 2 ;; esac
case "$VIEW" in 0|1) ;; *) echo "--view must be 0 or 1" >&2; exit 2 ;; esac
case "$INLINE" in 0|1) ;; *) echo "--inline must be 0 or 1" >&2; exit 2 ;; esac

if [ -z "$MUSIC" ]; then
    if [ -d "$HERE/media" ]; then MUSIC=$HERE/media
    elif [ -d "$HOME/djmusic" ]; then MUSIC=$HOME/djmusic
    else
        echo "no music folder: pass --music DIR or set ZJ_MUSIC" >&2
        exit 2
    fi
fi
[ -d "$MUSIC" ] || { echo "music folder not found: $MUSIC" >&2; exit 2; }

case "$KEYS" in
    */*|*.keys) KEYS_FILE=$KEYS ;;
    *) KEYS_FILE=$HERE/keys/$KEYS.keys ;;
esac
[ -f "$KEYS_FILE" ] || { echo "keys file not found: $KEYS_FILE" >&2; exit 2; }

if [ -e "$OUT" ] && [ -n "$(ls -A "$OUT" 2>/dev/null)" ] && [ "$FORCE" -ne 1 ]; then
    echo "OUT is not empty: $OUT (use a new dir or --force)" >&2
    exit 2
fi
mkdir -p "$OUT/shots" "$OUT/cache"
OUT=$(cd "$OUT" && pwd)
if [ "$FORCE" -eq 1 ]; then
    rm -rf "$OUT/shots" "$OUT/cache"
    mkdir -p "$OUT/shots" "$OUT/cache"
fi

# Per-run analysis cache: a copy of an optional warm cache. The shared cache is read-only.
if [ -n "$CACHE_SRC" ] && [ -d "$CACHE_SRC" ]; then
    cp -R "$CACHE_SRC/." "$OUT/cache/" 2>/dev/null || true
    # The source cache may hold logs from other sessions; this run starts fresh.
    rm -f "$OUT/cache/crash.log" "$OUT/cache/dropouts.log"
fi

# One config per run, generated from cfg_base.json (view / look / music folder).
NATIVE=""
[ "$HIRES" -eq 1 ] && NATIVE="--native"
"$PYTHON" "$HERE/make_cfg.py" "$OUT/cfg.json" --music "$MUSIC" --view "$VIEW" $NATIVE || exit 2

[ -n "$LABEL" ] || LABEL=$(basename "$OUT")
{
    echo "label $LABEL"
    echo "started $(date -u '+%Y-%m-%dT%H:%M:%SZ')"
    echo "repo $ROOT"
    echo "app $APP"
    echo "git $(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
    echo "python $("$PYTHON" -c 'import sys; print(sys.version.split()[0])')"
    echo "hires $HIRES"
    echo "view $VIEW"
    echo "inline $INLINE"
    echo "fps $FPS"
    echo "scale $SCALE"
    echo "keys $KEYS_FILE"
    echo "music $MUSIC"
    echo "cache_src ${CACHE_SRC:-none}"
} > "$OUT/meta.txt"

echo "== $LABEL: HIRES=$HIRES VIEW=$VIEW INLINE=$INLINE FPS=$FPS"
if [ "$SHOTS" -eq 1 ] && [ -z "$REQUIRE" ]; then
    case "$KEYS" in
        mix) REQUIRE=mixA,mixB ;;
        busy) REQUIRE=busy ;;
        smoke) REQUIRE=smoke ;;
    esac
fi

TIMEOUT_BIN=$(command -v timeout 2>/dev/null || true)
run_app() {
    if [ -n "$TIMEOUT_BIN" ] && [ "$TIMEOUT" -gt 0 ]; then
        "$TIMEOUT_BIN" "$TIMEOUT" "$PYTHON" -B "$APP"
    else
        "$PYTHON" -B "$APP"
    fi
}

export CZDJ_MUSIC="$MUSIC"
export CZDJ_CFG="$OUT/cfg.json"
export CZDJ_CACHE="$OUT/cache"
export CZDJ_SCRIPT="$KEYS_FILE"
export CZDJ_SHOT="$OUT/shots"
export CZDJ_STATS=1
export CZDJ_FPS="$FPS"
export CZDJ_HIRES="$HIRES"
export CZDJ_SCALE="$SCALE"
export PYTHONDONTWRITEBYTECODE=1
# czdj.py reads CZDJ_HDINLINE with bool(os.environ.get(...)): even "0" is true,
# so the async path must leave the variable unset.
if [ "$INLINE" -eq 1 ]; then
    export CZDJ_HDINLINE=1
else
    unset CZDJ_HDINLINE
fi

run_app > "$OUT/run.out" 2>&1
RC=$?
echo "app_rc=$RC" >> "$OUT/meta.txt"

set -- "$OUT/run.out" --json "$OUT/stats.json" --label "$LABEL" --app-rc "$RC"
[ "$SHOTS" -eq 1 ] && set -- "$@" --shots "$OUT/shots"
[ -n "$REQUIRE" ] && set -- "$@" --require "$REQUIRE"
[ "$STRICT" -eq 1 ] && set -- "$@" --strict

"$PYTHON" "$HERE/parse_stats.py" "$@"
PRC=$?

grep -E '^scroll |^jog |^panel ' "$OUT/run.out" | tail -3

# The per-run cache copy is disposable. Keep only the app's small logs.
if [ "${ZJ_KEEP_CACHE:-0}" != "1" ]; then
    for f in crash.log dropouts.log; do
        [ -f "$OUT/cache/$f" ] && cp "$OUT/cache/$f" "$OUT/$f"
    done
    rm -rf "$OUT/cache"
fi
echo "logs: $OUT"
exit "$PRC"
