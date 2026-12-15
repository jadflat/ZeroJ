#!/usr/bin/env python3
"""In-process A/B of the widget memo (CZDJ_DRAW_MEMO) on the staged app: the same frames drawn with the
memo on and off, alternately, so a disturbed round hits both. Prints the median draw ms a frame and how
many widgets were drawn again / put back.

  python tools/perf/drawmemab.py [--panel] [--frames 300] [--rounds 6]
"""
import argparse
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import drawbench as db                                                    # noqa: E402


def run(mod, app, frames):
    """one pass: draw ms a frame (mean and median), and the memo's hits / misses"""
    import gc
    import time as _time
    real = mod.time
    ft = db.Frozen(real)
    mod.time = ft
    hits = misses = 0
    orig = app.dm_pix
    ms = []

    def dm(*a, **k):
        nonlocal hits, misses
        e = app.dm.get(a[0]) if app.dm else None
        if e is not None and e[0] == a[2]:
            hits += 1
        else:
            misses += 1
        return orig(*a, **k)
    app.dm_pix = dm
    gc.collect()
    gc.disable()
    try:
        t0 = _time.perf_counter()
        for i in range(frames):
            ft.t = 1000.0 + i / db.FPS
            db._phases(app, i)
            app.draw_mix()
        tot = _time.perf_counter() - t0
    finally:
        gc.enable()
        mod.time = real
        app.dm_pix = orig
    return tot * 1000.0 / frames, hits / frames, misses / frames


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel", action="store_true")
    ap.add_argument("--frames", type=int, default=300)
    ap.add_argument("--rounds", type=int, default=6)
    a = ap.parse_args()
    db.HI[0] = not a.panel
    sys.path.insert(0, os.path.join(db.STAGE, "app"))
    mod, app = db._setup("czdj")
    if not getattr(mod, "DRAWMEMO", False):
        print("this stage has no CZDJ_DRAW_MEMO")
        return
    on, off = [], []
    for r in range(a.rounds):
        for v in ((True, False) if r % 2 == 0 else (False, True)):
            mod.DRAWMEMO = v
            ms, h, m = run(mod, app, a.frames)
            (on if v else off).append(ms)
            if v:
                print("  memo %s  draw %.3f ms  hits %.1f  misses %.1f a frame"
                      % ("on ", ms, h, m))
            else:
                print("  memo %s  draw %.3f ms" % ("off", ms))
    o = min(on)
    f = min(off)
    print("best: off %.3f -> on %.3f ms  %+.1f%%  (%s)"
          % (f, o, (o - f) / f * 100.0, "panel" if a.panel else "HDMI"))
    print("means: off %.3f -> on %.3f ms  %+.1f%%"
          % (statistics.mean(off), statistics.mean(on),
             (statistics.mean(on) - statistics.mean(off)) / statistics.mean(off) * 100.0))


if __name__ == "__main__":
    main()
