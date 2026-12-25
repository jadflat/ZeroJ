#!/usr/bin/env python3
"""0.8.117/118: music locations (local folders, more NAS shares) and the first-run wizard.

Headless App from stage/app (copy src/app/*.py there first). Everything is written under a temp
folder: the settings file, the NAS login files and the music folders.

  python tools/perf/loc_test.py [shots_dir]   -> "loc_test: OK" (shots_dir: PNGs of the new pages)
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
STAGE = os.path.join(ROOT, "stage")
TMP = tempfile.mkdtemp(prefix="zjloc")
os.environ["CZDJ_CFG"] = os.path.join(TMP, "cfg.json")
os.environ["CZDJ_NET_AUTH"] = os.path.join(TMP, "auth", "czdj-nas.auth")
os.environ["CZDJ_MUSIC"] = os.path.join(TMP, "djmusic")
os.environ["HOME"] = os.environ["USERPROFILE"] = TMP
sys.path.insert(0, os.path.join(STAGE, "app"))
sys.path.insert(0, HERE)
import drawbench as db                                  # noqa: E402

SHOTS = sys.argv[1] if len(sys.argv) > 1 else None
EXT = os.path.join(TMP, "Ext")
os.makedirs(os.path.join(EXT, "Sets", "House"), exist_ok=True)
open(os.path.join(EXT, "Sets", "a.mp3"), "wb").close()
open(os.path.join(EXT, "b.flac"), "wb").close()

mod, app = db._setup("czdj")
from PIL import Image                                   # noqa: E402
import djnet as N                                       # noqa: E402

MUSIC = mod.MUSIC
mod.LISTBG = False                                      # the scan on this thread


def keys(*ks):
    for k in ks:
        app.menu_key(k)


def shot(name):
    """the whole frame, as the screen gets it (draw_mix draws the menu page)"""
    if not SHOTS:
        return
    m = app.mode
    app.mode = "menu"
    fr = app.draw_mix()
    app.mode = m
    img = fr if isinstance(fr, Image.Image) else getattr(fr, "img", None)
    if img is None:
        import numpy as np
        img = Image.fromarray(np.asarray(fr)[..., :3])
    os.makedirs(SHOTS, exist_ok=True)
    img.save(os.path.join(SHOTS, name + ".png"))


def lib_list():
    app.list_dir()
    return list(app.entries)


# settings are cleaned
c = mod.loc_clean([1, {"kind": "dir", "path": "rel"}, {"kind": "dir", "path": EXT, "name": "NAS"},
                   {"kind": "nas", "name": "X", "host": 5, "pace": True}, {"kind": "zip", "name": "Z"}])
assert [x["kind"] for x in c] == ["dir", "nas"], c
assert c[0]["name"] != "NAS" and c[1]["host"] == "" and "pace" not in c[1], c
assert mod.loc_clean("x") == [] and mod.loc_unique("A", ["a", "A 2"]) == "A 3"
assert len(c[1]["aid"]) == 8 and mod.loc_clean(c)[1]["aid"] == c[1]["aid"]      # a kept id stays
assert mod.loc_clean([{"kind": "dir", "path": TMP, "name": "Home"},                 # holds the library
                      {"kind": "dir", "path": os.path.join(MUSIC, "x"), "name": "In"}]) == []

# the page from the menu
app.mode = "menu"
app.menu, app.menu_i = mod.MENU, mod.MENU.index("Music locations")
assert "Music locations" in mod.MENU_HELP
keys("enter")
assert app.loc_ui == "list" and app.loc_rows()[0] == "main"
shot("loc_list_empty")
# add a folder: + Add folder, then browse to Ext and use it
app.loc_i = app.loc_rows().index("+ Add folder")
keys("enter")
assert app.loc_ui == "pick" and os.path.abspath(app.loc_dir) == os.path.abspath(TMP), app.loc_dir
app.loc_i = app.loc_rows().index("Ext")
keys("enter")
assert app.loc_dir == EXT
shot("loc_pick")
app.loc_i = 0
keys("enter")
locs = app.cfg["locations"]
assert app.loc_ui == "list" and locs == [{"kind": "dir", "path": os.path.abspath(EXT), "name": "Ext"}], locs
# the built-in folder is refused
app.loc_i = app.loc_rows().index("+ Add folder")
keys("enter")
app.loc_list_dir(MUSIC)
app.loc_i = 0
keys("enter")
assert len(locs) == 1 and app.loc_ui == "pick"
app.loc_list_dir(TMP)                                    # home holds the library: refused
app.loc_i = 0
keys("enter")
app.loc_list_dir(os.path.join(EXT, "Sets"))              # inside a location: refused
app.loc_i = 0
keys("enter")
assert len(locs) == 1 and app.loc_ui == "pick"
keys("esc")
assert app.loc_ui == "list"

# the library: the folder's row, in and out
app.mode, app.dir, app.net_path, app.rec_view = "lib", MUSIC, None, False
e = lib_list()
assert ("Ext", "loc") in e, e
app.sel = e.index(("Ext", "loc"))
app.lib_key("enter")
assert os.path.abspath(app.dir) == os.path.abspath(EXT), app.dir
e = lib_list()
assert ("Sets", True) in e and ("b.flac", False) in e, e
assert app.safe_last_path(os.path.join(EXT, "b.flac"))
app.go_up()
assert os.path.abspath(app.dir) == os.path.abspath(MUSIC)
if SHOTS:
    lib_list()
    app.sel = 0
    fr = app.draw_lib()
    if hasattr(fr, "save"):
        fr.save(os.path.join(SHOTS, "lib_top.png"))

# a second NAS share: its own settings, login and copy folder
app.mode = "menu"
app.menu, app.menu_i = mod.MENU, mod.MENU.index("Music locations")
app.loc_open()
app.scan_start = lambda: None                       # no network in the test
app.loc_i = app.loc_rows().index("+ Add NAS share")
keys("enter")
assert app.menu is mod.NETMENU and app.net_sel == 1 and app.loc_ret == "list"
assert app.net is locs[1] and app.net is not app.cfg["net"]
app.menu_i = mod.NETMENU.index("User")
app.net_menu_key("User", "enter")                   # no host yet: refused, the main login is safe
assert app.edit is None
app.net["host"], app.net["share"] = "nas2.local", "Music"
app.cfg["net"].update(host="nas2.local", share="Main")   # the main NAS on the same server
N.write_auth("main", "pw0")
key = app.auth_key()
assert N.read_auth(key=key) == ("", "")                  # a new share starts with no login, not the main one
N.write_auth("bob", "pw2", key)
app.save_cfg()                                           # djnet learns the extra (host, share)
assert N.read_auth() == ("main", "pw0") and N.read_auth(key=key) == ("bob", "pw2")
assert N.read_auth("nas2.local", "Main") == ("main", "pw0")        # the main NAS keeps its login
assert N.read_auth("nas2.local", "Music") == ("bob", "pw2")        # copies and streams of the extra share
assert N._base("nas2.local", "Main")[-1] == os.environ["CZDJ_NET_AUTH"]
assert N._base("nas2.local", "Music")[-1].endswith("czdj-nas-" + key + ".auth")
assert N.stream_cmd("nas2.local", "Music", "a.mp3", key)[N.stream_cmd("nas2.local", "Music", "a.mp3", key).index("-A") + 1] \
    .endswith(key + ".auth")
assert app.auth_arg() == [key]
assert mod.nas_keep_path(app.net, "a/b.mp3") != mod.nas_keep_path(app.cfg["net"], "a/b.mp3")
app.menu_back("Network")                             # Back from the Network page
assert app.loc_ui == "list" and app.net_sel is None and locs[1]["name"] == "Music", locs
shot("loc_list")
# an extra share left empty is not kept
app.loc_i = app.loc_rows().index("+ Add NAS share")
keys("enter")
app.menu_back("Network")
assert len(locs) == 2
# library row for the share, and entering it switches the NAS
e = lib_list()
assert ("Music", "nas2") in e, e
app.mode = "lib"
opened = []
app.net_open = lambda path, start=False: opened.append(path)
app.sel = e.index(("Music", "nas2"))
app.lib_key("enter")
assert app.net_sel == 1 and opened == [""] and app.net["host"] == "nas2.local"
app.save_cfg()
import json                                             # noqa: E402
saved = json.load(open(os.environ["CZDJ_CFG"]))
assert saved["net_sel"] == 1 and len(saved["locations"]) == 2
app.net_switch(None)
assert app.net is app.cfg["net"]

# remove: d twice
app.mode = "menu"
app.loc_open()
app.loc_i = 1
keys("d")
assert len(locs) == 2
keys("d")
assert [x["name"] for x in locs] == ["Music"]
# removing the share drops its login file
app.loc_i = 1
keys("d")
keys("d")
assert locs == [] and not os.path.exists(N.auth_path(key=key))

# a share left half way (esc out of the whole menu from its Network page) is tidied, and Network's back
# from the main menu goes to the main menu
app.mode = "menu"
app.loc_open()
app.loc_i = app.loc_rows().index("+ Add NAS share")
keys("enter")
assert app.loc_ret == "list" and len(locs) == 1
app.set_mode("decks")
assert app.loc_ret is None and locs == [] and app.net_sel is None and app.loc_ui is None
app.set_mode("menu")
app.menu, app.menu_i = mod.NETMENU, 0
app.menu_back("Network")
assert app.menu is mod.MENU and app.loc_ui is None
# a share the same as the main NAS is not kept
app.loc_open()
app.loc_i = app.loc_rows().index("+ Add NAS share")
keys("enter")
app.net["host"], app.net["share"] = "nas2.local", "Main"
app.menu_back("Network")
assert locs == []
# Ext again for the wizard below
locs.append({"kind": "dir", "path": os.path.abspath(EXT), "name": "Ext"})

# the wizard, run again later from the locations page: locations, then the output, then the library
app.wiz = False
app.loc_open()
assert app.loc_rows()[-2:] == ["Run setup wizard", "Done"]
app.loc_i = app.loc_rows().index("Run setup wizard")
keys("enter")
assert app.wiz and app.loc_ui == "list" and app.loc_rows()[-1] == "Next: sound output"
shot("wiz1")
app.loc_i = app.loc_rows().index("Next: sound output")
keys("enter")
assert app.loc_ui == "out"
app.aud_devs = [{"key": "alsa_output.speaker", "label": "Speaker", "kind": "builtin"},
                {"key": "bt:Boom", "label": "Boom", "kind": "bt"}]
app.aud_refresh = lambda *a, **k: None
app.aud_t = 1e18
rows = app.loc_rows()
assert rows[-2:] == ["Pair a Bluetooth speaker", "Finish"]
app.loc_i = 1
keys("enter")
assert app.aud["master"] == "bt:Boom"
shot("wiz2")
app.bt_status_start = lambda *a, **k: None
app.bt_scan_start = lambda *a, **k: None
app.loc_i = rows.index("Pair a Bluetooth speaker")
keys("enter")
assert app.menu is mod.BTMENU and app.loc_ui is None
app.menu_back("Bluetooth audio")
assert app.loc_ui == "out"
app.loc_i = app.loc_rows().index("Finish")
keys("enter")
assert app.mode == "lib" and not app.wiz and app.loc_ui is None
print("loc_test: OK")
