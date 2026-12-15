#!/usr/bin/env python3
# 0.8.89 store: settings-file safety test for czdj.py's load_cfg/apply/save_cfg.
# Runs the PC app once per case in its own process and checks startup never raises.
# (a) no file (b) truncated json (c) json list (d) every key with a wrong type/value
# (e) a realistic 0.8.18 czdj.json (save_cfg keys minus ph_pos, rec_view, pstep, btbuf, xf).
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
STAGE = os.path.join(ROOT, "stage", "app")

SAVE_KEYS_0818 = (
    "split", "pvol", "mvol", "quant", "trange", "zoom", "wpal", "look", "view", "view2",
    "col0", "col1", "dir", "lib_row", "net_path", "rb_cue", "rb_priority", "bt_on",
    "last_tracks", "hdmi_mode", "audio", "synth", "loop", "rec_start", "rec_fmt", "rec_kind",
    "rec_end", "fx_btn", "sort_bpm", "browse",
)

OTHER_KEYS = (
    "cfg_ver", "bt_adapter", "bt_speaker", "bt_speaker_name", "popup_on", "popups",
    "comp", "comp_set", "buffer", "buffer_user", "speaker", "geq_preset", "geq_on", "geq",
    "geq_user", "gains", "net", "tracks", "automix", "automix_i", "beat_leds", "menu_pos",
    "keymap", "ctl_sound", "ctl_card", "ctl_prof", "bt_radio", "bt_pinned", "bt_radio_off",
    "range", "autoplay",
)

WRONG_VALUES = ("x", None, [], {}, -1e9, 1e9)


def realistic_0818():
    # 0.8.89 store: realistic old-version settings (save_cfg keys minus the later ones)
    return {
        "split": 0, "pvol": 0.8, "mvol": 0.4, "quant": True, "trange": 0, "zoom": 1,
        "wpal": 2, "look": 0, "view": 0, "view2": True, "col0": 0, "col1": 0,
        "dir": os.path.join(tempfile.gettempdir(), "zeroj_cfg_test_music"),
        "lib_row": None, "net_path": None, "rb_cue": "memory", "rb_priority": "local",
        "bt_on": False, "last_tracks": [None, None], "hdmi_mode": "off",
        "audio": {"master": "auto", "phones": "auto", "names": {}},
        "synth": {"on": False, "sync": True, "wave": 0, "bpm": 128.0, "level": 0.7,
                  "cutoff": 0.5, "res": 0.65, "env": 0.7, "decay": 0.3, "accent": 0.4,
                  "slide": 0.2, "gate": 0.7, "notes": [60, 62, 64, 67],
                  "gates": [1, 1, 1, 1], "acc": [0, 0, 0, 0], "slides": [0, 0, 0, 0]},
        "loop": [4, 4], "rec_start": 0, "rec_fmt": 0, "rec_kind": 0, "rec_end": 0,
        "fx_btn": [1, 2, 3], "sort_bpm": False, "browse": 0,
        "cfg_ver": 68, "bt_adapter": "", "bt_speaker": "", "bt_speaker_name": "",
        "popups": True, "comp": "Off", "buffer": "Safe", "buffer_user": False,
        "speaker": "Off", "geq_preset": "Flat", "geq_on": False, "geq": [0] * 20,
        "gains": [-3.0, -3.0], "net": {"host": "", "share": "", "mode": "copy"},
        "tracks": {"abc": {"cue": 12.5, "grid0": 0.05, "bpm": 128.0, "hot": [1.0, 2.0, None, None]}},
        "automix": [{"name": "Classic 96", "steps": [[8, 25], [8, 50], [64, 100]]}],
        "automix_i": 0, "beat_leds": "Fill", "menu_pos": {"Sound": 2}, "keymap": {},
        "ctl_sound": "auto", "ctl_card": "", "ctl_prof": {},
        "bt_radio": {}, "bt_pinned": [], "bt_radio_off": [],
    }


def run_child(cfg_path, out_path):
    if not os.path.isdir(STAGE):
        print("cfg_test: missing stage; run python -B tools/perf/drawbench.py --stage", file=sys.stderr)
        sys.exit(2)
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["CZDJ_CFG"] = cfg_path
    env["CZDJ_HIRES"] = "1"
    env["CZDJ_HDINLINE"] = "1"
    env["CZDJ_NULL"] = "1"
    env["CZDJ_LEDS"] = "0"
    env["CZDJ_VIDFB"] = ""
    base = os.path.dirname(cfg_path)
    env["CZDJ_SHOT"] = os.path.join(base, "shots")
    env["CZDJ_SCRIPT"] = os.path.join(ROOT, "stage", "hb", "keys.txt")
    env["CZDJ_MUSIC"] = os.path.join(base, "music")
    env["CZDJ_CACHE"] = os.path.join(base, "cache")
    r = subprocess.run([sys.executable, "-B", os.path.abspath(__file__), "--run", cfg_path, out_path],
                       env=env, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        sys.stdout.write(r.stdout)
        sys.stderr.write(r.stderr)
        raise AssertionError("child failed for %s" % cfg_path)


def child_main(cfg_path, out_path):
    sys.path.insert(0, STAGE)
    import czdj
    app = czdj.App()
    app.save_cfg()
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"toast": app.toast_msg, "cfg_bad": getattr(app, "_cfg_bad", None),
                   "ok": os.path.isfile(cfg_path)}, f)


def run_case(name, content, raw=False):
    base = tempfile.mkdtemp(prefix="czdj_cfg_")
    try:
        cfg_path = os.path.join(base, "czdj.json")
        if content is not None:
            mode = "wb" if raw else "w"
            with open(cfg_path, mode, **({} if raw else {"encoding": "utf-8"})) as f:
                f.write(content)
        out = os.path.join(base, "out.json")
        run_child(cfg_path, out)
        with open(out, encoding="utf-8") as f:
            res = json.load(f)
        return cfg_path, res
    finally:
        pass


def main():
    if len(sys.argv) >= 4 and sys.argv[1] == "--run":
        child_main(sys.argv[2], sys.argv[3])
        return
    # 0.8.89 store: (a) missing file is a normal first run
    base, res = run_case("missing", None)
    assert res["cfg_bad"] is None and "Settings reset" not in res["toast"], res
    assert not any(os.path.exists(base + e)
                   for e in (".bad", ".bad1", ".bad2", ".bad3", ".bad4", ".bad5"))
    shutil.rmtree(os.path.dirname(base), ignore_errors=True)
    # 0.8.89 store: (b) truncated JSON and (c) JSON list both keep a .bad copy
    for name, content in (("truncated", '{"cfg_ver": 1, "audio": {'), ("list", "[1, 2, 3]")):
        base, res = run_case(name, content)
        bad = base + ".bad"
        assert os.path.isfile(bad), name
        with open(bad, encoding="utf-8") as f:
            assert f.read() == content, name
        assert "Settings reset (.bad kept)" in res["toast"], res
        shutil.rmtree(os.path.dirname(base), ignore_errors=True)
    # 0.8.89 store: an existing .bad is kept and the next is .bad1
    base, res = run_case("keepbad", "{bad")
    os.remove(base)
    with open(base, "w", encoding="utf-8") as f:
        f.write("{worse")
    out = os.path.join(os.path.dirname(base), "out2.json")
    run_child(base, out)
    with open(out, encoding="utf-8") as f:
        res2 = json.load(f)
    assert os.path.isfile(base + ".bad")
    assert os.path.isfile(base + ".bad1"), res2
    with open(base + ".bad", encoding="utf-8") as f:
        assert f.read() == "{bad"
    shutil.rmtree(os.path.dirname(base), ignore_errors=True)
    # 0.8.89 store: (d) every key set to each wrong type/value
    keys = sorted(set(SAVE_KEYS_0818) | set(OTHER_KEYS))
    for v in WRONG_VALUES:
        base, res = run_case("wrong", json.dumps({k: v for k in keys}))
        assert res["ok"], (v, res)
        shutil.rmtree(os.path.dirname(base), ignore_errors=True)
    # 0.8.89 store: (e) realistic 0.8.18 file
    cfg = realistic_0818()
    for k in ("ph_pos", "rec_view", "pstep", "btbuf", "xf"):
        assert k not in cfg
    base, res = run_case("0818", json.dumps(cfg))
    assert res["ok"] and res["cfg_bad"] is None, res
    shutil.rmtree(os.path.dirname(base), ignore_errors=True)
    print("cfg_test: OK")


if __name__ == "__main__":
    main()
