# 0.8.85 load: the UI thread at a track load and at a folder change

Branch `w85-load`. Report 60 section 2, causes 4 and 5: a track load spikes `draw` by 8-22 ms on the
PC (80-200 ms on the board) for the first frames, and `list_dir` runs the library's folder scan on the
UI thread inside the key press. This note measures both, says what now runs where, and what is left.

Two switches, read at the top of `czdj.py` like the others, default "1" (the new path):

| switch | default | what it does |
|---|---|---|
| `CZDJ_LOADBG` | 1 | the cached-load look-up (the npz reads, the partial check) and, for a first-minute cache, `early_load`'s `_prepare` run on a worker thread instead of the UI thread; "0" is the old code in the old place |
| `CZDJ_LISTBG` | 1 | `list_dir`'s scan (`os.listdir`, an `isdir` per name, `nas_view`/`nas_list`, the BPM tags of a sort) runs on a worker against a snapshot (`_ListShadow`) and is swapped in on the UI thread's next frame; "0" scans and swaps in one go, as before |

Nothing new is drawn: the library keeps the list it has until the finished scan lands (one frame
later), and a deck is still filled by the same attribute swap and the same `_swap` engine call.

## Method

`tools/perf/loadbench.py` (new) stages the app like `drawbench.py` does (`--stage`, real czhdmi,
headless, no audio, frozen clock) and points the library at a made-up card: a folder of 400 `.mp3`
names in four subfolders, and one track with a ready analysis cache (a 180 s synthetic `.pcm` + `.npz`
with a 4-band wave). It then

* fills deck A, walks 30 frames, presses `App.load_to(1, track)` (the UI thread's key handler) and
  times the call and each of the next 8 frames, section by section
  (`draw_mix`, `scroll_lanes`, `scroll_jogs`, `panel_titles`, `show`);
* repeats with both decks empty (the screen goes from "empty" to a loaded deck: the cold first-use
  case, also run in a fresh process with `--cold`);
* changes folder (`App.list_dir`, 101 names in the folder) and times that call and the next frames.

A cProfile of the call, and of a frame whose load has landed (so no worker thread pollutes the
profile), names the functions behind a number. `python -B tools/perf/loadbench.py --stage` builds
`./stage`; `--reps N` sets the median's N (3 below); `--panel` is the 320x170 screen.

Machine: this PC (Windows, CPython 3.12), `CZDJ_HIRES=1`, median of 3 reps. The board's SD card is
much slower than this disk: the ms below are a proxy for *where* the work goes, not for the stall the
report saw on the device.

## Before (switches = 0)

### A track load, deck B while deck A plays

`App.load_to` **3.36 ms on the UI thread, before the frame that follows it is drawn**:

| what | ms | where |
|---|---|---|
| `current(npz)` → `A.load` → `np.load` + `read_array` (the whole npz, only for `ver`) | 2.31 | inside the key press |
| `A.load(npz)` again, for `info` (partial flag, title) | 2.35 | inside the key press |
| `A.paths` (stat + sha1), the two `os.path.exists` | 0.07 | inside the key press |
| **call total** | **3.36** | frame: the key press itself |
| `_prepare` + `make_overview` (37.6 ms measured on the worker), when the cache is a first-minute one: the same work was on the UI thread via `early_load` | 37.6 | whole key press, one frame lost |

The frames after it (first column: the median, `worst` across reps):

| frame | draw | lanes | jogs | titles | show | worst draw | worst lanes |
|---|---|---|---|---|---|---|---|
| 0 | 0.90 | 0.09 | 0.03 | 0.00 | 0.51 | 1.04 | **2.51** |
| 1 | 0.44 | 0.03 | 0.02 | 0.00 | 0.05 | 0.47 | 0.03 |
| 2 | 0.29 | 0.03 | 0.01 | 0.00 | 0.03 | 0.41 | 0.04 |
| 3-7 | 0.22-0.25 | 0.02 | 0.01 | 0.00 | 0.03 | 0.32 | 0.03 |

The 2.5 ms `scroll_lanes` in one rep's frame 0 is the new deck's first wave hand-over to C
(`cmix_wave`); the 0.9 ms `draw` is the new header/clock text and the pads' first paint. Neither is
Python file work, and both are identical after the change (see below).

### First load into empty decks (cold process)

| what | ms | where |
|---|---|---|
| `App.load_to` (the same two npz reads) | 3.11 | the key press |
| frame 0 `draw_mix` | 0.82 median, **5.09 worst** | the first frame after the load |
| frame 0 `scroll_lanes` | 0.12 median, **6.36 worst** | the first frame after the load |
| frames 1-7 | 0.19-0.42 draw | |

This is report 60's "first hi-res composition": `Skin.hires`/`paint_hi` (`Image.resize`, Lanczos),
`dm_strip` for the new title's glyphs and `_compose`'s pending C job, all on their first use, on the
frame that first draws a loaded deck. The cProfile of that frame, on a build where the load's worker
is still running, shows `Image.resize` 55 calls / 32 ms and `dm_strip` 39 calls / 18 ms (profile
numbers, ~4x inflated): new text and new patches, not file IO.

### A folder change

`App.list_dir` **1.23 ms on the UI thread** for 101 names (a real card's folders are bigger):

| what | ms |
|---|---|
| `_list_dir` total | 1.55 (profiled) |
| `os.path.isdir` per name (`nt._path_isdir`) | 0.66 |
| `os.path.join` per name | 0.36 |
| `os.listdir`, the sort, `nas_view` | ~0.5 |

On the board every `isdir` is a stat on the SD card; report 60 measured 13.1 ms for a 2-file folder.

## After (defaults)

| case | before | after |
|---|---|---|
| `App.load_to`, deck B while A plays | 3.36 ms on the UI thread | **0.36 ms** (a thread start; the worker does the 3 ms of npz reads) |
| `App.load_to`, first track into empty decks | 3.11 ms | **0.34 ms** |
| `App.list_dir`, 101 names | 1.23 ms | **0.31 ms** (a snapshot + a thread start; the scan's 1.5 ms is on the worker) |
| the deck is filled after | 16 ms | 15-16 ms (unchanged: the worker's `_prepare` was already there) |
| frames 0-7 after a load | as above | the same (frame 0 draw 0.71 vs 0.90, lanes worst 2.11 vs 2.51: noise) |
| the frame a folder scan lands | -- | draw +0.10 ms (set `entries`/`vmap`/..., clamp the cursor, `lib_show`) |

The board wins the same amount of *UI* time the PC shows, and the SD card makes the moved work larger:
the npz reads (`current()`'s full read is ~40 KB-1 MB from the card) and the folder's `isdir` storm
are no longer inside a key press. The rest of the load's stall (the 80-200 ms report 60 saw) is the
first-frame drawing above, which did not change.

## What runs where now

```text
key press (UI thread)                    worker thread
App.load_to: check pending/confirm,      _load_start: A.paths, exists, current(npz) (the npz read),
  unload(di), d.status/pending/autoplay,   A.load(npz), then early_load (its _prepare, the overview)
  start "load"  ->                         or finish_load (its _prepare) or the analyser's job
                                         deck's attributes are swapped in finish_load/early_load;
                                         the engine still gets the audio in _swap under its lock
App.list_dir: state snapshot,            _list_work: App._list_dir(_ListShadow): listdir, isdir,
  start "libscan" ->                       nas_view/nas_list, sort, build_flat -- writes into the
                                         shadow, never into the app
App.poll_listdir (frame loop, UI): gen still current? set entries/vmap/native_entries/net_info/
  flat_*, clamp the cursor the DJ did not move meanwhile, then list_dir's old tail (_list_done)
```

Thread safety: two attribute hand-overs (`App._list_res = (gen, shadow, sel, top)` and the load's
existing deck swap), plus a generation number so an old scan never lands after a newer folder was
asked for. No C object (CMIX, Scroller, hd_*) is touched from a worker; `_ListShadow` keeps the scan
off every App attribute it does not read from its snapshot.

## Tests added

* `tools/perf/loadbg_test.py` -- the same load with `CZDJ_LOADBG=0` and `=1` in two processes: the
  deck's state after it lands (key, path, n, bpm, grid0, cue, pos, gain, tempo, playing, partial,
  title, artist, hot cues, loop, the zoom/wave arrays' shapes and sums, the overview's sums, the PCM
  length, the pending analyser job) is equal, for a full cache and for a first-minute cache.
* `tools/perf/listbg_test.py` -- the scan with `CZDJ_LISTBG=0` and `=1` for 8 states (music top, a
  subfolder, sorted by BPM, ARTIST and TITLE views, the recordings view, a NAS folder, a NAS folder in
  RAM+BPM mode): `entries`, `sel`, `top`, `vmap`, `native_entries`, `flat_entries`, `flat_rows`,
  `flat_by_key`, `net_info`, `rec_map` are identical.

Both print `0 mismatches`.

## Gate (from the worktree root, PYTHONUTF8=1)

| command | result |
|---|---|
| `python -B tools/perf/drawbench.py --all --frames 300` | equivalence: 0 mismatches, pclock pixels 0 |
| `python -B tools/perf/drawbench.py --all --panel --frames 300` | equivalence: 0 mismatches, pclock pixels 0 |
| `python -B tools/perf/static_test.py` | 135 frames, 0 mismatches, 98% replay |
| `python -B tools/perf/pclock_test.py` | 1800003 positions / 26 boxes / armed: 0 mismatches |
| `python -B tools/perf/jogwave_test.py` | OK 0 (same warm-draw sigs on/off) |
| `python -B tools/perf/mux_test.py` ; `python -B tools/perf/recstop_test.py` | OK 0 ; RESULT PASS (one run said `FAIL (1)` on its 30 ms period check under machine load: two re-runs PASS) |
| both drawbench pairs again with `CZDJ_LOADBG=0 CZDJ_LISTBG=0` | equivalence: 0 mismatches (old path) |
| `python -B tools/perf/loadbg_test.py` / `listbg_test.py` | 0 mismatches / 0 mismatches |
| the app itself, scripted (`CZDJ_SCRIPT`): tab, six downs, `z` load A, tab, six downs, `c` load B, views, back | loads both decks (`[load] deck A prepared in 0.06 s`), no traceback, same with both switches off |

## Not done / not verified

* **Item (c), spreading the first-frame drawing.** The 5 ms `draw` + 6.4 ms `lanes` first frame after
  a cold load is `Skin.hires`' Lanczos resizes, the new title's dot-matrix strips and the first
  `cmix_wave` hand-over. Spreading those over frames changes the picture for those frames (a
  half-painted header, a stale wave), so it was left alone: it is the "unavoidable first-frame cost"
  of report 60, now with the file work taken out from under it. Prebuilding the title's strips on the
  loader worker would be the next step; it writes the shared `dm_strip` cache from a worker, which the
  brief rules out ("no threads touching C draw state"), so it needs its own proof first.
* **The board.** All numbers are PC proxies. The claim for the device is structural (the npz reads and
  the `isdir` storm are off the UI thread), not measured: the fps60 p95 harness on the board is the
  next step (`tools/fps60/p95/run.sh`, `FD`/`FD+` lines), expected to shrink the load's `keyh`/frame-0
  work by the SD card's latency for those two reads.
* **A first-minute cache on the board**: `early_load` now runs on a worker; the deck appears one frame
  later than it did. The deck's state is proved equal (loadbg_test), the one-frame delay is not
  measurable on the PC.
* **Two scans in the same frame** (startup, or a folder change right after a USB rescan): the earlier
  one is discarded (generation), so only the last listing lands. Same end state, one fewer swap.
* **NAS loads**: only the "already cached" branch of `net_load` moved (same `by_cache` body, on a
  worker). The copy-from-NAS and stream paths were not touched.
