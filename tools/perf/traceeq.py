#!/usr/bin/env python3
"""w73a chunk 1: hd_trace (czhdmi v19) vs the Python _np_hline/_np_vline it replaces in loop_trace.
Random frames and segments (in bounds, clipped, reversed, zero-length, off-frame): 0 mismatches or fail.
Also times C vs the per-segment Python loop. Needs the PC dll in stage/app/bin (drawbench --stage)."""
import ctypes as C
import os
import statistics
import subprocess
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
DLL = os.path.join(ROOT, "stage", "app", "bin", "czhdmi.dll")
ZIG = os.environ.get("ZIG") or "zig"
if not os.path.exists(DLL):
    os.makedirs(os.path.dirname(DLL), exist_ok=True)
    subprocess.run([ZIG, "cc", "-target", "x86_64-windows-gnu", "-O2", "-ffast-math", "-shared",
                    "-std=gnu99", "-Wall", "-Wno-nan-infinity-disabled", "-o", DLL,
                    os.path.join(ROOT, "src", "native", "czhdmi.c")], check=True)
L = C.CDLL(DLL)
vp, i = C.c_void_p, C.c_int
L.hd_trace.argtypes = [vp, i, i, i, i, i, i, vp]
L.hd_trace.restype = None
F = C.PYFUNCTYPE(None, vp, i, i, i, i, i, i, vp)(("hd_trace", L))
print("hd_version", L.hd_version())


def ref(fr, col, segs):
    """FastDraw._np_hline/_np_vline exactly, per segment (axis-aligned only, as loop_trace makes)"""
    h, w = fr.shape[:2]
    for x0, y0, x1, y1 in segs:
        if y0 == y1:
            if 0 <= y0 < h:
                a, b = min(x0, x1), max(x0, x1)
                if b >= 0 and a < w:
                    fr[y0, max(0, a):min(w - 1, b) + 1] = col
        elif x0 == x1:
            if 0 <= x0 < w:
                a, b = min(y0, y1), max(y0, y1)
                if b >= 0 and a < h:
                    fr[max(0, a):min(h - 1, b) + 1, x0] = col


def main():
    rng = np.random.default_rng(73)
    bad = trials = 0
    for t in range(4000):
        w, h = int(rng.integers(1, 340)), int(rng.integers(1, 180))
        base = rng.integers(0, 256, (h, w, 3), dtype=np.uint8)
        n = int(rng.integers(0, 7))
        segs = []
        for _ in range(n):
            # bias to plausible rim segments, but include wild coordinates
            x0, y0 = int(rng.integers(-30, w + 30)), int(rng.integers(-30, h + 30))
            if rng.random() < 0.5:
                segs.append((x0, y0, int(rng.integers(-30, w + 30)), y0))
            else:
                segs.append((x0, y0, x0, int(rng.integers(-30, h + 30))))
        col = tuple(int(v) for v in rng.integers(0, 256, 3))
        a, b = base.copy(), base.copy()
        ref(a, col, segs)
        arr = np.array([v for s in segs for v in s], dtype=np.int32)
        L.hd_trace(b.ctypes.data, w, h, col[0], col[1], col[2], n,
                   arr.ctypes.data if n else b.ctypes.data)
        trials += 1
        if not np.array_equal(a, b):
            bad += 1
            if bad <= 3:
                print("MISMATCH", w, h, col, segs)
    print(f"traceeq: {trials} trials, {bad} mismatches")

    # timing: loop_trace shapes (rim of a 30x13 button, frac swept), C vs python segments
    fr = np.zeros((170, 320, 3), np.uint8)
    segsets = []
    for frac in np.linspace(0, 1, 41):
        x0, y0, x1, y1 = 72, 89, 99, 99
        rw, rh, left, ss = x1 - x0, y1 - y0, frac * 2 * (x1 - x0 + y1 - y0), []
        for (ax, ay, dx, dy, n) in ((x0, y0, 1, 0, rw), (x1, y0, 0, 1, rh), (x1, y1, -1, 0, rw), (x0, y1, 0, -1, rh)):
            if left <= 0:
                break
            k = min(n, left)
            ss.append((ax, ay, round(ax + dx * k), round(ay + dy * k)))
            left -= n
        segsets.append(ss)
    col = (255, 190, 0)

    def timed(fn, reps=2000):
        best = []
        for _ in range(7):
            t0 = time.perf_counter()
            for _ in range(reps):
                for ss in segsets:
                    fn(ss)
            best.append((time.perf_counter() - t0) / (reps * len(segsets)) * 1e6)
        return statistics.median(best)

    def py(ss):
        ref(fr, col, ss)

    import array as _arr
    def cc(ss):   # as loop_trace calls it: PYFUNCTYPE (GIL kept) over an array.array of segments
        a = _arr.array("i")
        for s in ss:
            a.extend(s)
        F(fr.ctypes.data, 320, 170, col[0], col[1], col[2], len(ss), a.buffer_info()[0])

    print(f"python {timed(py):.2f} us/call   C {timed(cc):.2f} us/call")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
