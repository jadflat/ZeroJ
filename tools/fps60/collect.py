#!/usr/bin/env python3
"""Collect fps60 matrix results (stats.json) into one CSV / Markdown table.

Usage: collect.py ROOT [ROOT ...] [--csv PATH] [--md PATH] [--label NAME]

A ROOT is a matrix output directory (children are run dirs with stats.json) or a
single run dir. A run label's name is repeated once per root, in order, so the
same matrix run three times shows r1/r2/r3.
"""
import argparse
import glob
import json
import os
import statistics
import sys


def found(root):
    if os.path.isfile(os.path.join(root, "stats.json")):
        return [root]
    return sorted(os.path.dirname(p) for p in glob.glob(os.path.join(root, "*", "stats.json")))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("roots", nargs="+")
    ap.add_argument("--csv")
    ap.add_argument("--md")
    ap.add_argument("--label", default="run")
    args = ap.parse_args()

    rows = []
    for root in args.roots:
        for d in found(root):
            try:
                with open(os.path.join(d, "stats.json"), encoding="utf-8") as f:
                    s = json.load(f)
            except (OSError, ValueError) as exc:
                print(f"skip {d}: {exc}", file=sys.stderr)
                continue
            rows.append({
                "source": os.path.basename(os.path.normpath(root)),
                "run": os.path.basename(os.path.normpath(d)),
                "pass": bool(s.get("pass")),
                "frame_ms": s.get("frame_ms"),
                "show_ms": s.get("show_ms"),
                "fps_busy": s.get("fps_busy"),
                "fps_late": s.get("fps_late"),
                "cpu_pct": s.get("cpu_pct"),
            })

    cols = ["source", "run", "pass", "frame_ms", "show_ms", "fps_busy", "fps_late", "cpu_pct"]
    if args.csv:
        with open(args.csv, "w", encoding="utf-8") as f:
            f.write(",".join(cols) + "\n")
            for r in rows:
                f.write(",".join(str(r[c]) for c in cols) + "\n")

    # one row per run name: each metric as r1/r2/r3..., plus a median over the roots
    names = sorted({r["run"] for r in rows})
    lines = [f"| {args.label} | frame ms (repeats) | show ms | fps busy | late | CPU | pass |",
             "|---|---|---|---|---|---|---|"]
    for name in names:
        group = [r for r in rows if r["run"] == name]
        def rep(key, fmt="{:.2f}"):
            return "/".join("-" if r[key] is None else fmt.format(r[key]) for r in group)
        def med(key):
            v = [r[key] for r in group if r[key] is not None]
            return "-" if not v else "{:.2f}".format(statistics.median(v))
        lines.append(f"| {name} | {rep('frame_ms')} (med {med('frame_ms')}) | {rep('show_ms')} | "
                     f"{rep('fps_busy')} | {rep('fps_late', '{:.0f}')} | {rep('cpu_pct', '{:.0f}')}% | "
                     f"{'PASS' if all(r['pass'] for r in group) else 'FAIL'} |")
    text = "\n".join(lines) + "\n"
    print(text)
    if args.md:
        with open(args.md, "w", encoding="utf-8") as f:
            f.write(text)
    return 0 if rows and all(r["pass"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
