#!/usr/bin/env python3
"""_ptr / _fill variants (czdj.py) micro-benchmark + equivalence.

_ptr current: dict id->(weakref, ptr|None), validated by weakref call.
_fill current: len check, slice-assign (zero-fill + assign when short).

  python tools/perf/ptrfill_test.py
"""
import ctypes
import gc
import statistics
import time
import weakref

import numpy as np

_P = {}
_LAST = [None, None]           # (array, ptr) last-entry cache
_STRONG = {}


def ptr_cur(a):
    e = _P.get(id(a))
    if e is not None and e[0]() is a:
        return e[1]
    if len(_P) > 800:
        _P.clear()
    p = a.ctypes.data if a.flags.c_contiguous else None
    _P[id(a)] = (weakref.ref(a), p)
    return p


def ptr_last(a):
    if _LAST[0] is a:
        return _LAST[1]
    p = ptr_cur(a)
    _LAST[0], _LAST[1] = a, p
    return p


def ptr_strong(a):
    e = _STRONG.get(id(a))
    if e is not None and e[0] is a:
        return e[1]
    if len(_STRONG) > 800:
        _STRONG.clear()
    p = a.ctypes.data if a.flags.c_contiguous else None
    _STRONG[id(a)] = (a, p)
    return p


def ptr_direct(a):
    return a.ctypes.data if a.flags.c_contiguous else None


def fill_cur(a, v):
    n = len(v)
    if n == len(a):
        a[:] = v
    else:
        a[:] = (0,) * len(a)
        a[:n] = v
    return a


def fill_try(a, v):
    try:
        a[:] = v
    except (ValueError, TypeError):
        a[:] = (0,) * len(a)
        a[:len(v)] = v
    return a


def med(fn, reps=9):
    ts = []
    for _ in range(reps):
        t0 = time.perf_counter()
        fn()
        ts.append((time.perf_counter() - t0) * 1e6)
    return statistics.median(ts)


def main():
    arrs = [np.empty((20, 30), np.uint8) for _ in range(30)]
    arrs += [np.empty((200, 200), np.float32) for _ in range(5)]
    noncontig = np.empty((10, 10), np.uint8)[:, ::2]

    bad = 0
    for a in arrs + [noncontig]:
        want = a.ctypes.data if a.flags.c_contiguous else None
        for fn in (ptr_cur, ptr_last, ptr_strong, ptr_direct):
            if fn(a) != want:
                bad += 1
    # id-reuse hazard: drop cached arrays, touch cache again
    tmp = [np.empty((5, 5), np.uint8) for _ in range(50)]
    for a in tmp:
        ptr_cur(a); ptr_last(a); ptr_strong(a)
    del tmp
    gc.collect()
    for a in arrs + [noncontig]:
        want = a.ctypes.data if a.flags.c_contiguous else None
        for fn in (ptr_cur, ptr_last, ptr_strong):
            if fn(a) != want:
                bad += 1
    print("_ptr equivalence mismatches:", bad)

    N = 200000
    seq_distinct = [arrs[i % len(arrs)] for i in range(N)]
    seq_pairs = []
    for i in range(N // 2):
        seq_pairs += [arrs[i % 5], arrs[i % 5]]

    def bench(fn, seq):
        return med(lambda: [fn(a) for a in seq]) / N * 1000  # ns/call

    for label, seq in (("distinct-cycle", seq_distinct), ("same-pair", seq_pairs)):
        print("%-14s cur %.0f ns  last %.0f ns  strong %.0f ns  direct %.0f ns" % (
            label, bench(ptr_cur, seq), bench(ptr_last, seq), bench(ptr_strong, seq), bench(ptr_direct, seq)))

    # _fill equivalence on ctypes arrays
    I = ctypes.c_int
    badf = 0
    rng = np.random.default_rng(7)
    for trial in range(3000):
        ln = int(rng.integers(0, 40))
        vn = int(rng.integers(0, 45))
        v = tuple(int(x) for x in rng.integers(-9, 9, vn))
        a1 = (I * ln)(); a2 = (I * ln)() if ln else (I * 0)()
        # pre-dirty both (zero-fill check needs nonzero start)
        for i in range(ln):
            a1[i] = 7; a2[i] = 7
        try:
            fill_cur(a1, v)
        except Exception:
            continue
        try:
            fill_try(a2, v)
        except Exception as e:
            print("fill_try raised where cur worked:", repr(e)); badf += 1; continue
        if list(a1) != list(a2):
            badf += 1
            if badf <= 3:
                print("fill mismatch len=%d vn=%d %s vs %s" % (ln, vn, list(a1), list(a2)))
    print("_fill equivalence mismatches:", badf)

    A = (I * 16)()
    V = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16)
    Vs = (1, 2, 3)
    print("_fill equal-len: cur %.0f ns  try %.0f ns" % (
        med(lambda: [fill_cur(A, V) for _ in range(20000)]) / 20000 * 1000,
        med(lambda: [fill_try(A, V) for _ in range(20000)]) / 20000 * 1000))
    print("_fill short:     cur %.0f ns  try %.0f ns" % (
        med(lambda: [fill_cur(A, Vs) for _ in range(20000)]) / 20000 * 1000,
        med(lambda: [fill_try(A, Vs) for _ in range(20000)]) / 20000 * 1000))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
