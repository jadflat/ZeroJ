# RESEARCH R2 — HDMI double buffering / page flip, app-only (ZeroJ 0.8.65)

**Verdict in one line:** double buffering with a real page flip *is* reachable without root (by taking DRM
master on `/dev/dri/card0`, exactly as the shipped `hvs_mirror` already does), but the fbdev pan route is
closed on a stock Pi OS (boot-time module param), and neither route reduces the CPU that causes the p95
21–30 ms tail. Expected fps gain ≈ 0 (±1); the only real prize is tear-free presentation without
vsync-locking the writers. Not worth it for the 60 fps goal.

## 1. What ZeroJ does today

- Single fbdev buffer, written in place: `HdmiScreen.__init__` opens the fb `r+b`, `FBIOBLANK`-unblanks,
  reads `yres` + `line_length` and `mmap`s `stride*h` (only `yres`, never `yres_virtual`)
  — `src/app/czdj.py:6714-6727`. Frame is 1920x1020 (`SCALE=6`, `czdj.py:75`), placed at (0,30) in a
  1920x1080 buffer (`6728-6729`).
- Off-screen compose + dirty-span copy (this is the "tearing avoidance copy"): the app renders into
  `self.shadow` (`czdj.py:6360-6365`) and only changed 8x8 cells are copied into the visible buffer
  (`hd_present`, `src/native/czhdmi.c:672-703`). There is **no** full-frame copy today, so a flip cannot
  remove a copy — it would *add* one.
- vsync: two long-lived C threads block in `FBIO_WAITFORVSYNC` per tick
  (`czhdmi.c:1442`, `1485` = wave/clocks; `2227`, `2424`, `2510` = jog/merge/panel) and publish the wake
  time with `sc_vsync_at()` / `hd_vsync_time()` (`czhdmi.c:750-754`). Python's `VLock` then starts the next
  frame just after that instant (`czdj.py:6189-6205`, used at `17852-17855`). Every waiter on the same
  vblank wakes at the same instant — that is the source of the main thread's 25–40 involuntary switches/s.

## 2. Kernel facts (Raspberry Pi OS bookworm, vc4, drm_fbdev)

**2a. fbdev double buffer = `drm_fbdev_overalloc`, boot-time only.**
`drm_fb_helper_find_sizes()` allocates `surface_height = height * drm_fbdev_overalloc / 100`, and
`__fill_var()` sets `var.yres_virtual = fb->height`. `CONFIG_DRM_FBDEV_OVERALLOC` defaults to **100**
("Typical values for double buffering will be 200, triple buffering 300"), and the knob is a module
parameter declared `module_param(drm_fbdev_overalloc, int, 0444)` — read-only in sysfs, and read only when
the fbdev is probed (module load / boot). Sources: `drivers/gpu/drm/drm_fb_helper.c`
(torvalds & raspberrypi/linux), `drivers/gpu/drm/Kconfig` / `drivers/gpu/drm/clients/Kconfig`
(e.g. https://github.com/torvalds/linux/blob/master/drivers/gpu/drm/drm_fb_helper.c,
https://github.com/torvalds/linux/blob/master/drivers/gpu/drm/clients/Kconfig).
`arch/arm64/configs/bcm2711_defconfig` has no `CONFIG_DRM_FBDEV_OVERALLOC` line, i.e. the default (100) —
so `yres_virtual == yres` (**unverified on the board**; check `/sys/class/graphics/fb0/virtual_size`).

**2b. `FBIOPAN_DISPLAY` would work *if* there were a second frame — it is wired but useless here.**
`drm_fb_helper_pan_display()` (in `DRM_FB_HELPER_DEFAULT_OPS`) does `drm_master_internal_acquire()` and
then `pan_display_atomic()` (vc4 is atomic) → a full modeset commit with `y = var->yoffset`.
`drm_fb_helper_check_var()` rejects `yoffset > yres_virtual - yres`, so on a stock fb0
(`yres_virtual == 1080`) `FBIOPAN_DISPLAY` returns `-EINVAL`. Consequence: **an app cannot create the second
buffer.** Even when it exists (boot cmdline `drm_kms_helper.drm_fbdev_overalloc=200`, i.e. system config,
not allowed), pan forces a whole-frame copy per flip (the back buffer is one frame stale) = 3.92 MB
read+write per frame, and each pan is a synchronous modeset commit.

**2c. DRM master without root: possible, and already proven in this repo.**
`/dev/dri/card0` is `root:video 0660` and `pi` is in `video`; the **first opener with no current master
becomes master implicitly** (drm_auth.c docs: "the first client (for a given VT) is always master").
`DRM_IOCTL_SET_MASTER` is `drm_master_check_perm()`: free if `file_priv->was_master`, else needs
`CAP_SYS_ADMIN` (`-EACCES`), and `-EBUSY` if another master exists
(https://github.com/torvalds/linux/blob/master/drivers/gpu/drm/drm_auth.c).
So: nothing else master on card0 ⇒ open + `drmSetMaster` succeeds as `pi`. **`hvs_mirror` is the
proof-of-concept, shipped in the same deb and started by the launcher** (`czdj_launch.py:130-182`):
`open("/dev/dri/card0")` + `drmSetMaster` (`hvs_mirror.c:720-730`), two RGB565 dumb buffers mmap'd
(`617-657`), atomic plane request (`660-676`), per-frame
`drmModeAtomicCommit(NONBLOCK|PAGE_FLIP_EVENT)` and wait for the event (`807-841`), restore on exit
(`883`); `docs/hvs_test_plan.md` expects it to hold ~59–61 fps while ZeroJ runs. That is a working
double-buffered page-flip loop on this exact board, as user `pi`, with no root.

**2d. Master rules / lease.** Only one master; the fbcon is an *in-kernel* client that acquires master
only around its own commits (`drm_master_internal_acquire`), so it does not block our open, but once we are
master its `fb_set_par`/`pan` return `-EBUSY` and the text console simply stops repainting (fine, HDMI is
ours; the SPI panel is a different driver and unaffected). **Leases are not a way in**: `drmModeCreateLease`
can only be created *by* the current master; a render node (`/dev/dri/renderD128`) cannot modeset at all.
Risk: `kill -9` leaves our plane bound and fbcon frozen until the fbdev is re-set (hvs_mirror restores on
SIGINT/SIGTERM/exit precisely for this).

## 3. Costs and gains (why the tail does not move)

- Per-frame CPU today: draw 9.4 + prep 2.5 + show 2.1 ≈ 14 ms of a 16.7 ms slot. The p95 21–30 ms frames
  are *all phases 1.75x slower* = CPU/cache contention, not a presentation stall. A flip changes nothing
  about that arithmetic.
- Whole-frame flip (fbdev pan, or DRM buffers kept complete by full copies): +3.9 MB read +3.9 MB write
  per frame into a write-combined map ≈ 2–4 ms (estimated, **unverified**). Calibration: `hvs_mirror`
  sustains 60 fps *with* such a copy, but it has no 9.4 ms Python draw in the same budget.
- Twin-dirty flip (two dumb buffers, each updated with only the cells changed since it was last front):
  ≈ 2x today's dirty-span copy (order 0.5–1.5 ms, **unverified**) + one atomic commit/poll per frame
  (0.3–1 ms CPU, **unverified**). Net CPU: flat to −1 fps.
- Would a flip remove the need to sync the main loop to vsync? **No** — you still get one flip per vblank
  and still must pace to 60 Hz; what you can drop is the *tearing* reason for writing behind the beam, not
  the sync. What a flip *can* buy: a single vsync waiter (the flip owner) instead of two C threads plus the
  main loop all waking on the same `FBIO_WAITFORVSYNC`, and a precise `tv_usec` vblank timestamp for
  `VLock` — worth maybe 0.5–1.5 fps, mostly by removing a wake burst (unverified).

## 4. Ranked ideas (app-only, picture-identical)

**1. Take one vsync waiter instead of two, no flip at all** — the cheapest real win.
Gain: 0.5–1.5 fps (est., unverified), fewer of the 25–40 involuntary switches/s. Risk: low, no picture
change; fallback if the ioctl fails. Change: one thread owns the sync and the others sleep on a shared
sequence number.
```c
/* czhdmi.c: shared sync, replacing per-thread FBIO_WAITFORVSYNC */
static volatile uint64_t vs_seq; static volatile double vs_t;
static void vs_wait(uint64_t *seen) {        /* callers: scroll_run2 / merge_run2 */
    while (*seen == __atomic_load_n(&vs_seq, __ATOMIC_ACQUIRE)) {
        struct timespec ts = {0, 1000000}; nanosleep(&ts, NULL); }
    *seen = __atomic_load_n(&vs_seq, __ATOMIC_RELAXED);
}
/* one waiter (the merger) keeps the ioctl: ioctl(fd, FBIO_WAITFORVSYNC, &zero);
   vs_t = sc_now(); sc_vsync_at(vs_t); __atomic_add_fetch(&vs_seq, 1, __ATOMIC_RELEASE); */
```

**2. Full DRM double buffer + atomic flip, "twin-dirty" (the actual R2 answer).**
Two 1920x1080 RGB565 dumb buffers on master'd card0, primary plane flipped with
`DRM_MODE_ATOMIC_NONBLOCK|DRM_MODE_PAGE_FLIP_EVENT`; before each flip copy only the cells dirty since that
buffer was last front (keep two dirty masks), so no 3.9 MB copy.
Gain: tear-free without locking writers; vblank timestamp from the event. Net fps ≈ 0 (−1 worst case).
Risk: high — CMA headroom for a second 4.15 MB buffer, fbcon frozen while we are master, restore on
every exit path, and the **recorder breaks** (`czdj.py:9247` reads `/dev/fb0`, `fbenc.c:145` mmaps it): it
would record a stale frame because fb0 is no longer scanned out. Change (sketch, in `HdmiScreen`):
```python
# after today's open() fails to give 2 buffers via fbdev, use DRM instead:
self.drm = drm_open_master("/dev/dri/card0", 1920, 1080)   # create 2 dumb bufs, AddFB, save crtc+plane
...
def show(self, fr):
    self.out.render(fr, self.drm.back_addr, 1920, 0, 30, 1920, 1020)   # dirty spans -> back buffer
    self.drm.flip()          # atomic NONBLOCK|PAGE_FLIP_EVENT, wait event, poll ~20 ms
# CZDJ_VIDEOFB must then point at the current front buffer (hand the address to fbenc, e.g. via a tiny
# shim that mmaps the same dumb handle) -- otherwise recording shows a frozen frame.
```

**3. `FBIOPAN_DISPLAY` on the stock fbdev.** Dead end, keep only as a 6-line probe: if
`var.yres_virtual >= 2*var.yres` (someone booted with `drm_fbdev_overalloc=200`) use pan; else today's
path. Gain: none realistically (whole-frame copy + synchronous modeset per flip), Risk: low if guarded.
```python
# v = struct.unpack("40I", fcntl.ioctl(self.f, 0x4600, bytes(160)))  # fb_var_screeninfo: v[1]=yres, v[3]=yres_virtual
if v[3] >= 2 * v[1]:        # 2160: only with drm_kms_helper.drm_fbdev_overalloc=200 at boot
    ...                     # pan path still needs a full off-screen copy per frame: not worth it
```

**4. Write the app frame straight into the back buffer and skip `hd_present`.** Rejected: with 2 buffers
the back buffer holds a 2-frame-old image, so skipping the copy shows stale/partial cells (the 0.3.87
flicker bug). Only valid with a single buffer, i.e. no flip.

## 5. Board probes to confirm the "unverified" items (read-only)
`cat /sys/class/graphics/fb0/virtual_size` (=1920,1080 ⇒ no pan) ·
`cat /sys/module/drm_kms_helper/parameters/drm_fbdev_overalloc` (expect 100) ·
`ls -l /dev/dri/card0; id` (pi in video) · `fuser -v /dev/dri/card0` (no master) ·
`grep -i cma /proc/meminfo` (room for a second buffer) ·
`dmesg | grep -i 'fb0\|vc4'` (which fbdev client: `drm_fbdev_dma`).

## 6. Unverified
Board kernel version and which fbdev client vc4 uses; `yres_virtual` today; absence of another DRM master;
actual memcpy bandwidth into the WC map (all estimates above); whether `drmWaitVBlank` on card0 needs master
(it is only used as an idea); CMA free size; whether `drm_fb_helper_pan_display` is compiled into the
bookworm kernel's `DRM_FB_HELPER_DEFAULT_OPS` (it is in current upstream and rpi-6.1/6.6 trees, not
confirmed for the shipped binary).
