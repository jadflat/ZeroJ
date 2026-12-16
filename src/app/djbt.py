"""ZeroJ Bluetooth audio: short-lived, low-priority busctl / bluetoothctl / pactl calls (stdlib only).

Every command runs under `nice -n 15 timeout <n>` (on Linux) with a hard kill deadline, and is called
from a daemon thread by czdj.py. No files are written except by BlueZ and the sound server themselves;
we never touch USB drives or the NAS.

Adapters are found in sysfs: one on the USB bus is "usb", any other (serial / SDIO / platform) is
"internal". All device actions (scan, pair, connect, forget) work on the adapter chosen in the app, by
its BlueZ object path. An audio device being paired or connected on one adapter is Blocked on the
others, so it cannot reconnect on the wrong one (its pairing there is kept).

The app only routes its named master sink-input (`application.name = czdj-master`) to the speaker's
A2DP sink; this module never changes the default sink and never moves another stream, so the
`czdj-phones` (headphone cue) stream stays where it is. Both PipeWire spellings are accepted:
`bluez_output.<MAC with _>.a2dp-sink` and `bluez_sink.<MAC with _>.a2dp_sink`. Aliases for one MAC are
collapsed, an exact MAC match wins, and several different devices without an exact match fail closed
(no route) instead of guessing.

PC tests set CZDJ_BT_FAKE=<python script> (every command then goes through that driver, which reads
CZDJ_BT_STATE and appends CZDJ_BT_LOG) and CZDJ_BT_SYS=<fake /sys/class/bluetooth>; no real Bluetooth
or audio command is attempted. Without CZDJ_BT_FAKE on a non-Linux host every call returns an error.
"""
import json, os, re, subprocess, sys, threading, time

FAKE = os.environ.get("CZDJ_BT_FAKE")
SYS = os.environ.get("CZDJ_BT_SYS") or "/sys/class/bluetooth"
USB_SYS = os.environ.get("CZDJ_USB_SYS") or "/sys/bus/usb/devices"   # 0.8.94: stuck dongle check
MAC_RE = re.compile(r"^([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})$")
# Both PipeWire A2DP spellings; anchored so headset/monitor/other bluez nodes never match.
BT_SINK_RE = re.compile(
    r"^(?:bluez_output|bluez_sink)\.([0-9a-fA-F]{2}(?:_[0-9a-fA-F]{2}){5})\.(?:a2dp[-_]sink|\d+)$", re.I)
# PipeWire 1.4 names the A2DP sink `bluez_output.<MAC>.1` (profile only in api.bluez5.profile), so a
# numeric suffix is accepted too.
MAX_DEVS = 24
A2DP_SINK_UUID = "0000110b"
ADAPTER_IF, DEVICE_IF = "org.bluez.Adapter1", "org.bluez.Device1"

ADAPTER = ""      # the adapter chosen in the app ("internal", "usb", "usb2"); "" = pick one
SPEAKER = ""      # the speaker chosen in the app (its address)
_BAD = {}         # adapter path -> time it would not power on: skipped for a while (0.6.14)
BAD_SECS = 120


def configure(adapter=None, speaker=None):
    global ADAPTER, SPEAKER
    if adapter is not None:
        ADAPTER = adapter
    if speaker is not None:
        SPEAKER = speaker.upper() if MAC_RE.fullmatch(speaker) else ""


def _env():
    """ZeroJ runs outside a login session: point commands at this user's own bus"""
    env = os.environ.copy()
    if sys.platform == "linux":
        run = env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", "unix:path=%s/bus" % run)
    return env


_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _strip_ansi(s):
    return _ANSI.sub("", s or "")


def _cmd(args, secs):
    cmd = (["nice", "-n", "15", "timeout", str(secs)] if os.name == "posix" else [])
    return cmd + ([sys.executable, "-B", FAKE] if FAKE else []) + list(args)


def _run(args, secs=6):
    """(stdout, error, returncode); bounded and nice'd, never shell=True"""
    if not FAKE and sys.platform != "linux":
        return "", "Bluetooth needs Linux (set CZDJ_BT_FAKE for PC tests)", 1
    try:
        r = subprocess.run(_cmd(args, secs), capture_output=True, text=True, errors="replace",
                           timeout=secs + 3, env=_env())
        return r.stdout, (r.stderr or "").strip(), r.returncode
    except subprocess.TimeoutExpired:
        return "", "timed out", 124
    except OSError as e:
        return "", str(e), 127


def _pactl(args, secs=6):
    return _run(["pactl", *args], secs)


# ---------------------------------------------------------------------------------------- BlueZ over D-Bus
def bluez():
    """({object path: {interface: {property: value}}}, error): one GetManagedObjects call"""
    out, err, rc = _run(["busctl", "--json=short", "--system", "--timeout=5", "call", "org.bluez", "/",
                         "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"], 6)
    if rc and "json" in (err or "").lower() or (not rc and not out.strip().startswith("{")):
        return _bluez_each()                   # 0.6.13: one device busctl cannot print must not hide the rest
    if rc:
        return {}, (err or "Bluetooth service not answering")[:100]
    try:
        data = json.loads(out)["data"][0]
        return ({p: {i: {k: v.get("data") for k, v in props.items()} for i, props in ifs.items()}
                 for p, ifs in data.items()}, "")
    except (ValueError, LookupError, TypeError, AttributeError):
        r = _bluez_each()                      # 0.6.16: a reply that will not parse is asked again piece by piece
        return r if r[0] else ({}, "bad answer from the Bluetooth service")


def _bluez_each():
    """the same answer as bluez(), asked one adapter and device at a time; an object busctl cannot print is left out"""
    tree, err, rc = _run(["busctl", "--system", "--timeout=5", "tree", "org.bluez", "--list"], 6)
    if rc:
        return {}, (err or "Bluetooth service not answering")[:100]
    out = {}
    end = time.monotonic() + 25
    for path in tree.split():
        if time.monotonic() > end:
            break                              # 0.6.16: never hold a job for minutes
        if not re.fullmatch(r"/org/bluez/hci\d+(/dev_[0-9A-F_]+)?", path):
            continue
        iface = DEVICE_IF if "/dev_" in path else ADAPTER_IF
        o, e, r = _run(["busctl", "--json=short", "--system", "--timeout=5", "call", "org.bluez", path,
                        "org.freedesktop.DBus.Properties", "GetAll", "s", iface], 6)
        try:
            if r:
                raise ValueError("json")
            props = json.loads(o)["data"][0]
            out[path] = {iface: {k: v.get("data") for k, v in props.items()}}
        except (ValueError, LookupError, TypeError, AttributeError):
            props = _text_props(path, iface)       # 0.3.169: busctl cannot print some adverts as JSON
            if props:
                out[path] = {iface: props}
    return out, ""


def _text_props(path, iface):
    """the plain properties of one object read from busctl's text output (used when its JSON printer fails)"""
    o, e, r = _run(["busctl", "--system", "--timeout=5", "call", "org.bluez", path,
                    "org.freedesktop.DBus.Properties", "GetAll", "s", iface], 6)
    if r:
        return {}
    props = {}
    for k, t, v in re.findall(r'"(\w+)" (s|o|b|n|q|i|u) ("(?:[^"\\]|\\.)*"|\S+)', o):
        if t in ("s", "o"):
            props[k] = v[1:-1].replace('\\"', '"').replace("\\\\", "\\") if v.startswith('"') else v
        elif t == "b":
            props[k] = (v == "true")
        else:
            try:
                props[k] = int(v)
            except ValueError:
                pass
    m = re.search(r'"UUIDs" as (\d+)((?: "[^"]*")*)', o)
    if m:
        props["UUIDs"] = re.findall(r'"([^"]*)"', m.group(2))[:int(m.group(1))]   # only the counted ones
    return props if props.get("Address") or iface == ADAPTER_IF else {}


def _fail(err, rc):
    msg = (err or "").strip().splitlines()
    msg = msg[-1] if msg else "failed (%d)" % rc
    return re.sub(r"^(?:Call failed|Failed to [A-Za-z0-9 -]+):\s*", "", msg)[:100]


def _call(path, iface, method, secs=10, *sig):
    """(ok, error) of one org.bluez method call"""
    out, err, rc = _run(["busctl", "--system", "--timeout=%d" % secs, "call", "org.bluez", path, iface,
                         method, *sig], secs + 1)
    return (True, "") if not rc else (False, _fail(err, rc))


def _set(path, iface, prop, on):
    out, err, rc = _run(["busctl", "--system", "--timeout=8", "set-property", "org.bluez", path, iface,
                         prop, "b", "true" if on else "false"], 9)
    return (True, "") if not rc else (False, _fail(err, rc))


def _get(path, iface, prop):
    """a boolean property of an org.bluez object; False when it cannot be read"""
    out, err, rc = _run(["busctl", "--system", "--timeout=5", "get-property", "org.bluez", path, iface, prop], 6)
    return (not rc) and out.split()[-1:] == ["true"]


def _bus(name):
    """the bus an adapter sits on, from sysfs: "usb", "serial", "sdio"..."""
    p = os.path.join(SYS, name, "device", "subsystem")
    try:
        if os.path.isfile(p):                  # PC tests: a file naming the bus
            with open(p) as f:
                return f.read().strip()
        return os.path.basename(os.path.realpath(p))
    except OSError:
        return ""


def _rd(p):
    try:
        with open(p) as f:
            return f.read().strip()
    except OSError:
        return ""


def usb_radios():
    """0.8.94: {usb device ("1-1.2"): product name} for every USB Bluetooth radio plugged in (interface class
    e0/01/01), whether or not its driver came up"""
    out = {}
    try:
        names = os.listdir(USB_SYS)
    except OSError:
        return out
    for n in names:
        if ":" not in n:
            continue
        p = os.path.join(USB_SYS, n)
        if (_rd(os.path.join(p, "bInterfaceClass")), _rd(os.path.join(p, "bInterfaceSubClass")),
                _rd(os.path.join(p, "bInterfaceProtocol"))) == ("e0", "01", "01"):
            dev = n.split(":", 1)[0]
            out[dev] = _rd(os.path.join(USB_SYS, dev, "product")) or "USB Bluetooth"
    return out


def _usb_of(hci):
    """the USB device ("1-1.2") an hciN sits on, or "" """
    p = os.path.join(SYS, hci, "device")
    if os.path.isfile(p):                      # PC tests: a file naming the USB interface
        return _rd(p).split(":", 1)[0]
    base = os.path.basename(os.path.realpath(p))
    return base.split(":", 1)[0] if ":" in base else ""


def usb_hcis():
    """0.8.99: {hciN: usb device} for every adapter sysfs has on USB"""
    try:
        names = [n for n in os.listdir(SYS) if re.fullmatch(r"hci\d+", n)]
    except OSError:
        return {}
    return {n: u for n, u in ((n, _usb_of(n)) for n in names) if u}


def adapter_answers(hci):
    """0.8.99: BlueZ answers for /org/bluez/hciN on its own (a GetManagedObjects answer may be partial)"""
    out, err, rc = _run(["busctl", "--system", "--timeout=3", "get-property", "org.bluez", "/org/bluez/" + hci,
                         ADAPTER_IF, "Address"], 4)
    return rc == 0 and bool(out.strip())


def stuck_usb(objs=None):
    """0.8.94: {usb device: product} for USB Bluetooth radios plugged in that BlueZ has no working adapter
    for (a locked-up dongle: only a replug clears it). {} when BlueZ itself does not answer"""
    radios = usb_radios()
    if not radios:
        return {}
    if objs is None:
        objs, err = bluez()
        if err:
            return {}
    ok = set()
    for p, i in objs.items():
        if ADAPTER_IF in i:
            u = _usb_of(p.rsplit("/", 1)[1])
            if u:
                ok.add(u)
    for h, u in usb_hcis().items():           # 0.8.99: missing from a partial answer is not stuck
        if u in radios and u not in ok and adapter_answers(h):
            ok.add(u)
    return {u: n for u, n in radios.items() if u not in ok}


def adapters(objs=None):
    """[dict(key, label, hci, path, bus, address, powered)], the internal one(s) first.

    key is "internal" / "usb", numbered ("usb2") in address order when there are several of a kind, so a
    saved choice survives hciN numbers changing between boots."""
    if objs is None:
        objs = bluez()[0]
    names = {p.rsplit("/", 1)[1] for p, i in objs.items() if ADAPTER_IF in i}
    try:
        names |= {n for n in os.listdir(SYS) if re.fullmatch(r"hci\d+", n)}
    except OSError:
        pass
    out = []
    for n in names:
        path = "/org/bluez/" + n
        a = objs.get(path, {}).get(ADAPTER_IF)
        if a is None:                          # sysfs knows it, BlueZ does not: not usable
            continue
        out.append(dict(hci=n, path=path, bus=_bus(n), address=str(a.get("Address") or ""),
                        powered=bool(a.get("Powered"))))
    out.sort(key=lambda a: (a["bus"] == "usb", a["address"], a["hci"]))
    count = {}
    for a in out:
        kind = "usb" if a["bus"] == "usb" else "internal"
        n = count[kind] = count.get(kind, 0) + 1
        a["key"] = kind + (str(n) if n > 1 else "")
        a["label"] = ("USB" if kind == "usb" else "Internal") + (" %d" % n if n > 1 else "")
    return out


def _is_audio(props):
    uuids = [str(u).lower() for u in props.get("UUIDs") or []]
    if any(u.startswith(A2DP_SINK_UUID) for u in uuids):
        return True
    if uuids and props.get("Paired"):
        return False                           # its services are known and it takes no music
    return ((int(props.get("Class") or 0) >> 8) & 0x1F == 4
            or str(props.get("Icon") or "").startswith("audio"))


def _entries(objs):
    """every device BlueZ knows, one entry per (adapter, device)"""
    out = []
    for path, ifs in objs.items():
        p = ifs.get(DEVICE_IF)
        if p is None:
            continue
        mac = str(p.get("Address") or "").upper()
        if not MAC_RE.fullmatch(mac):
            continue
        paired = bool(p.get("Paired"))
        out.append(dict(mac=mac, name=str(p.get("Alias") or p.get("Name") or mac), paired=paired,
                        connected=bool(p.get("Connected")), trusted=bool(p.get("Trusted")),
                        blocked=bool(p.get("Blocked")), new=not paired, audio=_is_audio(p),
                        seen="RSSI" in p, named=bool(p.get("Name")), path=path, adapter=str(p.get("Adapter") or path.rsplit("/", 1)[0])))
    return out


def current(objs=None, ads=None):
    """the adapter to use: the chosen one; else where the speaker is connected, then paired; else internal"""
    if objs is None:
        objs = bluez()[0]
    if ads is None:
        ads = adapters(objs)
    if not ads:
        return None
    a = next((a for a in ads if a["key"] == ADAPTER), None)
    if a:
        return a
    mine = [d for d in _entries(objs) if d["mac"] == SPEAKER] if SPEAKER else []
    if not mine:                               # 0.6.14: no chosen speaker: wherever an audio device is connected / paired
        mine = [d for d in _entries(objs) if d["audio"] and (d["connected"] or d["paired"])]
    for test in (lambda d: d["connected"], lambda d: d["paired"] and not d["blocked"], lambda d: d["paired"]):
        for d in mine:
            if test(d):
                a = next((a for a in ads if a["path"] == d["adapter"]), None)
                if a:
                    return a
    good = [a for a in ads if time.monotonic() - _BAD.get(a["path"], -1e9) > BAD_SECS] or ads
    return next((a for a in good if a["bus"] == "usb"), good[0])   # 0.6.10: an external adapter beats the internal one


def _here(mac):
    """(adapter, this adapter's entry for mac or None, the other adapters' entries, error)"""
    objs, err = bluez()
    a = current(objs)
    if not a:
        return None, None, [], err or "no Bluetooth adaptor found"
    mine = [d for d in _entries(objs) if d["mac"] == mac.upper()]
    d = next((d for d in mine if d["adapter"] == a["path"]), None)
    if d is None and mine:
        # 0.6.19: a device that only the other radio can see (the USB dongle often finds nothing) is used there
        d = sorted(mine, key=lambda x: (not x["connected"], not x["paired"], not (x["seen"] or x["new"])))[0]
        a = next((x for x in adapters(objs) if x["path"] == d["adapter"]), a)
    return (a, d, [x for x in mine if x is not d], "")


def _missing(others):
    if any(d["paired"] for d in others):
        return "paired on the other adaptor: Scan, then Trust/Pair"
    return "not seen on this adaptor: Scan first"


def _release(others):
    """Block a speaker on the adapters not in use (that also disconnects it); returns what to undo"""
    done = []
    for d in others:
        if not d["blocked"] and _set(d["path"], DEVICE_IF, "Blocked", True)[0]:
            done.append(d)
    return done


def _restore(done):
    for d in done:
        _set(d["path"], DEVICE_IF, "Blocked", False)
        if d["connected"]:
            _call(d["path"], DEVICE_IF, "Connect", 20)


def _power(a):
    ok, err = (True, "") if a["powered"] else _set(a["path"], ADAPTER_IF, "Powered", True)
    if ok:
        _BAD.pop(a["path"], None)
    return ok, err


def _other(a):
    """a would not power on: remember that and say whether another adapter can take over (0.6.14)"""
    _BAD[a["path"]] = time.monotonic()
    cur = current()
    return bool(cur) and cur["path"] != a["path"]


def devices():
    """([dict], error): the chosen adapter's devices, connected first, then paired, audio, named.

    Each dict: mac, name, paired, connected, trusted, blocked, new (not paired), audio, path."""
    objs, err = bluez()
    a = current(objs)
    if not a:
        return [], err or "no Bluetooth adaptor found"
    ds = [d for d in _entries(objs) if d["adapter"] == a["path"]]
    have = {d["mac"] for d in ds}
    for d in _entries(objs):                   # 0.6.19: what the other radio found in a scan is listed too
        if d["mac"] not in have and (d["seen"] or d["new"] or d["paired"] or d["connected"]):
            have.add(d["mac"])
            ds.append(d)
    ds.sort(key=lambda d: (not d["connected"], not d["paired"], not d["audio"],
                           d["name"].replace("-", ":").upper() == d["mac"], d["name"].lower(), d["mac"]))
    return ds[:MAX_DEVS], err


def info(mac):
    """dict(name, audio, paired) for an address, over every adapter"""
    ds = [d for d in _entries(bluez()[0]) if d["mac"] == (mac or "").upper()]
    named = [d for d in ds if d["name"].replace("-", ":").upper() != d["mac"]]
    return {"name": (named or ds)[0]["name"] if ds else "", "audio": any(d["audio"] for d in ds),
            "paired": any(d["paired"] for d in ds)}


class _Session:
    """one piped bluetoothctl: a discovery or a pairing agent lasts only as long as its client does"""

    def __init__(self, secs):
        self.text, self.p = "", None
        if not FAKE and sys.platform != "linux":
            return
        try:
            self.p = subprocess.Popen(_cmd(["bluetoothctl", "--agent", "NoInputNoOutput"], secs),
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, env=_env(),
                                      start_new_session=(sys.platform == "linux"))
        except OSError:
            return
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            while True:
                b = os.read(self.p.stdout.fileno(), 4096)
                if not b:
                    return
                self.text = (self.text + _strip_ansi(b.decode("utf-8", "replace")))[-20000:]
        except (OSError, ValueError):
            pass

    def send(self, line):
        try:
            self.p.stdin.write((line + "\n").encode())
            self.p.stdin.flush()
        except (OSError, ValueError, AttributeError):
            pass

    def wait(self, word, secs):
        end = time.monotonic() + secs
        while self.p and time.monotonic() < end:
            if word in self.text:
                return True
            if self.p.poll() is not None:
                break
            time.sleep(0.05)
        return word in self.text

    def close(self):
        if not self.p:
            return
        self.send("quit")
        try:
            self.p.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                if sys.platform == "linux":
                    os.killpg(self.p.pid, 9)       # 0.6.16: the wrapper and bluetoothctl together
                else:
                    self.p.kill()
            except OSError:
                self.p.kill()
            try:
                self.p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        try:
            self.p.stdout.close()
        except (OSError, ValueError):
            pass


def scan(secs=8):
    """a bounded discovery on the chosen adapter; ([(mac, name)] in range, error)"""
    secs = max(3, min(20, int(secs)))
    objs, err = bluez()
    a = current(objs)
    if not a:
        return [], err or "no Bluetooth adaptor found"
    ads = adapters(objs)
    live, perr = [], ""
    for x in [a] + [x for x in ads if x["path"] != a["path"]]:     # 0.6.19: every radio looks, the chosen one first
        ok, e = _power(x)
        if ok:
            live.append(x)
        else:
            perr = e
            if x is a:
                _BAD[a["path"]] = time.monotonic()
    if not live:
        return [], "adaptor will not power on: " + perr
    s = _Session(secs + 15)
    if not s.p:
        return [], "bluetoothctl did not start"
    try:
        s.wait("Agent registered", 3)
        for x in live:
            s.send("select " + x["address"])
            time.sleep(0.3)
            s.send("scan on")
            time.sleep(0.3)
        time.sleep(secs)
        objs, err = bluez()                    # read before discovery stops: new devices are temporary
        for x in live:
            s.send("select " + x["address"])
            time.sleep(0.2)
            s.send("scan off")
        time.sleep(0.2)
    finally:
        s.close()
    time.sleep(0.3)
    for x in live:
        if _get(x["path"], ADAPTER_IF, "Discovering"):      # never leave a discovery running
            _call(x["path"], ADAPTER_IF, "StopDiscovery", 5)
    paths = {x["path"] for x in live}
    found = {}
    for d in _entries(objs):
        if d["adapter"] in paths and d["seen"] and (d["named"] or d["paired"]):   # 0.8.74: no address-only names
            if d["mac"] not in found or found[d["mac"]].replace("-", ":").upper() == d["mac"]:
                found[d["mac"]] = d["name"]
    if not found and "Failed to start discovery" in s.text:
        why = s.text.split("Failed to start discovery", 1)[1].split(chr(10), 1)[0]
        err = "scan failed: " + why.strip(": " + chr(13))[:60]
    return sorted(found.items()), err


def trust(mac):
    if not MAC_RE.fullmatch(mac or ""):
        return False, "bad MAC address"
    a, d, others, err = _here(mac)
    if not d:
        return False, err or _missing(others)
    ok, err = _set(d["path"], DEVICE_IF, "Trusted", True)
    return ok, (err or "trusted")


def pair(mac, _retry=False):
    """pair on the chosen adapter, with a NoInputNoOutput agent so nothing waits for a PIN"""
    if not MAC_RE.fullmatch(mac or ""):
        return False, "bad MAC address"
    a, d, others, err = _here(mac)
    if not d:
        return False, err or _missing(others)
    if d["paired"]:
        return True, "already paired"
    ok, err = _power(a)
    if not ok:
        if not _retry and _other(a):
            return pair(mac, _retry=True)
        return False, "adaptor will not power on: " + err
    s = _Session(45)
    if not s.p:                                # nothing would answer the agent's questions
        return False, "bluetoothctl did not start"
    if d["blocked"]:                           # a block left by an earlier _release would refuse the pairing
        _set(d["path"], DEVICE_IF, "Blocked", False)
    released = _release(others) if d["audio"] else []
    result = [(False, "pairing failed")]
    try:
        s.wait("Agent registered", 4)
        s.send("default-agent")
        s.wait("Default agent request", 3)
        t = threading.Thread(target=lambda: result.append(_call(d["path"], DEVICE_IF, "Pair", 30)),
                             daemon=True)
        t.start()
        asked = 0
        while t.is_alive():                    # "just works" devices may still ask yes/no
            n = s.text.count("(yes/no)")
            if n > asked:
                asked = n
                s.send("yes")
            t.join(0.2)
    finally:
        s.close()
    ok, err = result[-1]
    if not ok:
        _restore(released)
        return False, err
    return True, "paired"


def connect(mac, tries=2, _retry=False):
    if not MAC_RE.fullmatch(mac or ""):
        return False, "bad MAC address"
    a, d, others, err = _here(mac)
    if not d:
        return False, err or _missing(others)
    ok, err = _power(a)
    if not ok:
        if not _retry and _other(a):
            return connect(mac, tries, _retry=True)
        return False, "adaptor will not power on: " + err
    released = _release(others) if d["audio"] else []
    if d["blocked"]:
        _set(d["path"], DEVICE_IF, "Blocked", False)
    for _ in range(max(1, tries)):
        ok, err = _call(d["path"], DEVICE_IF, "Connect", 20)
        if ok or "already connected" in err.lower():
            if d["paired"]:
                _set(d["path"], DEVICE_IF, "Trusted", True)
            return True, "connected"
        if "in progress" in err.lower():          # 0.8.7: it is connected (or connecting) already
            time.sleep(1.0)
    # BlueZ says In Progress for a device that is already connected: that is a success
    if any(x["mac"] == mac.upper() and x["connected"] and x["adapter"] == a["path"]
           for x in _entries(bluez()[0])):
        if d["paired"]:
            _set(d["path"], DEVICE_IF, "Trusted", True)
        return True, "connected"
    _restore(released)
    return False, err


def disconnect(mac):
    if not MAC_RE.fullmatch(mac or ""):
        return False, "bad MAC address"
    objs, err = bluez()
    on = [d for d in _entries(objs) if d["mac"] == mac.upper() and d["connected"]]
    if not on:
        return (False, err) if err else (True, "not connected")
    for d in on:
        ok, e = _call(d["path"], DEVICE_IF, "Disconnect", 10)
        if not ok:
            return False, e
    return True, "disconnected"


def forget(mac):
    """remove the pairing on the chosen adapter (and lift our Block on the others)"""
    if not MAC_RE.fullmatch(mac or ""):
        return False, "bad MAC address"
    a, d, others, err = _here(mac)
    if not d:
        return False, err or "not known on this adaptor"
    ok, err = _call(a["path"], ADAPTER_IF, "RemoveDevice", 8, "o", d["path"])
    if ok:
        for o in others:
            if o["blocked"]:
                _set(o["path"], DEVICE_IF, "Blocked", False)
    return ok, (err or "forgotten")


def trust_pair(mac):
    """pair (unless already paired), then trust so it may reconnect by itself"""
    ok, msg = pair(mac)
    if not ok:
        return False, msg
    ok, err = trust(mac)
    return (True, msg)                         # 0.6.16: paired is paired; a failed trust only loses auto reconnect


def switch(key, mac="", say=None):
    """use adapter `key` from now on and move the speaker `mac` to it; (ok, message, key now in use).

    No sound routing happens here: the app moves only its own master stream once the speaker's sink
    is back, so the headphone cue stream is never touched."""
    global ADAPTER
    say = say or (lambda m: None)
    objs, err = bluez()
    ads = adapters(objs)
    old = current(objs, ads)
    was = old["key"] if old else ""
    to = next((a for a in ads if a["key"] == key), None)
    if not to:
        return False, err or "adaptor not found", was
    ok, err = _power(to)
    if not ok:
        return False, "will not power on: " + err, was
    ADAPTER = key
    d = next((d for d in _entries(objs) if d["adapter"] == to["path"] and d["mac"] == (mac or "").upper()),
             None)
    if not mac:
        return True, "on %s: Scan to find a speaker" % to["label"], key
    if not d or not d["paired"]:
        return True, "on %s: Scan, then Trust/Pair" % to["label"], key
    say("switching to %s…" % to["label"])
    ok, err = connect(mac)
    if ok:
        return True, "on " + to["label"], key
    if old and was != key:                     # connect() has already unblocked and reconnected the old one
        ADAPTER = was
        return False, "failed, still on %s: is the speaker on?" % old["label"], was
    return False, "failed: is the speaker on?", key


# ------------------------------------------------------------------------------------------ sinks, routing
def sinks():
    """[(index, name, state)] from `pactl list short sinks`"""
    out, err, rc = _pactl(["list", "short", "sinks"], 5)
    if rc or err:
        return []
    return [(f[0], f[1], f[3] if len(f) > 3 else "") for ln in out.splitlines()
            if len(f := ln.split("\t")) > 1]


def _norm(mac):
    return mac.replace(":", "_").upper()


def builtin_sink():
    """the built-in codec's sink, never a USB sound card and never a BT sink"""
    ss = sinks()
    for _, name, _ in ss:
        if "platform-sound" in name or "es8389" in name.lower():
            return name
    return next((n for _, n, _ in ss if not re.search(r"usb|bluez|bluez_output|hdmi", n, re.I)), "")


def _bt_sink_mac(name):
    """normalised MAC from either PipeWire A2DP sink spelling, else ''"""
    m = BT_SINK_RE.match(name or "")
    return m.group(1).upper() if m else ""


def _bt_sinks(ss):
    """[(name, MAC key, state)] for A2DP sinks only; identical duplicate names collapsed.

    Two aliases for one device (bluez_output + bluez_sink) stay as separate candidates so
    sink_for() can choose one deterministically. Other sinks and non-A2DP bluez nodes are not
    candidates at all.
    """
    seen = {}
    for _, name, state in ss:
        key = _bt_sink_mac(name)
        if not key:
            continue
        sig = (key, name.lower())
        if sig not in seen or state == "RUNNING":
            seen[sig] = (name, key, state)
    return list(seen.values())


def _pick_alias(cands):
    """one name from aliases of the same device: running first, then the stable output name"""
    return sorted(cands, key=lambda c: (c[2] != "RUNNING",
                                        not c[0].lower().startswith("bluez_output"),
                                        c[0].lower()))[0][0]


def sink_for(mac, ss=None):
    """the A2DP sink for a connected speaker, else ''.

    Accepts both `bluez_output.<MAC>.a2dp-sink` and `bluez_sink.<MAC>.a2dp_sink` (PipeWire
    versions differ). Aliases of the same MAC are de-duplicated by _pick_alias; an exact MAC
    match wins. With no valid/exact MAC a single candidate is used as before; with several
    different devices we return '' rather than route music to the wrong one.
    """
    key = _norm(mac) if MAC_RE.fullmatch(mac or "") else ""
    by_mac = {}
    for cand in _bt_sinks(sinks() if ss is None else ss):
        by_mac.setdefault(cand[1], []).append(cand)
    if not by_mac:
        return ""
    if key and key in by_mac:
        return _pick_alias(by_mac[key])
    if len(by_mac) == 1:
        return _pick_alias(next(iter(by_mac.values())))
    return ""


def sink_device(sink):
    """(mac, name) of the speaker that owns an A2DP sink, for the header"""
    key = _bt_sink_mac(sink)
    if not key:
        return "", ""
    mac = key.replace("_", ":")
    return mac, info(mac)["name"] or mac


def default_sink():
    """only used for diagnostics/UI: the default sink may be a USB cue card, NOT a restore target"""
    out, err, rc = _pactl(["get-default-sink"], 5)
    return out.strip() if not rc and out.strip() else next((n for _, n, st in sinks() if st == "RUNNING"), "")


def master_input():
    """(sink-input index, its current sink) for czdj's master stream, else ('', '').

    The master pw-cat is given `application.name = "czdj-master"` in czdj.py. If PipeWire doesn't
    expose that node property through pipewire-pulse, fall back to a single pw-cat stream that is
    NOT the phones cue and is on the built-in sink (the launcher stream has a different name).
    Never guess when several candidates exist: fail closed instead of moving someone else's audio."""
    out, err, rc = _pactl(["list", "sink-inputs"], 6)
    if rc or err:
        return "", ""
    blocks = re.split(r"(?m)^\s*Sink[- ]Input #", out)[1:]  # pipewire-pulse prints "Sink Input #"

    def info(b):
        idx = b.splitlines()[0].strip().split()[0] if b.splitlines() else ""
        m = re.search(r"^\s*Sink:\s*(\d+)\b", b, re.M)
        return idx, (m.group(1) if m else ""), b

    for b in blocks:
        if re.search(r'\b(?:application\.name|node\.name|media\.name)\s*=\s*"czdj-master"', b):
            return info(b)[:2]
    bi = builtin_sink()
    cand = []
    for b in blocks:
        idx, sink, txt = info(b)
        if re.search(r'czdj-phones|APPLaunch|bluez', txt, re.I):
            continue
        if re.search(r'pw-cat|czdj', txt, re.I):
            cand.append((idx, sink))
    return cand[0] if len(cand) == 1 and bi and sinks_by_index().get(cand[0][1], "") == bi else ("", "")


def sinks_by_index():
    return {i: n for i, n, _ in sinks()}


def current_sink():
    """name of the sink the master stream is on now, or ''"""
    idx, cur = master_input()
    if not idx:
        return ""
    return sinks_by_index().get(cur, "")


def move_master(sink):
    """move ONLY the master stream to sink; (ok, message)"""
    idx, cur = master_input()
    if not idx:
        return False, "master stream not found"
    out, err, rc = _pactl(["move-sink-input", idx, sink], 6)
    if rc or err:
        return False, (err or out.strip() or "move failed")[:100]
    return True, "master -> " + sink


def status():
    """dict(power, controller, mac, name, sink, paired, note, err) for the menu's status line"""
    objs, err = bluez()
    a = current(objs)
    if not a:
        return {"power": "", "controller": "", "mac": "", "name": "", "sink": "", "paired": 0,
                "note": "", "err": err or "no Bluetooth adaptor found"}
    ds = _entries(objs)
    ss = sinks()
    owners = {c[1] for c in _bt_sinks(ss)}
    # A Bluetooth keyboard can be connected too: only audio devices count; the chosen speaker first.
    conns = sorted((d for d in ds if d["connected"] and (d["audio"] or _norm(d["mac"]) in owners
                                                         or d["mac"] == SPEAKER)),
                   key=lambda d: (d["mac"] != SPEAKER, _norm(d["mac"]) not in owners,
                                  d["adapter"] != a["path"]))
    conn = conns[0] if conns else None
    sink = sink_for(conn["mac"], ss) if conn else ""
    return {"power": "yes" if a["powered"] else "no", "controller": a["address"],
            "mac": (conn or {}).get("mac", ""), "name": (conn or {}).get("name", ""), "sink": sink,
            "paired": sum(1 for d in ds if d["paired"] and d["adapter"] == a["path"]),
            "note": "connected: no A2DP sink (WirePlumber endpoints?)" if conn and not sink else "",
            "err": err}
