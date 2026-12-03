#!/bin/sh
# Device checklist run (to be used on the Cardputer Zero, not from the PC).
#
#   run_device.sh panel|native OUT [--music DIR] [--cache DIR] [--app DIR]
#                 [--load library|restore] [--seconds 30] [--python CMD]
#
# panel  : built-in 320x170 panel, real FbScreen + panel motion thread (no HDMI)
# native : NATIVE 1080, HdmiScreen + NativeOut + waveform/jog threads + live panel
#
# It runs a silent CZDJ_WAV test sink (no speaker, no PipeWire routing), a 30 s
# scripted load of two tracks (jog nudge + crossfade), then quits and parses
# CZDJ_STATS, including the scroll / jog / panel worker lines.  Shots go to
# OUT/shots via CZDJ_SHOTDIR, so the real screen classes are used (CZDJ_SHOT is
# unset: with a script, that would select the PC test screen).
#
# --load restore uses the saved last_tracks path instead of the library:
# it writes them into OUT/cfg.json and has no script; the run is stopped with
# SIGTERM after --seconds, and the app still flushes stats and config.
#
# No network setup, no sudo.  Nothing outside OUT is written except the
# analysis cache (default ~/.cache/czdj, read for speed); pass --cache to override.
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
APP_DIR=${ZJ_APP_DIR:-/usr/lib/cz-dj}
MUSIC=${ZJ_MUSIC:-$HOME/djmusic}
CACHE=${ZJ_CACHE:-$HOME/.cache/czdj}
LOAD=library
SECS=30
PYTHON=${ZJ_PYTHON:-python3}
MODE=""
OUT=""

while [ $# -gt 0 ]; do
    case "$1" in
        panel|native) MODE=$1; shift ;;
        --music) MUSIC=$2; shift 2 ;;
        --cache) CACHE=$2; shift 2 ;;
        --app) APP_DIR=$2; shift 2 ;;
        --load) LOAD=$2; shift 2 ;;
        --seconds) SECS=$2; shift 2 ;;
        --python) PYTHON=$2; shift 2 ;;
        -h|--help) awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; exit 0 ;;
        -*) echo "unknown option: $1" >&2; exit 2 ;;
        *) OUT=$1; shift ;;
    esac
done

[ -n "$MODE" ] && [ -n "$OUT" ] || { echo "usage: run_device.sh panel|native OUT [options]" >&2; exit 2; }
case "$LOAD" in library|restore) ;; *) echo "--load must be library or restore" >&2; exit 2 ;; esac
APP=$APP_DIR/czdj.py
[ -f "$APP" ] || { echo "app not found: $APP (use --app DIR)" >&2; exit 2; }
[ -d "$MUSIC" ] || { echo "music not found: $MUSIC (use --music DIR)" >&2; exit 2; }
if [ -e "$OUT" ] && [ -n "$(ls -A "$OUT" 2>/dev/null)" ]; then
    echo "OUT is not empty: $OUT (use a new dir)" >&2
    exit 2
fi
mkdir -p "$OUT/shots"
OUT=$(cd "$OUT" && pwd)

# The real screen classes must run: CZDJ_SHOT selects ShotScreen, CZDJ_HDINLINE
# forces synchronous compose.  Both are PC-test switches.
unset CZDJ_SHOT CZDJ_HDINLINE
export CZDJ_MUSIC="$MUSIC"
export CZDJ_CACHE="$CACHE"
export CZDJ_CFG="$OUT/cfg.json"
export CZDJ_SHOTDIR="$OUT/shots"
export CZDJ_STATS=1
export CZDJ_FPS=60
export CZDJ_WAV="$OUT/silent.wav"
export PYTHONDONTWRITEBYTECODE=1
if [ "$MODE" = native ]; then
    export CZDJ_HIRES=1
    export CZDJ_SCALE=6
    NATIVE=--native
    SHOT_W=1920
    SHOT_H=1020
else
    unset CZDJ_HIRES CZDJ_SCALE
    NATIVE=""
    SHOT_W=640
    SHOT_H=340
fi

if [ "$LOAD" = restore ]; then
    "$PYTHON" "$HERE/make_cfg.py" "$OUT/cfg.json" --music "$MUSIC" --view 1 \
        --last-from-music $NATIVE || exit 2
else
    "$PYTHON" "$HERE/make_cfg.py" "$OUT/cfg.json" --music "$MUSIC" --view 1 $NATIVE || exit 2
    export CZDJ_SCRIPT="$HERE/keys/device.keys"
fi

{
    echo "mode $MODE"
    echo "load $LOAD"
    echo "started $(date -u '+%Y-%m-%dT%H:%M:%SZ')"
    echo "kernel $(uname -srm)"
    echo "app $APP"
    echo "music $MUSIC"
    echo "cache $CACHE"
    echo "seconds $SECS"
    echo "hires ${CZDJ_HIRES:-0}"
    echo "script ${CZDJ_SCRIPT:-none}"
} > "$OUT/meta.txt"

if [ "$MODE" = native ] && command -v systemctl >/dev/null 2>&1; then
    if systemctl --user is-active --quiet cz-hdmi-mirror.service 2>/dev/null; then
        echo "WARN: cz-hdmi-mirror.service is active; it may compete with NATIVE 1080." >&2
        echo "      Stop it as your user (no sudo) before a NATIVE measurement." >&2
    fi
fi

echo "== device $MODE ($LOAD), ${SECS}s, silent WAV"
"$PYTHON" -B "$APP" > "$OUT/run.out" 2>&1 &
PID=$!
if [ "$LOAD" = restore ]; then
    sleep "$SECS"
    kill -TERM "$PID" 2>/dev/null || true
else
    waited=0
    while kill -0 "$PID" 2>/dev/null && [ "$waited" -lt $((SECS + 25)) ]; do
        sleep 1
        waited=$((waited + 1))
    done
    kill -TERM "$PID" 2>/dev/null || true
fi
wait "$PID"
RC=$?
echo "app_rc=$RC" >> "$OUT/meta.txt"

grep -E '^(frame |scroll |jog |panel )' "$OUT/run.out" > "$OUT/stats.txt" || true
cat "$OUT/stats.txt"

set -- "$OUT/run.out" --json "$OUT/stats.json" --label "device-$MODE-$LOAD" --app-rc "$RC"
if [ "$LOAD" = library ]; then
    set -- "$@" --shots "$OUT/shots" --require device-A,device-busy,device-cross
fi
"$PYTHON" "$HERE/parse_stats.py" "$@"
PRC=$?

if [ "$LOAD" = library ] && [ "$PRC" -eq 0 ]; then
    "$PYTHON" - "$OUT/shots/device-A.png" "$SHOT_W" "$SHOT_H" <<'PY'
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
    [ $? -ne 0 ] && PRC=1
fi

echo "logs: $OUT"
exit "$PRC"
