# ZeroJ: why every section is 1.5x slower in bursts, and what to do
## Verdict
It is a **memory-bandwidth / cache problem, not a scheduling one**: the frame is running, not
waiting. The biggest single consumer is the **kernel's DRM-fbdev copy** of the 1920x1020 HDMI
buffer, done by `kworker/*+events` (drm_fbdev_generic_update runs on the system "events"
workqueue) - 3.93 MB read + 3.93 MB write **per frame** = 470 MB/s at 60 Hz = ~2.6 ms on a 1 GHz
A53 = 15.6% of a core. That matches "kworker/2:1+events ~15% CPU" exactly.
Per-frame DRAM traffic today (all on the same ~1 GB/s LPDDR2): app `NativeOut.shadow` 3.93 MB
(`czdj.py:6360`) + the `hd_present` copy (`czdj.py:6365`); kernel fbdev shmem -> DRM plane
7.86 MB (the `events` kworker); GPU scanout 3.93 MB; scroller `sc_copy` 0.92 MB per lane per
frame (`czhdmi.c:1269`) plus `sc_render` re-baking a whole lane picture (2 x 1.1 MB) whenever
|off| > margin (`czhdmi.c:1323`) - a 2.2 MB streaming burst that evicts the 512 KB L2 the UI
thread draws from; audio/PipeWire and kswapd take what is left.
Ruled out: thermal (0x20000 is the *sticky* "soft temp limit occurred" bit, not an active
throttle; the clock is pinned at 1 GHz), page reclaim (the mapped fbdev shmem is not reclaimable;
kswapd 2.6% is a symptom), the panel SPI copy (108 KB/frame).
## Prove it cheaply, app-only (in this order)
1. **Read the [perf2] line you already print** (`czdj.py:378`). Slow frames with `cpu ~ wall` =>
   the thread ran but stalled (bandwidth/cache); `cpu << wall` => you are preempted and this
   whole diagnosis is wrong - go to step 6.
2. **Bandwidth canary** (new, ~10 lines): a thread that does `a[:] = b` on a 4 MB numpy buffer
   in a loop and prints its own GB/s every 50 ms with a timestamp. If the canary's GB/s dips
   exactly when frames slow, DRAM bandwidth is the cause and it shows the headroom. A second
   canary re-reading a 256 KB hot buffer: if *that* jumps 1.5x in the bursts, it is L2 eviction
   (the scroller), not raw bandwidth.
3. **Account the events workqueue** (new, ~15 lines): once a second, scan
   `/proc/*/task/*/comm` for `+events`, read those tids' `/proc/<tid>/stat` utime+stime, print the
   delta next to the frame stats. If it tracks the slow-frame bursts, the kernel copy is in them.
4. **Confirm the fbdev is DRM-backed**: `readlink /sys/class/video4linux/fb0/device/driver`
   ("drm" => drm_fbdev emulation => the kernel copy is real).
5. **A/B the traffic** (no new code): (a) `CZDJ_SCALE=4` (1.74 MB, 2.2x less) vs 6 - if the
   slow-frame % scales with the pixel count it is traffic-bound; (b) the launcher's MIRROR mode
   (low-res app + `hvs_mirror` scaling, no kernel fbdev copy) - far fewer slow frames means the
   kernel copy is the culprit; (c) run the HDMI scroller at 15 Hz (its fps is already a parameter)
   - if the bursts shrink, `sc_render`/`sc_copy` contributes.
6. Only if step 1 says "preempted": the RT engine (`djeng` at SCHED_RR 18) or PipeWire's
   data-loop lands inside the frame; then it is priority/affinity, not bandwidth.
## Fixes, ranked (app-only, new)
1. **Present the HDMI from the app's own DRM plane** (high gain, medium risk). `hvs_mirror` already
   creates a 1920x1020 RGB565 dumb buffer and commits it to a plane (`hvs_mirror.c:618-652`). Let
   it hand that buffer to the app (fd/address via env or a socket) and let the app render straight
   into the scanout buffer instead of into the fbdev: the kernel copy (7.86 MB/frame) and the
   app's shadow->fb copy (up to 7.86 MB) both disappear, ~20 MB/frame -> ~8 MB/frame. Keep the
   fbdev path as a fallback (`CZDJ_HDMI=fbdev`). Risk: tearing (already possible), DRM master
   contention, the app must not write outside its rect.
2. **Refresh the big screen at 30 Hz** (high gain, low risk). The panel stays at 60 Hz; the HDMI
   compose skips every other frame and the C scroller's run fps drops to 30 (its parameter
   already exists). Halves the HDMI traffic and the kernel copies. Risk: 30 Hz on the TV.3. **Make the lane picture content-relative** (medium gain, medium risk). Today `sc_render`
   re-bakes the whole lane (2.2 MB) whenever the scroll passes the margin, because the beat grid
   and the cue are baked at screen-absolute positions (`czhdmi.c:1170-1256`). Draw the grid/cue in
   the copy pass instead, so the picture only changes when the track data changes: the 15-300 ms
   bursts disappear and the hot set shrinks by megabytes. Cheaper 80% version: keep the design,
   shrink `SC_MARGIN` (192 -> 48) and re-render only on `pic_gen` change.
4. **Prefault the big buffers** (low-med gain, low risk). Touch the 3.93 MB `shadow`
   (`czdj.py:6360`), the fbdev mapping and the scroller's `pics[4]` buffers at startup
   (`malloc` -> one byte per page): kills ~800 minor faults/s and the first-touch zeroing.
5. **Stop fsyncing the panel 60x/s** (low gain, low risk). The flush thread (`czdj.py:6144`)
   forces the panel driver's deferred-IO, which runs on the *same* "events" workqueue as the DRM
   copy and serialises behind it. The panel SPI cannot take 60 full frames anyway: fsync every
   2nd frame, or only when the panel content changed.
