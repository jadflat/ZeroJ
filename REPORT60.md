# ZeroJ 60 fps — panel/draw worker (branch `fps/panel`)

Base: `104d409` (ZeroJ 0.7.7), worktree `zj-wt-panel`. Only `src/app/czdj.py` and `src/native/czmix.c`
are touched; `VERSION` is not bumped.

## 1. What the profiler says (PC, panel, Twin view, per frame, `perf_counter`)

Measured with temporary per-section timers inside `draw_twin` / `draw_mix` (removed again before the
commit). ms per frame, 60 fps cap, `mix.keys`, 12 s:

| section (Twin view, view 1) | ms | note |
|---|---:|---|
| `bg_twin.copy()` | 0.033 | the frame's background |
| overview + wave (2 decks) | 0.165 | czmix |
| `jog_spin` | 0.008 | |
| `twin_controls` (2 decks) | 0.382 | head 0.167, jog C call 0.135, CUE/PLAY + pads 0.065 |
| crossfader + master meters | 0.030 | |
| **`Image.fromarray(fr)`** | **0.139** | the frame copied into a PIL image |
| `hisp` | 0.001 | HIRES only |
| `twin_text` | 0.433 | head 0.094, beat/LOOP 0.101, 7-seg strips 0.097, pads 0.187 |
| `rest` (toast) | 0.049 | |
| **`np.asarray(self.img)`** | **0.118** | the frame copied back into numpy |
| **total draw** | **1.24 – 1.30** | plus the frame pacing, which the harness cannot see |

| section (Classic view, view 0) | ms |
|---|---:|
| `bg` copy | 0.068 |
| overview + wave | 0.184 |
| mixer | 0.190 |
| jog + discs | 0.205 |
| `fromarray` + overlays + `info` + `pad` | 0.545 |
| rest | 0.077 |
| `np.asarray` | 0.126 |
| **total draw** | **1.25 – 1.28** |

Inside `twin_text`: **28.4 `dm_text` calls per frame** (only 0.38 of them are new strips; the rest are
cache hits), **22.7 PIL shapes**, and the LCD pastes alone cost 0.156 ms — 5.5 µs per paste, of which
most is PIL's per-call overhead, not the pixels.

## 2. The change

**The Twin panel frame no longer goes through a PIL image.** `FastDraw` gained a numpy canvas: the frame
*is* the array the screen shows, so the two full-frame copies per frame (`Image.fromarray` and
`np.asarray`) are gone, and the LCD strips / text are blended into the frame by C instead of by PIL.

* `src/native/czmix.c` (version 3 → 4): three new functions, all doing exactly what PIL did:
  * `cmix_rgba` — an RGBA patch over the frame, alpha blended (`(a*c + (255-a)*d + 127)/255`, the same
    rounding PIL uses, and the same as the `mix255` already in this file);
  * `cmix_mask` — a text mask in one colour;
  * `cmix_rect` — PIL's `rectangle`: the box filled, then a 1 px outline on the box's *own* edges
    (a box one pixel high also gets the edge pixels one row lower, as PIL does).
* `src/app/czdj.py`:
  * `FastDraw(numpy_array)` — the numpy canvas. `rectangle`, 1 px horizontal/vertical `line`, `text`
    and the LCD strips are drawn into the array; a shape numpy cannot do exactly (`rounded_rectangle`,
    `ellipse`, `polygon`, `arc`) turns the canvas into a PIL image for the rest of that frame, so the
    menus, the library and the help page are unchanged.
  * `dm_text()` pastes through the drawer (`dr.dm_paste`), so the same strip is pasted by PIL or by C.
  * `_fill_rgb()` caches the text colour and the dot-matrix "clear" flag (they were rebuilt for every
    one of the ~28 text calls per frame).
  * `NPANEL` is on only when the library is czmix v4 **and** the run is panel-only (no HDMI): the
    HDMI path keeps its overlay machinery, the Classic screen keeps the PIL canvas (it needs
    `rounded_rectangle`, so the numpy canvas would only add a conversion).
  * The new C calls use `PYFUNCTYPE`, so they **keep the GIL**. A plain `ctypes` CDLL call drops it,
    and with the app's background threads that turned a 1.3 µs call into **1700 µs** (measured).

## 3. Numbers (PC proxy, 60 fps cap, `mix.keys`)

The draw path only (`perf_counter` around `draw_mix`), ms/frame, three alternating runs each:

| run | before | after |
|---|---:|---:|
| panel, Twin view (view 1) | 1.381 / 1.380 / 1.330 | **1.302 / 1.293 / 1.253** |
| → median / min | 1.380 / 1.330 | **1.293 / 1.253** (−6.3 % / −5.8 %) |
| panel, Twin, `busy.keys` (jog/zoom/crossfader) | 1.46 | **1.43** |
| panel, library page (`load2.keys`) | 1.37 | **1.24** |
| panel, Classic view (view 0) | 1.36 | 1.42 (the same code path — the difference is the ±5 % run-to-run noise) |
| HIRES (NATIVE 1080) view 0 / view 1 | unchanged | unchanged (the HDMI path is untouched) |

**Read this with care:** the PC's run-to-run spread is ±5 % (the same binary, same script, different
runs differ by that much), so the PC numbers are a *hint*, not a proof. The structural change is what
matters: **two full-frame copies (3 × 163 KB per frame) are gone from the Twin panel draw**, and the
per-call costs went down (an LCD strip: 5.45 µs with PIL → 1.9 µs with C; a rectangle: ~3 µs → 2.5 µs).

## 4. Pixel identity

`bench/diff.py` on the harness shots cannot prove this: the shots are taken while the deck is playing, so
the playhead, the clock (frames), the marquee and the meters differ **between two runs of the unchanged
code** (8852 and 13248 differing pixels for base vs base). So the proof is a direct equivalence test
instead:

`bench/eqtest.py` (in the worktree, not committed): 200 random frames, 12 random drawing calls each
(rectangles with and without outlines, clipped boxes, horizontal/vertical lines, TrueType text, dot-matrix
strips with and without the clear flag, and an ellipse to force the PIL fallback), each drawn twice — once
by a PIL `FastDraw`, once by the numpy canvas — and compared pixel for pixel:

```
MISMATCHED TRIALS: 0
```

**Verified:** the drawing primitives are pixel-identical; the Twin view, the Classic view, the library
page and the `busy.keys` scenario all run without an exception; the HIRES path is untouched.

**Not verified:** the end-to-end shots (they are not reproducible, see above), and the device itself
(nothing here was run on the board). The Classic view and the menus keep the old PIL path, so they are
unchanged by construction.

The PIL semantics that had to be matched exactly (all found by that test):
* the masked paste blends `(m*c + (255-m)*d + 127)/255`;
* an RGBA source pasted without a mask drops its alpha, it does not composite;
* `rectangle` draws its outline on the box's own edges, so a box clipped at the frame's edge does **not**
  get an outline on the clipped edge, and a box one pixel high gets its edge pixels one row lower;
* `line` takes a flat `(x0, y0, x1, y1)` tuple as well as a list of points;
* `rounded_rectangle`, `ellipse`, `polygon` and `arc` are left to PIL.

## 5. Expected gain on the device, and the risks

Expected: the Twin panel draw loses two 163 KB copies per frame and ~30 PIL calls. On the device the
copies are relatively much more expensive than on this PC (the CPU is ~7x slower but the memory system
not), so the 0.26 ms the copies cost here should be worth noticeably more there — roughly 1–2 ms of the
9.3 ms draw, i.e. the panel frame would go from ~11.5 ms to ~9.5–10.5 ms. **That is not enough on its
own** to reach the 8 ms target; the rest has to come from the sections the profiler shows above
(`twin_controls` 0.38 ms, `twin_text` 0.43 ms of Python overhead, `overview`+`wave` 0.17 ms).

Risks:
* the numpy canvas covers the **Twin view only**; the Classic view and the menus keep the PIL path, so
  they cannot get slower than before;
* a shape numpy cannot do (the menus' `rounded_rectangle`, `polygon`) switches that frame to PIL — the
  same cost as before, no more;
* the device's `libczmix.so` must be v4. `build_deb.py` builds it from `src/native/czmix.c`, so it will
  be; with an older library `NPANEL` stays off and the old path runs unchanged;
* the HIRES / NATIVE 1080 path is not touched by this change.

## 6. What still needs the board

1. **The real device number** for the Twin panel draw: the copies are worth more there than here, but
   that has to be measured (`draw ~9.3 ms` now; the target needs ≤ 5.5 ms).
2. **The GIL.** The app's *existing* czmix calls (`cmix_copy`, `cmix_wave_x`, `cmix_ovx`, `cmix_jog`)
   are plain `ctypes` CDLL calls, so they **drop the GIL**. On the PC, with a competing Python thread,
   that made a 1.3 µs call cost 1700 µs. The device has Python threads (the indicator loop, the radio,
   the USB scan) *and* the C scroll/jog threads. Converting those four calls to `PYFUNCTYPE` is a
   two-line change per call and could be worth more than everything in this commit — **it needs the
   board to confirm.**
3. **The rest of the Twin draw**: `twin_controls` (0.38 ms) and `twin_text`'s Python overhead
   (~0.28 ms for 38 text calls) are the next targets. The obvious shapes are caching the per-deck
   colours (`hot`, the EQ colours) and moving the whole LCD-strip/text layer into one C call (28 strips
   and 23 shapes per frame → 2 calls).
4. `twin_text` is the same code in both views; the Classic screen's `info()`/`pad()` still build a PIL
   image (0.545 ms of the 1.25 ms draw) — the numpy canvas would help there too if `rounded_rectangle`
   were implemented exactly.
5. The PC harness's own "frame X ms" number is unusable for this work: **`time.monotonic()` on Windows
   has a 15.6 ms granularity**, so the EMA in `App.main` only ever sees 0 or 15.6 ms. Use
   `time.perf_counter()` (or the device) for the frame time. The device (Linux) is unaffected.

---

# PANEL track (branch fps/panel)


Base: `104d409` (ZeroJ 0.7.7), worktree `zj-wt-panel`. Only `src/app/czdj.py` and `src/native/czmix.c`
are touched; `VERSION` is not bumped.

## 1. What the profiler says (PC, panel, Twin view, per frame, `perf_counter`)

Measured with temporary per-section timers inside `draw_twin` / `draw_mix` (removed again before the
commit). ms per frame, 60 fps cap, `mix.keys`, 12 s:

| section (Twin view, view 1) | ms | note |
|---|---:|---|
| `bg_twin.copy()` | 0.033 | the frame's background |
| overview + wave (2 decks) | 0.165 | czmix |
| `jog_spin` | 0.008 | |
| `twin_controls` (2 decks) | 0.382 | head 0.167, jog C call 0.135, CUE/PLAY + pads 0.065 |
| crossfader + master meters | 0.030 | |
| **`Image.fromarray(fr)`** | **0.139** | the frame copied into a PIL image |
| `hisp` | 0.001 | HIRES only |
| `twin_text` | 0.433 | head 0.094, beat/LOOP 0.101, 7-seg strips 0.097, pads 0.187 |
| `rest` (toast) | 0.049 | |
| **`np.asarray(self.img)`** | **0.118** | the frame copied back into numpy |
| **total draw** | **1.24 – 1.30** | plus the frame pacing, which the harness cannot see |

| section (Classic view, view 0) | ms |
|---|---:|
| `bg` copy | 0.068 |
| overview + wave | 0.184 |
| mixer | 0.190 |
| jog + discs | 0.205 |
| `fromarray` + overlays + `info` + `pad` | 0.545 |
| rest | 0.077 |
| `np.asarray` | 0.126 |
| **total draw** | **1.25 – 1.28** |

Inside `twin_text`: **28.4 `dm_text` calls per frame** (only 0.38 of them are new strips; the rest are
cache hits), **22.7 PIL shapes**, and the LCD pastes alone cost 0.156 ms — 5.5 µs per paste, of which
most is PIL's per-call overhead, not the pixels.

## 2. The change

**The Twin panel frame no longer goes through a PIL image.** `FastDraw` gained a numpy canvas: the frame
*is* the array the screen shows, so the two full-frame copies per frame (`Image.fromarray` and
`np.asarray`) are gone, and the LCD strips / text are blended into the frame by C instead of by PIL.

* `src/native/czmix.c` (version 3 → 4): three new functions, all doing exactly what PIL did:
  * `cmix_rgba` — an RGBA patch over the frame, alpha blended (`(a*c + (255-a)*d + 127)/255`, the same
    rounding PIL uses, and the same as the `mix255` already in this file);
  * `cmix_mask` — a text mask in one colour;
  * `cmix_rect` — PIL's `rectangle`: the box filled, then a 1 px outline on the box's *own* edges
    (a box one pixel high also gets the edge pixels one row lower, as PIL does).
* `src/app/czdj.py`:
  * `FastDraw(numpy_array)` — the numpy canvas. `rectangle`, 1 px horizontal/vertical `line`, `text`
    and the LCD strips are drawn into the array; a shape numpy cannot do exactly (`rounded_rectangle`,
    `ellipse`, `polygon`, `arc`) turns the canvas into a PIL image for the rest of that frame, so the
    menus, the library and the help page are unchanged.
  * `dm_text()` pastes through the drawer (`dr.dm_paste`), so the same strip is pasted by PIL or by C.
  * `_fill_rgb()` caches the text colour and the dot-matrix "clear" flag (they were rebuilt for every
    one of the ~28 text calls per frame).
  * `NPANEL` is on only when the library is czmix v4 **and** the run is panel-only (no HDMI): the
    HDMI path keeps its overlay machinery, the Classic screen keeps the PIL canvas (it needs
    `rounded_rectangle`, so the numpy canvas would only add a conversion).
  * The new C calls use `PYFUNCTYPE`, so they **keep the GIL**. A plain `ctypes` CDLL call drops it,
    and with the app's background threads that turned a 1.3 µs call into **1700 µs** (measured).

## 3. Numbers (PC proxy, 60 fps cap, `mix.keys`)

The draw path only (`perf_counter` around `draw_mix`), ms/frame, three alternating runs each:

| run | before | after |
|---|---:|---:|
| panel, Twin view (view 1) | 1.381 / 1.380 / 1.330 | **1.302 / 1.293 / 1.253** |
| → median / min | 1.380 / 1.330 | **1.293 / 1.253** (−6.3 % / −5.8 %) |
| panel, Twin, `busy.keys` (jog/zoom/crossfader) | 1.46 | **1.43** |
| panel, library page (`load2.keys`) | 1.37 | **1.24** |
| panel, Classic view (view 0) | 1.36 | 1.42 (the same code path — the difference is the ±5 % run-to-run noise) |
| HIRES (NATIVE 1080) view 0 / view 1 | unchanged | unchanged (the HDMI path is untouched) |

**Read this with care:** the PC's run-to-run spread is ±5 % (the same binary, same script, different
runs differ by that much), so the PC numbers are a *hint*, not a proof. The structural change is what
matters: **two full-frame copies (3 × 163 KB per frame) are gone from the Twin panel draw**, and the
per-call costs went down (an LCD strip: 5.45 µs with PIL → 1.9 µs with C; a rectangle: ~3 µs → 2.5 µs).

## 4. Pixel identity

`bench/diff.py` on the harness shots cannot prove this: the shots are taken while the deck is playing, so
the playhead, the clock (frames), the marquee and the meters differ **between two runs of the unchanged
code** (8852 and 13248 differing pixels for base vs base). So the proof is a direct equivalence test
instead:

`bench/eqtest.py` (in the worktree, not committed): 200 random frames, 12 random drawing calls each
(rectangles with and without outlines, clipped boxes, horizontal/vertical lines, TrueType text, dot-matrix
strips with and without the clear flag, and an ellipse to force the PIL fallback), each drawn twice — once
by a PIL `FastDraw`, once by the numpy canvas — and compared pixel for pixel:

```
MISMATCHED TRIALS: 0
```

**Verified:** the drawing primitives are pixel-identical; the Twin view, the Classic view, the library
page and the `busy.keys` scenario all run without an exception; the HIRES path is untouched.

**Not verified:** the end-to-end shots (they are not reproducible, see above), and the device itself
(nothing here was run on the board). The Classic view and the menus keep the old PIL path, so they are
unchanged by construction.

The PIL semantics that had to be matched exactly (all found by that test):
* the masked paste blends `(m*c + (255-m)*d + 127)/255`;
* an RGBA source pasted without a mask drops its alpha, it does not composite;
* `rectangle` draws its outline on the box's own edges, so a box clipped at the frame's edge does **not**
  get an outline on the clipped edge, and a box one pixel high gets its edge pixels one row lower;
* `line` takes a flat `(x0, y0, x1, y1)` tuple as well as a list of points;
* `rounded_rectangle`, `ellipse`, `polygon` and `arc` are left to PIL.

## 5. Expected gain on the device, and the risks

Expected: the Twin panel draw loses two 163 KB copies per frame and ~30 PIL calls. On the device the
copies are relatively much more expensive than on this PC (the CPU is ~7x slower but the memory system
not), so the 0.26 ms the copies cost here should be worth noticeably more there — roughly 1–2 ms of the
9.3 ms draw, i.e. the panel frame would go from ~11.5 ms to ~9.5–10.5 ms. **That is not enough on its
own** to reach the 8 ms target; the rest has to come from the sections the profiler shows above
(`twin_controls` 0.38 ms, `twin_text` 0.43 ms of Python overhead, `overview`+`wave` 0.17 ms).

Risks:
* the numpy canvas covers the **Twin view only**; the Classic view and the menus keep the PIL path, so
  they cannot get slower than before;
* a shape numpy cannot do (the menus' `rounded_rectangle`, `polygon`) switches that frame to PIL — the
  same cost as before, no more;
* the device's `libczmix.so` must be v4. `build_deb.py` builds it from `src/native/czmix.c`, so it will
  be; with an older library `NPANEL` stays off and the old path runs unchanged;
* the HIRES / NATIVE 1080 path is not touched by this change.

## 6. What still needs the board

1. **The real device number** for the Twin panel draw: the copies are worth more there than here, but
   that has to be measured (`draw ~9.3 ms` now; the target needs ≤ 5.5 ms).
2. **The GIL.** The app's *existing* czmix calls (`cmix_copy`, `cmix_wave_x`, `cmix_ovx`, `cmix_jog`)
   are plain `ctypes` CDLL calls, so they **drop the GIL**. On the PC, with a competing Python thread,
   that made a 1.3 µs call cost 1700 µs. The device has Python threads (the indicator loop, the radio,
   the USB scan) *and* the C scroll/jog threads. Converting those four calls to `PYFUNCTYPE` is a
   two-line change per call and could be worth more than everything in this commit — **it needs the
   board to confirm.**
3. **The rest of the Twin draw**: `twin_controls` (0.38 ms) and `twin_text`'s Python overhead
   (~0.28 ms for 38 text calls) are the next targets. The obvious shapes are caching the per-deck
   colours (`hot`, the EQ colours) and moving the whole LCD-strip/text layer into one C call (28 strips
   and 23 shapes per frame → 2 calls).
4. `twin_text` is the same code in both views; the Classic screen's `info()`/`pad()` still build a PIL
   image (0.545 ms of the 1.25 ms draw) — the numpy canvas would help there too if `rounded_rectangle`
   were implemented exactly.
5. The PC harness's own "frame X ms" number is unusable for this work: **`time.monotonic()` on Windows
   has a 15.6 ms granularity**, so the EMA in `App.main` only ever sees 0 or 15.6 ms. Use
   `time.perf_counter()` (or the device) for the frame time. The device (Linux) is unaffected.

# Integration regression, branch `fps/intcheck` (mirror + native + panel + verify + fsync)

App under test: `9076ab8` (merges of `fps/mirror`, `fps/native`, `fps/verify`, `fps/panel`,
`fps/fsync`). Worktree `zj-wt-intcheck`; only this report and `tools/fps60` are changed. The Windows
DLLs were rebuilt from this worktree with Zig 0.17.0 (`djeng`, `czmix` v4, `czhdmi`); the app reported
`czmix_version() == 4` and the `NPANEL` path active for panel view 1.

## Result: PASS

| check | result |
|---|---|
| Full matrix (panel v0/v1, NATIVE inline v0/v1, NATIVE async v0/v1 × mix/busy), 3 repeats | **36/36 PASS** |
| UI smoke: library, menu, Keys help, 303 Lead; panel and NATIVE inline Twin | **8/8 PASS** |
| `CZDJ_PDIFF=0/1` × `CZDJ_FSYNC=0/1`; `CZDJ_SCALE=3/4/6` | **10/10 PASS** |
| Python exceptions / traceback / crash markers in 54 `run.out` | **none** |
| `crash.log` / `dropouts.log` with an exception | **none** |
| Saved shots sane (size, contrast, >4 colours, bright pixels) | **108/108** matrix + **17/17** env |
| NPANEL text / LCD strips vs HIRES low-res frame | **pixel-identical outside animation** |

No source or `VERSION` changes are in this regression commit.

## How it was run

```sh
ZIG=.../zig.exe
"$ZIG" cc -target x86_64-windows-gnu -O2 -ffast-math -shared -std=gnu99 -o src/app/bin/djeng.dll src/native/djeng.c
"$ZIG" cc -target x86_64-windows-gnu -O2 -shared -std=gnu99 -o src/app/bin/czmix.dll src/native/czmix.c
"$ZIG" cc -target x86_64-windows-gnu -O2 -ffast-math -shared -std=gnu99 -o src/app/bin/czhdmi.dll src/native/czhdmi.c

sh tools/fps60/run_matrix.sh --out tools/fps60/baseline/head-9076ab8 \
    --music .../mixc/music --cache .../mixc/cache          # repeat 1
# same command into tools/fps60/runs/rep2 and tools/fps60/runs/rep3
python tools/fps60/check_shots.py tools/fps60/baseline/head-9076ab8 tools/fps60/runs/rep2 tools/fps60/runs/rep3
python tools/fps60/collect.py ... --csv .../repeats.csv --md .../repeats.md
```

`tools/fps60/runs/` is git-ignored scratch; the committed results are in
`tools/fps60/baseline/head-9076ab8/` (`summary.*`, `repeats.*`, `env.*`, `shots_check.json`,
`env_shots_check.json`, 12 run directories, and `screens/` for the UI smokes). The new smoke scripts
are `tools/fps60/keys/{library,menu,help,synth}.keys`; the new checkers are
`tools/fps60/check_shots.py` and `tools/fps60/collect.py`.

## Per-run stats (3 repeats, PC proxy)

`frame` / `show` in ms, `fps busy`; the value shown after `med` is the median of the three runs.
The complete r1/r2/r3 numbers are in `repeats.md` / `repeats.csv`.

| run | frame ms (r1/r2/r3, med) | show ms | fps busy | late | CPU | pass |
|---|---|---|---|---|---|---:|---|
| panel-v0-mix | 1.80/0.50/0.40 (med 0.50) | 0 | 64.30/64.10/64.10 | 33/38/29 | 12/11/9% | PASS |
| panel-v0-busy | 0.50/1.10/0.40 (med 0.50) | 0 | 63.90/63.90/63.90 | 35/43/40 | 10/12/11% | PASS |
| panel-v1-mix | 2.40/1.50/1.10 (med 1.50) | 0 | 63.90/64.00/63.90 | 34/32/14 | 10/9/9% | PASS |
| panel-v1-busy | 0.00/0.20/0.00 (med 0.00) | 0 | 63.90/64.00/63.90 | 34/39/42 | 10/11/13% | PASS |
| native-inline-v0-mix | 3.00/6.00/1.70 (med 3.00) | 2.80/5.90/1.70 | 61.30/62.00/61.80 | 78/74/66 | 19/18/20% | PASS |
| native-inline-v0-busy | 3.40/3.00/4.40 (med 3.40) | 3.40/1.40/2.90 | 63.00/62.90/63.00 | 71/84/85 | 19/18/19% | PASS |
| native-inline-v1-mix | 5.60/5.80/5.60 (med 5.60) | 3.50/5.50/0.30 | 60.90/61.70/62.00 | 94/101/108 | 28/24/23% | PASS |
| native-inline-v1-busy | 7.20/6.50/7.80 (med 7.20) | 6.80/3.70/4.60 | 63.00/63.00/62.90 | 122/142/133 | 25/24/25% | PASS |
| native-async-v0-mix | 1.70/2.50/0.10 (med 1.70) | 0.30/0.30/0.00 | 62.50/61.80/62.20 | 33/36/40 | 19/22/21% | PASS |
| native-async-v0-busy | 0.40/0.60/2.00 (med 0.60) | 0.30/0.00/1.00 | 63.30/63.20/62.90 | 38/41/36 | 21/20/20% | PASS |
| native-async-v1-mix | 2.50/1.70/3.10 (med 2.50) | 0.10/0.10/0.00 | 62.00/62.00/61.70 | 43/43/47 | 26/25/25% | PASS |
| native-async-v1-busy | 1.50/1.60/1.80 (med 1.60) | 0.00/0.40/0.00 | 62.90/63.10/62.90 | 48/48/57 | 21/20/25% | PASS |

Versus the old single-sample baseline `baseline/head-104d409`: panel v1-mix 1.9 → 1.5 ms,
panel v1-busy 1.0 → 0.0 ms, NATIVE inline v1-busy 6.8 → 7.2 ms (+0.4, show +0.1), NATIVE inline
v1-mix 6.8 → 5.6 ms. The two NATIVE async *mix* medians are +1.3 ms (v0) and +1.9 ms (v1) above the old
sample, with `fps busy` unchanged (62.0–62.5, same as 62.2/61.9). These are sub-3 ms numbers on a
noisy PC proxy, not a 60 fps failure; the device checklist must confirm the async compose cost.
**No huge regression was found.**

Env matrix (all PASS; full numbers in `env.md` / `env.csv`):

| setting | run | frame ms | show ms | fps busy |
|---|---|---:|---:|---:|
| PDIFF=0 FSYNC=0 | panel v1 mix | 0.20 | 0 | 63.70 |
| PDIFF=0 FSYNC=1 | panel v1 mix | 1.20 | 0 | 64.00 |
| PDIFF=1 FSYNC=0 | panel v1 mix | 0.00 | 0 | 63.90 |
| PDIFF=1 FSYNC=1 | panel v1 mix | 0.10 | 0 | 63.90 |
| PDIFF=0 FSYNC=0 | panel v0 mix | 1.70 | 0 | 64.10 |
| SCALE=3 | panel v1 busy | 0.40 | 0 | 64.00 |
| SCALE=4 | panel v1 busy | 0.20 | 0 | 64.00 |
| SCALE=6 | panel v1 busy | 1.50 | 0 | 64.00 |
| SCALE=3 | NATIVE v1 busy | 3.30 | 1.90 | 63.40 |
| SCALE=6 | NATIVE v1 busy | 5.00 | 2.70 | 62.40 |

`check_shots.py` confirmed the SCALE=3 NATIVE frame is 960×510 and SCALE=6 is 1920×1020; panel shots
stay 640×340.

## Screenshots inspected

Every matrix shot and the UI smoke shots were opened and viewed, not only checked numerically:

* **panel v0 (Classic)**: `mixA`, `mixB` — two decks, waveforms, mixer, clocks, toast
  (`CROSSFADER B 40%`); all text and the LCD strips present.
* **panel v1 (Twin, NPANEL)**: `mixA`, `mixB`, `busy` — Twin decks, waveforms/overviews, jog wheels,
  LOOP/beat rows, both LCD strips (title, tempo, BPM, time left), mixer columns with G/H/M/L/F labels,
  `LINE`/`WIFI`, pads, crossfader and master meters. No missing strip or text.
* **NATIVE inline v1**: full 1920×1020 frame plus 640×340 `_panel` twin — HIRES overlays sharp
  (title dots, `120.00` 7-segment, LOOP rows, mixer labels), no lost or doubled overlay.
* **library / menu / Keys help (both pages) / 303 Lead (both steps)** on panel and NATIVE: text,
  selection bars and glyphs render; these are the frames that fall back from the numpy canvas to PIL
  (`polygon`, `ellipse`, `arc`). Committed under `baseline/head-9076ab8/screens/`.
* **SCALE 3/4/6**: frame sizes and content correct; no crash or black frame.

**Pixel identity.** Panel v1 (numpy canvas) and the low-res `_panel.png` of NATIVE v1 are separate
runs, so the playhead, jog LEDs/meters and the 75 fps clock field move. A diff of the two shows:
0 pixels different in the static waveform/title/LOOP/mixer/pad regions, differences only in the deck-A
jog painting (21×~130 px) and the last clock-frame digit (10 px) — 0.77% of the frame, all animated.
Every static text/LCD/knob pixel matched exactly. This is the direct drawing-equivalence check.

## Limitation

Pixel-exact whole-frame comparison is **not possible** here: the playhead, jog animation, level meters
and the frame counter advance between runs, and the two views are separate processes. The check used
(a) deterministic static-region equality between NPANEL and the HIRES low-res frame, (b) per-shot
size/contrast/colour sanity, and (c) visual inspection. All timing is the Windows PC proxy: with
`CZDJ_SHOT` set the app uses `ShotScreen`, so the real `FbScreen` fsync/partial-diff path (`CZDJ_FSYNC`,
`CZDJ_PDIFF`) and the C scroll/jog/panel worker threads are **not** exercised by these numbers.

## Top 3 risks for the board

1. **The panel fbdev `fsync` + partial-row diff are only compile/test-covered on the PC.** With
   `CZDJ_SHOT` the app never opens `/dev/fb0`; `FSYNC=1` (new default) issues an `fsync` every frame
   and `PDIFF=1` sends only changed rows. On the device this can expose fbdev latency, tearing, or a
   stale-row bug that the PC matrix cannot see. First device run should compare `CZDJ_FSYNC=0` and
   `CZDJ_PDIFF=0` against the defaults, watching for tearing and frame pacing.
2. **`libczmix.so` v4 must actually ship.** `NPANEL` turns on only when `cmix_version() >= 4` and the
   run is panel-only; an older library silently falls back (safe), but a mismatched ARM build where
   `cmix_rgba`/`cmix_mask`/`cmix_rect` are present with a different blend/rounding would corrupt the
   LCD strips. Check `build_deb.py` output and `cmix_version()` on the board before trusting the panel
   screenshot.
3. **The mid-frame numpy→PIL fallback is only smoke-tested on the pages we scripted.** Menus, library,
   help and the 303 page switch the canvas to PIL when they draw `polygon`/`ellipse`/`arc`; every
   panel submenu (controller learn, EQ, network, recording, dialogs) was not individually opened. A
   subpage that draws a numpy-incompatible primitive before/after an LCD strip could still lose text.
   The board run should page through the menu and the 303 library, not only the mix screen.
