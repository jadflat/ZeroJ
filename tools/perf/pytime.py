#!/usr/bin/env python3
"""Micro-timings of the per-frame helpers the frame calls over and over (heard, beat, loop, the C draws).

  python tools/perf/pytime.py [--n 20000] [--rounds 7]

Builds the same headless bench as drawbench.py, then times each call on its own, for HEAD's module and
the working tree's, alternately in one process (median of the rounds, the fastest round of each taken).
Reported per call in us, plus the count the frame makes (from ctcount.py) and what it costs a frame.
"""
import argparse
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)

CALLS = {"heard": 26.6, "beat": 8.0, "loop": 6.0, "grid0": 8.0,      # per frame, see ctcount.py
         "_c_wave": 2.0, "_c_overview": 2.0, "_c_jog": 2.0}


def _mk(fn, mod, app, n):
    d = app.decks[0]
    if fn == "heard":
        return lambda: d.heard()
    if fn == "beat":
        return lambda: d.beat(44100 * 8.0)
    if fn == "loop":
        return lambda: d.loop
    if fn == "grid0":
        return lambda: d.grid0
    fr = app.bg if hasattr(app, "bg") else None
    if fn == "_c_wave":
        return lambda: app._c_wave(fr, d, 0, 0, 320, app.WWH)
    if fn == "_c_overview":
        return lambda: app._c_overview(fr, d, 0, 0, 320, d.ov[0], d.ov[1])
    if fn == "_c_jog":
        app.jparm = [None, None]                      # draw_mix does this before the wheels are drawn
        return lambda: app._c_jog(fr, d, 8, 40, None)
    raise KeyError(fn)


def _time(f, n, rounds):
    best = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        for _ in range(n):
            f()
        best.append((time.perf_counter() - t0) * 1e6 / n)
    return min(best)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20000)
    ap.add_argument("--rounds", type=int, default=7)
    ap.add_argument("--frames", type=int, default=200)     # to warm the caches the same way
    a = ap.parse_args()
    import drawbench as B
    B.HI[0] = True
    sys.path.insert(0, os.path.join(B.STAGE, "app"))
    mods = {n: B._setup(n) for n in ("czdj_head", "czdj")}
    for n, (mod, app) in mods.items():
        B._batch(mod, app, a.frames)                                 # warm: caches filled, arrays made
    names = ("heard", "beat", "loop", "grid0", "_c_wave", "_c_overview", "_c_jog")
    res = {n: {"czdj_head": [], "czdj": []} for n in names}
    for r in range(a.rounds):
        for n in names:
            for k in (("czdj_head", "czdj") if r % 2 == 0 else ("czdj", "czdj_head")):
                mod, app = mods[k]
                res[n][k].append(_time(_mk(n, mod, app, a.n), a.n, 1))
    res = {n: {k: statistics.median(v) for k, v in d.items()} for n, d in res.items()}
    print("%-12s %9s %9s %8s %7s" % ("call", "head us", "new us", "delta", "per frame"))
    for n in names:
        h, w = res[n]["czdj_head"], res[n]["czdj"]
        c = CALLS.get(n, 0.0)
        print("%-12s %9.3f %9.3f %7.1f%% %7.1f us" % (n, h, w, (w - h) / h * 100.0 if h else 0.0,
                                                      (w - h) * c))
    tot = sum((res[n]["czdj"] - res[n]["czdj_head"]) * CALLS.get(n, 0.0) for n in names)
    print("estimated frame saving (these calls, these counts): %+.1f us" % tot)


if __name__ == "__main__":
    main()
