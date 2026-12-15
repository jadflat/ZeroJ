#!/usr/bin/env python3
"""cProfile of one drawbench run: where the per-frame time goes (top functions + call counts).

  python tools/perf/prof_frame.py [--frames 200] [--module czdj]
"""
import argparse
import cProfile
import os
import pstats
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=int, default=200)
    ap.add_argument("--module", default="czdj")
    ap.add_argument("--sort", default="tottime")
    a = ap.parse_args()
    import drawbench as B
    B.HI[0] = True
    sys.path.insert(0, os.path.join(B.STAGE, "app"))
    mod, app = B._setup(a.module)
    B._batch(mod, app, 20)                      # warm: caches filled
    pr = cProfile.Profile()
    pr.enable()
    B._batch(mod, app, a.frames)
    pr.disable()
    st = pstats.Stats(pr)
    st.sort_stats(a.sort).print_stats(35)


if __name__ == "__main__":
    main()
