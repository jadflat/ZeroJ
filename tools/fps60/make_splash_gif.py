#!/usr/bin/env python3
"""Render the ZeroJ start-up splash as a GIF (docs/splash.gif).

    python tools/fps60/make_splash_gif.py docs/splash.gif [--seconds 3.2] [--fps 24] [--scale 2]

Uses the app's own splash_frame(), so the GIF is the real animation, not a mock.
"""
import argparse
import os
import sys

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(os.path.dirname(HERE)), "src", "app")
sys.path.insert(0, APP)
os.environ.setdefault("CZDJ_SHOT", "1")          # no framebuffer at import time

import czdj  # noqa: E402


def ease(t):
    """fast at the start, settling at the end"""
    return 1 - (1 - t) ** 3


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--seconds", type=float, default=3.2)
    ap.add_argument("--fps", type=int, default=24)
    ap.add_argument("--scale", type=int, default=2)
    ap.add_argument("--version", default=czdj.VERSION)
    a = ap.parse_args()

    n = max(2, int(a.seconds * a.fps))
    frames = []
    for i in range(n):
        t = i / (n - 1)
        p = ease(min(1.0, t / 0.8)) if t < 0.8 else 1.0      # fill in the first 80%, then hold
        im = czdj.splash_frame(p, czdj.splash_version(p) if a.version == czdj.VERSION else a.version)
        if a.scale > 1:
            im = im.resize((im.width * a.scale, im.height * a.scale), Image.NEAREST)
        frames.append(im.convert("RGB"))
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    frames[0].save(a.out, save_all=True, append_images=frames[1:], duration=int(1000 / a.fps),
                   loop=0, optimize=True)
    print(f"{a.out}: {len(frames)} frames, {frames[0].size[0]}x{frames[0].size[1]}, "
          f"{os.path.getsize(a.out) / 1024:.0f} KB")


if __name__ == "__main__":
    main()
