"""A/B timing of two jog libraries in one process, alternating rounds.
Usage: python tools/perf/jogab.py <a.dll> <b.dll> [frames] [rounds] [--prof]"""
import ctypes as C, numpy as np, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jogbench as JB

A, B = sys.argv[1], sys.argv[2]
args = [a for a in sys.argv[3:] if not a.startswith("--")]
frames = int(args[0]) if args else 300
rounds = int(args[1]) if len(args) > 1 else 9
D, keep = JB.jogdata()
fbs = [np.zeros((400, 640), np.uint16), np.zeros((400, 640), np.uint16)]
ts = {A: [], B: []}
for r in range(rounds):
    for i, dll in enumerate((A, B) if r % 2 == 0 else (B, A)):
        t, drawn, L = JB.run(dll, frames, D, keep, fbs[(0 if dll == A else 1)])
        ts[dll] += t
for dll in (A, B):
    v = np.array(ts[dll]) * 1e6
    print("%-28s median %7.1f us  mean %7.1f  p10 %6.1f  p90 %7.1f" %
          (os.path.basename(dll), np.median(v), v.mean(), np.percentile(v, 10), np.percentile(v, 90)))
a = np.median(np.array(ts[A]) * 1e6)
b = np.median(np.array(ts[B]) * 1e6)
print("b/a %.3f  (%+.1f%% of a)" % (b / a, 100 * (b / a - 1)))
if "--prof" in sys.argv:
    for i, dll in enumerate((A, B)):
        L = JB.lib(dll)
        if hasattr(L, "hd_jogprof"):
            a_ = (C.c_double * 16)()
            L.hd_jogprof(a_)
            names = ["pre565cpy", "pre8cpy", "mark", "head", "ring", "cue", "hub", "rowdiff"]
            print(os.path.basename(dll), " ".join("%s %.1f" % (n, a_[j] / frames / rounds * 1e6)
                                                  for j, n in enumerate(names)))
