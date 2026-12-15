"""Frame-by-frame equivalence and PC timing for the one-pass HDMI compose (0.8.67, CZDJ_HD1PASS).

    python tools/perf/hd1pass_eq.py [orig-ref]

Builds the working tree (new) and the ref (orig, default HEAD) with scroll_build. The shadow path
NativeOut._compose used: hd_frame (the mix screen: the whole frame is compared with the last one) or
hd_frame_r (only the redrawn boxes) composes the dirty cells into an off-screen frame, the shadow, and
hd_present copies them to the framebuffer. The one pass: hd_frame1 / hd_frame_r1. The same 1000 random
frames go through both, each to

    orig:    the shadow path with the ref's library
    new:     the one pass with the working tree's library
    shadow:  the shadow path with the working tree's library (the lasting check: both paths, one library)

each library with its own owned boxes and dialog mask, both framebuffers holding the same garbage. The
framebuffers, base, prev, dirty and the cell count must be equal after every frame. The frames vary what
the board's one geometry never shows: crops, offsets, a padded stride, frames whose last cell row or column
is partial (below and right of the frame the shadow held zeros), other cell sizes and scales; overlays of
the three kinds on strip edges and clipped at the frame's edges; the patches under them; owned boxes; a
dialog mask. A control run gives the two libraries different owned boxes and masks: frames must differ
then (it shows the test looks).

Then the app's own frames, headless (drawbench's bench app): czdj_head, the working tree with
CZDJ_HD1PASS off, and a copy of it with CZDJ_HD1PASS on, drawn in one process, their HDMI framebuffers
compared after every show.

Last the PC timing, merge_bench.py style: the median microseconds of one frame, the shadow path against
the one pass, for three dirty-cell densities without and with owned boxes. The board's gain (less memory
traffic on a slow bus it shares with the drawing thread) is not the PC's.
"""
import ctypes as C
import os
import statistics
import sys
import time

import numpy as np

import scroll_build
from jogeq import lib

os.makedirs(os.path.join("tools", "perf", "_b"), exist_ok=True)    # jogeq.lib's copies
FRAMES = 1000
W, H, CELL, SCALE = 320, 170, 8, 6
I, vp = C.c_int, C.c_void_p
i32 = lambda v: (I * max(len(v), 1))(*v)
f64 = lambda v: (C.c_double * max(len(v), 1))(*v)
addr = C.addressof
PATHS = ("hd_frame", "hd_frame_r")
FRAME_R = [vp, vp] + [I] * 4 + [vp, I, I, vp, I, vp, I, vp, vp] + [vp] + [I] * 5
FRAME_F = [vp, vp, vp] + [I] * 4 + [vp, I, I, vp, vp, I, vp, I, vp, vp] + [vp] + [I] * 5
PRESENT = [vp, vp] + [I] * 5 + [vp] + [I] * 4


def bind(L):
    L.hd_version.restype = I
    L.hd_frame.argtypes, L.hd_frame.restype = FRAME_F, I
    L.hd_frame_r.argtypes, L.hd_frame_r.restype = FRAME_R, I
    L.hd_present.argtypes, L.hd_present.restype = PRESENT, None
    L.hd_text_set.argtypes, L.hd_text_set.restype = [I, vp, vp, vp], None       # it owns own[2..5]
    L.hd_mask_set.argtypes, L.hd_mask_set.restype = [I] * 8, None
    if L.hd_version() >= 17:
        L.hd_frame1.argtypes, L.hd_frame1.restype = FRAME_F, I
        L.hd_frame_r1.argtypes, L.hd_frame_r1.restype = FRAME_R, I
    return L


def boxes(L, own, mask):
    """the boxes the C threads keep (x, y, w, h: four title strips) and the dialog mask (x0, y0, x1, y1),
    as czdj.py hands them over"""
    for k in range(4):
        if k < len(own):
            x, y, w, h = own[k]
            L.hd_text_set(k, i32((x, y, w, h, w + 1)), f64((0.0, 0.0, 60.0)), None)
        else:
            L.hd_text_set(k, None, None, None)
    L.hd_mask_set(*(mask or (0, 0, 0, 0)), 0, 0, 0, 0)


class Frame:
    """one frame as NativeOut hands it to C, with its geometry. Six frames in ten have the board's; the
    rest vary what that one never shows. base is the frame without its overlays, src the frame with them
    and ui / up the pixels that were under each (hd_frame's nu patches)."""

    def __init__(self, r, f, plain=False):
        self.w, self.h, self.cell, self.s = W, H, CELL, SCALE
        # the board's: the 1920x1020 frame centred in a 1920x1080 framebuffer
        self.cw, self.chh, self.ox, self.oy, self.stride, self.rows = 1920, 1020, 0, 30, 1920, 1080
        k = 0 if plain or f % 10 < 6 else f % 10 - 5
        pick = lambda v: int(r.choice(v))
        if k == 1:                                # cropped at the right / bottom, or room past the frame
            self.cw = pick([1700, 1800, 1856, 1908, 1914, 1920, 1926])
            self.chh = pick([900, 1000, 1014, 1020, 1056, 1080])
            self.ox, self.oy, self.stride = 0, 0, self.cw
        elif k == 2:                              # placed at an offset in a wider framebuffer
            self.cw, self.chh = pick([1800, 1920]), pick([1000, 1080])
            self.ox, self.oy, self.stride = int(r.randint(0, 62)), int(r.randint(0, 62)), 2048
        elif k == 3:                              # odd sizes: the last cell row or column is partial
            self.w, self.h = int(r.randint(300, 329)), int(r.randint(150, 176))
            self.cell, self.s = pick([4, 8, 16]), pick([2, 3, 5, 6])
            self.cw = self.w * self.s + pick([-12, -1, 0, 1, 12])
            self.chh = self.h * self.s + pick([-12, -1, 0, 1, 12])
            self.ox, self.oy, self.stride = 0, 0, self.cw
        elif k == 4:                              # a small scale, as the panel's
            self.s = int(r.randint(1, 4))
            self.cw, self.chh = W * self.s + pick([-2, 0, 3]), H * self.s + pick([-1, 0, 5])
            self.ox, self.oy, self.stride = 0, 0, self.cw
        self.cw, self.chh = max(self.cw, 8), max(self.chh, 8)
        if k:
            self.rows = self.oy + self.chh
        gw, gh, cs = -(-self.w // self.cell), -(-self.h // self.cell), self.cell * self.s
        self.base = r.randint(0, 256, (self.h, self.w, 3)).astype(np.uint8)
        self.first = int(f == 0 or r.rand() < 0.03)
        # the pixels under the overlays, and the frame as drawn with them on
        ui, ptrs, keep = [], [], []
        self.src = self.base.copy()
        for _ in range(0 if plain else int(r.randint(0, 6))):
            pw, ph = int(r.randint(1, 200)), int(r.randint(1, 100))
            x, y = int(r.randint(-20, self.w)), int(r.randint(-20, self.h))
            px = r.randint(0, 256, (ph, pw, 3)).astype(np.uint8)     # what was there before the overlay
            keep.append(px)
            ptrs.append(px.ctypes.data)
            ui += [x, y, pw, ph]
            c0, c1 = max(x, 0), min(x + pw, self.w)
            for j in range(max(y, 0), min(y + ph, self.h)):
                if c1 > c0:
                    self.src[j, c0:c1] = r.randint(0, 256, (c1 - c0, 3))
        self.nu = len(keep)
        self.ui, self.up = i32(ui), (vp * max(self.nu, 1))(*ptrs)        # the redrawn boxes (hd_frame_r compares only inside them), and what prev still shows there:
        # whole cells, most of them
        self.rects = [(0, 0, W, H)] if plain else [
            (x0, y0, int(r.randint(x0 + 1, self.w + 1)), int(r.randint(y0 + 1, self.h + 1)))
            for x0, y0 in ((int(r.randint(0, self.w)), int(r.randint(0, self.h))) for _ in range(int(r.randint(0, 7))))]
        self.nr = len(self.rects)
        self.ra = i32([v for q in (self.rects or [(0, 0, 0, 0)]) for v in q])
        self.prev0 = self.base.copy()
        changed = r.rand(gh, gw) < 0.8
        for x0, y0, x1, y1 in self.rects:
            for cy in range(y0 // self.cell, -(-y1 // self.cell)):
                for cx in range(x0 // self.cell, -(-x1 // self.cell)):
                    if changed[cy, cx]:
                        a, b = cy * self.cell, min((cy + 1) * self.cell, self.h)
                        c, d = cx * self.cell, min((cx + 1) * self.cell, self.w)
                        self.prev0[a:b, c:d] = self.base[a:b, c:d] ^ 0x5A
        # boxes to compose again whatever the diff says (out of the frame is allowed: hd_mark clamps)
        self.marks = [] if plain else [(int(r.randint(-10, self.w + 10)), int(r.randint(-10, self.h + 10)),
                                        int(r.randint(-10, self.w + 10)), int(r.randint(-10, self.h + 10)))
                                       for _ in range(int(r.randint(0, 4)))]
        self.nm = len(self.marks)
        self.mk = i32([v for q in (self.marks or [(0, 0, 0, 0)]) for v in q])
        # overlays: a mask, an RGBA patch or a packed RGB565 patch, on a cell / strip edge or anywhere
        oi, ptrs = [], []
        for _ in range(0 if plain else int(r.randint(0, 7))):
            ch = pick([1, 2, 4])
            mw, mh = int(r.randint(1, 400)), int(r.randint(1, 130))
            near = lambda n: int(r.randint(0, n)) * cs + int(r.randint(-9, 9))
            dx = near(gw) if r.rand() < 0.7 else int(r.randint(-40, self.w * self.s + 40))
            dy = near(gh) if r.rand() < 0.7 else int(r.randint(-40, self.h * self.s + 40))
            if ch == 2:
                px = np.ascontiguousarray(r.randint(0, 65536, (mh, mw)).astype(np.uint16))
            else:
                px = r.randint(0, 256, (mh, mw, ch)).astype(np.uint8)
                if r.rand() < 0.5:
                    px[r.rand(mh, mw) < 0.6] = 0            # transparent runs, as glyph masks have
            keep.append(px)
            ptrs.append(px.ctypes.data)
            oi += [ch, mw, mh, dx, dy, int(r.randint(0, 256)), int(r.randint(0, 256)), int(r.randint(0, 256))]
        self.no = len(ptrs)
        self.oi, self.op = (C.c_int32 * max(len(oi), 1))(*oi), (vp * max(self.no, 1))(*ptrs)
        self.keep = keep                        # the patches' and the overlays' pixels, as long as they are used
        self.own = [] if plain else [(int(r.randint(-20, self.cw)), int(r.randint(0, self.chh)),
                                      int(r.randint(1, self.cw + 20)), int(r.randint(1, 130)))
                                     for _ in range(4) if r.rand() < 0.5]
        self.mask = None
        if not plain and r.rand() < 0.3:
            x0, y0 = int(r.randint(0, self.cw)), int(r.randint(0, self.chh))
            self.mask = (x0, y0, x0 + int(r.randint(1, self.cw - x0 + 1)), y0 + int(r.randint(1, self.chh - y0 + 1)))
            # a dialog lies over widgets the C threads own: one box inside it, as on the board
            mx, my = self.mask[2] - x0, self.mask[3] - y0
            self.own.append((x0 + int(r.randint(0, mx)), y0 + int(r.randint(0, my)), int(r.randint(1, mx + 1)),
                             int(r.randint(1, my + 1))))


class Side:
    """one library with its buffers, as NativeOut has them"""

    def __init__(self, path):
        self.L = bind(lib(path))
        self.shadow = None

    def buffers(self, g, garbage=None, full=False):
        """(framebuffer, base as C may change it, prev as the frame left it, an empty dirty map); full:
        hd_frame's base, which it rebuilds from the frame"""
        fb = np.zeros((g.rows, g.stride), np.uint16)
        if garbage is not None:
            fb[:] = garbage[:g.rows, :g.stride]
        return fb, g.src.copy() if full else g.base, g.prev0.copy(), \
            np.zeros((-(-g.h // g.cell), -(-g.w // g.cell)), np.uint8)

    def head(self, g, name, base, prev, dirty):
        """the arguments of name up to the overlays' pixels"""
        if name == "hd_frame":
            return (g.src.ctypes.data, base.ctypes.data, prev.ctypes.data, g.w, g.h, g.cell, g.s, dirty.ctypes.data,
                    g.first, g.nu, addr(g.ui), addr(g.up), g.nm, addr(g.mk), g.no, addr(g.oi), addr(g.op))
        return (base.ctypes.data, prev.ctypes.data, g.w, g.h, g.cell, g.s, dirty.ctypes.data, g.first, g.nr,
                addr(g.ra), g.nm, addr(g.mk), g.no, addr(g.oi), addr(g.op))

    def frame(self, g, name, garbage):
        """one frame through name (hd_frame, hd_frame_r: the shadow path as _compose ran it; hd_frame1,
        hd_frame_r1: the one pass): (cells, framebuffer, base, prev, dirty)"""
        fb, base, prev, dirty = self.buffers(g, garbage, full=name.startswith("hd_frame1") or name == "hd_frame")
        head, at = self.head(g, name.rstrip("1"), base, prev, dirty), (g.stride, g.ox, g.oy, g.cw, g.chh)
        if name.endswith("1"):
            n = getattr(self.L, name)(*head, fb.ctypes.data, *at)
        else:
            self.shadow = np.zeros((g.chh, g.cw), np.uint16)
            sh = self.shadow.ctypes.data
            n = getattr(self.L, name)(*head, sh, g.cw, 0, 0, g.cw, g.chh)
            if n:
                self.L.hd_present(sh, fb.ctypes.data, *at, dirty.ctypes.data, g.w, g.h, g.cell, g.s)
        return n, fb, base, prev, dirty


def same(a, b, shown, tag):
    """(cells, framebuffer, base, prev, dirty) equal? The first differences are printed, three at most"""
    for i, name in enumerate(("cells", "framebuffer", "base", "prev", "dirty")):
        if i == 0:
            if a[0] == b[0]:
                continue
            if shown[0] < 3:
                print("  frame %d, %s: cells %d vs %d" % (shown[1], tag, a[0], b[0]))
                shown[0] += 1
            return False
        if np.array_equal(a[i], b[i]):
            continue
        if shown[0] < 3:
            d = a[i] != b[i]
            print("  frame %d, %s: %s differs at %s (%d values)" % (shown[1], tag, name, np.argwhere(d)[:4].tolist(),
                                                                    int(np.count_nonzero(d))))
            shown[0] += 1
        return False
    return True


def run(orig, new, frames=FRAMES, skew=False):
    """per path (hd_frame, hd_frame_r): the frames where the ref's shadow path and the one pass differ,
    and where the working tree's own shadow path and the one pass differ. skew: orig gets its owned boxes
    a row lower and no mask, so its framebuffers must differ"""
    A, B, C = Side(orig), Side(new), Side(new)
    r = np.random.RandomState(12 if skew else 11)
    G = r.randint(0, 65536, (1300, 2100)).astype(np.uint16)
    bad, shown = {p: [0, 0] for p in PATHS}, [0, 0]
    for f in range(frames):
        g = Frame(r, f)
        for S in (B, C):
            boxes(S.L, g.own, g.mask)
        boxes(A.L, [(x, y + 1, w, h) for x, y, w, h in g.own] if skew else g.own, None if skew else g.mask)
        shown[1] = f
        for p in PATHS:
            a, b, c = A.frame(g, p, G), B.frame(g, p + "1", G), C.frame(g, p, G)
            if skew:
                bad[p][0] += not (a[0] == b[0] and np.array_equal(a[1], b[1]))
                continue
            bad[p][0] += not same(a, b, shown, "the ref's shadow path, " + p)
            bad[p][1] += not same(c, b, shown, "the working tree's shadow path, " + p)
    return bad


def app_frames(frames=330):
    """the app's own frames, headless (drawbench's bench app, its frozen clock and its walk through the mix
    screen's states: play, a loop, a dialog, a toast, the device list). Three apps in one process share
    czhdmi: czdj_head (HEAD's czdj.py: the shadow path), the working tree with CZDJ_HD1PASS off, and a
    copy of it imported with CZDJ_HD1PASS on. The HDMI framebuffers must be equal after every show.
    Returns the frames where they are not and, per app, the median microseconds of a show (-1, [] when
    the one pass was not taken)."""
    import shutil
    import drawbench as B
    app_dir = os.path.join(B.STAGE, "app")
    src = os.path.join(B.ROOT, "src")
    fresh = all(os.path.exists(p) and os.path.getmtime(p) >= os.path.getmtime(s) for p, s in (
        (os.path.join(app_dir, "bin", "czhdmi.dll"), os.path.join(src, "native", "czhdmi.c")),
        (os.path.join(app_dir, "czdj.py"), os.path.join(src, "app", "czdj.py")),
        (os.path.join(app_dir, "czdj_head.py"), os.path.join(src, "app", "czdj.py"))))
    if not fresh:
        B.stage()
    shutil.copyfile(os.path.join(app_dir, "czdj.py"), os.path.join(app_dir, "czdj_1p.py"))
    sys.path.insert(0, app_dir)
    B.HI[0] = True
    os.environ.setdefault("CZDJ_SCRIPT", os.path.join(B.STAGE, "hb", "keys.txt"))   # as perf2_test.py
    if not os.path.exists(os.environ["CZDJ_SCRIPT"]):
        os.makedirs(os.path.dirname(os.environ["CZDJ_SCRIPT"]), exist_ok=True)
        with open(os.environ["CZDJ_SCRIPT"], "w", newline="") as f:
            f.write("# empty: no scripted keys\n")
    mods = [B._setup("czdj_head"), B._setup("czdj")]
    os.environ["CZDJ_HD1PASS"] = "1"
    try:
        mods.append(B._setup("czdj_1p"))
    finally:
        del os.environ["CZDJ_HD1PASS"]
    for mod, app in mods:
        mod.time = B.Frozen(mod.time)
    bad, us = 0, [[] for _ in mods]
    for i in range(frames):
        for k, (mod, app) in enumerate(mods):
            B._phases.mod = mod
            mod.time.t = 1000.0 + i / B.FPS
            B._phases(app, i)
            fr = app.draw_mix()
            app.scroll_jogs()
            app.panel_titles()
            t0 = time.perf_counter()
            app.screen.show(fr)                     # NativeOut.render: the compose
            us[k].append((time.perf_counter() - t0) * 1e6)
        fbs = [app.screen.fb for _, app in mods]
        if not (np.array_equal(fbs[0], fbs[1]) and np.array_equal(fbs[0], fbs[2])):
            bad += 1
    if not getattr(mods[2][1].screen.out, "_one_hd_frame", None):
        return -1, []
    return bad, [statistics.median(v) for v in us]


def timing(orig, new, frames=200):
    """per path, owned boxes off / on and density: (median us of the shadow path, of the one pass)"""
    out = []
    r = np.random.RandomState(5)
    lanes = [(0, 54, 1920, 84), (0, 246, 1920, 84)]            # the two wave lanes
    for own in (False, True):
        A, B = Side(orig), Side(new)
        boxes(A.L, lanes if own else [], None)
        boxes(B.L, lanes if own else [], None)
        g = Frame(r, 0, plain=True)                  # the board's geometry, no overlays or patches
        g.base = g.src = r.randint(0, 256, (H, W, 3)).astype(np.uint8)
        g.first = 0
        fa, ba, pa, da = A.buffers(g, full=True)
        fb, bb, pb, db = B.buffers(g, full=True)
        A.shadow = np.zeros((g.chh, g.cw), np.uint16)
        sa = A.shadow.ctypes.data
        at = (g.stride, g.ox, g.oy, g.cw, g.chh)
        for p in PATHS:
            shadow = lambda: (getattr(A.L, p)(*A.head(g, p, ba, pa, da), sa, g.cw, 0, 0, g.cw, g.chh),
                              A.L.hd_present(sa, fa.ctypes.data, *at, da.ctypes.data, W, H, CELL, SCALE))
            onepass = lambda: getattr(B.L, p + "1")(*B.head(g, p, bb, pb, db), fb.ctypes.data, *at)
            line = []
            for dens in (0.05, 0.2, 1.0):
                cells = r.rand(-(-H // CELL), -(-W // CELL)) < dens
                cells = np.repeat(np.repeat(cells, CELL, 0), CELL, 1)[:H, :W]
                ta, tb = [], []
                for f in range(frames):
                    for prev in (pa, pb):
                        prev[:] = g.base
                        prev[cells] ^= 0xFF        # the cells the last frame showed differently: the dirty ones
                    first, second = (shadow, onepass) if f % 2 == 0 else (onepass, shadow)   # each first as often
                    t0 = time.perf_counter()
                    first()
                    t1 = time.perf_counter()
                    second()
                    t2 = time.perf_counter()
                    (ta if f % 2 == 0 else tb).append((t1 - t0) * 1e6)
                    (tb if f % 2 == 0 else ta).append((t2 - t1) * 1e6)
                line.append((statistics.median(ta), statistics.median(tb)))
            out.append((p, own, line))
    return out


def main():
    ref = sys.argv[1] if len(sys.argv) > 1 else "HEAD"
    orig, new = scroll_build.build(ref)
    ver = (C.CDLL(orig).hd_version(), C.CDLL(new).hd_version())
    print("hd_version orig %d new %d" % ver)
    if ver[1] < 17:
        sys.exit("the working tree's czhdmi has no hd_frame1 / hd_frame_r1 (hd_version %d)" % ver[1])
    bad = run(orig, new)
    for p in PATHS:
        print("%d frames, %s: the ref's shadow path and the one pass differ on %d; the working tree's shadow"
              " path and the one pass on %d" % (FRAMES, p, bad[p][0], bad[p][1]))
    ctrl = run(orig, new, 200, skew=True)
    print("a control, other owned boxes and masks in the two libraries: %s / 200 differ" % ", ".join(
        "%s %d" % (p, ctrl[p][0]) for p in PATHS))
    app, show = app_frames()
    if app < 0:
        print("the working tree with CZDJ_HD1PASS=1 did not take the one pass")
    else:
        print("the app's own frames (drawbench's headless app): %d / 330 differ between czdj_head, the working"
              " tree with CZDJ_HD1PASS off, and with it on" % app)
        print("the app's show, PC (median us a frame): czdj_head %.0f, CZDJ_HD1PASS off %.0f, on %.0f" % tuple(show))
    ok = not any(v for b in bad.values() for v in b) and all(ctrl[p][0] for p in PATHS) and app == 0
    for p, own, line in timing(orig, new):
        print("timing, %s, owned boxes %s (median us a frame, the board's 1920x1020 frame, shadow path -> one"
              " pass): %s" % (p, "on " if own else "off", "   ".join(
                  "%d%% of the cells %.0f -> %.0f (%+.1f%%)" % (d, a, b, (b / a - 1) * 100)
                  for d, (a, b) in zip((5, 20, 100), line))))
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
