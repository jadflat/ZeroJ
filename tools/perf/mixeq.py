#!/usr/bin/env python3
"""Equivalence and PC timing for the mix screen's LED meters (old code vs this branch's).

  python tools/perf/mixeq.py --stage              # build ./stage (see drawbench.py)
  python tools/perf/mixeq.py --n 240              # equivalence over 240 random states + timings

Each variant runs in its own process (its own Skin caches, a warm CPU for neither):
every state is drawn on the Twin CDJ Wide screen and the frame, the basearr, the overlays and the
panel-only strips are hashed, so "0 mismatches" means byte-identical frames and overlays.
The timing part calls the real meter code path (App.meter_draw, i = 0 channel strip, i = 2 master
strip) with pseudo-random lit / peak states and reports the median call time.
"""
import argparse
import hashlib
import json
import os
import statistics
import subprocess
import sys
import time as _t

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import drawbench as B


def states(rng, app, mod, i):
    """a random one of the states the mix screen can be in"""
    import numpy as np
    app.range_i = int(rng.integers(0, len(mod.RANGES)))
    app.auto = None
    if rng.random() < 0.2:
        app.auto = {"b0": None if rng.random() < 0.5 else float(rng.random() * 10),
                    "x0": float(rng.random())}
    app.eng.xf = float(rng.random())
    mod.MIX.mvol = float(rng.random())
    mod.MIX.cue_mst = bool(rng.integers(0, 2))
    mod.MIX.mlevel_l = float(rng.random())
    mod.MIX.mlevel_r = float(rng.random())
    app.act = None if rng.random() < 0.6 else [int(rng.integers(0, 2)),
                                               ("eq", "filt", "vol", "gain", "tempo", "mvol", "pvol")[int(rng.integers(0, 7))],
                                               None if rng.random() < 0.5 else int(rng.integers(0, 3)),
                                               mod.time.monotonic()]
    for d in app.decks:
        d.pos = float(rng.integers(0, d.n))
        d.cue = float(rng.integers(0, d.n))
        d.level = float(rng.random())
        d.vol = float(rng.random())
        d.tempo = float(rng.uniform(-8.0, 8.0))
        d.filt = float(rng.uniform(-1.0, 1.0))
        d.eq[0], d.eq[1], d.eq[2] = (float(rng.random()) for _ in range(3))
        d.kill[0], d.kill[1], d.kill[2] = (int(rng.integers(0, 5) == 0) for _ in range(3))
        d.playing = bool(rng.integers(0, 2))
        d.preview = bool(rng.integers(0, 6) == 0)
        d.nudge = 0.0
        d.pfl = bool(rng.integers(0, 2))
        d.status = ("COPYING" if rng.random() < 0.08 else "")
        d.progress = float(rng.random())
        d.hot = [None if rng.random() < 0.5 else float(rng.integers(0, d.n)) for _ in range(4)]
        d.loop = None if rng.random() < 0.5 else (float(rng.integers(0, d.n - 44100)),
                                                  float(rng.integers(0, d.n)))
        if d.loop and d.loop[1] <= d.loop[0]:
            d.loop = None
        d.loop_beats = int(rng.choice([1, 2, 4, 8, 16]))


def sig(mod, fr, dr):
    """id-free signature: the frame, the basearr, every overlay's box / place / full-res pixels and
    the panel-only strips (drawbench's own _sig hashes some keys that carry id(), fine within one
    process, not across two)"""
    out = [hashlib.sha256(memoryview(fr).tobytes()).hexdigest()]
    out.append(None if dr.basearr is None else hashlib.sha256(memoryview(dr.basearr).tobytes()).hexdigest())
    h = hashlib.sha256()
    for o in dr.ov:
        h.update(repr((o[0], o[2], o[3], o[5], o[6])).encode())
        h.update(memoryview(o[4]).tobytes())
    out.append(h.hexdigest())
    h = hashlib.sha256()
    for p in dr.panel_only:
        h.update(repr(tuple(p[0])).encode())
        h.update(memoryview(p[2]).tobytes())
    out.append(h.hexdigest())
    return out


def run(name, n, out, tag, timing):
    B.HI[0] = not os.environ.get("BENCH_PANEL")
    sys.path.insert(0, os.path.join(B.STAGE, "app"))
    mod, app = B._setup(name)
    import numpy as np
    rng = np.random.default_rng(0xC0FFEE)
    ft = B.Frozen(mod.time)
    mod.time = ft
    sigs = []
    for i in range(n):
        ft.t = 1000.0 + rng.random() * 20.0          # a random blink / marquee phase
        states(rng, app, mod, i)
        B._phases(app, i)
        fr = app.draw_mix()
        sigs.append(sig(mod, fr, mod.FastDraw.cur))
        app.screen.show(fr)
    res = {"name": name, "n": n, "sigs": sigs}
    if timing:
        # every (lit, peak) state of both strips, pixels hashed: an exhaustive check of the LED bar
        fr = app.bg_wide.copy()
        hs = {}
        for i in (0, 2):
            segs = app.DMN if i < 2 else app.MMN
            x0, y0, x1, y1 = app.meter_rect(i)
            h = hashlib.sha256()
            for k1 in range(segs + 1):
                for k2 in range(k1, segs + 1):
                    fr[y0:y1, x0:x1] = 0
                    app.meter_draw(fr, i, k1 * 3, k2 * 3)
                    h.update(memoryview(fr[y0:y1, x0:x1]).tobytes())
            hs["strip%d" % i] = h.hexdigest()
        res["strips"] = hs
        # the real meter path, old code (three slice writes) or new (led_bar), random states
        import numpy as np
        fr = app.bg_wide.copy()
        rng = np.random.default_rng(7)
        med = {}
        for i in (0, 2):
            segs = app.DMN if i < 2 else app.MMN
            cases = []
            for _ in range(256):
                k1 = int(rng.integers(0, segs + 1))
                k2 = int(rng.integers(k1, segs + 1))
                cases.append((k1 * 3, k2 * 3))
            ts = [[] for _ in cases]
            for rnd in range(9):
                for j, (nn, pk) in enumerate(cases):
                    t0 = _t.perf_counter_ns()
                    app.meter_draw(fr, i, nn, pk)
                    ts[j].append(_t.perf_counter_ns() - t0)
            best = [min(x) for x in ts]          # per state: the least disturbed run of that call
            med["meter%d" % i] = round(statistics.median(best) / 1000.0, 3)
        # the whole frame: 300 draws of a steady playing screen, median and mean CPU a frame
        states(rng, app, mod, 0)
        for d in app.decks:
            d.playing, d.status, d.level = True, "", 0.62
        ft.t = 1000.0
        B._phases(app, 0)
        fts = []
        c0 = _t.process_time()
        for k in range(300):
            ft.t = 1000.0 + k / B.FPS
            for d in app.decks:
                d.pos = float(mod.SR * 8 + k * mod.SR / B.FPS)
            app.hisp = []
            t0 = _t.perf_counter_ns()
            app.draw_mix()
            fts.append(_t.perf_counter_ns() - t0)
        med["cpu"] = round((_t.process_time() - c0) * 1e6 / 300.0, 3)
        med["frame"] = round(min(fts) / 1000.0, 3)     # the least disturbed draw
        # twin_controls without the jog (the faders, LEDs, CUE / PLAY discs): 2 decks a frame
        r2 = np.random.default_rng(11)
        jog = app.jog
        app.jog = lambda *a, **k: None
        ts = []
        for rnd in range(9):
            for k in range(30):
                ft.t = 1000.0 + r2.random() * 20.0
                states(r2, app, mod, k)
                t0 = _t.perf_counter_ns()
                for d in app.decks:
                    app.twin_controls(fr, d, True)
                ts.append(_t.perf_counter_ns() - t0)
        app.jog = jog
        app.jog = jog
        med["ctl2"] = round(min(ts) / 1000.0, 3)
        states(r2, app, mod, 0)
        for d in app.decks:
            d.playing = True
            d.status = ""
        ts = []
        for rnd in range(9):
            for k in range(30):
                ft.t = 1000.0 + r2.random() * 20.0
                for d in app.decks:
                    d.level = float(r2.random())
                app.hisp = []
                t0 = _t.perf_counter_ns()
                for d in app.decks:
                    app.twin_controls(fr, d, True)
                ts.append(_t.perf_counter_ns() - t0)
        med["ctl2s"] = round(min(ts) / 1000.0, 3)
        app.jog = jog
        res["median_us"] = med
    with open(out, "w", newline="") as f:
        json.dump(res, f)
    print(name, tag, json.dumps(res.get("median_us", {})))


def spawn(name, n, out, tag, timing):
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    args = [sys.executable, "-B", os.path.abspath(__file__), "--run", name, "--n", str(n),
            "--out", out, "--tag", tag]
    if timing:
        args.append("--timing")
    subprocess.run(args, check=True, env=env, stdout=subprocess.DEVNULL)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run")
    ap.add_argument("--n", type=int, default=240)
    ap.add_argument("--out", default=os.path.join(B.STAGE, "bench", "mixeq.json"))
    ap.add_argument("--tag", default="0")
    ap.add_argument("--timing", action="store_true")
    ap.add_argument("--rounds", type=int, default=3)
    a = ap.parse_args()
    if a.run:
        run(a.run, a.n, a.out, a.tag, a.timing)
        return
    res = {}
    order = ("czdj_head", "czdj")
    runs = {n: [] for n in order}
    for rnd in range(a.rounds):                  # alternating order: a slow spell hits both variants
        for name in (order if rnd % 2 == 0 else order[::-1]):
            p = os.path.join(B.STAGE, "bench", "%s_%s%d.json" % (name, a.tag, rnd))
            spawn(name, a.n, p, "%s%d" % (a.tag, rnd), timing=True)
            with open(p) as f:
                runs[name].append(json.load(f))
    for name in order:
        v = runs[name]
        res[name] = {"sigs": v[0]["sigs"], "strips": v[-1].get("strips", {}),
                     "median_us": {k: min(r["median_us"][k] for r in v)
                                   for k in v[0]["median_us"]}}
    bad = sum(1 for x, y in zip(res["czdj_head"]["sigs"], res["czdj"]["sigs"]) if x != y)
    print("equivalence: %d states, %d mismatches" % (a.n, bad))
    if "strips" in res["czdj"]:
        hs, hn = res["czdj_head"]["strips"], res["czdj"]["strips"]
        print("LED strips, every (lit, peak) state: %s" %
              ", ".join("%s %s" % (k, "same" if hs[k] == hn[k] else "DIFFERS") for k in sorted(hs)))
    for i, (x, y) in enumerate(zip(res["czdj_head"]["sigs"], res["czdj"]["sigs"])):
        if x != y:
            print("first mismatch at state", i, [k for k, p, q in
                  zip(("frame", "basearr", "overlays", "panel_only"), x, y) if p != q])
            break
    print("median us (head -> new):")
    for k in res["czdj_head"]["median_us"]:
        h, nw = res["czdj_head"]["median_us"][k], res["czdj"]["median_us"][k]
        print("  %-7s %9.3f -> %9.3f  %+6.1f%%" % (k, h, nw, (nw - h) / h * 100.0))


main()
