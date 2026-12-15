#!/usr/bin/env python3
"""CZDJ_LISTBG equivalence: the folder scan on a worker gives the same list the UI-thread scan gave.

The app is staged like loadbench.py stages it. For each library state the bench runs list_dir with the
switch on (the scan runs on the worker; the test waits for the hand-over and swaps it in the way the
frame loop does) and with the switch off (the old path), then compares every attribute the scan
writes, value for value. Nothing is drawn, so no pixels are involved: this is about the list.

  python tools/perf/listbg_test.py            -> "0 mismatches" and exit 0
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
APP = os.path.join(ROOT, "stage", "app")
sys.path.insert(0, HERE)
sys.path.insert(0, APP)
sys.path.insert(0, APP)

ATTRS = ("entries", "sel", "top", "vmap", "native_entries", "flat_entries", "flat_rows", "flat_by_key",
         "net_info", "rec_map")


def state(app, **kw):
    for k, v in kw.items():
        setattr(app, k, v)


def values(app):
    return {k: getattr(app, k, None) for k in ATTRS}


def same(a, b):
    """repr per attribute: lists of tuples, dicts of tuples, rows of entry keys"""
    return all(repr(a[k]) == repr(b[k]) for k in ATTRS)


def main():
    import loadbench as lb
    lb.HI[0] = True
    db, mod, app, track = lb.setup(60)
    music = os.path.join(lb.FIX, "music")
    sub = os.path.join(music, "folder00")
    cases = [
        ("music top", dict(dir=music, net_path=None, rec_view=False, browse_mode=0, sort_bpm=False, sel=0, top=0)),
        ("subfolder", dict(dir=sub, net_path=None, sel=3, top=0)),
        ("music sorted by BPM", dict(dir=music, sort_bpm=True)),
        ("artist view", dict(dir=music, sort_bpm=False, browse_mode=1)),
        ("title view", dict(dir=music, browse_mode=4)),
        ("rec view", dict(rec_view=True)),
        ("nas folder", dict(rec_view=False, browse_mode=0, net_path="Mix",
                            net_list=[("..", True, 0, 0.0), ("Sub", True, 0, 0.0), ("x.mp3", False, 1234, 1.5),
                                      ("y.flac", False, 99, 2.5)])),
        ("nas ram folder, bpm", dict(net_path="Mix/Sub", sort_bpm=True,
                                     net_list=[("a.mp3", False, 10, 1.0), ("b.wav", False, 20, 2.0)])),
    ]
    bad = 0
    for name, kw in cases:
        state(app, **kw)
        app.sel = kw.get("sel", 0)
        app.top = kw.get("top", 0)
        app._first = False
        mod.LISTBG = False
        mod.App.list_dir(app)                  # the state a key press makes (a view builds its flat list)
        pre = values(app)                      # both runs start from here
        mod.App.list_dir(app)
        want = values(app)
        for k, v in pre.items():
            setattr(app, k, v)
        mod.LISTBG = True
        mod.App.list_dir(app)
        t0 = time.monotonic()
        while app._list_res is None and time.monotonic() - t0 < 5.0:
            time.sleep(0.002)
        if app._list_res is None:
            print("%-24s no result" % name)
            bad += 1
            continue
        app.poll_listdir()
        got = values(app)
        if not same(want, got):
            bad += 1
            for k in ATTRS:
                if repr(want[k]) != repr(got[k]):
                    print("%-24s %s differs:\n  old %s\n  new %s" % (name, k, repr(want[k])[:300],
                                                                     repr(got[k])[:300]))
        print("%-24s %d names  %s" % (name, len(app.entries), "ok" if same(want, got) else "DIFFERS"))
    mod.LISTBG = True
    print("listbg:", "%d mismatches" % bad)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
