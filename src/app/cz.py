"""Cardputer Zero screen (320x170 RGB565 panel) and keyboard for test apps.

0.3.69: find the panel by geometry; fb0/fb1 swap after a monitor replug.
Keys uses the internal tca8418 matrix when present, else a paired Bluetooth HID keyboard.
"""
import fcntl, mmap, os, re, select, shlex, struct, subprocess
import numpy as np
import evdev
from PIL import Image, ImageDraw, ImageFont

W, H = 320, 170
FONT_DIR = "/usr/share/fonts/truetype/dejavu/"


def font(size, bold=False):
    try:
        return ImageFont.truetype(FONT_DIR + ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), size)
    except OSError:
        return ImageFont.load_default()


def fb_info(path):
    """Return framebuffer geometry, or None when the device is absent/unreadable."""
    try:
        with open(path, "rb") as f:
            v = struct.unpack("40I", fcntl.ioctl(f, 0x4600, bytes(160)))
            fix = fcntl.ioctl(f, 0x4602, bytes(80))
        return {"path": path, "w": v[0], "h": v[1], "bpp": v[6],
                "stride": struct.unpack_from("I", fix, 48)[0]}
    except (OSError, struct.error, ValueError):
        return None


def find_fb(w=None, h=None, min_w=0, min_h=0, bpp=16):
    """Find a framebuffer by geometry (0.3.69: fb0/fb1 can swap after a monitor replug)."""
    try:
        names = [n for n in os.listdir("/dev") if re.fullmatch(r"fb\d+", n)]
    except OSError:
        names = []
    for name in sorted(names, key=lambda n: int(n[2:])):
        info = fb_info("/dev/" + name)
        if not info or info["bpp"] != bpp:
            continue
        if w is not None and info["w"] != w:
            continue
        if h is not None and info["h"] != h:
            continue
        if info["w"] < min_w or info["h"] < min_h:
            continue
        return info["path"]
    return None


class Screen:
    def __init__(self, path=None):
        if path is None:
            path = os.environ.get("CZDJ_PANEL_FB") or find_fb(w=W, h=H, bpp=16) or "/dev/fb0"
        self.f = open(path, "r+b", buffering=0)
        v = struct.unpack("40I", fcntl.ioctl(self.f, 0x4600, bytes(160)))
        self.w, self.h, bits = v[0], v[1], v[6]
        fix = fcntl.ioctl(self.f, 0x4602, bytes(80))
        self.stride = struct.unpack_from("I", fix, 48)[0]  # line_length (64-bit layout)
        if bits != 16 or (self.w, self.h) != (W, H):
            raise SystemExit(f"unexpected screen {self.w}x{self.h} {bits} bpp")
        self.mm = mmap.mmap(self.f.fileno(), self.stride * self.h)
        self.saved = self.mm[:]

    def show(self, img):
        a = np.asarray(img.convert("RGB"), dtype=np.uint16)
        px = ((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)
        if self.stride == W * 2:
            self.mm[:] = px.astype("<u2").tobytes()
        else:
            for y in range(H):
                self.mm[y * self.stride:y * self.stride + W * 2] = px[y].astype("<u2").tobytes()

    def close(self):
        self.mm[:] = self.saved
        self.mm.close()
        self.f.close()


DEFAULT_SINK = "@DEFAULT_SINK@"
_SINK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+\-]*$")


def _sink_arg(sink):
    """Validated, shell-quoted pactl sink argument; bad names fall back to @DEFAULT_SINK@."""
    if sink is None:
        sink = DEFAULT_SINK
    sink = str(sink)
    if sink != DEFAULT_SINK and (len(sink) > 160 or not _SINK_RE.fullmatch(sink)):
        sink = DEFAULT_SINK
    return shlex.quote(sink)


def volume_cmds(sink=None):
    """Fn volume shell commands for sink (PipeWire's default sink when sink is None)."""
    s = _sink_arg(sink)
    base = {"volumeup": f"pactl set-sink-mute {s} 0; pactl set-sink-volume {s} +5%;"
                        f" v=$(pactl get-sink-volume {s} | grep -o '[0-9]*%' | head -1 | tr -d %);"
                        f' [ "${{v:-0}}" -gt 100 ] && pactl set-sink-volume {s} 100%',
            "volumedown": f"pactl set-sink-mute {s} 0; pactl set-sink-volume {s} -5%",
            "mute": f"pactl set-sink-mute {s} toggle"}
    # remember the level for the next app start (osd.h vol_restore reads ~/.czvolume: "percent muted")
    save = (f"; v=$(pactl get-sink-volume {s} | grep -o '[0-9]*%' | head -1 | tr -d %);"
            f" m=$(pactl get-sink-mute {s} | grep -q yes && echo 1 || echo 0);"
            ' [ "${v:-0}" -gt 100 ] && v=100;'
            ' [ -n "$v" ] && echo "$v $m" > "$HOME/.czvolume"')
    return {k: "{ " + c + "; }" + save for k, c in base.items()}


VOL_CMDS = volume_cmds()   # legacy callers (volume=False / no sink) keep the default-sink behaviour


def run_volume_cmd(cmd):
    """Run a volume shell command; CZDJ_VOL_FAKE logs it instead of touching real audio."""
    fake = os.environ.get("CZDJ_VOL_FAKE")
    if fake:
        try:
            with open(os.path.expanduser(fake), "a", encoding="utf-8") as f:
                f.write(cmd + "\n")
        except OSError:
            pass
        return None
    return subprocess.Popen(["sh", "-c", cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# Keyboard selection. The internal tca8418 matrix keeps priority; a paired Bluetooth HID
# keyboard is accepted only if it really reports a keyboard key set (never a mouse or the
# USB audio consumer-control HID). Numbers are stable Linux input-event codes.
_EV_KEY = 0x01
_KEY_A, _KEY_Z = 30, 56
_KEY_ENTER, _KEY_SPACE = 28, 57
_MOUSE_BUTTONS = frozenset((0x110, 0x111, 0x112, 0x113, 0x114, 0x115))
_BUS_BLUETOOTH = 0x05
_INTERNAL_HINT = "tca8418"
_KEYBOARD_HINTS = ("keyboard", "keybd", "kbd", "input-keyboard", "bluetooth")
_NOT_KEYBOARD_HINTS = ("consumer control", "audio", "headset", "headphone",
                       "mouse", "trackpad", "touchpad", "pointing")


def _text(v):
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return str(v) if v is not None else ""


def _close_quietly(dev):
    try:
        dev.close()
    except (AttributeError, OSError, ValueError):
        pass


def _cap_codes(dev, ev_type):
    """Codes reported for one evdev event type, tolerant of missing/failed caps()."""
    try:
        caps = dev.capabilities() if hasattr(dev, "capabilities") else {}
    except (OSError, ValueError):
        return frozenset()
    if not isinstance(caps, dict):
        return frozenset()
    codes = caps.get(ev_type, ())
    try:
        return frozenset(codes)
    except TypeError:
        return frozenset()


def _keyboard_hint_score(dev, name):
    """>0 means keyboard-like name/transport; 0 means no positive keyboard identity."""
    lower = name.lower()
    if any(h in lower for h in _NOT_KEYBOARD_HINTS):
        return None
    info = getattr(dev, "info", None)
    bus = getattr(info, "bustype", None)
    score = 2 if bus == _BUS_BLUETOOTH else 0
    score += sum(1 for h in _KEYBOARD_HINTS if h in lower)
    return score


def _is_keyboard_caps(dev, name):
    """Require a real letter-key set plus a keyboard/Bluetooth identity."""
    if not _keyboard_hint_score(dev, name):
        return False
    keys = _cap_codes(dev, _EV_KEY)
    letters = sum(1 for code in range(_KEY_A, _KEY_Z + 1) if code in keys)
    if letters < 20 or _KEY_ENTER not in keys or _KEY_SPACE not in keys:
        return False
    # A mouse with a few extra keys must never be chosen as the keyboard.
    if keys & _MOUSE_BUTTONS and letters < 26:
        return False
    return True


def _device_identity(dev, kind, name):
    """Identity for an optional toast/status line; no extra device I/O."""
    info = getattr(dev, "info", None)
    fields = []
    for attr in ("bustype", "vendor", "product", "version"):
        v = getattr(info, attr, None)
        fields.append(f"{int(v):04x}" if isinstance(v, int) else "----")
    ident = ":".join(fields)
    path = _text(getattr(dev, "path", ""))
    desc = f"{kind} keyboard {name!r} ({path}"
    desc += f", {ident}" if ident.strip(":") else ""
    return {"kind": kind, "name": name, "path": path, "id": ident,
            "description": desc + ")"}


def _select_keyboard():
    """Internal matrix first; otherwise the best named/BT keyboard-capable HID."""
    candidates = []
    for p in evdev.list_devices():
        try:
            d = evdev.InputDevice(p)
        except (OSError, ValueError):
            continue
        name = _text(getattr(d, "name", ""))
        if _INTERNAL_HINT in name.lower():
            for _, other in candidates:
                _close_quietly(other)
            return d, _device_identity(d, "internal", name)
        if _is_keyboard_caps(d, name):
            candidates.append((_keyboard_hint_score(d, name), d))
        else:
            _close_quietly(d)
    if not candidates:
        raise SystemExit("keyboard not found (no tca8418 or Bluetooth HID keyboard)")
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    chosen = candidates[0][1]
    for _, other in candidates[1:]:
        _close_quietly(other)
    return chosen, _device_identity(chosen, "bluetooth", _text(getattr(chosen, "name", "")))


class Keys:
    def __init__(self, volume=True, sink=None):
        """volume: the Fn volume keys set the volume here (we grab the keyboard, so the system
        never sees them) and are not passed on; False passes them on (the radio does its own).
        sink: optional sink name (or callable returning one) for those keys; None = default sink."""
        self.volume = volume
        self.sink = sink
        self.on_up = None  # opt-in: called with the key name on release
        self.dev, self.device_info = _select_keyboard()
        self.identity = self.device_info
        self.device_kind = self.device_info["kind"]
        self.device_name = self.device_info["name"]
        self.device_path = self.device_info["path"]
        self.device_id = self.device_info["id"]
        self.grab()
        # drop anything already queued (the key that launched us)
        try:
            while self.dev.read_one():
                pass
        except (BlockingIOError, OSError):
            pass

    def _sink(self):
        return self.sink() if callable(self.sink) else self.sink

    def vol(self):
        """Fresh command set: a callable sink can change (e.g. Bluetooth connects) mid-session."""
        return volume_cmds(self._sink())

    def poll(self, timeout):
        """Yields key names (e.g. 'up', 'enter', 'esc', 'a') on press and auto-repeat."""
        try:
            if not select.select([self.dev.fd], [], [], timeout)[0]:
                return
        except (OSError, ValueError):            # the keyboard was unplugged (USB or Bluetooth)
            return
        cmds = self.vol() if self.volume else None
        try:
            for e in self.dev.read():
                if e.type == evdev.ecodes.EV_KEY and (e.value in (1, 2) or (e.value == 0 and self.on_up)):
                    n = evdev.ecodes.KEY.get(e.code, "")
                    if isinstance(n, (list, tuple)):
                        n = n[0]
                    n = n.removeprefix("KEY_").lower()
                    if e.value == 0:
                        if not (self.volume and n in cmds):
                            self.on_up(n)
                        continue
                    if self.volume and n in cmds:
                        if e.value == 1 or n != "mute":
                            run_volume_cmd(cmds[n])
                        continue
                    yield n
        except OSError:                           # BlockingIOError, or the device went away
            return

    def grab(self):
        """Keys come only to us (the launcher behind must not see them)."""
        try:
            self.dev.grab()
        except OSError:
            pass

    def ungrab(self):
        """Before running a game that reads the keyboard itself."""
        try:
            self.dev.ungrab()
        except OSError:
            pass

    def close(self):
        self.ungrab()
        self.dev.close()

    def describe(self):
        """One-line identity for a toast/status line (which keyboard is driving ZeroJ)."""
        return self.device_info["description"]


# per-emulator settings and recently played list: ~/.config/cardputerzero/emu-<name>.json
RECENT_MAX = 12


def _emu_path(name):
    return os.path.expanduser(f"~/.config/cardputerzero/emu-{name}.json")


def emu_load(name):
    import json
    try:
        with open(_emu_path(name)) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def emu_save(name, d):
    import json
    p = _emu_path(name)
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + ".tmp", "w") as f:
            json.dump(d, f, indent=0)
        os.replace(p + ".tmp", p)
    except OSError:
        pass


def recent_add(d, path):
    """Put path (a full path) first in d['recent']."""
    r = [p for p in d.get("recent", []) if p != path]
    d["recent"] = ([path] + r)[:RECENT_MAX]


def recent_list(d):
    """The recently played paths that still exist."""
    return [p for p in d.get("recent", []) if os.path.isfile(p)]
