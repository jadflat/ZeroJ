#!/usr/bin/env python3
"""w73a: _dm_strip C_DMLO (hd_dm_lo, czhdmi v20) vs the Python _dm_cell fill.
Random texts/colours/cols/clear/gap/want_hi through _dm_strip in two subprocesses
(switch off / CZDJ_C_DMLO=1): lo, hi and PIL bytes hashed, must match. Then interleaved
in-process timing of _dm_strip rebuilds (lo-only and with hi).

  python tools/perf/drawbench.py --stage
  python tools/perf/dmlo_eq.py
"""
import hashlib
import os
import statistics
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import drawbench as B
import numpy as np

CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-.:%+ /é€~"


def run_cases(mod, seed=73, n=3000):
    rng = np.random.default_rng(seed)
    h = hashlib.sha256()
    for _ in range(n):
        ln = int(rng.integers(0, 26))
        text = "".join(CHARS[int(i)] for i in rng.integers(0, len(CHARS), ln))
        cols = int(rng.integers(1, 25))
        col = tuple(int(v) for v in rng.integers(0, 256, 3))
        clear = bool(rng.random() < 0.3)
        gap = None if clear or rng.random() < 0.5 else tuple(int(v) for v in rng.integers(0, 256, 3))
        want_hi = bool(rng.random() < 0.5)
        im, hi, lo, _ptr = mod._dm_strip(text, cols, col, clear, gap, want_hi)
        h.update(lo.tobytes())
        h.update(im.tobytes())
        h.update(hi.tobytes() if hi is not None else b"-")
    return h.hexdigest()


def child():
    B.HI[0] = True
    sys.path.insert(0, os.path.join(B.STAGE, "app"))
    mod, app = B._setup("czdj")
    print(run_cases(mod))


def main():
    hashes = {}
    for name, on in (("off", "0"), ("on", "1")):
        env = dict(os.environ, CZDJ_C_DMLO=on)
        out = subprocess.run([sys.executable, os.path.abspath(__file__), "--child"],
                             capture_output=True, text=True, env=env, check=True)
        hashes[name] = out.stdout.strip().splitlines()[-1]
    bad = 0 if hashes["off"] == hashes["on"] else 1
    print(f"dmlo_eq: 3000 cases hash off={hashes['off'][:16]} on={hashes['on'][:16]} mismatches {bad}")

    B.HI[0] = True
    sys.path.insert(0, os.path.join(B.STAGE, "app"))
    mod, app = B._setup("czdj")

    def timed(on, text, cols, want_hi, reps=2000):
        mod.C_DMLO = on
        mod._dm_strip(text, cols, (200, 180, 60), False, None, want_hi)     # resolve/warm
        t0 = time.perf_counter()
        for _ in range(reps):
            mod._dm_strip(text, cols, (200, 180, 60), False, None, want_hi)
        return (time.perf_counter() - t0) * 1e6 / reps

    for (text, cols, hi_) in (("12:34:56", 18, False), ("12:34", 2, False), ("12:34:56", 18, True)):
        offs, ons = [], []
        for r in range(7):
            (ons if r % 2 else offs).append(timed(r % 2 == 1, text, cols, hi_))
        print(f"_dm_strip cols={cols} want_hi={hi_}  off {statistics.median(offs):.2f} us  on {statistics.median(ons):.2f} us")
    return bad


if __name__ == "__main__":
    if "--child" in sys.argv:
        child()
    else:
        sys.exit(main())
