#!/usr/bin/env python3
"""PC benchmark and equivalence check for ZeroJ's mix-screen draw path (no behaviour change).

Stages the app like RELEASING.md section 2 into ./stage inside this worktree, makes the mix
screen headless (ShotScreen + the native czhdmi library, no threads, no audio), and runs N
frames of the Twin CDJ Wide screen with two decks "playing": the deck positions, loops, tempo,
hot cues, copy status and titles are walked through the states the screen can be in, and the
module's clock is frozen so a run is repeatable. 0.8.64: a cycle also opens and closes a dialog
and a toast over the widgets, puts the device list and another screen over them, moves the focus
and rebuilds the look and the background, so a widget memo is proved against all of them.

  python tools/perf/drawbench.py --stage              # build ./stage (DLLs + app copy + HEAD)
  python tools/perf/drawbench.py --ab                 # A/B, head vs working tree, one process
  python tools/perf/drawbench.py --all                # A/B in separate processes + equivalence
  python tools/perf/drawbench.py --all --panel        # the same for the 320x170 panel screen

Every frame writes a sha256 of (frame, basearr, overlays, panel_only); --all compares the two
variants frame by frame, so "0 mismatches" means every frame drawn is byte-identical.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
STAGE = os.path.join(ROOT, "stage")
ZIG = os.environ.get("ZIG") or "zig"
DLLS = (("djeng.c", "djeng.dll", ""), ("czmix.c", "czmix.dll", ""), ("czhdmi.c", "czhdmi.dll", "-ffast-math"))
FRAMES = 200
SR = 44100
FPS = 60.0
HI = [True]                       # HIRES (HDMI) or the built-in panel path
SECTIONS = ("draw", "wave", "jog", "titles", "show")


# ------------------------------------------------------------------ stage

def stage():
    """src/app/*.py + PC DLLs into ./stage; HEAD's czdj.py beside them as czdj_head.py"""
    app = os.path.join(STAGE, "app")
    bn = os.path.join(app, "bin")
    os.makedirs(bn, exist_ok=True)
    for f in os.listdir(os.path.join(ROOT, "src", "app")):
        if f.endswith(".py"):
            shutil.copyfile(os.path.join(ROOT, "src", "app", f), os.path.join(app, f))
    src = subprocess.run(["git", "-C", ROOT, "show", "HEAD:src/app/czdj.py"],
                         capture_output=True, check=True).stdout
    with open(os.path.join(app, "czdj_head.py"), "wb") as f:
        f.write(src)
    for c, dll, extra in DLLS:
        cmd = [ZIG, "cc", "-target", "x86_64-windows-gnu", "-O2"] + ([extra] if extra else []) + \
              ["-shared", "-s", "-std=gnu99", "-Wno-nan-infinity-disabled", "-o", os.path.join(bn, dll),
               os.path.join(ROOT, "src", "native", c)]
        subprocess.run(cmd, check=True)
    print("stage:", app)


# ------------------------------------------------------------------ the app, headless

def _sig(mod, fr):
    """(frame, basearr, overlays, panel_only): the same signature czdj's own TwAB check uses"""
    dr = mod.FastDraw.cur
    out = [hashlib.sha256(memoryview(fr).tobytes()).hexdigest()]
    if dr is not None and dr.fr is fr:
        out.append(None if dr.basearr is None else hashlib.sha256(memoryview(dr.basearr).tobytes()).hexdigest())
        h = hashlib.sha256()
        for o in dr.ov:
            h.update(repr((o[0], o[1], o[8])).encode())
        out.append(h.hexdigest())
        h = hashlib.sha256()
        for p in dr.panel_only:
            h.update(repr(tuple(p[0])).encode())
            h.update(memoryview(p[2]).tobytes())
        out.append(h.hexdigest())
    else:
        out += [None, None, None]
    return out


def _decks(mod, app, rng):
    """two decks loaded with synthetic analysis data and playing at fake positions"""
    import numpy as np
    for d in app.decks:
        n = SR * 180
        wave = rng.integers(8, 250, (n // 100, 4), dtype=np.uint8)
        d.zw = [wave if z == 100 else wave[:len(wave) // (100 // z) * (100 // z)].reshape(-1, 100 // z, 4).max(1)
                for z in mod.ZOOMS]
        img = rng.integers(20, 255, (8, 320, 3), dtype=np.uint8)
        d.ov = (img, (img // 3).astype(np.uint8))
        d.pcm = np.zeros(4096, np.int16)
        d.n = n
        d.info = {"title": "Bench Track %s" % "AB"[d.idx], "artist": "OpenCode worker",
                  "bpm": 120.0 + d.idx, "grid0": 0.05, "gain": 0.0}
        d.title, d.artist = d.info["title"], d.info["artist"]
        d.bpm, d.grid0 = float(d.info["bpm"]), float(d.info["grid0"])
        d.cue, d.pos = float(SR * 8), float(SR * 8)
        d.playing, d.preview, d.end = True, False, False
        d.loop, d.sync, d.trim, d.nudge = None, False, 0.0, 0.0
        d.status, d.progress = "", 0.0
        d.hot = [None, None, None, None]
        d.vis, d.vis_t = None, 0.0
        d.tempo, d.loop_beats = 0.0, 4


def _fake_scroller(mod, app):
    """the real czhdmi Scroller, with no thread and no framebuffer: lane()/clock() still call C.
    The panel half is switched off, panel_titles is on (it never draws in Wide)."""
    import types
    sc = mod.Scroller(app.screen.out, None, 0, 0, 0, 0, 0, 0, None)
    app.screen.scroll = sc
    # panel_motion(): a panel, but not screen.panel; Scroller.mask() sets full_t on it
    sc.panel = types.SimpleNamespace(L=None, full_t=0.0)
    sc.ptitles = True
    return sc


def _phases(app, i):
    """the run walks through the states the mix screen can be in (all deterministic): a cycle is 300 frames,
    so a long run covers every state many times. 0.8.64 adds the overlays a memoised widget must survive:
    a dialog and a toast over the widgets, the device list over them, another screen and back, moved focus,
    and a new look / background (the look, size and screen the memos are keyed on). The panel run (--panel)
    is the other geometry: those two are the sizes the screen has."""
    t = i / FPS
    j = i % 300
    m = _phases.mod
    app.popup = None                     # the dialog that covers rows 40..128 (over both waves and the controls)
    app.quit_ask = app.fxpick = app.edit = None
    app.toast_msg = None
    app.bt["ui"], app.bt["scan"] = "", None
    app.mode = "mix"
    for d in app.decks:
        d.pos = float(SR * 8 + i * SR / FPS)
        d.playing = True
        d.loop, d.loop_beats = None, 4
        d.title, d.artist = "Bench Track " + d.name, "OpenCode worker"
        d.hot = [None, None, None, None]
        d.status, d.progress = "", 0.0
        d.tempo, d.nudge = 0.0, 0.0
        d.level = 0.2 + 0.7 * ((i * 7 + d.idx * 3) % 10) / 9.0   # the channel meters, as on the board
        d.vis, d.vis_t = None, t
    m.MIX.mlevel_l = 0.2 + 0.7 * (i % 9) / 8.0
    m.MIX.mlevel_r = 0.2 + 0.7 * ((i + 3) % 9) / 8.0
    if j < 50:                                  # plain play
        pass
    elif j < 80:                                # a loop, and a tempo change
        for d in app.decks:
            d.loop = (float(SR * 10), float(SR * 12))
            d.loop_beats = 4
            d.tempo = 3.5 if d.idx == 0 else -6.25
    elif j < 100:                               # paused (CUE blinking)
        for d in app.decks:
            d.playing = False
            d.pos = d.cue + 4096
    elif j < 130:                               # hot cues set
        for d in app.decks:
            d.hot = [float(SR * (20 + k)) for k in range(4)]
    elif j < 160:                               # copying
        for d in app.decks:
            d.status = "COPYING"
            d.progress = 0.42
    elif j < 180:                               # a long title: it scrolls on the HDMI lane
        for d in app.decks:
            d.title = "A Very Long Bench Track Title That Overflows The Wide Header Line " + d.name
    elif j < 200:                               # a short loop
        for d in app.decks:
            d.loop = (float(SR * 10), float(SR * 10 + 11025))
            d.loop_beats = 1
    elif j < 215:                               # a dialog opens over the widgets
        app.popup = ("ok", "Bench Mix", "12:34")
    elif j < 225:                               # it closes: the widgets under it must be drawn again
        pass
    elif j < 240:                               # a toast across the lanes
        app.toast_msg, app.toast_t = "Bench toast over both lanes", t + 2.0
    elif j < 252:                               # the device list over the widgets
        app.mode = "menu"
        app.bt["ui"], app.bt["scan"] = "scan", {"i": 0, "t0": t, "done": False, "found": [], "err": ""}
    elif j < 262:                               # another screen, then back: its epoch drops the memos
        app.mode = "help"
    elif j < 285:                               # focus moves: the tempo range and the faders' targets
        app.range_i = (i // 3) % len(m.RANGES)
        m.MIX.deck_db[0] = -3.5 if j < 273 else 2.0
    elif j == 285:                              # a new look and background: the token must start over
        app.look = (app.look + 1) % 6
        app.set_colours()
        app.bg = app.make_bg()


# ------------------------------------------------------------------ CZDJ_C_PCLOCK: the panel field's pixels

# the states the panel's clock fields can be in: plain, an ff mid-second, under 30 s left (red), one second
# left (red, one-digit BPM), no "%" (tempo >= 9.995), a zero tempo, and the end of the track
PC_CASES = ((8.05, 600.0, 0.0, 120.0), (8.0133, 600.0, 3.5, 128.4), (571.5, 600.0, -6.25, 127.99),
            (599.0, 600.0, 9.99, 100.0), (0.0, 600.0, 10.0, 99.5), (12.3456789, 700.0, -0.005, 174.0),
            (5.0, 5.0, 0.0, 60.0))


def _pc_key(pos, dur, tempo, bpm):
    """hd_pclock_set's drawn state, as czhdmi's pclk_one keys it: {elapsed frames, left frames, red, centi}"""
    left = dur - pos
    return (int(max(0.0, pos) * 75) // 75, int(max(0.0, left) * 75) // 75, left < 30.0,
            int(round(tempo * 100)), int(round(bpm * 100)))


def _pc_pack(a):
    import numpy as np
    a = a.astype(np.uint16)
    return ((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)


def pc_box(mod, app, di, pos, dur, tempo, bpm):
    """the four fields of twin_text's tt_clock at scale 1, as panel_clock's strips paste them over the
    baked background: the (18, 100) RGB565 box at (tdx(di, 0), 66), CZDJ_C_PCLOCK's ground truth"""
    import numpy as np
    x, x0 = mod.tdx(di, 3), mod.tdx(di, 0)
    box = _pc_pack(app.bg_wide[66:84, x0:x0 + 100]).copy()
    left = dur - pos
    pt = f"{tempo:+.2f}" if abs(tempo) > 0.005 else " 0.00"
    if abs(tempo) < 9.995:                        # two digits: no room for the % beside a long time
        pt += "%"
    bpm_s = f"{bpm:.2f}"
    rt, el = "-" + mod.mmssf(left), mod.mmssf(pos)
    grey = (70, 80, 100)

    def paste(text, ax, ay, col):
        a = mod._pc_entry(ax, ay, text, col)[2][..., :3]
        dy, dx = ay - 66, ax - x0
        box[dy:dy + a.shape[0], dx:dx + a.shape[1]] = _pc_pack(a)

    paste(pt, x + 3 + mod.seg_width(bpm_s.split(".")[0], 9) - mod.seg_width(pt.split(".")[0], 9),
          66, mod.SEG_ON)
    rx, head = x + 95 - mod.seg_width(rt, 9), rt[:-2]
    rc = mod.SEG_RED if left < 30 else mod.SEG_ON
    paste(head, rx, 66, rc)
    paste(rt[-2:], rx + len(head) * 6, 66, rc)    # the split's head + ff, the 1 px column between them
    paste(bpm_s, x + 3, 75, mod.DECK_COL[di])
    ex, ehead = x + 95 - mod.seg_width(el, 9), el[:-2]
    paste(ehead, ex, 75, grey)                    # 0.8.44: the elapsed field's split too
    paste(el[-2:], ex + len(ehead) * 6, 75, grey)
    gx = int(ex) + len(ehead) * 6 - 1             # panel_clock's 1 px DM_BG column
    g = mod._pc_gap(("gap", gx, 75))[2][..., :3]
    box[75 - 66:75 - 66 + g.shape[0], gx - x0:gx - x0 + g.shape[1]] = _pc_pack(g)
    return box


def pclock_pixels(mod, app):
    """CZDJ_C_PCLOCK: render hd_pclock_set's box into a panel-sized buffer with hd_panel_draw (the panel
    thread's own call) and compare it cell for cell with twin_text's strips (pc_box): both decks, the red
    under 30 s, the ff split and its gap column, and the ff-only tick against a whole redraw."""
    import numpy as np
    L = mod.hd_lib()
    if L is None or getattr(L, "hd_pclock_set", None) is None or L.hd_version() < 23:
        print("pclock pixels: this libczhdmi has no hd_pclock_set (skipped)")
        return 0
    C = mod.C
    vp, i = C.c_void_p, C.c_int
    L.hd_pclock_set.argtypes = [i, i, i, vp, vp, vp]
    L.hd_pclock_off.argtypes = [i]
    L.hd_panel_draw.argtypes = [C.c_double, vp, i, i, i]
    L.hd_pclock_set.restype = L.hd_pclock_off.restype = None
    L.hd_panel_draw.restype = i
    fb = np.zeros((mod.H, mod.W), np.uint16)
    num = (C.c_double * 8)()
    bad = n = ff = 0
    for di in (0, 1):
        bg, tiles = app.clock_assets_lo(di)
        pb, ptiles = mod._ptr(bg), mod._ptr(tiles)
        x0 = mod.tdx(di, 0)
        for pos, dur, tempo, bpm in PC_CASES:
            # the second tick only changes the ff (its own path); past the end C clamps and Python does not
            for step in ((0.0, 1.0 / 75.0) if pos + 1.0 / 75.0 <= dur else (0.0,)):
                if step == 0.0:
                    L.hd_pclock_off(di)
                    fb[:] = 0x1234                # nothing of the box may survive from outside it
                p = pos + step
                num[:] = (p, 0.0, 1000.0, 0.0, 0.0, dur, tempo, bpm)   # speed 0: pos is exact
                L.hd_pclock_set(di, x0, 66, pb, ptiles, num)
                want = pc_box(mod, app, di, p, dur, tempo, bpm)
                probe = None
                if step and _pc_key(pos, dur, tempo, bpm) == _pc_key(p, dur, tempo, bpm):
                    # a cell the ff-only tick must not touch: it survives exactly then
                    probe = np.uint16(0xFFFF if want[1, 8] != 0xFFFF else 0)
                    fb[67, x0 + 8] = probe
                L.hd_panel_draw(1000.0, fb.ctypes.data, mod.W, mod.W, mod.H)
                got = fb[66:84, x0:x0 + 100]
                if probe is not None and got[1, 8] == probe:
                    ff += 1
                    got[1, 8] = want[1, 8]        # the probe, not the lane, owns that cell
                n += 1
                if not np.array_equal(got, want):
                    bad += 1
                    print("pclock pixels: deck %d pos %.4f step %d differs" % (di, pos, step > 0))
    L.hd_pclock_off(0)
    L.hd_pclock_off(1)
    print("pclock pixels: %d boxes (%d ff-only ticks), %d mismatches" % (n, ff, bad))
    return bad


def pclock_armed(mod, app):
    """CZDJ_C_PCLOCK end to end: a Scroller that can write the panel, two loaded decks paused on the mix
    screen. scroll_clocks arms hd_pclock_set (the same 'show and d.loaded' rule), twin_text then queues no
    clock strips at all, and the box hd_panel_draw stamps is pc_box's for the very numbers that were handed
    over. Unloading a deck hands the box back."""
    import types
    import numpy as np
    L = mod.hd_lib()
    if L is None or getattr(L, "hd_pclock_set", None) is None or L.hd_version() < 23:
        print("pclock armed: this libczhdmi has no hd_pclock_set (skipped)")
        return 0
    if not mod.C_PCLOCK:
        print("pclock armed: CZDJ_C_PCLOCK is off (skipped)")
        return 0
    px = np.zeros((mod.H, mod.W), np.uint16)
    panel = types.SimpleNamespace(L=L, full_t=0.0, owned=(),
                                  s=types.SimpleNamespace(mm=bytearray(px.nbytes), stride=mod.W * 2))
    sc = mod.Scroller(app.screen.out, None, 0, 0, 0, 0, 0, 0, panel)
    if not sc.pclocks:
        print("pclock armed: the panel lane did not come up (pclocks False)")
        sc.stop()
        return 1
    app.screen.scroll = sc
    sc.mask(None)
    seen, real = [], sc.pclock

    def rec(k, x=None, y=None, nums=None, refs=None):
        if x is not None:
            seen.append((k, x, y, nums))
        return real(k, x, y, nums, refs)
    sc.pclock = rec
    for d in app.decks:                           # paused: the lane's position is the deck's, exactly
        d.playing, d.preview = False, False
        d.loop, d.status = None, ""
    bad = 0
    for i in range(3):
        for d in app.decks:
            d.pos = float(SR * 8 + i * SR / 75)   # 8 s, then a CD frame a step: the ff moves
        seen.clear()
        app.draw_mix()
        dr = mod.FastDraw.cur
        app.scroll_lanes()
        if sc.pckeep[0] is None or sc.pckeep[1] is None:
            print("pclock armed: frame %d: the lane is not armed" % i)
            bad += 1
        for k, x, y, nums in seen:
            L.hd_panel_draw(nums[2], px.ctypes.data, mod.W, mod.W, mod.H)
            want = pc_box(mod, app, k, nums[0], nums[5], nums[6], nums[7])
            if not np.array_equal(px[66:84, x:x + 100], want):
                print("pclock armed: frame %d deck %d: the box differs" % (i, k))
                bad += 1
        if i == 0:
            app.draw_mix()                        # the armed frame: twin_text queues no clock strips
            dr = mod.FastDraw.cur
            npo = len(dr.panel_only) if dr is not None else 0
            if npo:
                print("pclock armed: %d panel strips queued with the lane armed" % npo)
                bad += 1
    app.decks[0].pcm = None                       # unloaded: the rule hands the box back
    app.draw_mix()
    app.scroll_lanes()
    if sc.pckeep[0] is not None:
        print("pclock armed: the unloaded deck's box was not handed back")
        bad += 1
    sc.stop()
    app.screen.scroll = None
    print("pclock armed: %d mismatches" % bad)
    return bad


class Frozen:
    """the module's clock, still: the same frame draws the same pixels in every run"""
    t = 1000.0

    def __init__(self, real):
        self.real = real

    def monotonic(self):
        return self.t

    def time(self):
        return self.t

    def __getattr__(self, k):
        return getattr(self.real, k)


def _setup(name):
    """import one module and build the headless App the bench drives"""
    os.environ["CZDJ_HIRES"] = "1" if HI[0] else "0"
    os.environ["CZDJ_HDINLINE"] = "1"       # compose in this thread: no worker to wait for
    os.environ["CZDJ_NULL"] = "1"
    os.environ.setdefault("CZDJ_SCRIPT", os.path.join(STAGE, "hb", "keys.txt"))
    os.environ.setdefault("CZDJ_SHOT", os.path.join(STAGE, "bench", "shots"))
    mod = __import__(name)
    app = mod.App()
    app.eng.run = False                     # no mixer thread: the deck positions below are the only clock
    try:
        app.eng.t.join(2.0)
    except Exception:
        pass
    import numpy as np
    _decks(mod, app, np.random.default_rng(1234))
    _phases.mod = mod
    if HI[0]:
        _fake_scroller(mod, app)
    app.mode = "mix"
    return mod, app


def _batch(mod, app, frames, sigs=None):
    """frames of the mix screen; returns (per-section ms lists, cpu ms a frame) and appends sigs"""
    import time as _time
    real = mod.time
    ft = Frozen(real)
    mod.time = ft
    out = {k: [] for k in SECTIONS}
    c0 = _time.process_time()
    try:
        for i in range(frames):
            ft.t = 1000.0 + i / FPS
            _phases(app, i)
            t0 = _time.perf_counter()
            fr = app.draw_mix()
            t1 = _time.perf_counter()
            app.scroll_lanes()
            t2 = _time.perf_counter()
            app.scroll_jogs()
            t3 = _time.perf_counter()
            app.panel_titles()
            t4 = _time.perf_counter()
            app.screen.show(fr)
            t5 = _time.perf_counter()
            for k, v in (("draw", t1 - t0), ("wave", t2 - t1), ("jog", t3 - t2),
                         ("titles", t4 - t3), ("show", t5 - t4)):
                out[k].append(v * 1000.0)
            if sigs is not None:
                sigs.append(_sig(mod, fr))
    finally:
        mod.time = real
    return out, (_time.process_time() - c0) * 1000.0 / frames


def _med(res):
    return {k: round(sorted(v)[len(v) // 2], 3) for k, v in res.items()}


# ------------------------------------------------------------------ modes

def run_one(name, frames, out, tag="0", want_sigs=True):
    mod, app = _setup(name)
    sigs = [] if want_sigs else None
    res, cpu = _batch(mod, app, frames, sigs)
    os.makedirs(out, exist_ok=True)
    d = {"name": name, "frames": frames, "median_ms": _med(res), "cpu_ms": round(cpu, 3),
         "sigs": sigs}
    with open(os.path.join(out, "%s_%s.json" % (name, tag)), "w", newline="") as f:
        json.dump(d, f)
    print(name, tag, json.dumps(d["median_ms"]), "cpu/frame", d["cpu_ms"], flush=True)
    return d


def spawn(name, frames, out, tag, want_sigs=False):
    """one variant in its own process: the two modules must not share caches or a warm CPU"""
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["BENCH_HIRES"] = "1" if HI[0] else "0"
    args = [sys.executable, "-B", os.path.abspath(__file__), "--run", name,
            "--frames", str(frames), "--out", out, "--tag", tag]
    if not want_sigs:
        args.append("--nosig")
    subprocess.run(args, check=True, env=env, stdout=subprocess.DEVNULL)
    with open(os.path.join(out, "%s_%s.json" % (name, tag))) as f:
        return json.load(f)


def compare(a, b):
    """frame by frame, the same pixels, the same overlays"""
    bad = sum(1 for x, y in zip(a["sigs"], b["sigs"]) if x != y)
    print("frames %d  mismatches %d" % (len(a["sigs"]), bad))
    for i, (x, y) in enumerate(zip(a["sigs"], b["sigs"])):
        if x != y:
            print("first mismatch at frame", i, [n for n, p, q in
                  zip(("frame", "basearr", "overlays", "panel_only"), x, y) if p != q])
            break
    return bad


def ab(frames, rounds):
    """A/B in one process: the same run of frames, head then the working tree, alternately"""
    mods = {n: _setup(n) for n in ("czdj_head", "czdj")}
    res = {n: [] for n in mods}
    cpu = {n: [] for n in mods}
    sigs = {"czdj_head": None, "czdj": None}
    for r in range(rounds):
        order = ("czdj_head", "czdj") if r % 2 == 0 else ("czdj", "czdj_head")
        for n in order:
            mod, app = mods[n]
            keep = [] if sigs[n] is None else None
            r0, c0 = _batch(mod, app, frames, keep)
            res[n].append(r0)
            cpu[n].append(c0)
            if keep is not None:
                sigs[n] = keep
    out = {}
    for n in mods:
        m = [_med(x) for x in res[n]]
        out[n] = {"median_ms": {k: min(v[k] for v in m) for k in SECTIONS},
                  "cpu_ms": min(cpu[n])}
    bad = 0 if sigs["czdj"] is None else compare({"sigs": sigs["czdj_head"]}, {"sigs": sigs["czdj"]})
    if bad:
        print("EQUIVALENCE FAILED")
    return out


def report(d):
    new, head = d["czdj"], d["czdj_head"]
    print("new ", json.dumps(new["median_ms"]), "cpu/frame", round(new["cpu_ms"], 3))
    print("head", json.dumps(head["median_ms"]), "cpu/frame", round(head["cpu_ms"], 3))
    for m in SECTIONS:
        h, n = head["median_ms"][m], new["median_ms"][m]
        p = (n - h) / h * 100.0 if h else 0.0
        print("  %-6s %7.3f -> %7.3f ms  %+5.1f%%" % (m, h, n, p))
    tot = (sum(new["median_ms"].values()) - sum(head["median_ms"].values())) / \
        sum(head["median_ms"].values()) * 100.0
    print("  total  %7.3f -> %7.3f ms  %+5.1f%%   (cpu/frame, whole process with the bench's own"
          " threads: %+.1f%%)" % (sum(head["median_ms"].values()), sum(new["median_ms"].values()),
                                  tot, (new["cpu_ms"] - head["cpu_ms"]) / head["cpu_ms"] * 100.0))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", action="store_true")
    ap.add_argument("--run")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--ab", action="store_true")
    ap.add_argument("--tag", default="0")
    ap.add_argument("--nosig", action="store_true")
    ap.add_argument("--panel", action="store_true")
    ap.add_argument("--pclock", action="store_true")
    ap.add_argument("--rounds", type=int, default=4)
    ap.add_argument("--frames", type=int, default=FRAMES)
    ap.add_argument("--out", default=os.path.join(ROOT, "stage", "bench"))
    a = ap.parse_args()
    HI[0] = not a.panel
    if a.stage:
        stage()
        return
    sys.path.insert(0, os.path.join(STAGE, "app"))
    if a.run:
        run_one(a.run, a.frames, a.out, a.tag, not a.nosig)
        return
    if a.ab:
        report(ab(a.frames, a.rounds))
        return
    if a.pclock:                              # CZDJ_C_PCLOCK: the panel clock field's pixels (no frames)
        mod, app = _setup("czdj")
        sys.exit(1 if pclock_pixels(mod, app) else 0)
    if a.all:
        os.makedirs(a.out, exist_ok=True)
        sig = {n: spawn(n, a.frames, a.out, "sig", want_sigs=True) for n in ("czdj_head", "czdj")}
        print("equivalence:", "0 mismatches" if compare(sig["czdj_head"], sig["czdj"]) == 0 else "MISMATCH")
        pclock_pixels(*_setup("czdj"))        # CZDJ_C_PCLOCK: its box against twin_text's strips
        res = {n: [] for n in ("czdj_head", "czdj")}
        for rnd in range(a.rounds):              # alternating order: a slow spell hits both variants
            order = ("czdj_head", "czdj") if rnd % 2 == 0 else ("czdj", "czdj_head")
            for n in order:
                res[n].append(spawn(n, a.frames, a.out, "t%d" % rnd))
        # min over rounds: the fastest round is the one the machine disturbed least
        out = {}
        for n, v in res.items():
            m = [r["median_ms"] for r in v]
            out[n] = {"median_ms": {k: min(x[k] for x in m) for k in SECTIONS},
                      "cpu_ms": min(r["cpu_ms"] for r in v)}
        report(out)


if __name__ == "__main__":
    main()
