#!/usr/bin/env python3
"""CZDJ_C_PCLOCK: the panel clock field's formatter and pixels, against the Python they replace.

hd_pclock_set / hd_pclock_off / hd_pclock_text are hd_version 23: the built-in panel's four CDJ clock
fields (pitch, time left, BPM, elapsed) formatted and stamped by the panel draw thread at scale 1, where
twin_text used to queue panel_clock strips every frame. Two checks, both through drawbench's harness:

  1. the formatter: hd_pclock_text at every millisecond of 0..600 s (600001 positions) must give the
     strings twin_text makes -- "+d.dd[%]" / " 0.00", "-" + mmssf(left), "d.dd", mmssf(elapsed) -- for
     several tempos and BPMs, the ff split included (mmssf is the app's own, so this pins C to it);
  2. the pixels: drawbench's pclock_pixels renders hd_pclock_set's box into a panel buffer with
     hd_panel_draw and compares it with panel_clock's _pc_entry / _pc_gap strips (drawbench --pclock).

  python tools/perf/drawbench.py --stage
  python tools/perf/pclock_test.py
"""
import ctypes as C
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
STAGE = os.path.join(ROOT, "stage")
sys.path.insert(0, HERE)
import drawbench as db                                  # noqa: E402  (the same harness: stage, _setup)

FPS = 600.0                                             # seconds swept, 1 ms at a time
# (tempo %, eff_bpm): both formats' corners: 0.00 vs +d.dd, the % at 9.995, big and small BPMs
FMT = ((3.5, 128.4), (0.0, 120.0), (-6.25, 99.5))


def _expect(mod, pos, dur, tempo, bpm):
    """twin_text's four strings for a position, as the panel shows them"""
    left = dur - pos
    pt = f"{tempo:+.2f}" if abs(tempo) > 0.005 else " 0.00"
    if abs(tempo) < 9.995:
        pt += "%"
    return "%s|-%s|%.2f|%s" % (pt, mod.mmssf(left), bpm, mod.mmssf(pos))


def formatter(mod):
    """hd_pclock_text over 0..600 s in 1 ms steps, for every FMT setting: the mismatches"""
    L = mod.hd_lib()
    if L is None or getattr(L, "hd_pclock_text", None) is None or L.hd_version() < 23:
        print("pclock_test: this libczhdmi has no hd_pclock_text (stage it first)")
        return 1
    cd, i, vp = C.c_double, C.c_int, C.c_void_p
    L.hd_pclock_set.argtypes = [i, i, i, vp, vp, vp]
    L.hd_pclock_text.argtypes = [i, cd, vp, i]
    L.hd_pclock_set.restype = None
    L.hd_pclock_text.restype = i
    num = (cd * 8)()
    buf = C.create_string_buffer(64)
    num[4] = num[3] = num[1] = 0.0                        # no loop, standing still: pos is exact
    num[2] = 1000.0                                       # t0
    bg = (C.c_uint16 * 1800)()
    tiles = (C.c_uint16 * (4 * 16 * 9 * 6))()
    bad = n = 0
    for tempo, bpm in FMT:
        num[5] = FPS                                      # the track's length: the whole sweep is inside it
        num[6], num[7] = tempo, bpm
        L.hd_pclock_set(0, 0, 66, bg, tiles, num)
        for ms in range(0, int(FPS * 1000) + 1):
            pos = ms / 1000.0
            num[0] = pos
            L.hd_pclock_set(0, 0, 66, bg, tiles, num)      # a pure store: no drawing, no pixels
            if not L.hd_pclock_text(0, 1000.0, buf, 64):
                print("pclock_test: the lane went off at %.3f" % pos)
                return 1
            got = buf.value.decode()
            want = _expect(mod, pos, FPS, tempo, bpm)
            n += 1
            if got != want:
                bad += 1
                if bad < 6:
                    print("pclock_test: %.3f s tempo %.2f bpm %.2f: C %r, twin_text %r"
                          % (pos, tempo, bpm, got, want))
    L.hd_pclock_set(0, 0, 66, None, None, None)
    print("pclock_test: formatter %d positions, %d mismatches" % (n, bad))
    return bad


def main():
    os.environ["PYTHONUTF8"] = "1"
    dll = os.path.join(STAGE, "app", "bin", "czhdmi.dll" if sys.platform == "win32" else "libczhdmi.so")
    if not os.path.exists(dll):
        db.stage()
    sys.path.insert(0, os.path.join(STAGE, "app"))
    db.HI[0] = True                                       # the HIRES path: the one the lane lives in
    mod, app = db._setup("czdj")
    bad = formatter(mod)
    bad += db.pclock_pixels(mod, app)
    bad += db.pclock_armed(mod, app)
    if bad:
        print("pclock_test: FAIL: %d mismatches" % bad)
        sys.exit(1)


if __name__ == "__main__":
    main()
