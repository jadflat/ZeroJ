# Native HDMI 60 fps — fps/native

## What changed (all in `src/native/czhdmi.c`)

1. **Row diff now scans 8 bytes at a time** (`diff_row`, used by `hd_diff` and `hd_frame_r`) instead of
   ~6800 `memcmp(24)` calls per frame. A byte→cell map marks exactly the same cells; `prev` ends up
   byte-identical. This is the single biggest win for `show`: the diff went from 0.074 ms to 0.013 ms
   on the PC microbench (5.7x).
2. **`hd_blit` packs two scaled pixels per store** (via `memcpy` of a 32-bit pair) and keeps the same
   row replication. `hd_frame` without overlays: 0.195 → 0.072 ms (2.7x); with 60 overlays:
   0.204 → 0.115 ms (1.8x).
3. **`hd_over` skips transparent runs 8 (ch 1) / 2 (ch 4) pixels at a time** with word loads; blending
   arithmetic is untouched.
4. **`hd_present` replaces the recursive `put_span` with a flat loop** over the eight thread-owned boxes
   (identical interval splitting, no recursion/calls per row), plus a single block `memcpy` for a dirty
   span that covers the whole frame width when `stride == cw`. Pixel output is unchanged; this mainly
   helps the device's slow CPU, PC is memory-bandwidth bound.
5. **`sc_draw` precomputes the dim/loop mode per column once per draw**, keeps a single pass for the
   waveform categories, and precomputes the playhead glow weight per offset. One HDMI lane:
   0.309 → 0.22 ms (1.4x). Panel lanes use the same `sc_draw`, so they get the same gain.

No Python changes, no VERSION bump, no new exported functions, no ABI/version change (`hd_version` 11).

## PC before / after (ShotScreen, `CZDJ_HIRES=1 CZDJ_SCALE=6 CZDJ_HDINLINE=1`, 60 fps, 12 s)

Baseline = original `HEAD` DLL, one run each; after = rebuilt DLL, median of three runs. The app's
`frame`/`show` EMAs are noisy on this PC (two identical builds differ by ~300k shot pixels), so the
ctypes microbench numbers below are the reliable comparison.

| Run | frame before | frame after | show before | show after |
|---|---:|---:|---:|---:|
| view 0, mix.keys | 3.2 ms | 3.8 | 2.6 ms | 2.0 |
| view 0, busy.keys | 2.4 ms | 3.9 | 0.7 ms | 2.7 |
| view 1, mix.keys | 3.7 ms | 6.3 | 2.2 ms | 3.4 |
| view 1, busy.keys | 6.4 ms | 5.8 | 4.0 ms | 2.6 |

ctypes microbench (100–120 calls, medians/means, ms):

| Function | before | after | gain |
|---|---:|---:|---:|
| hd_diff | 0.074 | 0.013 | 5.7x |
| hd_frame (no overlays) | 0.195 | 0.072 | 2.7x |
| hd_frame + 60 overlays | 0.204 | 0.115 | 1.8x |
| hd_present (all dirty) | 0.27–0.33 | 0.28–0.32 | ~1x (bandwidth) |
| hd_scroll_draw (1 lane) | 0.309 | 0.22 | 1.4x |
| hd_jog_draw (forced redraw) | 0.037 | 0.033 | ~1x |

## Pixel proof

The shared harness shots are clock-driven (playheads/waveforms), so two runs of the *same* DLL differ by
hundreds of thousands of pixels; they cannot be used as pinned comparisons. Instead a deterministic
ctypes harness (fixed seeded frames, fixed `now`, ch 1/4 overlays, marks, `hd_frame_r`, sparse/full
dirty with and without thread-owned boxes, one scroll lane, a forced jog redraw) ran the old `HEAD` DLL
and the new DLL in separate processes and hashed every output buffer: **all 14 hashes identical**. A
PNG of the final framebuffer compared with `zj60/bench/diff.py`: `diff_pixels 0 max 0`.

## Expected device gain

The diff + blit work is in `show` (device baseline 11.7 ms). A 2.7–5.7x cut of those stages suggests
roughly 4–6 ms off `show`, i.e. ≈6–8 ms instead of 11.7 ms; the scroll thread should drop from
10.6 ms to ~7–8 ms. The jog thread is unchanged (~12.9 ms) and is now the largest native cost. These
are extrapolations from x86 timings; the device's float/SIMD behaviour may differ.

## Risks / still needs the board

- `hd_present`'s block path is only used for a full-width dirty span with `stride == cw`; the flat
  `present_row` split is exercised by the hash test with owned boxes. Needs a visual check for flicker
  on the real fbdev (the shadow was deliberately kept).
- `diff_row` assumes 8-byte-aligned row starts for the word path; NumPy arrays always are, and an
  alignment check falls back to bytes.
- The word-alpha skip in `hd_over` was verified for ch 1/2/4 with the pinned hash test.
- Device targets (show ≤ 5 ms, scroll ≤ 5 ms, jog ≤ 6 ms) are **not** claimed met: jog needs a separate
  approach, and `show` may still need the shadow-copy removed once the board is available.
- Verify audio late/xrun and fps on the board before merging; no device was touched here.

---

# MIRROR track (branch fps/mirror)


## Summary

`fb_mirror` (the panel -> HDMI mirror) now defaults to **60 fps** instead of 20, with the
`CZDJ_MIRROR_FPS` override untouched (any rate > 0.5 fps still works, including above 60).
The hot loop was rewritten as a portable core shared with a PC benchmark. The output is
**pixel-identical** to the old algorithm on all four synthetic cases (checksums and byte
comparison). No dependency added, no `VERSION` change, launcher untouched.

Files changed/added:

- `src/native/fb_mirror.c` — 60 fps default; Linux-only preamble; geometry/pacing now call
  `mirror_plan_init()` / `mirror_frame()` from the core.
- `src/native/fb_mirror_core.h` — new portable hot loop (row compare, replication, writes).
- `src/native/fb_mirror_bench.c` — new portable PC benchmark + reference implementation.
- `tools/bench_mirror.sh` — one-command build and run of the benchmark.

## Old algorithm (0.7.6)

For every one of the 170 source rows:

1. `memcmp(src_row, prev_row, 640)`; skip the row if equal.
2. `memcpy(prev_row, src_row, 640)`.
3. Per source pixel: inner `for k < 6` loop writing six 16-bit destinations, i.e. 1920
   stores with a per-pixel/per-copy branch.
4. Six `memcpy(dst_row_k, row, 3840)`, recomputing each destination address from
   `(oy + y*scale + k) * dp + ox` every frame.

At 20 fps this cost was hidden. At 60 fps the same work has to fit in 16.7 ms.

## New algorithm

Geometry and the centre crop are resolved **once** in `mirror_plan_init()`: `scale = 6`,
`ow = 1920`, `oh = 1020`, `(ox, oy) = (0, 30)`, and `plan.base = dst + oy*dp + ox`. The
per-frame loop is then:

1. **Row detection:** explicit 64-bit word compare (80 words for a 320-pixel row, loaded
   with `memcpy` to locals so it is alignment/aliasing safe), early-exiting on the first
   differing word. An unchanged row exits after one load instead of a 640-byte `memcmp`.
   This was the largest win on a mostly static panel: ~6x faster than `memcmp` (see below).
2. **Replication:** for `scale == 6` (the shipped geometry), one 64-bit store = four copies
   of the pixel plus one 32-bit store = two copies, per source pixel. No inner `k` loop,
   no per-pixel branch. A generic 64/32/16-bit path handles other scales.
3. **Writes:** six `memcpy` calls of one expanded row (3840 bytes each) into the cached
   `plan.base + y*scale*dp`. No address arithmetic is recomputed inside the row.
4. Unchanged rows are never written; black bars are written once at startup and left alone.

Both row-compare variants remain in the core (`mirror_row_same_memcmp`,
`mirror_row_same_word64`) so a different target can switch by changing one line. The
shipped default is the 64-bit compare.

## PC benchmark

`sh tools/bench_mirror.sh` (zig `x86_64-windows-gnu`, `-O2 -std=gnu99`, same as the aarch64
build). Synthetic 320x170 -> 1920x1080 RGB565 buffers, 600 frames per run, best of 3,
wall time from `clock_gettime(CLOCK_MONOTONIC)`, CPU time from `clock()`.
`MB/s` counts only bytes actually written to the HDMI buffer (changed rows x 1920 x 6 x 2).
Representative run (run-to-run variation about +/-10% on this shared machine):

| variant | scenario | ms/frame | MB/s | us CPU/frame | CPU/wall |
|---|---|---:|---:|---:|---:|
| old (memcmp, per-pixel) | static (0 rows) | 0.033 | 0 | 33 | 1.00 |
| new (memcmp) | static | 0.033 | 0 | 33 | 1.00 |
| **new (word64, shipped)** | static | **0.0055** | 0 | 5 | 0.9 |
| old | 8 changed rows | 0.040 | 4,600 | 42 | 1.00 |
| new (memcmp) | 8 rows | 0.037 | 4,900 | 37 | 1.00 |
| **new (word64, shipped)** | 8 rows | **0.0102** | **17,000** | 10 | 1.00 |
| old | all 170 rows | 0.170 | 22,000 | 170 | 1.00 |
| new (memcmp) | all rows | 0.116 | 33,000 | 116 | 1.00 |
| **new (word64, shipped)** | all rows | **0.115** | **34,000** | 115 | 1.00 |

Speedup: **~6x** for a static/typical panel and **~1.5x** for a full-screen change.
Worst-case write volume: 3.917 MB/frame, i.e. **235 MB/s at 60 fps** (unchanged by the
algorithm — that is the panel image, not overhead). CPU/wall ~1.0 in all cases confirms a
single CPU-bound thread with no hidden waits; the CPU-time column is the CPU proxy.

## Correctness / checksum results

FNV-1a-64 over all 1920 x 1080 destination pixels, plus a byte-for-byte `memcmp` against
the reference (the original per-pixel algorithm) on every case:

| case | rows changed (new / ref) | checksum (new = ref) | result |
|---|---:|---|---|
| first frame (all new) | 170 / 170 | `a0d3aa23aaa1201b` | PASS |
| unchanged frame | 0 / 0 | `a0d3aa23aaa1201b` | PASS |
| one changed row (row 77) | 1 / 1 | `e4ca1dc94d7ae1fb` | PASS |
| full change | 170 / 170 | `9283754f28050fdb` | PASS |

The benchmark also asserts that the top 30 and bottom 30 destination rows (the black bars)
remain zero. All four cases and the bar check pass.

## Expected behaviour on the Pi

- The aarch64 program still builds with the package flags (`-target aarch64-linux-gnu.2.36
  -mcpu=cortex_a53 -O2 -s -std=gnu99`), verified here; it was **not** run on a device.
- PC full-change numbers (~0.115 ms/frame for 3.9 MB) are heap-to-heap copies with large
  caches; the Pi writes uncached framebuffer memory and is a much smaller core. Expect a
  several-fold slowdown (order 1-5 ms/frame worst case), still inside the 16.7 ms budget.
- The launcher starts the mirror at `nice 19`, so it yields to the app. At 60 fps it asks
  for roughly 3% of a core in the PC proxy per frame; on the Pi the absolute CPU share is
  higher and must be measured with the panel app running (both decks playing).
- Startup print is now `MIRROR 320x170 -> 1920x1080 6x at (0,30) 60.0fps`.

## Pacing, tearing and CPU tradeoff

The existing deadline loop is retained: `period = 1e9 / fps` with `nanosleep`, and if a
frame overruns, `next` is reset to *now* so the mirror free-runs instead of bursting to
catch up. There is **no vsync**: the code writes the one HDMI framebuffer that the display
controller is scanning. A write landing during scanout can show a frame with a few rows
from the previous image (tearing). Alternative: DRM atomic page flips with two buffers —
a much larger change needing DRM master/root, more memory and a new dependency path. For a
mirror of a DJ panel, small transient tearing was judged preferable to that complexity,
and the extra 3x frame rate reduces how long any stale row persists. `CZDJ_MIRROR_FPS` can
be lowered to ease CPU/tearing, or raised; neither behaviour hard-codes 60.

## Risks / still needs the device

1. **No device measurement.** Frame time, real CPU% (app + nice-19 mirror), audio late/xrun
   and visible tearing must be checked on the real Cardputer Zero. The 60 fps default is a
   calculated target, not a validated device result.
2. **Source tearing.** The mirror reads the panel framebuffer without a seqlock; if the
   app is mid-`hd_565` write, one output row can mix old and new pixels. At 60 fps this is
   three times as likely as before. It self-corrects on the next frame; no lock exists on
   the app side to fix it cleanly.
3. **Uncacheable framebuffer writes** may dominate on the Pi; if 60 fps cannot be held,
   lower `CZDJ_MIRROR_FPS` rather than reverting the algorithm.
4. **Replug / mode change** handling and the 2 s launcher restart throttle are unchanged.
5. Checksums prove *bit-identical* output for the tested patterns, not for every possible
   RGB565 input; the replication arithmetic is exact for all 16-bit values.
