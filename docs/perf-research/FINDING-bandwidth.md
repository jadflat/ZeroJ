# Finding (2026-12-13): the slow frames are HDMI memory traffic

The slow frames come from the sheer bytes the HDMI path moves, as MiniMax and GLM suspected.

Board A/B on 0.8.66, two decks, interleaved pairs:

| Setting | fps | p95 (ms) | vs default |
|---|---|---|---|
| default | 58.0 | 20.8 | |
| CZDJ_SCROLL_FPS=30 | 58.5 | 19.7 | +0.5 |
| GLIBC_TUNABLES malloc thresholds 64 MB | 58.1 | 20.7 | no change |
| CZDJ_SCALE=4 (2.2x fewer HDMI pixels, test only) | 59.35 | 18.2 | +1.4, slow frames halved |

The HDMI fb0 is vc4-drm fbdev emulation, so the kernel copies every frame once more on the events workqueue (kworker about 15% of a core).

Directions:
- one-pass HDMI compose (CZDJ_HD1PASS);
- stop the wave scroller re-rendering a whole 2.2 MB lane (CZDJ_SCINC);
- skip the kernel's extra copy (render into hvs_mirror's DRM plane).
