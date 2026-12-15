# CZDJ_HDDRM: HDMI via a DRM plane instead of /dev/fb0 (prototype, default OFF)

`CZDJ_HDDRM=1` makes `HdmiScreen` present the HDMI picture from two DRM dumb
buffers on a plane (czhdmi `hd_drm_*`, hd_version 17) instead of writing the
vc4-drm fbdev emulation buffer, whose per-frame kernel copy
(`FINDING-bandwidth.md`) this removes. Default off: the fbdev path is
byte-for-byte the old one. Any DRM error in `hd_drm_open()` (no master, busy,
no plane) cleans up, touches nothing, returns 0, and the app stays on fbdev.

How it works, briefly:

- `hd_drm_open(w, h)` (the fb geometry) takes the HDMI CRTC (`drmSetMaster`,
  like `hvs_mirror.c`), prefers the CRTC's primary plane (the one fbdev was
  scanning) and falls back to a free overlay, then makes two `w x h` RGB565
  dumb buffers, centred on the mode with black bars, exactly where fbdev put
  the frame. Atomic commit + page-flip event where the plane exposes all
  properties, legacy `drmModeSetPlane` otherwise.
- Writers never change shape: `NativeOut._compose` composes into the shadow as
  before but skips its `hd_present`; `HdmiScreen.show` then calls
  `NativeOut.drm_finish`, which presents into the current back buffer the
  union of this frame's and the previous frame's dirty cells (buffers
  alternate, so a cell touched last frame is stale in the back buffer) and
  flips. The C run loops (wave/jog/merge) re-fetch `hd_drm_back()` every tick
  and hold off flips while a tick draws (`hdrm_begin/end`).
- hd_present skips the wave/jog/clock/title boxes; those belong to the C
  threads. A flip bumps `hdrm_gen` and each lane's "already on screen" check
  keys on it, so a still box is redrawn whole into the new back buffer.
- Screenshots (`CZDJ_SHOTDIR`) read the front buffer. The video recorder
  films `/dev/fb0`, so while a capture runs the screen mirrors the front
  buffer back into fb0 (only while recording); the mirror stops at
  stop/cancel. A failed flip commit degrades inside C to single-buffer mode
  (same buffer back and front, tearing returns, no crash) — the app keeps
  running and `hd_drm_close()` at exit restores the saved plane/CRTC.

Stage 2 (each wave lane on its own overlay plane scrolling by `src_x`) is
**not** done: it waits until stage 1 is proven on the board.

## PC results (this change)

- `tools/perf/drm_eq.py` (fake malloc double buffer): 300 random frames
  present+lag+flip vs fbdev, **0 mismatched frames, 0 differing pixels**;
  frozen wave lane and held title redraw correctly after a flip; timing
  (median of 7x60, 640x340, 25% cells): old present 0.031 ms/frame, new
  present+lag+flip 0.040 ms/frame — i.e. unchanged within fake-flip noise.
  The PC cannot measure the board win (no kernel fbdev copy on the PC).
- `drawbench.py --stage`, `--all`, `--all --panel`: equivalence
  **0 mismatches** both; `--all` totals +2.8% (cpu/frame identical),
  `--panel` -0.2% — noise, OFF path unchanged.

## Board checklist (the part the PC cannot prove)

Build `libczhdmi.so` with the usual aarch64 command (compiles warning-free),
run with `CZDJ_HDDRM=1`:

1. Log line: plane taken (no "staying on fbdev" line); picture centred with
   the same black bars as fbdev, panel (320x170) unaffected.
2. No tearing on the scrolling waves/jogs while playing 2 decks; clocks and
   titles move smoothly and **do not blink or vanish on alternate frames**
   (generation redraw). Pause: jogs/clocks stay put and stay visible.
3. Seek, track load, loop-colour change, dialog over a lane (`hd_mask_set`):
   nothing stale left in a lane box.
4. FPS (`CZDJ_STATS`): 2-deck play-only vs `CZDJ_HDDRM` off, then recording,
   then saving. Expect the fbdev copy (~470 MB/s at 1080p60) gone; watch the
   p95 tail, not just the mean.
5. Screenshot with `CZDJ_SHOTDIR`: same picture as the fbdev shot.
6. Video record (warm start and normal, incl. the session encoder): the film
   is the real picture, not black; after stopping, fps recovers (mirror off).
7. Quit: the HDMI picture is restored/blacked as before, no leftover frame
   when the mirror service is off; relaunch works.
8. `CZDJ_HDDRM=1` with no display / plane busy: falls back to fbdev, no
   crash, no black screen. Monitor plugged after boot, then launch.

## Known prototype limits

- In DRM mode `show()` waits for the compose worker (`drm_finish` syncs) and
  commits every frame, even idle ones: the async overlap and the idle-no-flip
  optimisation are future work, as is stage 2.
- The recorder mirror copies the presented rectangle per frame while
  recording (the price of filming fb0); the session encoder's one priming
  frame, taken while silent, may be black in DRM mode.
- A thread that fetches the back buffer just as a flip lands can draw one
  tick into the buffer that just went on the glass; the generation redraw
  puts it right next frame. Worst case is one frame of one box.
