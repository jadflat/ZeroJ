#!/bin/sh
# fps/p95 tooling. Like zj60/bench/run.sh but with an absolute keys path and CZDJ_FRAMEDBG on.
# usage: run.sh <abs czdj.py> <outdir> <hires 0|1> <view 0|1> <fps> [keys.keys]
APP=$1; OUT=$2; HIRES=$3; VIEW=$4; FPS=$5; KEYS=${6:-$(dirname "$0")/p95.keys}
BENCH=${BENCH:-C:/Users/djcli/AppData/Local/Temp/opencode/zj60/bench}
mkdir -p "$OUT/shots"
cp "$BENCH/cfg$VIEW.json" "$OUT/cfg.json"
CZDJ_MUSIC="C:/Users/djcli/AppData/Local/Temp/opencode/mixc/music" \
CZDJ_CFG="$OUT/cfg.json" \
CZDJ_CACHE="C:/Users/djcli/AppData/Local/Temp/opencode/mixc/cache" \
CZDJ_SCRIPT="$KEYS" \
CZDJ_SHOT="$OUT/shots" \
CZDJ_STATS=1 CZDJ_FPS="$FPS" CZDJ_HIRES="$HIRES" CZDJ_SCALE="${CZDJ_SCALE:-6}" \
CZDJ_FRAMEDBG=1 \
python -B "$APP" > "$OUT/run.out" 2>&1
echo "--- $OUT"
grep -E '^frame ' "$OUT/run.out" | tail -2
