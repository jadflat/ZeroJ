#!/usr/bin/env python3
"""Validate the 60 fps CDJ clock lane (docs/clock_lane_plan.md, Task iii).

Each case renders one deck's LCD box -- 100 x 18 low-res px, rows 66..83 at
tdx(di, 0) -- twice and compares the two pixel for pixel in RGB565:

  reference  the app's current Python path: czdj.seg_text / clock_text
              (-> dm_strip -> _dm_tile glyphs) driven by the twin_text field
              block (czdj.py:13710-13724) through a small harness `dr`.
  candidate  what the C lane is expected to produce: either the pure-Python
              renderer of the plan's contract below (sections 2 and 4: bg565
              + 4x16 tile table, px0 decimal alignment, right-aligned rt/el,
              red = left < 30, llround(x * 100) centi-units, the 6s/5s glyph
              stamping including the clock_text head/frames gap), or, with
              --so PATH, the real hd_clock_set / hd_clock_draw.

Glyph pixels are deliberately shared (the plan's C lane stamps the very same
_dm_tile table Python packs), so a diff means the format/alignment/colour/
stamping contract was broken.  PASS = 0 differing pixels in every case.

  python tools/fps60/test_clock_lane.py
  python tools/fps60/test_clock_lane.py --so build/libczhdmi.so

A missing library, missing hd_clock_set/hd_clock_draw, or hd_version() < 12
skips the C part with a SKIP message and exits 0: the lane does not exist yet.

czdj.py loads src/app/bin/djeng.dll at import; on a PC without built DLLs this
harness stubs ctypes.CDLL for missing files so the drawing code can be
imported (nothing rendered here touches the audio engine).  If czdj will not
import at all, build the DLLs first -- see tools/fps60/README.md.
"""
import argparse
import ctypes
import importlib
import math
import os
import sys
from collections import namedtuple

try:
    import numpy as np
    from PIL import Image, ImageDraw
except ImportError as exc:                                   # pragma: no cover
    print(f"needs numpy and Pillow: {exc}")
    sys.exit(2)

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.normpath(os.path.join(HERE, "..", "..", "src", "app"))
sys.dont_write_bytecode = True          # keep src/app clean: no __pycache__ from this test

GLYPHS = "0123456789+-.:% "   # plan section 3: the tile table's 16 columns
CLK_W, CLK_H, CLK_Y = 100, 18, 66   # plan section 2: CLK_W / CLK_H, y0 = 66
SENTINEL = 0x1234              # untouched frame pixels, to catch stray writes

Case = namedtuple("Case", "name di tempo bpm dur p s")

# pitch -6.25 / 0.00 / +3.50 / +0.02 / -12.34, BPM 120 / 142 / <100,
# left 30.01 s (blue) and 29.99 s (red), elapsed rollovers, decks A + B,
# scales 1 / 3 / 6 (6x is the HDMI NATIVE default).
CASES = [
    Case("pitch-neg-bpm142", 0, -6.25, 142.00, 300.0, 120.5, 6),
    Case("pitch-zero-bpm120", 1, 0.00, 120.00, 240.0, 20.0, 6),
    Case("pitch-pos-red", 0, 3.50, 142.00, 300.0, 280.01, 6),
    Case("left-3001-bpm96", 1, -12.34, 96.00, 100.0, 69.99, 6),
    Case("left-2999-red", 0, 0.02, 120.00, 100.0, 70.01, 6),
    Case("el-minute", 1, 0.00, 142.00, 300.0, 59.98666666666667, 6),
    Case("el-rollover", 0, 0.00, 142.00, 3600.0, 599.9866666666667, 6),
    Case("el-10min", 1, -6.25, 120.00, 3600.0, 600.0, 6),
    Case("s1-pitch-zero-red", 0, 0.00, 142.00, 100.0, 70.01, 1),
    Case("s3-pitch-neg", 1, -6.25, 120.00, 100.0, 69.99, 3),
]


# --------------------------------------------------------------------- czdj

def _stub_cdll():
    """let czdj import without built DLLs: only *missing* files are stubbed"""
    real = ctypes.CDLL

    class AnyEq:                                    # passes the djeng size assert
        def __eq__(self, other):
            return True

        def __ne__(self, other):
            return False

    class Fn:
        def __init__(self):
            self.argtypes = self.restype = None

        def __call__(self, *args):
            return AnyEq()

    class Lib:
        def __getattr__(self, key):
            if key.startswith("__"):
                raise AttributeError(key)
            f = Fn()
            setattr(self, key, f)
            return f

    def CDLL(name, *a, **k):
        if isinstance(name, str) and not os.path.exists(name):
            return Lib()
        return real(name, *a, **k)

    ctypes.CDLL = CDLL


def load_czdj(scale):
    """import src/app/czdj.py with HIRES=1, SCALE=scale (reload on a scale change:
    the glyph caches are keyed without the scale, so a reload drops them).
    CZDJ_SHOT keeps the import away from /dev/fb0 (czdj.py:66) -- the harness
    supplies its own drawing surface; the screen classes are never built."""
    os.environ["CZDJ_HIRES"], os.environ["CZDJ_SCALE"] = "1", str(scale)
    os.environ.setdefault("CZDJ_SHOT", "1")
    import contextlib
    import io
    noise = io.StringIO()                      # czdj prints library load notes to stderr
    try:
        with contextlib.redirect_stderr(noise):
            if "czdj" not in sys.modules:
                _stub_cdll()
                if APP not in sys.path:
                    sys.path.insert(0, APP)
                import czdj  # noqa: F401
            elif sys.modules["czdj"].SCALE != scale:
                importlib.reload(sys.modules["czdj"])
    except Exception:
        print(noise.getvalue(), end="", file=sys.stderr)
        raise
    return sys.modules["czdj"]


# ------------------------------------------------------------------ helpers

def pack565(a):
    """RGB -> RGB565, the pack of title_strip (czdj.py:4876) and pk() (czhdmi.c:24)"""
    a = a.astype(np.uint16)
    return ((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)


def upscale(lo, s):
    """nearest upscale of a low-res RGB box into RGB565: the lane's bg565"""
    return np.repeat(np.repeat(pack565(lo.astype(np.uint16)), s, 0), s, 1)


def llround(v):
    """C's llround(): half away from zero"""
    return int(math.floor(v + 0.5)) if v >= 0 else -int(math.floor(-v + 0.5))


def lcd_bg(C, di):
    """the Twin LCD box background: make_bg_twin (czdj.py:12231-12258), an input
    shared by both sides, so only the text contract is under test"""
    arr = np.empty((170, 320, 3), np.uint8)
    arr[:] = C.DECK_BG
    x = C.tdx(di, 3)
    arr[65:86, x:x + 98] = C.LCD_BG
    gx = 3 + 216 * di
    for cy in (66, 75):                                   # the ghost-dot grid
        for cx in range(gx + 2, gx + 92, 6):
            arr[cy + 1:cy + 8, cx:cx + 5] = C.DM_GHOST
    img = Image.fromarray(arr)
    ImageDraw.Draw(img).rectangle((x, 65, x + 97, 85), outline=C.LCD_EDGE)
    x0 = di * 216
    return np.ascontiguousarray(np.asarray(img)[CLK_Y:CLK_Y + CLK_H, x0:x0 + CLK_W])


def tile_table(C, di, s):
    """the plan's 4-colour x 16-glyph RGB565 tile table from _dm_tile (plan section 3)"""
    cols = (C.SEG_ON, C.SEG_RED, (70, 80, 100), C.DECK_COL[di])
    t = np.empty((4, 16, 9 * s, 6 * s), np.uint16)
    for ci, col in enumerate(cols):
        for gi, ch in enumerate(GLYPHS):
            t[ci, gi] = pack565(C._dm_tile(ch, col)[..., :3])
    return t


# --------------------------------------------------------------- reference

class Harness:
    """the drawing object seg_text / dm_text expect: an `img` (so the DM path is
    taken) and an `ov` list (so dm_text hands over the hi-res twin instead of
    pasting) -- FastDraw in miniature"""
    def __init__(self):
        self.img = Image.new("RGB", (1, 1))
        self.ov = []

    def dm_patch(self, key, lo, hi, pos):
        self.ov.append((hi, pos))

    def dm_paste(self, *a, **k):     # reached only with HIRES off: no hi-res twin
        raise RuntimeError("czdj did not build the hi-res LCD twin (CZDJ_HIRES=1 required)")


def python_fields(C, dr, case):
    """the twin_text LCD block verbatim (czdj.py:13710-13724): the current Python path"""
    di, tempo, bpm = case.di, case.tempo, case.bpm
    x = C.tdx(di, 3)
    left, heard = case.dur - case.p, case.p
    pt = f"{tempo:+.2f}" if abs(tempo) > 0.005 else " 0.00"
    if abs(tempo) < 9.995:            # two digits: no room for the % beside a long time
        pt += "%"
    bpm_s = f"{bpm:.2f}"
    px0 = x + 3 + C.seg_width(bpm_s.split(".")[0], 9) - C.seg_width(pt.split(".")[0], 9)
    C.seg_text(dr, px0, 66, pt, 9, C.SEG_ON)
    rt = "-" + C.mmssf(left)
    C.clock_text(dr, x + 95 - C.seg_width(rt, 9), 66, rt, C.SEG_RED if left < 30 else C.SEG_ON)
    C.seg_text(dr, x + 3, 75, bpm_s, 9, C.DECK_COL[di])
    el = C.mmssf(heard)
    C.seg_text(dr, x + 95 - C.seg_width(el, 9), 75, el, 9, (70, 80, 100))
    return {"pt": pt, "rt": rt, "bpm": bpm_s, "el": el}


def render_python(C, case, bg):
    """the reference frame: bg565 + the dm strips the app pastes now"""
    dr = Harness()
    texts = python_fields(C, dr, case)
    buf = upscale(bg, case.s)
    s, x0 = case.s, case.di * 216
    for hi, pos in dr.ov:
        h, w = hi.shape[:2]
        X, Y = (pos[0] - x0) * s, (pos[1] - CLK_Y) * s
        if X < 0 or Y < 0 or X + w > buf.shape[1] or Y + h > buf.shape[0]:
            return None, texts, f"field at low-res {pos} leaves the {CLK_W}x{CLK_H} clock box"
        buf[Y:Y + h, X:X + w] = pack565(hi[..., :3])
    if len(dr.ov) != 5:          # pt, rt head, rt frames, bpm, el (clock_text = 2)
        return None, texts, f"expected 5 LCD strips, the path drew {len(dr.ov)}"
    return buf, texts, None


# ------------------------------------------------- the plan's contract (C)

def contract_fields(case):
    """plan section 4: the four readouts exactly as hd_clock_draw computes them"""
    tempo, bpm = case.tempo, case.bpm
    left = case.dur - case.p
    el_f = int(case.p * 75.0)                    # (long long)(p * 75.0), p >= 0
    left_f = int(max(left, 0.0) * 75.0)
    red = left < 30.0
    tq, bq = llround(tempo * 100.0), llround(bpm * 100.0)
    if abs(tempo) > 0.005:
        pt = ("+" if tq > 0 else "-") + "%d.%02d" % (abs(tq) // 100, abs(tq) % 100)
    else:
        pt = " 0.00"
    if abs(tempo) < 9.995:
        pt += "%"
    rt = "-%d:%02d:%02d" % (left_f // 4500, left_f // 75 % 60, left_f % 75)
    bpm_s = "%d.%02d" % (bq // 100, bq % 100)
    el = "%d:%02d:%02d" % (el_f // 4500, el_f // 75 % 60, el_f % 75)
    x = 216 * case.di + 3                        # tdx(di, 3), without asking czdj
    px0 = x + 3 + (len(bpm_s.split(".")[0]) - len(pt.split(".")[0])) * 6
    pos = {"pt": (px0, 66), "rt": (x + 96 - 6 * len(rt), 66),
           "bpm": (x + 3, 75), "el": (x + 96 - 6 * len(el), 75)}
    cols = {"pt": 0, "rt": 1 if red else 0, "bpm": 3, "el": 2}
    return {"pt": pt, "rt": rt, "bpm": bpm_s, "el": el}, pos, cols


def stamp(buf, tiles, col, text, xs, ys, s, x0):
    """plan section 4 glyph rule: 6s columns a character, 5s for the last one,
    from tiles[col][ch] at X = (xs - x0 + i * 6) * s, Y = (ys - 66) * s"""
    L = len(text)
    for i, ch in enumerate(text):
        w = 5 if i + 1 == L else 6
        X, Y = (xs - x0 + i * 6) * s, (ys - CLK_Y) * s
        if X < 0 or Y < 0 or X + w * s > buf.shape[1] or Y + 9 * s > buf.shape[0]:
            return f"stamp of {text!r} at low-res ({xs}, {ys}) leaves the clock box"
        t = tiles[col][GLYPHS.index(ch)]
        buf[Y:Y + 9 * s, X:X + w * s] = t[:, :w * s]
    return None


def render_contract(case, bg, tiles):
    """what hd_clock_draw is expected to blit: bg565 restored, the 4 strings stamped"""
    s = case.s
    x0 = case.di * 216
    buf = upscale(bg, s)
    texts, pos, cols = contract_fields(case)
    err = None
    for name in ("pt", "bpm", "el"):
        err = err or stamp(buf, tiles, cols[name], texts[name], *pos[name], s, x0)
    # clock_text (czdj.py:977-981): head = rt[:-2] then the 2 frames 6s apart --
    # head's last char stamps 5s, so column (xs + (L - 2) * 6 - 1) * s keeps bg565
    xs, ys = pos["rt"]
    err = err or stamp(buf, tiles, cols["rt"], texts["rt"][:-2], xs, ys, s, x0)
    err = err or stamp(buf, tiles, cols["rt"], texts["rt"][-2:],
                       xs + (len(texts["rt"]) - 2) * 6, ys, s, x0)
    return buf, texts, err


# ------------------------------------------------------------------ --so

def load_so(path):
    """(library, reason): reason != None means SKIP with that message"""
    if not os.path.isfile(path):
        return None, f"no such file: {path} (nothing to compare against yet)"
    try:
        L = ctypes.CDLL(path)
    except OSError as exc:
        return None, f"cannot load {path}: {exc}"
    setf, draw = getattr(L, "hd_clock_set", None), getattr(L, "hd_clock_draw", None)
    if setf is None or draw is None:
        return None, "hd_clock_set / hd_clock_draw are not exported (the C lane is not built yet)"
    ver = getattr(L, "hd_version", None)
    if ver is not None and ver() < 12:
        return None, f"hd_version() == {ver()} < 12: this library has no clock lane yet"
    vp, i, d = ctypes.c_void_p, ctypes.c_int, ctypes.c_double
    setf.argtypes, setf.restype = [i, i, vp, vp, vp, vp], None
    draw.argtypes, draw.restype = [d, i, vp, i, i, i, i, i], i
    return (L, setf, draw), None


def run_so(path, results):
    """compare hd_clock_draw's output with the reference; None = skipped"""
    so, reason = load_so(path)
    if so is None:
        print(f"SKIP C lane ({path}): {reason}")
        return None
    _, setf, draw = so
    bad = 0
    print(f"C lane: {path}")
    for case, ref, _model, bg, tiles in results:
        if ref is None:                                # the Python reference failed
            bad += 1
            print(f"FAIL {case.name:<20} no Python reference to compare against")
            continue
        s, x0 = case.s, case.di * 216
        bg565 = np.ascontiguousarray(upscale(bg, s))
        tflat = np.ascontiguousarray(tiles).reshape(-1)
        v = (ctypes.c_int32 * 3)(x0, CLK_Y, 1)          # {x0, y0, fresh}
        # speed 0: sc_pos() returns pos exactly for any now, so the frame is a
        # pure function of these inputs (plan section 2)
        dbl = (ctypes.c_double * 8)(case.p, 0.0, 0.0, 0.0, case.dur,
                                    case.dur, case.tempo, case.bpm)
        keep = [bg565, tflat, v, dbl]   # alive all case: the lane keeps these pointers
        for k in (0, 1):                                 # disable both lanes first
            setf(k, s, None, None, None, None)
        setf(case.di, s, v, dbl, bg565.ctypes.data, tflat.ctypes.data)
        fb = np.full((170 * s, 320 * s), SENTINEL, np.uint16)
        n1 = draw(1000.0, s, fb.ctypes.data, 320 * s, 0, 0, 320 * s, 170 * s)
        box = fb[CLK_Y * s:(CLK_Y + CLK_H) * s, x0 * s:x0 * s + CLK_W * s].copy()
        outside = np.ones(fb.shape, bool)
        outside[CLK_Y * s:(CLK_Y + CLK_H) * s, x0 * s:x0 * s + CLK_W * s] = False
        touched = bool((fb[outside] != SENTINEL).any())
        n2 = draw(1000.0, s, fb.ctypes.data, 320 * s, 0, 0, 320 * s, 170 * s)
        steady = bool((fb[outside] != SENTINEL).any()) or not np.array_equal(
            box, fb[CLK_Y * s:(CLK_Y + CLK_H) * s, x0 * s:x0 * s + CLK_W * s])
        diff = int(np.count_nonzero(box != ref))
        why = []
        if diff:
            why.append(f"{diff} pixels differ")
        if not (1 <= n1 <= 2):
            why.append(f"first hd_clock_draw returned {n1}, want 1..2")
        if n2 != 0:
            why.append(f"unchanged key returned {n2}, want 0")
        if touched:
            why.append("wrote outside own[8..9]")
        if steady:
            why.append("rewrote an unchanged box")
        if why:
            bad += 1
            at = np.argwhere(box != ref)
            detail = ""
            if at.size:
                r, c = at[0]
                detail = (f"; first at low-res ({CLK_Y + r // s}, {x0 + c // s}): "
                          f"C 0x{int(box[r, c]):04x} ref 0x{int(ref[r, c]):04x}")
            print(f"FAIL {case.name:<20} s={s} {'; '.join(why)}{detail}")
        else:
            print(f"ok   {case.name:<20} s={s} hd_clock_draw {n1}->{n2} diff=0")
        del keep                                       # free this case's buffers
    return bad == 0


# ------------------------------------------------------------------ main

def expand565(v):
    rgb = np.empty(v.shape + (3,), np.uint8)
    rgb[..., 0] = (v >> 11) << 3
    rgb[..., 1] = ((v >> 5) & 63) << 2
    rgb[..., 2] = (v & 31) << 3
    return rgb


def save_png(u16, path):
    Image.fromarray(expand565(u16)).save(path)


def main():
    ap = argparse.ArgumentParser(
        description="0-pixel-diff validation of the 60 fps CDJ clock lane")
    ap.add_argument("--so", metavar="PATH",
                    help="also compare against the real C lane in this .so/.dll")
    ap.add_argument("--save", metavar="DIR",
                    help="write ref/candidate PNGs of every case here")
    ap.add_argument("--only", metavar="SUB", help="only cases whose name contains SUB")
    args = ap.parse_args()

    cases = [c for c in CASES if not args.only or args.only in c.name]
    if not cases:
        print(f"no case matches --only {args.only!r}")
        return 2
    if args.save:
        os.makedirs(args.save, exist_ok=True)

    print("clock lane PC validation (docs/clock_lane_plan.md)")
    results, failed, scale, C = [], 0, None, None
    for case in sorted(cases, key=lambda c: c.s):     # grouped: reload per scale change
        if case.s != scale:
            try:
                C = load_czdj(case.s)
            except Exception as exc:
                print(f"FAIL cannot import src/app/czdj.py at SCALE={case.s}: {exc}")
                print("     build the DLLs first (tools/fps60/README.md)")
                return 2
            scale = case.s
            print(f"imported czdj (HIRES=1, SCALE={scale})")
        bg = lcd_bg(C, case.di)
        tiles = tile_table(C, case.di, case.s)
        ref, ptexts, perr = render_python(C, case, bg)
        cand, ctexts, cerr = render_contract(case, bg, tiles)
        why = perr or cerr
        diff = 0 if why or ref is None else int(np.count_nonzero(ref != cand))
        if not why and diff and ptexts != ctexts:
            why = ("formatting differs: " +
                   ", ".join(f"{k} {ptexts[k]!r}!={ctexts[k]!r}"
                             for k in ptexts if ptexts[k] != ctexts[k]))
        elif not why and diff:
            why = "layout/stamping differs (strings agree)"
        if why or diff:
            failed += 1
            print(f"FAIL {case.name:<20} s={case.s} diff={diff} {why or ''}".rstrip())
        else:
            print(f"ok   {case.name:<20} s={case.s} "
                  f"pt={ctexts['pt']!r} rt={ctexts['rt']!r} "
                  f"bpm={ctexts['bpm']!r} el={ctexts['el']!r} diff=0")
        if args.save and ref is not None:
            save_png(ref, os.path.join(args.save, f"{case.name}.ref.png"))
            save_png(cand, os.path.join(args.save, f"{case.name}.cand.png"))
        results.append((case, ref, cand, bg, tiles))

    total = len(results)
    model_ok = failed == 0
    print(f"{'PASS' if model_ok else 'FAIL'} plan contract: "
          f"{total - failed}/{total} cases with 0 differing pixels")
    so_ok = True
    if args.so:
        res = run_so(args.so, results)
        if res is None:
            pass                                    # skipped cleanly: exit 0
        else:
            print(f"{'PASS' if res else 'FAIL'} C lane: "
                  f"{'0-pixel-diff vs the Python path' if res else 'see FAIL lines above'}")
            so_ok = res
    return 0 if (model_ok and so_ok) else 1


if __name__ == "__main__":
    sys.exit(main())
