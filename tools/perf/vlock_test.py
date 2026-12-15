"""0.8.65: CZDJ_VLOCK, the frame's start on the display's vertical sync, with no board.

    python tools/perf/vlock_test.py             # the slot arithmetic on a fake sync (59.94 / 60.02 Hz, jitter),
                                               # late frames, the stale fallback, and what the loop pays for it
    python tools/perf/vlock_test.py --bench N   # more iterations in the timing

The fake sync is a 60-ish Hz clock whose returns are stamped with jitter, as hd_vsync_time reports them;
the loop's due arithmetic below is czdj.main's (the grid, the slot, the 0.5 ms late drop). Checks:
  - the frame's start stays at the offset from the sync (its phase against the true grid, and its spread)
  - a frame that runs long drops its slot (the next start is two periods on, never in the past)
  - with no sync for past 100 ms the due time is today's grid, bit for bit
  - make_vlock is off when the env is unset, and with an old czhdmi (hd_version < 16)
Builds the PC czhdmi (scroll_build) to check the exported getter, and times the loop's added lines.
"""
import argparse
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

RATE = 60.0
LATE = Z.LATE_YIELD
FAIL = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'} {name}{': ' + detail if detail else ''}")
    if not ok:
        FAIL.append(name)


def sync_clock(fps, jitter_ms, seed=1):
    """vsync_at(now): the last return not after now, its stamp jittered by up to jitter_ms either way"""
    period = 1.0 / fps
    t0 = 1000.0
    rnd = random.Random(seed)
    jit = [rnd.uniform(-jitter_ms, jitter_ms) * 0.001 for _ in range(512)]

    def at(now):
        k = int((now - t0) // period)
        return 0.0 if k < 0 else t0 + k * period + jit[k % len(jit)]
    return t0, period, at


def sim(fps, jitter_ms, off, work, frames=600, long_every=0, long_work=0.0, seed=1):
    """the loop: grid due, the slot override, the late drop; returns per frame (start, phase, gap, late)"""
    t0, period, at = sync_clock(fps, jitter_ms, seed)
    holder = [t0 + 0.01]                               # now, read by the getter as the loop would
    vl = Z.VLock(lambda: at(holder[0]), off)
    rnd = random.Random(seed + 1)
    now, due, prev = holder[0], holder[0], None
    rows, dropped = [], 0
    for i in range(frames):
        holder[0] = now
        due = due + 1.0 / RATE
        slot = vl.slot(now, RATE)
        if slot is not None:
            due = slot
        late = due < now + LATE
        if late:
            due = now + LATE
            dropped += 1
        start = due + rnd.uniform(0.0, 0.0003)         # the key poll's wake
        w = long_work if long_every and i % long_every == long_every - 1 else work
        rows.append((start, ((start - t0) % period) * 1000.0,
                     None if prev is None else (start - prev) * 1000.0, late))
        prev = start
        now = start + w
    return rows, dropped, period


def grid_sim(fps, work, frames=600, seed=1):
    """today's loop, same now sequence: (start, phase, late)"""
    t0 = 1000.0
    period = 1.0 / fps
    rnd = random.Random(seed + 1)
    now, due, prev = t0 + 0.01, t0 + 0.01, None
    rows = []
    for i in range(frames):
        due = due + 1.0 / RATE
        late = due < now + LATE
        if late:
            due = now + LATE
        start = due + rnd.uniform(0.0, 0.0003)
        rows.append((start, ((start - t0) % period) * 1000.0, late))
        now = start + work
    return rows, period


def spread(rows):
    ph = [r[1] for r in rows]
    return min(ph), max(ph), statistics.pstdev(ph)


def test_syncs(off_ms):
    off = off_ms * 0.001
    for fps in (59.94, 60.02):
        rows, dropped, period = sim(fps, 0.3, off, 0.0075)
        lo, hi, sd = spread(rows)
        print(f"  {fps} Hz, jitter +-0.3 ms, off {off_ms} ms: phase {lo:.2f}..{hi:.2f} ms "
              f"(sd {sd:.3f}), dropped {dropped}")
        check(f"{fps} Hz: the start stays at the offset", abs((lo + hi) / 2 - off_ms) < 0.6 and hi - lo < 2.5)
        base, _ = grid_sim(fps, 0.0075)
        glo, ghi, gsd = spread(base)
        print(f"    today's grid, same clock: phase {glo:.2f}..{ghi:.2f} ms (sd {gsd:.3f})")
        gaps = [r[2] for r in rows[2:]]
        check(f"{fps} Hz: 16.7 ms apart, no drift", abs(statistics.mean(gaps) - 1000.0 / fps) < 0.05,
              f"mean gap {statistics.mean(gaps):.4f} ms")


def test_late(off_ms):
    off = off_ms * 0.001
    rows, dropped, period = sim(59.94, 0.2, off, 0.0075, frames=300, long_every=7, long_work=0.019)
    nlong = 300 // 7
    gaps = [r[2] for r in rows if r[2] is not None]
    two = [g for g in gaps if g > 1.5 * period * 1000]
    check("a late frame drops its slot (no catch-up)", len(two) == nlong,
          f"{len(two)} two-period gaps of {nlong} long frames, max {max(gaps):.1f} ms")
    check("a slot is never in the past", min(gaps) > LATE * 1000 * 0.99, f"min gap {min(gaps):.3f} ms")
    mx = max(abs(r[1] - off_ms) for r in rows)
    check("the phase holds through the drops", mx < 2.5, f"max |phase - off| {mx:.2f} ms")
    v = 1000.0                                         # a slot 0.2 ms away is a late frame, as today
    slot = Z.VLock(lambda: v, off).slot(v + 0.003 - 0.0002, RATE)
    check("a slot within LATE_YIELD: now + 0.5 ms", slot is not None and slot - (v + 0.0028) < LATE + 1e-9,
          f"slot at now + {(slot - (v + 0.0028)) * 1000:.3f} ms")


def test_stale(off_ms):
    """the sync stops; after 100 ms the due time must be today's grid exactly"""
    off = off_ms * 0.001
    t0, period, at = sync_clock(60.0, 0.0)
    holder = [t0 + 0.05]
    vl = Z.VLock(lambda: at(holder[0]), off)
    frozen = at(holder[0])
    vl.get = lambda: frozen                            # the draw threads stopped: no newer return
    now = holder[0]
    due = now
    while now - frozen < 0.099:                        # still fresh: slots
        due = vl.slot(now, RATE)
        now += 0.02
    check("a fresh sync is used", due is not None)
    now = frozen + 0.1 + 0.001
    check("a sync older than 100 ms is not", vl.slot(now, RATE) is None, f"age {now - frozen:.3f} s")
    # both loops from the same state, step by step
    due_a = due_b = frozen
    now = frozen + 0.2
    bad = 0
    for i in range(400):
        slot = vl.slot(now, RATE)
        a = due_a + 1.0 / RATE
        if slot is not None:
            a = slot
        a = now + LATE if a < now + LATE else a
        b = due_b + 1.0 / RATE
        b = now + LATE if b < now + LATE else b
        bad += a != b
        due_a, due_b = a, b
        now = a + 0.0075
    check("stale: the grid takes over bit for bit", bad == 0, f"{bad} of 400 frames differed")


def test_off():
    old = os.environ.pop("CZDJ_VLOCK", None)
    try:
        check("unset: no VLock", Z.make_vlock(None) is None and Z.make_vlock(FakeScreen(None)) is None)
        scr = FakeScreen(15)
        os.environ["CZDJ_VLOCK"] = "3"
        check("hd_version < 16: no VLock", Z.make_vlock(scr) is None)
        scr = FakeScreen(16)
        vl = Z.make_vlock(scr)
        check("hd_version 16: 3 ms", vl is not None and abs(vl.off - 0.003) < 1e-12)
        os.environ["CZDJ_VLOCK"] = ""
        check("empty: no VLock", Z.make_vlock(scr) is None)
        os.environ["CZDJ_VLOCK"] = "x"
        check("junk: no VLock", Z.make_vlock(scr) is None)
        check("rate 0 (CZDJ_FPS=0) keeps the 1 ms yield", Z.VLock(lambda: time.monotonic(), 0.003).slot(1e9, 0) is None)
    finally:
        os.environ.pop("CZDJ_VLOCK", None)
        if old is not None:
            os.environ["CZDJ_VLOCK"] = old


class FakeScreen:
    def __init__(self, ver):
        L = C.CDLL(os.path.join(HERE, ".build", "new.dll"))
        L.hd_vsync_time.restype = C.c_double
        self.scroll = type("S", (), {"L": _FakeLib(L, ver)})


class _FakeLib:
    def __init__(self, L, ver):
        self._L, self._v = L, ver
        self.hd_vsync_time = L.hd_vsync_time

    def hd_version(self):
        return self._v


def test_lib():
    L = C.CDLL(os.path.join(HERE, ".build", "new.dll"))
    L.hd_vsync_time.restype = C.c_double
    check("hd_version 16+", L.hd_version() >= 16, str(L.hd_version()))   # later libraries keep hd_vsync_time
    check("hd_vsync_time: 0 before a sync", L.hd_vsync_time() == 0.0)
    n, runs = 20000, 7
    med = statistics.median(_time(lambda: L.hd_vsync_time(), n) for _ in range(runs))
    print(f"  the C getter, one call: {med:.0f} ns (median of {runs} x {n})")
    return med


def _time(fn, n):
    t0 = time.perf_counter()
    for _ in range(n):
        fn()
    return (time.perf_counter() - t0) / n * 1e9


def test_bench(n, cget):
    get = lambda: 100.0 - 0.005                     # a fresh sync for every call
    vl = Z.VLock(get, 0.003)
    now = 100.0
    runs = 7
    def off_loop():
        due = now
        for _ in range(n):
            due = due + 1.0 / RATE
            if due < now + LATE:
                due = now + LATE
    def on_loop():
        due = now
        for _ in range(n):
            due = due + 1.0 / RATE
            slot = vl.slot(now, RATE)
            if slot is not None:
                due = slot
            if due < now + LATE:
                due = now + LATE
    a = statistics.median(_time(off_loop, 1) / n for _ in range(runs))
    b = statistics.median(_time(on_loop, 1) / n for _ in range(runs))
    print(f"  the loop's due lines: {a:.0f} ns unset, {b:.0f} ns with CZDJ_VLOCK (median of {runs})")
    print(f"    +{b - a:.0f} ns of Python, {cget:.0f} ns of ctypes, on a 16 667 000 ns frame "
          f"({(b - a + cget) / 16667.0:.4f} %)")
    check("the slot arithmetic is under 1 us a frame", b - a < 1000, f"{b - a:.0f} ns")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench", type=int, default=100000, help="iterations of the loop's due lines")
    ap.add_argument("--off", type=float, default=3.0, help="CZDJ_VLOCK's offset, ms")
    a = ap.parse_args()
    scroll_build.build(None)                         # .build/new.dll: the working tree's czhdmi
    print(f"VLock: offset {a.off} ms, LATE_YIELD {LATE * 1000:.2f} ms")
    print("the sync a fake clock hands the loop:")
    test_syncs(a.off)
    print("late frames:")
    test_late(a.off)
    print("stale sync (fallback):")
    test_stale(a.off)
    print("the switch:")
    test_off()
    print("the library:")
    cget = test_lib()
    print("what it costs:")
    test_bench(a.bench, cget)
    print("FAIL: " + ", ".join(FAIL) if FAIL else "all passed")
    sys.exit(1 if FAIL else 0)
