# HVS helper — short device test plan

Board only; no other mirror/probe should be running. Keep the usual restore steps from
`zj60/DEVICE_PLAN.md`: back up `~/.config/cardputerzero/czdj.json`, stop APPLaunch while testing,
restore the cfg, `kill -CONT` APPLaunch and restart the manual `fb_mirror` at the end.

## Build (on the device)

```sh
cd /home/pi/zjstage
gcc -O2 -std=gnu99 -Wall -Wextra -o hvs_mirror src/native/hvs_mirror.c -ldl
./hvs_mirror --help
fuser /dev/dri/card0 || echo "no other DRM master"
```

## dlopen instead of linking -ldrm (why the cross build works)

The shipped binary is cross-built by `build_deb.py` (`zig cc -target aarch64-linux-gnu.2.36`),
and the Windows build machine has no aarch64 libdrm, so `hvs_mirror.c` must not include
`<xf86drm.h>`/`<xf86drmMode.h>` or link `-ldrm`. Instead it declares the small set of libdrm
structs/constants it needs locally (copied from libdrm's MIT headers, layouts kept ABI-identical
to the device's older libdrm: `drmModePlane` has no `src_*`, no `DRM_MODE_CONNECTOR_HDMIC/HDMID`,
only `version`/`vblank_handler`/`page_flip_handler` of `drmEventContext` are used) and loads the
library at startup:

* `dlopen("libdrm.so.2")`, falling back to `dlopen("libdrm.so")`;
* `dlsym()` for every libdrm symbol the file uses (one table, `DRM_FUNCS`);
* if the library or any symbol is missing: `hvs_mirror: ...` on stderr and exit 1, with no DRM
  state touched — the launcher treats exit 1 as "use fb_mirror".

Behaviour, exit codes and restore paths are unchanged; `gcc -ldl` on the device builds the same
source (glibc >= 2.34 does not even need `-ldl`, it is kept for older sysroots).

## A. MIRROR (panel fb 320x170 -> 1920x1020, 6x)

```sh
CZDJ_HIRES=0 CZDJ_STATS=1 python3 -B czdj.py >/tmp/zj60-hvs-app.log 2>&1 &
APP=$!
sleep 4
./hvs_mirror --mirror >/tmp/hvs-mirror.log 2>&1 &
HVS=$!
sleep 12
cat /tmp/hvs-mirror.log                 # ~59-61 fps, twice per 2 s, startup line
kill -TERM $HVS; wait $HVS; echo "rc=$?"  # 0
kill $APP; wait $APP
```

Expect: app stats `fps busy 60/58`, no audio `late/xrun`, helper `~60.0 fps`, SPI interrupts low.
The HDMI picture must be the panel image, sharp, centered (30 px black at top and bottom).

## B. Restore check (do for both SIGTERM and SIGINT)

```sh
modetest -M vc4 -p > /tmp/planes-before.txt
# ... start helper as above, confirm picture ...
kill -INT $HVS; wait $HVS; echo "rc=$?"   # 0, log ends "stopped, console restored"
modetest -M vc4 -p > /tmp/planes-after.txt
diff /tmp/planes-before.txt /tmp/planes-after.txt   # no FB_ID left bound to the HVS plane
```

Visual check: the console/fb0 image returns after the helper exits, with no frozen frame from the
mirror. Repeat with `kill -TERM`. `kill -9` is a known no-restore case: recover by reloading the
console/fb (documented risk, not a test requirement).

## C. NATIVE 960 (app draws 960x510 at 480,285 -> 1920x1020, 2x)

```sh
CZDJ_HIRES=1 CZDJ_SCALE=3 CZDJ_STATS=1 python3 -B czdj.py >/tmp/zj60-nh3.log 2>&1 &
APP=$!
sleep 4
./hvs_mirror --native3 3 >/tmp/hvs-n3.log 2>&1 &   # also --native3 2 / --native3 4 with matching CZDJ_SCALE
HVS=$!
sleep 12
cat /tmp/hvs-n3.log
grep -E '^frame |^scroll |^jog ' /tmp/zj60-nh3.log | tail -5
kill -TERM $HVS; wait $HVS; kill $APP; wait $APP
```

Expect: helper `~59-61 fps`; app `fps busy ~60/58`, lower CPU than NATIVE 1080/SCALE 6; text 3x
nearest-neighbour, no black bars inside the 1920x1020 picture.

## D. Failure / fallback (no fbdev writes, non-zero exit)

```sh
CZDJ_MIRROR_SRC=/dev/fb9 ./hvs_mirror --mirror; echo "rc=$?"   # 1, clear error, no plane touched
# as root, briefly: chmod 000 /dev/dri/card0
./hvs_mirror --mirror; echo "rc=$?"                              # 1, "cannot open /dev/dri/card0"
# chmod 644 /dev/dri/card0
```

Then confirm the CPU mirror still starts and restores the picture:
`./fb_mirror & sleep 5; kill -TERM $!`.

## E. Tearing

Read the startup line: `atomic page flips` vs `legacy SetPlane (may tear)`. With a moving text
row or the crossfader, check for a horizontal seam. If legacy tears and atomic is rejected, capture
the `atomic ... rejected` message from the log; that decides whether to require ALLOW_MODESET or a
different plane/format on the board.
