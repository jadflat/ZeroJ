#!/usr/bin/env python3
"""Launcher helper for /usr/bin/cz-dj (HDMI output mode).

Store edition (no root, no system or user units of its own). Called by the shell wrapper AFTER it
pauses APPLaunch. It reads the same czdj.json the app writes, validates hdmi_mode without eval/shell,
applies the launcher-side HDMI state, installs this user's WirePlumber settings once, and starts
czdj.py (beside this file) as a child. "--cleanup" puts the HDMI state back and gives back the radios
the app paused; it runs here when the app ends and again from the wrapper (the second time does
nothing). "--remove-settings" takes the WirePlumber files out of the user's settings again.

NATIVE 1080 (default) -> CZDJ_HIRES=1 / CZDJ_SCALE=6 (the app draws on the HDMI screen too);
                         needs a connected monitor with a 1920x1080 16 bpp framebuffer,
                         else as MIRROR.
MIRROR                -> hvs_mirror (beside this file, started with --mirror) when it is present
                         and executable: the VC4 overlay plane, atomic page flips, ~60 fps. It needs
                         DRM master; if it cannot start or exits 1 (no master / cannot present) we
                         drop to fb_mirror (CPU) for the rest of this session - never both at once,
                         restarts still throttled to one per 2 s, and a helper we stop ourselves on
                         shutdown is not a failure. CZDJ_MIRROR_BIN pins the binary and skips HVS.
                         Either child is run as ours at nice 19 and dies with this process.
OFF                   -> HDMI blanked; built-in panel only.
PANEL (not a setting) -> the chosen mode cannot work here: panel only, HDMI left alone.

Offline tests: tests/test_czdj_launch.py. Knobs: CZDJ_WRAPPER_CMD (command hook for systemctl/dd),
CZDJ_WRAPPER_PYTHON / CZDJ_WRAPPER_APP (fake interpreter / app), CZDJ_LAUNCH_SYS (fake /sys),
CZDJ_MIRROR_BIN (fake mirror, hard override: no HVS preference), CZDJ_FB_BIN / CZDJ_HVS_BIN (move
the default CPU mirror / HVS helper), CZDJ_WP_DIR (the WirePlumber settings folder),
CZDJ_LAUNCH_STATE (state file).
No shell=True anywhere.
"""
import glob
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time

import djbt
import djradio

HERE = os.path.dirname(os.path.abspath(__file__))
MODES = ("MIRROR", "NATIVE 1080", "OFF")
DEFAULT = "NATIVE 1080"     # 0.3.59: no hdmi_mode saved yet
PANEL = "PANEL"             # unreadable cfg / mode not possible here: touch nothing
SERVICE = "cz-hdmi-mirror.service"    # a mirror unit this user may already have: not ours, only paused
MIRROR_EVERY = 2.0                      # restart fb_mirror at most this often
WP_CONF = "60-cz-dj.conf"
WP_FILES = (WP_CONF, "61-czdj-btbuf.conf")   # the second is written by the app (esc > BT buffer)
PANEL_SIZE = (320, 170)
NATIVE_SIZE = (1920, 1020)  # the app's 320x170 times 6
CFG_ENV = "CZDJ_CFG"
CFG_FALLBACK = "~/.config/cardputerzero/czdj.json"
CMD_HOOK = "CZDJ_WRAPPER_CMD"          # optional fake command (receives the real argv as arguments)
PY_OVERRIDE = "CZDJ_WRAPPER_PYTHON"    # tests: an interpreter that only logs the environment
APP_OVERRIDE = "CZDJ_WRAPPER_APP"      # tests: a fake app that only logs the environment
PY_REAL = "/usr/bin/python3"
APP_REAL = os.path.join(HERE, "czdj_run.py")      # 0.8.70: czdj.py from a cached compile
CMD_TIMEOUT = 3                       # no service command may hang the launch


def cfg_path():
    return os.environ.get(CFG_ENV) or os.path.expanduser(CFG_FALLBACK)


def read_mode():
    """Short-lived, read-only JSON check: tiny files only, whitelist result, fail closed to PANEL."""
    try:
        if os.path.getsize(cfg_path()) > (1 << 20):     # never parse a huge/corrupt cfg at launch
            return PANEL
        with open(cfg_path(), encoding="utf-8") as f:
            d = json.load(f)
        v = d.get("hdmi_mode", DEFAULT) if isinstance(d, dict) else PANEL
        if not isinstance(v, str):
            return PANEL
        v = " ".join(v.strip().upper().split())         # tolerate case/space variants from older cfgs
        if v == "NATIVE":
            v = "NATIVE 1080"
        return v if v in MODES else PANEL
    except FileNotFoundError:                        # first launch: no cfg yet
        return DEFAULT
    except (OSError, ValueError, TypeError):
        return PANEL


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def framebuffers():
    """[(device, width, height, bpp, stride)] from sysfs (fb numbers can swap: go by geometry)"""
    out = []
    root = os.path.join(os.environ.get("CZDJ_LAUNCH_SYS", "/sys"), "class", "graphics")
    for d in sorted(glob.glob(os.path.join(root, "fb[0-9]*"))):
        try:
            w, h = (int(v) for v in _read(os.path.join(d, "virtual_size")).split(","))
            bpp = int(_read(os.path.join(d, "bits_per_pixel")))
            stride = int(_read(os.path.join(d, "stride")) or w * bpp // 8)
        except ValueError:
            continue
        out.append(("/dev/" + os.path.basename(d), w, h, bpp, stride))
    return out


def hdmi_fbs():
    return [f for f in framebuffers() if (f[1], f[2]) != PANEL_SIZE]


def native_ok():
    """a connected monitor with a framebuffer the app can draw 6x on"""
    root = os.path.join(os.environ.get("CZDJ_LAUNCH_SYS", "/sys"), "class", "drm")
    st = [_read(p) for p in glob.glob(os.path.join(root, "card*-HDMI*", "status"))]
    if st and "connected" not in st:
        return False
    return any(f[1] >= NATIVE_SIZE[0] and f[2] >= NATIVE_SIZE[1] and f[3] == 16 for f in hdmi_fbs())


def mirror_bin():
    """a hard override: one exact helper, no HVS preference"""
    return os.environ.get("CZDJ_MIRROR_BIN")


def hvs_bin():
    return os.environ.get("CZDJ_HVS_BIN") or os.path.join(HERE, "hvs_mirror")


def fb_bin():
    return os.environ.get("CZDJ_FB_BIN") or os.path.join(HERE, "fb_mirror")


def hvs_ok():
    p = hvs_bin()
    return os.path.isfile(p) and os.access(p, os.X_OK)


def has_mirror():
    if mirror_bin():
        return os.path.isfile(mirror_bin())
    return os.path.isfile(fb_bin()) or hvs_ok()


def _die_with_parent():
    try:
        import ctypes
        ctypes.CDLL(None).prctl(1, signal.SIGKILL)      # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass


def mirror_log():
    p = os.environ.get("CZDJ_MIRROR_LOG")
    if p:
        return p
    base = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    return os.path.join(base, "cz-dj-mirror.log")


def start_mirror(path, args=()):
    """the child process, or None. Its output goes to mirror_log() (fps / plane / errors)."""
    argv = [path] + list(args)
    if path.lower().endswith(".py"):
        argv = [sys.executable, "-B", path] + list(args)
    kw = {}
    if sys.platform.startswith("linux"):
        kw["preexec_fn"] = _die_with_parent
        if os.path.exists("/usr/bin/nice"):
            argv = ["/usr/bin/nice", "-n", "19"] + argv
    log = None
    try:
        log = open(mirror_log(), "ab", buffering=0)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        log.write((f"[{stamp}] " + " ".join(argv) + "\n").encode())
    except OSError:
        log = None
    try:
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log or subprocess.DEVNULL,
                                stderr=log or subprocess.DEVNULL, **kw)
    except OSError:
        return None
    finally:
        if log is not None:
            log.close()


def stop_mirror(p):
    if p is None or p.poll() is not None:
        return
    p.terminate()
    try:
        p.wait(2)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()


def wp_dir():
    p = os.environ.get("CZDJ_WP_DIR")
    if p:
        return p
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "wireplumber", "wireplumber.conf.d")


def ensure_wireplumber():
    """first run: this user's WirePlumber settings (Bluetooth audio outside a login seat; streams stay
    on their sink). 0.8.26: an older ZeroJ copy is brought up to date; a file someone else wrote is left
    alone. True when it was written (WirePlumber restarted)."""
    dst = os.path.join(wp_dir(), WP_CONF)
    try:
        with open(os.path.join(HERE, WP_CONF), "rb") as f:
            data = f.read().replace(b"\r\n", b"\n")
        if os.path.exists(dst):
            with open(dst, "rb") as f:
                old = f.read()
            if old == data or not old.startswith(b"# ZeroJ"):
                return False
        os.makedirs(wp_dir(), exist_ok=True)
        with open(dst + ".tmp", "wb") as f:
            f.write(data)
        os.replace(dst + ".tmp", dst)
    except OSError:
        return False
    if run(["systemctl", "--user", "try-restart", "wireplumber.service"], 10) == 0:
        time.sleep(float(os.environ.get("CZDJ_WP_SETTLE", "2")))
    return True


def remove_wp_files():
    """# 0.8.89 store: take ZeroJ's WirePlumber files out (shared by --remove-settings and the menu)"""
    gone = []
    for name in WP_FILES:
        p = os.path.join(wp_dir(), name)
        try:
            os.remove(p)
            gone.append(p)
        except OSError:
            pass
    if gone:
        run(["systemctl", "--user", "try-restart", "wireplumber.service"], 10)
    return gone


def remove_settings():
    cleanup()
    gone = remove_wp_files()
    print("removed: " + (", ".join(gone) or "nothing"))
    print("kept: ~/.config/cardputerzero (settings), ~/djmusic, ~/djmix")


def resolve(mode):
    """the saved mode, or PANEL when this device cannot do it"""
    if mode == "MIRROR" and not has_mirror():
        return PANEL
    if mode == "NATIVE 1080" and not native_ok():
        return PANEL
    return mode


def run(argv, secs=CMD_TIMEOUT):
    """Fixed argv only; a hook, if set, is called with argv as its own arguments. Never a shell.
    Returns the exit status (None: could not run)."""
    hook = os.environ.get(CMD_HOOK)
    if not hook:
        cmd = list(argv)
    elif hook.lower().endswith(".py"):
        cmd = [sys.executable, "-B", hook] + list(argv)   # fake hooks are plain Python scripts
    else:
        cmd = [hook] + list(argv)
    try:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=secs, check=False).returncode
    except (OSError, subprocess.SubprocessError):
        return None                                     # no such command or service: still launch


def state_path():
    p = os.environ.get("CZDJ_LAUNCH_STATE")
    if p:
        return p
    d = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    return os.path.join(d, "cz-dj-hdmi.json")


def blank():
    for dev, _w, h, _bpp, stride in hdmi_fbs():
        # nocreat avoids making a file if the device is gone
        run(["dd", "if=/dev/zero", "of=" + dev, f"bs={stride}", f"count={h}",
             "conv=nocreat,notrunc", "status=none"])


def apply(mode):
    if mode == PANEL:
        return
    active = run(["systemctl", "--user", "is-active", "--quiet", SERVICE]) == 0
    try:                                               # atomic: a kill mid-write left cleanup nothing to undo
        with open(state_path() + ".tmp", "w") as f:
            json.dump({"mirror": active}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(state_path() + ".tmp", state_path())
    except OSError:
        pass
    if active:                                         # two mirrors, or one over the app's own picture
        run(["systemctl", "--user", "stop", SERVICE])
    if mode == "OFF":
        blank()


def unpin():
    """an adaptor chosen for an output blocks that device on the other one only while the app runs: give
    it back here too (the app was killed, or its settings are being removed)"""
    def plain(name):
        return re.sub(r"^LE[_-]", "", str(name or "").strip())
    try:
        if os.path.getsize(cfg_path()) > (1 << 20):
            return
        with open(cfg_path(), encoding="utf-8") as f:
            names = json.load(f).get("bt_pinned")
        if not isinstance(names, list) or not names:
            return
        names = {plain(n) for n in names}
        devs = [(path, i[djbt.DEVICE_IF]) for path, i in djbt.bluez()[0].items() if djbt.DEVICE_IF in i]
        macs = {d.get("Address") for _, d in devs if plain(d.get("Alias") or d.get("Name")) in names}
        for path, d in devs:
            if d.get("Address") in macs and d.get("Blocked"):
                djbt._set(path, djbt.DEVICE_IF, "Blocked", False)
    except (OSError, ValueError, TypeError, AttributeError):
        pass


def cleanup():
    """undo apply(): the HDMI screen blanked, a mirror unit that was running started again, and the
    radios the app paused and the blocked Bluetooth pairings given back"""
    djradio.restore()
    unpin()
    try:
        with open(state_path()) as f:
            state = json.load(f)
        os.remove(state_path())
    except (OSError, ValueError):
        return
    blank()
    if isinstance(state, dict) and state.get("mirror"):
        time.sleep(0.3)
        run(["systemctl", "--user", "start", SERVICE])


def child_env(mode):
    env = os.environ.copy()
    env["CZDJ_HDMI_MODE"] = mode                       # informational; the app uses HIRES/SCALE
    # 0.8.5: start the video capture before the user asks for it. The H.264 encoder
    # needs ~28 MB of CMA when it opens, and CMA is nearly full on this board, so
    # starting it at the Record press made the audio thread fault and the picture
    # stall for a moment. The warm capture pays that cost while the app is idle.
    env["CZDJ_E_VIDEO_WARM"] = "1"
    if mode == "NATIVE 1080":
        env["CZDJ_HIRES"] = "1"
        env["CZDJ_SCALE"] = "6"
    else:
        env.pop("CZDJ_HIRES", None)                    # clear inherited hires from an older launcher
        env.pop("CZDJ_SCALE", None)
    return env


def main():
    if sys.argv[1:] == ["--cleanup"]:
        cleanup()
        return 0
    if sys.argv[1:] == ["--remove-settings"]:
        remove_settings()
        return 0
    cleanup()                                          # left over from a run that was killed
    mode = read_mode()
    if mode == "NATIVE 1080" and not native_ok():
        mode = "MIRROR"                                # the mirror waits for a monitor and fits any size
    mode = resolve(mode)
    child, asked = [None], []

    def quit_app(*a):
        """TERM, HUP, INT: ask the app to quit (it saves), wait; kill it after 10 s"""
        asked.append(1)
        if child[0] is not None and child[0].poll() is None:
            child[0].terminate()
            if hasattr(signal, "alarm"):
                signal.alarm(10)

    def kill_app(*a):
        if child[0] is not None:
            child[0].kill()

    for name in ("SIGTERM", "SIGHUP", "SIGINT"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), quit_app)
    if hasattr(signal, "SIGALRM"):
        signal.signal(signal.SIGALRM, kill_app)
    python = os.environ.get(PY_OVERRIDE) or PY_REAL
    app = os.environ.get(APP_OVERRIDE) or APP_REAL
    args = [python, "-B", app] + sys.argv[1:]
    cwd = os.path.dirname(app) or None
    mirror = None
    try:
        ensure_wireplumber()
        apply(mode)
        if asked:
            return 143
        child[0] = subprocess.Popen(args, env=child_env(mode), cwd=cwd)
        if asked:                                       # asked while it was starting
            quit_app()
        if mode != "MIRROR":
            return child[0].wait()
        last = -MIRROR_EVERY
        # 0.8.1: prefer the HVS overlay plane; a hard CZDJ_MIRROR_BIN override skips the choice.
        # HVS exit 1 (no DRM master / cannot present) or a failed start drops to the CPU mirror for
        # the rest of the session. A clean exit (a screen changed) restarts the same helper.
        use_hvs = not mirror_bin() and hvs_ok()
        while True:
            if (mirror is None or mirror.poll() is not None) and time.monotonic() - last >= MIRROR_EVERY:
                if use_hvs and mirror is not None and mirror.returncode not in (0, None):
                    use_hvs = False                     # HVS refused: CPU mirror from here on
                last = time.monotonic()
                if mirror_bin():
                    mirror = start_mirror(mirror_bin())
                elif use_hvs:
                    mirror = start_mirror(hvs_bin(), ("--mirror",))
                    if mirror is None:
                        use_hvs, mirror = False, start_mirror(fb_bin())
                else:
                    mirror = start_mirror(fb_bin())
            try:
                return child[0].wait(0.5)
            except subprocess.TimeoutExpired:
                pass
    except OSError:
        return 127
    finally:
        stop_mirror(mirror)
        cleanup()


if __name__ == "__main__":
    sys.exit(main())
