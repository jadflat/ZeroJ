#!/usr/bin/env python3
"""PC proof for 0.8.65's [perf2] diagnostics (CZDJ_STATS=1): the line appears only with the env
var, it splits slow frames from normal ones, and its two hooks cost a fraction of a millisecond.

  python tools/perf/perf2_test.py               # both variants + the per-frame cost
  python tools/perf/perf2_test.py --child yes   # one variant in its own process (used above)

Pixel identity is drawbench's job: python tools/perf/drawbench.py --all (0 mismatches).
"""
import argparse
import contextlib
import gc
import io
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)


def _module(want):
    """the staged app with CZDJ_STATS on or off, headless (drawbench builds the App for us)"""
    import drawbench as B
    B.HI[0] = True
    if not os.path.exists(os.path.join(B.STAGE, "app", "czdj.py")):
        B.stage()
    os.environ["CZDJ_STATS"] = "1" if want else ""
    hb = os.path.join(B.STAGE, "hb")
    os.makedirs(hb, exist_ok=True)
    if not os.path.exists(os.path.join(hb, "keys.txt")):      # drawbench's scripted keys: none
        with open(os.path.join(hb, "keys.txt"), "w", newline="") as f:
            f.write("# empty: no scripted keys\n")
    sys.path.insert(0, os.path.join(B.STAGE, "app"))
    mod, app = B._setup("czdj")
    return B, mod, app


def sim(mod, app, frames=620):
    """the main loop's two [perf2] hooks and perf_window, 1/60 s frames, every 20th one slow"""
    t = start = 1000.0
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        for i in range(frames):
            wall = 0.024 if i % 20 == 0 else 0.0167
            now = time.monotonic()
            if app.p2 is not None:                      # the loop's own guards
                app.p2.phase(now - 0.011, now - 0.002)  # draw 11 ms, prep + show 2 ms
                app.p2.frame(wall)
            t += wall
            if i % 40 == 0:
                gc.collect(0)                           # a collection inside the frame
            app.perf_window(t, wall, start)
    return err.getvalue()


def proc_check(mod, app):
    """the /proc columns: the same shapes on a box without /proc, checked against hand arithmetic"""
    p = app.p2
    sched = {"s": (0, 200_000_000), "t": (1500, 3000, 2), "e": (3_000_000_000, 0)}
    mod.Perf2._sched = staticmethod(lambda tid: sched["s"] if tid == p.tid else sched["e"])
    mod.Perf2._stat = staticmethod(lambda tid: sched["t"])
    p.prev = {"s": (0, 0), "t": (0, 0, 0), "e": (0, 0)}
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        p.line(10.0, 0.0)
    ln = err.getvalue().strip()
    print(ln)
    bad = []
    want = "main rq 20 ms/s invol 150/s minflt 300/s majflt 0/s"
    if want not in ln:
        bad.append("proc columns: want %r" % want)
    if "eng 300 ms/s" not in ln:
        bad.append("engine column")
    return bad


def child(want):
    _, mod, app = _module(want)
    out = sim(mod, app)
    perf = [ln for ln in out.splitlines() if ln.startswith("[perf]")]
    p2 = [ln for ln in out.splitlines() if ln.startswith("[perf2]")]
    print("stats=%s  perf %d  perf2 %d  p2 %s" % (want, len(perf), len(p2),
                                                 "set" if app.p2 is not None else "none"))
    if p2:
        print(p2[0])
    bad = []
    if len(perf) != 1:
        bad.append("expected one [perf] line")
    if want:
        if len(p2) != 1:
            bad.append("expected one [perf2] line")
        else:
            ln = p2[0]
            if not ln.startswith("[perf2] ") or " slow " not in ln or "normal" not in ln:
                bad.append("[perf2] shape")
            for col in ("wall", "cpu", "draw", "show", "gc"):
                if col not in ln:
                    bad.append("[perf2] misses " + col)
            slow = int(ln.split("slow ")[1].split()[0])
            if not 0 < slow < 620:
                bad.append("slow count %d" % slow)
            # the slow group must be the slow one: its wall mean is over 17 ms
            sm = ln.split("slow wall ")[1].split()[0]
            nm = ln.split("normal wall ")[1].split()[0]
            if not float(sm) > 17.0 > float(nm):
                bad.append("slow wall %s normal wall %s" % (sm, nm))
            sg = ln.split("slow wall")[1].split("gc ")[1].split()[0]
            if not float(sg) > 0:
                bad.append("no collections in the slow group")
    elif p2 or app.p2 is not None:
        bad.append("[perf2] printed without CZDJ_STATS")
    if want:
        bad += proc_check(mod, app)
    for b in bad:
        print("FAIL:", b)
    return 1 if bad else 0


def cost(want=True):
    """the two hooks per frame, median of 7 runs of 20000 frames, minus an empty loop of the same shape"""
    import statistics
    _, mod, app = _module(want)
    n = 20000
    base, hooked = [], []
    for _ in range(7):
        t0 = time.perf_counter()
        for _ in range(n):
            now = time.monotonic()
        base.append(time.perf_counter() - t0)
        t0 = time.perf_counter()
        for _ in range(n):
            now = time.monotonic()
            app.p2.phase(now - 0.011, now - 0.002)
            app.p2.frame(0.0167)
        hooked.append(time.perf_counter() - t0)
    d = statistics.median(hooked) - statistics.median(base)
    print("hooks %.3f us/frame (median of 7 runs, %d frames each)" % (d / n * 1e6, n))
    return d / n * 1e6


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--child", choices=("yes", "no"))
    ap.add_argument("--cost", action="store_true")
    a = ap.parse_args()
    if a.child:
        return child(a.child == "yes")
    if a.cost:
        cost()
        return 0
    rc = 0
    for want in ("yes", "no"):
        r = subprocess.run([sys.executable, "-B", os.path.abspath(__file__), "--child", want],
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        rc |= r.returncode
    us = cost()
    if us > 20.0:
        print("FAIL: %0.3f us/frame is over the 20 us budget" % us)
        rc = 1
    print("PASS" if not rc else "FAILED")
    return rc


if __name__ == "__main__":
    sys.exit(main())
