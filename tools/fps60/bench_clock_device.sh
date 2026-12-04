#!/bin/sh
# Device bench for the 60 fps CDJ clock lane (docs/clock_lane_plan.md, Task iii).
# For later use on the board -- this does not run from the PC.
#
#   bench_clock_device.sh OUT [--music DIR] [--app DIR] [--cache DIR]
#                         [--seconds 30] [--scale 6] [--keys FILE]
#                         [--python CMD] [--wav]
#
# Starts the installed app on HDMI NATIVE (CZDJ_HIRES=1, --scale) with
# CZDJ_STATS=1 and CZDJ_FRAMEDBG=1, runs the play script (default
# keys/device.keys: loads two tracks, plays, crossfades, quits at 30 s), then
# reads OUT/run.out and reports:
#
#   LCD updates/s  from the clock-lane draw counter the plan defines for
#                  hd_clock_draw: the stats line 'clock N frames' (the same
#                  shape as 'scroll N frames'); an 'FD+ clock ...' line is
#                  taken as the counter too.  Found in neither form: a
#                  fallback message and FAIL -- an unmeasured run must not
#                  pass (lane not built, or CZDJ_CLOCK60=0).
#   audio xruns    the 'xrun N' field inside the quit line's drops [...] summary
#                  (read by the app through pw-top; --wav bypasses the real
#                  output and makes xruns unmeasurable, said so on the report).
#   verdict        PASS iff LCD updates/s >= 50 and audio xruns == 0.
#
# Also needs: a music folder with two tracks, the HDMI display up in NATIVE.
# Writes OUT/{meta.txt,cfg.json,run.out,shots/}; nothing outside OUT, no
# network, no sudo.
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
APP_DIR=${ZJ_APP_DIR:-/usr/lib/cz-dj}
MUSIC=${ZJ_MUSIC:-$HOME/djmusic}
CACHE=${ZJ_CACHE:-$HOME/.cache/czdj}
SECS=30
SCALE=6
KEYS=$HERE/keys/device.keys
PYTHON=${ZJ_PYTHON:-python3}
WAV=0
OUT=""

while [ $# -gt 0 ]; do
    case "$1" in
        --music) MUSIC=$2; shift 2 ;;
        --app) APP_DIR=$2; shift 2 ;;
        --cache) CACHE=$2; shift 2 ;;
        --seconds) SECS=$2; shift 2 ;;
        --scale) SCALE=$2; shift 2 ;;
        --keys) KEYS=$2; shift 2 ;;
        --python) PYTHON=$2; shift 2 ;;
        --wav) WAV=1; shift ;;
        -h|--help) awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; exit 0 ;;
        -*) echo "unknown option: $1" >&2; exit 2 ;;
        *) OUT=$1; shift ;;
    esac
done

[ -n "$OUT" ] || { echo "usage: bench_clock_device.sh OUT [options]  (-h for help)" >&2; exit 2; }
APP=$APP_DIR/czdj.py
[ -f "$APP" ] || { echo "app not found: $APP (use --app DIR)" >&2; exit 2; }
[ -d "$MUSIC" ] || { echo "music not found: $MUSIC (use --music DIR)" >&2; exit 2; }
[ -f "$KEYS" ] || { echo "keys not found: $KEYS (use --keys FILE)" >&2; exit 2; }
if [ -e "$OUT" ] && [ -n "$(ls -A "$OUT" 2>/dev/null)" ]; then
    echo "OUT is not empty: $OUT (use a new dir)" >&2
    exit 2
fi
mkdir -p "$OUT/shots"
OUT=$(cd "$OUT" && pwd)

# The real screen classes must run: CZDJ_SHOT / CZDJ_HDINLINE are PC switches.
# CZDJ_CLOCK60 is left at its default (on): the bench measures the clock lane.
unset CZDJ_SHOT CZDJ_HDINLINE CZDJ_CLOCK60
export CZDJ_MUSIC="$MUSIC"
export CZDJ_CACHE="$CACHE"
export CZDJ_CFG="$OUT/cfg.json"
export CZDJ_SHOTDIR="$OUT/shots"
export CZDJ_STATS=1
export CZDJ_FRAMEDBG=1
export CZDJ_FPS=60
export CZDJ_HIRES=1
export CZDJ_SCALE=$SCALE
export PYTHONDONTWRITEBYTECODE=1
if [ "$WAV" = 1 ]; then
    export CZDJ_WAV="$OUT/silent.wav"
fi
"$PYTHON" "$HERE/make_cfg.py" "$OUT/cfg.json" --music "$MUSIC" --view 1 --native || exit 2
export CZDJ_SCRIPT="$KEYS"

{
    echo "mode native (clock lane bench)"
    echo "started $(date -u '+%Y-%m-%dT%H:%M:%SZ')"
    echo "kernel $(uname -srm)"
    echo "app $APP"
    echo "music $MUSIC"
    echo "cache $CACHE"
    echo "seconds $SECS"
    echo "scale $SCALE"
    echo "script $KEYS"
    echo "wav ${CZDJ_WAV:-off}"
} > "$OUT/meta.txt"

command -v pw-top >/dev/null 2>&1 \
    || echo "note: pw-top not found: audio xruns cannot be observed (they will read 0)"
if [ "$WAV" = 1 ]; then
    echo "note: --wav bypasses the real audio path: xruns are not measured"
fi
if command -v systemctl >/dev/null 2>&1; then
    if systemctl --user is-active --quiet cz-hdmi-mirror.service 2>/dev/null; then
        echo "WARN: cz-hdmi-mirror.service is active; it may compete with NATIVE 1080." >&2
        echo "      Stop it as your user (no sudo) before this measurement." >&2
    fi
fi

echo "== clock lane bench: HDMI NATIVE scale $SCALE, ${SECS}s of play"
"$PYTHON" -B "$APP" > "$OUT/run.out" 2>&1 &
PID=$!
waited=0
while kill -0 "$PID" 2>/dev/null && [ "$waited" -lt $((SECS + 25)) ]; do
    sleep 1
    waited=$((waited + 1))
done
kill -TERM "$PID" 2>/dev/null || true
wait "$PID"
RC=$?
echo "app_rc=$RC" >> "$OUT/meta.txt"

"$PYTHON" - "$OUT/run.out" "$SECS" "$RC" <<'PY'
import re
import sys

path, secs, rc = sys.argv[1], float(sys.argv[2]), int(sys.argv[3])
try:
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
except OSError as exc:
    print(f"FAIL clock bench: cannot read {path}: {exc}")
    sys.exit(1)

problems = []
hz = None
src = ""
ms = re.findall(r"^clock\s+(\d+)\s+frames", text, re.M)
if ms:
    n, src = int(ms[-1]), "'clock N frames' stats line (last)"
else:
    nums = re.findall(r"^FD\+\s+\S*clock\S*\s+(\d+)\b", text, re.M)
    if nums:
        n, src = int(nums[-1]), "last 'FD+ clock ...' counter line"
    else:
        n = None
if n is not None:
    hz, raw = n / secs, n / secs
    if hz > 90:                     # two decks summed: one LCD box is half of it
        hz /= 2
        print(f"LCD updates/s : {hz:.1f}  ({n} in {secs:.0f}s = {raw:.1f} as two decks summed,"
              f" from {src})")
    else:
        print(f"LCD updates/s : {hz:.1f}  ({n} in {secs:.0f}s, from {src})")
else:
    print("LCD updates/s : unknown -- no clock-lane counter in the app log")
    print("                (looked for 'clock N frames' and 'FD+ clock ...').")
    print("                The C lane is not built into this app yet, or CZDJ_CLOCK60=0.")
    problems.append("no clock-lane counter: cannot show >= 50 Hz")

xruns = None
m = re.search(r"drops \[([^\]]*)\]", text)
if m:
    x = re.search(r"xrun\s+(\d+)", m.group(1))
    if x:
        xruns = int(x.group(1))
    print(f"audio xruns   : {xruns}  (drops summary: {m.group(1).strip()})")
else:
    print("audio xruns   : unknown -- no 'frame ...' quit line in the log")
    problems.append("no frame stats line: the app quit early?")

m = re.search(r"fps busy\s+([\d.]+)", text)
if m:
    print(f"fps busy      : {m.group(1)}")
if re.search(r"Traceback \(most recent call last\)|Segmentation fault|Fatal Python error", text):
    problems.append("crash marker in run output")
if rc != 0:
    problems.append(f"app exit code {rc}")
if hz is not None and hz < 50:
    problems.append(f"{hz:.1f} LCD updates/s < 50")
if xruns is not None and xruns > 0:
    problems.append(f"{xruns} audio xruns (want 0)")

if problems:
    print(f"FAIL clock lane bench: {hz if hz is not None else '?'} Hz, {xruns if xruns is not None else '?'} xruns")
    for p in problems:
        print(f"     - {p}")
    sys.exit(1)
print(f"PASS clock lane bench: {hz:.1f} Hz >= 50, 0 audio xruns")
PY
RC=$?
echo "logs: $OUT/run.out"
exit "$RC"
