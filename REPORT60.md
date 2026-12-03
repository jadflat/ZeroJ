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
