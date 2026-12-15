#!/usr/bin/env python3
"""CZDJ_LOADBG equivalence: a load reached the same deck whether the cache look-up ran on the UI thread
(the old path, CZDJ_LOADBG=0) or on the worker (default).

The app is staged like loadbench.py stages it, and both variants run in their own process (the switch is
read once, at import). Each loads a full cache and a first-minute ("partial") cache onto deck A, waits
for the deck to land, runs a few frames, and prints the deck's state as a dict; the two dicts must be
equal (the times, the frame numbers and the deck's PCM buffer address are not part of it).

  python tools/perf/loadbg_test.py            -> "loadbg: 0 mismatches" and exit 0
"""
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
APP = os.path.join(ROOT, "stage", "app")
FIX = os.path.join(ROOT, "stage", "loadbench")
KEY = ("key", "path", "n", "bpm", "grid0", "cue", "pos", "gain", "tempo", "sync", "playing", "partial",
       "status", "title", "artist", "hot", "loop", "trim", "nudge", "end")


def deck_state(app, di=0):
    d = app.decks[di]
    out = {}
    for k in KEY:
        v = getattr(d, k, None)
        if isinstance(v, float):
            v = round(v, 6)
        out[k] = v
    out["info"] = {k: (round(v, 6) if isinstance(v, float) else v) for k, v in sorted(d.info.items()) if k != "wave"}
    out["zw"] = [list(z.shape) + [int(z.sum())] for z in (d.zw or [])]
    out["ov"] = None if not d.ov else [list(d.ov[0].shape), int(d.ov[0].sum()), int(d.ov[1].sum())]
    out["pcm_len"] = None if d.pcm is None else len(d.pcm)
    out["pcm"] = d.pcm is not None
    return out


def one(partial, frames=20):
    import loadbench as lb
    import numpy as np
    import djanalyze as A
    os.environ.setdefault("CZDJ_MUSIC", os.path.join(FIX, "music"))
    os.environ.setdefault("CZDJ_CACHE", os.path.join(FIX, "cache"))
    lb.HI[0] = True
    db, mod, app, track = lb.setup(20, rebuild=False)
    pcm, npz = A.paths(track, os.path.join(FIX, "cache"))
    if partial:                               # a first-minute cache: early_load, the analyser keeps going
        d = A.load(npz)
        d["partial"] = 1
        d["frames"] = 60 * 44100
        np.savez(npz, **d)
    mod.time = db.Frozen(__import__("time").monotonic)
    app.load_to(0, track)
    t0 = time.monotonic()
    while app.decks[0].pcm is None and time.monotonic() - t0 < 30:
        time.sleep(0.01)
    for i in range(frames):
        t = 1000.0 + i / 60.0
        mod.time.t = t
        fr = app.draw_mix()
        app.scroll_lanes()
        app.screen.show(fr)
    time.sleep(0.05)
    st = deck_state(app)
    st["jobs_pending"] = bool(app.jobs.pending(track))
    st["status"] = app.decks[0].status
    return st


def child(partial, out):
    st = one(partial, 20)
    with open(out, "w") as f:
        json.dump(st, f, sort_keys=True, default=str)


def main():
    if len(sys.argv) > 3 and sys.argv[1] == "--child":
        child(sys.argv[2] == "1", sys.argv[3])
        return 0
    bad = 0
    for partial in (False, True):
        import loadbench as lb
        lb.HI[0] = True
        lb.setup(20)                          # the fixtures once: a rebuilt track file would change its key
        got = {}
        for tag, sw in (("old", "0"), ("new", "1")):
            out = os.path.join(FIX, "loadbg_%s_%s.json" % (int(partial), tag))
            env = dict(os.environ)
            env["PYTHONUTF8"] = "1"
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["CZDJ_LOADBG"] = sw
            subprocess.run([sys.executable, "-B", os.path.abspath(__file__), "--child",
                            "1" if partial else "0", out], check=True, env=env,
                           stdout=subprocess.DEVNULL)
            with open(out) as f:
                got[tag] = json.load(f)
        same = got["old"] == got["new"]
        print("%-22s %s" % ("first-minute cache" if partial else "full cache",
                            "same deck state" if same else "DIFFERS"))
        if not same:
            bad += 1
            for k in sorted(set(got["old"]) | set(got["new"])):
                if got["old"].get(k) != got["new"].get(k):
                    print("   %s:\n     old %s\n     new %s" % (k, str(got["old"].get(k))[:300],
                                                                str(got["new"].get(k))[:300]))
    print("loadbg:", "%d mismatches" % bad)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.path.insert(0, HERE)
    sys.path.insert(0, APP)
    sys.exit(main())
