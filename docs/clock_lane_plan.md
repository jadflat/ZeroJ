# HDMI 60 fps CDJ Clock Lane Plan (`fps/clock`)

## 1. Candidate Designs & Recommendation

### Candidate A — Dedicated C Clock Lane (`hd_clock_set` / `hd_clock_draw`) in `czhdmi.c`
- **Mechanism**: Add `clock_t clocks[2]` to `src/native/czhdmi.c`, driven by the existing `Scroller` thread (`hd_scroll_run` / `hd_scroll_run2` at ~928–1002). Once per Python UI frame (~23 fps), `scroll_lanes()` pushes each deck's clock state (`pos, speed, t0, la, lb, dur, tempo, eff_bpm`), its pre-scaled RGB565 LCD background (`bg565`), and a 4-colour × 16-glyph RGB565 tile table (`tiles`). At 60 fps, C advances playback position with `sc_pos(&c->clk, now)`, formats all four LCD readouts (`pt`, `rt`, `bpm_s`, `el`), stamps the glyph tiles over `bg565`, and copies the 2-row LCD box into `fb`.
- **Pros**: Single `own[]` rect per deck (`own[8..9]`); clean handling of variable string widths (`-10:00:00` vs `-9:59:74`, `px0` decimal alignment) because the box restores from `bg565`; reuses `lane_t`/`sc_pos()` so waveforms, jogs, and clocks never drift; zero PIL/Lanczos re-implementation in C because Python pre-packs `_dm_tile` glyphs once per look.
- **Cons**: Adds two exported C symbols (`hd_clock_set`, `hd_clock_draw`), bumps `hd_version()` from `11` to `12`, and grows `own[8][4]` to `own[10][4]`.

### Candidate B — Extend `hd_text_set` / `tx_draw` (`src/native/czhdmi.c:654–708`)
- **Mechanism**: Overload `text_t` (`texts[]`) with a clock mode that advances `pos + speed * (now - t0)` and re-renders a 7-seg strip inside `tx_draw()`.
- **Pros**: No new exported symbol names in `libczhdmi.so`.
- **Cons**: `text_t` is a 1-row fixed-width marquee (`x, y, w, h, len, t0, hold, rate, src`). Each deck's CDJ LCD has **two rows** (`y=66`, `y=75`) and **four fields** whose `x` origins shift with digit count (`px0`, right-aligned `rt` and `el`), exposing the low-res ghost-dot grid (`make_bg_twin`, `czdj.py:12234–12237`) between fields. Modeling this in `text_t` either fragments `present_row` across 4–8 `own[]` boxes or turns `text_t` into an untyped union containing a full 2-row compositor anyway.

**Recommendation**: **Candidate A**. It follows the exact pattern of `hd_scroll_set` and `hd_jog_set`, keeps `present_row` fast with one rect per deck, and updates pitch, remaining, BPM, and elapsed atomically.

---

## 2. Exact C API & Threading (`src/native/czhdmi.c`)

- **Version**: Bump `hd_version(void)` (`czhdmi.c:28`) from `11` to `12`.
- **Ownership table (`czhdmi.c:567–615`)**:
  - Change `static volatile int own[8][4];` to `#define OWN_N 10` and `static volatile int own[OWN_N][4];` (`0..1`: wave lanes, `2..5`: marquee titles, `6..7`: jogs, `8..9`: deck A/B LCDs).
  - Replace hardcoded `8` in `present_row` (`:576`) and `hd_present` (`:607`) with `OWN_N`.
  - In `[66*s, 84*s)`, `own[0..7]` are inactive (`WHY`/`WWY`/`WOY` are `< 64*s`, `jogs` are `>= 92*s`), and `own[8].x0 < own[9].x0`, preserving `present_row`'s left-to-right invariant.
- **Struct & state**:
  ```c
  #define CLK_W 100   /* low-res cols [tdx(di,0), tdx(di,100)): covers px0=x-3 through x+96 */
  #define CLK_H 18    /* low-res rows [66, 84): row 66..74 (pitch, rem) + row 75..83 (bpm, el) */
  typedef struct {
      int on, force, s, x0, y0;        /* x0, y0 in low-res px: (0, 66) and (216, 66) */
      lane_t clk;                      /* pos, speed, t0, la, lb advanced by sc_pos() */
      double dur, tempo, bpm;          /* track length (s), d.tempo (%), d.eff_bpm() */
      const uint16_t *bg;              /* (CLK_H * s) x (CLK_W * s) pre-scaled RGB565 LCD background */
      const uint16_t *tiles;           /* 4 * 16 * (9 * s) * (6 * s) RGB565 glyphs */
      long long key[5];                /* drawn state: {el_f, left_f, red, tempo_q, bpm_q} */
  } clock_t;
  static clock_t clocks[2];
  ```
- **Functions**:
  - `EXPORT void hd_clock_set(int k, int s, const int32_t *v, const double *d, const uint16_t *bg, const uint16_t *tiles)`
    - `k`: deck `0` or `1`. Guards with `LOCK()` / `UNLOCK()` (`sc_lock`, shared with `hd_scroll_set` and `hd_text_set` at `:640–650`).
    - `v == NULL`: disables lane (`c->on = 0; own[8 + k][0..3] = 0;`).
    - `v` (`int32_t[3]`): `{x0, y0, fresh}` where `x0 = tdx(k, 0)` (`0` or `216`), `y0 = 66`, `fresh = 1` on track load/look change. Sets `own[8 + k] = {x0 * s, y0 * s, (x0 + CLK_W) * s, (y0 + CLK_H) * s}`. If `!c->on || fresh || c->bg != bg || c->tiles != tiles || c->s != s`, sets `c->force = 1; c->clk.snap = 1;`.
    - `d` (`double[8]`): `{pos, speed, t0, la, lb, dur, tempo, eff_bpm}`.
  - `EXPORT int hd_clock_draw(double now, int s, uint16_t *fb, int stride, int ox, int oy, int cw, int chh)`
    - For `k = 0, 1` under `LOCK()`: if `c->on`, advances `p = sc_pos(&c->clk, now)`, clamps `p` to `[0.0, c->dur]`, computes `left = c->dur - p`, `el_f = (long long)(p * 75.0)`, `left_f = (long long)((left > 0 ? left : 0) * 75.0)`, `red = left < 30.0`, `tempo_q = llround(c->tempo * 100.0)`, `bpm_q = llround(c->bpm * 100.0)`.
    - If `!c->force && !memcmp(key, c->key, sizeof key)`, skips blitting (returns `0` for that deck).
    - Otherwise copies `c->bg` into static `uint16_t buf[CLK_W * 8 * CLK_H * 8]`, stamps the 4 strings from `c->tiles`, copies `(CLK_H * s)` rows of `(CLK_W * s)` pixels to `fb` at `(ox + x0 * s, oy + y0 * s)`, updates `c->key`, clears `c->force`, and increments draw count.
  - Called inside `hd_scroll_run` (`:935`) and `hd_scroll_run2` (`:974`) right after `tx_draw(...)`.

---

## 3. Exact Python Changes (`src/app/czdj.py`)

- **Env flag & `Scroller.__init__` (`czdj.py:4885–4949`)**:
  - Gate on `self.clocks = out is not None and getattr(L, "hd_clock_set", None) is not None and os.environ.get("CZDJ_CLOCK60", "1") != "0"`.
  - Bind `L.hd_clock_set.argtypes = [i, i, vp, vp, vp, vp]` (`restype = None`) and `L.hd_clock_draw.argtypes = [C.c_double, i, vp, i, i, i, i, i]` (`restype = i`).
  - Add `self.ckeep = [None, None]`; in `Scroller.stop()` (`:5038`), call `self.clock(0); self.clock(1)`.
- **`Scroller.clock(self, k, v=None, d=None, bg=None, tiles=None, refs=None)` (`czdj.py:~4985`)**:
  - When `v is None`: if `self.ckeep[k] is not None`, call `self.L.hd_clock_set(k, SCALE, None, None, None, None)`, append `self.ckeep[k][0]` (`(x0, 66, x0 + 100, 84)`) to `self.out.redraw`, set `self.ckeep[k] = None`.
  - When `v is not None`: if `self.ckeep[k] is None`, call `self.out.sync()` so an in-flight `NativeOut` compose cannot land on top; then call `self.L.hd_clock_set(k, SCALE, ints, dbl, _ptr(bg), _ptr(tiles))` and save `((v[0], v[1], v[0] + 100, v[1] + 18), refs)` in `self.ckeep[k]`.
- **Pre-packed tile & bg cache (`App.clock_assets(self, di)`)**:
  - Keyed by `(id(self.bg_wide), SCALE, DECK_COL[di], SEG_DM)`.
  - `bg565`: nearest-upscales `self.bg_wide[66:84, tdx(di, 0):tdx(di, 100)]` by `SCALE` and packs to contiguous `uint16` RGB565 (`(18 * SCALE, 100 * SCALE)`).
  - `tiles`: for the 4 colours `(SEG_ON, SEG_RED, (70, 80, 100), DECK_COL[di])` and 16 chars `"0123456789+-.:% "`, packs `_dm_tile(c, col)` (`9*SCALE x 6*SCALE`) to RGB565 `uint16` (same formula as `title_strip`, `:4876`).
- **Pushing parameters (`App.scroll_lanes`, `czdj.py:14502–14529`)**:
  - Call `self.scroll_clocks(sc, show)` beside `self.scroll_titles(sc, show)`.
  - For each deck `d`: if `not (show and sc.clocks and d.loaded)`, call `sc.clock(d.idx)`; else push `v = (tdx(d.idx, 0), 66, int(fresh))`, `d = (d.heard() / SR, d.rate_now if (d.playing or d.preview) else 0.0, t0, lp[0] / SR if lp else 0.0, lp[1] / SR if lp else 0.0, d.n / SR, d.tempo, d.eff_bpm())`.
- **Suppressing HDMI overlays while keeping the 320x170 panel untouched (`FastDraw` & `twin_text`, `czdj.py:736–750, 13709–13724`)**:
  - Add `self.panel_only = []` to `FastDraw.__init__` (`:458`). In `FastDraw.frame()` (`:736`), capture `self.basearr = np.asarray(self.img)` **before** pasting `self.panel_only` into `self.img` for `self.fr`.
  - When `self.clock_free()` is true (`HIRES and sc is not None and sc.clocks and self.mode == "mix" and not self.jog_covered()`), `twin_text` (`:13709–13724`) queues the 4 low-res `dm_strip(text, len(text), col)[0]` images to `dr.panel_only` instead of `dr.ov`. Result: `basearr` and `dr.ov` have zero LCD changes on HDMI (saving `NativeOut` diff/overlay work every frame), while `fr` still carries the low-res digits to `self.panel.show(fr)`.

---

## 4. Time, Pitch & BPM Formatting Rules (Must Match Python Byte-for-Byte)

| Field | Row `y` (lo) | Low-res `x` (`x = tdx(di, 3)`) | Format Rule | Colour (RGB) |
|---|---:|---|---|---|
| Pitch `pt` | `66` | `px0 = x + 3 + (len(bpm_int) - len(pt_int)) * 6` | `abs(tempo) > 0.005 ? "%+.2f" : " 0.00"`; append `"%"` iff `abs(tempo) < 9.995` | `SEG_ON` `(92, 178, 255)` |
| Remaining `rt` | `66` | `x + 96 - len(rt) * 6` (right edge `x + 95`) | `f = max(0, int(left * 75))`; `"-%lld:%02d:%02d"` (`f/4500`, `f/75%60`, `f%75`) | `SEG_RED` `(255, 72, 60)` if `left < 30.0` else `SEG_ON` |
| Effective BPM `bpm_s` | `75` | `x + 3` | `"%.2f"` of `d.eff_bpm()` (`d.bpm * d.rate_now`) | `DECK_COL[di]` |
| Elapsed `el` | `75` | `x + 96 - len(el) * 6` (right edge `x + 95`) | `f = max(0, int(heard_s * 75))`; `"%lld:%02d:%02d"` | `(70, 80, 100)` |

- **Glyph stamping rule**: Character `i` of a string of length `L` at `(xs, ys)` stamps `w_i = (i + 1 < L ? 6 * s : 5 * s)` columns from its `(9*s) x (6*s)` tile at `X = (xs - x0 + i * 6) * s`, **except** in `rt` (`clock_text`, `czdj.py:977–981`) where character `L - 3` (the second `:` at the end of `head = rt[:-2]`) also stamps `5 * s` columns so column `(xs + (L - 2) * 6 - 1) * s` preserves `bg565`.

---

## 5. Three-Way Task Split

| Task | Worktree / Scope | Files Touched | Interface & Acceptance Criteria |
|---|---|---|---|
| **(i) C Clock Lane & Build** | `src/native/czhdmi.c`, `build_deb.py` | `src/native/czhdmi.c` (`hd_version`, `own[10][4]`, `clock_t`, `hd_clock_set`, `hd_clock_draw`, `hd_scroll_run`, `hd_scroll_run2`) | **Interface**: Exports `hd_version() == 12`, `hd_clock_set`, `hd_clock_draw`. Builds cleanly with `build_deb.py --zig` (`-O2 -ffast-math -mcpu=cortex_a53`) and host gcc/clang for `.dll`/`.so`. **Criteria**: 0 warnings; `hd_present` skips `own[8..9]`; `hd_clock_draw` returns `0` when key unchanged and `1..2` when drawn. |
| **(ii) Python Plumbing & Suppression** | `src/app/czdj.py` | `src/app/czdj.py` (`FastDraw.panel_only`, `Scroller`, `App.clock_free`, `App.clock_assets`, `App.scroll_clocks`, `App.twin_text`) | **Interface**: Calls `hd_clock_set` from `scroll_lanes()`; respects `CZDJ_CLOCK60=0`. **Criteria**: On HDMI (`HIRES=1`), `dr.ov` contains no LCD overlays when `clock_free()` is true; panel frame `fr` (`_panel.png`) is bit-identical to `CZDJ_CLOCK60=0`; dialogs/menus cleanly reclaim the LCD via `out.redraw`. |
| **(iii) PC & Device Validation** | `tools/fps60/` | `tools/fps60/test_clock_lane.py`, `tools/fps60/bench_clock_device.sh` | **Interface**: Calls `hd_clock_set` / `hd_clock_draw` against `ShotScreen` / `NativeOut`. **Criteria**: (1) PC harness verifies **0 pixel diff** between C lane and Python `NativeOut` across edge cases (`0.00%`, `+0.02%`, `-12.34%`, `left=30.01s`/`29.99s`, `10:00:00`, `<100` BPM); (2) Device script samples `fbarr` at 120 Hz for 5 s while playing and asserts `>= 50` distinct LCD frame updates/s and `0` audio xruns. |

---

## 6. Risks & Fallback (`CZDJ_CLOCK60=0`)

1. **Lock contention on `sc_lock` (`czhdmi.c:646`)**: `hd_clock_draw` shares `sc_lock` with `hd_scroll_draw` and `tx_draw`. Two decks' LCD blits copy `2 x 129.6 KB` (`~0.15 ms` on Cortex-A53), keeping total `"wave"` thread work well within the 16.67 ms vblank budget.
2. **Float formatting drift (`snprintf` vs Python `format`)**: Mitigated by rounding `tempo` and `bpm` to integer centi-units (`llround(val * 100.0)`) and formatting with integer division/modulo (`%d.%02d`), tested across all `PITCH_STEPS` and BPMs in Task (iii).
3. **Minimum acceptable result & clean fallback**: If the combined wave + title + clock thread drops below 50 fps on the board, skip re-stamping `pt`/`bpm_s`/`head` when only `ff` (`f % 75`) changed (reducing per-tick copy from `129.6 KB` to `14.2 KB` per deck). Setting `CZDJ_CLOCK60=0` disables `Scroller.clocks`, leaving `own[8..9]` zeroed and restoring the 23 fps Python `seg_text`/`clock_text` overlay path with zero code changes.

---

## Validation

Two tools under `tools/fps60/`, written for Task (iii). Neither touches `src/`.

### PC — `tools/fps60/test_clock_lane.py`

```sh
python tools/fps60/test_clock_lane.py                     # the plan's contract (pure-Python renderer)
python tools/fps60/test_clock_lane.py --so build/libczhdmi.so   # plus the real C lane
python tools/fps60/test_clock_lane.py --save out           # ref/candidate PNGs per case
```

- Every case renders the 100×18 low-res LCD box (rows 66..83 at `tdx(di, 0)`) **twice**:
  the reference goes through the app's own path — `seg_text` / `clock_text` (⇒
  `dm_strip` → `_dm_tile`) called exactly as `twin_text` calls them
  (`czdj.py:13710–13724`) over the `make_bg_twin` LCD background — and the candidate is
  the plan's contract renderer (§2 and §4: `px0` decimal alignment, right-aligned `rt` /
  `el`, `red = left < 30`, `llround(x * 100)` centi-units, the 6s/5s stamping rule
  including the `clock_text` head/frames split that preserves the gap column). Both are
  packed to RGB565 with the `title_strip` formula and compared **pixel for pixel**.
- Cases: pitch −6.25 / 0.00 / +3.50 / +0.02 / −12.34, BPM 120.00 / 142.00 / 96.00
  (<100, the widest `px0`), `left` = 30.01 s (blue) and 29.99 s (red), elapsed
  `0:59:74 → 1:00:00`, `9:59:74 → 10:00:00` rollovers, decks A and B, scales 1, 3 and
  **6** (the HDMI NATIVE default). Glyph pixels are deliberately shared — the C lane
  stamps the same `_dm_tile` table Python packs — so any diff means the format,
  alignment, colour or stamping contract broke (a mutation of `px0` fails the run).
- `--so PATH` binds exactly `hd_clock_set(k, s, v, d, bg, tiles)` and
  `hd_clock_draw(now, s, fb, stride, ox, oy, cw, chh)` (§2/§3), paints into a sentinel
  frame, and checks the reference diff, the `1..2` first return, the `0` return on an
  unchanged key, and that nothing outside `own[8..9]` was written. A missing file,
  missing symbols, or `hd_version() < 12` prints a `SKIP ...` line and exits 0 — that is
  the expected state until Task (i) lands; re-run the same command once the lane is
  built (Windows: point `--so` at `src/app/bin/czhdmi.dll`).
- **PASS** = 0 differing pixels in every case, exit 0; any diff → exit 1; usage or an
  import failure (build the DLLs first, see `tools/fps60/README.md`) → exit 2.
- Capture: the command line and full stdout; with `--save DIR` the per-case PNGs of a
  failing run.

### Device — `tools/fps60/bench_clock_device.sh` (board, later)

```sh
sh tools/fps60/bench_clock_device.sh OUT --music ~/djmusic     # HDMI in NATIVE mode
```

- Starts the installed app (`/usr/lib/cz-dj`, `--app` to override) on HDMI NATIVE with
  `CZDJ_HIRES=1 CZDJ_SCALE=6`, `CZDJ_STATS=1 CZDJ_FRAMEDBG=1`, plays the
  `keys/device.keys` script for 30 s (`--seconds`), then reads `OUT/run.out`.
- Reports **LCD updates/s** from the clock-lane draw counter the plan defines for
  `hd_clock_draw`: the stats line `clock N frames` (the same shape as
  `scroll N frames`), or an `FD+ clock ...` counter line; a counter found in neither
  form prints a fallback message and **FAILs**, because an unmeasured run must not
  pass (lane not built into that app, or `CZDJ_CLOCK60=0`). It also reports **audio
  xruns** (`xrun N` inside the quit line's `drops [...]` summary — read through
  `pw-top`, so no `CZDJ_WAV`; `--wav` says so on the report) and the **fps busy** for
  context.
- **PASS** = LCD updates/s ≥ 50 **and** 0 audio xruns; a crash marker or non-zero app
  exit also fails. A healthy two-deck run counts ~120 combined LCD blits/s and is
  halved to the per-LCD rate before the threshold.
- Capture for the board run: `OUT/run.out` (the `FD,...` CSV, the `clock N frames`
  line and the `frame ...` quit line), `OUT/meta.txt`, the verdict line, and — for a
  release candidate — one contrasting run with `CZDJ_CLOCK60=0` (the 23 fps Python
  path) to show the counter drop without a visual change.
