#!/usr/bin/env python3
"""w73b: hd_led_bar (C) vs czdj's led_bar()+paste (Python), random strips/states into a 320x170 frame.
    python tools/perf/led_eq.py [--cases 4000]
0 mismatches is the pass mark; also times old (cache dict + numpy paste) vs new (one C call)."""
import argparse
import ctypes as C
import os
import statistics
import subprocess
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
ZIG = os.environ.get("ZIG") or "zig"
DLL = os.path.join(os.path.join(ROOT, "stage", "app", "bin", "czhdmi.dll"))


def old_bar(cache, lit, dim, n, pk):
    a = cache.get((n, pk))
    if a is None:
        h = dim.shape[0]
        a = dim.copy()
        if n:
            a[h - n:] = lit[h - n:]
        if pk >= 3:
            a[h - pk:h - pk + 2] = lit[h - pk:h - pk + 2]
        cache[(n, pk)] = a
    return a


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=int, default=4000)
    a = ap.parse_args()
    os.makedirs(os.path.dirname(DLL), exist_ok=True)
    subprocess.run([ZIG, "cc", "-target", "x86_64-windows-gnu", "-O2", "-ffast-math", "-shared",
                    "-std=gnu99", "-Wall", "-Wno-nan-infinity-disabled", "-o", DLL,
                    os.path.join(ROOT, "src", "native", "czhdmi.c")], check=True)
    L = C.CDLL(DLL)
    assert L.hd_version() >= 19, L.hd_version()
    L.hd_led_bar.argtypes = [C.c_void_p, C.c_int, C.c_void_p, C.c_void_p, C.c_int, C.c_int, C.c_int, C.c_int]
    L.hd_led_bar.restype = None
    rng = np.random.default_rng(73)
    bad = 0
    for q in range(a.cases):
        w = int(rng.choice([3, 4]))
        h = int(rng.choice([57, 60, 66, 30, 9]))
        lit = rng.integers(0, 256, (h, w, 3), dtype=np.uint8)
        dim = rng.integers(0, 256, (h, w, 3), dtype=np.uint8)
        n = int(rng.integers(0, h + 1))
        pk = int(rng.integers(0, h + 1))
        x0 = int(rng.integers(0, 320 - w))
        y0 = int(rng.integers(0, 170 - h))
        f1 = rng.integers(0, 256, (170, 320, 3), dtype=np.uint8)
        f2 = f1.copy()
        f1[y0:y0 + h, x0:x0 + w] = old_bar({}, lit, dim, n, pk)
        L.hd_led_bar(f2.ctypes.data + (y0 * 320 + x0) * 3, f2.strides[0], lit.ctypes.data,
                     dim.ctypes.data, h, w * 3, n, pk)
        if not np.array_equal(f1, f2):
            bad += 1
            if bad <= 3:
                print("case", q, "h,w,n,pk,x,y=", h, w, n, pk, x0, y0,
                      "diffs", int((f1 != f2).sum()))
    print(f"{a.cases} cases, {bad} mismatches")
    # timing: the drawbench shape (22 segments, 3 px wide), cache warm, into a 320x170 frame
    lit = rng.integers(0, 256, (66, 3, 3), dtype=np.uint8)
    dim = rng.integers(0, 256, (66, 3, 3), dtype=np.uint8)
    fr = np.zeros((170, 320, 3), np.uint8)
    cache = {}
    for n in range(0, 67, 3):                     # warm every (n,pk) state the meter takes
        old_bar(cache, lit, dim, n, n)
    def t_old():
        for k in range(2000):
            n = (k % 23) * 3
            fr[87:153, 100:103] = old_bar(cache, lit, dim, n, n)
    def t_new():
        f = L.hd_led_bar
        base = fr.ctypes.data + (87 * 320 + 100) * 3
        for k in range(2000):
            n = (k % 23) * 3
            f(base, fr.strides[0], lit.ctypes.data, dim.ctypes.data, 66, 9, n, n)
    ts = []
    for fn in (t_old, t_new, t_old, t_new, t_old, t_new):
        t0 = time.perf_counter()
        fn()
        ts.append((time.perf_counter() - t0) / 2000 * 1e6)
    print("us/call  old median %.2f  new median %.2f" % (statistics.median(ts[::2]), statistics.median(ts[1::2])))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
