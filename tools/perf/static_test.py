#!/usr/bin/env python3
"""Step-by-step equivalence check for CZDJ_STATIC (the Wide twin's static section replay).

One pass walks the mix screen through the states it can be in: every step changes one thing
(one hot cue, the loop and its size, SYNC / MSTR, every knob / fader / crossfader to its min and
its max, the look, the LCD, the memo epoch, a dialog, a toast, the save banner, an armed
recorder, play / pause, a loaded title and an empty deck, the BT / LAN / WIFI tags) and holds it
HOLD frames, then goes back to the baseline for the next step. The module's clock is frozen, so
the walk is the same in every pass. Each frame writes drawbench's signature (frame, basearr,
overlays, panel_only) and len(dr.ov).

Two passes, in their own processes: CZDJ_STATIC=0 (the draw path as it was) and =1 (replay).
They must be byte-identical frame for frame, and the =1 pass must replay at least half of the
frames that hold a state: a replay that never happens proves nothing.

  python tools/perf/drawbench.py --stage          # the app and the PC DLLs into ./stage
  python tools/perf/static_test.py                # both passes, compared
  python tools/perf/static_test.py --run --static 1 --out stage/static_test/s1.json
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
STAGE = os.path.join(ROOT, "stage")
sys.path.insert(0, HERE)
import drawbench as db                                  # noqa: E402  (the same harness: stage, Frozen, _sig)

FPS = 60.0
SR = 44100
HOLD = 3                                    # frames each step is held
CUEPOS = float(SR * 8)


# ------------------------------------------------------------------ the walk

class Alive:
    """vid.saving is the WAV's closing thread: this one never closes (a save in progress)"""

    def is_alive(self):
        return True


def baseline(m, app):
    """the steady state every step starts from: both decks playing, nothing set"""
    for d in app.decks:
        d.playing, d.preview = True, False
        d.cue = d.pos = CUEPOS
        d.pcm = app._st_pcm[d.idx]
        d.loop, d.sync, d.nudge, d.trim = None, False, 0.0, 0.0
        d.hot = [None, None, None, None]
        d.status, d.progress = "", 0.0
        d.tempo, d.loop_beats = 0.0, 4
        d.vol, d.filt = 0.8, 0.5
        d.kill[0] = d.kill[1] = d.kill[2] = False
        for j in range(3):
            d.eq[j] = 0.5
        d.title, d.artist = "Bench Track " + d.name, "OpenCode worker"
    app.popup = app.quit_ask = app.fxpick = app.edit = None
    app.toast_msg = None
    app.rec_arm = None
    app.vid.fin = None
    app.vid.mux = None
    app.mode = "mix"
    app.bt["ui"], app.bt["scan"] = "", None
    app.ind_tag, app.ind_wifi_on, app.ind_lan_on = "LINE", True, False
    app.eng.master = 0
    m.MIX.xf, m.MIX.mvol, m.MIX.cue_mst = 0.5, 0.7, False
    m.MIX.mlevel_l = m.MIX.mlevel_r = 0.5
    m.MIX.deck_db[0] = m.MIX.deck_db[1] = 0.0
    m.CYBER, m.LIGHT, m.DM_CLEAR = True, False, False
    m.FastDraw.lcd = False


def _hot(a, di, j, on):
    a.decks[di].hot[j] = float(SR * (20 + j)) if on else None


def _loop(a, di, kind):
    p = float(SR * 10)
    a.decks[di].loop = {"off": None, "lit": (p, p), "run": (p, p + 2.0 * SR)}[kind]


def _beats(a, b):
    for d in a.decks:
        d.loop_beats = b


def _eq(d, v):
    for j in range(3):
        d.eq[j] = v


def _kill(d, on):
    for j in range(3):
        d.kill[j] = on


STEPS = (
    # name, change (m, app) -> None
    ("plain play", None),
    ("hot cue A", lambda m, a: _hot(a, 0, 0, True)),
    ("hot cues A+B", lambda m, a: (_hot(a, 0, 0, True), _hot(a, 1, 3, True))),
    ("hot cue B only", lambda m, a: _hot(a, 1, 1, True)),
    ("loop lit", lambda m, a: _loop(a, 0, "lit")),
    ("loop tracing", lambda m, a: _loop(a, 1, "run")),
    ("loop 1/8", lambda m, a: _beats(a, 0.125)),
    ("loop 1/4", lambda m, a: _beats(a, 0.25)),
    ("loop 1/2", lambda m, a: _beats(a, 0.5)),
    ("loop 1", lambda m, a: _beats(a, 1)),
    ("loop 2", lambda m, a: _beats(a, 2)),
    ("loop 4", lambda m, a: _beats(a, 4)),
    ("loop 8", lambda m, a: _beats(a, 8)),
    ("sync A", lambda m, a: setattr(a.decks[0], "sync", True)),
    ("sync B, A MSTR", lambda m, a: setattr(a.decks[1], "sync", True)),
    ("xfader min", lambda m, a: setattr(m.MIX, "xf", 0.0)),
    ("xfader max", lambda m, a: setattr(m.MIX, "xf", 1.0)),
    ("mvol min", lambda m, a: setattr(m.MIX, "mvol", 0.0)),
    ("mvol max", lambda m, a: setattr(m.MIX, "mvol", 1.0)),
    ("cue mst on", lambda m, a: setattr(m.MIX, "cue_mst", True)),
    ("eq min", lambda m, a: [_eq(d, 0.0) for d in a.decks]),
    ("eq max", lambda m, a: [_eq(d, 1.0) for d in a.decks]),
    ("kill on", lambda m, a: [_kill(d, True) for d in a.decks]),
    ("filter min", lambda m, a: [setattr(d, "filt", 0.0) for d in a.decks]),
    ("filter max", lambda m, a: [setattr(d, "filt", 1.0) for d in a.decks]),
    ("gain min", lambda m, a: m.MIX.deck_db.__setitem__(0, -10.0)),
    ("gain max", lambda m, a: m.MIX.deck_db.__setitem__(1, 6.0)),
    ("channel fader min", lambda m, a: [setattr(d, "vol", 0.0) for d in a.decks]),
    ("channel fader max", lambda m, a: [setattr(d, "vol", 1.0) for d in a.decks]),
    ("tempo min", lambda m, a: [setattr(d, "tempo", -m.RANGES[a.range_i]) for d in a.decks]),
    ("tempo max", lambda m, a: [setattr(d, "tempo", m.RANGES[a.range_i]) for d in a.decks]),
    ("meters min", lambda m, a: (setattr(m.MIX, "mlevel_l", 0.0), setattr(m.MIX, "mlevel_r", 1.0))),
    ("look LIGHT", lambda m, a: (setattr(m, "LIGHT", True), setattr(m, "DM_CLEAR", True),
                                 setattr(m, "CYBER", False))),
    ("LCD on", lambda m, a: setattr(m.FastDraw, "lcd", True)),
    ("dm epoch bump", lambda m, a: setattr(a, "dm_epoch", a._st_ep + 1)),
    ("dialog open", lambda m, a: setattr(a, "popup", ("ok", "Bench Mix", "12:34"))),
    ("toast", lambda m, a: (setattr(a, "toast_msg", "Bench toast over the lanes"),
                            setattr(a, "toast_t", 1e6))),
    ("save banner", lambda m, a: (setattr(a.vid, "fin", Alive()), setattr(a.vid, "pct", 42.0))),
    ("REC arm", lambda m, a: setattr(a, "rec_arm", {"kind": "mix", "mode": 1, "at": 0.0,
                                                    "src": None, "warm": False, "t0": 0.0, "shown": -1})),
    ("play / pause blink", lambda m, a: [(setattr(d, "playing", False), setattr(d, "pos", d.cue + 4096))
                                         for d in a.decks]),
    ("long title", lambda m, a: [setattr(d, "title", "A Very Long Bench Title That Scrolls The Wide Lane " + d.name)
                                 for d in a.decks]),
    ("deck B empty", lambda m, a: setattr(a.decks[1], "pcm", None)),
    ("tag BT", lambda m, a: setattr(a, "ind_tag", "BT")),
    ("tag LAN", lambda m, a: setattr(a, "ind_lan_on", True)),
    ("WIFI off", lambda m, a: setattr(a, "ind_wifi_on", False)),
)


def step_frames():
    """(frame index -> the step it belongs to), the same walk the run makes"""
    out = []
    for name, fn in STEPS:
        out += [name] * HOLD
    return out


# ------------------------------------------------------------------ one pass

def run():
    sys.path.insert(0, os.path.join(STAGE, "app"))
    db.HI[0] = True                                    # the HDMI path: the one CZDJ_STATIC replays on
    mod, app = db._setup("czdj")
    app._st_pcm = [d.pcm for d in app.decks]
    app._st_ep = app.dm_epoch
    real = mod.time
    ft = db.Frozen(real)
    mod.time = ft
    sigs, n, steady, play, miss = [], 0, 0, 0, []
    try:
        for name, fn in STEPS:
            for hold in range(HOLD):
                baseline(mod, app)                     # then one change, held
                if fn is not None:
                    fn(mod, app)
                ft.t = 1000.0 + n / FPS
                fr = app.draw_mix()
                app.scroll_lanes()
                app.scroll_jogs()
                app.panel_titles()
                app.screen.show(fr)
                s = db._sig(mod, fr)
                dr = mod.FastDraw.cur
                s.append(len(dr.ov) if dr is not None and dr.ov is not None else -1)
                sigs.append(hashlib.sha256(repr(s).encode()).hexdigest())
                if hold:                               # a state held: what may replay
                    steady += 1
                    if getattr(app, "_st_play", False):
                        play += 1
                    else:
                        miss.append(n)
                n += 1
    finally:
        mod.time = real
    return {"frames": n, "steady": steady, "replay": play, "sigs": sigs, "miss": miss}


def one(static, out):
    os.environ["CZDJ_STATIC"] = static
    d = run()
    d["static"] = static
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", newline="") as f:
        json.dump(d, f)
    print("static_test: CZDJ_STATIC=%s %d frames, %d of %d held replayed"
          % (static, d["frames"], d["replay"], d["steady"]), flush=True)


# ------------------------------------------------------------------ both passes

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--static", default="1")
    ap.add_argument("--out", default=os.path.join(STAGE, "static_test"))
    a = ap.parse_args()
    if a.run:
        one(a.static, a.out)
        return
    os.makedirs(a.out, exist_ok=True)
    res = {}
    for st in ("0", "1"):
        p = os.path.join(a.out, "s%s.json" % st)
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["CZDJ_STATIC"] = st
        subprocess.run([sys.executable, "-B", os.path.abspath(__file__), "--run",
                        "--static", st, "--out", p], check=True, env=env, stdout=subprocess.DEVNULL)
        with open(p) as f:
            res[st] = json.load(f)
    zero, one_ = res["0"], res["1"]
    n = len(one_["sigs"])
    bad = sum(1 for x, y in zip(zero["sigs"], one_["sigs"]) if x != y)
    if len(zero["sigs"]) != n:
        bad += abs(len(zero["sigs"]) - n)
    pct = round(100.0 * one_["replay"] / one_["steady"]) if one_["steady"] else 0
    print("static_test: %d frames, %d mismatches, %d%% replay" % (n, bad, pct))
    names = step_frames()
    for i, (x, y) in enumerate(zip(zero["sigs"], one_["sigs"])):
        if x != y:
            print("static_test: first mismatch at frame %d (%s), held frame %d"
                  % (i, names[i] if i < len(names) else "?", i % HOLD))
            break
    if bad:
        print("static_test: FAIL: %d mismatches" % bad)
        sys.exit(1)
    if pct < 50:
        print("static_test: FAIL: %d%% replay, under 50%% of the %d held frames"
              % (pct, one_["steady"]))
        sys.exit(1)


if __name__ == "__main__":
    main()
