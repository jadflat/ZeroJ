"""the waveform lanes as src/app/czdj.py hands them to czhdmi.c, and a thin ctypes wrapper round one DLL.

Real geometry (HdmiScreen on the board): 320x170 frame, SCALE 6, lane x 0..320, h 14, y0 9 / 41,
pps = ZOOMS = 25 / 50 / 100, cw x chh = 1920 x 1020. Used by scroll_bench.py and scroll_equiv.py.
"""
import ctypes as C
import os
import sys

import numpy as np

W, H, SCALE = 320, 170, 6
CW, CHH = W * SCALE, H * SCALE
ZOOMS = (25, 50, 100)
WWY, WWH = (9, 41), 14
CUE_LIGHT = (255, 255, 255)
SR = 44100


def lane_arrays(seed, h=WWH, bw=W, n=2400, pps=25):
    """(arr n x 4, bg h x bw x 3, cols 3 h x 3, cue 3) uint8, the shapes scroll_lanes / wave_bgs_wide give"""
    r = np.random.RandomState(seed)
    arr = r.randint(0, 256, (n, 4)).astype(np.uint8)
    arr[:, 0] = r.randint(0, 6, n)                       # the column kind byte
    bg = r.randint(0, 256, (h, bw, 3)).astype(np.uint8)
    cols = r.randint(0, 256, (3 * h, 3)).astype(np.uint8)
    cue = np.array(CUE_LIGHT, np.uint8)
    return [np.ascontiguousarray(a) for a in (arr, bg, cols, cue)]


def lane_box(k, h=WWH, y0=None, bw=W, n=2400, pps=25):
    """v (int32[8]): xa, xb, cx, y0, h, bw, n, pps"""
    y0 = WWY[k] if y0 is None else y0
    return (0, W, W // 2, y0, h, bw, n, pps)


def lane_data(pos, speed, t0, la=0.0, lb=0.0, grid0=0.0, spb=0.5, cue=1.0):
    """d (double[8]): pos, speed, t0, loop a, loop b, grid0, spb, cue"""
    return (pos, speed, t0, la, lb, grid0, spb, cue)


def i32(v):
    return (C.c_int32 * len(v))(*v)


def f64(v):
    return (C.c_double * len(v))(*v)


class Lib:
    """one czhdmi DLL with just the scroller entry points bound"""

    def __init__(self, path):
        self.path = path
        L = self.L = C.CDLL(path)
        vp, i = C.c_void_p, C.c_int
        L.hd_scroll_set.argtypes = [i, i, vp, vp, vp, vp, vp, vp]
        L.hd_scroll_set.restype = None
        L.hd_scroll_draw.argtypes = [C.c_double, i, vp, i, i, i, i, i]
        L.hd_scroll_draw.restype = i
        L.hd_scroll_draw2.argtypes = [C.c_double, i, vp, i, i, i, i, i, vp, i, i, i]
        L.hd_scroll_draw2.restype = i
        L.hd_scroll_run2.argtypes = [i, C.c_double, i, vp, i, i, i, i, i, vp, i, i, i, vp]
        L.hd_scroll_run2.restype = None
        L.hd_scroll_start()
        L.hd_scroll_stop()
        L.hd_scroll_start()

    def set(self, k, v, d, refs):
        arr, bg, cols, cue = refs
        self.L.hd_scroll_set(k, SCALE, i32(v), f64(d), arr.ctypes.data, bg.ctypes.data,
                             cols.ctypes.data, cue.ctypes.data)

    def off(self, k):
        self.L.hd_scroll_set(k, SCALE, None, None, None, None, None, None)

    def draw2(self, fb, pfb, now, s=SCALE):
        return self.L.hd_scroll_draw2(now, s, fb.ctypes.data, fb.strides[0] // 2, 0, 0, CW, CHH,
                                      pfb.ctypes.data, pfb.strides[0] // 2, W, H)

    def draw(self, fb, now, s=SCALE):
        return self.L.hd_scroll_draw(now, s, fb.ctypes.data, fb.strides[0] // 2, 0, 0, CW, CHH)

    def run_args(self, fb, pfb, stats, fps=60.0, fd=-1):
        """the arguments of hd_scroll_run2 (the wave thread's one long call)"""
        return (fd, fps, SCALE, fb.ctypes.data, fb.strides[0] // 2, 0, 0, CW, CHH,
                pfb.ctypes.data, pfb.strides[0] // 2, W, H, stats)


def fb_pair():
    return np.zeros((CHH, CW), np.uint16), np.zeros((H, W), np.uint16)


if __name__ == "__main__":                                # smoke: one tick, both lanes
    from scroll_build import build
    _, new = build(None)
    lib = Lib(new)
    refs = lane_arrays(1)
    lib.set(0, lane_box(0), lane_data(10.0, 1.0, 0.0, 20.0, 24.0), refs)
    fb, pfb = fb_pair()
    print(lib.draw2(fb, pfb, 0.5), int(fb.sum()), int(pfb.sum()))
