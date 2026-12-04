#!/usr/bin/env python3
"""Parse ZeroJ's CZDJ_STATS output and decide PASS/FAIL.

The app prints these lines on quit (src/app/czdj.py, main()):

  scroll N frames, X ms each
  jog N frames, X ms each
  panel jog/title N frames, X ms each
  frame F ms (show S)  audio busy B% worst block W ms drops [..] late L ...
        fps busy P (n) idle I (n) late K cpu C%

A run FAILS if the app crashed, the frame line is missing, or required shots are
missing.  Timing targets (frame <= 16.7 ms, show <= 5 ms, fps busy >= 58) are
checked only with --strict: the PC harness is a relative bench, not the device.

Usage: parse_stats.py RUN_OUT [--json PATH] [--label NAME] [--shots DIR]
                             [--require NAME[,NAME]] [--app-rc N] [--strict]
"""
import argparse
import json
import os
import re
import sys

FRAME = re.compile(
    r"^frame\s+(?P<frame>[-\d.]+)\s+ms\s+\(show\s+(?P<show>[-\d.]+)\)\s+"
    r"audio busy\s+(?P<busy>\d+)%\s+worst block\s+(?P<worst>[-\d.]+)\s+ms\s+"
    r"drops\s+\[(?P<drops>.*?)\]\s+late\s+(?P<audio_late>-?\d+)\s+rt\s+(?P<rt>\S+)\s+"
    r"ring\s+\[(?P<ring>[^\]]*)\]\s+fps busy\s+(?P<fps_busy>[-\d.]+)\s+"
    r"\((?P<fps_busy_n>\d+)\)\s+idle\s+(?P<fps_idle>[-\d.]+)\s+"
    r"\((?P<fps_idle_n>\d+)\)\s+late\s+(?P<fps_late>\d+)\s+cpu\s+(?P<cpu>\d+)%"
)
WORKER = re.compile(r"^(?P<what>scroll|jog|panel jog/title)\s+(?P<n>\d+)\s+frames,\s+(?P<ms>[-\d.]+)\s+ms each")
CRASH_PAT = re.compile(
    r"Traceback \(most recent call last\)|Segmentation fault|Fatal Python error|"
    r"Aborted \(core dumped\)|Bus error|double free|corrupted size vs",
    re.I,
)
TARGET = {"frame_ms": 16.7, "show_ms": 5.0, "fps_busy": 58.0}


def parse(text):
    out = {}
    for line in text.splitlines():
        m = FRAME.match(line.strip())
        if m:
            d = m.groupdict()
            out.update({
                "frame_ms": float(d["frame"]),
                "show_ms": float(d["show"]),
                "audio_busy_pct": int(d["busy"]),
                "worst_block_ms": float(d["worst"]),
                "drops": d["drops"],
                "audio_late": int(d["audio_late"]),
                "rt": d["rt"],
                "ring": d["ring"],
                "fps_busy": float(d["fps_busy"]),
                "fps_busy_n": int(d["fps_busy_n"]),
                "fps_idle": float(d["fps_idle"]),
                "fps_idle_n": int(d["fps_idle_n"]),
                "fps_late": int(d["fps_late"]),
                "cpu_pct": int(d["cpu"]),
            })
            continue
        m = WORKER.match(line.strip())
        if m:
            key = {"scroll": "scroll", "jog": "jog", "panel jog/title": "panel"}[m.group("what")]
            out[key + "_frames"] = int(m.group("n"))
            out[key + "_ms"] = float(m.group("ms"))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_out")
    ap.add_argument("--json", help="write the parsed metrics here")
    ap.add_argument("--label", default="")
    ap.add_argument("--shots", help="directory the scripted shots were saved in")
    ap.add_argument("--require", default="", help="comma-separated shot names that must exist")
    ap.add_argument("--app-rc", type=int, default=0, help="the app process exit code")
    ap.add_argument("--strict", action="store_true", help="also enforce the 60 fps targets")
    args = ap.parse_args()

    problems = []
    try:
        with open(args.run_out, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError as exc:
        print(f"FAIL {args.label}: cannot read {args.run_out}: {exc}")
        return 1

    metrics = parse(text)
    if not metrics:
        problems.append("no 'frame ...' stats line (the app quit early?)")
    if CRASH_PAT.search(text):
        problems.append("crash marker in run output")
    if args.app_rc not in (0, None):
        problems.append(f"app exit code {args.app_rc}")

    required = [s for s in args.require.split(",") if s]
    found = []
    if args.shots is not None:
        try:
            found = sorted(n[:-4] for n in os.listdir(args.shots) if n.lower().endswith(".png"))
        except OSError:
            problems.append(f"no shots directory: {args.shots}")
        for name in required:
            if name not in found:
                problems.append(f"missing shot '{name}'")
        if not required and not found:
            problems.append("no shots at all")

    timed = []
    if metrics:
        for key in ("frame_ms", "show_ms", "fps_busy"):
            v = metrics.get(key)
            if v is not None:
                timed.append((key, v, TARGET[key]))
        if args.strict:
            for key, v, lim in timed:
                if key == "fps_busy":
                    if v < lim:
                        problems.append(f"{key} {v:.1f} < {lim:.0f}")
                elif v > lim:
                    problems.append(f"{key} {v:.2f} > {lim:.1f}")

    ok = not problems
    rec = {"label": args.label, "pass": ok, "problems": problems,
           "shots": found, "required_shots": required, **metrics}
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(rec, f, indent=2, sort_keys=True)
            f.write("\n")

    def val(key, fmt="{:.2f}"):
        v = metrics.get(key)
        return "-" if v is None else fmt.format(v)

    pool = (f"frame {val('frame_ms'):>7} ms  show {val('show_ms'):>6} ms  "
            f"fps busy {val('fps_busy'):>5}  late {metrics.get('fps_late', '-')}  "
            f"cpu {metrics.get('cpu_pct', '-')}%  "
            f"scroll {val('scroll_ms')} jog {val('jog_ms')} panel {val('panel_ms', '{:.3f}')} ms")
    label = (args.label + ": ") if args.label else ""
    if ok:
        print(f"PASS {label}{pool}")
    else:
        print(f"FAIL {label}{pool}")
        for p in problems:
            print(f"     - {p}")

    if args.strict and timed:
        detail = "  ".join(
            f"{k} {'<=' if k != 'fps_busy' else '>='} {lim:.1f}"
            for k, _, lim in timed
        )
        print(f"     targets: {detail}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
