# HVS/DRM mirror bridge — branch `fps/hvs`

Base: `9076ab8` (fps/integration, ZeroJ 0.7.7+). New file: `src/native/hvs_mirror.c`.
`fb_mirror.c`, `fb_mirror_core.h`, `czdj.py`, `czdj_launch.py` and `build_deb.py` are **not** changed;
HVS is optional and the CPU mirror remains the fallback. Device test plan: `docs/hvs_test_plan.md`.

## 1. What the prototypes did and what was fixed

`zj60/mirror_hvs.c` and `zj60/hvs_fb.c` proved the idea (RGB565 dumb buffer + 6x/2x HVS plane),
but neither was safe to ship. Bugs found and fixed in `hvs_mirror.c`:

| # | Prototype bug | Fix in the helper |
|---|---|---|
| 1 | `drmOpen(NULL, NULL)` / hardcoded `/dev/fb1` or `/dev/fb0`; fb numbers swap and the first card/connector may be the 320x170 panel | explicit `/dev/dri/card0`; find fbdev by geometry (as `fb_mirror.c`/`HdmiScreen` do), with `CZDJ_MIRROR_SRC` / `CZDJ_HDMI_FB` overrides; connector must be HDMI and have a mode ≥1920x1020 |
| 2 | Connector taken as the first connected one — on this board that can be the DSI panel, so the plane would be set on the wrong CRTC | filter `DRM_MODE_CONNECTOR_HDMIA..D`, resolve encoder→CRTC with fallback, pick best mode, save that CRTC's old state |
| 3 | First RGB565 plane wins, even one already driving another output; no overlay/primary preference | score overlay > primary > unknown, reject cursor planes, reject planes with `crtc_id` set to another CRTC; keep the chosen plane's original state for restore |
| 4 | `drmModeSetPlane` failures printed only for the first 3 frames and ignored afterwards — a rejected plane looked like a working mirror and never gave the launcher a chance to fall back | validate a real frame **before** entering the loop; any presentation failure prints a clear error and exits 1 without writing fbdev |
| 5 | `munmap(buf[i], 320*170*2)` / `sw*sh*2` but the GEM buffer is `pitch*height` (pitch is aligned, e.g. 1024 B for a 640 B row) | store and unmap `creq.size`, validate `pitch >= sw*2` and `size >= pitch*height` |
| 6 | No check that the fbdev is really RGB565; no stride/rect/pitch bounds checks | check 5/6/5 channel layout, visible *and* virtual size, `smem_len`, `line_length`, rect inside the mapping; bounds-check source rows in the copy |
| 7 | Every early error path leaked fbs, dumb buffers, mmap, CRTC/resource objects and DRM master | one idempotent `atexit` cleanup on every exit path; all resources tracked in one context |
| 8 | Restore only called `drmModeSetCrtc` — an overlay plane stayed on top, so the console was still covered after exit | disable our plane (FB_ID=0), restore the old CRTC/FB/mode, then restore the original plane state (only if that plane was active), drop master, free buffers |
| 9 | No restore for SIGTERM/SIGINT during normal operation beyond the loop; none at all on error exits | `sigaction` for SIGINT/SIGTERM sets a flag, the loop stops, `atexit` restores; same cleanup for error exits |
| 10 | Absolute sleep was never reset after a late wake, so the mirror burst frames to catch up; `clock_nanosleep` EINTR unchecked | free-run pacing: if >2 periods late, restart the clock; 60 Hz `TIMER_ABSTIME`; `NSEC/60 = 16666667` (the generic `1e9/fps` float cast gave 16666666 and drifted) |
| 11 | Plane destination `(0,0,1920,1020)` on a 1920x1080 HDMI mode left a 60 px black strip at the bottom, unlike `fb_mirror`'s centred output | dest is centred from the actual CRTC mode: `(0,30,1920,1020)` for 1920x1080 — same as `device_native_hvs.sh` |
| 12 | `drmModeSetPlane` is a legacy immediate update: no vblank completion, so scanout can tear; no double-buffer ownership discipline | try atomic plane commits with `DRM_MODE_PAGE_FLIP_EVENT` and wait for the event before reusing a buffer; two buffers alternating front/back; fall back to legacy with an explicit `(may tear)` warning if atomic is unavailable/rejected |
| 13 | Prototype CLI required the caller to know fb numbers and literal source/dest rects; `hvs_fb` did not check that the dest fitted the CRTC | `--mirror` and `--native3[=2|3|4]`; source rect derived from the app's `HdmiScreen` centring (`PANEL*SCALE` centred in fb), dest derived from the CRTC mode, both validated |

`--native3` source/dest by SCALE (fb 1920x1080, CRTC 1920x1080, `CZDJ_SCALE=S`):

| SCALE | source rect on fb0 | hardware scale | plane dest |
|---:|---|---:|---|
| 2 | 640x340 at (640,370) | 3x | 1920x1020 at (0,30) |
| 3 | 960x510 at (480,285) | 2x | 1920x1020 at (0,30) |
| 4 | 1280x680 at (320,170) | 1.5x | 1920x1020 at (0,30) |

Exit codes: **0** clean stop/restored, **1** DRM/plane/presentation failure (caller must use
`fb_mirror`), **2** usage. On failure paths the helper never writes to fbdev, so the existing
CPU mirror can take over. The helper prints one `%.1f fps` line every 2 s, like the prototypes.

## 2. Build status

Cross build with the repo's Zig (same target flags as `build_deb.py`) **fails, as expected**:

```
$ZIG cc -target aarch64-linux-gnu.2.36 -mcpu=cortex_a53 -O2 -ldrm ... hvs_mirror.c
error: unable to find dynamic system library "drm" using strategy paths_first. searched paths: none
$ZIG cc ... -c hvs_mirror.c
xf86drm.h: file not found
```

The Zig sysroot has neither libdrm headers nor `libdrm.so`; this is not a source error. To check the
source anyway, it was compiled to an aarch64 object with `-Wall -Wextra -std=gnu99` against minimal
local declarations of the libdrm API: **no errors, no warnings**. That is a syntax/type check only —
it does not prove a link or a board run. Built on the device with:

```
gcc -O2 -std=gnu99 -Wall -Wextra -o hvs_mirror src/native/hvs_mirror.c \
    $(pkg-config --cflags --libs libdrm)
```

`libdrm2` is on the OS; `pkg-config libdrm` needs `libdrm-dev` headers (the prototypes were built
that way on the device). No compile/link/run was possible here: no device, no network.

### What `build_deb.py` needs later (not done here)

1. `PROGRAMS` must include `"hvs_mirror": "hvs_mirror.c"`; that automatically adds
   `usr/lib/cz-dj/hvs_mirror` (mode 755) to `FILES` and to the ELF check in `policy()`.
2. `build_libs()` must pass per-program flags: currently `fb_mirror` gets no extras; `hvs_mirror`
   needs `-ldrm` plus `-I`/`-L`/`--sysroot` pointing at an aarch64 `libdrm-dev` sysroot, or the
   build must happen on the device and copy the ELF into `bin/`. Do **not** add `-ldrm` to all
   programs (the CPU mirror does not need it).
3. `control` needs no change if `libdrm2` stays preinstalled; add a versioned dependency only if
   the target OS ever drops it.
4. Launcher integration is separate: try `hvs_mirror --mirror` once, on non-zero exit start
   `fb_mirror` (and stop restarting HVS in the 2 s loop); add a `NATIVE 960` mode that launches the
   app with `CZDJ_HIRES=1 CZDJ_SCALE=3` and `hvs_mirror --native3 3`. `czdj.py`'s `HAS_MIRROR`
   check only concerns the CPU mirror and needs no change for the HVS path.

## 3. Risks / open questions

* **DRM master.** `drmSetMaster` fails if a compositor or another process holds master (X, a
  kiosk shell, another mirror). The helper then exits 1 with a named error and touches nothing.
  On this board no compositor is expected; confirm with `fuser /dev/dri/card0` before a run.
* **Plane availability.** Overlay first, primary second; VC4 has few planes and the panel/panel
  CRTC may already own one. Planes in use by another CRTC are skipped. If there is no suitable
  plane, the helper fails cleanly instead of hijacking the console. A compositor could also put a
  plane above ours — then the picture would be hidden even though fps looks good.
* **fb0/fb1.** Discovery is by geometry, with env overrides. In `--native3` the app must be run
  with `CZDJ_HIRES=1 CZDJ_SCALE=S`; otherwise the expected rect is not drawn and the helper will
  scale black bars. The helper reads fbdev while the app writes it: a partially composed frame can
  be captured. The prototypes have the same limitation; no extra sync is possible without changing
  the app.
* **Tearing.** `drmModeSetPlane` is not a page-flip API; whether VC4 delays it to vblank is not
  measurable here. The helper prefers atomic flips with completion events (event timeout: 1 s,
  then it switches to legacy and says so). Double buffering prevents copying over the displayed
  buffer, but a legacy plane update can still land mid-scanout. Inspect the startup line to see
  which path was used.
* **Restore.** SIGKILL/power loss cannot be recovered by userspace. Disable-plane and CRTC restore
  are best-effort: failures are printed as warnings and the process still exits. Signal handling
  uses a flag, not DRM calls in the handler. Confirm the console returns after both SIGTERM and
  SIGINT (test plan).
* **Mode geometry.** A monitor mode smaller than 1920x1020 is rejected. A mode larger than
  1920x1080 centres the 1920x1020 plane; the native source rect still comes from the fbdev's
  visible size, so unusual fb/mode combinations need a board check.
* **Not integrated.** The current launcher would restart any mirror that exits, including a
  failed HVS helper; the one-shot fallback change listed above is required before this can be
  made a default. This commit deliberately leaves the CPU path untouched.

## 4. What the board run must prove

1. `gcc` build from the device links (headers/libs present) and `hvs_mirror --mirror` reports
   **~59-61 fps** every 2 s for 10 s, with app stats still ~60/58 and no audio xrun.
2. `--native3` (SCALE 3, then 2 and 4) reports the same fps, the scaled picture is centered and
   sharp (no black bars inside 1920x1020), and app CPU is lower than NATIVE 1080 (SCALE 6).
3. The startup line shows which path is used; if it says `legacy SetPlane (may tear)`, a moving
   text test must show whether tearing is visible and whether atomic commits are rejected.
4. After SIGTERM **and** SIGINT, the plane is unbound (`modetest -M vc4 -p` shows no FB_ID on it)
   and the console/fb0 picture returns; no lingering process holds DRM master.
5. With DRM/master/plane unavailable the helper exits non-zero with the named error, writes
   nothing to fbdev, and the CPU `fb_mirror` takes over cleanly.

Commands and expected values: `docs/hvs_test_plan.md`.

---

# GIL track (branch fps/gil)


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

---

# INTEGRATION-CHECK track (branch fps/intcheck)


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

# Frame-tail (p95/p99) analysis — branch `fps/p95`

Base: `c0ec568` (fps/integration). Commits: `2ef5a90` (instrumentation, no behaviour change),
`c33d41e` (two fixes behind default-on flags `CZDJ_DROPSLIM`, `CZDJ_SAVEIDLE`).
PC proxy only: board numbers will be larger — this app's whole frame work is ~1.3 ms on the PC
against 12–13 ms p50 on the board, i.e. roughly a ×10 CPU factor for the Python-side costs.

## 1. Method

`CZDJ_FRAMEDBG=1` (tooling commit) makes the main loop print a CSV line per frame: frame period,
work split into pre/draw/prep/show/keys/keyh/tail/drops/aud/eng/prefetch, GC pause ms since the
last frame, plus `FD+` lines for rare sync events (`save_cfg`, 10 s `gc-summary`). Runner, 40 s
busy key scripts (`p95.keys`, `p95dirty.keys` — the latter presses `leftalt`, which marks the
config dirty mid-set; note the old `*.keys` scripts pressed bare `alt`, a no-op) and percentile
analyzer: `tools/fps60/p95/`. Runs: `zj60/int/p95-{base,fix,nofix}-{panel,native}`, ~2150 busy
frames each, view 0, 60 fps. The PC `period` column p50 is ~18.6 ms, not 16.7 — Windows sleep
overshoot even at 1 ms timer granularity: on the PC the *period* tail is a harness artifact, so
cause attribution uses the `work`/section columns, which exclude sleeping.

## 2. Ranked causes

| # | Cause | Evidence (PC) | How often | Fix | Status |
|---|---|---|---|---|---|
| 1 | `DropLog.tick` walks PATH with `shutil.which("pw-top")` **on the UI thread**, before the `test_null` short-circuit; plus per-tick `context()` file reads | `drops` bucket p99 4.35–4.60 ms, **max 12.3 ms**, in 39/39 one-second ticks (nofix-panel/native runs; isolated `which()` micro-bench: 2.9 ms/call) | once per second, always → one guaranteed frame hit per second; ×10 CPU ≈ 30–120 ms on the board = the 25–40 ms p99 shape | cache the which() result per process (`DROPSLIM`, default on; =0 restores) | **fixed** `c33d41e`: drops p99 → 0.25 ms |
| 2 | Config save in the frame loop: json dump + flush + **fsync** + replace, 0.5 s after any encoder/zoom/loop/hot-cue change (lines 6228/9101/8433 dirty it — the knob does this during a set) | `FD+ save_cfg` 4.2–7.3 ms at t=14.5, 21.5 **inside moving frames** (nofix); worst tail frame t=14.525 tail 6.9 ms. NTFS fsync is fast; an SD-card fsync of the same file is tens of ms | every config gesture while playing | defer to a non-moving frame, 10 s backstop, quit-save untouched (`SAVEIDLE`) | **fixed** `c33d41e`: no mid-play saves; remaining FD+ at t=31 (backstop) + quit |
| 3 | Python GC | weak on PC: 1.0–3.2 ms total per 40 s, max frame 0.3–1.2 ms, ~10 frames/run with a pause; gc-summary gen0-dominated | several times per second of allocations | raise gen0 threshold + `gc.freeze()` after prewarm behind a flag — **not implemented**: only provable on the board (×10 pause, gen2 heap is bigger) | recommendation |
| 4 | Track-load / first-hires-composition frames | `draw` spikes 8–22 ms at t=3.0 (z/preview) and t=4.4 (tab load) in native runs vs p95 2.7; panel-mode draw stays ≤4.2 ms | at cue/load events (event-driven, not periodic); board ≈ 80–200 ms of one-frame stall | mostly unavoidable first-frame cost; keep `list_dir`+`_prepare` off the UI thread (mostly are already); board-verify with FD | recommendation |
| 5 | Library scan on browser navigation | `keyh` 13.1 ms at t=4.41 (tab/down/c) **on a 2-file directory** — `list_dir` runs `os.listdir`+`isdir`+`nas_view` on the UI thread | every tab/down in lib mode; hundreds of files on the card → far worse | move `list_dir` to the jobs thread, swap entries when done | recommendation (bigger change) |
| 6 | Panel blit path itself (`hd_565` + fsync, full frame every frame since `PDIFF=0` is the default) | **not measurable on PC** (no fbdev; `show` p50 0.00 panel / handoff p99 1.6 ms native). The board comment says a full 320x170 frame is 17.6 ms on the 50 MHz SPI link — consistent with board p50 12–13 ms and p95 18 | every frame (board) | `CZDJ_PDIFF=1` (dirty-row diff, code exists) or make the scroller own more rows | **board A/B required** — do not flip the default blind |
| 7 | Audio-callback interplay (GIL, engine thread) | PC: worst block 1.6–4.7 ms, `late 0 xrun 0`, no frame attributable; `sys.setswitchinterval(0.002)` already tuned in fps/gil | — | board: correlate `FD` draw/tail spikes with `eng.worst` | board check |
| 8 | JPEG/PIL work, autosave | no per-frame PIL found in the loop (jog LANCZOS prewarm is startup-only, czdj.py:933); no autosave besides save_cfg | — | — | ruled out |

## 3. Measured p50/p95/p99 (PC harness, busy frames, ms)

| run | period p50/p95/p99 | work p50/p95/p99 | work max | drops p99 | mid-play save_cfg |
|---|---|---|---|---|---|
| nofix panel | 18.62 / 20.94 / 21.95 | 1.26 / 2.97 / **6.85** | 14.60 | 4.60 | 2 (t=14.5, 21.5) |
| fix panel | 18.66 / 20.93 / 21.70 | 1.28 / 2.90 / **3.12** | 10.91 | 0.25 | 0 |
| nofix native | 18.54 / 21.18 / 22.43 | 1.33 / 3.21 / **6.14** | 26.79 | 4.50 | 2 |
| fix native | 18.61 / 20.76 / 22.46 | 1.36 / 3.07 / **4.08** | 24.69* | 0.26 | 0 |

\* both native maxes are the first-frame/prewarm draw, not periodic. p50/p95 of `work` are unchanged
(the fixes only remove the tail); p99 drops 54–33 %. `period` p50/p95 on PC are sleep-granularity
artifacts (see §1) and are **not** comparable to the board's 12–13/18 ms.

## 4. Output identity

Fix hunks touch no render code (diff = 3 sites). Shots: `check_shots.py` 8/8 sane; per-shot luma
mean/std for mixA/mixB/longA/longB match between the fixed run and **two** repeats of the no-fix
build within ≤0.2 (e.g. mixB mean 49.959/49.968/50.014) — pixel diffs between runs are the
clock-timed playhead position, same size with or without the fix.

## 5. What must be confirmed on the board

1. Run the instrumented build with `CZDJ_FRAMEDBG=1` for 60 s of mix + a knob/zoom gesture; send
   the run.out: confirms causes #1/#2 with board-multiplied numbers, and the FD `gc-summary` line
   settles #3 (gen0/gen1/gen2 pause ms).
2. A/B `CZDJ_DROPSLIM=0` / `CZDJ_SAVEIDLE=0` against defaults for the board p95/p99.
3. A/B `CZDJ_PDIFF=1` (dirty-row panel diff) for p50 — the panel link is the one candidate the PC
   cannot see at all.
4. Correlate remaining spikes with `eng.worst`/`late` (audio thread) before touching GC.
