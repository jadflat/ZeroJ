"""Frame-by-frame equivalence for the merged draw thread (0.8.64): hd_merge_draw against the calls the two
threads made, at the same times.

    python tools/perf/merge_eq.py [orig-ref]

Builds the working tree (new) and the ref (orig, default HEAD) with scroll_build, then, for every tick
t = 100 + f/60, hands both libraries the same lane, the same HDMI title strip, the same panel title and the
same jog wheels, and draws:

    orig: hd_scroll_draw2, hd_text_draw, hd_jog_draw, hd_panel_draw     (hd_scroll_run2's box then the jog
                                                                          thread's, the order the merge uses)
    new:  hd_merge_draw                                                  (one pass of hd_merge_run2)

and compares the HDMI frame and the panel frame byte for byte. A last run draws the jogs *before* the wave
to show the test notices an order (the boxes overlap on purpose): that count must not be zero.
"""
import ctypes as C
import os
import sys

import numpy as np

import scroll_fixture as F
import scroll_build
from jogeq import Deck, lib

HERE = os.path.dirname(os.path.abspath(__file__))
os.makedirs(os.path.join(HERE, "_b"), exist_ok=True)         # jogeq.lib's copies

vp, i32, f64 = C.c_void_p, C.c_int32, C.c_double
STEPS = 240


def bind(L):
    L.hd_version.restype = C.c_int
    L.hd_scroll_set.argtypes = [i32, i32, vp, vp, vp, vp, vp, vp]
    L.hd_scroll_draw2.argtypes = [f64, i32, vp, i32, i32, i32, i32, i32, vp, i32, i32, i32]
    L.hd_scroll_draw2.restype = i32
    L.hd_text_set.argtypes = [i32, vp, vp, vp]
    L.hd_text_draw.argtypes = [f64, vp, i32, i32, i32, i32, i32]
    L.hd_text_draw.restype = i32
    L.hd_jog_set.argtypes = [i32, vp, vp, vp, vp]
    L.hd_ptext_set.argtypes = [i32, vp, vp, vp]
    L.hd_panel_draw.argtypes = [f64, vp, i32, i32, i32]
    L.hd_panel_draw.restype = i32
    L.hd_scroll_run2.argtypes = [i32, f64, i32, vp, i32, i32, i32, i32, i32, vp, i32, i32, i32, vp]
    L.hd_jog_run2.argtypes = [i32, f64, vp, i32, i32, i32, i32, i32, vp, i32, i32, i32, vp]
    L.hd_scroll_run2.restype = L.hd_jog_run2.restype = None
    for name in ("hd_scroll_start", "hd_scroll_stop", "hd_jog_start", "hd_jog_stop"):
        getattr(L, name).restype = None
    if L.hd_version() >= 15:
        L.hd_merge_draw.argtypes = [f64, i32, vp, i32, i32, i32, i32, i32, vp, i32, i32, i32, vp]
        L.hd_merge_draw.restype = i32
        L.hd_merge_run2.argtypes = [i32, f64, i32, vp, i32, i32, i32, i32, i32, vp, i32, i32, i32, vp]
        L.hd_merge_run2.restype = None
    return L


class State:
    """what czdj.py hands the draw thread over one UI frame: a playing lane, a title strip (HDMI and panel)
    and two jog wheels. Built once and re-handed every tick, as the app does."""

    def __init__(self, seed=7):
        r = np.random.RandomState(seed)
        self.refs = F.lane_arrays(seed)
        self.v = F.lane_box(0)
        self.strip = np.ascontiguousarray(r.randint(0, 65536, (16, 520)).astype(np.uint16))
        self.pstrip = [np.ascontiguousarray(r.randint(0, 65536, (7, 200)).astype(np.uint16)) for _ in range(2)]
        self.D = [Deck(seed + 1, 276, 6.0, 66), Deck(seed + 2, 276, 6.0, 66)]

    def hand(self, L, f, now):
        arr, bg, cols, cue = self.refs
        L.hd_scroll_set(0, F.SCALE, F.i32(self.v), F.f64(F.lane_data(10.0 + f / 60.0, 1.0, 0.0, 20.0, 24.0)),
                        arr.ctypes.data, bg.ctypes.data, cols.ctypes.data, cue.ctypes.data)
        L.hd_text_set(0, F.i32((100, 200, 300, 16, 520)), F.f64((0.0, 2.0, 60.0)), self.strip.ctypes.data)
        for k in (0, 2):
            L.hd_ptext_set(k, F.i32((10, 150, 120, 7, 200)), F.f64((0.0, 1.0, 40.0)),
                           self.pstrip[k // 2].ctypes.data)
        for k in (0, 1):
            d = self.D[k]
            playing = 1 if (f // 97 + k) % 3 else 0
            v = (C.c_int32 * 9)(20 + 300 * k, 30, d.n, d.nb, d.ng, d.hubw, d.ho, 1, playing)
            dd = (C.c_double * 12)(4.0 + f * (0.013 + 0.0007 * k), 0.8 - 0.3 * k if playing else 0.0, now,
                                   1.0, 9.0, 0.3, 2.2, 5.0 + k, 7.0 + 40 * k, 0.0, now - 0.1, d.s)
            L.hd_jog_set(k, v, dd, d.p, d.cols)


def old_tick(L, fb, pfb, now, jog_first=False):
    a, b = fb.ctypes.data, pfb.ctypes.data
    hs, ps = fb.strides[0] // 2, pfb.strides[0] // 2
    j = lambda: L.hd_jog_draw(now, a, hs, 0, 0, F.CW, F.CHH)
    s = lambda: L.hd_scroll_draw2(now, F.SCALE, a, hs, 0, 0, F.CW, F.CHH, b, ps, F.W, F.H) + \
        L.hd_text_draw(now, a, hs, 0, 0, F.CW, F.CHH)
    n = (j() + s()) if jog_first else (s() + j())
    return n + L.hd_panel_draw(now, b, ps, F.W, F.H)


def new_tick(L, fb, pfb, now, stats):
    return L.hd_merge_draw(now, F.SCALE, fb.ctypes.data, fb.strides[0] // 2, 0, 0, F.CW, F.CHH,
                           pfb.ctypes.data, pfb.strides[0] // 2, F.W, F.H, stats)


def run(orig, new, steps=STEPS, jog_first=False):
    """frames where the two differ, in the HDMI frame and in the panel frame, and boxes drawn"""
    A, B = bind(lib(orig)), bind(lib(new))
    S = State()
    fa, pa = F.fb_pair()
    fb, pb = F.fb_pair()
    stats = (C.c_uint32 * 8)()
    bad = badp = drew = 0
    for f in range(steps):
        now = 100.0 + f / 60.0
        S.hand(A, f, now)
        S.hand(B, f, now)
        drew += old_tick(A, fa, pa, now, jog_first)
        drew += new_tick(B, fb, pb, now, stats)
        if not np.array_equal(fa, fb):
            bad += 1
            if bad < 4:
                w = np.argwhere(fa != fb)
                print("  hdmi frame %d differs at %s (%d px)" % (f, w[:3].tolist(), len(w)))
        if not np.array_equal(pa, pb):
            badp += 1
    return bad, badp, drew


def main():
    ref = sys.argv[1] if len(sys.argv) > 1 else "HEAD"
    orig, new = scroll_build.build(ref)
    ver = (C.CDLL(orig).hd_version(), C.CDLL(new).hd_version())
    print("hd_version orig %d new %d" % ver)
    bad, badp, drew = run(orig, new)
    print("same t sequence: hdmi mismatched %d / %d, panel %d / %d (boxes drawn %d)"
          % (bad, STEPS, badp, STEPS, drew))
    bad2, badp2, _ = run(orig, new, 60, jog_first=True)
    print("jogs before the wave (an order): hdmi %d / 60, panel %d / 60" % (bad2, badp2))
    ok = bad == 0 and badp == 0 and ver[1] >= 15 and (bad2 or badp2)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
