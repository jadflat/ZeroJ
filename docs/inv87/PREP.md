# 0.8.87 prep: _prepare's GIL holds

Measured on the PC (Windows, Python 3.12, `sys.setswitchinterval(0.002)`), staging `czdj` with
`tools/perf/loadbench.py`'s synthetic 180 s cached track. GIL hold is the worst gap seen by a
1 ms ticker thread (`time.sleep(0)` polling `perf_counter`) running during `App._prepare`;
total is the `_prepare` call in ms (median of 7, warm cache). Two inputs:

- `loadbench`: the existing fixture (`wave` 79380x4, the harness's `n // 100` rows).
- `real180`: a realistic 180 s analysis (`wave` 18000x4, the analyser's 100 rows/s).

## Before (0.8.86)

Per-step `perf_counter` (loadbench fixture, ms):

| step | ms | GIL |
|---|---:|---|
| `djanalyze.load` (npz read) | 1.4 | mostly file/zip I/O; small numpy work holds |
| `os.utime` + `np.memmap` | 0.3 | syscall / mmap only |
| zoom waveforms `zw` (`wave.reshape(...).max(axis=1)`) | 4.2 | whole-array reduction holds the GIL (~2 ms per k>1 op) |
| `make_overview` | 3.6 | 320-column Python loop: slice + `max` + `mean` + 3 stores per column, held throughout, plus `percentile`/`clip`/cmp |
| `loud` (`np.nonzero`) + `bar_at` | 0.1 | short numpy call |

cProfile (5 calls) agrees: `ndarray.max` 23 ms, `ndarray.mean` ~15 ms, `make_overview` 25 ms,
`djanalyze.load` 12 ms. On the board the many small numpy calls in the 320-column loop and the
whole-array reductions are much slower (~50x Python/numpy call overhead), which is the 1.93 s
`[load] deck A prepared in 1.93 s`.

## Changes (each behind its own switch, default 1; 0 = exact old code)

- `CZDJ_PREPZW` (`PREPZW`): zoom reductions (`k > 1`) write into a preallocated array in chunks of
  512 output rows, with `time.sleep(0)` between chunks. `k == 1` still returns `wave` itself.
- `CZDJ_PREPOV` (`PREPOV`): `make_overview` vectorised for `n >= W` (the `n < W` edge keeps the old
  loop): first band via `np.maximum.reduceat` on the same `linspace` edges, bands 1..3 via a
  float64 cumsum of the uint8 rows in 4096-row chunks with `time.sleep(0)` between, differed at
  `starts`/`ends`, then the exact same `/count * 1.25`, percentile, clip and idx construction.
  Slicing / minimum compare / `percentile` are kept in the same order and dtypes, so the returned
  `(img, dim, idx)` arrays are byte-identical.

`tools/perf/prep_eq.py` calls `_prepare` old vs new for four synthetic tracks (180 s, 240 s, 8 s
and 1 s — including `n < W`, cues and a stored grid0) and compares every returned object
(arrays shape/dtype/`np.array_equal`, dict keys/values, tuples, scalars):
`prep_eq: 0 mismatches`.

## After (0.8.87)

| input | version | total ms (median) | worst GIL gap ms (median / max) |
|---|---|---:|---:|
| loadbench (79380 rows) | old | 12.0 | 2.6 / 4.5 |
| loadbench (79380 rows) | new | 12.0 | 1.2 / 1.3 |
| real180 (18000 rows) | old | 6.9 | 3.3 / 3.8 |
| real180 (18000 rows) | new | 4.5 | 1.1 / 1.6 |

The remaining ~1.1 ms floor is the ticker's own 1 ms interval. Biggest remaining single call is
`djanalyze.load` (npz read, ~1.4 ms PC, mostly I/O that already releases the GIL); it was left
alone so the cache format/read path is unchanged.
