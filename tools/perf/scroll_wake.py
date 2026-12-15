"""wakeups that do work: hd_scroll_run2's ticks that drew, a second at a time.

    python tools/perf/scroll_wake.py [--orig HEAD~1]

Runs the real wave thread (one long C call, as Scroller starts it) for both libraries, with a deck playing
(the UI hands a new position 60 times a second, as scroll_lanes does) and with one standing still, and
reports the ticks that drew (stats[0]) and their mean draw time (stats[1]). A tick that draws nothing also
sleeps 20 ms instead of the frame, so the thread's wakeups follow the draws.
"""
import argparse
import ctypes as C
import threading
import time

import scroll_fixture as F
from scroll_build import build


def measure(path, play, secs=2.0):
    lib = F.Lib(path)
    stats = (C.c_uint32 * 2)()
    refs = F.lane_arrays(5)
    v = F.lane_box(0)
    fb, pfb = F.fb_pair()
    lib.set(0, v, F.lane_data(10.0, 1.0 if play else 0.0, 0.0, 20.0, 24.0), refs)
    t0 = time.monotonic()
    th = threading.Thread(target=lib.L.hd_scroll_run2, args=lib.run_args(fb, pfb, stats), daemon=True)
    th.start()
    n = 0
    while time.monotonic() - t0 < secs:
        time.sleep(1 / 60.0)
        if play:                                  # the UI frame hands the position over
            n += 1
            lib.set(0, v, F.lane_data(10.0 + n / 60.0, 1.0, time.monotonic(), 20.0, 24.0), refs)
    el = time.monotonic() - t0
    lib.L.hd_scroll_stop()
    th.join(1.0)
    return stats[0] / el, 0.0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--orig", default="HEAD~1",
                    help="git ref of the original czhdmi.c (HEAD~1 once the change is committed)")
    a = ap.parse_args()
    orig, new = build(a.orig)
    for name, path in (("orig", orig), ("new", new)):
        for play in (True, False):
            ticks, ms = measure(path, play)
            print(f"{name:>5} {'playing' if play else 'still  '}: {ticks:5.1f} ticks drew/s")
