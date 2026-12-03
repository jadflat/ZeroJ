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
