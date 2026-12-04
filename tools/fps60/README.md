# fps60 verification harness

Repeatable PC measurements for the ZeroJ 60 fps work, plus a device checklist for
later. Nothing here changes app behaviour.

## Requirements

- Python 3 with `numpy` and `Pillow`.
- The Windows DLLs built from **this** checkout (a stale `src/app/bin` fails the
  `DjMix` size assert). See the repository README / `build_deb.py`; on Windows:

  ```sh
  ZIG=.../zig.exe
  "$ZIG" cc -target x86_64-windows-gnu -O2 -ffast-math -shared -std=gnu99 \
      -o src/app/bin/djeng.dll src/native/djeng.c
  "$ZIG" cc -target x86_64-windows-gnu -O2 -shared -std=gnu99 \
      -o src/app/bin/czmix.dll src/native/czmix.c
  "$ZIG" cc -target x86_64-windows-gnu -O2 -ffast-math -shared -std=gnu99 \
      -o src/app/bin/czhdmi.dll src/native/czhdmi.c
  ```

- Test music: a folder with two tracks. `--music DIR` or `ZJ_MUSIC`.
- Optional warm analysis cache: `--cache DIR` or `ZJ_CACHE_SRC`. It is **copied**
  per run; the source cache is never written.

## One run

```sh
sh tools/fps60/run_pc.sh OUT --panel  --view 1 --keys mix
sh tools/fps60/run_pc.sh OUT --native --view 1 --inline 1 --keys busy
```

| option | meaning |
|---|---|
| `--panel` / `--native` | `CZDJ_HIRES=0` / `1` |
| `--view 0` / `1` | Classic mix / Twin CDJ |
| `--inline 0` / `1` | async HDMI compose / synchronous compose (`CZDJ_HDINLINE`) |
| `--keys mix\|busy\|FILE` | `keys/mix.keys`, `keys/busy.keys`, or a script path |
| `--fps N` | frame-rate cap (`CZDJ_FPS`, default 60) |
| `--music DIR`, `--cache DIR` | input media / warm cache source |
| `--no-shots` | do not require shots |
| `--strict` | also fail on frame > 16.7 ms, show > 5 ms, fps < 58 |
| `--force` | reuse an existing OUT |

Each OUT is new (the script refuses a non-empty OUT) and contains:

```
cfg.json        generated for this run (view/look/music)
meta.txt        version, git hash, env, app return code
run.out         app stdout/stderr (CZDJ_STATS lines)
stats.json      parsed metrics
shots/          scripted PNGs
crash.log       copied from the run cache, if any
dropouts.log    copied from the run cache, if any
```

The per-run cache copy is deleted after parsing (`ZJ_KEEP_CACHE=1` keeps it), so a
matrix does not leave 12 MB per run behind and never touches the source cache.

## Matrix

```sh
sh tools/fps60/run_matrix.sh \
  --out tools/fps60/baseline/head-$(git rev-parse --short HEAD) \
  --music /path/to/music --cache /path/to/cache
```

The matrix is panel `v0/v1` plus NATIVE inline `v0/v1` plus NATIVE async `v0/v1`,
each with `mix` and `busy`: 12 runs. Output:

```
<out>/<run>/{run.out,stats.json,shots/}
<out>/summary.csv
<out>/summary.md
<out>/matrix.txt      the exact commands
```

## Smoke test

```sh
sh tools/fps60/smoke.sh --music /path/to/music --cache /path/to/cache
```

Runs a short panel Twin and a short NATIVE Twin, fails on a crash, missing stats,
missing shot, or wrong shot size (640×340 panel, 1920×1020 NATIVE). It prints the
unique log directory.

## Pixel compare

```sh
python tools/fps60/diff.py a.png b.png
python tools/fps60/diff.py a.png b.png --tolerance 2 --max-pixels 100
```

Exit 0 = within the limit, 1 = different, 2 = size/open mismatch.

## Reading the numbers

`parse_stats.py` reads the line printed by `czdj.py` on quit:

```
frame F ms (show S) ... fps busy P (n) idle I (n) late K cpu C%
scroll N frames, X ms each
jog N frames, X ms each
panel jog/title N frames, X ms each
```

- `frame` is main-loop work for the frame (draw + dispatch), `show` is the
  screen/show part, `fps busy` counts only frames while something moves.
- `fps late` counts 60 Hz slots dropped by the pacing loop; it is not the same
  as audio `late`.
- `scroll` / `jog` / `panel` are the C worker threads. They are only present
  when the matching device screen and thread are active.

### PC limitations

- With `CZDJ_SHOT` set (this harness) the app uses `ShotScreen`: it never opens
  `/dev/fb0`, never starts the panel motion thread, and (NATIVE) never creates
  `HdmiScreen`/`Scroller`. So **scroll/jog/panel worker lines are device-only**;
  the PC matrix measures draw, FastDraw overlays, `NativeOut` compose and the
  loop, not the C threads.
- The audio engine uses the null sink (`sys.platform == win32`), so `audio busy`
  and audio `late` are not device numbers. Use them only to see changes.
- Absolute PC times are for relative comparison; the device is 10-20× slower in
  Python draw. The device numbers are in `REPORT60.md`.

## Device checklist (later, no network, no sudo)

Copy `tools/fps60` to the device and run one of:

```sh
sh tools/fps60/run_device.sh panel  OUT --music ~/djmusic --seconds 30
sh tools/fps60/run_device.sh native OUT --music ~/djmusic --seconds 30
sh tools/fps60/run_device.sh panel  OUT --load restore --seconds 30
```

- `panel` uses the real `FbScreen` and panel motion thread; `native` uses
  `HdmiScreen` + `NativeOut` + the waveform/jog threads + the live panel.
- It sets `CZDJ_WAV=OUT/silent.wav` (no speaker/PipeWire routing), `CZDJ_STATS=1`,
  `CZDJ_SHOTDIR=OUT/shots`, and **unsets** `CZDJ_SHOT`/`CZDJ_HDINLINE`, so the
  real screen classes run.
- `--load library` (default) uses `keys/device.keys`: loads two tracks, plays,
  jogs, crossfades, takes three shots and quits at 30 s.
- `--load restore` writes the first two audio files into `OUT/cfg.json` as
  `last_tracks` and runs without a script (`CZDJ_SCRIPT` disables the normal
  restore path at `czdj.py:6896`); the watchdog sends `SIGTERM` at 30 s, which
  still flushes stats and settings.
- The analysis cache defaults to `~/.cache/czdj` so a 30 s run does not analyse
  the tracks first. Pass `--cache DIR` to use another one.
- It never runs `sudo`, never configures networking, and never starts the
  launcher/mirror service.
