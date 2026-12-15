#!/usr/bin/env python3
"""PC proof for GcCtl (garbage-collector control; the default since 0.8.73, CZDJ_GC=off disables).

Runs the real App.main() headless, through the staged czdj module, three times: with CZDJ_GC=off
(the stock collector), with CZDJ_GC=freeze (the w4 policy) and with CZDJ_GC=sched (the w10 default:
gc.disable() at the settle, every pass scheduled by the loop). The staged FrameDbg is replaced by a
frame gate, so gc.callbacks can tell a collection inside a frame from one between frames, and a
whole run is 20000 frames at the PC's fastest pace after a 600-frame stretch at 60 fps (where a
frame ends with time to spare and the idle pass is allowed to run). Two settle() calls at frame 3000
and 12000 stand in for finished track loads.

  python tools/perf/drawbench.py --stage
  python tools/perf/gcfreeze.py                 # all three variants, 600 + 20000 frames
  python tools/perf/gcfreeze.py --frames 500 --long 5000
"""
import argparse
import ctypes
import gc
import json
import os
import subprocess
import sys
import time
import tracemalloc

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
STAGE = os.path.join(ROOT, "stage")
APP = os.path.join(STAGE, "app")
BUSY, LONG = 600, 20000


class Gate:
    """the frame gate: the loop's fd, and a gc.callbacks counter that knows when a frame is open"""

    def __init__(self, mod, frames, busy):
        self.mod, self.frames, self.busy = mod, frames, busy
        self.stress = 0
        self.open = False
        self.n = [0, 0, 0]
        self.inf = [0, 0, 0]          # inside a frame's own work
        self.out = [0, 0, 0]          # between frames
        self.idle = [0, 0, 0]         # inside the CZDJ_GC=freeze idle pass
        self.settled = 0
        self.mem0 = None
        self.cpu0 = self.wall0 = 0.0
        self.t_cpu = time.process_time()
        self.t_wall = time.perf_counter()
        gc.callbacks.append(self.cb)

    def cb(self, phase, info):
        if phase != "start":
            return
        g = info.get("generation", 0)
        if g < 3:
            self.n[g] += 1
            if getattr(self, "in_idle", False):
                self.idle[g] += 1
            elif self.open:
                self.inf[g] += 1
            else:
                self.out[g] += 1

    # the four calls App.main() makes on its fd
    def start(self):
        self.open = True

    def end(self):
        self.open = False
        self.frames += 1
        if self.frames < self.busy and self.stress:  # allocations a busy screen makes, for the policy
            for i in range(self.stress):
                d = [i]
                d.append(d)
        if self.frames == self.busy:                # 60 fps stretch over: go as fast as the PC can
            self.mod.FPS, self.mod.IDLE_FPS = 0, 1000
            cur, _peak = tracemalloc.get_traced_memory()
            self.mem0 = (cur, rss_kb())
            self.cpu0, self.wall0 = time.process_time(), time.perf_counter()
        if self.frames in (3000, 12000) and self.mod.GCCTL is not None:
            self.mod.GCCTL.settle()                 # a finished track load, for real
            self.settled += 1
        if self.frames >= self.limit:
            self.ctl.run = False

    def finish(self):
        cur, _peak = tracemalloc.get_traced_memory()
        m0, r0 = self.mem0
        cpu = time.process_time() - self.cpu0
        wall = time.perf_counter() - self.wall0
        nfr = max(1, self.frames - self.busy)
        return {"frames": self.frames, "busy_frames": self.busy, "gc": self.n,
                "gc_in_frame": self.inf, "gc_idle": self.idle, "gc_out": self.out,
                "settles": self.settled,
                "count": list(gc.get_count()), "enabled": gc.isenabled(),
                "traced_kb": [round(m0 / 1024), round(cur / 1024)],
                "rss_kb": [r0, rss_kb()], "cpu_ms_frame": round(cpu * 1000.0 / nfr, 3),
                "wall_s": round(wall, 2)}

    # FrameDbg's other hooks: bookkeeping only
    def add(self, name, ms):
        pass

    def sync(self, name, secs):
        pass


def rss_kb():
    if sys.platform != "win32":
        return 0
    class PMC(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("faults", ctypes.c_ulong)] + \
                   [(n, ctypes.c_size_t) for n in ("peakws", "ws", "qpeakpaged", "qpaged",
                                                   "qpeaknon", "qnon", "pagefile", "peakpagefile")]
    pm = PMC()
    pm.cb = ctypes.sizeof(PMC)
    ok = ctypes.WinDLL("kernel32").K32GetProcessMemoryInfo(
        ctypes.c_void_p(-1), ctypes.byref(pm), pm.cb)
    return pm.ws // 1024 if ok else 0


def child(frames_busy, frames_long, stress):
    if sys.platform == "win32":
        ctypes.windll.winmm.timeBeginPeriod(1)
    os.environ.update({"CZDJ_HIRES": "1", "CZDJ_HDINLINE": "1", "CZDJ_NULL": "1",
                       "CZDJ_FRAMEDBG": "1",
                       "CZDJ_SHOT": os.path.join(STAGE, "bench", "shots")})
    script = os.path.join(STAGE, "hb", "gc_keys.txt")
    os.makedirs(os.path.dirname(script), exist_ok=True)
    with open(script, "w", newline="") as f:
        f.write("900 quit\n")
    os.environ.setdefault("CZDJ_SCRIPT", script)
    sys.path.insert(0, APP)
    import drawbench as DB
    import czdj as mod

    cls = [None]                                  # the gate the loop's fd will be
    mod.FrameDbg = lambda: _Fd(cls[0])            # before App(): its fd is made in __init__
    gate = Gate(mod, 0, frames_busy)
    gate.stress = stress
    cls[0] = gate
    app = mod.App()
    app.eng.run = False
    try:
        app.eng.t.join(2.0)
    except Exception:
        pass
    import numpy as np
    DB._decks(mod, app, np.random.default_rng(1234))
    DB._phases.mod = mod
    DB._fake_scroller(mod, app)
    app.mode = "mix"
    if mod.GCCTL is not None:
        mod.GCCTL.settle()                        # what main() does before the loop
        idle = mod.GCCTL.idle

        def idle_count(*a, _g=gate, _f=idle, **k):
            _g.in_idle = True
            try:
                return _f(*a, **k)
            finally:
                _g.in_idle = False
        mod.GCCTL.idle = idle_count
    gate.ctl, gate.limit = app, frames_busy + frames_long
    tracemalloc.start()
    app.main()
    return gate.finish()


class _Fd:
    """App.main()'s fd, forwarding to the gate"""

    def __init__(self, gate):
        self.g = gate

    def start(self):
        self.g.start()

    def end(self):
        self.g.end()

    def mark(self, name):
        pass

    def add(self, name, ms):
        pass

    def sync(self, name, secs):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", choices=("on", "off", "sched"))
    ap.add_argument("--frames", type=int, default=BUSY)
    ap.add_argument("--long", type=int, default=LONG)
    ap.add_argument("--stress", type=int, default=200, help="cyclic allocations per 60 fps frame")
    ap.add_argument("--stage", action="store_true")
    a = ap.parse_args()
    if a.run:
        print("GCJSON " + json.dumps(child(a.frames, a.long, a.stress)), flush=True)
        return
    if a.stage or not os.path.isdir(APP):
        sys.path.insert(0, HERE)
        import drawbench as DB
        DB.stage()
    if sys.platform == "win32":
        ctypes.windll.winmm.timeBeginPeriod(1)
    out = {}
    for tag in ("off", "on", "sched"):
        env = dict(os.environ)
        env["CZDJ_GC"] = {"off": "off", "on": "freeze", "sched": "sched"}[tag]
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        p = subprocess.run([sys.executable, "-B", os.path.abspath(__file__), "--run", tag,
                            "--frames", str(a.frames), "--long", str(a.long),
                            "--stress", str(a.stress)],
                           capture_output=True, text=True, env=env)
        line = next((x for x in p.stdout.splitlines() if x.startswith("GCJSON ")), None)
        if line is None:
            print(p.stdout[-3000:], p.stderr[-3000:])
            raise SystemExit("run %s failed" % tag)
        out[tag] = json.loads(line[7:])
        print("%-3s %s" % (tag, json.dumps(out[tag])), flush=True)
    for k in ("gc_in_frame", "gc_idle", "gc_out", "gc", "settles", "traced_kb", "rss_kb",
              "cpu_ms_frame", "wall_s"):
        print("  %-12s off %-26s on %-26s sched %s" % (k, json.dumps(out["off"][k]),
                                                      json.dumps(out["on"][k]),
                                                      json.dumps(out["sched"][k])))
    print("gen2 in frame work, CZDJ_GC=freeze:", out["on"]["gc_in_frame"][2], "sched:",
          out["sched"]["gc_in_frame"][2], "(off:", out["off"]["gc_in_frame"][2], ")  idle passes:",
          sum(out["on"]["gc_idle"]), " gen2 total on:", out["on"]["gc"][2],
          " sched:", out["sched"]["gc"][2], "enabled:", out["sched"]["enabled"])


if __name__ == "__main__":
    main()
