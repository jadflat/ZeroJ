"""Pausing the other radios while DJ runs, as the normal user (store edition: no root, no helper).

Only what the system already lets this user do is used, and nothing else is tried:
  LAN        NetworkManager (nmcli), when it grants this user org.freedesktop.NetworkManager.network-control
  Wi-Fi      NetworkManager (enable-disable-wifi), else the rfkill switch when /dev/rfkill is writable
  Bluetooth  BlueZ over D-Bus: Adapter1.Powered
A change is written to a state file BEFORE it is made, so restore() (run by the launcher when the app
ends, however it ends) undoes only what this app did. No call raises; nothing asks for a password.

PC tests: CZDJ_RADIO_CMD=<python script> stands in for nmcli, rfkill and systemctl; Bluetooth uses
djbt's own hook (CZDJ_BT_FAKE). CZDJ_RADIO_DEV: the rfkill device; CZDJ_RADIO_SYS: a fake /sys.
CZDJ_RADIO_STATE: the state file.
"""
import glob
import json
import os
import subprocess
import sys
import threading

import djbt as BT

KINDS = ("lan", "wifi", "bt")
HOOK = "CZDJ_RADIO_CMD"
NM = "org.freedesktop.NetworkManager."
_lock = threading.Lock()


def _run(argv, secs=8):
    """(exit status, stdout); never a shell, never a password prompt"""
    hook = os.environ.get(HOOK)
    if hook:
        argv = [sys.executable, "-B", hook, *argv]
    elif not sys.platform.startswith("linux"):
        return 127, ""
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                           timeout=secs, env=dict(os.environ, LC_ALL="C.UTF-8"))
        return r.returncode, r.stdout
    except (OSError, subprocess.SubprocessError):
        return 127, ""


def state_path():
    p = os.environ.get("CZDJ_RADIO_STATE")
    if p:
        return p
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "cz-dj", "radio.json")


def _load():
    try:
        with open(state_path(), encoding="utf-8") as f:
            d = json.load(f)
        return {k: [str(i) for i in v] for k, v in d.items() if k in KINDS and isinstance(v, list) and v}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def _save(d):
    p = state_path()
    try:
        d = {k: v for k, v in d.items() if v}
        if not d:
            if os.path.exists(p):
                os.remove(p)
            return True
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump(d, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(p + ".tmp", p)
        return True
    except OSError:
        return False


def permissions():
    """{permission: "yes" / "no" / "auth"} as NetworkManager answers this process"""
    rc, out = _run(["nmcli", "-t", "-f", "PERMISSION,VALUE", "general", "permissions"])
    if rc:
        return {}
    return dict(ln.split(":", 1) for ln in out.splitlines() if ":" in ln)


def _rfkill_dev():
    return os.access(os.environ.get("CZDJ_RADIO_DEV", "/dev/rfkill"), os.W_OK)


def _wifi_how(perms):
    if perms.get(NM + "enable-disable-wifi") == "yes":
        return "nm"
    return "rfkill" if _rfkill_dev() else ""


def available():
    """the radios this user may pause here"""
    perms = permissions()
    out = set()
    if perms.get(NM + "network-control") == "yes":
        out.add("lan")
    if _wifi_how(perms):
        out.add("wifi")
    if BT.adapters():
        out.add("bt")
    return out


def _ethernet_up():
    rc, out = _run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device", "status"])
    rows = [ln.split(":") for ln in out.splitlines()] if not rc else []
    return [r[0] for r in rows if len(r) >= 3 and r[1] == "ethernet" and r[2].startswith("connected")
            and not r[2].startswith("connected (externally)")]


def _rfkill_wifi_on():
    """True when some Wi-Fi switch is not soft-blocked"""
    root = os.environ.get("CZDJ_RADIO_SYS", "/sys")
    for d in glob.glob(os.path.join(root, "class", "rfkill", "rfkill*")):
        try:
            with open(os.path.join(d, "type")) as f:
                kind = f.read().strip()
            with open(os.path.join(d, "soft")) as f:
                soft = f.read().strip()
        except OSError:
            continue
        if kind == "wlan" and soft == "0":
            return True
    return False


def _on(kind, perms):
    """the items of one kind that are on now (and that we may switch)"""
    if kind == "lan":
        return _ethernet_up() if perms.get(NM + "network-control") == "yes" else []
    if kind == "wifi":
        how = _wifi_how(perms)
        if how == "nm":
            rc, out = _run(["nmcli", "radio", "wifi"])
            return ["nm"] if not rc and out.strip() == "enabled" else []
        return ["rfkill"] if how == "rfkill" and _rfkill_wifi_on() else []
    return [a["path"] for a in BT.adapters() if a["powered"]]


def _switch(kind, item, on):
    if kind == "lan":
        return _run(["nmcli", "--wait", "10", "device", "connect" if on else "disconnect", item], 15)[0] == 0
    if kind == "wifi":
        if item == "nm":
            return _run(["nmcli", "radio", "wifi", "on" if on else "off"])[0] == 0
        return _run(["rfkill", "unblock" if on else "block", "wifi"])[0] == 0
    return BT._set(item, BT.ADAPTER_IF, "Powered", on)[0]


def apply(cfg):
    """bring the radios in line with cfg (lan_off, wifi_off, bt_off): pause what is wanted off, give back
    what this app paused and is no longer wanted off. cfg is read inside the lock (the newest wins).
    Returns the kinds that could not be changed."""
    failed = set()
    with _lock:
        state = _load()
        want = {k: bool(cfg.get(k + "_off", False)) for k in KINDS}
        perms = permissions() if want["lan"] or want["wifi"] else {}
        for kind in KINDS:
            had = state.get(kind, [])
            if want[kind]:
                for item in _on(kind, perms):
                    fresh = item not in had
                    if fresh:
                        had = had + [item]
                        state[kind] = had
                        if not _save(state):                # cannot remember it: do not do it
                            had.remove(item)
                            failed.add(kind)
                            continue
                    if not _switch(kind, item, False):
                        failed.add(kind)
                        if fresh:
                            had.remove(item)
                            _save(state)
            elif had:
                left = [item for item in had if not _switch(kind, item, True)]
                if left:
                    failed.add(kind)                        # kept: tried again next time
                state[kind] = left
                _save(state)
    return failed


def restore():
    """give back everything this app paused"""
    if not _load():
        return set()
    return apply({})


def reset_bt(mac):
    """the rootless part of Reset devices: power the Bluetooth adapters off and on, reconnect the speaker.
    (ok, message)"""
    with _lock:
        ads = [a for a in BT.adapters() if a["powered"]]
        if not ads:
            return False, "no powered Bluetooth adapter"
        ok = True
        for a in ads:
            if BT._set(a["path"], BT.ADAPTER_IF, "Powered", False)[0]:
                ok = BT._set(a["path"], BT.ADAPTER_IF, "Powered", True)[0] and ok
            else:
                ok = False
    if not ok:
        return False, "Bluetooth did not restart"
    if mac:
        done, msg = BT.connect(mac)
        return done, "Bluetooth restarted" if done else "speaker: " + msg
    return True, "Bluetooth restarted"


def smbd_state():
    """"running" / "stopped" of the system's file server (read only), None where there is none"""
    if not os.path.exists(os.environ.get("CZDJ_SMBD", "/usr/sbin/smbd")):
        return None
    rc, out = _run(["systemctl", "is-active", "smbd"], 4)
    return "running" if out.strip() == "active" else "stopped"
