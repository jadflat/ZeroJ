# ZeroJ 60 fps — GIL-keeping cmix calls (branch `fps/gil`)

Base: `9076ab8` (merge of `fps/panel` + `fps/fsync` into `fps/integration`), worktree `zj-wt-gil`.
Only `src/app/czdj.py` is changed (15 added lines); no C changes, no `VERSION` bump, no DLL rebuild
needed (`czmix.dll` is already v4, built from the unchanged `src/native/czmix.c`).

## 1. What was converted

All nine UI-thread candidates now go through `ctypes.PYFUNCTYPE`, which **keeps the GIL** across the
C call. A plain `ctypes` CDLL call drops it, and the panel worker measured 1700 µs instead of 1.3 µs
when a background thread was running.

* v2 draw calls (wrapped after their `argtypes` are declared): `cmix_copy`, `cmix_overview`,
  `cmix_wave`, `cmix_blit_rgb`, `cmix_put_rgba`, `cmix_jog`.
* v3 / CDRAW calls (wrapped after their `argtypes`/`restype` are declared): `cmix_wave_x`, `cmix_ovx`,
  `cmix_box`.
* The v4 panel calls `cmix_rgba`, `cmix_mask`, `cmix_rect` were already `PYFUNCTYPE` in the base and
  are untouched (they act as a control).

A single helper does the wrapping; the signature is read off the CDLL function itself, so **argtypes
and restype are unchanged element-for-element and in order** (verified against the pre-change module:
all 12 signatures and raw C addresses are equal; `PYFUNCTYPE` merely exposes `argtypes` as a tuple
instead of a list, which has no effect on calls).

* `czhdmi` / NativeOut and `JogHi` CDLL calls are deliberately **left GIL-releasing**: they run on the
  worker thread and must let the Python UI run.
* `cmix_jog` is also handed to the C scroller as a raw pointer via `C.cast(..., c_void_p)`. The cast
  yields the **same address** for both wrapper types (checked: `0x7ffea8b12ce0` in both), so the C
  thread that calls it directly is unaffected by the Python-side wrapper.
* `cmix_copy_rows` / `cmix_fill` stay plain CDLL: v2-only declarations; `copy_rows` is only used in the
  `CZDJ_CDRAW=0` fallback, and neither was in the candidate list.

## 2. Deterministic pixel-equivalence proof (not the dynamic shots)

Standalone `bench.py` (kept outside the worktree): 12 functions called with fixed buffers/arguments,
output frame hashed with SHA-256. Three alternating runs of each registration mode:

```
plain (CDLL)  8ee992a5320073df79d2915c85d47be65b7ae269be23d6e63bc8ac27791a8451
gil   (PYFT)  8ee992a5320073df79d2915c85d47be65b7ae269be23d6e63bc8ac27791a8451
```

Six runs, six identical hashes — **no visual change**. The harness shots were not used: they are
taken while the deck plays and differ between two runs of the unchanged code.

## 3. Call latency, competing Python thread (the decisive number)

`bench.py`, sys switch interval 0.002 s (as in `App.main`), 200 calls/function, median of the medians
of 3 alternating plain/gil runs. Micrometers per call:

| call | plain CDLL (GIL dropped) | PYFUNCTYPE (GIL kept) | ratio |
|---|---:|---:|---:|
| `cmix_copy` | **15 467 µs** | **3.6 µs** | ~4300× |
| `cmix_jog` | 15 508 µs | 12.4 µs | ~1250× |
| `cmix_wave_x` | 15 512 µs | 25.5 µs | ~610× |
| `cmix_wave` | 15 540 µs | 34.5 µs | ~450× |
| `cmix_overview` | 18.5 µs | 2.0 µs | 9.2× |
| `cmix_ovx` | 18.6 µs | 2.1 µs | 8.8× |
| `cmix_blit_rgb` | 13.9 µs | 1.1 µs | 12.6× |
| `cmix_put_rgba` | 13.7 µs | 2.0 µs | 6.8× |
| `cmix_box` | 12.2 µs | 1.5 µs | 8.1× |
| `cmix_rgba` / `mask` / `rect` (control) | 4.4 / 4.2 / 4.0 µs | 1.8 / 2.0 / 1.8 µs | ~2.2× |

The heavy calls' ~15 ms is the wait to reacquire the GIL from a CPU-bound Python thread; the OS
scheduler quantum dominates on Windows. With **no** competing thread, plain and GIL-keeping calls
are the same within noise (`copy` 3.50→3.30 µs, `wave` 33.3→33.4 µs, `jog` 12.0→11.9 µs) — the
change removes a stall, it does not make the C work faster.

In-app timers (temporary monkeypatch wrapper around every CMIX function, same app args/config as the
harness) agree: means move by only a few percent, but per-call **maxima drop** (e.g. panel view 1
`cmix_copy` 159.5→76.5 µs, `cmix_jog` 130.4→68.7 µs; `cmix_wave_x` 119.2→80.6 µs). Native inline
means are essentially unchanged, as expected with no competing worker thread.

## 4. Harness runs — medians of 3 alternating runs (`CZDJ_STATS`)

Shared `zj60/bench/run.sh`, 12 s `mix.keys` / `busy.keys`, 60 fps cap. Each variant was run
before/after alternately. frame / show in ms:

| scenario | before frame (3 runs) | median | after frame (3 runs) | median | fps busy before→after |
|---|---|---:|---|---:|---|
| panel view 1, mix | 1.8 / 0.8 / 0.0 | 0.8 | 1.4 / 0.9 / 0.8 | 0.9 | 64.0 → 63.9 |
| panel view 1, busy | 2.3 / 0.3 / 0.9 | 0.9 | 0.3 / 0.0 / 0.0 | 0.0 | 63.9 → 64.1 |
| panel view 0, mix | 1.3 / 2.1 / 0.5 | 1.3 | 0.3 / 0.3 / 0.4 | 0.3 | 64.0 → 64.0 |
| HIRES view 1, inline, mix | 3.2 / 4.1 / 5.0 | 4.1 | 5.4 / 7.8 / 3.3 | 5.4 | 62.0 → 61.7 |

The PC frame number is not a reliable measure here: `time.monotonic()` has 15.6 ms granularity on
Windows and the spread is larger than the effect. A second alternating set of three for the HIRES
case gave before 7.9 / 7.3 / 3.7 and after 6.2 / 6.7 / 7.3 (6-run medians frame 4.55→6.45, show
2.6→4.1, fps busy 61.75→61.75). That possible HIRES regression is **inconclusive**: pairwise
differences change sign, and the in-app per-call timers show no consistent slowdown there. The
microbench and the unchanged no-contention call timings show the code cannot make the C work slower.

## 5. Smoke matrix

`/tmp/opencode/zj-wt-verify/tools/fps60/run_matrix.sh` on the changed app, `mix,busy`:

```
PASS panel-v0-mix / panel-v1-mix / panel-v0-busy / panel-v1-busy
PASS native-inline-v0-mix / native-inline-v1-mix / native-inline-v0-busy / native-inline-v1-busy
PASS native-async-v0-mix / native-async-v1-mix / native-async-v0-busy / native-async-v1-busy
MATRIX PASS: 12/12 runs
```

No view crashed; no traceback in any `run.out`.

## 6. Risks

* The GIL is now held during the C draw calls. Python threads (indicator loop, radio, USB scan,
  metadata) cannot run during `cmix_jog` / `cmix_wave` / `cmix_wave_x`. On the much slower device
  those calls are longer, so this could cost key/audio responsiveness; that is the main thing to
  check on the board.
* `czhdmi`/NativeOut stay GIL-releasing on purpose — changing them would stall the Python UI.
* `cmix_jog`'s raw C pointer is unchanged, so the scroller threads behave as before.
* `cmix_copy_rows` remains GIL-releasing in the `CZDJ_CDRAW=0` fallback.
* The v4 registrations in the base carry small pre-existing argtype-count quirks (`cmix_mask` 12 vs
  the C function's 11, `cmix_rect` 14 vs 15); untouched here.
* PC numbers are a hint, not a proof; the device is the arbiter.

## 7. What must be checked on the board

1. Key/audio latency with both decks playing and the UI-thread GIL held through `cmix_jog` /
   `cmix_wave`: no missed keys, no `late`/`xrun`, no stutter.
2. Panel `fps busy` and frame time with the real background Python threads and the C scroll/jog
   threads (the PC has no equivalent contention profile).
3. Native/HDMI async: confirm the czhdmi worker still makes progress and the UI stays responsive
   (those calls were deliberately left GIL-releasing).
4. Confirm the scroll / pjog threads still receive and call the `cmix_jog` pointer correctly.
5. Visual identity on panel and HIRES with **deterministic** content (live shots are not
   reproducible). The SHA-256 equivalence above is the PC-side proof.
6. `build_deb.py` must build the v4 `libczmix.so` from the unchanged `src/native/czmix.c`; no new
   library version is required by this change.

## 8. Not verified

* No device run (the board window is later); all numbers are PC proxies.
* The HIRES inline harness difference is not resolved — see section 4; no further experiments were
  run before this commit.
* End-to-end dynamic shots were not compared (non-reproducible by design).
