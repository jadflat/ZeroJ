#!/usr/bin/env python3
"""w73a: scroll_lanes C_LANEARR fast path (reuse lane_args' validated array) vs lane_arr per deck.
Runs scroll_lanes on the real staged app through precomputed states (dialog, toast, REC arm,
saving, zoom, unloaded deck, swapped/invalid zw arrays, look change) recording every sc.lane
call (v, d, refs by content hash); sequences off vs on must match exactly. Then interleaved
timing of scroll_lanes with titles/clocks stubbed out (the part this chunk touches).

  python tools/perf/drawbench.py --stage
  python tools/perf/lanearr_eq.py
"""
import hashlib
import os
import statistics
import sys
import time
import types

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
    for d in app.decks:                            # freeze the recorded floats
        d.vis, d.vis_t = 12345.0, 999.0
    rec = []
    orig_lane = sc.lane

    def rec_lane(k, v=None, d=None, refs=None):
        if v is None:
            rec.append((k, None))
        else:
            rec.append((k, v, d, tuple(hashlib.sha1(np.ascontiguousarray(a).tobytes()).hexdigest()[:12]
                                         for a in refs)))
        return orig_lane(k, v, d, refs)

    sc.lane = rec_lane
    zooms = list(range(len(app.decks[0].zw)))
    z0, z1 = app.zoom, (zooms[0] if zooms[0] != app.zoom else zooms[-1])
    newarr = np.ascontiguousarray(np.zeros((500, 4), np.uint8))
    badarr = np.zeros((500, 4), np.float32)
    orig_wcol = app.wcol_wide
    orig_pcm = [d.pcm for d in app.decks]
    orig_zw = [list(d.zw) for d in app.decks]
    alt_wcol = [c.copy() for c in orig_wcol]

    def states():
        yield {}                                   # steady playing
        yield {"popup": 1}
        yield {"toast": 1}
        yield {"toast": 2}                         # toast expired
        yield {"rec_arm": 1}
        yield {"saving": 1}
        yield {"rec_arm": 1, "saving": 1}
        yield {"zoom": z1}
        yield {"zoom": z1, "popup": 1}
        yield {"unloaded": 0}
        yield {"unloaded": 1}
        yield {"zw_new": 0}
        yield {"zw_new": 1}
        yield {"zw_bad": 0}
        yield {"zw_bad": 1}
        yield {"look": 1}
        yield {"look": 1, "toast": 1, "zoom": z1}
        yield {"mode": "help"}
        yield {"mode": "help", "popup": 1}
        yield {}

    def apply(s):
        app.popup = object() if s.get("popup") else None
        app.toast_msg = "hi" if s.get("toast") else ""
        app.toast_t = time.monotonic() + (1000.0 if s.get("toast") == 1 else -1000.0)
        app.rec_arm = object() if s.get("rec_arm") else None
        app.vid.mux = types.SimpleNamespace(poll=lambda: None) if s.get("saving") else None
        app.zoom = s.get("zoom", z0)
        app.mode = s.get("mode", "mix")
        app.wcol_wide = alt_wcol if s.get("look") else orig_wcol
        for i, d in enumerate(app.decks):
            d.pcm = None if s.get("unloaded") == i else orig_pcm[i]
            d.zw[:] = orig_zw[i]
            if s.get("zw_new") == i:
                d.zw[z0] = newarr
            elif s.get("zw_bad") == i:
                d.zw[z0] = badarr

    seqs = []
    for on in (False, True):
        mod.C_LANEARR = on
        app.lane_args = [None, None]
        app.scroll_key = None
        rec.clear()
        for s in states():
            apply(s)
            app.scroll_lanes()
        seqs.append(list(rec))
    # restore
    apply({})
    for d in app.decks:
        d.zw[z0] = d.zw[z0]                        # (swapped entries stay swapped; eq already done)
    bad = sum(1 for a, b in zip(*seqs) if a != b) + abs(len(seqs[0]) - len(seqs[1]))
    print(f"lanearr_eq: {len(seqs[0])} lane calls over {len(list(states()))} states, {bad} mismatches")
    if bad:
        for i, (a, b) in enumerate(zip(*seqs)):
            if a != b:
                print("first mismatch", i, a, b)
                break

    # timing: real scroll_lanes, sc.lane/sc.text/sc.clock stubbed (unchanged by this chunk):
    # isolates lane_arr vs the fast path inside scroll_lanes
    sc.lane = lambda *a: None
    sc.text = lambda *a: None
    sc.clock = lambda *a: None
    apply({})

    def timed(on, n=3000):
        mod.C_LANEARR = on
        t0 = time.perf_counter()
        for _ in range(n):
            app.scroll_lanes()
        return (time.perf_counter() - t0) * 1e6 / n

    offs, ons = [], []
    for r in range(9):
        (ons if r % 2 else offs).append(timed(r % 2 == 1))
    print(f"scroll_lanes us/call (titles/clocks stubbed)  off median {statistics.median(offs):.2f}  on median {statistics.median(ons):.2f}")
    print("offs", [round(x, 2) for x in offs], "ons", [round(x, 2) for x in ons])
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
