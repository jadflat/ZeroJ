#!/usr/bin/env python3
"""cProfile of the Wide mix screen's draw path (no behaviour change, PC only).

Runs the same headless App and the same 300-frame phase cycle as tools/perf/drawbench.py
(every state the screen can be in: plain play, loop + tempo, paused, hot cues, copying, a long
title, a short loop, a dialog, a toast, the device list, another screen, moved focus, a new look),
once to warm the caches and once under cProfile, and prints the top functions by tottime and by
cumtime with ms/frame and calls/frame. The output also goes to prof_twin.txt in the worktree root.

  python tools/perf/prof_twin.py            # after: python tools/perf/drawbench.py --stage
"""
import cProfile
import os
import pstats
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
STAGE = os.path.join(ROOT, "stage")
OUT = os.path.join(ROOT, "prof_twin.txt")
FRAMES = 300
FRAMES_TOP = 40
CUMS_TOP = 25

sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(STAGE, "app"))
import drawbench as db                                        # noqa: E402


def main():
    db.HI[0] = True                                          # the Wide/HDMI geometry, as --all
    mod, app = db._setup("czdj")
    real = mod.time
    ft = db.Frozen(real)
    mod.time = ft

    def run(n):
        """n frames of the bench's phase cycle; the frozen clock makes it repeatable"""
        for i in range(n):
            ft.t = 1000.0 + i / db.FPS
            db._phases(app, i)
            fr = app.draw_mix()
            app.scroll_lanes()
            app.scroll_jogs()
            app.panel_titles()
            app.screen.show(fr)

    try:
        run(FRAMES)                                          # warm: memos, bakes, pools, the CPU
        pr = cProfile.Profile()
        pr.enable()
        run(FRAMES)
        pr.disable()
    finally:
        mod.time = real

    lines = []

    def out(s=""):
        lines.append(s)

    st = pstats.Stats(pr)
    rows = []
    for (fn, lineno, name), (cc, nc, tt, ct, _callers) in st.stats.items():
        rows.append((tt, ct, nc, name, fn, lineno))
    n = float(FRAMES)
    total_tt = 0.0
    seen = set()
    for tt, ct, nc, name, fn, lineno in rows:                # functions are counted once
        if (fn, lineno, name) not in seen:
            seen.add((fn, lineno, name))
            total_tt += tt
    out("prof_twin: %d frames of the Wide mix screen under cProfile (profiled ms/frame)"
        % FRAMES)
    out("  profiled total %.3f ms/frame (cProfile overhead included; drawbench's own median draw"
        " is a fraction of this)" % (total_tt * 1000.0 / n))
    out("")
    out("== top %d by tottime (self) ==" % FRAMES_TOP)
    out("  %9s %9s  %s" % ("ms/frame", "calls/fr", "function"))
    for tt, ct, nc, name, fn, lineno in sorted(rows, reverse=True)[:FRAMES_TOP]:
        out("  %9.3f %9.1f  %s  (%s:%d)"
            % (tt * 1000.0 / n, nc / n, name, os.path.basename(fn), lineno))
    out("")
    out("== top %d by cumtime (self + callees) ==" % CUMS_TOP)
    out("  %9s %9s  %s" % ("ms/frame", "calls/fr", "function"))
    for tt, ct, nc, name, fn, lineno in sorted(rows, key=lambda r: r[1], reverse=True)[:CUMS_TOP]:
        out("  %9.3f %9.1f  %s  (%s:%d)"
            % (ct * 1000.0 / n, nc / n, name, os.path.basename(fn), lineno))
    text = "\n".join(lines) + "\n"
    print(text, end="", flush=True)
    with open(OUT, "w", newline="\n") as f:
        f.write(text)


if __name__ == "__main__":
    main()
