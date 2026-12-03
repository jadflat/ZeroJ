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
