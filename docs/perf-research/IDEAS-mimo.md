# IDEAS (mimo): slow-frame bursts, 60 fps

## Verdict: bandwidth/L2 stolen by a bursty peer; a firmware clock cap is the one rival
- Uniform 1.5x on draw+prep+show with identical content and (nominally) no run-queue wait means the
  core is *stalling*, not queued. Every section here is memory-bound (numpy draw streams frame
  buffers, show/prep are memcpys), and BCM2710 has ONE memory controller + shared L2 for all 4 A53:
  any peer saturating DRAM slows all cores' memory-bound code by the same factor.
- Burst source #1: kswapd 2.6% + 800 minor faults/s = the app churns allocations, kswapd wakes and
  LRU-scans (random page-struct reads = pure bandwidth) for 15-300 ms, irregular, then sleeps.
  That is the observed signature exactly. kworker/2:1+events 15% is almost certainly the panel's
  fb_deferred_io_work (system_wq = "+events", ~2 ms/frame = 12% of a core): constant traffic that
  eats the margin, not the burst itself.
- Rival (not properly excluded): 0x20000 is bit 17 = "Arm frequency capping HAS occurred" (bit 19
  would be the soft temp limit) - the firmware HAS capped the ARM since boot, board at 70 C. "1 GHz
  all run" only proves the clock *outside* bursts; 1000 -> 667 MHz is exactly 1.5x.
- Rival 2: IRQ/softirq steal - schedstat run-queue wait does NOT count time in IRQ handlers, so
  "small wait" does not exclude Wi-Fi/BT/SDIO/vchiq interrupt storms (also irregular 15-300 ms).
- Caveat: 41-71 ms/s of wait, IF it sits in the 7-12 slow frames/s, is 4-6 ms per slow frame - enough
  to explain the whole 1.5x; sampled once per 10 s window, so per-group it is unproven.

## Prove it (read-only, app-side, ~10 lines total)
1. Discriminator first: in Perf2, read schedstat + time.thread_time per FRAME (not per window) and
   group slow vs normal; add /proc/stat irq+softirq deltas per window.
   - wait up only in slow -> off-CPU (RT audio burst / thread pile-up), fix = scheduling, not bandwidth
   - thread_time up with wall -> on-CPU stall; then run 2 and 4 to split clock vs bandwidth
   - irq/softirq up with bursts -> interrupt steal
2. Clock: vcgencmd get_throttled diff across each slow burst + measure_clock arm at ~50 Hz on a side
   thread for 2 s whenever a burst starts. Bits 17/18/19 growing, or arm < 1000000, = firmware cap
   proven in 5 minutes (it is the only rival that gives a clean 1.5x).
3. Reclaim: /proc/vmstat deltas per 10 s window (pgscan_kswapd, pgscan_direct, allocstall, pgpgout,
   nr_dirty) + /proc/pressure/memory. If they move with the slow-frame count -> burst = reclaim/
   writeback; if allocstall > 0 the UI thread itself entered direct reclaim.
4. Bandwidth probe: time a fixed 4 MB memcpy and a 64 KB L2-resident copy in the loop tail (~40 us).
   4 MB up / 64 KB flat -> DRAM contention; both up -> clock; 64 KB up -> L2 eviction (cache war).
5. Attribution without root: one `cat /proc/<kworker-tid>/stack` during a burst, or A/B toggles
   (FSYNC=0, CZDJ_SCROLL=0, stderr -> local file not SSH, BT/Wi-Fi idle, no recording) watching that
   tid's /proc stat + the slow-frame %. Note the FD line prints every frame with flush=True: over SSH
   that is a Wi-Fi TX burst 60x/s through the very radio the code says bursts (czdj.py:9940).

## Fixes, ranked (app-only, none of the five already planned)
1. Pool the per-frame numpy temporaries (title_strip's np.empty+astype, the ascontiguousarray in
   scroll_lanes/panel_titles) and buffer FD/[perf] prints per window - NOT the fr buffer (planned):
   kills the 800 minor faults/s and dirty-page churn that wake kswapd. Gain: high if (3) shows
   pgscan. Risk: low.
2. Gate FbScreen.flush: czdj.py:6112 calls flush() even when rects is empty - skip the fsync/wake
   when neither hd_565 packed anything nor the scroller wrote lanes since the last flush (both are
   known). Frees the constant ~15% kworker/2:1+events traffic that eats the margin bursts need.
   Gain: medium (raises the ceiling under every cause). Risk: low.
3. Stagger the vsync-locked threads: hd_scroll_run2, hd_jog_run2, the hdmi compose worker and the panel
   flush all wake on the same FBIO_WAITFORVSYNC edge, stacking DRAM peaks per frame - phase-offset
   jog/compose ~4/8 ms at spawn (one line each). Gain: medium. Risk: low.
4. Burst shedding: when get_throttled bits step or memory PSI crosses a threshold, skip alternate
   HDMI presents (mirror holds <= 33 ms), panel_titles and overlay pastes until it passes. Bounds p95
   under EITHER cause. Gain: medium on p95, none on mean. Risk: brief mirror stutter, bursts only.
5. Dirty-rect panel drawing: draw is 7.0 ms = 60% of the frame and rebuilds the whole 320x170 every
   time; reuse FastDraw's dirty boxes to repaint only changed widgets into a persistent frame (not
   buffer reuse - the repaint itself becomes partial). Gain: high. Risk: medium-high (stale frames),
   do last, after 1-4.
- Conditional: if (1) shows wait in slow frames only, phase-shift the heavy draw into the audio thread's
  idle half (its 10.7 ms blocks run "in bursts", czdj.py:2927). Gain: up to 41-71 ms/s. Risk: low.
