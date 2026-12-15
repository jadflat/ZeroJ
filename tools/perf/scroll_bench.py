"""per-tick cost of the wave/scroll thread: hd_scroll_draw2 as hd_scroll_run2 calls it.

    python tools/perf/scroll_bench.py [--orig HEAD~1] [--zoom 25] [--ticks 600]

Sets both lanes as scroll_lanes does (320x170 frame, s = 6, 1920x1020 HDMI, panel too), advances the
clock 1/60 s a tick and re-hands the position once a tick, like the UI frame does, then reports the
median / mean draw time a tick in microseconds for the working tree and, with --orig, for a git ref.
"""
import argparse
import statistics
import time

import scroll_fixture as F
from scroll_build import build

PANEL = True


def run(path, zoom, ticks, warm=30):
    lib = F.Lib(path)
    refs = [F.lane_arrays(1 + k, pps=zoom) for k in range(2)]
    for k in range(2):
        lib.set(k, F.lane_box(k, pps=zoom), F.lane_data(10.0, 1.0, 0.0, 20.0, 24.0), refs[k])
    fb, pfb = F.fb_pair()
    i32, f64 = F.i32, F.f64
    L, s = lib.L, F.SCALE
    fb_a, fbs, pfb_a, pfs = fb.ctypes.data, fb.strides[0] // 2, pfb.ctypes.data, pfb.strides[0] // 2
    times = []
    t = 100.0
    for n in range(warm + ticks):
        t += 1.0 / 60
        for k in range(2):                       # what App.scroll_lanes hands over once a UI frame
            iv = i32(F.lane_box(k, pps=zoom))
            dv = f64(F.lane_data(10.0 + n / 60.0, 1.0, t, 20.0, 24.0))
            arr, bg, cols, cue = refs[k]
            L.hd_scroll_set(k, s, iv, dv, arr.ctypes.data, bg.ctypes.data, cols.ctypes.data, cue.ctypes.data)
        t0 = time.perf_counter()
        if PANEL:
            L.hd_scroll_draw2(t, s, fb_a, fbs, 0, 0, F.CW, F.CHH, pfb_a, pfs, F.W, F.H)
        else:
            L.hd_scroll_draw(t, s, fb_a, fbs, 0, 0, F.CW, F.CHH)
        dt = time.perf_counter() - t0
        if n >= warm:
            times.append(dt * 1e6)
    return times


def show(name, times):
    med = statistics.median(times)
    print(f"{name:>10}  median {med:7.1f} us  mean {statistics.fmean(times):7.1f}  "
          f"p95 {sorted(times)[int(len(times) * 0.95)]:7.1f}  min {min(times):7.1f}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--orig", default="HEAD~1",
                    help="git ref of the original czhdmi.c ('' skips it; HEAD~1 once the change is committed)")
    ap.add_argument("--zoom", type=int, default=25)
    ap.add_argument("--ticks", type=int, default=600)
    a = ap.parse_args()
    orig, new = build(a.orig or None)
    reps = 3
    for zoom in (a.zoom,):
        print(f"zoom {zoom} pps, {a.ticks} ticks, median of {reps} runs")
        for name, path in (("orig", orig), ("new", new)):
            if path is None:
                continue
            best = None
            for _ in range(reps):
                ts = run(path, zoom, a.ticks)
                med = statistics.median(ts)
                best = ts if best is None or med < statistics.median(best) else best
            show(name, best)
