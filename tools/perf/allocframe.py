#!/usr/bin/env python3
"""Per-frame allocations of the mix loop, headless: what draw_mix, scroll_lanes, scroll_jogs,
panel_titles and screen.show allocate on every frame of drawbench's frame cycle.

  python tools/perf/drawbench.py --stage
  python tools/perf/allocframe.py czdj 300            # the working tree, drawbench's 300-frame cycle
  python tools/perf/allocframe.py czdj_head 300       # HEAD, for a before/after
  python tools/perf/allocframe.py czdj 300 --hold 10  # one phase held: what a frame allocates anyway

tracemalloc starts at depth 1 (the allocating line: the site we fix, and the cheap setting) after a
warmup of full cycles, so every memo and cache the screen builds once is already built. A snapshot at
each of the five section boundaries is compared with the one before it: the positive difference is
what that section allocated and still had alive at its end. Three more readings per section say how
much churn the snapshots cannot see:

  blk/fr    allocations that survive the section (tracemalloc blocks, /frames)
  B/fr      their bytes
  tran B/fr transient bytes: the traced peak inside the section minus what was traced when it began
            (allocated and freed again inside the section: invisible to the snapshots)
  gc/fr     gross tracked-container allocations in the section (gc.get_count()[0] deltas: tuples,
            lists and dicts count even when they die at once); numpy buffers are not tracked

`net blocks/frame` at the top is the pymalloc growth of the whole run: a cache that still grows.
--cycles instead measures the cyclic garbage the frames make (see cycles()).
"""
import gc
import linecache
import os
import sys
import tracemalloc
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SECTIONS = ("draw_mix", "scroll_lanes", "scroll_jogs", "panel_titles", "show")
WARM = 300                      # one full drawbench cycle: every cache the screen builds once is built
MINE = ("allocframe.py", "tracemalloc.py", "linecache.py", "stat.py")


def site(st):
    """'czdj.py:1234  the source line' for an allocation; the profiler's own lines are skipped"""
    fr = st.traceback[0]
    if os.path.basename(fr.filename) in MINE:
        return None
    return "%s:%d  %s" % (os.path.basename(fr.filename), fr.lineno,
                          linecache.getline(fr.filename, fr.lineno).strip()[:64])


def _setup(name, hold):
    sys.path.insert(0, HERE)
    sys.path.insert(0, os.path.join(ROOT, "stage", "app"))
    import drawbench as DB
    mod, app = DB._setup(name)

    def frames_of(n, fn):
        real = mod.time
        ft = DB.Frozen(real)
        mod.time = ft
        try:
            for i in range(n):
                ft.t = 1000.0 + i / DB.FPS
                DB._phases(app, hold if hold is not None else i % 300)
                fn(app)
        finally:
            mod.time = real
    return mod, app, frames_of


def _frame_step(app):
    """drawbench's one frame: the five sections of the mix loop, in the loop's order"""
    fr = app.draw_mix()
    app.scroll_lanes()
    app.scroll_jogs()
    app.panel_titles()
    app.screen.show(fr)


def run(name, frames, hold=None, warm=WARM):
    mod, app, frames_of = _setup(name, hold)
    frames_of(warm, _frame_step)                     # warmup, not counted
    linecache.getlines(os.path.join(ROOT, "stage", "app", name + ".py"))   # its source, read once
    gc.collect()
    gc.freeze()
    blks = defaultdict(int)          # (section, site) -> blocks that survived the section
    byts = defaultdict(int)          # (section, site) -> their bytes
    tran = defaultdict(int)          # section -> transient bytes at its peak
    gcn = defaultdict(int)           # section -> gross tracked-container allocations
    tracemalloc.start(1)
    cur0, _ = tracemalloc.get_traced_memory()
    gc0, blocks0 = gc.get_count()[0], sys.getallocatedblocks()
    snap = [tracemalloc.take_snapshot()]

    def once(app):
        fr = [None]
        for sec, fn in (("draw_mix", lambda: fr.__setitem__(0, app.draw_mix())),
                        ("scroll_lanes", app.scroll_lanes),
                        ("scroll_jogs", app.scroll_jogs),
                        ("panel_titles", app.panel_titles),
                        ("show", lambda: app.screen.show(fr[0]))):
            g0 = gc.get_count()[0]
            tracemalloc.reset_peak()
            c0, _ = tracemalloc.get_traced_memory()
            fn()
            _c1, peak = tracemalloc.get_traced_memory()
            tran[sec] += max(0, peak - c0)
            gcn[sec] += max(0, gc.get_count()[0] - g0)
            now = tracemalloc.take_snapshot()
            for st in now.compare_to(snap[0], "lineno"):
                if st.size_diff > 0:
                    s = site(st)
                    if s is not None:
                        blks[(sec, s)] += st.count_diff
                        byts[(sec, s)] += st.size_diff
            snap[0] = now
    frames_of(frames, once)
    blocks1, gc1 = sys.getallocatedblocks(), gc.get_count()[0]
    tracemalloc.stop()
    n = max(1, frames)
    print("module %s  frames %d%s  (warmup %d frames not counted)"
          % (name, frames, "" if hold is None else " (phase %d held)" % hold, warm))
    print("net pymalloc blocks/frame %+.2f   net gc containers/frame %+.1f"
          % ((blocks1 - blocks0) / n, (gc1 - gc0) / n))
    print("%-14s %9s %8s %10s %7s" % ("section", "B/fr", "blk/fr", "tran B/fr", "gc/fr"))
    for sec in SECTIONS + ("ALL",):
        if sec == "ALL":
            k = list(blks.items())
            by = sum(byts.values())
        else:
            k = [(x, v) for x, v in blks.items() if x[0] == sec]
            by = sum(v for (s, _x), v in byts.items() if s == sec)
        print("%-14s %9.0f %8.2f %10.0f %7.1f"
              % (sec, by / n, sum(v for _x, v in k) / n,
                 sum(tran.values()) / n if sec == "ALL" else tran[sec] / n,
                 sum(gcn.values()) / n if sec == "ALL" else gcn[sec] / n))
    print("-- top sites (allocations that survive a section boundary, per frame) --")
    agg, aggb, where = defaultdict(int), defaultdict(int), defaultdict(set)
    for (sec, s), v in byts.items():
        agg[s] += v
        aggb[s] += blks[(sec, s)]
        where[s].add(sec)
    for s in sorted(agg, key=lambda x: -agg[x])[:24]:
        print("  %9.0f B/fr %7.2f blk/fr  %-13s %s"
              % (agg[s] / n, aggb[s] / n, ",".join(sorted(where[s]))[:13], s))


def cycles(name, frames, hold=None, warm=WARM):
    """the cyclic garbage the frames leave: garbage the collector alone can free (refcount cannot)"""
    mod, app, frames_of = _setup(name, hold)
    frames_of(warm, _frame_step)
    gc.collect()
    tracemalloc.start()
    gc.freeze()                          # everything alive now is permanent: only new garbage counts
    gc.disable()                         # no collection: cycles pile up as they would between passes
    o0, b0 = len(gc.get_objects()), tracemalloc.get_traced_memory()[0]
    frames_of(frames, _frame_step)
    o1, b1 = len(gc.get_objects()), tracemalloc.get_traced_memory()[0]
    gc.enable()
    found = gc.collect()
    o2, b2 = len(gc.get_objects()), tracemalloc.get_traced_memory()[0]
    tracemalloc.stop()
    n = float(max(1, frames))
    print("module %s  frames %d: tracked objects %+d (%.1f/frame), traced %+.0f B (%.0f B/frame)"
          % (name, frames, o1 - o0, (o1 - o0) / n, b1 - b0, (b1 - b0) / n))
    print("the collect after them freed %d objects, %d B (%.0f B/frame, %.2f MB a minute, %.0f MB an hour)"
          % (o1 - o2, b1 - b2, (b1 - b2) / n, (b1 - b2) / n * 3600 / 1e6, (b1 - b2) / n * 3600 * 60 / 1e6))


def leak(name, frames, hold=None, warm=WARM):
    """does the heap grow? pymalloc blocks and traced bytes over N frames, after a warmup"""
    mod, app, frames_of = _setup(name, hold)
    frames_of(warm, _frame_step)
    gc.collect()
    tracemalloc.start()
    b0, m0 = sys.getallocatedblocks(), tracemalloc.get_traced_memory()[0]
    marks = []
    for part in range(10):
        frames_of(max(1, frames // 10), _frame_step)
        gc.collect()
        marks.append((sys.getallocatedblocks() - b0, tracemalloc.get_traced_memory()[0] - m0))
    b1, m1 = sys.getallocatedblocks(), tracemalloc.get_traced_memory()[0]
    tracemalloc.stop()
    n = float(max(1, frames))
    print("module %s  frames %d%s: after a collect, blocks %+d (%.2f/frame), traced %+.1f KiB "
          "(%.0f B/frame)" % (name, frames, "" if hold is None else " (phase %d held)" % hold,
                              b1 - b0, (b1 - b0) / n, (m1 - m0) / 1024.0, (m1 - m0) / n))
    print("   blocks/10%%  " + " ".join(str(x[0]) for x in marks))
    print("   KiB/10%%     " + " ".join("%.0f" % (x[1] / 1024.0) for x in marks))


def main():
    a = sys.argv[1:]
    name = a[0] if a and not a[0].startswith("-") else "czdj"
    frames = int(a[1]) if len(a) > 1 and not a[1].startswith("-") else 300
    if not os.path.isdir(os.path.join(ROOT, "stage", "app")):
        import drawbench as DB
        DB.stage()
    hold = None
    if "--hold" in a:
        hold = int(a[a.index("--hold") + 1]) if a.index("--hold") + 1 < len(a) else 10
    if "--cycles" in a:
        cycles(name, frames, hold)
    elif "--leak" in a:
        leak(name, frames, hold)
    else:
        run(name, frames, hold)


if __name__ == "__main__":
    main()
