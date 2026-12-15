"""PC timing for the merged draw thread (0.8.64): the same work as a pass, and as a thread.

    python tools/perf/merge_bench.py [orig-ref]

1) pass: median microseconds of one tick's drawing, orig's hd_scroll_draw2 + hd_text_draw + hd_jog_draw +
   hd_panel_draw (what hd_scroll_run2's box and the jog thread's box did, back to back) against new's one
   hd_merge_draw. Same state, re-handed every tick. The PC cannot show the wakeup saving: that is the board.
2) threads: 4 s with the two threads (hd_scroll_run2 + hd_jog_run2) and 4 s with hd_merge_run2, keeping the
   lanes fed from the main thread as the UI does; reports the CPU time the process spent a second (all
   threads) and the boxes drawn a second.
"""
import ctypes as C
import os
import statistics
import sys
import threading
import time

import numpy as np

import scroll_fixture as F
import scroll_build
from jogeq import Deck, lib
from merge_eq import HERE, State, bind, new_tick, old_tick

os.makedirs(os.path.join(HERE, "_b"), exist_ok=True)
SECS = 4.0


def pass_ms(secs, reps=5):
    """median, p95 and max us of one tick: orig's four calls against hd_merge_draw
    (sc_now is GetTickCount on the PC, so the C side's max-pass stat reads whole ms here; the board's
    clock_gettime gives it in us. These numbers come from perf_counter.)"""
    A, B = bind(lib(secs[0])), bind(lib(secs[1]))
    S = State()
    fa, pa = F.fb_pair()
    fb, pb = F.fb_pair()
    stats = (C.c_uint32 * 8)()
    ta, tb = [], []
    for f in range(400):
        now = 100.0 + f / 60.0
        S.hand(A, f, now)
        S.hand(B, f, now)
        t0 = time.perf_counter()
        old_tick(A, fa, pa, now)
        t1 = time.perf_counter()
        new_tick(B, fb, pb, now, stats)
        t2 = time.perf_counter()
        ta.append((t1 - t0) * 1e6)
        tb.append((t2 - t1) * 1e6)
    q = lambda v: (statistics.median(v), sorted(v)[int(len(v) * 0.95)], max(v))
    return q(ta), q(tb)


def threads(orig, new, secs=SECS):
    """(cpu s per s, boxes drawn per s) with the two threads, then with the merged one"""
    out = []
    for path, merged in ((orig, False), (new, True)):
        L = bind(lib(path))
        S = State()
        fb, pb = F.fb_pair()
        sa, jb = (C.c_uint32 * 2)(), (C.c_uint32 * 4)()
        sb = (C.c_uint32 * 8)()
        args = (fb.ctypes.data, fb.strides[0] // 2, 0, 0, F.CW, F.CHH, pb.ctypes.data, pb.strides[0] // 2,
                F.W, F.H)
        L.hd_scroll_start()
        L.hd_jog_start()
        ths = []
        if merged:
            ths.append(threading.Thread(target=L.hd_merge_run2, daemon=True,
                                        args=(-1, 60.0, F.SCALE) + args + (sb,)))
        else:
            ths.append(threading.Thread(target=L.hd_scroll_run2, daemon=True,
                                        args=(-1, 60.0, F.SCALE) + args + (sa,)))
            ths.append(threading.Thread(target=L.hd_jog_run2, daemon=True,
                                        args=(-1, 60.0) + args + (jb,)))
        c0, t0 = time.process_time(), time.monotonic()
        for th in ths:
            th.start()
        n = 0
        while time.monotonic() - t0 < secs:
            n += 1
            S.hand(L, n, 100.0 + n / 60.0)
            time.sleep(1 / 60.0)
        el = time.monotonic() - t0
        cpu = time.process_time() - c0
        L.hd_scroll_stop()
        L.hd_jog_stop()
        for th in ths:
            th.join(1.0)
        drew = sum(sb[0:6:2]) if merged else sa[0] + jb[0] + jb[2]
        out.append((cpu / el, drew / el, n / el, sb))
    return out


def main():
    ref = sys.argv[1] if len(sys.argv) > 1 else "HEAD"
    orig, new = scroll_build.build(ref)
    a, b = pass_ms((orig, new))
    for name, q in (("orig  ", a), ("merged", b)):
        print("pass %s: median %.1f us  p95 %.1f  max %.1f" % (name, q[0], q[1], q[2]))
    print("pass delta %+.1f%% (median)" % ((b[0] / a[0] - 1) * 100))
    two, one = threads(orig, new)
    print("threads: two %.0f%% cpu %.0f boxes/s | merged %.0f%% cpu %.0f boxes/s (ui %0.f frames/s)"
          % (two[0] * 100, two[1], one[0] * 100, one[1], one[2]))
    s = one[3]
    print("merged stats: wave %d, jogs %d, panel %d drawn; max pass %.2f ms; %d passes over 16.6 ms"
          % (s[0], s[2], s[4], s[6] / 1000.0, s[7]))
    print("(the PC's sc_now is GetTickCount: its 1 ms steps make the max pass 0 or 1 ms; the board's"
          " clock reads it in us)")


if __name__ == "__main__":
    main()
