# Clock lane — self review (0.8.3)

Reviewed `czhdmi.c` clock lane + `czdj.py` plumbing + the two test tools against `docs/clock_lane_plan.md`.
No board available at review time; device behaviour marked *unverified*.

## Verdict: fix-then-ship

Nothing is a blocker; the digit formatting matches the Python reference byte-for-byte in the host harness
(0 pixel diffs) and the scroller calls the lane outside any lock with its own locking. A handful of
robustness hardenings below are worth making; then it ships.

## Findings

1. **major (robustness): `sprintf(pt, ...)` before the bounds check.** `clock_fmt` writes `pt`/`bpm`
   before `if (px + Lp*6 > CLK_W || ... ) return 0`, and the buffers are `char[24]`. A nonsense `tempo`
   or `bpm` (huge, or NaN/Inf) can smash the stack before the size check. *Fix:* `snprintf`, clamp the
   centi-units to a sane range, and skip a deck whose inputs are not finite.
2. **major (robustness): `clock_centi` on NaN/Inf.** `(long long)nearbyintl(...)` on a NaN/Inf double is
   undefined; a bad `tempo`/`bpm` would poison `tq`/`bq`. *Fix:* return 0 when `!isfinite(v)`.
3. **minor: `pt` `%`-suffix parity with Python for extreme pitch.** Python drops `%` when `abs(t) >=
   9.995`; C matches, but see finding 1 for nonsense inputs.
4. **minor: `own[8+k]` volatile is written under `sc_lock`.** The cast `(int *)own[8+k]` drops `volatile`
   while under the lock; readers also take the lock. Harmless in practice; a plain `int[10][4]` member
   would be cleaner. Left as-is.
5. **minor: `Lb > 16` rejects a >16-char BPM** (can't happen for `%.2f`, but returns 0 silently). Fine.
6. **nit: the ff-only partial path assumes the full box is already correct.** It is, whenever `key`
   matches and `force` is clear; an external repaint must `hd_clock_set(...fresh=1)`, which the Python
   side does. *unverified on device.*
7. **nit: `clk_log` counter `clk_t` initialised to 0.** First second prints when `now - 0 >= 1`; fine.
8. **nit: `if (now - c->clk.t0 > 0.25) c->clk.snap = 1`.** Matches `jog_one`'s stalled-UI rule. Good.
9. **threading:** `hd_clock_set` and `hd_clock_draw` both take `sc_lock`; `hd_scroll_run*` calls
   `hd_clock_draw` *after* `hd_scroll_draw` released the lock and after `tx_draw`, not nested. No
   deadlock. *unverified on device with the real `sc_lock`.* The Python `out.sync()` on first set
   closes the compose-vs-draw race (Python worker).
10. **memory:** `buf` is `static uint16_t[CLK_W*8*CLK_H*8]`, sized for `s <= 8`, and `hd_clock_set`
    rejects `s < 1 || s > 8`. Box dimensions are checked against `cw/chh`. No per-frame allocation.
11. **panel path:** the lane writes only `own[8+k]` in `fb`; `pfb`/panel untouched. `CZDJ_CLOCK60=0`
    and version gating leave everything as before.

## Minimum before release

Apply findings 1 + 2 (snprintf + finite checks). Everything else is noted, not blocking. Then re-run
`tools/fps60/test_clock_lane.py`, rebuild, and do the board pixel check + `CZDJ_CLOCKLOG=1` bench.
