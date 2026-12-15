#!/usr/bin/env python3
"""w73c chunk 1: cmix_bake_sel vs _bake's Python selection loop (czdj.py _bake, _HIT branch).

    python tools/perf/bakesel_eq.py

Builds czmix.dll with zig into ./_b, then over many random box sets and query boxes compares the C
indices (newest first) against a verbatim copy of the Python loop; prints mismatches (want 0) and a
median-of-runs timing of the Python loop vs the C call (+ sorted() slice, as _bake uses it).
"""
import ctypes as C
import os
import statistics
import subprocess
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
ZIG = os.environ.get("ZIG") or "zig"
OUT = os.path.join(HERE, "_b", "czmix_bakesel.dll")
os.makedirs(os.path.dirname(OUT), exist_ok=True)
subprocess.run([ZIG, "cc", "-target", "x86_64-windows-gnu", "-O2", "-shared", "-s", "-std=gnu99",
                "-Wall", "-Wno-nan-infinity-disabled", "-o", OUT,
                os.path.join(ROOT, "src", "native", "czmix.c")], check=True)

L = C.CDLL(OUT)
L.cmix_bake_sel.restype = C.c_int
L.cmix_bake_sel.argtypes = [C.c_void_p, C.c_int, C.c_int, C.c_int, C.c_int, C.c_int, C.c_void_p]


def py_sel(tb, n, bx0, by0, bx1, by1):          # czdj.py _bake's loop, verbatim (hs only)
    hit, hs, i = [], [], n - 1
    while i >= 0:
        j = i * 4
        x0, y0, x1, y1 = tb[j], tb[j + 1], tb[j + 2], tb[j + 3]
        if x0 < bx1 and bx0 < x1 and y0 < by1 and by0 < y1:
            hit += (x0, y0, x1, y1)
            hs.append(i)
        elif hit:
            k = 0
            while k < len(hit):
                if x0 < hit[k + 2] and hit[k] < x1 and y0 < hit[k + 3] and hit[k + 1] < y1:
                    hit += (x0, y0, x1, y1)
                    hs.append(i)
                    break
                k += 4
        i -= 1
    return hs


rng = np.random.default_rng(73)
bad = tot = 0
cases = []
for trial in range(3000):
    n = int(rng.integers(0, 130))
    x0 = rng.integers(-20, 320, n); y0 = rng.integers(-20, 200, n)
    x1 = x0 + rng.integers(0, 60, n); y1 = y0 + rng.integers(0, 40, n)
    boxes = np.stack([x0, y0, x1, y1], 1).astype(np.int32) if n else np.empty((0, 4), np.int32)
    qx, qy = int(rng.integers(-10, 340)), int(rng.integers(-10, 220))
    q = (qx, qy, qx + int(rng.integers(0, 80)), qy + int(rng.integers(0, 50)))
    cases.append((boxes, q))
    out = np.empty(max(n, 1), np.int32)
    cnt = L.cmix_bake_sel(boxes.ctypes.data, n, *q, out.ctypes.data)
    want = py_sel(boxes.ravel().tolist(), n, *q)
    tot += 1
    if out[:cnt].tolist() != want:
        bad += 1
print(f"cases {tot} mismatches {bad}")

# timing: median of runs over a realistic overlay list (n=120, query hits a few, chains pull in more)
boxes = []
for i in range(120):
    x, y = 10 + (i * 37) % 280, 10 + (i * 53) % 150
    boxes += [x, y, x + 18, y + 10]
q = (100, 60, 140, 85)
out = np.empty(120, np.int32)
tb = boxes


def run_py():
    return py_sel(tb, 120, *q)


def run_c():
    cnt = L.cmix_bake_sel(boxes_ptr, 120, *q, out.ctypes.data)
    return sorted(out[:cnt].tolist())


arr = np.array(boxes, np.int32)
boxes_ptr = arr.ctypes.data
for name, fn in (("py", run_py), ("c", run_c)):
    ts = []
    for _ in range(11):
        t0 = time.perf_counter()
        for _i in range(2000):
            fn()
        ts.append((time.perf_counter() - t0) / 2000 * 1e6)
    print(name, f"median {statistics.median(ts):.2f} us/call  selected {len(fn())}")
