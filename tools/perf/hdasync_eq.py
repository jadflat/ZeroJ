#!/usr/bin/env python3
"""PC equivalence and timing for CZDJ_HDASYNC: show() hands the HDMI worker a frame without waiting for the
one before it (NativeOut._offer; the default, 0, waits as it always did).

  python tools/perf/drawbench.py --stage        # first: ./stage with the working tree and the PC DLLs
  python tools/perf/hdasync_eq.py               # equivalence: 50 runs over a 300-frame script
  python tools/perf/hdasync_eq.py --bench       # what the drawing thread pays a frame in render()

A run plays the same 300-frame script to two NativeOuts on a 1920x1040 RGB565 buffer with black bars
(stride 1928, the frame at (4, 2)): dirty frames with one to six overlapping boxes whose canvas changes in
place (and again right after render() returns, as the next draw would), frames where nothing was redrawn,
full frames, overlays that come and go (alpha, coloured and off-the-frame ones), boxes handed back by a C
lane (out.redraw), jog jobs that fill the buffer an overlay shows, and a reset() at frames 97 and 203.
The reference composes in the calling thread (CZDJ_HDINLINE=1). The other is CZDJ_HDASYNC=1 with the real
worker thread and a random 0-30 ms sleep in every _compose, so frames pile up while it composes; the
switch interval is 1 us. After every reset, every 25 frames (once the worker has had time to catch up)
and the final sync(), the framebuffer, base and prev must be the reference's bytes, and every jog job
must have run, in order. --sync-pass adds the same with HDASYNC off (the worker, a wait before every
frame): the script itself must not depend on which thread composes.
"""
import argparse
import os
import struct
import sys
import time
import types

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
STAGE = os.path.join(ROOT, "stage")
APP = os.path.join(STAGE, "app") if os.path.exists(os.path.join(STAGE, "app", "czdj.py")) else os.path.join(ROOT, "src", "app")
sys.path.insert(0, APP)
os.environ["CZDJ_HIRES"] = "1"                 # SCALE 6, the board's HDMI picture
os.environ["CZDJ_NULL"] = "1"
os.environ.setdefault("CZDJ_SHOT", os.path.join(STAGE, "bench", "shots"))   # headless: no framebuffer probe
os.environ.pop("CZDJ_HDINLINE", None)
os.environ.pop("CZDJ_HDASYNC", None)

FRAMES, RUNS = 300, 50
RESETS, SETTLE, QUIET = (97, 203), 25, 0.05    # a checkpoint waits longer than any compose
STRIDE, OX, OY = 1928, 4, 2                    # the frame is not at (0, 0) and the stride is not its width


class Script:
    """the 300 frames as data: every Script(seed) is the same frames, so each NativeOut plays the same ones"""

    def __init__(self, mod, seed):
        W, H, S = mod.W, mod.H, mod.SCALE
        rng = np.random.RandomState(seed)
        self.cv = rng.randint(0, 256, (H, W, 3)).astype(np.uint8)        # the canvas the dirty draws change
        self.ovs, self.frames = [], []
        for k in range(9):
            if k == 0:                                    # hangs off the frame's corner: clipped
                x0, y0, x1, y1 = W - 30, H - 12, W + 20, H + 16
            else:
                x0, y0 = int(rng.randint(0, W - 60)), int(rng.randint(0, H - 40))
                x1, y1 = min(W, x0 + int(rng.randint(8, 70))), min(H, y0 + int(rng.randint(6, 30)))
            if k % 3 == 2:                                # a one-channel mask in one colour
                ch, rgb = 1, tuple(int(v) for v in rng.randint(0, 256, 3))
                px = rng.randint(0, 256, ((y1 - y0) * S, (x1 - x0) * S)).astype(np.uint8)
            else:                                         # RGBA, any alpha
                ch, rgb = 4, (0, 0, 0)
                px = rng.randint(0, 256, ((y1 - y0) * S, (x1 - x0) * S, 4)).astype(np.uint8)
            self.ovs.append([(x0, y0, x1, y1), k, 0, 0, px, ch, rgb, None,       # the row: ch, w, h, X, Y, rgb
                             struct.pack("<8i", ch, (x1 - x0) * S, (y1 - y0) * S, x0 * S, y0 * S, *rgb), px.ctypes.data])
        x0, y0, n = 40, 100, 36                           # the jog wheel: two buffers a deck, as JogHi
        self.jog = [np.zeros((n * S, n * S, 4), np.uint8) for _ in range(2)]
        self.jog_ov = [(x0, y0, x0 + n, y0 + n), 9, 0, 0, None, 4, (0, 0, 0), None,
                       struct.pack("<8i", 4, n * S, n * S, x0 * S, y0 * S, 0, 0, 0), self.jog[0].ctypes.data]
        self.ovs.append(self.jog_ov)
        active, k = set(), 0
        for f in range(FRAMES):
            fr = {"f": f}
            r = rng.rand()
            if r < 0.12:                                  # a full frame: everything may differ
                c = self.cv.copy()
                for _ in range(int(rng.randint(2, 5))):
                    x0, y0 = int(rng.randint(0, W - 100)), int(rng.randint(0, H - 60))
                    x1, y1 = min(W, x0 + int(rng.randint(20, 200))), min(H, y0 + int(rng.randint(10, 80)))
                    c[y0:y1, x0:x1] = rng.randint(0, 256, (y1 - y0, x1 - x0, 3))
                fr["full"] = c
            else:
                fr["rects"] = []
                if r >= 0.22:                             # one to six boxes, overlapping, one of them twice
                    for _ in range(int(rng.randint(1, 7))):
                        x0, y0 = int(rng.randint(0, W - 8)), int(rng.randint(0, H - 6))
                        fr["rects"].append((x0, y0, min(W, x0 + int(rng.randint(1, 130))), min(H, y0 + int(rng.randint(1, 50)))))
                    fr["rects"].append(fr["rects"][0])
                    fr["paint"] = [rng.randint(0, 256, (y1 - y0, x1 - x0, 3)).astype(np.uint8) for x0, y0, x1, y1 in fr["rects"]]
                    fr["after"] = [rng.randint(0, 256, (y1 - y0, x1 - x0, 3)).astype(np.uint8) for x0, y0, x1, y1 in fr["rects"]]
            if "full" in fr or fr["rects"]:               # overlays come and go
                for o in self.ovs:
                    if rng.rand() < 0.25:
                        active.symmetric_difference_update((o[1],))
                fr["ov"] = [o for o in self.ovs if o[1] in active]
                if rng.rand() < 0.2:                      # a C lane hands its box back
                    x0, y0 = int(rng.randint(0, W - 40)), int(rng.randint(0, H - 20))
                    fr["redraw"] = (x0, y0, x0 + 30, y0 + 14)
            if rng.rand() < 0.35:                         # jog jobs: each fills a buffer; the frame shows the last
                fr["jobs"] = [(k + j + 1) % 2 for j in range(int(rng.randint(1, 4)))]
                k += len(fr["jobs"])
            self.frames.append(fr)


def play(mod, out, sc, sleep):
    """the script through one NativeOut. Returns what must match at every checkpoint (resets, every SETTLE
    frames, the end): the framebuffer, base, prev, and the jog jobs that ran, in order."""
    W, H, S = mod.W, mod.H, mod.SCALE
    fb = np.zeros((H * S + 2 * OY, STRIDE), np.uint16)
    ptr, ran, checks, k = fb.ctypes.data, [], {}, 0
    cv = sc.cv.copy()
    comp = out._compose

    def compose(jobs, fn, args):
        sleep()
        return comp(jobs, fn, args)

    def fill(buf, v, t):
        buf[..., :3] = v
        buf[..., 3] = (v * 7) & 255
        ran.append(t)

    out._compose = compose
    for fr in sc.frames:
        f = fr["f"]
        if f in RESETS:
            out.reset()
        elif "full" in fr:                               # a fresh canvas, as the mix screen's frame is
            cv[:] = fr["full"]
            mod.FastDraw.cur = types.SimpleNamespace(fr=fr["full"], basearr=fr["full"], ov=fr["ov"])
            mod.FastDraw.dirty = None
            out.render(fr["full"], ptr, STRIDE, OX, OY, W * S, H * S)
        else:
            for (x0, y0, x1, y1), p in zip(fr["rects"], fr.get("paint", [])):
                cv[y0:y1, x0:x1] = p
            if "redraw" in fr:
                out.redraw.append(fr["redraw"])
            for b in fr.get("jobs", []):                  # the jobs of this frame, then its compose
                sc.jog_ov[9], sc.jog_ov[1] = sc.jog[b].ctypes.data, ("jog", f, k)   # a new picture, a new key
                mod.JogHi.pending.append((fill, (sc.jog[b], (f * 13 + k) & 255, (f, k)), (sc.jog[b],)))
                k += 1
            mod.FastDraw.cur, mod.FastDraw.dirty = None, mod.DirtyFrame(cv, cv, fr.get("ov", []), fr["rects"])
            out.render(cv, ptr, STRIDE, OX, OY, W * S, H * S)
            mod.JogHi.pending = []
            for (x0, y0, x1, y1), p in zip(fr["rects"], fr.get("after", [])):     # the live canvas moves on
                cv[y0:y1, x0:x1] = p
        if f in RESETS or f % SETTLE == SETTLE - 1 or f == FRAMES - 1:
            time.sleep(QUIET)                             # longer than any compose: a quiet moment
            out.sync()
            checks[f] = (fb.tobytes(), out.base.tobytes(), out.prev.tobytes(), tuple(ran))
    out._compose = comp
    return checks


def run(mod, seed, sync_pass):
    sc = Script(mod, seed)
    res = []
    for inline, async_, doze in ((True, False, False), (False, True, True)) + (((False, False, True),) if sync_pass else ()):
        mod.HDINLINE, mod.HDASYNC = inline, async_
        out, rng = mod.NativeOut(), np.random.RandomState(seed + 1)

        def sleep(rng=rng, doze=doze):
            if doze:
                time.sleep(rng.uniform(0.0, 0.030))

        try:
            res.append(play(mod, out, sc, sleep))
        finally:
            out.stop()
    bad = 0
    for other in res[1:]:
        for f, want in res[0].items():
            got = other[f]
            if want[:3] != got[:3] or want[3] != got[3]:
                bad += 1
                print("seed %d: frame %d differs: fb %s base %s prev %s jobs %s" % (
                    seed, f, want[0] != got[0], want[1] != got[1], want[2] != got[2], want[3] != got[3]))
    return bad, sum(len(v[3]) for v in res[0].values())


def bench(mod, frames, doze):
    """the drawing thread's wall time a frame in render() while the drawing thread never stops: the worker
    is behind from the first frame (doze: every compose sleeps 2 ms) or as quick as this PC makes it"""
    W, H, S = mod.W, mod.H, mod.SCALE
    fb = np.zeros((H * S, W * S), np.uint16)
    sc, res = Script(mod, 5), {}
    mod.HDINLINE = False
    for name, async_ in (("waiting", False), ("HDASYNC", True)):
        mod.HDASYNC, out, comp = async_, mod.NativeOut(), None
        comp = out._compose
        if doze:
            out._compose = lambda jobs, fn, args: (time.sleep(0.002), comp(jobs, fn, args))[1]
        t, cv = [], sc.cv.copy()
        try:
            for i in range(frames):
                fr = sc.frames[i % FRAMES]
                if "full" in fr or not fr["rects"]:
                    continue
                for (x0, y0, x1, y1), p in zip(fr["rects"], fr["paint"]):
                    cv[y0:y1, x0:x1] = p
                mod.FastDraw.cur, mod.FastDraw.dirty = None, mod.DirtyFrame(cv, cv, fr.get("ov", []), fr["rects"])
                t0 = time.perf_counter()
                out.render(cv, fb.ctypes.data, W * S, 0, 0, W * S, H * S)
                t.append(time.perf_counter() - t0)
            out.sync()
        finally:
            out.stop()
        t.sort()
        res[name] = "%.3f / %.3f ms (%d frames)" % (t[len(t) // 2] * 1000.0, t[int(len(t) * 0.95)] * 1000.0, len(t))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench", action="store_true")
    ap.add_argument("--sync-pass", action="store_true")
    ap.add_argument("--runs", type=int, default=RUNS)
    a = ap.parse_args()
    mod = __import__("czdj")
    out = mod.NativeOut()
    ok = mod.hd_lib() is not None and out.present is not None
    out.stop()
    if not ok:
        raise SystemExit("no czhdmi library (hd_frame_r, hd_present) in " + os.path.join(APP, "bin"))
    print("app:", APP)
    if a.bench:
        for doze in (True, False):
            r = bench(mod, 400 if doze else 3000, doze)
            print("worker %s: render() a frame, median / p95:   %s   %s" % (
                "2 ms behind every frame" if doze else "as quick as the PC", r["waiting"], r["HDASYNC"]))
        return
    bad = jobs = 0
    t0 = time.time()
    for seed in range(a.runs):
        sys.setswitchinterval(1e-6)
        b, j = run(mod, seed, a.sync_pass or seed < 2)
        bad, jobs = bad + b, jobs + j
    print("runs %d x %d frames: %d mismatching checkpoints, %d jog jobs in order; %.0f s" % (
        a.runs, FRAMES, bad, jobs, time.time() - t0))


if __name__ == "__main__":
    main()
