#!/usr/bin/env python3
"""0.8.129: with HDMI on, a title line too long for its cells must be on the built-in panel too.

  python tools/perf/drawbench.py --stage && python tools/perf/ptitle_test.py [picture folder]

The real App and czhdmi's own panel draw (hd_panel_draw) into a buffer the size of the panel: what the lane
shows, and that it keeps out of a dialog, a banner, the REC clock and the other screens.
"""
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(os.path.dirname(HERE)), "stage", "app")]
import drawbench as db                                                    # noqa: E402

LONG = (("The Paleozoic Era (Area 1) (Dragon Spirit)", "Shinji Hosoe and friends"),
        ("Bloody Tears (Stage 4 to 6, Castlevania II)", "Konami Kukeiha Club"))


def main():
    import numpy as np
    out = sys.argv[1] if len(sys.argv) > 1 else None
    db.HI[0] = True
    m, app = db._setup("czdj")
    clk = db.Frozen(m.time)
    m.time = clk
    px = np.zeros((m.H, m.W), np.uint16)
    L = m.hd_lib()
    panel = types.SimpleNamespace(L=L, full_t=0.0, owned=(), s=types.SimpleNamespace(mm=px, stride=m.W * 2))
    sc = m.Scroller(app.screen.out, None, 0, 0, 0, 0, 0, 0, panel)
    sc.pj_pix = px                                  # this buffer, not a copy
    app.screen.scroll, app.screen.panel = sc, panel
    assert sc.ptitles, "no panel title lane in this czhdmi"
    clk.t = 1000.0
    db._phases(app, 0)

    def long_names():
        for d, (t, a) in zip(app.decks, LONG):
            d.title, d.artist = t, a

    def step(t):
        """one app frame at t; -> the panel: the app's frame, and over it what the C lane wrote"""
        clk.t = 1000.0 + t
        fr = app.draw_mix() if app.mode == "mix" else None
        app.scroll_lanes()
        app.scroll_jogs()
        app.panel_titles()
        px[:] = 0x0821
        for k in range(4):                          # the lane draws all of it into this empty buffer
            sc.L.hd_panel_draw(clk.t, px.ctypes.data, m.W, m.W, m.H)
        return fr

    def lane(di):
        k = sc.ptkeep[di * 2]
        return None if k is None else k[0]

    def lit(box):
        a = px[box[1]:box[3], box[0]:box[2]]
        return int((a != 0x0821).sum())

    def fresh():
        for k in range(4):
            sc.ptext(k)
        app._ptclr = None

    def pic(name, fr):
        if out:
            os.makedirs(out, exist_ok=True)
            a = np.array(fr).copy()
            q = m.rgb565_to_rgb(px)
            for k in (0, 1):
                b = lane(k)
                if b:
                    a[b[1]:b[3], b[0]:b[2]] = q[b[1]:b[3], b[0]:b[2]]
            m.Image.fromarray(a[:66]).resize((m.W * 3, 66 * 3), m.Image.NEAREST).save(os.path.join(out, name + ".png"))

    step(0.0)
    assert lane(0) is None and lane(1) is None, "short names belong to the frame"
    long_names()
    fresh()
    fr = step(0.1)
    assert lane(0) == (17, 1, 316, 10) and lane(1) == (17, 33, 316, 42), (lane(0), lane(1))
    assert lit(lane(0)) > 2000 and lit(lane(1)) > 2000, "the lane drew nothing"
    pic("1-long", fr)
    a = px.copy()
    fresh()
    fr = step(6.0)
    assert (px != a)[1:10].any(), "it does not scroll"
    pic("2-scrolled", fr)

    app.rec_clock = lambda: "12:34"                 # the clock ends deck A's row
    fr = step(6.1)
    assert lane(0)[2] <= 17 + 42 * 6 and lane(1)[2] == 316, (lane(0), lane(1))
    pic("3-rec", fr)
    del app.rec_clock
    app.toast_msg, app.toast_t = "Knob B: low", clk.t + 1.0   # a pop up ends deck B's row
    fr = step(6.2)
    assert lane(0)[2] == 316 and lane(1)[2] < 17 + 40 * 6, (lane(0), lane(1))
    pic("4-popup", fr)
    app.toast_msg = ""
    step(6.3)
    assert lane(1)[2] == 316

    app.popup = ("ok", "Bench Mix", "12:34")        # a dialog starts at row 40
    fr = step(6.4)
    assert lane(1) is None or lane(1)[3] <= 40, lane(1)
    pic("5-dialog", fr)
    app.popup = None
    step(6.5)
    assert lane(1) == (17, 33, 316, 42), lane(1)

    vid, was = type(app.vid), type(app.vid).saving
    vid.saving = True                               # 0.8.130: a video being saved has no banner: nothing gives way
    app.pf_reset()
    fr = step(6.6)
    assert lane(0) == (17, 1, 316, 10) and lit(lane(0)) > 2000, lane(0)
    assert app.lane_arr(app.decks[0]) is not None, "deck A's wave leaves its lane"
    pic("6-saving", fr)
    vid.saving = was

    app.rec_arm = object()                          # the banner covers deck A's title
    app.pf_reset()
    app.scroll_lanes()
    app.panel_titles()
    assert lane(0) is None and lane(1) is not None
    app.rec_arm = None
    app.mode = "menu"
    app.pf_reset()
    app.scroll_lanes()
    app.panel_titles()
    assert lane(0) is None and lane(1) is None, "the lane stays on over the menu"
    app.mode = "mix"
    step(6.7)
    assert lane(0) and lane(1)
    app.decks[0].status = "ANALYSING"               # the progress text and bar are the frame's
    app.decks[1].title, app.decks[1].artist = "Short", "Name"
    step(6.8)
    assert lane(0) is None and lane(1) is None, (lane(0), lane(1))
    print("ptitle: OK")
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    try:
        main()
    except BaseException:                           # its threads must not keep a failed run alive
        import traceback
        traceback.print_exc()
        sys.stderr.flush()
        os._exit(1)
