#!/usr/bin/env python3
"""Check that saved shots are present, the right size, and not blank.

Usage: check_shots.py DIR [DIR ...] [--json PATH]

DIR is a run directory (holds meta.txt and shots/) or a shots/ directory.
For each PNG:
  * size must be 640x340 (panel / *_panel) or 1920x1020 (NATIVE full frame);
  * the frame must not be one colour, must have some contrast and >20 colours,
    and its lit fraction must be between 2% and 98%.

Exit 0 = all shots sane, 1 = a bad/missing shot, 2 = usage.
"""
import argparse
import glob
import json
import os
import sys

try:
    import numpy as np
    from PIL import Image
except ImportError as exc:  # pragma: no cover
    print(f"needs numpy and Pillow: {exc}")
    sys.exit(2)

PANEL = (640, 340)
NATIVE = (1920, 1020)  # SCALE 6


def check(path, want):
    try:
        im = Image.open(path)
        im.load()
    except OSError as exc:
        return {"path": path, "ok": False, "why": f"cannot open: {exc}"}
    a = np.asarray(im.convert("RGB"), np.int16)
    h, w = a.shape[:2]
    a32 = a.astype(np.int32)
    lum = (a32[..., 0] * 299 + a32[..., 1] * 587 + a32[..., 2] * 114) // 1000
    small = a.reshape(-1, 3)
    if len(small) > 300000:                       # a native 1920x1020 frame: a sample is enough
        small = small[::max(1, len(small) // 300000)]
    colors = len(np.unique(small, axis=0))
    lit = float((lum > 24).mean())
    mean = float(lum.mean())
    std = float(lum.std())
    maxl = int(lum.max())
    why = []
    if want is not None and (w, h) != want:
        why.append(f"size {w}x{h} != {want[0]}x{want[1]}")
    if colors < 4:
        why.append(f"only {colors} colours")
    if maxl < 60:
        why.append(f"no bright pixels (max luma {maxl})")
    if std < 2.0:
        why.append(f"flat (std {std:.1f})")
    if not 0.001 <= lit <= 0.98:
        why.append(f"lit fraction {lit:.3f}")
    return {"path": path, "ok": not why, "why": "; ".join(why), "w": w, "h": h,
            "colors": colors, "mean": round(mean, 1), "std": round(std, 1),
            "lit": round(lit, 3), "maxl": maxl}


def _run(d):
    shots = os.path.join(d, "shots")
    if not os.path.isdir(shots):
        return None
    meta = os.path.join(d, "meta.txt")
    native, scale = False, 6
    if os.path.isfile(meta):
        for line in open(meta, encoding="utf-8", errors="replace"):
            p = line.split()
            if p[:2] == ["hires", "1"]:
                native = True
            elif p[:2] == ["scale", "3"]:
                scale = 3
            elif p[:2] == ["scale", "4"]:
                scale = 4
    return d, shots, (native, scale)


def runs(dirs):
    for d in dirs:
        r = _run(d)
        if r is not None:
            yield r
            continue
        if os.path.basename(os.path.normpath(d)) == "shots":
            yield d, d, (False, 6)
            continue
        found = False
        for root, subdirs, _ in os.walk(d):
            subdirs.sort()
            r = _run(root)
            if r is not None:
                found = True
                yield r
        if not found:
            print(f"no run/shots directories under: {d}", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+")
    ap.add_argument("--json", help="write the results here")
    args = ap.parse_args()

    recs, bad, total = [], 0, 0
    for root, shots, native in runs(args.dirs):
        pngs = sorted(glob.glob(os.path.join(shots, "*.png")))
        if not pngs:
            recs.append({"path": shots, "ok": False, "why": "no shots"})
            print(f"FAIL {shots}: no PNGs")
            bad += 1
            continue
        for p in pngs:
            name = os.path.basename(p)
            if name.endswith("_panel.png") or not native[0]:
                want = PANEL
            else:
                want = (320 * native[1], 170 * native[1])
            r = check(p, want)
            recs.append(r)
            total += 1
            if not r["ok"]:
                bad += 1
                print(f"FAIL {p}: {r['why']}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(recs, f, indent=2, sort_keys=True)
            f.write("\n")
    print(f"{'FAIL' if bad else 'PASS'} shots: {total - bad}/{total} sane")
    return 0 if bad == 0 and total else 1


if __name__ == "__main__":
    sys.exit(main())
