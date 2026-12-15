#!/usr/bin/env python3
"""w73b: panel_clock split path (CZDJ_C_PCLKSPLIT) vs the original recursive body, random texts/places.
    python tools/perf/pclksplit_eq.py [--cases 3000]
Compares the panel_only entries (place, pixels, cmix row) old vs new. 0 mismatches is the pass mark;
also times the split call old vs new (median of alternating runs)."""
import argparse
import os
import random
import statistics
import sys
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "stage", "app"))   # staged copy (python tools/perf/drawbench.py --stage)
import czdj as mod            # noqa: E402
import numpy as np            # noqa: E402


def old_clock(dr, x, y, text, col, split=False):
    """the pre-w73b panel_clock body, verbatim"""
    if split and len(text) > 2:
        n = len(text) - 2
        old_clock(dr, x, y, text[:n], col)
        old_clock(dr, x + n * 6, y, text[n:], col)
        k = ("gap", int(x) + n * 6 - 1, int(y))
        e = mod.PCLK.get(k)
        if e is None:
            g = mod.DM_LO.get("gapcol")
            if g is None:
                a = np.empty((9, 1, 4), np.uint8)
                a[:] = mod.DM_BG + (255,)
                g = mod.DM_LO["gapcol"] = (mod.Image.fromarray(a, "RGBA"), a, a.ctypes.data)
            e = mod.PCLK[k] = mod._pstrip(k[1], k[2], g[0], g[1], g[2])
        dr.panel_only.append(e)
        return
    k = (int(x), int(y), text, col)
    e = mod.PCLK.get(k)
    if e is None:
        if len(mod.PCLK) > 900:
            for o in list(mod.PCLK)[:150]:
                del mod.PCLK[o]
        v = mod.dm_strip(text, len(text), col, lo_only=True)
        e = mod.PCLK[k] = mod._pstrip(k[0], k[1], v[0], v[2], v[3])
    dr.panel_only.append(e)


def sig(dr):
    return [(e[0], e[2].tobytes(), e[3]) for e in dr.panel_only]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=int, default=3000)
    a = ap.parse_args()
    rng = random.Random(73)
    cols = [mod.SEG_ON, mod.SEG_RED, (70, 80, 100), mod.DECK_COL[0], mod.DECK_COL[1]]
    chars = "0123456789+-.:% "
    bad = 0
    mod.C_PCLKSPLIT = True
    for q in range(a.cases):
        text = "".join(rng.choice(chars) for _ in range(rng.randrange(1, 14)))
        x = rng.randrange(0, 300)
        y = rng.choice([66, 75, 3, 55])
        col = rng.choice(cols)
        split = rng.random() < 0.7
        d1 = types.SimpleNamespace(panel_only=[])
        d2 = types.SimpleNamespace(panel_only=[])
        old_clock(d1, x, y, text, col, split)
        mod.App.panel_clock(None, d2, x, y, text, col, split)
        if sig(d1) != sig(d2):
            bad += 1
            if bad <= 3:
                print("case", q, repr(text), x, y, col, split)
    print(f"{a.cases} cases, {bad} mismatches")
    # timing: one playing deck's split elapsed field, second ticking (state rotates every 60 calls)
    dr = types.SimpleNamespace(panel_only=[])
    def run(split_on, n=20000):
        mod.C_PCLKSPLIT = split_on
        dr.panel_only.clear()
        t0 = time.perf_counter()
        for i in range(n):
            dr.panel_only.clear()
            if split_on:
                mod.App.panel_clock(None, dr, 250, 75, f"12:{i // 60:02d}", (70, 80, 100), True)
            else:
                old_clock(dr, 250, 75, f"12:{i // 60:02d}", (70, 80, 100), True)
        return (time.perf_counter() - t0) / n * 1e6
    ts = []
    for on in (False, True, False, True, False, True):
        ts.append(run(on))
    print("us/call  old median %.2f  new median %.2f" % (statistics.median(ts[::2]), statistics.median(ts[1::2])))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
