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
