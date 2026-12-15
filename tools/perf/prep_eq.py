#!/usr/bin/env python3
"""0.8.87 prep: old/new equivalence for App._prepare on synthetic analysis caches.

Builds three different synthetic tracks (180 s and 240 s realistic ones plus a short one that
exercises the make_overview fallback and edge columns), calls _prepare with CZDJ_PREPZW/PREPOV
old (off) and new (on), compares every returned object (arrays shape/dtype/value, dicts, tuples,
scalars) and prints "prep_eq: 0 mismatches".
"""
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
STAGE = os.path.join(ROOT, "stage")
APP = os.path.join(STAGE, "app")
OUT = os.path.join(STAGE, "prepeq")
SR = 44100

sys.path.insert(0, APP)
sys.path.insert(0, HERE)


def make_tracks():
    import numpy as np
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    music = os.path.join(OUT, "music")
    cache = os.path.join(OUT, "cache")
    os.makedirs(music)
    os.makedirs(cache)
    specs = [
        ("t180.mp3", 180, 124.0, 0.05, 0, None, 1),
        ("t240.mp3", 240, 92.5, 0.31, 1, 37.25, 2),
        ("t8.mp3", 8, 171.3, 0.12, 2, None, 3),      # wave rows > W but short
        ("t1.mp3", 1, 128.0, 0.02, 3, None, 4),      # wave rows < W: old column loop
    ]
    tracks = []
    for name, secs, bpm, g0, ci, cue, seed in specs:
        path = os.path.join(music, name)
        with open(path, "wb") as f:
            f.write(b"\0" * 64)
        key = os.path.splitext(name)[0]
        pcm = os.path.join(cache, key + ".pcm")
        npz = os.path.join(cache, key + ".npz")
        frames = SR * secs
        with open(pcm, "wb") as f:
            f.truncate(frames * 4)                   # sparse pcm of the right length
        rng = np.random.default_rng(seed)
        rows = secs * 100 if secs >= 8 else 100 * secs + 7
        wave = rng.integers(0, 256, (rows, 4), dtype=np.uint8)
        if secs >= 8:
            wave[rows // 3:rows // 2, 0] = 4          # some quiet stretch: cue lookup skips it
        np.savez(npz, ver=4, frames=frames, bpm=bpm, grid0=g0, gain=-2.0, lufs=-12.0,
                 wave=wave, title="Eq " + key, artist="OpenCode", partial=0, dur=float(secs))
        tracks.append((path, npz, key, cue))
    return tracks


def eq(a, b, where):
    import numpy as np
    if isinstance(a, np.ndarray) or isinstance(b, np.ndarray):
        if not (isinstance(a, np.ndarray) and isinstance(b, np.ndarray)):
            return ["%s: array vs %s" % (where, type(b).__name__)]
        if a.dtype != b.dtype or a.shape != b.shape:
            return ["%s: shape/dtype %s %s vs %s %s" % (where, a.shape, a.dtype, b.shape, b.dtype)]
        return [] if np.array_equal(a, b) else ["%s: array values differ" % where]
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a) != set(b):
            return ["%s: dict keys %r vs %r" % (where, sorted(a), sorted(b))]
        out = []
        for k in sorted(a, key=str):
            out += eq(a[k], b[k], "%s[%r]" % (where, k))
        return out
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        if type(a) is not type(b) or len(a) != len(b):
            return ["%s: seq type/len %s vs %s" % (where, type(a).__name__, type(b).__name__)]
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            out += eq(x, y, "%s[%d]" % (where, i))
        return out
    for attr in ("tobytes",):                    # PIL image
        if hasattr(a, attr) or hasattr(b, attr):
            if not (hasattr(a, attr) and hasattr(b, attr)):
                return ["%s: image vs non-image" % where]
            return [] if a.tobytes() == b.tobytes() else ["%s: image bytes differ" % where]
    if isinstance(a, float) and isinstance(b, float):
        if a != b and not (a != a and b != b):
            return ["%s: float %r != %r" % (where, a, b)]
        return []
    if type(a) is not type(b) or a != b:
        return ["%s: %r != %r" % (where, a, b)]
    return []


def main():
    os.environ["CZDJ_MUSIC"] = os.path.join(OUT, "music")
    os.environ["CZDJ_CACHE"] = os.path.join(OUT, "cache")
    import copy
    db = __import__("drawbench")
    db.HI[0] = True
    mod, app = db._setup("czdj")
    tracks = make_tracks()
    mism = []
    for path, npz, key, cue in tracks:
        res = {}
        for tag, old in (("old", True), ("new", False)):
            mod.PREPZW = not old
            mod.PREPOV = not old
            app.cfg["tracks"] = {}
            if cue is not None:
                app.cfg["tracks"][key] = {"cue": cue}
            res[tag] = app._prepare(npz, path)
        d = eq(res["old"], res["new"], key)
        print("  %-8s %s" % (key, "ok" if not d else "MISMATCH"))
        mism += d
    for d in mism:
        print("  " + d)
    print("prep_eq: %d mismatches" % len(mism))
    return 1 if mism else 0


if __name__ == "__main__":
    sys.exit(main())
