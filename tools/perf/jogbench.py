"""PC bench for the jog lane: time hd_jog_draw over a spinning two-deck sequence.
Usage: python tools/perf/jogbench.py <dll> [frames] [reps] [--prof]

Both libraries get the same synthetic deck: a 276 x 276 platter at s = 6 with a playhead band, a glow ring
and a hub, the shape Scroller.maps() gives the real one. Every input array is padded, so a memcpy/memcmp
that reads a few bytes past an array (the CRT's do) cannot fault.
"""
import ctypes as C, numpy as np, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from jogeq import maps, pad, plates, flatplates

PAD = 512
_cache = {}


def jogdata(seed=5, flat=False):
    """the arrays hd_jog_set points at, padded; returns (dict, p array)"""
    rng = np.random.default_rng(seed)
    n, s, hw = 276, 6.0, 66
    ho = (n - hw) // 2
    gi, ga, garc, bi, brr, bth = maps(n, s)
    under = rng.integers(0, 256, (n, n, 3), dtype=np.uint8)
    pre8, pre565 = [], []
    for v in range(9):
        b = (flatplates(n, s, under, v) if flat else plates(n, s, under, v)).reshape(n, n, 3)
        pre8.append(np.concatenate([b.ravel(), np.zeros(PAD * 3, np.uint8)]))
        r, g, bb = (b[..., k].astype(np.uint16) for k in range(3))
        pre565.append(np.concatenate([(((r >> 3) << 11) | ((g >> 2) << 5) | (bb >> 3)).ravel(),
                                      np.zeros(PAD, np.uint16)]))
    hy, hx = np.mgrid[0:hw, 0:hw]
    hr = np.hypot(hx + 0.5 - hw / 2, hy + 0.5 - hw / 2)
    hub = np.zeros((hw * hw + PAD, 4), np.uint8)
    hub[:hw * hw, :3] = rng.integers(0, 256, (hw * hw, 3))
    hub[:hw * hw, 3] = np.clip((hw / 2 - hr.ravel()) * 80, 0, 255)
    cols = (C.c_uint8 * 64)(*list(rng.integers(0, 256, 27)) + [0] * 37)
    nb, ng = int(bi.size - PAD), int(gi.size - PAD)
    arrays = [pad(x, PAD) for x in (bi, brr, bth, gi, ga, garc)]
    bi, brr, bth, gi, ga, garc = arrays
    p = (C.c_uint64 * 25)(*([a.ctypes.data for a in pre565] + [a.ctypes.data for a in pre8] +
                            [bi.ctypes.data, brr.ctypes.data, bth.ctypes.data, gi.ctypes.data, ga.ctypes.data,
                             garc.ctypes.data, hub.ctypes.data]))
    keep = [pre8, pre565, arrays, hub, cols, p]
    return dict(n=n, s=s, hw=hw, ho=ho, nb=nb, ng=ng, p=p, cols=cols), keep


def lib(path):
    L = _cache.get(path)
    if L is not None:
        return L
    L = C.CDLL(os.path.abspath(path))
    L.hd_jog_draw.argtypes = [C.c_double, C.c_void_p, C.c_int, C.c_int, C.c_int, C.c_int, C.c_int]
    L.hd_jog_draw.restype = C.c_int
    L.hd_jog_set.restype = None
    _cache[path] = L
    return L


def run(path, frames, D, keep, fb):
    L = lib(path)
    if hasattr(L, "hd_jogprof_reset"):
        L.hd_jogprof_reset()
    n, s, hw, ho = D["n"], D["s"], D["hw"], D["ho"]
    pos, now = [10.0, 11.7], 100.0
    spin = [0.0, 0.0]
    ts = []
    drawn = 0
    for f in range(frames):
        now += 1 / 60
        # what the two decks do, in 60 frame blocks: both playing, one paused, a hand scratching the
        # platters, both slow. The platter's painting steps every 4 degrees, so a playing deck changes it
        # about every frame and a stopped one never.
        blk = (f // 60) % 4
        if blk == 0:
            play, spd = (1, 1), (1.0, 1.0)
        elif blk == 1:
            play, spd = (0, 1), (0.0, 1.0)
        elif blk == 2:
            play, spd = (1, 0), (0.0, 0.0)
            d = 3.0 if (f // 15) % 2 else -3.0
            spin[0] += d
            spin[1] -= d
        else:
            play, spd = (1, 1), (0.35, 0.35)
        for k in (0, 1):
            pos[k] += spd[k] / 60
            v = (C.c_int32 * 9)(20 + k * 300, 30, n, D["nb"], D["ng"], hw, ho, 1, play[k])
            dd = (C.c_double * 12)(pos[k], spd[k], now, 0, 0, 0.3, 2.2, 5.0 + k, spin[k], 0.0, now, s)
            L.hd_jog_set(k, v, dd, D["p"], D["cols"])
        t0 = time.perf_counter()
        drawn += L.hd_jog_draw(now, fb.ctypes.data, 640, 0, 0, 640, 400)
        ts.append(time.perf_counter() - t0)
    return ts, drawn, L


if __name__ == "__main__":
    dll = sys.argv[1]
    args = [a for a in sys.argv[2:] if not a.startswith("--")]
    frames = int(args[0]) if args else 300
    reps = int(args[1]) if len(args) > 1 else 7
    D, keep = jogdata()
    fb = np.zeros((400, 640), np.uint16)
    best = None
    for _ in range(reps):
        ts, drawn, L = run(dll, frames, D, keep, fb)
        med = float(np.median(ts)) * 1e6
        if best is None or med < best[0]:
            best = (med, ts)
    med, ts = best
    print("%-8s %5d frames  median %7.1f us  p10 %6.1f p90 %7.1f  drawn %d" %
          (os.path.basename(dll), frames, med, float(np.percentile(ts, 10)) * 1e6,
           float(np.percentile(ts, 90)) * 1e6, drawn))
    if "--prof" in sys.argv:
        a = (C.c_double * 16)()
        L.hd_jogprof(a)
        names = ["pre565cpy", "pre8cpy", "mark", "head", "ring", "cue", "hub", "rowdiff"]
        tot = sum(a[:8])
        for i in range(8):
            print("  %-10s %7.1f us/frame (%4.1f%%)" % (names[i], a[i] / frames * 1e6, 100 * a[i] / tot))
        print("  %-10s %7.1f us/frame" % ("sum", tot / frames * 1e6))
