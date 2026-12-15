#!/usr/bin/env python3
"""w73b: scroll_clocks fast path (CZDJ_C_CLKFAST) vs Scroller.clock, random deck states on the staged app.
    python tools/perf/drawbench.py --stage   (once, after editing czdj.py)
    python tools/perf/clkfast_eq.py [--cases 2000]
Records every hd_clock_set call (lane, ints, doubles, bg/tiles pointers) plus the keep-alive boxes and
clock_keys, old path vs new path. 0 mismatches is the pass mark; also times scroll_clocks old vs new."""
import argparse
import os
import random
import statistics
import sys
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import drawbench as B          # noqa: E402
import numpy as np             # noqa: E402


def setup():
    B.HI[0] = True
    sys.path.insert(0, os.path.join(B.STAGE, "app"))
    mod, app = B._setup("czdj")
    sc = app.screen.scroll
    rec = []
    sc.L = types.SimpleNamespace(hd_clock_set=lambda k, s, v, d, bg, tl: rec.append(
        (k, s, None if v is None else tuple(v), None if d is None else tuple(d), bg, tl)))
    sc.out.first = False
    mod.time = types.SimpleNamespace(monotonic=lambda: 1234.5)   # the vis-less t0 must match old vs new
    return mod, app, sc, rec


def snap(app, sc, rec):
    return (list(rec),
            [(None if c is None else (c[0], tuple(id(r) for r in c[1]))) for c in sc.ckeep],
            list(app.clock_keys))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=int, default=2000)
    a = ap.parse_args()
    mod, app, sc, rec = setup()
    rng = random.Random(73)
    pcms = [np.zeros(16, np.int16) for _ in range(3)]
    bad = 0
    for q in range(a.cases):
        for d in app.decks:
            d.playing = rng.random() < 0.7
            d.preview = rng.random() < 0.2
            d.loop = None if rng.random() < 0.6 else (rng.randrange(0, 5000), rng.randrange(5000, 9000))
            d.vis, d.vis_t = (rng.random() * 100, rng.random() * 1000) if rng.random() < 0.5 else (None, 0.0)
            d.tempo = rng.uniform(-8, 8)
            d.bpm = rng.uniform(60, 200)
            d.rate_now = rng.uniform(0.9, 1.1)
            d.n = rng.randrange(44100, 44100 * 300)
            d.pcm = rng.choice(pcms) if rng.random() < 0.85 else None   # loaded == (pcm is not None)
            d.pos = rng.uniform(0, d.n)
            d._h = rng.uniform(0, d.n)        # this frame's heard() reading
        show = rng.random() < 0.85
        outs = []
        for fast in (False, True):
            mod.C_CLKFAST = fast
            rec.clear()
            app.clock_keys = [None, None]
            sc.out.first = rng.random() < 0.1
            # both paths on an already-armed lane: Scroller.clock's first-set path would call
            # out.sync() (a real compose), and the fast path only runs when armed
            sc.ckeep = [((0, 66, 100, 84), ()), ((216, 66, 316, 84), ())]
            app.scroll_clocks(sc, show)
            outs.append(snap(app, sc, rec))
        if outs[0] != outs[1]:
            bad += 1
            if bad <= 3:
                print("case", q, "show", show)
                print(" old", outs[0])
                print(" new", outs[1])
    print(f"{a.cases} cases, {bad} mismatches")
    # timing: both decks loaded and playing, lane armed, recorder instead of C
    for d in app.decks:
        d.pcm = pcms[0]
        d.playing, d.preview, d.loop = True, False, None
        d.vis = None
        d._h = 441000.0
    sc.ckeep = [((0, 66, 100, 84), ()), ((216, 66, 316, 84), ())]
    app.clock_keys = [None, None]
    def run(fast, n=20000):
        mod.C_CLKFAST = fast
        t0 = time.perf_counter()
        for _ in range(n):
            app.scroll_clocks(sc, True)
        return (time.perf_counter() - t0) / n * 1e6
    ts = []
    for on in (False, True, False, True, False, True):
        ts.append(run(on))
    print("us/call (2 decks)  old median %.2f  new median %.2f" % (statistics.median(ts[::2]), statistics.median(ts[1::2])))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
