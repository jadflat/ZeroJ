#!/usr/bin/env python3
"""Write a per-run ZeroJ config from cfg_base.json.

Usage: make_cfg.py OUT --music DIR --view 0|1 [--native] [--dir DIR]
No absolute repository paths are stored: only the music folder the caller chose.
"""
import argparse
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--music", required=True, help="folder the library opens")
    ap.add_argument("--view", type=int, choices=(0, 1), required=True,
                    help="0 = Classic mix, 1 = Twin CDJ")
    ap.add_argument("--native", action="store_true", help="hdmi_mode NATIVE 1080 (else OFF)")
    ap.add_argument("--dir", help="library folder (default: --music)")
    ap.add_argument("--last-tracks", nargs="*", default=None,
                    help="optional explicit last_tracks (device runs)")
    ap.add_argument("--last-from-music", action="store_true",
                    help="put the first two audio files of --music in last_tracks")
    args = ap.parse_args()

    with open(os.path.join(HERE, "cfg_base.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    cfg["dir"] = os.path.abspath(args.dir or args.music)
    cfg["view"] = args.view
    cfg["look"] = 0 if args.view == 0 else 1
    cfg["hdmi_mode"] = "NATIVE 1080" if args.native else "OFF"
    if args.last_tracks is not None:
        cfg["last_tracks"] = list(args.last_tracks)
    elif args.last_from_music:
        exts = (".wav", ".mp3", ".flac", ".aiff", ".aif", ".m4a", ".ogg", ".opus")
        try:
            names = sorted((n for n in os.listdir(args.music)
                            if n.lower().endswith(exts) and
                            os.path.isfile(os.path.join(args.music, n))), key=str.lower)
        except OSError:
            names = []
        cfg["last_tracks"] = [os.path.abspath(os.path.join(args.music, n)) for n in names[:2]]
        cfg["last_tracks"] += [None] * (2 - len(cfg["last_tracks"]))
    else:
        cfg["last_tracks"] = [None, None]
    cfg["browse"] = 0
    cfg["sort_bpm"] = False
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(cfg, f, separators=(",", ":"))
        f.write("\n")


if __name__ == "__main__":
    main()
