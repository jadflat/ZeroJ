#!/usr/bin/env python3
"""Pixel-compare two ZeroJ shots.

Usage: diff.py A.png B.png [--tolerance N] [--max-pixels N] [--max-ratio R]

Exit 0 when the images match within the limits, 1 when they differ, 2 on a
size/format mismatch.  Defaults are exact (tolerance 0, 0 differing pixels).
"""
import argparse
import sys

import numpy as np
from PIL import Image


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("a")
    ap.add_argument("b")
    ap.add_argument("--tolerance", type=int, default=0,
                    help="largest per-channel difference still counted as equal")
    ap.add_argument("--max-pixels", type=int, default=0,
                    help="allowed differing pixels")
    ap.add_argument("--max-ratio", type=float, default=None,
                    help="allowed differing fraction of all pixels (overrides --max-pixels)")
    args = ap.parse_args()

    try:
        ia = Image.open(args.a).convert("RGB")
        ib = Image.open(args.b).convert("RGB")
    except OSError as exc:
        print(f"SIZE/OPEN {args.a} vs {args.b}: {exc}")
        return 2
    if ia.size != ib.size:
        print(f"SIZE {ia.size} != {ib.size}")
        return 2
    a = np.asarray(ia, dtype=np.int16)
    b = np.asarray(ib, dtype=np.int16)
    d = np.abs(a - b)
    if args.tolerance:
        mask = d.max(axis=2) > args.tolerance
    else:
        mask = d.any(axis=2)
    px = int(mask.sum())
    total = mask.size
    worst = int(d.max()) if total else 0
    ratio = px / total if total else 0.0
    limit = args.max_pixels
    if args.max_ratio is not None:
        limit = int(args.max_ratio * total)
    ok = px <= limit
    print(f"{args.a} vs {args.b}: diff_pixels {px}/{total} ({ratio * 100:.3f}%) "
          f"max {worst} tolerance {args.tolerance} limit {limit} "
          f"{'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
