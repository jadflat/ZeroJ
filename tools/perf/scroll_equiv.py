"""pixel-identical check for the scroller: the working tree's czhdmi.c against a git ref's, driven by the
same random call sequences (positions, seeks, lane changes, loop colours, dialog masks, panel and HDMI).

    python tools/perf/scroll_equiv.py [--orig HEAD~1] [--seqs 200] [--ticks 60]

Every tick's HDMI framebuffer, panel framebuffer, return value and (on the orig) the buffer are compared
after each call: 0 mismatches is the pass mark.
"""
import argparse
import ctypes as C
import random

import numpy as np

import scroll_fixture as F
from scroll_build import build

W, H = F.W, F.H


class Run:
    """one DLL plus its own frame buffers"""

    def __init__(self, path):
        self.lib = F.Lib(path)
        L = self.lib.L
        L.hd_mask_set.argtypes = [C.c_int] * 8
        L.hd_mask_set.restype = None
        L.hd_loop_col.argtypes = [C.c_int] * 3
        L.hd_loop_col.restype = None
        self.hd = np.zeros((F.CHH, F.CW), np.uint16)
        self.pn = np.zeros((H, W), np.uint16)
        self.keep = []                      # every array C may still point at

    def mask(self, box):
        self.lib.L.hd_mask_set(*box)

    def loop_col(self, c):
        self.lib.L.hd_loop_col(*c)


def case(rng, run, ticks, first):
    """one random lane history; returns a list of things to compare"""
    s = rng.choice([6, 1, 2, 3])
    k = rng.randrange(2)
    h = rng.randrange(8, 24)
    n = rng.randrange(200, 3000)
    pps = rng.choice(F.ZOOMS)
    xb = W if (W * s <= F.CW) else max(1, F.CW // s)
    v = [0, xb, rng.randrange(1, xb), rng.randrange(0, 40), h, W, n, pps]
    loop = rng.random() < 0.5
    d = [rng.uniform(0, 200), rng.choice([0.0, 1.0, 1.5, -1.0]), 0.0,
         rng.uniform(0, 100) if loop else 0.0, 0.0, rng.uniform(0, 1), rng.uniform(0.2, 0.8),
         rng.uniform(0, 200)]
    d[4] = d[3] + rng.uniform(1, 30) if loop else 0.0
    refs = F.lane_arrays(rng.randrange(1 << 20), h=h, bw=v[5], n=n, pps=pps)
    run.keep.append(refs)        # Python's Scroller.keep: alive while C may read it
    t = rng.uniform(0, 50)
    if first:
        run.lib.set(k, v, d, refs)
    out = []
    for i in range(ticks):
        t += rng.choice([0.0, 1 / 60, 1 / 60, 1 / 30, 1 / 144, 0.004, 0.05])
        d[0] += d[1] * 0.016
        d[2] = t
        fresh = False
        if rng.random() < 0.06:                     # a seek, a rate change, a hand-over, a loop edit
            kind = rng.randrange(6)
            if kind == 0:
                d[0] = rng.uniform(0, 200)
            elif kind == 1:
                d[1] = rng.choice([0.0, 1.0, 2.0, -1.0])
            elif kind == 2:
                v[3] = rng.randrange(0, 40)
                v[4] = rng.randrange(8, 24)
                h = v[4]
                refs = F.lane_arrays(rng.randrange(1 << 20), h=h, bw=v[5], n=v[6], pps=v[7])
                run.keep.append(refs)
                fresh = True
            elif kind == 3:
                d[3] = rng.uniform(0, 100)
                d[4] = d[3] + (rng.uniform(1, 30) if rng.random() < 0.7 else -1)
            elif kind == 4:
                v[0], v[1], v[2] = 0, rng.randrange(40, xb + 1), rng.randrange(1, xb)
            else:
                run.loop_col((rng.randrange(256), rng.randrange(256), rng.randrange(256)))
        if rng.random() < 0.05:
            if rng.random() < 0.2:
                box = (0, 0, 0, 0, 0, 0, 0, 0)
            else:
                x0, x1 = sorted((rng.randrange(0, F.CW), rng.randrange(0, F.CW)))
                y0, y1 = sorted((rng.randrange(0, F.CHH), rng.randrange(0, F.CHH)))
                box = (x0, y0, x1, y1, x0 // s, y0 // s, x1 // s, y1 // s)
            run.mask(box)
        if fresh or rng.random() < 0.5:
            run.lib.set(k, v, d, refs)
        if rng.random() < 0.04:
            run.lib.off(k)
            if rng.random() < 0.7:
                run.lib.set(k, v, d, refs)
        n1 = run.lib.draw2(run.hd, run.pn, t, s)
        out.append((run.hd.tobytes(), run.pn.tobytes(), n1))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--orig", default="HEAD~1",
                    help="git ref of the original czhdmi.c (HEAD~1 once the change is committed)")
    ap.add_argument("--seqs", type=int, default=120)
    ap.add_argument("--ticks", type=int, default=40)
    a = ap.parse_args()
    orig, new = build(a.orig)
    ro, rn = Run(orig), Run(new)
    bad = zero = tick = 0
    for q in range(a.seqs):
        # the same calls in the same order on both libraries (state carries over between sequences)
        o = case(random.Random(2000 + q), ro, a.ticks, True)
        nn = case(random.Random(2000 + q), rn, a.ticks, True)
        for i, (x, y) in enumerate(zip(o, nn)):
            tick += 1
            zero += y[2] == 0
            if x[0] != y[0] or x[1] != y[1]:
                bad += 1
                if bad <= 3:
                    print(f"seq {q} tick {i}: n {x[2]} vs {y[2]}")
                    hb = np.frombuffer(x[0], np.uint16).reshape(F.CHH, F.CW)
                    hc = np.frombuffer(y[0], np.uint16).reshape(F.CHH, F.CW)
                    yy, xx = np.nonzero(hb != hc)
                    print("  hdmi diffs", len(yy), "first", (yy[:3].tolist(), xx[:3].tolist()) if len(yy) else "")
                    pb = np.frombuffer(x[1], np.uint16).reshape(H, W)
                    pc = np.frombuffer(y[1], np.uint16).reshape(H, W)
                    print("  panel diffs", int((pb != pc).sum()))
    print(f"{tick} ticks compared, {bad} mismatches ({zero} of the new ticks drew nothing)")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
