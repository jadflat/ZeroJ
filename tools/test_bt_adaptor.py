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
    f.radio = {"list": None, "cur": "", "busy": False, "poll": 0.0, "msg": "", "pending": None}
    f.toasts = []
    f.place_of = lambda x: Z.App.place_of(f, x)
    f.radio_exclusive = lambda a, ads, run: Z.App.radio_exclusive(f, a, ads, run)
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


def radio_app(adapter="internal", switch=None):
    f = makes(adapter=adapter)
    f.radio["cur"] = adapter
    f.bt_status_start = lambda force=False: None
    f.aud_refresh = lambda force=False: None
    f.toast = lambda msg, secs: f.toasts.append(msg)
    ads = [dict(key="internal", label="Internal"), dict(key="usb", label="USB")]
    old = Z.BT.bluez, Z.BT.adapters, Z.BT.current, Z.BT.switch
    Z.BT.bluez = lambda: ({}, "")
    Z.BT.adapters = lambda objs=None: ads
    Z.BT.current = lambda objs=None, ads=None: next(a for a in ads if a["key"] == f.radio["cur"])
    Z.BT.switch = switch or (lambda key, mac="", say=None: (True, "speaker on " + key, key))
    return f, old


def restore(old):
    Z.BT.bluez, Z.BT.adapters, Z.BT.current, Z.BT.switch = old


@test
def radio_switch_saves_only_when_it_worked():
    f, old = radio_app("internal")
    try:
        Z.App.radio_switch(f, 1)               # to USB
        wait_radio(f)
        assert f.cfg["bt_adapter"] == "usb", f.cfg["bt_adapter"]
        assert f.cfg["bt_radio"] == {}, "outputs should follow the new adaptor"

        f.cfg["bt_adapter"], f.cfg["bt_radio"] = "internal", {"master": "adaptor"}
        f.radio["cur"] = "internal"
        Z.BT.switch = lambda key, mac="", say=None: (False, "speaker busy", "internal")
        Z.App.radio_switch(f, 1)
        wait_radio(f)
        assert f.cfg["bt_adapter"] == "internal", "a failed switch changed the preference"
        assert f.cfg["bt_radio"] == {"master": "adaptor"}, "a failed switch changed the outputs"
    finally:
        restore(old)


@test
def radio_switch_enter_applies_the_preference():
    f, old = radio_app("usb")
    try:
        Z.App.radio_switch(f, 0)               # already on the preferred one
        wait_radio(f)
        assert f.cfg["bt_adapter"] == "usb"
        assert "preferred" in f.radio["msg"], f.radio["msg"]
    finally:
        restore(old)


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
def a_press_while_switching_is_queued():
    f = makes()
    f.radio["busy"] = True
    Z.App.radio_switch(f, -1)
    assert f.radio["pending"] == -1, f.radio
    Z.App.radio_switch(f, 0)
    assert f.radio["pending"] == 0, "the last press should win"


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
        while f.fix_busy and time.time() < end:
            time.sleep(0.01)
    finally:
        Z.BT.bluez = old
        Z.bt_reconnect = old_rec
    assert reconnected == [["JBL Xtreme"]], reconnected
    assert f.radio["list"] is None, "the radio list was not cleared for a fresh read"
    assert "speaker" in f.toasts[-1], f.toasts[-1]
    assert not f.fix_busy, "the job did not finish"
    assert any(c[0][:2] == ["sudo", "-n"] for c in calls), "sudo should never wait for a password"
    sudo = [c for c in calls if c[0][:1] == ["sudo"]][0]
    assert "input" not in sudo[1] and not any("pi" == x for x in sudo[0]), "a password is still handled"
    sets = [c for c in calls if "set-property" in c[0]]
    assert len(sets) == 1 and any("dev_AA" in x for x in sets[0][0]), \
        "only the paired, blocked device is unblocked: " + repr([c[0] for c in sets])
    assert any(c[0][:3] == ["systemctl", "--user", "restart"] for c in calls), "WirePlumber not restarted"
    assert "BlueALSA off" in f.toasts[-1] and "1 unblocked" in f.toasts[-1], f.toasts[-1]
    assert f.aud_due > 0 and f.bt_born is None, "output and reconnect were not re-armed"


@test
def bt_fix_asks_for_a_password_only_when_sudo_wants_one():
    f = makes()
    f.fix_busy = f.place_busy = f.reset_busy = False
    f.aud_due, f.bt_born, f.bt_next = 0.0, 1.0, 15.0
    f.down = set()
    f.toast = lambda msg, secs: f.toasts.append(msg)
    f.bt_status_start = lambda force=False: None
    f.aud_refresh = lambda force=False: None
    f.bt_run = lambda cmd, **kw: R("sudo: a password is required", 1) if cmd[:1] == ["sudo"] else R("", 1)
    old = Z.BT.bluez
    Z.BT.bluez = lambda: ({}, "")
    try:
        assert Z.App.bt_fix(f)
        end = time.time() + 5
        while f.fix_busy and time.time() < end:
            time.sleep(0.01)
    finally:
        Z.BT.bluez = old
    assert f.pw is not None and f.pw["buf"] == "" and not f.pw["busy"], f.pw
    Z.App.pw_key(f, "p")
    Z.App.pw_key(f, "w")
    assert f.pw["buf"] == "pw", f.pw["buf"]
    Z.App.pw_key(f, "backspace")
    assert f.pw["buf"] == "p"
    started = []
    f.bt_fix_root = lambda pw: started.append(pw)
    Z.App.pw_key(f, "enter")
    assert started == ["p"] and f.pw["buf"] == "" and f.pw["busy"], (started, f.pw)
    Z.App.pw_key(f, "x")                        # busy: ignored
    assert f.pw["buf"] == ""
    f.pw = {"buf": "abc", "msg": "", "busy": False}
    Z.App.pw_key(f, "esc")
    assert f.pw is None, "esc should skip it"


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
    m1, m2 = ["a", "b", "c"], ["x", "y"]
    f.menu, f.menu_i = m1, 2
    Z.App.menu_go(f, m2)                  # first visit: top
    assert f.menu is m2 and f.menu_i == 0
    f.menu_i = 1
    Z.App.menu_go(f, m1)                  # the first menu reopens where it was
    assert f.menu_i == 2, f.menu_i
    Z.App.menu_go(f, m2)
    assert f.menu_i == 1, "the second menu lost its row"
    # menu_back remembers the group and puts the main menu on it
    f.menu, f.menu_i = Z.GROUPS["Display"], 1
    Z.App.menu_back(f, "Display")
    assert f.menu is Z.MENU and f.menu_i == Z.MENU.index("Display"), (f.menu_i,)
    Z.App.menu_go(f, Z.GROUPS["Display"])
    assert f.menu_i == 1, "the group lost its row"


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
