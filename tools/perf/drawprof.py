#!/usr/bin/env python3
"""Count and time what the mix-screen draw pass calls per frame (cProfile + method counters).

  python tools/perf/drawprof.py [--variant czdj|czdj_head] [--panel] [--frames 60]

Uses drawbench's staged app (_setup): the mix screen headless, two decks playing. The method
counters wrap FastDraw's drawing/text entry points to show how many calls one frame makes.
"""
import argparse
import collections
import cProfile
import os
import pstats
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import drawbench as db                                                    # noqa: E402

METHODS = ("text", "textlength", "rectangle", "line", "point", "ellipse", "polygon", "arc",
           "rounded_rectangle", "seg_char", "sprite", "live", "dm_patch", "dm_paste", "_bake",
           "_keep", "_entry", "frame")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant", default="czdj")
    ap.add_argument("--panel", action="store_true")
    ap.add_argument("--frames", type=int, default=60)
    ap.add_argument("--top", type=int, default=25)
    a = ap.parse_args()
    db.HI[0] = not a.panel
    sys.path.insert(0, os.path.join(db.STAGE, "app"))
    mod, app = db._setup(a.variant)
    fd = mod.FastDraw
    cnt = collections.Counter()
    keep = {}
    for m in METHODS:
        keep[m] = getattr(fd, m, None)
        if keep[m] is None:
            continue
        old = keep[m]
        if isinstance(fd.__dict__.get(m), staticmethod):       # no self to pass on

            def wrap(*p, _old=old, _n=m, **kw):
                cnt[_n] += 1
                return _old(*p, **kw)
            setattr(fd, m, staticmethod(wrap))
            continue
        else:

            def wrap(self, *p, _old=old, _n=m, **kw):
                cnt[_n] += 1
                return _old(self, *p, **kw)
        setattr(fd, m, wrap)
    ft = db.Frozen(mod.time)
    mod.time = ft
    pr = cProfile.Profile()
    try:
        for i in range(a.frames):                      # warm-up is part of both runs
            ft.t = 1000.0 + i / db.FPS
            db._phases(app, i)
            app.draw_mix()
        cnt.clear()
        pr.enable()
        for i in range(a.frames):
            ft.t = 1000.0 + (i + a.frames) / db.FPS
            db._phases(app, i + a.frames)
            app.draw_mix()
        pr.disable()
    finally:
        mod.time = ft.real
        for m, f in keep.items():
            if f is not None:
                setattr(fd, m, f)
    print("calls per frame (%s, %s):" % (a.variant, "panel" if a.panel else "hires"))
    for m in METHODS:
        if cnt[m]:
            print("  %-18s %7.1f" % (m, cnt[m] / a.frames))
    print("  %-18s %7.1f" % ("TOTAL", sum(cnt.values()) / a.frames))
    st = pstats.Stats(pr)
    st.sort_stats("tottime")
    print("per-frame ms by function (tottime / frames):")
    rows = [(f, d[3] * 1000.0 / a.frames) for f, d in st.stats.items()]
    rows.sort(key=lambda r: -r[1])
    for (fn, ln, name), ms in rows[:a.top]:
        print("  %7.3f  %s:%s(%s)" % (ms, os.path.basename(fn), ln, name))
    print("total per frame: %.3f ms" % (st.total_tt * 1000.0 / a.frames))
    print("function calls per frame: %.1f" % (sum(d[1] for d in st.stats.values()) / a.frames))
    print("calls per frame by function (cProfile):")
    rows = [((f, d[1] / a.frames, d[2] * 1000.0 / a.frames, d[3] * 1000.0 / a.frames), f) for f, d in st.stats.items()]
    rows.sort(key=lambda r: -r[0][1])
    for (fn, n, tt, ct), _f in rows[:a.top]:
        print("  %8.1f calls %7.3f ms tot %7.3f ms cum  %s:%s(%s)" % (n, tt, ct, os.path.basename(fn[0]), fn[1], fn[2]))


if __name__ == "__main__":
    main()
