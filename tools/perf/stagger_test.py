"""0.8.67: CZDJ_STAGGER, the draw threads' phase after the vertical sync, with no board.

    python tools/perf/stagger_test.py

  - the env's parsing: "4,8" -> (4, 8), one number -> the scroller's, junk -> unset (today's pacing)
  - the clamp: every offset lands in 0..12 ms, in Python and in hd_stagger_set alike
  - an older czhdmi (hd_version < 17) or a library without hd_stagger_set: apply_stagger is a no-op
  - the loop's arithmetic: with the hold the threads start off ms after the sync, still one pass per sync
    (never a frame skipped), and a pass that has no room left in the frame drops the hold instead
  - what the switch costs (once, at startup)
Builds the PC czhdmi (scroll_build) to check the exported setter / getter.
"""
import ctypes as C
import os
import random
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "stage", "app") if os.path.isdir(os.path.join(ROOT, "stage", "app"))
                else os.path.join(ROOT, "src", "app"))
import czdj as Z                                       # noqa: E402  (needs the staged DLLs)
import scroll_build                                    # noqa: E402

PERIOD = 1.0 / 60.0
FIT = 0.015                                            # sc_stag_wait's room test (15 ms of a 16.67 ms frame)
FAIL = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'} {name}{': ' + detail if detail else ''}")
    if not ok:
        FAIL.append(name)


def test_parse():
    cases = [("4,8", (4, 8)), (" 4 , 8 ", (4, 8)), ("8", (0, 8)), ("0,0", (0, 0)),
             ("-3,20", (0, 12)), ("12", (0, 12)), ("0,4", (0, 4)), ("", None), ("  ", None),
             ("x", None), ("4.5,8", None), ("4,8,9", None), ("4,", None), (",4", None)]
    for s, want in cases:
        got = Z.parse_stagger(s)
        check(f"{s!r} -> {got}", got == want, f"wanted {want}")


def test_apply():
    rec = []

    class Lib:
        def __init__(self, ver, have=True):
            if have:
                self.hd_stagger_set = lambda a, b: rec.append((a, b))
            self.hd_version = lambda: ver

    old = os.environ.get("CZDJ_STAGGER")
    try:
        os.environ["CZDJ_STAGGER"] = "4,8"
        check("hd_version 17: applied", Z.apply_stagger(Lib(17)) == (4, 8) and rec == [(4, 8)], str(rec))
        rec.clear()
        check("hd_version 16: ignored", Z.apply_stagger(Lib(16)) is None and not rec)
        check("no setter: ignored", Z.apply_stagger(Lib(17, have=False)) is None)
        os.environ["CZDJ_STAGGER"] = "x"
        check("junk: not applied", Z.apply_stagger(Lib(17)) is None and not rec)
        os.environ.pop("CZDJ_STAGGER")
        check("unset: not applied", Z.apply_stagger(Lib(17)) is None and not rec)
    finally:
        os.environ.pop("CZDJ_STAGGER", None)
        if old is not None:
            os.environ["CZDJ_STAGGER"] = old


def test_lib():
    L = C.CDLL(os.path.join(HERE, ".build", "new.dll"))
    L.hd_version.restype = L.hd_stagger_get.restype = C.c_int32
    L.hd_stagger_set.argtypes = [C.c_int32, C.c_int32]
    L.hd_stagger_set.restype = None
    check("hd_version 17+", L.hd_version() >= 17, str(L.hd_version()))   # 18 once w68-2 is merged too
    check("default 0,0", (L.hd_stagger_get(0), L.hd_stagger_get(1)) == (0, 0))
    L.hd_stagger_set(4, 8)
    check("4,8", (L.hd_stagger_get(0), L.hd_stagger_get(1)) == (4, 8))
    L.hd_stagger_set(99, -5)
    check("clamped in C: (99,-5) -> 12,0", (L.hd_stagger_get(0), L.hd_stagger_get(1)) == (12, 0))
    L.hd_stagger_set(0, 0)


def hold(off, work, long_work=0.0, long_every=0, long_at=0):
    """sc_stag_wait's rule, and the pass it starts: (seconds of hold, the pass's work)"""
    w = long_work if long_every and long_at % long_every == 0 else work
    return (0.0 if work + off > FIT else off), w


def test_loop():
    """one pass per sync, the phase at off, and a heavy pass that drops the hold rather than a frame"""
    rnd = random.Random(4)
    off, work = 0.008, 0.006
    starts, skipped = [], 0
    t0 = 1000.0
    for i in range(600):
        v = t0 + i * PERIOD + rnd.uniform(-0.0002, 0.0002)     # the sync's stamp, jittered
        h, w = hold(off, work)
        wake = v + rnd.uniform(0.0, 0.0003)                    # the ioctl's return
        s = max(v + h, wake)
        if s + w > v + PERIOD:
            skipped += 1
        starts.append((s, v))
    ph = [(s - v) * 1000.0 for s, v in starts]
    gaps = [(starts[i][0] - starts[i - 1][0]) * 1000.0 for i in range(1, len(starts))]
    print(f"  phase {min(ph):.3f}..{max(ph):.3f} ms, gaps {min(gaps):.3f}..{max(gaps):.3f} ms")
    check("one pass per sync, no frame skipped", skipped == 0)
    check("the phase is the offset", 8.0 <= min(ph) and max(ph) <= 8.4)
    check("16.7 ms apart", abs(statistics.mean(gaps) - PERIOD * 1000.0) < 0.02,
          f"mean {statistics.mean(gaps):.4f} ms")
    # a pass of 14 ms has only 2.7 ms of frame left: a 4 ms hold would skip it, so it is dropped
    h, w = hold(0.004, 0.014)
    check("no room: the hold is dropped", h == 0.0)
    h, w = hold(0.004, 0.011)
    check("room: the hold is taken", h == 0.004)


def test_bench():
    n, runs = 20000, 5
    t0 = time.perf_counter()
    for _ in range(n):
        Z.parse_stagger("4,8")
    a = (time.perf_counter() - t0) / n
    print(f"  parse_stagger: {a * 1e9:.0f} ns per call (once, at startup)")
    check("the switch's parse is under 10 us", a < 1e-5)


if __name__ == "__main__":
    scroll_build.build(None)                       # .build/new.dll: the working tree's czhdmi
    print("the env's parsing:")
    test_parse()
    print("the switch:")
    test_apply()
    print("the library:")
    test_lib()
    print("the loop's arithmetic:")
    test_loop()
    print("what it costs:")
    test_bench()
    print("FAIL: " + ", ".join(FAIL) if FAIL else "all passed")
    sys.exit(1 if FAIL else 0)
