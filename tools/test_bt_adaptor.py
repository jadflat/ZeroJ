"""PC tests for the BT adaptor preference and the explicit audio outputs (0.8.7).

Run from a stage that holds czdj.py and bin/djeng.dll (and the other modules):
    python -B tools/test_bt_adaptor.py
"""
import os, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
APP = HERE if os.path.exists(os.path.join(HERE, "czdj.py")) else os.path.join(os.path.dirname(HERE), "src", "app")
sys.path.insert(0, APP)
import czdj as Z

TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


class Fake:
    pass


def makes(adapter="", radio=None, master="auto", phones="auto"):
    f = Fake()
    f.cfg = {"bt_adapter": adapter, "bt_radio": dict(radio or {}), "bt_pinned": []}
    f.aud = {"master": master, "phones": phones, "names": {}}
    f.cfg_dirty = 0.0
    f.bt = {"devs": [], "routed": "", "status": {}, "busy_route": False, "prev": ""}
    f.place_busy = f.bt_busy = f.fix_busy = False
    f.bt_run = None
    f.radio = {"list": None, "cur": "", "busy": False, "poll": 0.0, "msg": ""}
    f.toasts = []
    f.place_of = lambda x: Z.App.place_of(f, x)
    f.radio_exclusive = lambda a, ads, run: Z.App.radio_exclusive(f, a, ads, run)
    f.radio_off_mark = lambda kind, off: Z.App.radio_off_mark(f, kind, off)
    f.menu_key_name = lambda menu=None: Z.App.menu_key_name(f, menu)
    f.menu_remember = lambda menu=None, i=None: Z.App.menu_remember(f, menu, i)
    f.pick_menu, f.pick = [], None
    f.pw = None
    return f


@test
def place_of_uses_saved_choice_then_preferred():
    f = makes()
    assert Z.App.place_of(f, "master") == "auto"
    f.cfg["bt_adapter"] = "usb"
    assert Z.App.place_of(f, "master") == "adaptor"
    f.cfg["bt_adapter"] = "internal"
    assert Z.App.place_of(f, "phones") == "builtin"
    f.cfg["bt_radio"] = {"master": "adaptor"}
    assert Z.App.place_of(f, "master") == "adaptor"
    f.cfg["bt_radio"] = {"master": "auto"}       # an old Auto is not an explicit choice
    f.cfg["bt_adapter"] = "usb2"
    assert Z.App.place_of(f, "master") == "adaptor"


@test
def aud_migrate_resolves_auto_once():
    f = makes()
    old = Z.default_sink, Z.sinks
    Z.default_sink = lambda: "alsa_output.builtin"
    Z.sinks = lambda: ("alsa_output.builtin", "alsa_output.usb")
    try:
        Z.App.aud_migrate(f)
    finally:
        Z.default_sink, Z.sinks = old
    assert f.aud["master"] == "alsa_output.builtin", f.aud
    assert f.aud["phones"] == "alsa_output.usb", f.aud
    assert f.cfg_dirty > 0
    f.cfg_dirty = 0
    Z.App.aud_migrate(f)
    assert f.cfg_dirty == 0, "migrated twice"


@test
def aud_migrate_maps_a_bluetooth_default_to_the_speaker_key():
    f = makes()
    f.cfg["bt_speaker_name"] = "LE_JBL Xtreme"
    old = Z.default_sink, Z.sinks, Z.BT.builtin_sink
    Z.default_sink = lambda: "bluez_output.B8_D5_0B_D2_78_C4.1"
    Z.sinks = lambda: (None, None)
    Z.BT.builtin_sink = lambda: "alsa_output.builtin"
    try:
        Z.App.aud_migrate(f)
    finally:
        Z.default_sink, Z.sinks, Z.BT.builtin_sink = old
    assert f.aud["master"] == "bt:JBL Xtreme", f.aud["master"]

    f = makes()
    Z.default_sink, Z.sinks, Z.BT.builtin_sink = (
        lambda: "bluez_output.B8_D5_0B_D2_78_C4.1", lambda: (None, None), lambda: "alsa_output.builtin")
    try:
        Z.App.aud_migrate(f)
    finally:
        Z.default_sink, Z.sinks, Z.BT.builtin_sink = old
    assert f.aud["master"] == "alsa_output.builtin", "an unknown speaker should fall back, not pin a node name"


@test
def aud_migrate_without_a_sink_keeps_auto():
    f = makes()
    old = Z.default_sink, Z.sinks, Z.BT.builtin_sink
    Z.default_sink = lambda: None
    Z.sinks = lambda: (None, None)
    Z.BT.builtin_sink = lambda: None
    try:
        Z.App.aud_migrate(f)
    finally:
        Z.default_sink, Z.sinks, Z.BT.builtin_sink = old
    assert f.aud["master"] == "auto", "master lost its fallback"
    assert f.aud["phones"] == "off", f.aud


@test
def place_put_falls_back_when_the_radio_is_gone():
    f = makes()
    old = Z.bt_place
    calls = []

    def fake(name, want, run=None, connect=True):
        calls.append(want)
        if want == "adaptor":
            return False, "USB adaptor not found"
        return True, name + " on Internal"
    Z.bt_place = fake
    try:
        ok, msg = Z.App.place_put(f, "JBL", "adaptor", None, connect=False)
        assert ok and "USB unavailable" in msg, (ok, msg)
        assert calls == ["adaptor", "builtin"], calls

        calls.clear()
        Z.bt_place = lambda name, want, run=None, connect=True: (False, Z.BT_BACK)
        ok, msg = Z.App.place_put(f, "JBL", "adaptor", None)
        assert not ok and calls == [] and msg == Z.BT_BACK
    finally:
        Z.bt_place = old


@test
def place_release_clears_that_output_only():
    f = makes(radio={"master": "builtin", "phones": "adaptor"},
              master="bt:JBL", phones="off")
    f.bt["devs"] = [{"mac": "AA:BB", "name": "JBL"}]
    assert Z.App.place_release(f, "AA:BB")
    assert f.cfg["bt_radio"] == {"phones": "adaptor"}, f.cfg["bt_radio"]
    assert not Z.App.place_release(f, "AA:BB")


def wait_radio(f, secs=5):
    end = time.time() + secs
    while f.radio["busy"] and time.time() < end:
        time.sleep(0.01)
    assert not f.radio["busy"], "radio job did not finish"


@test
def adaptor_list_and_preference_label():
    f = makes(adapter="usb")
    f.radio["list"] = [dict(key="internal", label="Internal"), dict(key="usb", label="USB")]
    f.radio["cur"] = "internal"
    assert Z.App.radio_label(f) == "Internal in use, USB preferred", Z.App.radio_label(f)
    f.radio["cur"] = "usb"
    assert Z.App.radio_label(f) == "USB in use", Z.App.radio_label(f)
    f.cfg["bt_adapter"] = "usb2"             # saved, but this radio is not here
    assert Z.App.radio_label(f) == "USB in use", Z.App.radio_label(f)
    f.cfg["bt_adapter"] = ""
    assert Z.App.radio_label(f) == "USB in use", Z.App.radio_label(f)
    f.radio["list"] = [dict(key="internal", label="Internal")]
    f.radio["cur"] = "internal"
    assert Z.App.radio_label(f) == "Internal in use (only one)", Z.App.radio_label(f)


@test
def radio_rows_toggle_power_and_preference():
    import json
    f = makes(adapter="internal")
    f.bt_status_start = lambda force=False: None
    f.aud_refresh = lambda force=False: None
    f.toast = lambda msg, secs: f.toasts.append(msg)
    objs = json.loads(bluez_json())["data"][0]
    sets = []
    old = Z.BT._set, Z.BT.bluez, Z.BT._bus, Z.BT.SPEAKER, Z.bt_look
    Z.BT.SPEAKER = ""
    Z.BT.bluez = lambda: (objs, "")
    Z.BT._bus = lambda hci: "usb" if hci == "hci1" else "serial"
    Z.BT._set = lambda path, iface, prop, on: (sets.append((path, prop, on)) or (True, ""))
    try:
        Z.App.radio_toggle(f, "usb", prefer=True)
        wait_radio(f)
        assert f.cfg["bt_adapter"] == "usb", f.cfg["bt_adapter"]
        assert sets == [("/org/bluez/hci0", "Powered", False)], \
            "the other radio should turn off: " + repr(sets)
        assert "off" in f.radio["msg"], f.radio["msg"]

        # the speaker is paired only on the other radio: it must stay on
        sets.clear()
        f.cfg["bt_speaker_name"] = "JBL"
        Z.bt_look = lambda *a, **k: ("/org/bluez/hci1", "",
                                    {"/org/bluez/hci0/dev_X": {"Adapter": "/org/bluez/hci0", "Paired": True}})
        Z.App.radio_toggle(f, "usb", prefer=True)
        wait_radio(f)
        assert sets == [], "the only radio with the speaker was turned off: " + repr(sets)
        assert "stays on" in f.radio["msg"], f.radio["msg"]

        # turning the preferred one off moves the preference to the radio left on
        sets.clear()
        f.cfg["bt_speaker_name"] = ""
        Z.App.radio_toggle(f, "usb")
        wait_radio(f)
        assert sets == [("/org/bluez/hci1", "Powered", False)], sets
        assert f.cfg["bt_adapter"] == "internal", "preference did not move to the radio left on"
    finally:
        Z.BT._set, Z.BT.bluez, Z.BT._bus, Z.BT.SPEAKER, Z.bt_look = old


@test
def bt_current_prefers_the_saved_radio_and_falls_back():
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        for hci, bus in (("hci0", "serial"), ("hci1", "usb")):
            os.makedirs(os.path.join(td, hci, "device"))
            with open(os.path.join(td, hci, "device", "subsystem"), "w") as h:
                h.write(bus)
        old_sys, old_ad = Z.BT.SYS, Z.BT.ADAPTER
        Z.BT.SYS = td
        try:
            objs = {"/org/bluez/hci0": {Z.BT.ADAPTER_IF: {"Address": "AA:00", "Powered": True}},
                    "/org/bluez/hci1": {Z.BT.ADAPTER_IF: {"Address": "BB:00", "Powered": True}}}
            ads = Z.BT.adapters(objs)
            assert [a["key"] for a in ads] == ["internal", "usb"], ads
            Z.BT.ADAPTER = "usb"
            assert Z.BT.current(objs, ads)["key"] == "usb"
            Z.BT.ADAPTER = "internal"
            assert Z.BT.current(objs, ads)["key"] == "internal"
            Z.BT.ADAPTER = "usb2"                # saved, but not here now
            assert Z.BT.current(objs, ads)["key"] == "usb", "no fallback for a missing radio"
        finally:
            Z.BT.SYS, Z.BT.ADAPTER = old_sys, old_ad


class R:
    def __init__(self, out="", rc=0):
        self.stdout, self.returncode, self.stderr = out, rc, ""


def bluez_json(blocked_other=False, powered=True):
    def v(x):
        return {"type": "x", "data": x}
    objs = {
        "/org/bluez/hci0": {"org.bluez.Adapter1": {"Address": v("AA:00:00:00:00:01"), "Powered": v(True)}},
        "/org/bluez/hci1": {"org.bluez.Adapter1": {"Address": v("AA:00:00:00:00:02"), "Powered": v(powered)}},
        "/org/bluez/hci0/dev_B8_D5_0B_D2_78_C4": {"org.bluez.Device1": {
            "Address": v("B8:D5:0B:D2:78:C4"), "Alias": v("JBL Xtreme"),
            "Adapter": v("/org/bluez/hci0"), "Paired": v(True), "Connected": v(False),
            "Blocked": v(blocked_other), "Trusted": v(True), "Class": v(0x240414),
            "UUIDs": v(["0000110b-0000-1000-8000-00805f9b34fb"])}},
        "/org/bluez/hci1/dev_B8_D5_0B_D2_78_C4": {"org.bluez.Device1": {
            "Address": v("B8:D5:0B:D2:78:C4"), "Alias": v("JBL Xtreme"),
            "Adapter": v("/org/bluez/hci1"), "Paired": v(True), "Connected": v(False),
            "Blocked": v(False), "Trusted": v(True), "Class": v(0x240414),
            "UUIDs": v(["0000110b-0000-1000-8000-00805f9b34fb"])}},
    }
    import json
    return json.dumps({"data": [objs]})


@test
def devices_toggle_preferred():
    f = makes()
    f.cfg.update(bt_speaker="", bt_speaker_name="")
    f.bt["devs"] = [dict(mac="AA:BB:CC:DD:EE:01", name="JBL"), dict(mac="AA:BB:CC:DD:EE:02", name="Other")]
    f.bt["i"] = 0
    f.use_speaker = lambda mac, name: Z.App.use_speaker(f, mac, name)
    f.bt_devices_refresh = lambda keep_msg=False: None
    old = Z.BT.SPEAKER
    Z.BT.SPEAKER = ""
    try:
        Z.App.bt_devices_key(f, "p")
        assert Z.BT.SPEAKER == "AA:BB:CC:DD:EE:01", Z.BT.SPEAKER
        assert f.cfg["bt_speaker"] == "AA:BB:CC:DD:EE:01" and f.cfg["bt_speaker_name"] == "JBL"
        assert "Preferred" in f.bt["msg"], f.bt["msg"]
        Z.App.bt_devices_key(f, "p")
        assert Z.BT.SPEAKER == "" and f.cfg["bt_speaker"] == "", "second p did not clear it"
        assert "cleared" in f.bt["msg"], f.bt["msg"]
    finally:
        Z.BT.SPEAKER = old


DONE_TOASTS = ("Bluetooth audio fixed", "Bluetooth fix failed")


@test
def bt_fix_stops_bluealsa_unblocks_and_restarts():
    f = makes()
    f.fix_busy = f.place_busy = f.reset_busy = False
    f.aud_due, f.bt_born, f.bt_next = 0.0, 1.0, 15.0
    f.toasts = []
    f.toast = lambda msg, secs: f.toasts.append(msg)
    f.bt_status_start = lambda force=False: None
    calls = []

    def run(cmd, **kw):
        calls.append((cmd, kw))
        if cmd[:1] == ["sudo"] or cmd[:2] == ["systemctl", "--user"] or "set-property" in cmd:
            return R("", 0)
        return R("", 1)
    f.bt_run = run
    f.aud["master"] = "bt:JBL Xtreme"
    objs = {"/org/bluez/hci1/dev_AA": {"org.bluez.Device1": {"Paired": True, "Blocked": True}},
            "/org/bluez/hci1/dev_BB": {"org.bluez.Device1": {"Paired": False, "Blocked": True}}}
    old = Z.BT.bluez
    Z.BT.bluez = lambda: (objs, "")
    reconnected = []
    old_rec = Z.bt_reconnect
    Z.bt_reconnect = lambda names, run=None, held=(), stop=None: (reconnected.append(sorted(names)) or ["JBL Xtreme"])
    try:
        assert Z.App.bt_fix(f)
        end = time.time() + 5
        while time.time() < end and not (f.toasts and f.toasts[-1] in DONE_TOASTS):
            time.sleep(0.01)                # fix_busy clears just before the last toast
    finally:
        Z.BT.bluez = old
        Z.bt_reconnect = old_rec
    assert reconnected == [["JBL Xtreme"]], reconnected
    assert f.radio["list"] is None, "the radio list was not cleared for a fresh read"
    assert f.toasts[-1] == "Bluetooth audio fixed", f.toasts[-1]     # ux81: short toast, details logged
    assert not f.fix_busy, "the job did not finish"
    assert any(c[0][:2] == ["sudo", "-n"] for c in calls), "sudo should never wait for a password"
    sudo = [c for c in calls if c[0][:1] == ["sudo"]][0]
    assert "input" not in sudo[1] and not any("pi" == x for x in sudo[0]), "a password is still handled"
    sets = [c for c in calls if "set-property" in c[0]]
    assert len(sets) == 1 and any("dev_AA" in x for x in sets[0][0]), \
        "only the paired, blocked device is unblocked: " + repr([c[0] for c in sets])
    assert any(c[0][:3] == ["systemctl", "--user", "restart"] for c in calls), "WirePlumber not restarted"
    assert f.aud_due > 0 and f.bt_born is None, "output and reconnect were not re-armed"


@test
def bt_fix_never_asks_for_a_password():
    """0.8.89 store: no password dialog; when sudo wants one the fix says it failed"""
    f = makes()
    f.fix_busy = f.place_busy = f.reset_busy = False
    f.aud_due, f.bt_born, f.bt_next = 0.0, 1.0, 15.0
    f.toast = lambda msg, secs: f.toasts.append(msg)
    f.bt_status_start = lambda force=False: None
    f.aud_refresh = lambda force=False: None
    f.bt_run = lambda cmd, **kw: R("sudo: a password is required", 1) if cmd[:1] == ["sudo"] else R("", 1)
    old = Z.BT.bluez
    Z.BT.bluez = lambda: ({}, "")
    try:
        assert Z.App.bt_fix(f)
        end = time.time() + 5
        while time.time() < end and not (f.toasts and f.toasts[-1] in DONE_TOASTS):
            time.sleep(0.01)                # fix_busy clears just before the last toast
    finally:
        Z.BT.bluez = old
    assert f.pw is None, "a password dialog was opened"
    assert not f.fix_busy, "the job did not finish"
    assert f.toasts[-1] == "Bluetooth fix failed", f.toasts[-1]


@test
def ask_dialog_runs_the_chosen_repair():
    f = makes()
    called = []
    f.bt_fix = lambda: called.append("fix")
    f.reset_devices = lambda: called.append("reset")
    f.ask, f.ask_what = 1, "fix"
    Z.App.ask_key(f, "enter")
    assert called == ["fix"] and f.ask is None, (called, f.ask)
    f.ask, f.ask_what = 1, "reset"
    Z.App.ask_key(f, "y")
    assert called == ["fix", "reset"], called


@test
def bt_place_never_blocks_for_a_dead_radio():
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if "GetManagedObjects" in cmd:
            return R(bluez_json())
        if "set-property" in cmd and "org.bluez.Adapter1" in cmd and "Powered" in cmd:
            return R("", 1)                 # this radio will not power on
        return R()
    ok, msg = Z.bt_place("JBL Xtreme", "adaptor", run, connect=False, usb=lambda hci: hci == "hci1")
    assert not ok and msg == "USB adaptor will not power on", (ok, msg)
    sets = [c for c in calls if "set-property" in c]
    assert len(sets) == 1, "it changed a device on a dead radio: " + repr(sets)


@test
def bt_place_uses_the_wanted_radio():
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if "GetManagedObjects" in cmd:
            return R(bluez_json(blocked_other=False))
        return R()
    ok, msg = Z.bt_place("JBL Xtreme", "adaptor", run, connect=False, usb=lambda hci: hci == "hci1")
    assert ok and msg == "JBL Xtreme on USB", (ok, msg)
    dev = [c for c in calls if "set-property" in c and any("dev_" in x for x in c)]
    assert any("/org/bluez/hci0/dev_B8_D5_0B_D2_78_C4" in c and "Blocked" in c for c in dev), \
        "the other radio was not blocked"
    assert not any("/org/bluez/hci1/dev_B8_D5_0B_D2_78_C4" in c for c in dev), \
        "the wanted entry should already be usable"


@test
def menu_position_is_remembered_per_menu():
    f = makes()
    f.menu_mem = {}
    f.menu, f.menu_i = Z.MENU, 2
    Z.App.menu_go(f, Z.GROUPS["Display"])        # first visit: top
    assert f.menu is Z.GROUPS["Display"] and f.menu_i == 0
    f.menu_i = 1
    Z.App.menu_back(f, "Display")
    assert f.menu is Z.MENU and f.menu_i == Z.MENU.index("Display"), (f.menu_i,)
    Z.App.menu_go(f, Z.GROUPS["Display"])        # the group reopens where it was
    assert f.menu_i == 1, "the group lost its row"
    # and the rows are saved in the cfg, so the next session reopens there
    assert f.cfg.get("menu_pos") == {"main": Z.MENU.index("Display"), "group:Display": 1}, f.cfg.get("menu_pos")


@test
def colour_picker_scrolls_then_applies_once():
    f = makes()
    f.menu_mem = {}
    f.menu, f.menu_i = Z.GROUPS["Display"], Z.GROUPS["Display"].index("Artist colour")
    f.cfg["artist_c"] = 0
    f.cols, f.wpal, f.view, f.decks = [0], 0, 0, []
    f.applied = []
    f.set_colours = lambda: f.applied.append(1)
    f.make_bg = lambda: None
    f.set_wave_cols = lambda: None
    f.menu_back = lambda name: Z.App.menu_back(f, name)
    f.menu_go = lambda menu, i=0: Z.App.menu_go(f, menu, i)
    Z.App.picker_open(f, ["Default", "White", "Amber"], "Artist colour",
                      lambda: f.cfg.get("artist_c", 0), lambda i: f.cfg.__setitem__("artist_c", i))
    assert f.menu is f.pick_menu
    Z.App.picker_key(f, "right")                # scrolling changes nothing yet
    assert f.menu_i == 1 and f.cfg["artist_c"] == 0, (f.menu_i, f.cfg)
    Z.App.picker_key(f, "enter")                # one apply
    assert f.cfg["artist_c"] == 1, f.cfg
    assert f.menu is Z.GROUPS["Display"] and f.menu[f.menu_i] == "Artist colour", (f.menu, f.menu_i)
    Z.App.picker_open(f, ["Default", "White", "Amber"], "Artist colour",
                      lambda: f.cfg.get("artist_c", 0), lambda i: f.cfg.__setitem__("artist_c", i))
    Z.App.picker_key(f, "esc")                  # cancel keeps it
    assert f.cfg["artist_c"] == 1 and f.menu is Z.GROUPS["Display"], (f.cfg, f.menu)

    # the same picker for any other list-valued setting
    f.menu, f.menu_i = Z.GROUPS["Display"], Z.GROUPS["Display"].index("Colours")
    Z.App.picker_open(f, ["Default", "Amber"], "Colours",
                      lambda: f.cols[0], lambda i: f.cols.__setitem__(0, i))
    f.menu_i = 1
    Z.App.picker_key(f, "enter")
    assert f.cols == [1], f.cols


@test
def pick_spec_covers_a_plain_setting():
    f = makes()
    f.range_i = 1
    labels, get, set_ = Z.App.pick_spec(f, "Tempo range")
    assert get() == 1 and labels[0].startswith("\u00b1"), (get(), labels)
    set_(2)
    assert f.range_i == 2


@test
def separate_colour_overrides():
    f = makes()
    f.look, f.view, f.cols = 0, 0, [0]
    f.cfg.update(artist_c=3, track_c=4, cdj_c=5)
    old = Z.ARTIST_C, Z.ART_PINK, Z.HDR_C, Z.SEG_ON
    try:
        Z.App.set_colours(f)
        assert Z.ARTIST_C == Z.COLOUR_CHOICES[3][1], Z.ARTIST_C
        assert Z.ART_PINK == Z.COLOUR_CHOICES[3][1], "the Wide header artist did not follow"
        assert Z.HDR_C == Z.COLOUR_CHOICES[4][1], Z.HDR_C
        assert Z.SEG_ON == Z.COLOUR_CHOICES[5][1], Z.SEG_ON
        f.cfg.update(artist_c=0, track_c=0, cdj_c=0)
        Z.App.set_colours(f)
        assert Z.ARTIST_C != Z.COLOUR_CHOICES[3][1], "Default should follow the theme again"
        assert Z.ART_PINK == Z.ART_PINK_BASE, "a chosen artist colour stuck after Default"
    finally:
        Z.ARTIST_C, Z.ART_PINK, Z.HDR_C, Z.SEG_ON = old


@test
def controller_decks_told_apart_by_channel():
    assert Z.cl_key(0x91, 0x00) != Z.cl_key(0x90, 0x00)      # Mixtrack Go: B PLAY is A PLAY on channel 2
    assert Z.cl_key(0x83, 0x0B) == Z.cl_key(0x93, 0x0B)      # note off = note on
    assert Z.cl_key(0xE5, 0x01) == (0xE5, 0)                # bend: no data in the key
    both = {(0x90, 0): "play0", (0x91, 0): "play1"}
    assert Z.cl_find(both, 0x90, 0) == "play0" and Z.cl_find(both, 0x81, 0) == "play1"
    assert Z.cl_find(both, 0x95, 0) is None                 # two candidates: no guess
    one = {(0x90, 0): "play0", (0x91, 1): "cue1"}
    assert Z.cl_find(one, 0x91, 0) is None                  # a B button not learned is not A's
    assert Z.cl_find(one, 0x95, 0) == "play0"               # an unused channel: the only match


def wizard(prof=None, go=True, ui="setup"):
    """the Set up controller page on a fake app, with a clock of its own -> (app, send, wait)"""
    f = Z.App.__new__(Z.App)
    f.cfg, f.said, f.cfg_dirty = {}, [], 0.0
    f.toast = lambda t, *a, **k: f.said.append(t)
    f.ctl = Fake()
    f.ctl.fd, f.ctl.card, f.ctl.go, f.ctl.ddj = 1, (2, "Go"), go, False
    f.ctl.lprof, f.ctl.lmap, f.ctl.cname = prof, None, "X"
    f.ctl.load_prof = lambda: None
    f.ctl.prof_now = lambda: Z.Ctl.prof_now(f.ctl)
    f.clock = 100.0
    f.cl = None
    f.cl_open(ui)

    def at(fn, *a):
        real = Z.time.monotonic
        Z.time.monotonic = lambda: f.clock
        try:
            fn(*a)
        finally:
            Z.time.monotonic = real

    def wait(t):
        for _ in range(round(t / 0.1)):
            f.clock += 0.1
            if f.cl is not None:
                at(f.cl_tick, f.clock)

    def send(*msgs):
        for m in msgs:
            at(f.cl_midi, *m)
            f.clock += 0.02
    return f, send, wait


def asked(f):
    return Z.CL_IDS[f.cl["i"]] if f.cl and f.cl["ui"] == "setup" else None


@test
def setup_learns_a_mixtrack_go():
    f, send, wait = wizard()

    def press(st, n):
        send((st, n, 127))
        wait(0.7)
        send((st & 0x8F, n, 0))
        wait(0.6)

    def sweep(st, n, vals):
        send(*[(st, n, v) for v in vals])
        wait(1.6)
    up = (60, 90, 127)
    assert asked(f) == "play0"
    press(0x90, 0x00)
    press(0x90, 0x01)
    assert asked(f) == "sync0"
    press(0x90, 0x00)                                       # PLAY again: refused, and it says why
    assert asked(f) == "sync0" and "A PLAY already" in f.cl["msg"], f.cl["msg"]
    press(0x90, 0x02)
    assert asked(f) == "shift0"
    send((0x90, 0x20, 127), (0x80, 0x20, 0))                # SHIFT tapped: not enough
    assert asked(f) == "shift0" and "longer" in f.cl["msg"]
    press(0x90, 0x20)                                       # 32 above PLAY: not PLAY's low half
    assert asked(f) == "pfl0"
    press(0x90, 0x1B)
    send((0x90, 0x50, 127), (0xB0, 0x06, 1), (0xB0, 0x06, 1), (0xB0, 0x06, 2))
    wait(0.6)
    assert f.cl["map"]["jog0"] == [0xB0, 0x06, "r2", 0] and asked(f) == "touch0"
    press(0x90, 0x50)
    sweep(0xB0, 0x16, (0, 20, 60))                          # not to the end: it waits
    assert asked(f) == "vol0" and "all the way" in f.cl["msg"]
    sweep(0xB0, 0x16, up)
    assert f.cl["map"]["vol0"] == [0xB0, 0x16, "a", 0] and asked(f) == "hi0"
    f.cl_key("c"), f.cl_key("c"), f.cl_key("c"), f.cl_key("c")
    assert asked(f) == "tempo0"
    sweep(0xB0, 0x09, up)                                   # + is its high end: inverted, as in the built-in map
    assert f.cl["map"]["tempo0"] == Z._go_prof()["tempo0"]
    sweep(0xB0, 0x1A, (127, 60, 90, 127))                   # already at the end: away and back
    assert f.cl["map"]["filt0"] == [0xB0, 0x1A, "a", 0] and asked(f) == "fx10"
    f.cl_key("x")
    assert asked(f) == "hc10"
    f.cl_key("x"), f.cl_key("x")
    assert asked(f) == "play1"
    press(0x91, 0x00)                                       # deck B: the same numbers on channel 2
    want = {k: v for k, v in Z._go_prof().items() if k[-1] in "01"}
    assert f.cl["map"] == want, (f.cl["map"], want)
    assert asked(f) == "xf"                                 # and nothing deck A hasn't got is asked for
    sweep(0xBF, 0x08, up)
    send(*[(0xBF, 0x00, 127)] * 3)
    wait(0.6)
    assert f.cl["map"]["brw"][3] == 1                       # turned clockwise, counts down: inverted
    f.cl_key("c"), f.cl_key("c"), f.cl_key("c")
    assert asked(f) == "mst"
    sweep(0xBF, 0x0A, (90, 50, 0))
    assert f.cl["ui"] == "check" and f.cfg["ctl_prof"]["Go"]["mst"] == [0xBF, 0x0A, "a", 1]


@test
def a_pause_at_the_wrong_end_is_not_learned():
    f, send, wait = wizard(None)
    while asked(f) != "vol0":
        f.cl_key("c")
    send(*[(0xB0, 0x16, v) for v in (127, 60, 0)])          # on its way: down first
    wait(0.8)
    assert asked(f) == "vol0" and "stay there" in f.cl["msg"], f.cl["msg"]
    send(*[(0xB0, 0x16, v) for v in (60, 127)])             # then to the end asked for
    wait(0.8)
    assert f.cl["map"]["vol0"] == [0xB0, 0x16, "a", 0] and asked(f) != "vol0"
    fid = asked(f)
    wait(0.5)
    send(*[(0xB0, 0x17, v) for v in (0, 60, 127)])          # straight from the other end: it only takes longer
    wait(0.8)
    assert asked(f) == fid
    wait(1.0)
    assert f.cl["map"][fid] == [0xB0, 0x17, "a", 0] and asked(f) != fid


@test
def setup_keeps_the_map_it_starts_from():
    old = Z._go_prof()
    f, send, wait = wizard(old)
    f.cl_key("c")
    f.cl_key("esc")
    assert f.cl is None and f.cfg == {}                     # nothing learned: nothing saved
    f, send, wait = wizard(old)
    send((0x90, 0x33, 127))
    f.cl_key("esc")
    assert f.cfg["ctl_prof"]["Go"] == dict(old, play0=[0x90, 0x33, "n", 0])
    f, send, wait = wizard(old)
    send((0x90, 0x33, 127))
    wait(0.6)
    f.cl_key("z")                                           # back: the same control may be given again
    assert asked(f) == "play0"
    send((0x90, 0x33, 127))
    assert asked(f) == "cue0"


@test
def setup_keeps_a_kept_control_from_being_taken():
    f, send, wait = wizard(Z._go_prof())
    f.cl_key("c")                                           # A PLAY kept
    send((0x90, 0x00, 127))                                 # and pressed again at A CUE
    assert asked(f) == "cue0" and f.cl["map"]["play0"][:2] == [0x90, 0] and "A PLAY already" in f.cl["msg"]


@test
def setup_saves_a_control_learned_then_gone_back_to():
    f, send, wait = wizard(None)
    send((0x90, 0x33, 127))
    wait(0.6)
    f.cl_key("z")
    f.cl_key("esc")
    assert f.cfg["ctl_prof"]["Go"] == {"play0": [0x90, 0x33, "n", 0]}, f.cfg


@test
def setup_never_takes_a_knobs_low_half():
    f, send, wait = wizard(None, go=False)
    f.cl["i"] = Z.CL_IDS.index("vol0")                      # the low half is heard first
    send((0xB0, 0x33, 20), (0xB0, 0x13, 10), (0xB0, 0x33, 90), (0xB0, 0x13, 127), (0xB0, 0x33, 127))
    wait(1.6)
    assert f.cl["map"]["vol0"] == [0xB0, 0x13, "a", 0], f.cl["map"]
    f.cl["i"] = Z.CL_IDS.index("play0")
    send((0x90, 0x0B, 127))
    wait(0.6)
    f.cl["i"] = Z.CL_IDS.index("play1")
    send((0x91, 0x0B, 127))                                 # deck B filled in: its volume's low half too
    wait(0.6)
    assert f.cl["map"]["vol1"][:2] == [0xB1, 0x13]
    f.cl["i"] = Z.CL_IDS.index("xf")
    send((0xB1, 0x13, 10), (0xB1, 0x33, 0), (0xB1, 0x13, 127), (0xB1, 0x33, 127))
    wait(0.6)
    assert asked(f) == "xf" and "xf" not in f.cl["map"]


@test
def setup_says_what_to_do_with_a_fader_near_its_end():
    f, send, wait = wizard(None, go=False)
    f.cl["i"] = Z.CL_IDS.index("vol0")
    send((0xB0, 0x13, 110), (0xB0, 0x13, 127))
    wait(0.6)
    assert asked(f) == "vol0" and "middle and back" in f.cl["msg"]
    send((0xB0, 0x13, 60))
    wait(0.6)
    send((0xB0, 0x13, 127))
    wait(0.6)
    assert f.cl["map"]["vol0"] == [0xB0, 0x13, "a", 0]


@test
def edit_goes_back_to_the_built_in_map():
    f, send, wait = wizard(dict(Z._go_prof(), play0=[0x90, 0x33, "n", 0]), ui="edit")
    f.ctl.load_prof = lambda: setattr(f.ctl, "lprof", Z._go_prof())
    f.cl_key("enter")
    assert f.cfg["ctl_prof"] == {} and f.cl["map"] == Z._go_prof()
    f.cl["i"] = Z.CL_IDS.index("play0") + 1
    f.cl_key("enter")
    send((0x90, 0x34, 127))
    assert len(f.cfg["ctl_prof"]["Go"]) == 25               # the rest of the built-in map stays


@test
def ddj_sb2_keeps_the_rest_of_its_own_map():
    for ui in ("setup", "edit"):
        f, send, wait = wizard(None, go=False, ui="test")
        f.ctl.ddj = True
        f.cl_open(ui)
        assert len(f.cl["map"]) == len(Z.CL_IDS) - 1        # all but MASTER LEVEL, which sends nothing
        if ui == "edit":
            f.cl_key("enter")                               # the built-in map: the page has it again
            assert f.cfg["ctl_prof"] == {} and len(f.cl["map"]) == len(Z.CL_IDS) - 1
            f.cl["i"] = 1
            f.cl_key("enter")
        send((0x90, 0x70, 127))                             # A PLAY on another button
        if ui == "setup":
            f.cl_key("esc")
        m = f.cfg["ctl_prof"]["Go"]
        assert m["play0"] == [0x90, 0x70, "n", 0] and m["jog1"] == [0xB1, 0x21, "r64", 0]
        assert m["brw"] == [0xB6, 0x40, "r2", 0] and m["vol1"] == [0xB1, 0x13, "a", 0]
    f, send, wait = wizard(None, go=False, ui="test")
    f.ctl.ddj = True
    f.cl_open("setup")
    f.cl_key("esc")
    assert f.cl is None and "ctl_prof" not in f.cfg         # nothing learned: nothing saved


@test
def an_effect_chosen_after_fade_fx_is_at_full():
    app, c, _ = go_ctl()
    f = Z.App.__new__(Z.App)
    f.decks, f.ctl, f.cfg, f.fx_buttons, f.fx_last = app.decks, c, {}, [1, 2, 3], 0
    f.pop, f.fx_dirs = lambda *a, **k: None, lambda: None
    d = app.decks[0]
    d.name = "A"
    for choose in (lambda: f.fx_cycle(0), lambda: f.fxpick_key("enter")):
        f.fxpick = [0, 0, 7]
        d.c.fx, d.c.fx_k, d.c.fx_k_on = 0, 0.02, 1          # as FADE FX left it
        choose()
        assert d.c.fx and not d.c.fx_k_on


@test
def edit_learns_one_control():
    f, send, wait = wizard(Z._go_prof(), ui="edit")
    f.cl["i"] = Z.CL_IDS.index("gain0") + 1
    f.cl_key("enter")
    send((0xB0, 0x16, 60), (0xB0, 0x36, 5), (0xB0, 0x16, 0), (0xB0, 0x36, 90))     # with a low half
    wait(0.6)
    m = f.cfg["ctl_prof"]["Go"]
    assert m["gain0"] == [0xB0, 0x16, "a", 1] and "vol0" not in m and not f.cl["wait"]
    assert "was A VOLUME" in f.said[-1], f.said


@test
def deck_b_is_not_guessed_when_its_numbers_differ():
    m = {"play0": [0x90, 1, "n", 0], "cue0": [0x90, 2, "n", 0], "play1": [0x90, 9, "n", 0]}
    assert Z.cl_mirror(m, "play1") == [] and "cue1" not in m
    m["play1"] = [0x91, 1, "n", 0]
    m["lda"] = [0x91, 2, "n", 0]                            # that number has a job: left alone
    assert Z.cl_mirror(m, "play1") == [] and "cue1" not in m
    m = {"tempo0": [0xE0, 0, "p", 0], "filt0": [0xB0, 5, "a", 0], "tempo1": [0xE1, 0, "p", 0]}
    assert Z.cl_mirror(m, "tempo1") == []                   # pitch bends have no number to compare


@test
def mixtrack_go_mode_is_never_play():
    one = {(0x90, 0): "play0"}
    assert Z.cl_find(one, 0x94, 0) == "play0" and Z.cl_find(one, 0x94, 0, True) is None
    app, c, _ = go_ctl()
    app.play = lambda d: app.__dict__.setdefault("played", d)
    c.lprof, c.lmap = {"play0": [0x90, 0, "n", 0]}, one
    c.learned(0.0, 0x94, 0x00, 127)
    assert not hasattr(app, "played") and c.go_mode == [1, 0]


@test
def mixtrack_go_learned_pad_has_one_light():
    app, c, sent = go_ctl()
    c.card = (2, "Go")
    app.cfg["ctl_prof"] = {"Go": {"hc10": [0x94, 0x14, "n", 0]}}
    c.load_prof()
    app.decks[0].hot[0], c.go_mode[0] = 1.0, 2
    c.lights()
    sent.clear()
    c.lights()
    assert sent == [], sent


@test
def fade_fx_is_not_left_on_by_the_effect_list():
    app, c, _ = go_ctl()
    app.fxpick_open = lambda *a: None
    c.go_msg(0.0, 0x9F, 0x46, 127)
    app.eng.xf = 0.35
    c.fade_tick()
    c.fx_button(0, 1)                                       # held
    c.fade_tick()
    c.fx_button(0, 2)                                       # another pressed: the effect list
    app.eng.xf = 0.0
    c.fade_tick()
    assert app.decks[0].c.fx == 0


@test
def a_learned_master_level_knob():
    app = Fake()
    app.cfg = {}
    c = Z.Ctl(app)
    got = []
    c.go_main = lambda v: got.append(round(v, 2))
    c.lprof = {"mst": [0xB0, 0x0A, "a", 1]}
    c.lmap = {(0xB0, 0x0A): "mst"}
    c.learned(0.0, 0xB0, 0x0A, 127)
    c.learned(0.0, 0xB0, 0x0A, 0)
    assert got == [0.0, 1.0], got


@test
def learned_knob_uses_14bit_and_button_polarity():
    f = Fake()
    f.msb14 = {}
    sent = []
    f.ddj_handle = lambda now, st, d1, d2: sent.append((st, d1, d2))
    f.shift, f.go = [False, False], False
    f.lmap = {(0xB0, 0x13): "vol0", (0x90, 0x0B): "play0"}
    f.lprof = {"vol0": [0xB0, 0x13, "a", 0], "play0": [0x90, 0x0B, "n", 1]}
    old = Z.CL_BY_ID
    Z.CL_BY_ID = dict(old)
    Z.CL_BY_ID["vol0"] = ("vol0", "A VOLUME", "a", (0xB0, 0x13))
    Z.CL_BY_ID["play0"] = ("play0", "A PLAY", "b", (0x90, 0x0B))
    try:
        Z.Ctl.learned(f, 0.0, 0xB5, 0x13, 100)      # the knob's high half, on channel 6
        assert f.msb14["vol0"] == 100
        sent.clear()
        Z.Ctl.learned(f, 0.0, 0xB5, 0x33, 64)       # CC+32: its low half
        n = round((((100 << 7) | 64) / 16383.0) * 16383)
        assert sent[-2][2] == n >> 7 and sent[-1][2] == n & 0x7F, sent
        assert sent[-2][1] == 0x13 and sent[-1][1] == 0x33
        sent.clear()
        Z.Ctl.learned(f, 0.0, 0x92, 0x0B, 0)        # a button that sends 0 when pressed (inverted)
        assert sent == [(0x90, 0x0B, 0x7F)], sent
    finally:
        Z.CL_BY_ID = old


@test
def mixtrack_go_built_in_map():
    app, log = Fake(), []
    app.cfg = {}
    app.fxpick, app.mode, app.decks = None, "mix", [Fake(), Fake()]
    for d in app.decks:
        d.filt, d.eq = 0.0, [0.5, 0.5, 0.5]
    c = Z.Ctl(app)
    c.card, c.go = (2, "Go"), True
    c.load_prof()
    assert c.builtin and len(c.lmap) == len(c.lprof) == 25, (len(c.lmap), len(c.lprof))
    c.deck_button = lambda di, n, on: log.append(("btn", di, n, on))
    c.knob = lambda di, what, v: log.append(("knob", di, what, round(v, 2)))
    c.jog = lambda di, dl, top: log.append(("jog", di, dl))
    c.pad = lambda di, n: log.append(("pad", di, n))
    c.fx_button = lambda di, k, on=True: log.append(("fx", di, k, on))
    c.pop = lambda *a, **k: None
    app.mvol_step = lambda s: log.append(("mvol", s))

    def got(*m):
        log.clear()
        c.learned(0.0, *m)
        return list(log)
    assert got(0x90, 0x00, 127) == [("btn", 0, 0x0B, True)]
    assert got(0x91, 0x00, 127) == [("btn", 1, 0x0B, True)]
    assert got(0x91, 0x20, 127) == [("btn", 1, 0x3F, True)]      # MODE held = SHIFT
    assert got(0x91, 0x05, 0) == [("btn", 1, 0x0C, False)]       # SHIFT + CUE let go
    assert got(0x90, 0x54, 127) == [("btn", 0, 0x54, True)]
    assert got(0xB1, 0x2B, 127) == [("jog", 1, -1)]
    assert got(0xBF, 0x01, 1) == [("mvol", 1)]
    assert got(0xB0, 0x09, 127)[-1] == ("knob", 0, "tempo", 0.0) and got(0xB1, 0x09, 0)[-1] == ("knob", 1, "tempo", 1.0)
    app.save_cfg = lambda: log.append(("saved",))
    app.track_start = lambda d: log.append(("start", app.decks.index(d)))
    assert got(0x91, 0x05, 127) == [("start", 1)]                # SHIFT + CUE: the start of the track
    assert got(0xB1, 0x1A, 64)[-1][:3] == ("knob", 1, "filt")    # FILTER/LOW: filter first, as in its manual
    c.shift = [True, False]                                      # MODE held alone changes nothing
    assert got(0xB1, 0x1A, 127)[-1] == ("knob", 1, "filt", 1.0)
    assert got(0xB1, 0x3A, 64)[-1][:3] == ("knob", 1, "filt")    # a low half goes to the same function
    assert got(0xB0, 0x1A, 127)[-1] == ("knob", 0, "filt", 1.0)
    assert got(0x9F, 0x48, 127) == [("saved",)] and app.cfg["go_low0"] is True    # SHIFT + LOAD 1: low, kept
    c.shift = [False, False]
    assert got(0xB0, 0x1A, 120) == []                            # not at the bass's value yet
    assert got(0xB0, 0x1A, 60)[-1] == ("knob", 0, 0, 0.47)
    assert got(0xB1, 0x1A, 120)[-1][:3] == ("knob", 1, "filt")   # deck B keeps its own
    assert got(0x9F, 0x48, 0) == [] and app.cfg["go_low0"] is True
    got(0x9F, 0x48, 127)
    app.decks[0].filt = 0.98
    assert app.cfg["go_low0"] is False and got(0xB0, 0x1A, 126)[-1] == ("knob", 0, "filt", 0.99)
    assert got(0x95, 0x15, 127) == [("pad", 1, 0x01)]
    assert got(0x95, 0x1D, 127) == [("pad", 1, 0x09)]            # SHIFT + pad: clears
    got(0x95, 0x00, 127)
    assert got(0x95, 0x15, 127) == [("pad", 1, 0x11)]            # LOOPS, B only
    assert got(0x94, 0x15, 127) == [("pad", 0, 0x01)]
    got(0x95, 0x00, 127)
    assert got(0x95, 0x15, 127) == [("fx", 1, 2, True)] and got(0x95, 0x15, 0) == [("fx", 1, 2, False)]
    assert Z.go_text(0x94, 0x1F) == "SHIFT + A PAD 4"


@test
def mixtrack_go_light_show_is_stopped_on_connect():
    app, sent = Fake(), []
    app.cfg, app.aud, app.toast = {}, {"master": "auto", "phones": "auto"}, lambda *a, **k: None
    app.eng = Fake()
    app.eng.test = True
    c = Z.Ctl(app)
    c.send = lambda *b: sent.append(b)
    old = Z.ctl_card, Z.card_usb, Z.os.open, Z.CTL_AUDIO, getattr(Z.os, "O_NONBLOCK", None)
    Z.ctl_card, Z.CTL_AUDIO = lambda *a: (2, "Go"), False
    Z.os.open = lambda *a, **k: 99
    Z.os.O_NONBLOCK = old[4] or 0
    try:
        for usb, want in ((Z.GO_USB, [Z.GO_HELLO]), ("1234:5678", [])):
            sent.clear()
            c.fd, c.next_scan = -1, 0.0
            Z.card_usb = lambda n, u=usb: u
            c.scan(10.0)
            assert c.fd == 99 and sent == want, (usb, sent)
    finally:
        c.fd = -1
        Z.ctl_card, Z.card_usb, Z.os.open, Z.CTL_AUDIO = old[:4]
        if old[4] is None:
            del Z.os.O_NONBLOCK
    # its answer (as received 2026-12-21, serial number blanked) is no button press, whole or in two reads
    ans = bytes.fromhex("f07e00060200013f5b0019020003080000000000") + b"0" * 14 + b"\x00\xf7"
    for cut in range(len(ans) + 1):
        m1, buf, run = Z.ctl_msgs(ans[:cut], 0)
        m2, buf, run = Z.ctl_msgs(buf + ans[cut:] + b"\x90\x00\x7f", run)
        assert list(m1) + list(m2) == [(0x90, 0x00, 0x7F)], (cut, m1, m2)


def go_ctl():
    app, sent = Fake(), []
    app.cfg, app.save_cfg, app.auto, app.fx_buttons = {}, lambda: None, None, [1, 5, 9]
    app.fxpick, app.eng, app.decks = None, Fake(), [Fake(), Fake()]
    app.eng.xf = 0.0
    for d, n in zip(app.decks, "AB"):
        d.name, d.loaded, d.hot, d.loop, d.c = n, True, [None] * 8, None, Z.DjDeck()
        d.playing = d.preview = d.sync = d.pfl = False
        d.level = 0.0
    c = Z.Ctl(app)
    c.go, c.pop, c.send = True, lambda *a, **k: None, lambda *b: sent.append(b)
    return app, c, sent


@test
def mixtrack_go_mode_and_button_lights():
    app, c, sent = go_ctl()
    c.lights()
    assert (0x94, 1, 127) in sent and (0x95, 1, 127) in sent and (0x94, 2, 0) in sent
    for want in (2, 3, 1):
        sent.clear()
        c.go_msg(0.0, 0x95, 0x00, 127)
        c.lights()
        assert [b[1] for b in sent if b[0] == 0x95 and b[1] in (1, 2, 3, 4) and b[2]] == [want], sent
        assert not [b for b in sent if b[0] == 0x94]             # the other deck's stay
    sent.clear()
    for v in (127, 0):
        assert c.go_msg(0.0, 0x91, 0x48, v)
        c.lights()
    assert sent == [(0x91, 0x48, 127), (0x91, 0x48, 0)], sent
    sent.clear()
    c.go_msg(0.0, 0x9F, 0x46, 127)
    c.go_msg(0.0, 0x9F, 0x46, 0)
    c.lights()
    assert sent == [(0x9F, 0x46, 127)] and c.fade


@test
def play_light_flashes_on_a_ready_deck():
    app, c, sent = go_ctl()
    c.lmap, c.lled = {}, {(0x90, 0x0B): (0x90, 0x00), (0x91, 0x0B): (0x91, 0x00)}
    real = Z.time.monotonic

    def seen():
        """deck A's PLAY messages over 2 s of 15 updates a second"""
        sent.clear()
        try:
            for i in range(30):
                Z.time.monotonic = lambda: 100.0 + i / 15
                c.lights()
        finally:
            Z.time.monotonic = real
        return [b[2] for b in sent if b[:2] == (0x90, 0x00)]
    assert seen() == [127, 0, 127, 0, 127]                  # ready: flashes
    app.decks[0].playing = True
    assert seen() == []                                     # playing: stays on
    app.decks[0].playing = app.decks[0].loaded = False
    assert seen() == [0]                                    # empty: off


@test
def shift_browse_closes_the_library():
    app, c, _ = go_ctl()
    app.mode, app.rec_view, app.net_path, app.rb, app.entries, app.cfg_dirty = "lib", False, None, None, [], 0.0
    top, log = [False], []
    app.at_top, app.go_up = lambda: top[0], lambda: log.append("up")
    app.set_mode = lambda m: log.append(m)
    app.lib_key = lambda k: Z.App.lib_key(app, k)
    c.card = (2, "Go")
    c.load_prof()
    c.shift[0] = True
    for top[0] in (False, True):
        for v in (127, 0):
            c.learned(0.0, 0x9F, 0x07, v)
    assert log == ["mix", "mix"], log


@test
def mixtrack_go_load_swaps_the_knobs():
    app, c, _ = go_ctl()
    keys = []
    app.lib_key, app.mode = keys.append, "mix"
    c.card = (2, "Go")
    c.load_prof()
    for d in app.decks:
        d.filt, d.eq = 0.0, [0.5, 0.5, 0.5]
    got = []
    c.ddj_handle = lambda now, st, d1, d2, real=c.ddj_handle: got.append((st, d1)) if st & 0xF0 == 0xB0 else real(now, st, d1, d2)

    def knob(di=0):
        got.clear()
        for v in (0, 127):                                       # sweeps past the value set
            c.learned(0.0, 0xB0 + di, 0x1A, v)
        return got[-2][:2]

    def load(n):
        for v in (127, 0):
            c.learned(0.0, 0x9F, n, v)
    want = lambda a, b: (knob(0), knob(1)) == (Z.CL_BY_ID[a][3], Z.CL_BY_ID[b][3])
    assert want("filt0", "filt1"), got
    load(0x02)
    assert want("low0", "filt1"), got                            # only its own deck's
    load(0x03)
    assert want("low0", "low1"), got
    load(0x02)
    assert want("filt0", "low1"), got
    c.go_msg(0.0, 0x9F, 0x48, 127)                               # SHIFT + LOAD 1
    assert want("low0", "low1"), got
    was = dict(app.cfg)
    app.mode = "lib"
    load(0x02)
    load(0x03)
    assert keys == ["z", "c"] and app.cfg == was     # the library: loads


@test
def a_cued_decks_meter_ignores_the_faders():
    C, np = Z.C, Z.np
    L = C.CDLL(os.path.join(APP, "bin", "djeng.dll" if sys.platform == "win32" else "libdjeng.so"))
    pcm = (np.sin(np.arange(44100 * 2) // 2 * 0.06) * 16000).astype(np.int16)

    def run(pfl, vol, xf, db=0.0):
        m = Z.DjMix()
        assert L.djeng_sizeof() == C.sizeof(m)
        d = m.d[1]
        d.pcm = pcm.ctypes.data_as(type(d.pcm)) if not isinstance(d.pcm, (int, type(None))) else pcm.ctypes.data
        d.n, d.bpm, d.gain, d.sync_mult, d.vol, d.pfl, d.playing = 44100, 120.0, 1.0, 1.0, vol, pfl, 1
        d.eq[:] = [0.5] * 3
        m.xf, m.mvol, m.lim, m.pvol, m.deck_db[1] = xf, 1.0, 1.0, 1.0, db
        out = np.zeros(1024 * 2, np.int16)
        L.djeng_reset(C.byref(m), 1)
        for _ in range(20):
            L.djeng_mix(C.byref(m), 1024, out.ctypes.data_as(C.c_void_p))
        return d.level, int(np.abs(out.astype(int)).max())
    full = run(0, 1.0, 0.5)
    assert full[0] > 0.3 and full[1] > 1000, full
    assert run(0, 0.0, 0.5)[0] < 0.01 and run(0, 1.0, 0.0)[0] < 0.01      # not cued: what goes to the master
    for vol, xf in ((0.0, 0.5), (1.0, 0.0), (0.0, 0.0)):
        lv, snd = run(1, vol, xf)
        assert abs(lv - full[0]) < 0.02 and snd < 20, (vol, xf, lv, snd)     # cued: the level, nothing in the master
    assert abs(run(1, 0.0, 0.5, 6.0)[0] / full[0] - 2.0) < 0.05              # the gain moves it


@test
def mixtrack_go_level_knobs():
    app, c, _ = go_ctl()
    app.cfg["gains"], app.cfg_dirty, app.adj_text = [0.0, 0.0], 0, lambda *a: ""
    for d in app.decks:
        d.vol = 1.0
    c.card = (2, "Go")
    c.load_prof()
    old = list(Z.MIX.deck_db)
    try:
        Z.MIX.deck_db[0] = Z.MIX.deck_db[1] = 0.0

        def at(cc, di=1):
            c.learned(0.0, 0xB0 + di, 0x16, cc)
            return round(Z.MIX.deck_db[di] / Z.GAIN_MAX, 1), round(app.decks[di].vol, 1)
        assert at(127) == (0.0, 1.0)                             # no jump at the first touch
        assert at(50) == (-0.2, 1.0) and at(127) == (1.0, 1.0) and at(100) == (0.6, 1.0)
        assert Z.MIX.deck_db[0] == 0.0
        c.shift[1] = True                                        # MODE held: the volume fader
        assert at(60) == (0.6, 1.0) and at(126) == (0.6, 1.0) and at(64) == (0.6, 0.5)
        c.shift[1] = False
        assert at(70) == (0.6, 0.5) and at(127) == (1.0, 0.5) and at(0) == (-1.0, 0.5)
        Z.MIX.deck_db[1] = 0.0                                   # changed with the keys
        assert at(10) == (0.0, 0.5) and at(64)[0] == 0.0 and at(95)[0] == 0.5
    finally:
        Z.MIX.deck_db[0], Z.MIX.deck_db[1] = old


@test
def mixtrack_go_main_level():
    app, c, _ = go_ctl()
    app.cfg_dirty, app.mvol_text, old = 0, lambda: "", Z.MIX.mvol
    try:
        Z.MIX.mvol = 0.4

        def at(cc):
            assert c.go_msg(0.0, 0xBF, 0x0A, cc)
            return round(Z.MIX.mvol, 2)
        assert at(127) == 0.4 and at(100) == 0.4                 # no jump
        assert at(40) == 0.31 and app.cfg_dirty                  # passed it: acts
        assert at(127) == 1.0 and at(0) == 0.0
        Z.MIX.mvol = 0.5                                         # changed with the keys
        assert at(5) == 0.5 and at(70) == 0.55
    finally:
        Z.MIX.mvol = old


@test
def mixtrack_go_fade_fx():
    app, c, _ = go_ctl()
    a, b = app.decks[0].c, app.decks[1].c

    def at(xf):
        app.eng.xf = xf
        if c.fade:
            c.fade_tick()
    c.go_msg(0.0, 0x9F, 0x46, 127)
    at(0.0)
    assert (a.fx, b.fx) == (0, 0)
    at(0.35)
    assert (a.fx, b.fx, a.fx_k_on) == (4, 0, 1) and abs(a.fx_k - 0.5) < 0.01
    at(0.8)
    assert a.fx_k == 1.0 and b.fx == 0
    at(1.0)                                                      # across: B is the deck to leave now
    assert (a.fx, b.fx) == (0, 0)
    at(0.65)
    assert (a.fx, b.fx) == (0, 4)
    c.fx_button(1, 1)                                            # an effect from the pads wins, at full
    at(0.6)
    assert (b.fx, b.fx_k_on) == (1, 0)
    c.fx_button(1, 1, False)
    c.fx_button(1, 1)
    at(0.6)
    assert (b.fx, b.fx_k_on) == (4, 1)
    c.go_msg(0.0, 0x9F, 0x47, 127)                               # SHIFT: the next effect, at once
    at(0.6)
    assert b.fx == 22 and app.cfg["go_fade"] == 22 and c.fade
    app.auto = {}
    app.auto["o"] = 1                                            # auto mix has its own
    at(0.6)
    assert b.fx == 0
    app.auto = None
    at(0.6)
    c.go_msg(0.0, 0x9F, 0x46, 127)
    assert (b.fx, c.fade) == (0, False)
    at(0.3)
    assert (a.fx, b.fx) == (0, 0)


@test
def controller_card_can_be_chosen():
    old, usb = Z.ctl_cards, Z.card_usb
    Z.ctl_cards = lambda: [(0, "Foo"), (1, "Bar")]
    try:
        assert Z.ctl_card((), "Bar") == (1, "Bar")
        assert Z.ctl_card((), "1") == (1, "Bar")
        assert Z.ctl_card(("Foo",), "") == (0, "Foo")
        assert Z.ctl_card((), "Nope") == (0, "Foo")
        Z.card_usb = lambda n: Z.GO_USB if n == 1 else ""
        assert Z.ctl_card((), "") == (1, "Bar")             # a Mixtrack Go is known without a learned map
    finally:
        Z.ctl_cards, Z.card_usb = old, usb


def _sh_prof(extra=None):
    p = {"play0": [0x90, 0x0B, "n", 0], "shift0": [0x90, 0x3F, "n", 0],
         "shift1": [0x91, 0x3F, "n", 0], "touch0": [0x90, 0x35, "n", 0],
         "hc10": [0x90, 0x10, "n", 0], "hc20": [0x90, 0x11, "n", 0],
         "loop0": [0x90, 0x12, "n", 0], "jog0": [0xB0, 0x06, "r2", 0]}
    p.update(extra or {})
    return p


@test
def chc_pad_clears_the_hot_cue():
    app, c, _ = go_ctl()
    c.go, c.ddj = False, False
    calls = []
    app.hot_cue = lambda d, j, clear=False: calls.append((j, clear))
    c.lprof = {"chc10": [0x90, 0x30, "n", 0]}
    c.lmap = {Z.cl_key(0x90, 0x30): "chc10"}
    for held in (False, True):
        calls.clear()
        c.shift = [held, False]
        c.learned(0.0, 0x90, 0x30, 127)
        assert calls == [(0, True)], (held, calls)


@test
def setup_shift_pads_work_already():
    assert Z.cl_sect("chc10") == "sh0" and Z.cl_ask("chc10") == "hold SHIFT and press it"
    assert Z.cl_sect("jtop0") == "jog0" and "touch the top" in Z.cl_ask("jtop0")
    f, send, wait = wizard(_sh_prof(), go=False)
    f.cl["i"] = Z.CL_IDS.index("chc10")
    send((0x90, 0x3F, 127))
    assert f.cl["held"]["shift0"] is True
    send((0x90, 0x10, 127))
    assert asked(f) == "play1" and f.cl["msg"] == "SHIFT + pads work already", (asked(f), f.cl["msg"])
    assert f.cl["msg_t"] >= f.clock + 3.9
    f, send, wait = wizard(_sh_prof(), go=False)
    f.cl["i"] = Z.CL_IDS.index("chc10")
    send((0x90, 0x10, 127))
    assert asked(f) == "chc10" and f.cl["msg"] == "hold SHIFT as well", f.cl["msg"]
    f, send, wait = wizard(_sh_prof(), go=False)
    f.cl["i"] = Z.CL_IDS.index("chc10")
    send((0x91, 0x3F, 127))
    send((0x90, 0x10, 127))
    assert asked(f) == "play1" and f.cl["msg"] == "SHIFT + pads work already"


@test
def setup_jog_top_turn():
    prof = _sh_prof()
    f, send, wait = wizard(prof, go=False)
    f.cl["i"] = Z.CL_IDS.index("jtop0")
    send((0xB0, 0x06, 65))
    assert asked(f) == "jtop0" and f.cl["msg"] == "touch the top as you turn it"
    send((0x90, 0x35, 127))
    assert f.cl["held"]["touch0"] is True
    send((0xB0, 0x06, 65))
    assert asked(f) == "vol0" and f.cl["msg"] == "the same as JOG turn: fine", (asked(f), f.cl["msg"])
    p = {k: v for k, v in prof.items() if k != "touch0"}
    f, send, wait = wizard(p, go=False)
    f.cl["i"] = Z.CL_IDS.index("jtop0")
    send((0xB0, 0x06, 65))
    assert asked(f) == "vol0" and f.cl["msg"] == "the same as JOG turn: fine"
    f, send, wait = wizard(p, go=False)
    f.cl["i"] = Z.CL_IDS.index("jtop0")
    send((0xB0, 0x23, 1), (0xB0, 0x23, 1), (0xB0, 0x23, 2))
    assert f.cl["map"]["jtop0"][:2] == [0xB0, 0x23] and asked(f) == "vol0"


@test
def setup_records_shift_while_paused():
    f, send, wait = wizard(_sh_prof(), go=False)
    f.cl["t"] = f.clock + 10.0
    send((0x90, 0x3F, 127))
    assert f.cl["held"].get("shift0") is True
    send((0x90, 0x3F, 0))
    assert f.cl["held"].get("shift0") is False


@test
def ddj_sb2_saved_map_passes_its_own_messages():
    app, c, _ = go_ctl()
    c.go, c.ddj = False, True
    got = []
    c.ddj_handle = lambda now, st, d1, d2: got.append((st, d1, d2))
    c.lprof = {"vol1": [0xB1, 0x13, "a", 0]}
    c.lmap = {Z.cl_key(0xB1, 0x13): "vol1"}
    c.learned(0.0, 0x97, 0x08, 127)
    c.learned(0.0, 0xB0, 0x23, 65)
    c.learned(0.0, 0xB0, 0x13, 64)
    c.learned(0.0, 0xB0, 0x33, 64)
    assert got == [(0x97, 0x08, 127), (0xB0, 0x23, 65)], got


@test
def mixtrack_go_setup_never_asks_for_extras():
    f, send, wait = wizard(None, go=True)
    seen = []
    while f.cl is not None and f.cl["ui"] == "setup":
        seen.append(asked(f))
        f.cl_key("c")
    assert seen and "play0" in seen and "vol0" in seen
    assert not (set(seen) & Z.CL_EXTRA), set(seen) & Z.CL_EXTRA
    assert all(fid[:-1] not in ("jtop", "jback", "jfwd") and not fid.startswith("chc") for fid in seen)


@test
def cl_check_finds_missing_and_odd_controls():
    assert Z.cl_check(Z._go_prof()) == []
    m = Z._go_prof()
    del m["xf"]
    assert Z.cl_check(m) == [("xf", "CROSSFADER: not set")]
    m = Z._go_prof()
    del m["sync1"]
    assert Z.cl_check(m) == [("sync1", "B SYNC: not set, A has it")]
    m = Z._go_prof()
    del m["vol1"]
    assert Z.cl_check(m) == [("vol1", "B VOLUME: not set")]
    m = Z._go_prof()
    m["tempo1"] = list(m["tempo1"])
    m["tempo1"][3] ^= 1
    assert Z.cl_check(m) == [("tempo1", "B TEMPO: runs the other way to A")]
    m = Z._go_prof()
    del m["play0"], m["lda"], m["ldb"]
    chk = Z.cl_check(m)
    assert [f for f, _ in chk] == ["play0", "lda", "ldb"] and len({f for f, _ in chk}) == 3
    assert all(len(t) <= 40 for _, t in chk)


@test
def wizard_check_round_trip():
    prof = Z._go_prof()
    del prof["brp"], prof["lda"]
    f, send, wait = wizard(prof)
    send((0x90, 0x33, 127))                                      # a change so setup saves
    f.cl_key("esc")
    assert f.cl["ui"] == "check" and [x[0] for x in f.cl["chk"]] == ["brp", "lda"], f.cl
    f.cl_key("enter")
    assert f.cl["ui"] == "edit" and f.cl["wait"] and f.cl["back"], f.cl
    assert Z.CL_IDS[f.cl["i"] - 1] == "brp"
    send((0x96, 0x41, 127))
    assert f.cl["ui"] == "check" and [x[0] for x in f.cl["chk"]] == ["lda"], f.cl
    f.cl_key("enter")
    send((0x96, 0x46, 127))
    assert f.cl["ui"] == "test" and "Controller: all set" in f.said, (f.cl, f.said)


@test
def check_esc_goes_to_the_test_page():
    prof = Z._go_prof()
    del prof["brp"]
    f, send, wait = wizard(prof)
    send((0x90, 0x33, 127))
    f.cl_key("esc")
    assert f.cl["ui"] == "check", f.cl
    f.cl_key("esc")
    assert f.cl["ui"] == "test", f.cl


@test
def check_escape_from_learning_returns_to_check():
    prof = Z._go_prof()
    del prof["brp"]
    f, send, wait = wizard(prof)
    send((0x90, 0x33, 127))
    f.cl_key("esc")
    f.cl_key("enter")
    assert f.cl["ui"] == "edit" and f.cl["wait"], f.cl
    f.cl_key("esc")
    assert f.cl["ui"] == "check" and [x[0] for x in f.cl["chk"]] == ["brp"], f.cl


@test
def check_flip_saves_and_moves_on():
    prof = Z._go_prof()
    for fid in ("jog1", "tempo1"):
        prof[fid] = list(prof[fid])
        prof[fid][3] ^= 1
    f, send, wait = wizard(prof)
    send((0x90, 0x33, 127))
    f.cl_key("esc")
    assert f.cl["ui"] == "check" and [x[0] for x in f.cl["chk"]] == ["jog1", "tempo1"], f.cl["chk"]
    f.cl_key("c")
    assert f.cfg["ctl_prof"]["Go"]["jog1"][3] == Z._go_prof()["jog1"][3]
    assert [x[0] for x in f.cl["chk"]] == ["tempo1"], f.cl["chk"]
    f.cl_key("right")
    assert f.cfg["ctl_prof"]["Go"]["tempo1"][3] == Z._go_prof()["tempo1"][3]
    assert f.cl["ui"] == "test" and "Controller: all set" in f.said, (f.cl, f.said)


@test
def check_page_c_on_a_missing_control_does_nothing():
    prof = Z._go_prof()
    del prof["vol1"]
    f, send, wait = wizard(prof)
    send((0x90, 0x33, 127))
    f.cl_key("esc")
    assert [x[0] for x in f.cl["chk"]] == ["vol1"]
    f.cl_key("c")
    assert f.cl["ui"] == "check" and "vol1" not in f.cl["map"]


@test
def check_of_a_controller_for_one_deck():
    m = {k: v for k, v in Z._go_prof().items() if k[-1] != "1"}
    assert Z.cl_check(m) == [], Z.cl_check(m)


@test
def setup_again_learns_shift_again():
    f, send, wait = wizard(Z._go_prof())
    f.cl["i"] = Z.CL_IDS.index("shift0")
    send((0x90, 0x20, 127))
    wait(0.7)
    assert "shift0" in f.cl["new"] and asked(f) == "pfl0", (asked(f), f.cl["msg"])


CDJ_CARDS = """ 0 [Headphones     ]: bcm2835_headpho - bcm2835 Headphones
                      bcm2835 Headphones
 2 [Go             ]: USB-Audio - Mixtrack Go
                      Numark Mixtrack Go at usb-1.2, full speed
 3 [CDJ350         ]: USB-Audio - CDJ-350
                      Pioneer Corp. CDJ-350 at usb-1.3, full speed
 4 [CDJ350_1       ]: USB-Audio - CDJ-350
                      Pioneer Corp. CDJ-350 at usb-1.4, full speed
"""


def cdj(di=0):
    app, _, _ = go_ctl()
    app.mode, app.cl, app.quant, app.range_i, app.cfg_dirty, app.log = "mix", None, True, 0, 0.0, []
    app.prefetch = lambda *a: None
    for i, d in enumerate(app.decks):
        d.idx, d.path, d.pos, d.tempo, d.nudge, d.nudge_sign, d.loop_beats = i, "x.mp3", 0.0, 0.0, 0.0, 0, 4
        d.n, d.jump, d.end = 1e9, None, False
        d.beatlen = lambda: 1000.0
        d.floor_beat = lambda p: p // 1000 * 1000.0
    for k in ("play", "cue_down", "cue_up", "track_start", "do_sync"):
        setattr(app, k, lambda d, k=k: app.log.append((k, d.name)))
    app.seek = lambda d, b: app.log.append(("seek", d.name, b))
    app.wind = lambda d, n: app.log.append(("wind", d.name, n))
    app.loop_size = lambda d, s: app.log.append(("size", d.name, s))
    app.set_tempo = lambda d, v: setattr(d, "tempo", v)
    app.adj_text = lambda *a: ""
    app.phase_jump = lambda d, t: t

    def toggle(d):
        d.loop = None if d.loop else (d.pos, d.pos + 4000.0)
    app.loop_toggle = toggle
    c = Z.Cdj(app, (3, "CDJ350"), di, -1)
    c.pop = lambda *a, **k: None
    return app, c


@test
def cdj_cards_are_found_by_name_and_left_out_of_the_controllers():
    import builtins
    import io
    old = builtins.open, Z.os.path.exists, Z.card_usb
    builtins.open = lambda p, *a, **k: io.StringIO(CDJ_CARDS) if p == "/proc/asound/cards" else old[0](p, *a, **k)
    Z.os.path.exists = lambda p: p != "/dev/snd/midiC0D0"
    Z.card_usb = lambda n: ""
    try:
        cards, one = Z.cdj_cards(), (Z.ctl_card(), Z.ctl_card((), "CDJ350"))
    finally:
        builtins.open, Z.os.path.exists, Z.card_usb = old
    assert cards == [(3, "CDJ350"), (4, "CDJ350_1")], cards
    assert one == ((2, "Go"), (2, "Go")), one


@test
def cdj_buttons_play_their_own_deck():
    for di, name, ch in ((0, "A", 0), (1, "B", 5)):         # any MIDI channel
        app, c = cdj(di)
        for n in (0x00, 0x01, 0x05, 0x04, 0x26):
            c.handle(0.0, 0x90 | ch, n, 127)
            c.handle(0.0, 0x80 | ch, n, 0)
        assert app.log == [("play", name), ("cue_down", name), ("cue_up", name), ("track_start", name),
                           ("seek", name, 16), ("do_sync", name)], app.log
    app, c = cdj()
    c.handle(0.0, 0x90, 0x00, 127)
    c.handle(0.0, 0x90, 0x00, 0)                            # let go as a note on with 0
    assert app.log == [("play", "A")]
    app.cl = {}
    c.handle(0.0, 0x90, 0x00, 127)
    assert len(app.log) == 1                                # the setup pages: nothing acts


@test
def cdj_tempo_middle_ends_and_pick_up():
    app, c = cdj()
    d = app.decks[0]
    d.tempo = 5.0
    c.handle(0.0, 0xB0, 0x1D, 0x40)
    assert d.tempo == 5.0                                   # not taken hold of yet: no jump
    c.handle(0.0, 0xB0, 0x1D, 0x7F)                         # passed it
    assert abs(d.tempo - 8.0) < 1e-6, d.tempo
    c.handle(0.0, 0xB0, 0x1D, 0x40)
    assert d.tempo == 0.0, d.tempo
    c.handle(0.0, 0xB0, 0x1D, 0x00)
    assert abs(d.tempo + 8.0) < 1e-6, d.tempo


@test
def tempo_slider_takes_hold_past_its_range():
    """0.8.128: SYNC left the tempo outside the slider's range: its end takes hold, on both sides, from anywhere"""
    for tempo, path, end in ((10.69, (0.0, 0.3, 0.6, 1.0, 0.5), 4.0), (-12.0, (0.0, -0.5, -1.0, -0.25), -2.0),
                             (10.69, (0.995, 0.5), 4.0)):
        app, c = cdj()
        d = app.decks[0]
        d.sync, d.tempo = False, tempo
        for x in path:
            if abs(x) < 0.9 and not c.taken[0]:
                c.knob(0, "tempo", 0.5 - x / 2)
                assert d.tempo == tempo, (x, d.tempo)       # not there yet: no jump
            else:
                c.knob(0, "tempo", 0.5 - x / 2)
        assert abs(d.tempo - end) < 1e-6, (tempo, d.tempo)


@test
def tempo_slider_moved_under_sync_does_not_jump_after():
    """0.8.128: the slider goes past the synced tempo while SYNC is on; once it is off, no jump to the slider"""
    app, c = cdj()
    d = app.decks[0]
    app.eng.master = 1
    d.sync, d.tempo = False, 4.0
    c.knob(0, "tempo", 0.5 + 0.5 / 2)                       # the slider at -4%: waiting
    d.sync = True
    c.knob(0, "tempo", 0.5 - 0.9 / 2)                       # to +7.2% while the deck follows
    assert d.sync and d.tempo == 4.0
    d.sync = False
    c.knob(0, "tempo", 0.5 - 0.85 / 2)                      # +6.8%: still above, no jump
    assert d.tempo == 4.0, d.tempo
    c.knob(0, "tempo", 0.5 - 0.5 / 2)                       # +4%: there
    c.knob(0, "tempo", 0.5 - 0.25 / 2)
    assert abs(d.tempo - 2.0) < 1e-6, d.tempo


@test
def cdj_jog_bends_and_search_winds():
    app, c = cdj(1)
    d = app.decks[1]
    old = Z.os.read

    def none(*a):
        raise BlockingIOError
    Z.os.read = none
    try:
        d.playing = True
        c.handle(1.0, 0xB0, 0x30, 0x50)
        assert abs(d.nudge - 0.16) < 1e-6
        c.handle(1.0, 0xB0, 0x10, 0x30)
        assert abs(d.nudge + 0.16) < 1e-6
        c.handle(1.0, 0xB0, 0x30, 0x40)                     # still
        c.tick(1.0)
        assert d.nudge == 0.0
        c.handle(1.0, 0x90, 0x03, 127)
        c.tick(1.1)
        assert app.log and app.log[0][:2] == ("wind", "B") and app.log[0][2] < 0, app.log
        c.handle(1.2, 0x90, 0x03, 0)
        n = len(app.log)
        c.tick(1.3)
        assert len(app.log) == n
    finally:
        Z.os.read = old


@test
def cdj_loop_in_out_and_reloop():
    app, c = cdj()
    d = app.decks[0]
    d.playing, d.pos = True, 10400.0
    c.handle(0.0, 0x90, 0x07, 127)
    assert d.loop is None                                   # OUT before IN
    c.handle(0.0, 0x90, 0x06, 127)
    d.pos = 14100.0                                         # 4.1 beats on: a 4 beat loop
    c.handle(0.0, 0x90, 0x07, 127)
    assert d.loop == (10000.0, 14000.0) and d.loop_beats == 4 and d.jump == 10100.0, (d.loop, d.jump)
    c.handle(0.0, 0x90, 0x16, 127)
    assert app.log == [("size", "A", 1)]
    c.handle(0.0, 0x90, 0x08, 127)
    assert d.loop is None
    d.pos = 30000.0
    c.handle(0.0, 0x90, 0x08, 127)
    assert d.loop == (10000.0, 14000.0) and d.jump == 10000.0
    d.loop, d.path = None, "y.mp3"
    c.handle(0.0, 0x90, 0x08, 127)
    assert d.loop is None                                   # another track: not its loop


@test
def cdj_select_loads_its_own_deck():
    for di, k in ((0, "z"), (1, "c")):
        app, c = cdj(di)
        app.mode, app.entries, app.sel, keys = "lib", [("dir", True), ("t.mp3", False)], 0, []
        app.lib_key = keys.append
        c.handle(0.0, 0x90, 0x33, 127)
        app.sel = 1
        c.handle(0.0, 0x90, 0x33, 127)
        c.handle(0.0, 0xB0, 0x4F, 127)
        c.handle(0.0, 0xB0, 0x4F, 2)
        c.handle(0.0, 0x90, 0x32, 127)
        c.handle(0.0, 0x90, 0x2E, 127)
        assert keys == ["enter", k, "up", "down", "down", "esc", "tab"], keys


@test
def two_cdjs_get_a_deck_each():
    app, _ = cdj()
    app.toast, app.cfg = lambda *a, **k: None, {"cdj_deck": True}
    old = Z.cdj_cards, Z.os.open, Z.os.close, getattr(Z.os, "O_NONBLOCK", None)
    Z.os.O_NONBLOCK, Z.os.open, Z.os.close = old[3] or 0, lambda *a: 99, lambda fd: None
    try:
        cs = Z.Cdjs(app)
        Z.cdj_cards = lambda: [(3, "CDJ350"), (4, "CDJ350_1")]
        cs.scan(0.0)
        assert [u.di for u in cs.units] == [1, 0] and cs.fds() == [99, 99]
        cs.set_deck(0)
        assert [u.di for u in cs.units] == [0, 1] and app.cfg["cdj_deck"] is False
        Z.cdj_cards = lambda: [(4, "CDJ350_1")]
        cs.scan(1.0)
        assert [(u.card[0], u.di) for u in cs.units] == [(4, 1)]          # the one left keeps its deck
        Z.cdj_cards = lambda: [(3, "CDJ350"), (4, "CDJ350_1")]
        cs.scan(2.0)
        assert [(u.card[0], u.di) for u in cs.units] == [(4, 1), (3, 0)]
        cs.close()
    finally:
        Z.cdj_cards, Z.os.open, Z.os.close = old[:3]
        if old[3] is None:
            del Z.os.O_NONBLOCK


@test
def edit_shift_extra_keeps_shift():
    """0.8.125: setting a missing SHIFT control from the check page: SHIFT held is not learned as it"""
    f, send, wait = wizard(_sh_prof(), go=False, ui="edit")
    f.cl["i"], f.cl["wait"] = Z.CL_IDS.index("chc10") + 1, True
    send((0x90, 0x3F, 127))                                      # SHIFT, held first as asked
    m = f.cl["map"]
    assert m.get("shift0") == [0x90, 0x3F, "n", 0] and "chc10" not in m, m
    send((0x90, 0x10, 127))                                      # + the hot cue 1 pad: works already
    assert "chc10" not in m and m.get("hc10") == [0x90, 0x10, "n", 0], m
    assert f.cl["msg"] == "SHIFT + pads work already", f.cl["msg"]
    send((0x90, 0x10, 0), (0x90, 0x3F, 0))
    send((0x90, 0x30, 127))                                      # a pad of its own
    assert m.get("chc10") == [0x90, 0x30, "n", 0] and m.get("shift0") == [0x90, 0x3F, "n", 0], m


def _card_full_run(read, cfg=None, obeys=True, order=None):
    """Ctl.audio_job on a fake 4-channel card whose channels are at `read` %; -> (sets, cfg, toasts, ctl)"""
    import types
    old = (Z.ctl_sink, Z.subprocess.run, Z.BT._pactl, Z.time.sleep)
    vol, sets, toasts = {"v": read}, [], []

    def run(cmd, **k):
        if cmd[1] == "set-sink-volume":
            sets.append((cmd[2], cmd[3]))
            if order is not None:
                order.append("level")
            if obeys:
                vol["v"] = [int(cmd[3][:-1])] * 4
            return types.SimpleNamespace(stdout="", returncode=0)
        assert cmd[1] == "get-sink-volume", cmd
        if vol["v"] is None:
            raise Z.subprocess.TimeoutExpired(cmd, 5)
        names = ("front-left", "front-right", "rear-left", "rear-right")
        return types.SimpleNamespace(returncode=0, stdout="Volume: " + ",   ".join(
            f"{c}: {v * 655} /  {v}% / -1.00 dB" for c, v in zip(names, vol["v"])) + "\n        balance 0.00\n")

    app = types.SimpleNamespace(cfg=cfg if cfg is not None else {}, cfg_dirty=0,
                                toast=lambda *a, **k: toasts.append((a[0], k.get("kind"))))
    f = types.SimpleNamespace(app=app, card=(2, "Go"), cname="Go", mods=[], halves=1, busy=True,
                              sound=lambda: "manual" if order is None else "auto",
                              take_outputs=lambda: order.append("sound"))
    f.card_full = lambda s: Z.Ctl.card_full(f, s)
    try:
        Z.ctl_sink = lambda card: ("alsa_output.go", 4)
        Z.BT._pactl = lambda *a, **k: ("7", "", 0)
        Z.time.sleep = lambda s: None
        Z.subprocess.run = run
        Z.Ctl.audio_job(f, True)
    finally:
        Z.ctl_sink, Z.subprocess.run, Z.BT._pactl, Z.time.sleep = old
    assert len(f.mods) == 2 and not f.busy, f.mods
    return sets, app.cfg, toasts


FULL = ("alsa_output.go", "100%")


@test
def controller_card_goes_to_full_once():
    """0.8.127: a new sound card starts at 50% (-18 dB): the first connect sets it to 100% and says so"""
    sets, cfg, toasts = _card_full_run([50] * 4)
    assert sets == [FULL] and cfg["ctl_full"] == ["alsa_output.go"] and [k for _, k in toasts] == ["warnings"], (sets, cfg, toasts)
    assert len(toasts[0][0]) <= 26, toasts                   # beside an empty deck B's text
    sets, cfg, toasts = _card_full_run([60] * 4, cfg)        # the user turned it down: left alone
    assert not sets and not toasts, (sets, toasts)
    sets, cfg, toasts = _card_full_run([100] * 4)            # full already: remembered, no message
    assert not sets and not toasts and cfg["ctl_full"] == ["alsa_output.go"], (sets, cfg, toasts)
    assert _card_full_run([50] * 4, {"ctl_full": 7})[1]["ctl_full"] == ["alsa_output.go"]     # damaged setting


@test
def controller_card_checks_the_phones_channels():
    """0.8.127: the master pair at 100% and the phones pair at 50% is still a quiet card"""
    assert _card_full_run([100, 100, 50, 50])[0] == [FULL]


@test
def controller_card_volume_failure_is_tried_again():
    """0.8.127: a set that does not hold, or a read that times out, is retried and not remembered as done"""
    for read, n in (([50] * 4, 3), (None, 0)):
        sets, cfg, toasts = _card_full_run(read, obeys=False)
        assert sets == [FULL] * n and "ctl_full" not in cfg and not toasts, (read, sets, cfg, toasts)


@test
def controller_card_level_the_user_chose_is_kept():
    """0.8.130: only the system's starting levels go to full; another one was set by hand, before 0.8.127 too"""
    for v in (0, 25, 39, 61, 85):
        sets, cfg, toasts = _card_full_run([v] * 4)
        assert not sets and not toasts and cfg["ctl_full"] == ["alsa_output.go"], (v, sets, cfg, toasts)
    for v in (40, 50, 60):
        assert _card_full_run([v] * 4)[0] == [FULL], v


@test
def controller_card_level_is_set_before_sound_goes_there():
    """0.8.130: no +18 dB step in the middle of a playing track"""
    order = []
    _card_full_run([50] * 4, order=order)
    assert order == ["level", "sound"], order


def main():
    failed = 0
    for fn in TESTS:
        try:
            fn()
            print("PASS", fn.__name__)
        except Exception as exc:
            failed += 1
            import traceback
            traceback.print_exc()
            print("FAIL", fn.__name__, "-", exc)
    print(f"\n{len(TESTS) - failed}/{len(TESTS)} tests passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
