#!/usr/bin/env python3
"""fps/p95 tooling: summarise CZDJ_FRAMEDBG runs.

    python an.py RUN.OUT [RUN.OUT ...]

Prints, per file: frame period and work percentiles, the count of frames over 16.7 ms,
the worst frames with their section split, FD+ synchronous events, and GC totals.
"""
import re
import statistics
import sys

HDR = ["n", "t", "period", "pre", "draw", "prep", "show", "keys", "keyh", "tail", "drops", "aud",
       "eng", "prefetch", "gc", "work"]


def pct(vals, q):
    if not vals:
        return 0.0
    v = sorted(vals)
    i = min(len(v) - 1, int(round(q / 100.0 * (len(v) - 1))))
    return v[i]


def run(path, maxp=25.0):
    all_rows, rows, plus = [], [], []
    for ln in open(path, encoding="utf-8", errors="replace"):
        if ln.startswith("FD,n,"):
            continue
        if ln.startswith("FD+"):
            p = ln.split()
            try:
                plus.append((p[1], float(p[2]), float(p[3])))
            except (IndexError, ValueError):
                if len(p) > 1 and p[1] == "gc-summary":
                    plus.append(("gc-pause-total", 0.0, float(p[2])))
            continue
        if ln.startswith("FD,"):
            p = ln[3:].rstrip().split(",")
            if len(p) == len(HDR):
                r = [p[0], p[1]] + [float(x) for x in p[2:]]
                all_rows.append(r)
                if r[2] <= maxp:                     # busy (~60 fps) frames only
                    rows.append(r)
    print(f"== {path}  ({len(all_rows)} frames, {len(rows)} busy <= {maxp:.0f} ms)")
    if not rows:
        print("   no FD lines")
        return
    col = {h: [r[i] for r in rows] for i, h in enumerate(HDR)}
    for name in ("period", "work", "pre", "draw", "prep", "show", "keyh", "tail", "drops", "aud",
                 "eng", "prefetch", "gc"):
        v = col[name]
        print("   %-7s p50 %6.2f  p95 %6.2f  p99 %6.2f  max %6.2f" %
              (name, pct(v, 50), pct(v, 95), pct(v, 99), max(v)))
    late = [r for r in rows if r[2] > 16.7]
    print(f"   frames > 16.7 ms period: {len(late)} of {len(rows)} busy ({100.0 * len(late) / len(rows):.1f}%)")
    big = sorted(rows, key=lambda r: -r[2])[:12]
    print("   worst busy frames (period ms / biggest sections):")
    for r in big:
        parts = sorted(zip(HDR[3:], r[3:]), key=lambda x: -x[1])[:4]
        print("     n=%s t=%s period=%.1f  " % (r[0], r[1], r[2]) +
              "  ".join(f"{h}:{v:.1f}" for h, v in parts if v > 0.3))
    if plus:
        print("   FD+ synchronous events (name, count, total/max ms, times):")
        agg = {}
        for name, t, ms in plus:
            agg.setdefault(name, []).append((t, ms))
        for name, evs in agg.items():
            print(f"     {name}: {len(evs)}x, total {sum(m for _, m in evs):.1f} ms, "
                  f"max {max(m for _, m in evs):.1f} ms, at t={', '.join('%.1f' % t for t, _ in evs[:12])}")
    print(f"   GC: {sum(col['gc']):.1f} ms total pause, {sum(1 for x in col['gc'] if x > 0)} frames "
          f"with a pause, max {max(col['gc']):.2f} ms")


for p in sys.argv[1:] or ["run.out"]:
    run(p)
