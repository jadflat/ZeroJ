#!/usr/bin/env python3
"""UI-thread cost of a track load and of a library folder change (0.8.85 load).

The mix screen is staged as drawbench.py stages it (native czhdmi, no threads, no audio), but the
decks start empty and the library points at a made-up card: a folder of N .mp3 names and one track
with a ready analysis cache (npz + pcm). The harness then

  * load:   fills deck A and walks 30 frames, then presses "load" on deck B (App.load_to, the UI
            thread's key handler) and times the next frames one by one, section by section;
  * folder: presses "tab" (App.list_dir) and times it, then the next frames;

so a spike has a frame number and a section, and cProfile names the functions behind it (a run
whose load has landed: no worker thread left to pollute the profile).

  python tools/perf/loadbench.py --stage            # build ./stage (drawbench's stage)
  python tools/perf/loadbench.py                    # the table, native (HIRES) screen
  python tools/perf/loadbench.py --panel            # the 320x170 panel screen
  python tools/perf/loadbench.py --reps 5           # loads per row (median), default 3
  python tools/perf/loadbench.py --files 400        # .mp3 names in the folder the "tab" scans
"""
import argparse
import cProfile
import os
import pstats
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
STAGE = os.path.join(ROOT, "stage")
APP = os.path.join(STAGE, "app")
FIX = os.path.join(STAGE, "loadbench")
FRAMES = 8                      # frames timed after each call
SR = 44100
HI = [True]


def fixtures(files):
    """a card: `files` .mp3 names in FIX/music, and FIX/music/track.mp3 with a full analysis cache"""
    music = os.path.join(FIX, "music")
    cache = os.path.join(FIX, "cache")
    for d in (music, cache):
        if os.path.isdir(d):
            shutil.rmtree(d)
        os.makedirs(d)
    for i in range(files):
        sub = os.path.join(music, "folder%02d" % (i % 4))
        os.makedirs(sub, exist_ok=True)
        with open(os.path.join(sub, "track%03d.mp3" % i), "wb") as f:
            f.write(b"\0" * 64)
    track = os.path.join(music, "track.mp3")
    with open(track, "wb") as f:
        f.write(b"\0" * 64)
    import numpy as np
    sys.path.insert(0, APP)
    import djanalyze as A
    pcm, npz = A.paths(track, cache)
    n = SR * 180
    rng = np.random.default_rng(7)
    wave = rng.integers(8, 250, (n // 100, 4), dtype=np.uint8)
    np.zeros(n, np.int16).tofile(pcm)
    np.savez(npz, frames=n, bpm=124.0, grid0=0.05, gain=-2.0, wave=wave,
             title="Load Bench Track", artist="OpenCode worker", ver=4)
    return music, cache, track


def setup(files, rebuild=True):
    import drawbench as db
    db.HI[0] = HI[0]
    os.environ["CZDJ_MUSIC"] = os.path.join(FIX, "music")
    os.environ["CZDJ_CACHE"] = os.path.join(FIX, "cache")
    music, cache, track = fixtures(files) if rebuild else (
        os.path.join(FIX, "music"), os.path.join(FIX, "cache"), os.path.join(FIX, "music", "track.mp3"))
    mod, app = db._setup("czdj")
    for d in app.decks:                      # empty decks: every load is a real load
        app.unload(d.idx)
    app.mode = "mix"
    app.dir = music
    app.cfg["dir"] = music
    app.net_path = None
    app.rec_view = False
    app.browse_mode = 0
    app._first = False
    app.sel = app.top = 0
    return db, mod, app, track


def frame(mod, app, ft, t):
    """one full frame on the UI thread: (draw_mix, scroll_lanes, scroll_jogs, panel_titles, show) in ms"""
    ft.t = t
    if getattr(mod, "LISTBG", False) and app._list_res is not None:
        app.poll_listdir()             # the frame loop's own step: a finished folder scan lands here
    t0 = time.perf_counter()
    fr = app.draw_mix()
    t1 = time.perf_counter()
    app.scroll_lanes()
    t2 = time.perf_counter()
    app.scroll_jogs()
    t3 = time.perf_counter()
    app.panel_titles()
    t4 = time.perf_counter()
    app.screen.show(fr)
    t5 = time.perf_counter()
    return tuple((b - a) * 1000.0 for a, b in ((t0, t1), (t1, t2), (t2, t3), (t3, t4), (t4, t5)))


def poll(mod, app, n, t0=1000.0):
    """n frames without timing (the load's worker finishes here; the caches warm up)"""
    out = []
    real = mod.time
    try:
        for i in range(n):
            out.append(frame(mod, app, t0 + i / 60.0))
    finally:
        mod.time = real
    return out


def poll(mod, app, ft, n, t0=1000.0):
    """n frames without timing (the load's worker finishes here; the caches warm up)"""
    return [frame(mod, app, ft, t0 + i / 60.0) for i in range(n)]


def landed(app, di, t=20.0):
    """wait (on this thread) until the deck's load has published: the worker is done, no GIL noise"""
    d = app.decks[di]
    t0 = time.monotonic()
    while (d.pcm is None or not d.info) and time.monotonic() - t0 < t:
        time.sleep(0.005)
    time.sleep(0.05)


def until(cond, t=20.0):
    """ms until the worker behind a call has its result ready (the call itself returns at once)"""
    t0 = time.monotonic()
    while not cond() and time.monotonic() - t0 < t:
        time.sleep(0.001)
    return (time.monotonic() - t0) * 1000.0


def med(v):
    v = sorted(v)
    return v[len(v) // 2]


def secs(rows):
    """the median of each section, frame by frame"""
    return [[med([r[i][j] for r in rows]) for j in range(5)] for i in range(FRAMES)]


def table(name, calls, rows, lands=None):
    m = secs(rows)
    w = [[max(r[i][j] for r in rows) for j in range(5)] for i in range(FRAMES)]
    print("\n== %s: call %7.3f ms (median of %d)" % (name, med(calls), len(calls))
          + ("" if lands is None else ", the result landed after %7.3f ms" % med(lands)))
    print("   frame " + " ".join("%7s" % s for s in ("draw", "lanes", "jogs", "titles", "show")))
    for i in range(FRAMES):
        print("     %2d   " % i + " ".join("%7.3f" % x for x in m[i])
              + "   worst " + " ".join("%7.3f" % x for x in w[i]))


def profile_rows(fn, top=8):
    p = cProfile.Profile()
    p.enable()
    fn()
    p.disable()
    st = pstats.Stats(p).stats
    rows = sorted(((ct * 1000.0, "%s:%d:%s" % (os.path.basename(f), ln, nm))
                   for (f, ln, nm), (cc, nc, tt, ct, _x) in st.items()), reverse=True)
    return [r for r in rows[:top] if r[0] >= 0.3]


def run_cold(db, mod, app, track, reps):
    """only the empty-screen-to-loaded-screen frame, in a fresh process (the skin/text caches are cold)"""
    real = mod.time
    ft = db.Frozen(real)
    mod.time = ft
    calls, rows, lands = [], [], []
    for i in range(reps):
        for d in app.decks:
            app.unload(d.idx)
        poll(mod, app, ft, 2)
        t0 = time.perf_counter()
        app.load_to(0, track)
        calls.append((time.perf_counter() - t0) * 1000.0)
        lands.append(until(lambda: app.decks[0].pcm is not None))
        rows.append([frame(mod, app, ft, 1000.0 + k / 60.0) for k in range(FRAMES)])
    table("first load into empty decks (cold process)", calls, rows, lands)
    mod.time = real


def run(db, mod, app, track, reps):
    real = mod.time
    ft = db.Frozen(real)
    mod.time = ft
    # ---- a load onto the other deck while deck A plays
    calls, rows, lands = [], [], []
    for i in range(reps):
        for d in app.decks:
            app.unload(d.idx)
        app.load_to(0, track)
        landed(app, 0)
        poll(mod, app, ft, 30)
        t0 = time.perf_counter()
        app.load_to(1, track)
        calls.append((time.perf_counter() - t0) * 1000.0)
        lands.append(until(lambda: app.decks[1].pcm is not None))
        rows.append([frame(mod, app, ft, 1000.0 + k / 60.0) for k in range(FRAMES)])
    table("load onto deck B (A playing)", calls, rows, lands)
    for c, n in profile_rows(lambda: app.load_to(0, track)):
        print("     call %8.3f ms  %s" % (c, n))
    # the frame after it lands, with no worker left to pollute the profile
    for d in app.decks:
        app.unload(d.idx)
    app.load_to(0, track)
    landed(app, 0)
    poll(mod, app, ft, 3)
    for d in app.decks:
        app.unload(d.idx)
    app.load_to(0, track)
    landed(app, 0)
    print("   first frame after the load landed:")
    for c, n in profile_rows(lambda: frame(mod, app, ft, 4000.0)):
        print("     %8.3f ms  %s" % (c, n))

    # ---- the first track into empty decks: the screen changes from "empty" to a loaded deck
    calls, rows, lands = [], [], []
    for i in range(reps):
        for d in app.decks:
            app.unload(d.idx)
        poll(mod, app, ft, 2)
        t0 = time.perf_counter()
        app.load_to(0, track)
        calls.append((time.perf_counter() - t0) * 1000.0)
        lands.append(until(lambda: app.decks[0].pcm is not None))
        rows.append([frame(mod, app, ft, 1000.0 + k / 60.0) for k in range(FRAMES)])
    table("first load into empty decks (the screen goes from empty)", calls, rows, lands)

    # ---- a folder change: the library's tab / down / enter
    app.dir = os.path.join(FIX, "music")
    calls, rows, lands = [], [], []
    for i in range(reps):
        app.dir = os.path.join(FIX, "music", "folder%02d" % (i % 4))
        app.sel = app.top = 0
        poll(mod, app, ft, 2)
        t0 = time.perf_counter()
        app.list_dir()
        calls.append((time.perf_counter() - t0) * 1000.0)
        lands.append(until(lambda: app._list_res is not None) if getattr(mod, "LISTBG", False) else 0.0)
        rows.append([frame(mod, app, ft, 1000.0 + k / 60.0) for k in range(FRAMES)])
    table("folder change (App.list_dir, %d names in the folder)" % len(app.entries), calls, rows, lands)
    for c, n in profile_rows(app.list_dir):
        print("     call %8.3f ms  %s" % (c, n))
    mod.time = real


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", action="store_true")
    ap.add_argument("--panel", action="store_true")
    ap.add_argument("--files", type=int, default=200)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--cold", action="store_true")
    a = ap.parse_args()
    if a.stage:
        import subprocess
        subprocess.run([sys.executable, "-B", os.path.join(HERE, "drawbench.py"), "--stage"], check=True)
        return
    HI[0] = not a.panel
    sys.path.insert(0, APP)
    sys.path.insert(0, HERE)
    db, mod, app, track = setup(a.files)
    if a.cold:
        run_cold(db, mod, app, track, a.reps)
        return
    run(db, mod, app, track, a.reps)


if __name__ == "__main__":
    main()
