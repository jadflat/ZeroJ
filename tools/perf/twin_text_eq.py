#!/usr/bin/env python3
"""Equivalence + timing for the twin_text CZDJ_C_* chunks: staged head vs worktree,
HIRES and panel, through drawbench's own frame signatures (frame, basearr, overlays,
panel_only). The env switches are inherited by the spawned variants; the staged head
ignores them, so set e.g. CZDJ_C_INDTAG=1 for the new-code runs.

  python tools/perf/drawbench.py --stage
  CZDJ_C_INDTAG=1 python tools/perf/twin_text_eq.py [--timing] [--equiv]
"""
import argparse
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import drawbench as B

OUT = os.path.join(B.ROOT, "stage", "bench", "twintext")


def micro():
    """CZDJ_C_CLKHEAD: seg_text(full elapsed) vs clock_text(head+ff split) at a playing deck's pace:
    the string never repeats (mmssf of advancing time), so the old path rebuilds a 7-cell strip per
    call and the split rebuilds only the 2-cell ff (head once a second). Pixel equality is checked
    separately on a DM_BG canvas over every head/ff. Returns mismatches."""
    import time
    import numpy as np
    B.HI[0] = False
    sys.path.insert(0, os.path.join(B.STAGE, "app"))
    mod, app = B._setup("czdj")
    bad = 0
    for head in ("0:00:", "1:23:", "12:34:", "59:59:"):
        for ff in range(75):
            el = head + "%02d" % ff
            canv = []
            for fn in (lambda dr: mod.seg_text(dr, 10, 10, el, 9, (70, 80, 100)),
                       lambda dr: mod.clock_text(dr, 10, 10, el, (70, 80, 100))):
                a = np.empty((mod.H, mod.W, 3), np.uint8)
                a[:] = mod.DM_BG
                fn(mod.FastDraw(a))
                canv.append(a)
            if not np.array_equal(canv[0], canv[1]):
                bad += 1
    print("micro pixel mismatches", bad, "(300 cases)")
    dr = mod.FastDraw(np.empty((mod.H, mod.W, 3), np.uint8))

    def run(fn, n, full):
        t0 = time.perf_counter()
        for i in range(n):
            el = mod.mmssf(i / 75.0)
            if full:
                mod.seg_text(dr, 10, 10, el, 9, (70, 80, 100))
            else:
                mod.clock_text(dr, 10, 10, el, (70, 80, 100))
        return (time.perf_counter() - t0) * 1000.0 / n * 1000.0     # us/call

    for trial in range(3):
        print("micro us/call old %.2f  split %.2f" % (run(None, 3000, True), run(None, 3000, False)))
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--timing", action="store_true")
    ap.add_argument("--equiv", action="store_true")
    ap.add_argument("--micro", action="store_true")
    ap.add_argument("--frames", type=int, default=200)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--tag", default="tt")
    a = ap.parse_args()
    if a.micro:
        return 1 if micro() else 0
    if not (a.timing or a.equiv):
        a.timing = a.equiv = True
    total_bad = 0
    for panel in (False, True):
        B.HI[0] = not panel
        mode = "panel" if panel else "hires"
        if a.equiv:
            h = B.spawn("czdj_head", a.frames, OUT, a.tag + "_h_" + mode, want_sigs=True)
            n = B.spawn("czdj", a.frames, OUT, a.tag + "_n_" + mode, want_sigs=True)
            bad = B.compare(h, n)
            total_bad += bad
            print(mode, "mismatches", bad, flush=True)
        if a.timing:
            cpus = {"czdj_head": [], "czdj": []}
            for r in range(a.rounds):
                for name in (("czdj_head", "czdj") if r % 2 == 0 else ("czdj", "czdj_head")):
                    d = B.spawn(name, a.frames, OUT, "%s_%s_%s%d" % (a.tag, mode, name, r))
                    cpus[name].append(d["cpu_ms"])
            for name in ("czdj_head", "czdj"):
                print("%s %s cpu/frame median %.3f  all %s" % (mode, name, statistics.median(cpus[name]), cpus[name]), flush=True)
    print("TOTAL mismatches", total_bad)
    return 1 if total_bad else 0


if __name__ == "__main__":
    sys.exit(main())
