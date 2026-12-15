#!/usr/bin/env python3
"""PC equivalence and timing for FbScreen.show, the built-in 320x170 panel's conversion (no behaviour change).

0.8.66: show no longer packs the frame into the panel on the drawing thread: it hands the frame to the
panel-flush thread, which packs it with the same hd_565 call the drawing thread made and flushes after it.
The panel's pixels after a frame must be exactly the ones it had before.

  python tools/perf/drawbench.py --stage        # first: ./stage with the working tree and the PC DLLs
  python tools/perf/panelshow.py --eq           # head vs working tree: the panel's bytes after every frame
  python tools/perf/panelshow.py --time         # show's ms a frame (what the drawing thread pays)

--eq drives both variants over the bench's real mix-screen frames and then over random frames, with the
boxes the C panels threads own, the still page, CZDJ_PDIFF, CZDJ_FSYNC_BG=0 and the once-a-second full frame
all in the run. The panel-flush thread is the real one; the test waits for its write the way the app does
not, so the two variants are compared after the same frame.
"""
import argparse
import os
import sys
import time
import types

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
STAGE = os.path.join(ROOT, "stage")
sys.path.insert(0, os.path.join(HERE))
sys.path.insert(0, os.path.join(STAGE, "app"))

W, H = 320, 170
NAMES = ("czdj_head", "czdj")           # the panel before this change, and after it


def panel(mod, stride=W * 2):
    """an FbScreen on a plain buffer and a real file: the same object __init__ makes, without /dev/fb"""
    fs = mod.FbScreen.__new__(mod.FbScreen)
    f = open(os.path.join(STAGE, "bench", "panel-%d.tmp" % id(fs)), "w+b")
    f.truncate(stride * H)
    fs.s = types.SimpleNamespace(mm=bytearray(stride * H), stride=stride, f=f)
    fs.L = mod.hd_lib()
    if fs.L is None:
        raise SystemExit("no czhdmi library in " + os.path.join(STAGE, "app", "bin"))
    fs.view = np.frombuffer(fs.s.mm, dtype=np.uint16)
    fs.vptr = mod._ptr(fs.view)
    fs.cut, fs.owned, fs.full_t = None, (), 0.0
    fs.still, fs.shadow, fs.last = False, None, None
    fs.fs_ev, fs.fs_stop, fs.fs_t = None, False, None      # flush() starts the real thread

    def drain(t=5.0):
        """wait until the panel-flush thread's write has landed (the app does not wait: the test does)"""
        end, last = time.monotonic() + t, None
        while time.monotonic() < end:
            cur = bytes(fs.s.mm)
            if getattr(fs, "job", None) is None and cur == last:
                return
            last = cur
            time.sleep(0.002)
        raise SystemExit("the panel write never settled")
    fs.drain = drain
    return fs


def frames(n):
    """the bench's own mix-screen frames: two decks playing, loops, cues, dialogs, the menu, the help page"""
    import drawbench as DB
    v = []
    mod, app = DB._setup("czdj_head")
    real, ft = mod.time, DB.Frozen(mod.time)
    mod.time = ft
    try:
        for i in range(n):
            ft.t = 1000.0 + i / DB.FPS
            DB._phases(app, i)
            fr = app.draw_mix()
            app.scroll_lanes()
            app.scroll_jogs()
            app.panel_titles()
            v.append(np.array(fr, copy=True))
    finally:
        mod.time = real
    return v


LANES = ((0, 20, 160, 60), (160, 20, 320, 60), (8, 96, 40, 128), (280, 96, 312, 128))


def eq(rounds=2, nrand=300):
    """the head's panel bytes against the working tree's, frame by frame"""
    import drawbench as DB
    mods = {n: DB._setup(n)[0] for n in NAMES}
    for m in mods.values():
        m.time = DB.Frozen(m.time)
    fl = {n: panel(mods[n]) for n in NAMES}
    fr = frames(240)
    rng = np.random.default_rng(20260866)
    bad = tot = 0

    def step(fr_, rects, now, own=None, still=None, pdiff=None, bg=None, wait=True):
        nonlocal bad, tot
        out = {}
        for n in NAMES:
            m, fs = mods[n], fl[n]
            if own is not None:
                fs.owned = own
            if still is not None:
                fs.still = still
            if pdiff is not None:
                m.PDIFF = pdiff
            if bg is not None:
                m.FSYNC_BG = bg
            m.time.t = now
            fs.show(fr_, rects)
            if wait:
                fs.drain()                               # the app never waits: the test compares the frame
            out[n] = bytes(fs.s.mm)
        tot += 1
        if out[NAMES[0]] != out[NAMES[1]]:
            bad += 1
            if bad <= 3:
                a, b = np.frombuffer(out[NAMES[0]], np.uint16), np.frombuffer(out[NAMES[1]], np.uint16)
                d = np.flatnonzero(a != b)
                print("mismatch at frame %d: %d px, first %d (line %d)" % (tot, len(d), d[0], d[0] // W))

    # 1. the bench's frames as the app shows them: nothing dirty, no owned boxes, the clock running
    for k in range(rounds):
        for i, f in enumerate(fr):
            step(f, None, 2000.0 + k * 4.0 + i / 60.0)
    # 2. the same with the boxes the C scroller owns, changing every 7 frames (and back to none)
    for k in range(rounds):
        for i, f in enumerate(fr):
            own = () if (i // 7) % 3 == 0 else LANES[:(i // 7) % 3]
            step(f, None, 3000.0 + k * 4.0 + i / 60.0, own=own)
    # 3. a still page (the panel diffs it itself), then CZDJ_PDIFF's path, then the mix screen again
    for k in range(rounds):
        for i, f in enumerate(fr):
            step(f, None, 4000.0 + k * 4.0 + i / 60.0, still=(i % 60) < 20,
                 pdiff=1 if 20 <= (i % 60) < 40 else 0, own=() if i % 60 < 20 else LANES[:2])
    for n in NAMES:
        mods[n].PDIFF = 0
        fl[n].still = False
    # 4. CZDJ_FSYNC_BG=0: the frame goes out on the drawing thread, as it always did
    for k in range(rounds):
        for i, f in enumerate(fr):
            step(f, None, 4500.0 + k * 4.0 + i / 60.0, bg=(i // 30) % 2 == 0, own=LANES[:2])
    for n in NAMES:
        mods[n].FSYNC_BG = True
    # 5. random frames, random owned boxes, random box lists, random strides and time jumps
    prev = fr[-1]
    for k in range(nrand):
        stride = W * 2 if k % 5 else W * 2 + 64
        for n in NAMES:
            if fl[n].s.stride != stride:
                fl[n].s.f.close()
                fl[n] = panel(mods[n], stride)
        if k % 3:                                    # mostly the frame before with a few px changed
            f = np.array(prev, copy=True)
            for _ in range(int(rng.integers(1, 400))):
                f[int(rng.integers(0, H)), int(rng.integers(0, W))] = rng.integers(0, 256, 3)
        else:
            f = rng.integers(0, 256, (H, W, 3), dtype=np.uint8)
        own = () if k % 4 == 0 else tuple(tuple(int(v) for v in b)
                                          for b in rng.integers(0, W, (int(rng.integers(1, 4)), 4)))
        rects = None
        if k % 6 == 0:
            rects = [(int(rng.integers(0, W // 2)), int(rng.integers(0, H // 2)),
                      int(rng.integers(W // 2, W)), int(rng.integers(H // 2, H)))]
        elif k % 11 == 0:
            rects = []
        step(f, rects, 5000.0 + k * (1.0 / 60.0 if k % 7 else 1.5), own=own)
        prev = f
    # 6. two frames handed over without a wait: the newer one is what the panel shows (the flush coalesces)
    for k in range(rounds * 20):
        a, b = fr[(k * 7) % len(fr)], fr[(k * 7 + 5) % len(fr)]
        for n in NAMES:
            mods[n].time.t = 7000.0 + k
            fl[n].show(a)
            fl[n].show(b)
            fl[n].drain()
        if bytes(fl[NAMES[0]].s.mm) != bytes(fl[NAMES[1]].s.mm):
            bad += 1
        tot += 1
    print("frames %d  mismatches %d" % (tot, bad))
    for fs in fl.values():
        try:
            fs.s.f.close()
        except OSError:
            pass
    return bad


def cells_changed(fr):
    """how many 8x8 cells the frames change from one to the next"""
    v = []
    for a, b in zip(fr, fr[1:]):
        d = (a != b).any(axis=2)
        v.append(d[:168].reshape(21, 8, 40, 8).any(axis=(1, 3)).sum())
    return v


def time_it(rounds=7, n=None):
    """show's ms a frame for the two variants, alternating blocks in this process (as drawbench --ab);
    each block is 200 frames timed as one: a per-call clock is noisier than the whole step"""
    import drawbench as DB
    mods = {n: DB._setup(n)[0] for n in NAMES}
    for m in mods.values():
        m.time = DB.Frozen(m.time)
    fl = {n: panel(mods[n]) for n in NAMES}
    fr = frames(n or 200)
    res = {n: [] for n in NAMES}
    for rnd in range(rounds):
        order = NAMES if rnd % 2 == 0 else NAMES[::-1]
        for n in order:
            m, fs = mods[n], fl[n]
            t0 = time.perf_counter()
            for i, f in enumerate(fr):
                fs.owned = LANES[:2] if i % 60 < 50 else ()
                m.time.t = 6000.0 + rnd * 4.0 + i / 60.0
                fs.show(f)
            res[n].append((time.perf_counter() - t0) * 1000.0 / len(fr))
    out = {n: sorted(v) for n, v in res.items()}
    old, new = out[NAMES[0]][rounds // 2], out[NAMES[1]][rounds // 2]
    print("  head %7.4f ms   new %7.4f ms   %+.1f%%   (min: %.4f / %.4f)" % (
        old, new, (new - old) / old * 100.0, out[NAMES[0]][0], out[NAMES[1]][0]))
    for fs in fl.values():
        try:
            fs.s.f.close()
        except OSError:
            pass
    return old, new


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--eq", action="store_true")
    ap.add_argument("--time", action="store_true")
    ap.add_argument("--rounds", type=int, default=7)
    a = ap.parse_args()
    if not (a.eq or a.time):
        a.eq = a.time = True
    os.makedirs(os.path.join(STAGE, "bench"), exist_ok=True)
    if a.time:
        v = cells_changed(frames(200))
        print("the frames change mean %.1f of 840 8x8 cells a frame (p5 %d, p95 %d)" % (
            np.mean(v), np.percentile(v, 5), np.percentile(v, 95)))
        print("FbScreen.show, what the drawing thread pays a frame (ms):")
        time_it(a.rounds)
    if a.eq:
        print("equivalence, the panel's bytes after every frame:")
        if eq() != 0:
            raise SystemExit("MISMATCH")


if __name__ == "__main__":
    main()
