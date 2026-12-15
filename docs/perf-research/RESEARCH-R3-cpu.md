# R3 — making ZeroJ's Python main thread cheaper per frame (Cortex-A53, app-only)

Method: read `src/app/czdj.py` (0.8.65), ran the repo's own headless PC harness
(`python tools/perf/drawbench.py --stage`, then `tools/perf/drawprof.py` plus four throwaway scripts in
`stage/`: `steadyprof.py`, `pbprof.py`, `ovbytes.py`, `frameprof.py`). No source file changed, no commit.
All ms below are **on this x86 PC**; the board's per-phase split (draw 9.4 / prep 2.5 / show 2.1 ms) has the
same draw:prep ratio as the harness (3.8 vs 3.0), so shares transfer roughly, absolute values do not (×12–25).

## Findings

### 1. Interpreter

* **The board runs Python 3.13, not 3.11.** `README.md:47` requires "Debian 13, 64-bit"; `control:8` only
  asks `python3 (>= 3.11)`. Debian 13 (trixie) ships **python3 3.13.5-1**
  (<https://packages.debian.org/trixie/python3>). The launcher execs the system interpreter, no venv:
  `/usr/bin/python3 -B <path>` (`src/app/czdj_launch.py:396-398`, `src/files/cz-dj:19`). So: 3.13 with LTO+PGO,
  **no JIT** (PEP 744 is a build option, off in Debian), **not** free-threaded (`python3.13t` is a separate
  package), perf trampolines off at runtime (`-X perf` only; nothing to gain —
  <https://docs.python.org/3/howto/perf_profiling.html>).
* Threads that hold the GIL beside the UI thread: `hdmi` worker (`czdj.py:6272`), `panel-flush`
  (`6135`, **189 wakeups/s**, `fsync` per frame), `draw`/`wave` scrollers are C entry points but their
  Python wrapper threads exist (`6491-6525`), `jobs` loop (`5616`), `cz-dj-log` (`3852`), `ind` (`8682`),
  `BeatLeds` (`3045`). The audio engine is a C thread, unaffected by any of this.
* `sys.setswitchinterval(0.002)` (`czdj.py:18091`, overridable with `CZDJ_SWITCH`, `6181`). At 13 ms of
  Python per frame this allows ~6 forced GIL handoffs per frame; each one is a `futex`/context switch and an
  L2 flush of the UI thread's working set — the mechanism behind the measured 25–40 involuntary switches/s.
* GC is already handled: `GcCtl` (`416-447`) `gc.freeze()` + gen0=50000/gen2=1000 under `CZDJ_GC=freeze`.
  3.13's collector is incremental (<https://docs.python.org/3/whatsnew/3.13.html>), so max pause is already
  lower than on 3.11 — little left here.
* `PYTHONMALLOC=malloc` would be **slower** (pymalloc beats glibc malloc for the small-object churn here);
  `-O/-OO`, `-X frozen_modules`, `PYTHONHASHSEED` are startup-only. `ui_boost()` (`17748`) already asks
  rtkit for nice −10; with `RLIMIT_NICE` 0 that silently fails, so nothing to win by asking again.

### 2. Bytes touched per frame

| what | bytes/frame | where |
|---|---|---|
| `bg_wide.copy()` (320×170×3) | 163 KB r + 163 KB w | `draw_twin`, `czdj.py:16739` |
| `FastDraw.frame()`: `np.empty_like` + `cmix_box` (strips over base) | 163 KB alloc + 163 KB w | `czdj.py:1226-1228` |
| panel write `hd_565(fr)` full frame, every frame (`PDIFF` default 0) | 163 KB r + 109 KB w | `6084-6113` |
| panel `fsync` (flush thread) | — | `6144-6153` |
| HDMI worker `hd_frame` base/prev diff + dirty-cell scale to 1.84 MB shadow, `hd_present` shadow→fb | ∝ dirty cells, worst case ≈7 MB | `czdj.py:6308-6388`, `czhdmi.c:302-335,672` |
| HDMI scanout (VC4 reading fb) | 1.84 MB, ~110 MB/s | hardware |

* Python itself touches ≈0.5 MB/frame (≈30 MB/s). The 53 full-res overlays built per frame are 1.43 MB of
  RGBA, but `over_rows()` skips every cell whose dirty bit is clear (`czhdmi.c:142-160`), so that payload is
  read sparsely, not copied.
* **Bandwidth cannot explain a uniform 1.75× slowdown.** A Pi Zero 2 W measures ~1.05–1.30 GB/s memcpy and
  ~1.5 GB/s memset (<https://github.com/ThomasKaiser/Knowledge/blob/master/articles/Quick_Review_of_RPi_Zero_2_W.md>);
  the worker's worst case (~7 MB/frame ≈ 420 MB/s) is ~1/3 of that and is much smaller in practice because
  both blit and overlay honour the dirty cells. Two better explanations for "every phase 1.75× slower":
  1. **DVFS.** 1.75 ≈ 1000/575 MHz. `arm_freq_min` on this class of board is 600 MHz; a slow window where the
     governor sits at 600–700 MHz makes *all* phases slower by the same factor — exactly the observed shape.
     Test app-side (read-only, no config change): log
     `/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq` in `Perf2`'s once-per-window `/proc` block
     (`czdj.py:293-330`) next to the p95. **Unverified** — cannot read the board from here.
  2. **L2 (512 KB, shared) thrash + C-thread bursts.** The 1.84 MB shadow + fb streaming evicts the sprites and
     `prev` frame the Python code just touched, so the next frame's slice writes re-fault from DRAM.

### 3. Where the per-frame Python actually goes (steady play, both decks playing)

draw 0.449 ms + prep 0.150 ms, **1228 Python calls/frame**, 6.1 `_bake()` passes/frame, 53 overlays +
14 panel strips + 21 sprites.

| item | ms/frame | share of draw | note |
|---|---:|---:|---|
| `twin_text` (`16458`) | 0.177 | 39 % | inside it: `pbutton` LOOP+SYNC ×2 0.057, `dm_strip` clocks 0.051, `wide_header` 0.030, `dm_pix` 0.025, `dr.text` WIFI/LAN 0.043 |
| `twin_controls` (`16337`) | 0.091 | 20 % | jog 0.053 (ctypes + Python), `cap()` pastes, 2 meters |
| `scroll_lanes`+`scroll_jogs`+`scroll_clocks` | 0.204 | (prep) | ctypes marshalling of 5 calls, 11 args each |
| `_bake` (`1093`) | 0.033 | 7 % | 6.1 calls: 4.0 from `pbutton:15703` (LOOP, SYNC), 2.0 from `sect_hit:4444` (the two header rows) |
| `dr.text` | 0.043 | 10 % | 2.2 calls — the LAN/WIFI tag, redrawn every frame though it almost never changes |
| `FastDraw.frame()` | 0.033 | 7 % | 163 KB `empty_like` + `cmix_box` |

## Ranked ideas

**1. Raise the GIL switch interval — 0.002 → 0.02 s.** Expected **0.2–0.5 ms/frame** plus fewer p95 spikes
(≈6 → <1 forced handoff per frame); risk **low**: the only consumers are the HDMI worker (its job is already
one frame behind, `6291-6301`), the coalescing panel flush (`6129-6138`) and the idle job/log threads; the
audio engine is C. `CZDJ_SWITCH` already exists for the A/B.
```python
# czdj.py:18091
sys.setswitchinterval(0.02)        # was 0.002: one handoff per frame, not six
```

**2. Memoise the LOOP/SYNC button row per deck (kills 4 pastes + 4 bakes/frame).** Expected **0.15–0.5 ms**
(draw −8 %). Risk **low**: the pad row above already does exactly this (`czdj.py:16584-16624`).
```python
# twin_text (wide branch), instead of the two bare pbutton() calls at 16515-16542 / 16625-16628:
key = ("btnrow", di, lt, bool(d.loop), sy, CYBER, LIGHT, DECK_COL[di])
box = (101 + di * 216 - 48, 88, 101 + di * 216, 101)
if not sect_hit(dr, key, box):
    st = sect_begin(dr)
    ... existing LOOP + SYNC drawing ...
    sect_end(dr, st, key, box)
```

**3. Stop rebuilding the LAN/WIFI tag and the clock strips every frame.** Expected **0.2–0.5 ms**.
`draw_ind_net` (`16732`) redraws a 2-glyph text every frame; `panel_clock` (`16427`) already splits the last
two cells of the remaining time and the elapsed time, but the pitch / BPM / head fields are rebuilt whenever
their string changes. Wrap the tag in `sect_hit` (same 6 lines as idea 2) and pass `split=True` for the
remaining-time field too, so a frame rebuilds 2-cell strips only.
```python
# twin_text, deck B tag
tag = ("ind", di, label, on, F7B)
tb = (int(fx - 20), 71, int(fx + 20), 82)
if not sect_hit(dr, tag, tb):
    st = sect_begin(dr); self.draw_ind_net(dr, ...); sect_end(dr, st, tag, tb)

# panel_clock call at 16573: split the head as the elapsed one already is
self.panel_clock(dr, rx, 66, rhead, rc, split=True)
```

**4. Reuse the finished-frame buffer instead of `np.empty_like` per frame.** Expected **0.1–0.3 ms** (less
allocator traffic, fewer minor faults — the column `Perf2` already reads). Risk **low–medium**: `fr` is used
only by `HdmiScreen.show` (`6757-6780`) and the panel path, and the HDMI worker keeps `basearr`, not `fr`
(`6325-6330`), so one buffer can be reused once `show()` returned. Prove with the existing A/B harness
(`TwAB`, `czdj.py:166-221`, `CZDJ_TWAB=1`).
```python
# FastDraw.frame(), HIRES rows path (1226)
buf = _FR_BUF.get((W, H))
if buf is None:
    buf = _FR_BUF[(W, H)] = np.empty((H, W, 3), np.uint8)
fr = buf                       # cmix_box writes every pixel, so no stale data
```

**5. Take the panel conversion off the UI thread (or make it dirty-cell only).** `show` is 2.1 ms on the
board and `hd_565` is a full-frame convert (163 KB read + 109 KB write) every frame, although the HDMI worker
already knows which 8×8 cells changed. Expected **0.3–1.0 ms** of main-thread CPU; risk **medium** (buffer
lifetime, ordering with the worker's `hd_present`). Before touching it, split `show` with `fd.mark()` around
`out.render()` and around `panel.show()` — the `sync()` at `6322` may be what the 2.1 ms really is
(**unverified**).
```python
if isinstance(panel, FbScreen):
    panel.still = self.mode != "mix"
self.screen.out.render(...)                 # mark A
self.screen.panel.submit(self.screen.out.cells, ...)   # C: convert only dirty cells
```

**6. Pin the Python helper threads off the UI core.** `panel-flush` is created from the (possibly pinned) UI
thread (`6135`), so it inherits core 0 and wakes there 189 times/s. Expected **small but targeted**: fewer of
the 25–40 involuntary switches/s. Risk **low**; only acts when `CZDJ_PIN=1` (default 0, `6186`).
```python
def _flush_run(self):
    pin_thread(2)                  # never core 0: the UI's frame grid lives there
```

**7. Revive the dirty-box mix drawer.** `draw_mix_dirty` (`16127-16316`) still exists and is dead code since
0.8.2 — it redraws only boxes whose key changed. Expected **2–4 ms** (the biggest single win available), risk
**high**: 8 months of drift, and a box-order bake problem that the memo machinery now solves differently.
Only with the `CZDJ_TWAB=1` pixel A/B green over the full phase cycle (`drawbench._phases`, `drawbench.py:123`).

**Not worth it:** `perf` trampolines, `-OO`, `PYTHONMALLOC`, and asking for real-time/nice again (the app
already tries; `RLIMIT_RTPRIO`/`RLIMIT_NICE` are 0 and the store rule forbids changing them). GC needs no
more work — `GcCtl` plus 3.13's incremental collector keep it out of the frame.
