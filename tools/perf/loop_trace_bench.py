#!/usr/bin/env python3
"""w73a: loop_trace old python path vs CZDJ_C_TRACE (hd_trace) on a real FastDraw from a
drawbench frame: pixel equality (with the frame's real overlays live) + in-process AB timing.
Run after: python tools/perf/drawbench.py --stage"""
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import drawbench as B

B.HI[0] = True
sys.path.insert(0, os.path.join(B.STAGE, "app"))
mod, app = B._setup("czdj")
import numpy as np
dr = mod.FastDraw(np.zeros((mod.H, mod.W, 3), np.uint8), hi=True)
dr.text((70, 90), "LOOP", font=mod.F8B, fill=(200, 200, 200))   # a live overlay for _bake, as in a frame
assert dr._np is not None and dr.ov, "no numpy canvas / overlay"
BOX = (72, 88, 28, 11)
COL = (255, 190, 0)
FRACS = [i / 40 for i in range(41)]


def run(trace_on):
    mod.C_TRACE = trace_on
    snap_np = dr._np.copy()
    snap_ov = list(dr.ov)
    for f in FRACS:
        app.loop_trace(dr, BOX[0], BOX[1], BOX[2], BOX[3], f, COL)
    out = dr._np.copy()
    dr._np[80:115, 60:120] = snap_np[80:115, 60:120]
    dr.ov[:] = snap_ov
    return out


a, b = run(False), run(True)
print("pixels equal:", bool((a == b).all()), "differing px:", int((a != b).any(-1).sum()))

def timed(on, reps=300):
    mod.C_TRACE = on
    snap_np = dr._np.copy()
    snap_ov = list(dr.ov)
    best = []
    for _ in range(7):
        t0 = time.perf_counter()
        for _ in range(reps):
            for f in FRACS:
                app.loop_trace(dr, BOX[0], BOX[1], BOX[2], BOX[3], f, COL)
                dr._np[80:115, 60:120] = snap_np[80:115, 60:120]
                dr.ov[:] = snap_ov
        best.append((time.perf_counter() - t0) / (reps * len(FRACS)) * 1e6)
    return statistics.median(best)

pa = pb = 0.0
for _ in range(3):
    pa = timed(False)
    pb = timed(True)
    print(f"python {pa:.2f} us/call   C {pb:.2f} us/call")
print(f"median-of-medians python {pa:.2f}  C {pb:.2f}")
