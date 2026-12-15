#!/usr/bin/env python3
"""CZDJ_HDPAGES (0.8.67) on the PC: equivalence and bytes-per-frame, on the drawbench scenes.

The bench stages the app exactly like drawbench.py and drives the Twin CDJ Wide screen with two decks
playing (dialog, toast, device list, other screen, new look: the same 300-frame cycle), HIRES, no
threads, and the module clock frozen, so a run is repeatable and the two variants can be compared frame
by frame. The framebuffer here is a plain numpy array of the HDMI geometry, so what C writes into it is
what the screen would show.

  python tools/perf/drawbench.py --stage       # once: ./stage (the DLLs and the app copy)
  python tools/perf/hdpages_eq.py              # the same frames with CZDJ_HDPAGES=0 and 1:
                                               #   per-frame sha256 of the framebuffer, 0 mismatches wanted
                                               #   the frame's median phases, and the bytes/pages C wrote

The counters are czhdmi's own (hd_pages_stat): bytes handed to the framebuffer, bytes really written,
4 KB pages touched, of those the pages whose bytes changed.
"""
import hashlib
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
STAGE = os.path.join(ROOT, "stage")
FRAMES = 200


def _run(hp, frames, out):
    """one variant in its own process: this module re-entered with --run"""
    env = dict(os.environ)
    env["CZDJ_HDPAGES"] = "1" if hp else "0"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    args = [sys.executable, "-B", os.path.abspath(__file__), "--run", "1" if hp else "0",
            "--frames", str(frames), "--out", out]
    subprocess.run(args, check=True, env=env)
    with open(os.path.join(out, "hp%s.json" % ("1" if hp else "0"))) as f:
        return json.load(f)


def _frames(name, frames):
    """drawbench's app, screen and phases; per frame: the frame's phases, the framebuffer's hash, what C
    wrote into it (CZDJ_HDPAGES only)"""
    import ctypes
    sys.path.insert(0, HERE)
    sys.path.insert(0, os.path.join(STAGE, "app"))
    hb = os.path.join(STAGE, "hb")
    os.makedirs(hb, exist_ok=True)
    if not os.path.exists(os.path.join(hb, "keys.txt")):      # drawbench's scripted keys: none
        with open(os.path.join(hb, "keys.txt"), "w", newline="") as f:
            f.write("# empty: no scripted keys\n")
    import drawbench as db
    db.HI[0] = True
    mod, app = db._setup(name)
    ft = db.Frozen(mod.time)
    real = mod.time
    mod.time = ft
    L = app.screen.out.L
    stat = getattr(L, "hd_pages_stat", None)
    c = None
    if stat is not None:
        stat.argtypes = [ctypes.c_void_p, ctypes.c_int]
        stat.restype = None
        c = (ctypes.c_ulong * 4)()
    fb = app.screen.fb
    fbaddr = fb.ctypes.data
    out = {k: [] for k in db.SECTIONS}
    tot = [0, 0, 0, 0]
    sigs = []
    t0 = time.perf_counter()
    try:
        for i in range(frames):
            ft.t = 1000.0 + i / db.FPS
            db._phases(app, i)
            a = time.perf_counter()
            fr = app.draw_mix()
            b = time.perf_counter()
            app.scroll_lanes()
            c1 = time.perf_counter()
            app.scroll_jogs()
            d = time.perf_counter()
            app.panel_titles()
            e = time.perf_counter()
            # the C draw threads' own writers (the board runs them beside the compose; here, once a frame):
            # the two wave lanes, the jogs, the LCD clocks and the scrolling titles, all into the fb
            cw, chh = mod.W * mod.SCALE, mod.H * mod.SCALE
            scl = getattr(app.screen, "scroll", None)
            if scl is not None and fbaddr:
                for fn in ("hd_scroll_draw", "hd_jog_draw", "hd_clock_draw", "hd_text_draw"):
                    f = getattr(scl.L, fn, None)
                    if f is not None:
                        f(ft.t, *(([mod.SCALE] if fn in ("hd_scroll_draw", "hd_clock_draw") else []) +
                                  [fbaddr, cw, 0, 0, cw, chh]))
            app.screen.show(fr)
            f = time.perf_counter()
            for k, v in (("draw", b - a), ("wave", c1 - b), ("jog", d - c1),
                         ("titles", e - d), ("show", f - e)):
                out[k].append(v * 1000.0)
            sigs.append(hashlib.sha256(memoryview(fb).tobytes()).hexdigest())
            if stat is not None:
                stat(c, 1)
                for k in range(4):
                    tot[k] += c[k]
    finally:
        mod.time = real
    cpu = (time.perf_counter() - t0) * 1000.0 / frames
    return {"median_ms": {k: round(sorted(v)[len(v) // 2], 3) for k, v in out.items()},
            "cpu_ms": round(cpu, 3), "sigs": sigs,
            "bytes_frame": [round(tot[k] / frames) for k in range(4)]}


def main():
    ap = sys.argv[1:]
    frames = FRAMES
    if "--frames" in ap:
        frames = int(ap[ap.index("--frames") + 1])
    out = os.path.join(STAGE, "hppages")
    os.makedirs(out, exist_ok=True)
    if "--run" in ap:
        hp = ap[ap.index("--run") + 1] == "1"
        d = _frames("czdj", frames)
        with open(os.path.join(out, "hp%s.json" % ("1" if hp else "0")), "w", newline="") as f:
            json.dump(d, f)
        print("HDPAGES=%d %s cpu/frame %.3f" % (hp, json.dumps(d["median_ms"]), d["cpu_ms"]), flush=True)
        return
    a, b = _run(False, frames, out), _run(True, frames, out)
    bad = sum(1 for x, y in zip(a["sigs"], b["sigs"]) if x != y)
    print("frames %d  framebuffer mismatches %d" % (len(a["sigs"]), bad))
    for i, (x, y) in enumerate(zip(a["sigs"], b["sigs"])):
        if x != y:
            print("first mismatch at frame", i)
            break
    print("off  %s cpu/frame %.3f" % (json.dumps(a["median_ms"]), a["cpu_ms"]))
    print("on   %s cpu/frame %.3f" % (json.dumps(b["median_ms"]), b["cpu_ms"]))
    if b.get("bytes_frame"):
        ba, wr, pa, pw = b["bytes_frame"]
        print("a frame: %d B handed to the fb, %d B written (%.1f%% skipped)"
              % (ba, wr, 100.0 * (ba - wr) / ba if ba else 0.0))
        print("         %d pages touched of the %d the frame's rect is, %d changed (%.1f%% not copied)"
              % (pa, 1920 * 1020 * 2 // 4096, pw, 100.0 * (pa - pw) / pa if pa else 0.0))


if __name__ == "__main__":
    main()
