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

---

# VERIFY track (branch fps/verify)


Branch `fps/verify`, worktree `zj-wt-verify`, app source at `104d409` (v0.7.7).
No application source, native code or `VERSION` was changed. Only
`tools/fps60/` and this report are new.

The device was not available for this job: no SSH, no device run, no network.
The device numbers quoted below are the shared 2026-12-03 baseline from
`zj60/README.md` (v0.7.6, real Cardputer Zero). Everything else was measured on
this PC with the new harness.

---

## 1. PC baseline matrix

Command:

```sh
sh tools/fps60/run_matrix.sh \
  --out tools/fps60/baseline/head-104d409 \
  --music <music with two tracks> --cache <warm analysis cache>
```

12 runs: panel `view 0/1`, NATIVE inline `view 0/1`, NATIVE async `view 0/1`,
each with `mix` and `busy`. Each run has its own config, cache copy and shots.
Raw results are in `tools/fps60/baseline/head-104d409/` (`summary.md`,
`summary.csv`, per-run `run.out` and `stats.json`).

`frame` / `show` are milliseconds; `late` is the main loop's dropped 60 Hz slots
(not audio late); CPU is the app process. One sample per cell. The machine was
shared with another worktree while this matrix ran, and repeat matrices varied by
up to ~4 ms in individual cells (for example panel v0 busy 0.4 -> 1.6 ms,
NATIVE async v1 busy 1.4 -> 4.7 ms). Treat small cell differences as noise and,
for A/B work, run on an idle machine and compare medians of several runs.

| mode | view | inline | key | frame ms | show ms | fps busy | late |
|---|---:|---:|---|---:|---:|---:|---:|
| panel | 0 | – | mix | 0.10 | 0.00 | 64.0 | 33 |
| panel | 0 | – | busy | 1.60 | 0.00 | 64.1 | 51 |
| panel | 1 | – | mix | 1.90 | 0.00 | 63.7 | 36 |
| panel | 1 | – | busy | 1.00 | 0.00 | 64.2 | 39 |
| NATIVE | 0 | 1 | mix | 3.10 | 3.10 | 61.5 | 69 |
| NATIVE | 0 | 1 | busy | 1.70 | 1.70 | 62.8 | 73 |
| NATIVE | 1 | 1 | mix | 6.80 | 4.50 | 61.3 | 101 |
| NATIVE | 1 | 1 | busy | 6.80 | 4.50 | 62.8 | 135 |
| NATIVE | 0 | 0 (async) | mix | 0.40 | 0.00 | 62.2 | 28 |
| NATIVE | 0 | 0 (async) | busy | 0.10 | 0.00 | 63.4 | 38 |
| NATIVE | 1 | 0 (async) | mix | 0.60 | 0.00 | 61.9 | 52 |
| NATIVE | 1 | 0 (async) | busy | 4.70 | 0.90 | 62.6 | 63 |

Observations:

- Panel view 0 reports near-zero `frame` in this harness (the shared notes mark
  the same artifact with `*`); it is not a full-draw measurement. Panel Twin is
  the real small-screen cost (the 1.6 ms busy cell is a contention outlier).
- PC NATIVE Twin inline is the slowest PC cell (6.8 ms frame, 4.5 ms show), the
  same order as the device's biggest gap. Async `show` is ~0 because it only
  posts work; the wait moves into the next frame's `NativeOut.sync()`.
- The PC harness cannot see the C waveform/jog/panel threads (see limitations),
  so `scroll`, `jog` and `panel` columns are `-` for every run. That is why the
  device checklist exists.

### Device baseline (from the shared notes, v0.7.6)

| mode | frame | show | fps busy | late | CPU | notes |
|---|---:|---:|---:|---:|---:|---|
| panel only (`hdmi_mode=OFF`) | 11.5 | 2.2 | 57.9 | 70/561 | 82% | draw ~9.3 |
| NATIVE 1080 | 31.7 | 11.7 | 24.3 | 140 | 193% | draw ~20 |
| NATIVE, `CZDJ_SCROLL=0` | 38.6 | 18.4 | 21.8 | 132 | 129% | scroller threads matter |

`scroll 355 frames, 10.57 ms each`; `jog 334 frames, 12.94 ms each`;
`panel jog/title 0.67 ms each`.

Target: **frame <= 16.7 ms, show <= 5 ms, fps >= 58, no audio late/xrun.**

---

## 2. Prioritized 60 fps audit

Thread: **main** = Python UI thread, **worker** = a C thread started by the app,
**process** = separate process. "Device-only" means the PC `ShotScreen` path does
not run it, so only the device can measure it.

| P | Area | Code | Thread | Device-only | Why it costs |
|---|---|---|---|---|---|
| **P0** | Twin CDJ full-frame redraw | `src/app/czdj.py:13105-13109`, `13586-13662` | main | no | `draw_mix()` sends every Twin frame to `draw_twin()` *before* the HIRES dirty path. Each frame copies `bg_twin` (`13588`), redraws both overviews and waveforms (`13590-13594`), both control blocks (`13600`), makes a PIL image (`13635`), a FastDraw (`13636`) and all full-res overlays/text (`13637-13644`). Device: panel Twin draw ~9.3 ms, NATIVE Twin draw ~20 ms. |
| **P0** | Synchronous C draw helpers | `src/app/czdj.py:13023`, `13053`, `12796`, `13114`; `src/native/czmix.c:23`, `36`, `41-76`, `77-184`, `224-298`, `299-380` | main | no | The waveform, overview and jog loops are C, but `draw_mix()`/`draw_twin()` call them directly on the UI thread. `cmix_copy()` copies the full 163 KB background every frame (`13114`), `cmix_wave_x()` repaints both lanes, and `cmix_jog()` composites both wheels. ctypes releases the GIL, but the drawing thread still waits for the C call. This is a large part of the 9.3 ms panel Twin draw and the ~20 ms NATIVE draw. |
| **P0** | NATIVE compose + present | `src/app/czdj.py:4460-4483`, `4501-4518`, `4520-4540`; `src/native/czhdmi.c:184-219`, `251-295`, `66-102`, `553-570`, `160-183` | worker + main sync | partly | `NativeOut.render()` waits for the previous job (`czdj.py:4474`), then `hd_frame()` copies the whole 320x170 RGB base (`czhdmi.c:191`), diffs 8x8 cells (`199-204`), scales dirty cells (`hd_blit`, `66-102`), blends full-res overlays (`hd_over`, `160-183`) and, when `hd_present` exists, composes into a shadow and copies again (`czdj.py:4512-4517`, `czhdmi.c:553-570`). Device NATIVE show 11.7 ms, ~9.5 ms above panel show. |
| **P0** | HDMI jog worker | `src/app/czdj.py:1499-1700`, `4564-4630`, `12745-12761`; `src/native/czhdmi.c:1405-1444`, `1206-1215`, `1149-1205` | worker | yes | Device: `jog 334 frames, 12.94 ms each` — ~78% of a 16.7 ms frame. It runs on its own thread at 60 fps, waits on the panel/HDMI vsync (`czhdmi.c:1427-1441`) and competes with the main thread and compose for the same memory. `JogHi.cargs` (`czdj.py:1592-1608`) also rebuilds platter underlays when the background moves. |
| **P0** | HDMI waveform worker | `src/app/czdj.py:4564-4644`; `src/native/czhdmi.c:915-950`, `833-865`, `716-810`, `636-663` | worker | yes | Device: `scroll 355 frames, 10.57 ms each` — ~63% of a frame. `sc_draw()` recomputes every column's three band heights and every row's palette for the whole lane each tick (`czhdmi.c:726-763`), then `tx_draw()` draws the scrolling titles. It also waits on vsync (`933-947`). |
| **P1** | FastDraw text / overlay churn | `src/app/czdj.py:322-535` (`text` 363-413, `_entry` 483-494, `_bake` 496-520, `frame` 522-534), `4485-4499` | main | no | In HIRES every text/sprite/segment entry becomes a full-res overlay; `text()` builds `(text, font, x, y, colour)` keys and an overlay list every frame (`373-413`), and `NativeOut._overlays()` rebuilds dicts, joins row bytes and address arrays (`4485-4499`). Cache *creation* is one-off, but the per-frame list/dict/`hd_over` work is not. Twin adds more text (`13642-13644`). |
| **P1** | Panel show: full 320x170 every frame | `src/app/czdj.py:4348-4378`, `4802-4825`; `src/native/czhdmi.c:234-247` | main | yes | In Twin, `HdmiScreen.show()` passes `rects=None` (`4802-4806`), so `FbScreen.show()` converts and writes the whole frame (`4370-4378`; C `hd_565` at `4367`, `czhdmi.c:234-247`). Device panel-only `show` is 2.2 ms; in NATIVE it is additional main-thread time behind the compose. The Classic dirty path avoids this via `rects`. |
| **P1** | Classic dirty-box bookkeeping | `src/app/czdj.py:13249-13585`, keys `13176-13247` | main | no | `draw_mix_dirty()` only runs for Classic **HIRES** (`13108`), so panel Classic still full-redraws. When it does run, `_ov_key`, `_wave_key`, `_mix_key` and `_pad_key` build large tuples/strings per box per frame, and each redrawn box does a crop/paste or `cmix_box`. This is the model the Twin path is missing, and it still has per-frame overhead. |
| **P2** | Main-loop pacing / timer | `src/app/czdj.py:14375-14431`, `14444-14465`; `ScriptKeys.poll` `5119-5120`; `EvKeys.poll` `4998-5013` | main | no | The loop is a fixed 60 Hz grid (`14419-14425`); late slots are dropped, not caught up (`fps_late`). `frame_ms`/`show_ms` are EMA-smoothed (`14417-14418`). The pacing is not the root cause, but tail work (1 s maintenance at `14444-14465`, config save, GC, keyboard `select`) shows up as `fps_late` and can shave the last 1-2 fps in panel mode (57.9 measured). |
| **P2** | MIRROR daemon | `src/native/fb_mirror.c:41-140` | process | yes | A separate low-priority process, only in `MIRROR` mode. It compares all 170 panel rows each tick (`108-110`), scales changed rows and memcpys them into 1920x1080 (`112-118`), paced at 20 fps (`51-54`, `123-130`). It does not run in NATIVE 1080 or OFF, so it is not in the 31.7 ms NATIVE number; it is still a CPU/bandwidth competitor when panel mirroring is used. |
| **P2** | Overlay pass on dialogs | `src/app/czdj.py:13772-13794` | main | no | `overlay_frame()` copies the whole base (`13776-13780`) and replays overlays whenever a popup/banner is up. Rare, but it doubles frame cost exactly when the user opens a save/quit dialog. |

### What this means for 60 fps

- NATIVE 1080 is **~15 ms over budget** (31.7 vs 16.7). The P0 groups — Twin
  full draw (including the synchronous C helpers) and the compose/present path —
  account for most of it. Fixing only the worker threads cannot reach 60 if the
  main thread still draws the full Twin frame and waits for compose.
- Panel-only is close (11.5 ms, 57.9 fps) but not there: it needs the last
  1-2 fps from tail latency (pacing/1 s work/GC), not a large draw change.
- The jog (12.94 ms) and waveform (10.57 ms) workers are each within a single
  16.7 ms budget, but together they exceed one core's worth of work. On a
  single-core device they starve the main thread; on a multi-core device they
  still compete for memory bandwidth with compose. Their rates/LOD are a real
  lever, not a cosmetic one.
- `CZDJ_SCROLL=0` making NATIVE *worse* (38.6 ms) shows the main thread cannot
  absorb the scroller work; the offload is necessary. The fix is to make the
  worker cheaper, not to move it back.

Suggested direction (behaviour-preserving, for the implementation session):

1. Give Twin the Classic dirty-box/static-cache treatment; cache the background
   and static labels and redraw only boxes whose key changed.
2. Compose only dirty cells; avoid the full-frame base/prev copies and the
   shadow→present double pass on the device.
3. Lower the jog/scroll worker cost or rate with a measured budget (e.g. skip a
   tick rather than overrun), keeping 60 fps presentation where it fits.
4. Hoist static text and overlays out of the per-frame FastDraw path; reuse the
   overlay row/address arrays instead of rebuilding them.
5. Diff panel writes in Twin instead of sending all 320x170 every frame.
6. Keep the 60 Hz grid, but move the 1 s maintenance work off the frame path and
   measure `fps_late` tails, not just the mean.

---

## 3. Verification harness

Everything lives in `tools/fps60/`. See `tools/fps60/README.md` for the full
reference. Quick start:

```sh
# one run (OUT must be new)
sh tools/fps60/run_pc.sh OUT --panel  --view 1 --keys mix --music DIR --cache CACHE
sh tools/fps60/run_pc.sh OUT --native --view 1 --inline 1 --keys busy --music DIR --cache CACHE

# 12-run matrix + summary.md / summary.csv
sh tools/fps60/run_matrix.sh --out tools/fps60/baseline/head-$(git rev-parse --short HEAD) \
  --music DIR --cache CACHE

# crash / missing-shot smoke test (panel + NATIVE)
sh tools/fps60/smoke.sh --music DIR --cache CACHE

# pixel compare
python tools/fps60/diff.py a.png b.png [--tolerance N] [--max-pixels N]
```

Robustness properties:

- **Unique output**: `run_pc.sh` refuses a non-empty `OUT`; the matrix uses a
  timestamped root unless `--out` is given. Runs cannot silently overwrite.
- **Per-run config**: `make_cfg.py` writes `OUT/cfg.json` from `cfg_base.json`,
  with the chosen view, look, music folder and HDMI mode.
- **No writes to the shared cache**: `--cache` is a *source*; it is copied into
  `OUT/cache` for the run and deleted afterwards (`ZJ_KEEP_CACHE=1` keeps it).
  Source cache logs are dropped from the copy so `OUT/crash.log` /
  `OUT/dropouts.log` describe only this run.
- **Clear PASS/FAIL**: `parse_stats.py` fails on a crash marker, a non-zero app
  return, a missing `frame` line, or missing required shots. `--strict` adds the
  60 fps targets (frame <= 16.7, show <= 5, fps >= 58).
- **Shots**: panel 640x340, NATIVE 1920x1020 plus `_panel.png` 640x340; the smoke
  test checks those sizes.
- **Paths**: `ZJ_APP`, `ZJ_PYTHON`, `ZJ_MUSIC`, `ZJ_CACHE_SRC`, `ZJ_KEEP_CACHE`;
  no absolute path to the main repository is baked into any script. Paths with
  spaces were tested.
- **No app writes**: `-B` / `PYTHONDONTWRITEBYTECODE=1` keeps `__pycache__` out
  of `src/`; the PC harness writes only under `OUT`.

### PC limitations (why the device checklist is mandatory)

With `CZDJ_SHOT` set, `czdj.py:6755-6759` selects `ShotScreen`. That path never
opens `/dev/fb0`, never calls `FbScreen.start_motion()` (`6760-6761`), and in
NATIVE never creates `HdmiScreen`/`Scroller` (`4752-4792`). Therefore the PC
harness:

- does **not** run `Scroller` or the waveform/jog threads,
- does **not** measure the real panel `show` (`hd_565` / mmap),
- uses the null audio sink, so `audio busy`/`audio late` are not device numbers,
- is still valid for draw, FastDraw, `NativeOut` compose and the main loop.

Absolute PC times are for relative comparison only; the device is roughly
10-20x slower in Python draw.

### Device checklist (for the next device session)

`tools/fps60/run_device.sh` is ready but was **not run** here (device absent).
It is designed for the device's own Python, no network and no sudo:

```sh
sh tools/fps60/run_device.sh panel  OUT --music ~/djmusic --seconds 30
sh tools/fps60/run_device.sh native OUT --music ~/djmusic --seconds 30
sh tools/fps60/run_device.sh panel  OUT --load restore --seconds 30
```

- Unsets `CZDJ_SHOT`/`CZDJ_HDINLINE`, so the real `FbScreen`/`HdmiScreen` and the
  C workers run.
- Runs 30 s with `CZDJ_WAV=OUT/silent.wav` (no speaker, no PipeWire routing),
  `CZDJ_STATS=1`, and `CZDJ_SHOTDIR=OUT/shots`.
- Default load is the library (`keys/device.keys`: two tracks, play, jog,
  crossfade, three shots, quit). `--load restore` writes the first two tracks as
  `last_tracks` and uses `SIGTERM` at 30 s; that path still prints stats.
- Saves `stats.txt` with the `frame`, `scroll`, `jog` and `panel` lines, plus
  `stats.json`, `run.out`, `meta.txt` and shots; checks NATIVE/panel shot sizes.
- Never runs `sudo`, never sets up networking, never starts the launcher/mirror
  service. In NATIVE mode it warns if a user `cz-hdmi-mirror.service` is already
  active, because two writers would fight over the HDMI framebuffer. It does use
  `~/.cache/czdj` for analysis by default so the 30 s is not spent analysing;
  pass `--cache DIR` to override.
- Copy `tools/fps60` (including `keys/`) to the device first. If the device
  cannot open `/dev/fb*` as the normal user, fix permissions/udev rather than
  using sudo; the script deliberately does not escalate.

### Still needs the device

- Whether the P0 order above holds on hardware after the proposed changes
  (PC cannot rank the C workers).
- Real `show`, panel write and `hd_present` cost.
- Real audio `late`/xrun and CPU under the silent-WAV run.
- Mirror-mode cost (`fb_mirror`) if that mode is kept.
- Final acceptance: frame <= 16.7 ms, show <= 5 ms, fps >= 58, no audio late.

---

## 4. Files added

```
tools/fps60/README.md
tools/fps60/cfg_base.json
tools/fps60/make_cfg.py
tools/fps60/run_pc.sh
tools/fps60/run_matrix.sh
tools/fps60/parse_stats.py
tools/fps60/summarize.py
tools/fps60/diff.py
tools/fps60/smoke.sh
tools/fps60/run_device.sh
tools/fps60/keys/{mix,busy,smoke,device}.keys
tools/fps60/baseline/head-104d409/   (logs + shots + summary)
```

No files under `src/` were modified. Windows DLLs were rebuilt locally from
this checkout's `src/native/*.c` into the git-ignored `src/app/bin/` so the
baseline matches `104d409`; they are not committed.
