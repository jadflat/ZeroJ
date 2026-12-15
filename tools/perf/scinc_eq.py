"""CZDJ_SCINC check and bench: the scroller's kept pictures as rings that grow at their ends (the working tree's
czhdmi.c with CZDJ_SCINC=1) against the whole draws, on the same random scroll histories, both lanes, HDMI and
panel (hd_scroll_draw2 as hd_scroll_run2 calls it).

    python tools/perf/scinc_eq.py [--orig HEAD~1] [--steps 2000] [--scale 6] [--seed 7] [--runs 3]

Three libraries get the same calls: a git ref's czhdmi.c (orig), the working tree's with CZDJ_SCINC unset (off:
it must be the orig, byte for byte) and the working tree's with CZDJ_SCINC=1 (inc). Every step re-hands each
lane's position as App.scroll_lanes does once a UI frame, then draws one tick; the HDMI framebuffer, the panel
framebuffer and the return value are compared after each. The histories run both ways, jump (inside the margin
and past it), change the zoom (a new wave array and pixels a second), the cue, the grid (dense ones too), the
loop (on column lines too) and its colour, move a dialog's mask, and turn lanes off and on.
A tick's C time (the best of --runs replays) and the bytes the scroller wrote a tick (hd_sc_stats: the off and
inc libraries) are reported at the end. 0 mismatches on both lines is the pass mark.
"""
import argparse
import ctypes as C
import os
import random
import shutil
import statistics
import time

import numpy as np

import scroll_fixture as F
from scroll_build import OUT, build

W, H = F.W, F.H
DT = [1 / 60] * 12 + [1 / 60, 1 / 30, 0.004, 0.05, 0.0]      # a tick's length: mostly a frame, sometimes a stall


class Lib(F.Lib):
    """scroll_fixture.Lib at a chosen scale, with the loop colour, the dialog mask and the counters bound"""

    def __init__(self, path, s):
        self.s = s
        super().__init__(path)
        i = C.c_int
        self.L.hd_loop_col.argtypes = [i] * 3
        self.L.hd_loop_col.restype = None
        self.L.hd_mask_set.argtypes = [i] * 8
        self.L.hd_mask_set.restype = None
        self.stats = getattr(self.L, "hd_sc_stats", None)
        if self.stats is not None:
            self.stats.argtypes = [C.POINTER(C.c_uint64)]
            self.stats.restype = None
            self.buf = (C.c_uint64 * 5)()

    def set(self, k, v, d, refs):
        arr, bg, cols, cue = refs
        self.L.hd_scroll_set(k, self.s, F.i32(v), F.f64(d), arr.ctypes.data, bg.ctypes.data, cols.ctypes.data,
                             cue.ctypes.data)

    def off(self, k):
        self.L.hd_scroll_set(k, self.s, None, None, None, None, None, None)

    def draw2(self, fb, pfb, now):
        return self.L.hd_scroll_draw2(now, self.s, fb.ctypes.data, fb.strides[0] // 2, 0, 0, self.s * W, self.s * H,
                                      pfb.ctypes.data, pfb.strides[0] // 2, W, H)

    def counters(self):
        """hd_sc_stats: None on a library without it"""
        if self.stats is None:
            return None
        self.stats(self.buf)
        return list(self.buf)


def history(rng, steps, s):
    """the calls of `steps` ticks: [(t, [(v, d, refs) or None per lane], (name, args) or None)]"""
    out, lanes = [], []
    for k in range(2):
        pps = rng.choice(F.ZOOMS)
        n = 60 * pps * 6                                   # six minutes of wave at that zoom
        la = rng.uniform(10, 30)
        lanes.append({"v": [0, W, W // 2, F.WWY[k], F.WWH, W, n, pps],
                      "refs": F.lane_arrays(rng.randrange(1 << 30), n=n, pps=pps),
                      "d": [rng.uniform(0, 60), 1.0, 0.0, la, la + 8.0, rng.uniform(0, 1), 0.5, rng.uniform(0, 60)],
                      "on": True})
    t, t0 = rng.uniform(0, 50), 0.0
    for _ in range(steps):
        t0, t = t, t + rng.choice(DT)
        calls, event = [], None
        for st in lanes:
            v, d, r = st["v"], st["d"], rng.random()
            if r < 0.004:                                 # a seek: most within what a picture holds, some far past it
                d[0] += rng.choice([-1, 1]) * (rng.uniform(0, 0.6) if rng.random() < 0.7 else rng.uniform(0.6, 40))
            elif r < 0.008:
                d[1] = rng.choice([0.0, 1.0, 1.3, 1.5, -1.0, -0.6, 2.0])
            elif r < 0.010:                               # the zoom: another wave array, other pixels a second
                v[7] = rng.choice([z for z in F.ZOOMS if z != v[7]])
                st["refs"] = F.lane_arrays(rng.randrange(1 << 30), n=v[6], pps=v[7])
            elif r < 0.012:
                d[7] = rng.uniform(0, 120)                 # the cue
            elif r < 0.014:                               # the grid, the dense ones included
                d[5] = rng.uniform(0, 1)
                d[6] = rng.choice([0.3, 0.46875, 0.5, 0.06, 0.05, 0.05])
            elif r < 0.019:                               # a loop: off, anywhere, or on a column's line
                if rng.random() < 0.25:
                    d[3] = d[4] = 0.0
                else:
                    d[3] = rng.randrange(0, 6000) / rng.choice([z * s for z in F.ZOOMS]) if rng.random() < 0.6 \
                        else rng.uniform(0, 120)
                    d[4] = d[3] + rng.uniform(0.5, 40)
            elif r < 0.021:
                st["on"] = not st["on"]
            d[0] += d[1] * (t - t0)
            d[2] = t
            calls.append((list(v), list(d), st["refs"]) if st["on"] else None)   # a tick's copy: v and d go on moving
        r = rng.random()
        if r < 0.002:
            event = ("hd_loop_col", (rng.randrange(256), rng.randrange(256), rng.randrange(256)))
        elif r < 0.005:
            if rng.random() < 0.2:
                event = ("hd_mask_set", (0,) * 8)
            else:
                x0, x1 = sorted((rng.randrange(0, s * W), rng.randrange(0, s * W)))
                y0, y1 = sorted((rng.randrange(0, s * H), rng.randrange(0, s * H)))
                event = ("hd_mask_set", (x0, y0, x1, y1, x0 // s, y0 // s, x1 // s, y1 // s))
        out.append((t, calls, event))
    return out


def replay(libs, ops, s):
    """the whole history on the libraries side by side, a tick at a time: ({name: the us a tick}, mismatches)"""
    fbs = [(np.zeros((s * H, s * W), np.uint16), np.zeros((H, W), np.uint16)) for _ in libs]
    times = {name: [] for name, _, _ in libs}
    on, bad, drawn = [False, False], 0, 0
    for t, calls, event in ops:
        if event:
            for _, lib, _ in libs:
                getattr(lib.L, event[0])(*event[1])
        for k, c in enumerate(calls):
            for _, lib, _ in libs:
                if c is None:
                    if on[k]:
                        lib.off(k)
                else:
                    lib.set(k, *c)
            on[k] = c is not None
        ref = None
        for (name, lib, _), (hd, pn) in zip(libs, fbs):
            t0 = time.perf_counter()
            n = lib.draw2(hd, pn, t)
            times[name].append((time.perf_counter() - t0) * 1e6)
            got = (hd.tobytes(), pn.tobytes(), n)
            if ref is None:
                ref, drawn = got, drawn + n
            elif got != ref:
                bad += 1
                if bad <= 3:
                    print(f"  {name} vs {libs[0][0]}, tick {len(times[name]) - 1}: return {ref[2]} vs {n}, hdmi pixels "
                          f"{int((np.frombuffer(ref[0], np.uint16) != np.frombuffer(got[0], np.uint16)).sum())}, "
                          f"panel pixels {int((np.frombuffer(ref[1], np.uint16) != np.frombuffer(got[1], np.uint16)).sum())}")
    return times, bad, drawn


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--orig", default="HEAD~1", help="git ref of the original czhdmi.c (HEAD~1 once this is committed)")
    ap.add_argument("--steps", type=int, default=2000)
    ap.add_argument("--scale", type=int, default=6, help="HDMI pixels per low-res pixel (the board runs 4)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--runs", type=int, default=3)
    a = ap.parse_args()
    orig, new = build(a.orig)
    off, inc = os.path.join(OUT, "new_off.dll"), os.path.join(OUT, "new_inc.dll")
    for dst in (off, inc):                    # the same library twice: each copy reads CZDJ_SCINC for itself
        shutil.copyfile(new, dst)
    s, n = a.scale, a.steps
    ops = history(random.Random(a.seed), n, s)
    print(f"scale {s}, {n} steps, two lanes: HDMI pictures {W * s + 2 * 192} x {F.WWH * s}, panel {W + 48} x {F.WWH}")
    libs, best, start = [], {}, {}
    for name, path, flag in (("orig", orig, None), ("off", off, None), ("inc", inc, "1")):
        # a library reads CZDJ_SCINC once, at its first box. The PC one's C runtime has the variable when it is
        # set before the library is loaded and again at that first box, so it is set for both (a lane's first
        # set and draw are done alone below, before the three are drawn side by side)
        if flag is None:
            os.environ.pop("CZDJ_SCINC", None)
        else:
            os.environ["CZDJ_SCINC"] = flag
        lib = (name, Lib(path, s), flag)
        libs.append(lib)
        start[name] = lib[1].counters()
        for _ in range(a.runs):                 # the time: each library alone, the best of the replays
            ts, _, _ = replay((lib,), ops, s)
            if name not in best or statistics.median(ts[name]) < statistics.median(best[name]):
                best[name] = ts[name]
    os.environ.pop("CZDJ_SCINC", None)
    times, bad, drawn = replay(libs, ops, s)
    print(f"equivalence: {bad} mismatches ({n} ticks, {drawn} lane boxes drawn; off and inc each against orig)")
    print(f"a tick's C time in us (each library alone, the best of {a.runs} replays)")
    for name, lib, _ in libs:
        q = sorted(best[name])
        print(f"  {name:>4}  median {statistics.median(q):8.1f}  mean {statistics.fmean(q):8.1f}  "
              f"p95 {q[int(len(q) * 0.95)]:8.1f}  max {q[-1]:8.1f}")
    per = n * a.runs
    for name, lib, _ in libs[1:]:
        c = [y - x for x, y in zip(start[name], lib.counters())]
        print(f"  {name}: a tick's writes {sum(c[:3]) / per / 1024:8.1f} KB = pictures {c[0] / per / 1024:7.1f}"
              f" (whole draws) + {c[1] / per / 1024:6.1f} (new columns) + framebuffers {c[2] / per / 1024:7.1f}; "
              f"{c[3] / a.runs:.0f} whole draws, {c[4] / a.runs:.0f} column runs a replay")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
