#!/usr/bin/env python3
"""Per-frame work counts for the mix draw (ctypes calls, Deck field reads, _ptr lookups).

  python tools/perf/ctcount.py [--frames 200] [--module czdj]

Runs the same headless bench as drawbench.py and counts, per frame, how many times each C entry
point is called, how many times each Deck field is read through its ctypes property, and how many
_ptr() lookups the frame does. The patch only wraps existing objects; the run itself is unchanged.
"""
import argparse
import collections
import gc
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)

FIELDS = ("bpm", "grid0", "gain", "tempo", "nudge", "sync_mult", "pos", "rate_now", "trim", "level",
          "filt", "vol", "eq", "kill", "playing", "preview", "sync", "snap", "pfl", "end")


WHERE = [False]
REPEAT = [False]
HASH = [None]                                     # the running per-frame hash of the C calls made
CALLS_LOG = [None]                                # or the (name, arguments) of every call, for --dump


def _wrap_props(mod, cnt):
    for n in FIELDS:
        cn = "ended" if n == "end" else n

        def get(s, _n=cn, _f=n):
            if WHERE[0]:
                f = sys._getframe(1)
                cnt["field:" + _f + " <- " + f.f_code.co_name] += 1
            else:
                cnt["field:" + _f] += 1
            return getattr(s.c, _n)
        setattr(mod.Deck, n, property(get, lambda s, v, _n=cn: setattr(s.c, _n, v)))


def _wrap_c(mod, cnt, libs):
    rep = {}

    def w0(fn, nm, a):
        cnt["c:" + nm] += 1
        h = HASH[0]
        if h is not None:
            h.update(nm.encode())
            ks = []
            for x in a:
                k = _key(x)
                if type(k) is int and abs(k) > 4294967296:
                    k = "PTR"                         # an address: the two runs allocate differently
                ks.append(repr(k))
                h.update(ks[-1].encode())
            if CALLS_LOG[0] is not None:
                CALLS_LOG[0].append((nm, ks))
        if REPEAT[0]:
            k = tuple(_key(x) for x in a)
            old = rep.get(nm)
            if old == k:
                cnt["same:" + nm] += 1
            rep[nm] = k
        return fn(*a)

    for lib in libs:
        if lib is None:
            continue
        for nm in dir(lib):
            if nm.startswith("_"):
                continue
            fn = getattr(lib, nm, None)
            if not callable(fn) or not hasattr(fn, "argtypes"):
                continue

            def w(*a, _fn=fn, _nm=nm):
                return w0(_fn, _nm, a)
            w.argtypes, w.restype = fn.argtypes, fn.restype
            setattr(lib, nm, w)


def _key(v):
    """a comparable fingerprint of one C argument (large arrays by pointer, small ctypes arrays by value)"""
    t = type(v)
    if v is None or t is int or t is float or t is bool or t is str:
        return v
    if t is bytes:
        if v and len(v) % 40 == 0:               # cmix_ov rows: each record ends in a mask address
            b = bytearray(v)
            for o in range(32, len(b), 40):
                b[o:o + 8] = b"\0" * 8
            return (t.__name__, bytes(b))
        return v
    try:
        b = bytes(v)
        if "ulonglong" in t.__name__ or "void_p" in t.__name__:      # a ctypes array of addresses
            return (t.__name__, len(b))
        return (t.__name__, b) if len(b) <= 256 else (t.__name__, len(b), b[:32])
    except Exception:
        return repr(v)


def _libs():
    """every ctypes library object the app made (CMIX, the scroller's, the HDMI one, ...)"""
    import ctypes
    out = []
    for o in gc.get_objects():
        if isinstance(o, ctypes.CDLL) and o not in out:
            out.append(o)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=int, default=200)
    ap.add_argument("--module", default="czdj")
    ap.add_argument("--where", action="store_true")
    ap.add_argument("--repeat", action="store_true")
    ap.add_argument("--dump", default=None)
    a = ap.parse_args()
    WHERE[0] = a.where
    REPEAT[0] = a.repeat
    import drawbench as B
    B.HI[0] = True
    sys.path.insert(0, os.path.join(B.STAGE, "app"))
    mod, app = B._setup(a.module)
    cnt = collections.Counter()
    _wrap_props(mod, cnt)
    _wrap_c(mod, cnt, _libs())
    real_ptr = mod._ptr

    def ptr(x):
        if WHERE[0]:
            cnt["_ptr <- " + sys._getframe(1).f_code.co_name] += 1
        else:
            cnt["_ptr"] += 1
        return real_ptr(x)
    mod._ptr = ptr
    digests = []
    if a.dump:
        CALLS_LOG[0] = []
        real_draw = app.draw_mix

        def draw_mix():                         # one digest per frame: the draw, the prep and the show
            if HASH[0] is not None:
                digests.append([HASH[0].hexdigest(), CALLS_LOG[0]])
            HASH[0] = hashlib.sha256()
            CALLS_LOG[0] = []
            return real_draw()
        app.draw_mix = draw_mix
    B._batch(mod, app, 20)                              # warm the caches
    cnt.clear()
    digests.clear()
    B._batch(mod, app, a.frames)
    if a.dump:
        if HASH[0] is not None:
            digests.append([HASH[0].hexdigest(), CALLS_LOG[0]])
        HASH[0] = None
        with open(a.dump, "w", newline="") as f:
            json.dump(digests, f)
        print("dumped", len(digests), "frames of C calls to", a.dump)
    print("module", a.module, "frames", a.frames)
    tot = 0
    for k in sorted(cnt, key=lambda k: -cnt[k]):
        print("  %-24s %9.2f /frame" % (k, cnt[k] / a.frames))
        tot += cnt[k]
    print("  %-24s %9.2f /frame" % ("ALL", tot / a.frames))


if __name__ == "__main__":
    main()
