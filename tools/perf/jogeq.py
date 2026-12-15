"""Frame-by-frame equivalence test for the jog lane: two czhdmi builds, the same deck data, the same
sequence of states; the framebuffers must match after every hd_jog_draw.
Usage: python tools/perf/jogeq.py <old.dll> <new.dll> [frames] [reps]

Build the two libraries first, e.g.
  python -c "import subprocess;open('tools/perf/_b/old.c','wb').write(subprocess.run(['git','show',
    'HEAD:src/native/czhdmi.c'],capture_output=True).stdout)"
  zig cc -target x86_64-windows-gnu -O2 -ffast-math -shared -std=gnu99 -Wall -Wno-nan-infinity-disabled
    -o tools/perf/_b/old.dll tools/perf/_b/old.c        (and the same for src/native/czhdmi.c -> new.dll)

The deck data is Scroller.maps() / Scroller.jog_paint()'s shape (see src/app/czdj.py) at three scales: a
platter of JOG * S pixels, the playhead band at r 13.7 +- 2.2, the glow ring r 20.2 with its four 90 degree
arcs, and a hub. Every array is padded, so a memcpy/memcmp reading a few bytes past its end (the CRT's may)
cannot fault. reps: how many times the whole sequence is repeated with other seeds.
"""
import ctypes as C, numpy as np, os, sys, shutil

PAD = 512
_loaded = []


def maps(n, s):
    """Scroller.maps()'s gi, ga, garc, bi, brr, bth at this scale (JOG = n / s low-res pixels)"""
    jog = n / s
    yy, xx = ((np.mgrid[0:n, 0:n].astype(np.float32) + 0.5) / s - jog / 2) * (46 / jog)
    r = np.hypot(xx, yy)
    th = np.degrees(np.arctan2(xx, -yy)) % 360
    a = np.maximum(np.clip(1.2 - np.abs(r - 20.2) / 0.85, 0, 1), 0.5 * np.exp(-((r - 20.2) / 1.9) ** 2))
    m = np.array([a * np.clip((41.5 - np.abs((th - (i * 90 + 45) + 180) % 360 - 180)) / 2.0 + 0.5, 0, 1)
                  for i in range(4)], np.float32).reshape(4, -1)
    tot = m.sum(0)
    gi = np.nonzero(tot > 0.004)[0]
    bi = np.nonzero(np.abs(r.ravel() - 13.7) < 2.2)[0]
    o = np.argsort(th.ravel()[bi], kind="stable")
    return (np.ascontiguousarray(gi, np.int32), (np.minimum(tot[gi], 1) * 255 + 0.5).astype(np.uint8),
            np.ascontiguousarray(m[:, gi].argmax(0), np.uint8), np.ascontiguousarray(bi[o], np.int32),
            np.ascontiguousarray(r.ravel()[bi][o], np.float32), np.ascontiguousarray(th.ravel()[bi][o], np.float32))


def plates(n, s, under, v):
    """one of the nine preblended platter paintings: the paint only turns under the finger ridges
    (r 15.3..17.7) and the fine grooves (12.8..14.3) of Scroller.jog_paint, so the nine agree everywhere
    else (the ring's pixels mostly sit on paint that does not turn)"""
    jog = n / s
    yy, xx = ((np.mgrid[0:n, 0:n].astype(np.float32) + 0.5) / s - jog / 2) * (46 / jog)
    r = np.hypot(xx, yy)
    th = np.degrees(np.arctan2(xx, -yy)) % 360
    b = (under // 2).astype(np.int32)
    ridge = ((r >= 15.3) & (r <= 17.7) &
             (((np.floor((th + v * 4.0) / 12.0)).astype(np.int32) % 30) < 15))[:, :, None]
    groove = ((r >= 12.8) & (r < 14.3) &
              (((np.floor((th + 4.5 + v * 4.0) / 9.0)).astype(np.int32) % 40) < 20))[:, :, None]
    b = b + np.where(ridge, 26, 0) + np.where(groove, 12, 0)
    return b.astype(np.uint8)


def flatplates(n, s, under, v):
    """the same nine, but different everywhere: the shortcut has nothing to keep (a stress case)"""
    return (under // 2 + v * 20).astype(np.uint8)


class Deck:
    def __init__(self, seed, n=276, s=6.0, hubw=66, flat=False):
        rng = np.random.default_rng(seed)
        self.n, self.s, self.hubw = n, s, hubw
        self.ho = (n - hubw) // 2
        gi, ga, garc, bi, brr, bth = maps(n, s)
        under = rng.integers(0, 256, (n, n, 3), dtype=np.uint8)
        self.pre8, self.pre565 = [], []
        for v in range(9):
            b = (flatplates(n, s, under, v) if flat else plates(n, s, under, v)).reshape(n, n, 3)
            self.pre8.append(pad(b, PAD * 3))
            r8, g8, b8 = (b[..., k].astype(np.uint16) for k in range(3))
            self.pre565.append(pad(((r8 >> 3) << 11) | ((g8 >> 2) << 5) | (b8 >> 3), PAD))
        hy, hx = np.mgrid[0:hubw, 0:hubw]
        hr = np.hypot(hx + 0.5 - hubw / 2, hy + 0.5 - hubw / 2)
        hub = np.zeros((hubw * hubw + PAD, 4), np.uint8)
        hub[:hubw * hubw, :3] = rng.integers(0, 256, (hubw * hubw, 3))
        hub[:hubw * hubw, 3] = np.clip((hubw / 2 - hr.ravel()) * 80, 0, 255)
        self.arrs = [pad(x, PAD) for x in (gi, ga, garc, bi, brr, bth)] + [hub]
        gi, ga, garc, bi, brr, bth, hub = self.arrs
        self.nb, self.ng = int(bi.size - PAD), int(gi.size - PAD)
        self.cols = (C.c_uint8 * 64)(*list(rng.integers(0, 256, 27)) + [0] * 37)
        self.p = (C.c_uint64 * 25)(*([a.ctypes.data for a in self.pre565] + [a.ctypes.data for a in self.pre8] +
                                     [bi.ctypes.data, brr.ctypes.data, bth.ctypes.data, gi.ctypes.data,
                                      ga.ctypes.data, garc.ctypes.data, hub.ctypes.data]))


def pad(a, extra):
    return np.ascontiguousarray(np.concatenate([a.ravel(), np.zeros(extra, a.dtype)]))


def lib(path):
    """a copy: two CDLLs of one file share the module (and its static state)"""
    dst = os.path.abspath("tools/perf/_b/load_%d_%s" % (len(_loaded), os.path.basename(path)))
    shutil.copyfile(os.path.abspath(path), dst)
    _loaded.append(dst)
    L = C.CDLL(dst)
    L.hd_jog_draw.argtypes = [C.c_double, C.c_void_p, C.c_int, C.c_int, C.c_int, C.c_int, C.c_int]
    L.hd_jog_draw.restype = C.c_int
    L.hd_jog_set.restype = None
    L.hd_mask_set.argtypes = [C.c_int] * 8
    L.hd_mask_set.restype = None
    vp = C.c_void_p
    L.hd_jog_static.argtypes = [vp, vp, vp, C.c_int, C.c_float, C.c_float, C.c_int, C.c_int, vp, vp, vp]
    L.hd_jog_finish.argtypes = [vp, C.c_int, C.c_int, vp, vp, vp, C.c_int, C.c_float, vp, C.c_int, vp, vp, vp,
                                vp, vp, vp, C.c_int, C.c_int, C.c_int]
    L.hd_jog_static.restype = L.hd_jog_finish.restype = None
    return L


def sequence(L, D, frames, f0=0):
    """one deck pair, frames drawn; returns the count of mismatched frames"""
    FW, FH = 700, 460
    fbs = [np.zeros((FH, FW), np.uint16), np.zeros((FH, FW), np.uint16)]
    bad = drew = 0
    for f in range(frames):
        now = 100.0 + f / 60.0
        for k in (0, 1):
            d = D[k]
            playing = 1 if (f // 97 + k) % 3 else 0
            speed = 0.8 - 0.3 * k if playing else 0.0
            pos = 4.0 + f * (0.013 + 0.0007 * k) + (3.3 if f % 71 == 5 * (k + 1) else 0.0)
            loaded = 0 if (f // 131 + k) % 5 == 0 else 1
            spin_a = (7.0 + 40 * k) * (f if (f // 45) % 2 else 1)          # scratching back and forth
            spin_v = 0.0 if (f // 45) % 2 else 180.0 * (1 - 2 * k)
            cue = 5.0 + k + (0.7 if f % 53 == 7 else 0.0)
            xo = 20 + 300 * k + (4 if f // 211 == 1 else 0)               # a move: force
            v = (C.c_int32 * 9)(xo, 30 + (2 if f % 89 == 3 else 0), d.n, d.nb, d.ng, d.hubw, d.ho, loaded, playing)
            dd = (C.c_double * 12)(pos, speed, now, 1.0, 9.0, 0.3, 2.2, cue, spin_a, spin_v, now - 0.1, d.s)
            for l in L:
                l.hd_jog_set(k, v, dd, d.p, d.cols)
        if f == 150:
            for l in L:
                l.hd_mask_set(100, 50, 400, 200, 0, 0, 0, 0)
        if f == 260:
            for l in L:
                l.hd_mask_set(0, 0, 0, 0, 0, 0, 0, 0)
        for l, fb in zip(L, fbs):
            r = l.hd_jog_draw(now, fb.ctypes.data, FW, 0, 0, FW, FH)
        drew += r
        if not np.array_equal(fbs[0], fbs[1]):
            bad += 1
            if bad < 4:
                w = np.argwhere(fbs[0] != fbs[1])
                print("frame %d differs at %s of %d" % (f, w[:4].tolist(), len(w)))
    return bad, drew


def sequence_rgba(L, D, frames):
    """the RGBA path (hd_jog_static / hd_jog_finish, jog_base565): the mark has to come out byte for byte"""
    n = D[0].n
    rng = np.random.default_rng(7)
    under = rng.integers(0, 256, (n * n + PAD, 3), dtype=np.uint8)
    plat = rng.integers(0, 256, (n * n + PAD, 4), dtype=np.uint8)
    outs = [np.zeros((n * n + PAD, 4), np.uint8) for _ in L]
    cv = np.ctypeslib.as_array(D[0].cols)
    bad = 0
    for f in range(frames):
        d = D[f & 1]
        a0 = float(rng.integers(0, 360000) / 1000.0)
        pa = float(rng.integers(0, 360000) / 1000.0)
        ca = float(rng.integers(0, 360000) / 1000.0)
        lv = (C.c_float * 4)(*rng.random(4).astype(np.float32))
        for l, o in zip(L, outs):
            l.hd_jog_static(o.ctypes.data, under.ctypes.data, plat.ctypes.data, n, C.c_float(d.s), C.c_float(a0),
                            0, d.nb, d.p[18], d.p[19], d.p[20])
            l.hd_jog_finish(o.ctypes.data, n, d.nb, d.p[18], d.p[19], d.p[20], 1, C.c_float(ca), cv[24:].ctypes.data,
                            d.ng, d.p[21], d.p[22], d.p[23], lv, cv.ctypes.data, d.p[24], d.hubw, d.ho, d.ho)
        if not np.array_equal(outs[0], outs[1]):
            bad += 1
            if bad < 3:
                print("rgba frame %d differs in %d bytes" % (f, int((outs[0] != outs[1]).sum())))
    return bad


def main():
    old, new = sys.argv[1], sys.argv[2]
    frames = int(sys.argv[3]) if len(sys.argv) > 3 else 500
    reps = int(sys.argv[4]) if len(sys.argv) > 4 else 2
    GEO = [(276, 6.0, 66, False), (184, 4.0, 44, False), (270, 6.0, 65, False), (276, 6.0, 66, True)]
    bad = drew = rgba = 0
    for i in range(reps):
        for (n, s, hubw, flat) in GEO:
            D = [Deck(11 + i, n, s, hubw, flat), Deck(12 + i, n, s, hubw, flat)]
            L = [lib(old), lib(new)]
            b, d = sequence(L, D, frames)
            bad += b
            drew += d
            rgba += sequence_rgba(L, D, 40)
    print("geometries %d  frames %d  drawn %d  mismatched frames %d  rgba mismatches %d" %
          (len(GEO), frames * reps * len(GEO), drew, bad, rgba))
    return 1 if bad or rgba else 0


if __name__ == "__main__":
    sys.exit(main())
