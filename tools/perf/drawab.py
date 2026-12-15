#!/usr/bin/env python3
"""A/B of the mix screen's draw pass: HEAD (czdj_head) against the working tree (czdj).

  python tools/perf/drawab.py                 # paired timing: 1 ms/frame before, after, ratio
  python tools/perf/drawab.py --equiv 400     # + 400 frames of random deck states, frame by frame
  python tools/perf/drawab.py --panel         # the same for the 320x170 panel path

Both variants run in one process, on the native czmix/czhdmi libraries (ctypes) over numpy
frames, on the same deterministic state for the same frame index. The timing runs short batches
alternately (head first, then new, and the other way round next round) and reports the median of
the per-round ratios, which cancels the machine's drift. The equivalence check hashes what a frame
leaves behind (frame, basearr, overlays, panel_only) exactly as drawbench does, so "0 mismatches"
means every pixel and every overlay of every frame is the same.
"""
import argparse
import hashlib
import os
import random

import numpy as np
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import drawbench as db                                                    # noqa: E402


def sig(mod, fr):
    """what a frame leaves behind, by content (the two modules' ids differ in one process)"""
    dr = mod.FastDraw.cur
    out = [hashlib.sha256(memoryview(fr).tobytes()).hexdigest()]
    if dr is not None and dr.fr is fr:
        out.append(None if dr.basearr is None else hashlib.sha256(memoryview(dr.basearr).tobytes()).hexdigest())
        h = hashlib.sha256()
        for o in dr.ov:
            h.update(repr((o[0], o[2], o[3], o[5], o[6], o[7][0])).encode())
            h.update(memoryview(np.ascontiguousarray(o[4])).tobytes())
            mk = o[7][2]
            h.update(mk.tobytes() if hasattr(mk, "tobytes") else repr(mk).encode())
        out.append(h.hexdigest())
        h = hashlib.sha256()
        for p in dr.panel_only:
            h.update(repr(tuple(p[0])).encode())
            h.update(memoryview(p[2]).tobytes())
        out.append(h.hexdigest())
    else:
        out += [None, None, None]
    return out


def _rnd_state(app, i, seed=7):
    """one frame's decks from a seeded RNG: the same for both variants at the same i"""
    r = random.Random(seed * 1000003 + i)
    for d in app.decks:
        d.playing = r.random() < 0.8
        d.preview = r.random() < 0.05
        d.pos = float(r.randrange(0, 100000)) * 1000.0
        d.cue = float(r.randrange(0, 100000)) * 1000.0
        d.tempo = r.choice((0.0, 3.5, -6.25, 8.0, -0.5))
        d.vol = r.random()
        d.level = r.random()
        d.eq = (r.random() * 2 - 1, r.random() * 2 - 1, r.random() * 2 - 1)
        d.kill = (r.random() < 0.2, r.random() < 0.2, r.random() < 0.2)
        d.filt = r.choice((0.0, 0.5, -0.5, 1.0))
        if r.random() < 0.5:
            a = float(r.randrange(0, 90000)) * 1000.0
            d.loop = (a, a + r.choice((11025.0, 44100.0, 22050.0)))
        else:
            d.loop = None
        d.loop_beats = r.choice((4, 8, 1, 0.5))
        d.hot = [None if r.random() < 0.5 else float(r.randrange(0, 90000)) * 1000.0 for _ in range(4)]
        d.status = r.choice(("", "", "", "COPYING", "ANALYSING"))
        d.progress = r.random()
        d.sync = r.random() < 0.3
        d.nudge = r.choice((0.0, 0.0, -0.02, 0.02))
        d.title = r.choice(("Bench Track A", "A Very Long Bench Track Title That Overflows The Wide Header Line",
                            "", "SHORT"))
        d.artist = r.choice(("OpenCode worker", "", "A Rather Long Artist Name Too"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel", action="store_true")
    ap.add_argument("--rounds", type=int, default=24)
    ap.add_argument("--frames", type=int, default=16)
    ap.add_argument("--equiv", type=int, default=0)
    ap.add_argument("--modes", type=int, default=0, help="frames per screen mode (mix, menu, help, synth)")
    a = ap.parse_args()
    db.HI[0] = not a.panel
    sys.path.insert(0, os.path.join(db.STAGE, "app"))
    mods = {n: db._setup(n) for n in ("czdj_head", "czdj")}
    clk = {}
    for n, (mod, app) in mods.items():
        clk[n] = db.Frozen(mod.time)
        mod.time = clk[n]
    res = {n: 0.0 for n in mods}
    cnt = {n: 0 for n in mods}
    cum, pair = [], []
    for r in range(a.rounds):
        order = ("czdj_head", "czdj") if r % 2 == 0 else ("czdj", "czdj_head")
        one = {}
        for n in order:
            mod, app = mods[n]
            t0 = time.perf_counter()
            for k in range(a.frames):
                i = r * a.frames + k
                clk[n].t = 1000.0 + i / db.FPS
                db._phases(app, i)
                app.draw_mix()
            one[n] = time.perf_counter() - t0
            res[n] += one[n]
            cnt[n] += a.frames
        cum.append((res["czdj"] / cnt["czdj"]) / (res["czdj_head"] / cnt["czdj_head"]))
        pair.append(one["czdj"] / one["czdj_head"])
    ms = {n: res[n] * 1000.0 / cnt[n] for n in res}
    pair.sort()
    med = pair[len(pair) // 2]
    print("draw: head %.4f ms/frame  new %.4f ms/frame  ratio %.3f  (%+.1f%%)  median of the"
          " paired rounds %.3f (%.1f%%)" % (ms["czdj_head"], ms["czdj"], ms["czdj"] / ms["czdj_head"],
                                           (ms["czdj"] / ms["czdj_head"] - 1.0) * 100.0, med,
                                           (med - 1.0) * 100.0))
    bad = 0
    if a.equiv:
        for i in range(a.equiv):
            out = {}
            for n in ("czdj_head", "czdj"):
                mod, app = mods[n]
                clk[n].t = 1000.0 + i / db.FPS
                db._phases(app, i)
                if i % 4 == 0:
                    _rnd_state(app, i)             # a new random state, then 4 frames of it
                out[n] = sig(mod, app.draw_mix())
            if out["czdj_head"] != out["czdj"]:
                bad += 1
                if bad == 1:
                    print("first mismatch at frame", i,
                          [k for k, p, q in zip(("frame", "basearr", "overlays", "panel_only"),
                                                out["czdj_head"], out["czdj"]) if p != q])
    print("equivalence: %d frames, %d mismatches" % (a.equiv, bad))
    if a.modes:
        for mode in ("mix", "menu", "help", "synth"):
            mb = 0
            for n, (mod, app) in mods.items():
                app.mode = mode
            for i in range(a.modes):
                out = {}
                for n in ("czdj_head", "czdj"):
                    mod, app = mods[n]
                    clk[n].t = 1000.0 + i / db.FPS
                    db._phases(app, i)
                    _rnd_state(app, i)
                    out[n] = sig(mod, app.draw_mix())
                if out["czdj_head"] != out["czdj"]:
                    mb += 1
            print("mode %-6s %d frames, %d mismatches" % (mode, a.modes, mb))
        for n, (mod, app) in mods.items():
            app.mode = "mix"


if __name__ == "__main__":
    main()
