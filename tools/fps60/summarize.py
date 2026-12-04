#!/usr/bin/env python3
"""Collect stats.json files from a matrix run into summary.csv and summary.md.

Usage: summarize.py ROOT
"""
import csv
import json
import os
import sys


def read_meta(path):
    d = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                k, _, v = line.strip().partition(" ")
                d[k] = v
    except OSError:
        pass
    return d


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    rows = []
    for name in sorted(os.listdir(root)):
        d = os.path.join(root, name)
        sj = os.path.join(d, "stats.json")
        if not os.path.isfile(sj):
            continue
        with open(sj, encoding="utf-8") as f:
            s = json.load(f)
        m = read_meta(os.path.join(d, "meta.txt"))
        rows.append({
            "run": name,
            "hires": m.get("hires", "?"),
            "view": m.get("view", "?"),
            "inline": m.get("inline", "?"),
            "frame_ms": s.get("frame_ms"),
            "show_ms": s.get("show_ms"),
            "fps_busy": s.get("fps_busy"),
            "fps_late": s.get("fps_late"),
            "cpu_pct": s.get("cpu_pct"),
            "scroll_ms": s.get("scroll_ms"),
            "jog_ms": s.get("jog_ms"),
            "panel_ms": s.get("panel_ms"),
            "audio_late": s.get("audio_late"),
            "pass": "PASS" if s.get("pass") else "FAIL",
            "problems": "; ".join(s.get("problems") or []),
        })

    fields = ["run", "hires", "view", "inline", "frame_ms", "show_ms", "fps_busy",
              "fps_late", "cpu_pct", "scroll_ms", "jog_ms", "panel_ms",
              "audio_late", "pass", "problems"]
    with open(os.path.join(root, "summary.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)

    def fmt(v):
        if v is None:
            return "-"
        return f"{v:.2f}" if isinstance(v, float) else str(v)

    lines = [
        "# PC baseline matrix",
        "",
        "| run | HIRES | view | inline | frame ms | show ms | fps busy | late | CPU | scroll ms | jog ms | panel ms | result |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['run']} | {r['hires']} | {r['view']} | {r['inline']} | "
            f"{fmt(r['frame_ms'])} | {fmt(r['show_ms'])} | {fmt(r['fps_busy'])} | "
            f"{fmt(r['fps_late'])} | {fmt(r['cpu_pct'])}% | {fmt(r['scroll_ms'])} | "
            f"{fmt(r['jog_ms'])} | {fmt(r['panel_ms'])} | {r['pass']} |"
        )
    bad = [r for r in rows if r["pass"] != "PASS"]
    lines += ["", f"{len(rows) - len(bad)}/{len(rows)} PASS"]
    if bad:
        lines += ["", "Failures:"]
        lines += [f"- {r['run']}: {r['problems']}" for r in bad]
    with open(os.path.join(root, "summary.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0 if not bad and rows else 1


if __name__ == "__main__":
    sys.exit(main())
