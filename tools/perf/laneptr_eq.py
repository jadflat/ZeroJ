#!/usr/bin/env python3
"""w73a: Scroller.lane C_LANEPTR (pointer cache per refs tuple) vs the _ptr-per-call path.
Synthetic lane() hand-overs on the real staged Scroller (fake hd_scroll_set records every
argument): random refs (reused and fresh tuples, one non-contiguous member), decks, take-backs.
0 mismatches or fail; then interleaved off/on timing of lane() itself.

  python tools/perf/drawbench.py --stage
  python tools/perf/laneptr_eq.py
"""
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import drawbench as B
import numpy as np


def main():
    B.HI[0] = True
    sys.path.insert(0, os.path.join(B.STAGE, "app"))
    mod, app = B._setup("czdj")
    B._batch(mod, app, 20)
    sc = app.screen.scroll
    rec = []

    def fake(k, s, ints, dbl, a, b, c, d):
        rec.append((k, s, tuple(ints) if ints is not None else None,
                    tuple(dbl) if dbl is not None else None, a, b, c, d))

    sc.L.hd_scroll_set = fake
    rng = np.random.default_rng(73)
    pool = []
    for i in range(6):
        pool.append((rng.integers(0, 256, (90, 4), np.uint8),          # arr
                     rng.integers(0, 256, (40, 90, 3), np.uint8),      # bg
                     rng.integers(0, 256, (90, 1, 3), np.uint8),       # cols
                     rng.integers(0, 256, (1, 1, 3), np.uint8)))       # cue
    pool.append((pool[0][0][::2], pool[0][1], pool[0][2], pool[0][3]))   # non-contiguous arr -> ptr None
    # like scroll_lanes: one stable refs tuple per deck (lane_args' c[5]), occasionally swapped
    prim = [pool[0], pool[1]]
    trials = []
    for t in range(20000):
        k = int(rng.integers(0, 2))
        r = rng.random()
        if r < 0.90:
            refs = prim[k]
        elif r < 0.95:
            refs = tuple(prim[k])                   # fresh tuple, same arrays (identity miss, same ptrs)
        else:
            refs = pool[int(rng.integers(0, len(pool)))]
        v = tuple(int(x) for x in rng.integers(-5, 2000, 8))
        d = tuple(float(x) for x in rng.uniform(-2, 500, 8))
        trials.append((k, v, d, refs, rng.random() < 0.001))
    seqs = []
    for on in (False, True):
        mod.C_LANEPTR = on
        sc.keep = [None, None]
        sc.lptr = [None, None]
        rec.clear()
        for (k, v, d, refs, tb) in trials:
            sc.lane(k, v, d, refs)
            if tb:
                sc.lane(k)                          # take-back between hand-overs
        seqs.append(list(rec))
    bad = sum(1 for a, b in zip(*seqs) if a != b) + abs(len(seqs[0]) - len(seqs[1]))
    print(f"laneptr_eq: {len(seqs[0])} hand-overs, {bad} mismatches")

    # timing: lane() with a no-op hd_scroll_set, interleaved rounds flipping the switch
    sc.L.hd_scroll_set = lambda *a: None
    sub = trials[:4000]

    def timed(on):
        mod.C_LANEPTR = on
        sc.keep = [None, None]
        sc.lptr = [None, None]
        t0 = time.perf_counter()
        for (k, v, d, refs, tb) in sub:
            sc.lane(k, v, d, refs)
        return (time.perf_counter() - t0) * 1e6 / len(sub)

    offs, ons = [], []
    for r in range(9):
        (ons if r % 2 else offs).append(timed(r % 2 == 1))
    print(f"lane() us/call  off median {statistics.median(offs):.2f}  on median {statistics.median(ons):.2f}")
    print("offs", [round(x, 2) for x in offs], "ons", [round(x, 2) for x in ons])
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
