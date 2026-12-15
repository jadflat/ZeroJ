#!/usr/bin/env python3
"""_c_jog/_c_wave wrapper-prep timing (czdj.py), staged bench app: median ns/call.

Run twice, switch off then on (the switch is read at import):
  python tools/perf/drawbench.py --stage
  python tools/perf/jogwave_test.py
  $env:CZDJ_C_JOGWAVE=1; python tools/perf/jogwave_test.py
Prints a frame hash after fixed calls so the two runs can be compared by eye.
Pixel identity itself is drawbench --all / --all --panel with the switch on.
"""
import hashlib
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def med(fn, reps=7):
    ts = []
    for _ in range(reps):
        t0 = time.perf_counter()
        fn()
        ts.append((time.perf_counter() - t0) * 1e6)
    return statistics.median(ts)


def main():
    import drawbench as B
    B.HI[0] = True
    sys.path.insert(0, os.path.join(B.STAGE, "app"))
    mod, app = B._setup("czdj")
    sigs = []
    B._batch(mod, app, 20, sigs)                 # warm: pointer caches filled
    h_pre = hashlib.sha256(repr(sigs).encode()).hexdigest()[:16]
    # stub the C draws: what remains is the wrappers' Python prep, timed below
    for name in ("cmix_jog", "cmix_wave_x"):
        try:
            setattr(mod.CMIX, name, lambda *a: None)
        except Exception as e:
            print("cannot stub %s: %r" % (name, e))
    d = app.decks[0]
    fr = app.draw_mix()
    st = app._jog_quick(d)
    N = 20000

    def jogs():
        for _ in range(N):
            app.jst[0] = st
            app._c_jog(fr, d, 10, 10, None)

    def waves():
        for _ in range(N):
            app._c_wave(fr, d, 100)

    print("switch CZDJ_C_JOGWAVE=%s" % os.environ.get("CZDJ_C_JOGWAVE", "0"))
    print("_c_jog  %.0f ns/call" % (med(jogs) / N * 1000))
    print("_c_wave %.0f ns/call" % (med(waves) / N * 1000))
    print("warm-draw sigs sha256[:16] (must match on/off):", h_pre)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
