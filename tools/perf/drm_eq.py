#!/usr/bin/env python3
"""CZDJ_HDDRM (hd_version 17) fake-buffer equivalence + PC timing.

  python tools/perf/drm_eq.py [--frames 300] [--dll path]

The PC has no DRM, so the double buffer is hd_drm_fake_open's malloc pair: the same flip/lag/gen
machinery the board's plane uses, minus the kernel. Two things are checked against the fbdev path:

A. Present equivalence. The old path presents each frame's dirty cells into the one framebuffer.
   The DRM path (NativeOut.drm_finish) presents dirty | previous-dirty ("lag") into the back buffer
   and flips. Both start black; both are driven by the same random cell-sized mutations (and idle
   frames with no job, where the dirty array is stale, exactly like _render_dirty's early return).
   After every frame the buffer on the glass must equal the fbdev framebuffer, pixel for pixel.

B. Generation-forced redraws. A flip bumps hdrm_gen; the wave lane and the title lane must redraw
   into the new back buffer even at a frozen clock position (their "already on screen" checks key
   on the generation), or a still box would vanish on alternate frames.

Timing: median ms/frame of present-only (old) against present+lag+flip (new) over repeated rounds.
The fake flip is a pointer swap, so on the PC this can only show the present cost is unchanged --
the board win (no vc4 fbdev copy) is not measurable here; see docs/perf-research/HDDRM.md.
"""
import argparse
import ctypes as C
import os
import random
import statistics
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)

W, H, CELL, SCALE = 320, 170, 8, 2
CW, CHH = W * SCALE, H * SCALE
GW, GH = -(-W // CELL), -(-H // CELL)
CS = CELL * SCALE                       # one dirty cell, screen pixels


def find_dll(arg):
    if arg:
        return arg
    for p in (os.environ.get("CZHDMI_DLL"), os.path.join(ROOT, "pc_czhdmi.dll"),
              os.path.join(ROOT, "src", "app", "bin", "czhdmi.dll")):
        if p and os.path.isfile(p):
            return p
    raise SystemExit("no czhdmi DLL: build pc_czhdmi.dll at the repo root or pass --dll")


def bind(L):
    vp, i = C.c_void_p, C.c_int
    L.hd_version.restype = i
    L.hd_present.argtypes = [vp, vp, i, i, i, i, i, vp, i, i, i, i]
    L.hd_present.restype = i
    L.hd_drm_fake_open.argtypes = [i, i]
    L.hd_drm_fake_open.restype = i
    L.hd_drm_back.argtypes = [C.POINTER(i)]
    L.hd_drm_back.restype = vp
    L.hd_drm_front.argtypes = [C.POINTER(i)]
    L.hd_drm_front.restype = vp
    L.hd_drm_flip.argtypes = []
    L.hd_drm_flip.restype = i
    L.hd_drm_close.argtypes = []
    L.hd_drm_close.restype = None
    L.hd_text_set.argtypes = [i, vp, vp, vp]
    L.hd_text_set.restype = None
    L.hd_text_draw.argtypes = [C.c_double, vp, i, i, i, i, i]
    L.hd_text_draw.restype = i
    return L


def buf_arr(fn):
    st = C.c_int(0)
    p = fn(C.byref(st))
    assert p and st.value == CW, (p, st.value)
    return np.ctypeslib.as_array((C.c_uint16 * (CHH * CW)).from_address(p)).reshape(CHH, CW)


def present(L, shadow, fb, stride, dirty):
    return L.hd_present(shadow.ctypes.data, fb, stride, 0, 0, CW, CHH,
                        dirty.ctypes.data, W, H, CELL, SCALE)


def part_a(L, frames, seed=11):
    rng = random.Random(seed)
    nrng = np.random.RandomState(seed)
    correct = nrng.randint(0, 65536, (CHH, CW)).astype(np.uint16)
    shadow = correct.copy()
    old_fb = np.zeros((CHH, CW), np.uint16)
    assert L.hd_drm_fake_open(CW, CHH) == 1
    dirty = np.ones((GH, GW), np.uint8)          # first frame: everything
    dprev = np.zeros((GH, GW), np.uint8)
    lag = np.zeros((GH, GW), np.uint8)
    mismatches = pixel_diffs = 0
    for k in range(frames):
        if k:
            if rng.random() >= 0.18:             # else an idle frame: dirty array left stale
                dirty[:] = 0
                for _ in range(rng.randrange(1, 5)):
                    gx, gy = rng.randrange(GW), rng.randrange(GH)
                    gw_, gh_ = rng.randrange(1, 6), rng.randrange(1, 4)
                    x0, y0 = gx * CS, gy * CS
                    x1, y1 = min(CW, x0 + gw_ * CS), min(CHH, y0 + gh_ * CS)
                    correct[y0:y1, x0:x1] = nrng.randint(0, 65536, (y1 - y0, x1 - x0)).astype(np.uint16)
                    dirty[gy:gy + gh_, gx:gx + gw_] = 1
            shadow[:] = correct
            if dirty.any():
                present(L, shadow, old_fb.ctypes.data, CW, dirty)
        # DRM path, exactly NativeOut.drm_finish (plus the flip):
        np.bitwise_or(dirty, dprev, out=lag)
        back = buf_arr(L.hd_drm_back)
        present(L, shadow, back.ctypes.data, CW, lag)
        dprev[:] = dirty
        assert L.hd_drm_flip() == 1
        front = buf_arr(L.hd_drm_front)
        if k == 0:
            present(L, shadow, old_fb.ctypes.data, CW, dirty)
        if not np.array_equal(front, old_fb):
            mismatches += 1
            pixel_diffs += int(np.count_nonzero(front != old_fb))
    print(f"A present+lag+flip vs fbdev: {frames} frames, {mismatches} mismatched frames, "
          f"{pixel_diffs} differing pixels")
    return mismatches


def part_b(L):
    import scroll_fixture as F
    bad = 0
    # wave lane at a frozen position (speed 0): drawn once, then again only if the gen forces it
    L.hd_scroll_set.argtypes = [C.c_int, C.c_int] + [C.c_void_p] * 6
    L.hd_scroll_set.restype = None
    L.hd_scroll_draw.argtypes = [C.c_double, C.c_int] + [C.c_void_p] + [C.c_int] * 5
    L.hd_scroll_draw.restype = C.c_int
    refs = F.lane_arrays(3)
    arr, bg, cols, cue = [a.ctypes.data for a in refs]
    L.hd_scroll_set(0, F.SCALE, F.i32(F.lane_box(0)), F.f64(F.lane_data(5.0, 0.0, 0.0)), arr, bg, cols, cue)
    y0, y1 = F.WWY[0] * F.SCALE, (F.WWY[0] + F.WWH) * F.SCALE
    fa = np.zeros((F.CHH, F.CW), np.uint16)
    na = L.hd_scroll_draw(1.0, F.SCALE, fa.ctypes.data, F.CW, 0, 0, F.CW, F.CHH)
    na2 = L.hd_scroll_draw(1.0, F.SCALE, fa.ctypes.data, F.CW, 0, 0, F.CW, F.CHH)   # still: no redraw
    assert L.hd_drm_flip() == 1
    fb2 = np.zeros((F.CHH, F.CW), np.uint16)
    nb = L.hd_scroll_draw(1.0, F.SCALE, fb2.ctypes.data, F.CW, 0, 0, F.CW, F.CHH)   # gen: redrawn
    same = np.array_equal(fa[y0:y1], fb2[y0:y1]) and fa[y0:y1].any()
    print(f"B wave lane frozen: draw={na}, repeat={na2} (want 0), after flip={nb} (want 1), box equal={same}")
    bad += 0 if (na2 == 0 and nb == 1 and same) else 1
    L.hd_scroll_set(0, F.SCALE, None, None, None, None, None, None)
    # title lane at a held offset (age <= hold): same again via hd_text_draw
    strip = np.random.RandomState(5).randint(0, 65536, (16, 300)).astype(np.uint16)
    strip = np.ascontiguousarray(strip)
    L.hd_text_set(0, F.i32((0, 0, 120, 16, 300)), F.f64((0.0, 10.0, 120.0)), strip.ctypes.data)
    ta = np.zeros((200, 400), np.uint16)
    L.hd_text_draw(1.0, ta.ctypes.data, 400, 0, 0, 400, 200)
    assert L.hd_drm_flip() == 1
    tb = np.zeros((200, 400), np.uint16)
    L.hd_text_draw(1.0, tb.ctypes.data, 400, 0, 0, 400, 200)
    same = np.array_equal(ta[:16, :120], tb[:16, :120]) and np.array_equal(tb[:16, :120], strip[:, :120])
    print(f"B title lane held: after flip box equal={same}")
    bad += 0 if same else 1
    L.hd_text_set(0, None, None, None)
    return bad


def timing(L, rounds=7, per=60):
    rng = np.random.RandomState(23)
    shadow = rng.randint(0, 65536, (CHH, CW)).astype(np.uint16)
    old_fb = np.zeros((CHH, CW), np.uint16)
    dirties = [np.ascontiguousarray((rng.rand(GH, GW) < 0.25).astype(np.uint8)) for _ in range(per)]
    dprev = [np.zeros((GH, GW), np.uint8)]
    out = {}
    for mode in ("old", "new"):
        per_frame = []
        for _ in range(rounds):
            t0 = time.perf_counter()
            for d in dirties:
                if mode == "old":
                    present(L, shadow, old_fb.ctypes.data, CW, d)
                else:
                    lag = d | dprev[0]
                    back = buf_arr(L.hd_drm_back)
                    present(L, shadow, back.ctypes.data, CW, lag)
                    dprev[0] = d
                    L.hd_drm_flip()
            per_frame.append((time.perf_counter() - t0) / per * 1000)
        out[mode] = statistics.median(per_frame)
    print(f"timing PC fake (median of {rounds}x{per}): old present {out['old']:.3f} ms/frame, "
          f"new present+lag+flip {out['new']:.3f} ms/frame")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=int, default=300)
    ap.add_argument("--dll", default=None)
    a = ap.parse_args()
    path = find_dll(a.dll)
    L = bind(C.CDLL(path))
    print(f"dll={path} hd_version={L.hd_version()}")
    bad = part_a(L, a.frames)
    bad += part_b(L)
    timing(L)
    L.hd_drm_close()
    print("RESULT:", "PASS (0 mismatches)" if bad == 0 else f"FAIL ({bad} checks)")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
