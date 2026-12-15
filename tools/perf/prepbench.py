#!/usr/bin/env python3
"""PC bench + equivalence for ZeroJ's per-frame prep and show (HdmiScreen + its 320x170 panel).

drawbench.py runs the HDMI half with a ShotScreen and no panel; this one builds what the board
actually runs: NativeOut + a real FbScreen-shaped panel (an mmap'ed 320x170 RGB565 buffer, written
through czhdmi's hd_565 like the SPI panel) + the Scroller armed for the panel lanes/jogs/titles
(pscroll/pjogs/ptitles as on the board, no C threads, HD_INLINE). Same frozen clock, same phase walk.

  python tools/perf/prepbench.py --stage                 # build ./stage (drawbench's stage)
  python tools/perf/prepbench.py --split                 # every part of prep and show, head vs new
  python tools/perf/prepbench.py --ab                    # timing (many rounds) + equivalence
  python tools/perf/prepbench.py --ab --frames 400 --rounds 5
  python tools/perf/prepbench.py --prof                  # cProfile of prep + show

Timing: median us a frame for lanes / titles / clocks / jog / ptitles / render / panel (--split), or
prep and show (--ab).
Equivalence: each frame's sha256 (frame, basearr, overlays, panel_only), the panel buffer's sha256
after show, and every Scroller / NativeOut C-API call with its arguments -- pointer values are
normalised to the order in which each first appears, so the two runs can be compared.
"""
import argparse
import ctypes as C
import hashlib
import json
import mmap
import os
import subprocess
import sys
import tempfile
import time as _time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
STAGE = os.path.join(ROOT, "stage")
OUT = os.path.join(STAGE, "prepbench")
FRAMES = 200
FPS = 60.0
SECTIONS = ("lanes", "titles", "clocks", "jog", "ptitles", "render", "panel")
PTR = 1 << 32                      # anything above this is a C pointer in the call log
DIALOG = [False]                   # --dialog: a dialog over the screen every other 40 frames


class FakeScreen:
    """cz.Screen without fcntl: an mmap'ed 320x170 RGB565 panel buffer at the board's stride"""

    def __init__(self, w=320, h=170, stride=640):
        fd, path = tempfile.mkstemp()
        os.close(fd)
        self.f = open(path, "r+b", buffering=0)
        try:
            os.unlink(path)                     # POSIX; Windows keeps it until close
        except OSError:
            pass
        self.w, self.h, self.stride = w, h, stride
        self.mm = mmap.mmap(self.f.fileno(), stride * h)

    def save(self, path):
        pass

    def close(self):
        self.mm.close()
        self.f.close()


class FakeHdmi:
    """HdmiScreen with the real show(): NativeOut + the panel's FbScreen.show"""

    def __init__(self, mod):
        import numpy as np
        p = mod.FbScreen.__new__(mod.FbScreen)          # no __init__: that one needs cz/fcntl
        p.s = FakeScreen()
        p.L = mod.hd_lib() if mod.DIRTY else None
        p.view, p.vptr, p.owned = None, None, ()
        p.cut = None
        p.last, p.full_t, p.still, p.shadow = None, 0.0, False, None
        p.motion = None
        self.panel = p
        self.out = mod.NativeOut()
        self.stride = 1920 * 2
        self.fbarr = np.zeros((1080, 1920), np.uint16)
        self.fbpix = self.fbarr.ctypes.data
        self.cw, self.ch = 320 * mod.SCALE, 170 * mod.SCALE
        self.ox = self.oy = 0
        self._panel_warned = False
        self.last = None
        L = mod.Scroller(self.out, None, self.fbpix, self.stride // 2, 0, 0, self.cw, self.ch, p)
        L.pscroll = True                                # as on the board (fd is not None there)
        for k in (0, 1):
            L.pboxes[k] = None
        self.scroll = L
        self.show = mod.HdmiScreen.show.__get__(self)


def _setup(name):
    os.environ["CZDJ_HIRES"] = "1"
    os.environ["CZDJ_HDINLINE"] = "1"
    os.environ["CZDJ_NULL"] = "1"
    os.environ["CZDJ_FSYNC"] = "0"
    os.environ.setdefault("CZDJ_SCRIPT", os.path.join(STAGE, "hb", "keys.txt"))
    os.environ.setdefault("CZDJ_SHOT", os.path.join(STAGE, "bench", "shots"))
    import drawbench as db
    mod = __import__(name)
    app = mod.App()
    app.eng.run = False
    try:
        app.eng.t.join(2.0)
    except Exception:
        pass
    import numpy as np
    db._decks(mod, app, np.random.default_rng(1234))
    scr = FakeHdmi(mod)
    app.screen = scr
    app.mode = "mix"
    if DIALOG is not None and os.environ.get("PB_DIALOG"):
        app.dialog_up = app.jog_covered = lambda: DIALOG[0]
    return mod, app, scr


class Log:
    """wraps the Scroller's / NativeOut's methods and keeps their arguments (arrays by value)"""

    NAMES = ("lane", "text", "clock", "jog", "pjog", "ptext", "mask")

    def __init__(self, scr):
        self.scr, self.lines, self.seen = scr, [], {}

    def _ser(self, v):
        import numpy as np
        if isinstance(v, np.ndarray):
            return "arr%s:%s" % (v.shape, hashlib.sha256(
                memoryview(np.ascontiguousarray(v)).tobytes()).hexdigest()[:8])
        if isinstance(v, (bytes, bytearray)):
            return "b%d:%s" % (len(v), hashlib.sha256(bytes(v)).hexdigest()[:8])
        if isinstance(v, (tuple, list)):
            return tuple(self._ser(x) for x in v)
        if isinstance(v, int) and v >= PTR:      # a C address: the order it first shows up in
            r = self.seen.get(v)
            if r is None:
                r = self.seen[v] = "p%d" % len(self.seen)
            return r
        return v

    def hook(self):
        sc, out = self.scr.scroll, self.scr.out
        for nm in self.NAMES:
            setattr(sc, nm, self._w("sc." + nm, getattr(sc, nm)))
        out.render = self._w("out.render", out.render)

    def _w(self, nm, fn):
        def g(*a, **kw):
            self.lines.append((nm, self._ser(a)))
            return fn(*a, **kw)
        return g


def _sig(mod, fr, scr):
    import drawbench as db
    s = db._sig(mod, fr)
    s.append(hashlib.sha256(memoryview(scr.panel.s.mm).tobytes()).hexdigest())
    return s


def _batch(mod, app, scr, frames, sigs=None, log=None):
    import drawbench as db
    real = mod.time
    ft = db.Frozen(real)
    mod.time = ft
    out = {"prep": [], "show": []}
    try:
        for i in range(frames):
            ft.t = 1000.0 + i / FPS
            DIALOG[0] = (i // 40) % 2 == 1
            db._phases(app, i)
            fr = app.draw_mix()
            t0 = _time.perf_counter()
            app.scroll_lanes()
            app.scroll_jogs()
            app.panel_titles()
            t1 = _time.perf_counter()
            app.screen.show(fr)
            t2 = _time.perf_counter()
            out["prep"].append((t1 - t0) * 1000.0)
            out["show"].append((t2 - t1) * 1000.0)
            if sigs is not None:
                sigs.append(_sig(mod, fr, scr))
            if log is not None:
                log.lines.append(("--", i))
    finally:
        mod.time = real
    return out


def _batch_split(mod, app, scr, frames):
    """the same frames, timing every part of the prep and of the show separately"""
    import drawbench as db
    real = mod.time
    ft = db.Frozen(real)
    mod.time = ft
    out = {k: [] for k in SECTIONS}
    pc = _time.perf_counter
    try:
        for i in range(frames):
            ft.t = 1000.0 + i / FPS
            DIALOG[0] = (i // 40) % 2 == 1
            db._phases(app, i)
            fr = app.draw_mix()
            sc, p = scr.scroll, scr.panel
            t = pc()
            box = (40, 40, W0 - 40, 129) if app.mode == "mix" and app.dialog_up() else None
            sc.mask(box)
            app.scroll_titles(sc, app.mode == "mix", bool(app.vid.saving or app.rec_arm is not None))
            t2 = pc()
            app.scroll_clocks(sc, app.mode == "mix")
            t3 = pc()
            app.scroll_jogs()
            t4 = pc()
            app.panel_titles()
            t5 = pc()
            app.scroll_lanes()
            t6 = pc()
            scr.out.render(fr, scr.fbpix, scr.stride // 2, scr.ox, scr.oy, scr.cw, scr.ch)
            t7 = pc()
            if p is not None:
                dd = mod.FastDraw.dirty
                p.show(fr, dd.rects if dd is not None and dd.fr is fr else None)
            t8 = pc()
            for k, v in (("titles", t2 - t), ("clocks", t3 - t2), ("jog", t4 - t3),
                         ("ptitles", t5 - t4), ("lanes", t6 - t5),
                         ("render", t7 - t6), ("panel", t8 - t7)):
                out[k].append(v * 1e6)
    finally:
        mod.time = real
    return out


W0 = 320


def _med(res):
    return {k: round(sorted(v)[len(v) // 2], 3) for k, v in res.items() if v}


def _minmed(rounds):
    """the min over rounds of the per-round median (the round the machine disturbed least)"""
    out = {}
    for k in rounds[0]:
        out[k] = min(sorted(r[k])[len(r[k]) // 2] for r in rounds if r[k])
    return out


def _one(name, frames, tag, want="time"):
    mod, app, scr = _setup(name)
    if want == "time":
        c0 = _time.process_time()
        rounds = [_batch(mod, app, scr, frames) for _ in range(3)]
        d = _minmed(rounds)
        d["cpu"] = round((_time.process_time() - c0) * 1000.0 / (3 * frames), 4)
        os.makedirs(OUT, exist_ok=True)
        with open(os.path.join(OUT, "%s_%s.json" % (name, tag)), "w", newline="") as f:
            json.dump(d, f)
        print(name, tag, json.dumps(d), flush=True)
        return
    if want == "sig":
        sigs = []
        _batch(mod, app, scr, frames, sigs=sigs)
        os.makedirs(OUT, exist_ok=True)
        with open(os.path.join(OUT, "%s_%s.json" % (name, tag)), "w", newline="") as f:
            json.dump(sigs, f)
        return
    lg = Log(scr)
    lg.hook()
    _batch(mod, app, scr, frames, log=lg)
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "%s_%s.json" % (name, tag)), "w", newline="") as f:
        json.dump(lg.lines, f)


def _spawn(name, frames, tag, want):
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    subprocess.run([sys.executable, "-B", os.path.abspath(__file__), "--run", name,
                    "--frames", str(frames), "--tag", tag, "--want", want],
                   check=True, env=env, cwd=ROOT,
                   stdout=subprocess.DEVNULL if want != "time" else None)
    with open(os.path.join(OUT, "%s_%s.json" % (name, tag))) as f:
        return json.load(f)


def _compare_frames(a, b):
    bad = sum(1 for x, y in zip(a, b) if x != y)
    print("equivalence: frames %d  mismatches %d" % (len(a), bad))
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            print("first mismatch at frame", i, [n for n, p, q in
                  zip(("frame", "basearr", "overlays", "panel_only", "panel_mm"), x, y) if p != q])
            break
    return bad


def _compare_logs(a, b):
    ok = a == b
    print("calls: head %d new %d  %s" % (len(a), len(b), "identical" if ok else "DIFFER"))
    if not ok:
        for i, (x, y) in enumerate(zip(a, b)):
            if x != y:
                print("first call mismatch at %d\n head %s\n new  %s" % (i, repr(x)[:400], repr(y)[:400]))
                break
    return 0 if ok else 1


def report(t):
    head, new = t["czdj_head"], t["czdj"]
    for m in ("prep", "show"):
        h, n = head[m], new[m]
        print("  %-5s %7.2f -> %7.2f us/frame  %+5.1f%%" % (m, h * 1000, n * 1000,
                                                           (n - h) / h * 100.0 if h else 0.0))
    h, n = head["prep"] + head["show"], new["prep"] + new["show"]
    print("  total %7.2f -> %7.2f us/frame  %+5.1f%%" % (h * 1000, n * 1000,
                                                        (n - h) / h * 100.0 if h else 0.0))
    if "cpu" in head:
        print("  cpu/frame %+.1f%%" % ((new["cpu"] - head["cpu"]) / head["cpu"] * 100.0))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", action="store_true")
    ap.add_argument("--run")
    ap.add_argument("--want", default="time")
    ap.add_argument("--tag", default="0")
    ap.add_argument("--ab", action="store_true")
    ap.add_argument("--split", action="store_true")
    ap.add_argument("--prof", action="store_true")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--frames", type=int, default=FRAMES)
    ap.add_argument("--base", default="HEAD",
                    help="czdj_head.py comes from this revision (stage BEFORE committing, or name the "
                         "commit the working tree sits on, e.g. --base HEAD~1)")
    a = ap.parse_args()
    sys.path.insert(0, os.path.join(STAGE, "app"))
    sys.path.insert(0, HERE)
    if a.stage:
        import drawbench as db
        db.stage()
        if a.base != "HEAD":                      # drawbench stages HEAD; compare against any revision
            src = subprocess.run(["git", "-C", ROOT, "show", a.base + ":src/app/czdj.py"],
                                 capture_output=True, check=True).stdout
            with open(os.path.join(STAGE, "app", "czdj_head.py"), "wb") as f:
                f.write(src)
            print("base:", a.base)
        return
    if a.run:
        _one(a.run, a.frames, a.tag, a.want)
        return
    if a.prof:
        import cProfile
        import pstats
        mod, app, scr = _setup("czdj")
        pr = cProfile.Profile()
        pr.enable()
        _batch(mod, app, scr, a.frames)
        pr.disable()
        pstats.Stats(pr).sort_stats("tottime").print_stats(30)
        return
    if a.split:
        for n in ("czdj_head", "czdj"):
            mod, app, scr = _setup(n)
            d = [_batch_split(mod, app, scr, a.frames) for _ in range(a.rounds)]
            print("%-10s" % n, json.dumps({k: min(_med(x)[k] for x in d) for k in SECTIONS}))
        return
    if a.ab:
        sig = {n: _spawn(n, a.frames, "sig", "sig") for n in ("czdj_head", "czdj")}
        bad = _compare_frames(sig["czdj_head"], sig["czdj"])
        log = {n: _spawn(n, a.frames, "log", "log") for n in ("czdj_head", "czdj")}
        bad += _compare_logs(log["czdj_head"], log["czdj"])
        runs = {n: [] for n in ("czdj_head", "czdj")}
        for r in range(a.rounds):                # alternating order: a slow spell hits both variants
            for n in (("czdj_head", "czdj") if r % 2 == 0 else ("czdj", "czdj_head")):
                runs[n].append(_spawn(n, a.frames, "t%d" % r, "time"))
        t = {n: {k: min(r[k] for r in runs[n]) for k in runs[n][0]} for n in runs}
        report(t)
        print("EQUIVALENCE", "OK (0 mismatches)" if bad == 0 else "FAILED")


if __name__ == "__main__":
    main()
