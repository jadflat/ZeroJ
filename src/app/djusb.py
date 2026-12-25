"""ZeroJ USB drives: find USB partitions (lsblk) and mount them (udisksctl, read-only, where the app's
session may do that without a password), so a USB stick or disk browses like a music folder. ZeroJ never
writes to it; a drive the desktop or gvfs mounted may itself be writable.

The desktop's gvfs auto-mounts a drive the moment it is plugged in. We never unmount an already-mounted
drive: the read-only remount needs polkit, which the app's session may not have, and a failed remount left
the stick unmounted and unopenable. An unmounted drive is mounted read-only with udisksctl if that is
allowed, otherwise through gvfs (`gio mount -d`), which the session can do without polkit. ZeroJ itself
never writes to a USB drive. Decks play the decoded audio from the
card's cache, so pulling the drive does not stop a playing track.
CZDJ_USB_FAKE=<json file> (PC tests): [{"path", "label", "size", "dir"}] stand in for the drives."""
import json, os, re, subprocess

FAKE = os.environ.get("CZDJ_USB_FAKE")
TRANS = tuple(os.environ.get("CZDJ_USB_TRAN", "usb").split(","))
AUDIO = (".mp3", ".flac", ".wav", ".m4a", ".aac", ".ogg", ".opus", ".aiff", ".aif", ".wma", ".alac", ".mp4", ".vgm", ".vgz", ".sid", ".mid", ".midi", ".kar",
         ".s98", ".gym", ".spc", ".nsf", ".nsfe", ".kss", ".gbs", ".hes", ".ay", ".sap", ".mod", ".xm", ".it", ".s3m")


def _lsblk():
    try:
        r = subprocess.run(["lsblk", "-J", "-o", "PATH,FSTYPE,LABEL,SIZE,MOUNTPOINT,TRAN"],
                           capture_output=True, text=True, timeout=5)
        return json.loads(r.stdout).get("blockdevices", [])
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def drives():
    """[(dev, label, size, mountpoint or '')] of the USB partitions with a file system"""
    if FAKE:
        try:
            return [(d["path"], d["label"], d["size"], d.get("mounted", "")) for d in json.load(open(FAKE))]
        except (OSError, ValueError, KeyError):
            return []
    out = []
    devs = _lsblk()
    # Some lsblk builds return a flat list: a partition (/dev/sda1) has no TRAN of its own.
    # Inherit it from its parent USB device (/dev/sda), as the tree form would.
    parents = [(d.get("path") or "", d.get("tran")) for d in devs if d.get("tran") in TRANS]

    def tran_of(d, inherited):
        t = d.get("tran") or inherited
        if not t:
            p = d.get("path") or ""
            t = next((tt for pp, tt in parents if p != pp and p.startswith(pp)), None)
        return t or ("loop" if os.path.basename(d.get("path") or "").startswith("loop") else None)

    def walk(devs, tran):
        for d in devs:
            t = tran_of(d, tran)
            fs = d.get("fstype")
            if t in TRANS and fs and fs not in ("swap", "crypto_LUKS", "LVM2_member", "linux_raid_member"):
                mp = d.get("mountpoint") or ""
                label = d.get("label") or os.path.basename(mp) or os.path.basename(d["path"])
                out.append((d["path"], label, d.get("size") or "", mp))
            walk(d.get("children") or [], t)
    walk(devs, None)
    return out


def mount(dev):
    """(mountpoint, '') once dev is mounted, else ('', error). Never unmounts a live mount."""
    if FAKE:
        for d in json.load(open(FAKE)):
            if d["path"] == dev:
                return d["dir"], ""
        return "", "drive gone"
    for p, _, _, mp in drives():
        if p == dev and mp:
            return mp, ""                      # already mounted: use it as it is (we never write to it)
    err = ""
    try:
        r = subprocess.run(["udisksctl", "mount", "-b", dev, "-o", "ro", "--no-user-interaction"],
                           capture_output=True, text=True, timeout=20)
        if r.returncode:
            err = (r.stderr or r.stdout).strip()
    except (OSError, subprocess.SubprocessError) as e:
        err = str(e)
    for p, _, _, mp in drives():
        if p == dev and mp:
            return mp, ""
    # udisksctl needs polkit in some sessions; gvfs can mount the drive without it
    try:
        env = os.environ.copy()
        run = env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % getattr(os, "getuid", lambda: 0)())
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", "unix:path=%s/bus" % run)
        r = subprocess.run(["gio", "mount", "-d", dev], capture_output=True, text=True,
                           timeout=20, env=env)
        if r.returncode and not err:
            err = (r.stderr or r.stdout).strip()
    except (OSError, subprocess.SubprocessError) as e:
        err = err or str(e)
    for p, _, _, mp in drives():
        if p == dev and mp:
            return mp, ""
    t = err or "could not mount"
    m = re.search(r"GDBus\.Error:[\w.]+: (.*)", t)
    return "", (m.group(1) if m else t.splitlines()[-1])[:60]


def _ro(mp):
    """is the mount at mp read-only (/proc/mounts)"""
    try:
        for ln in open("/proc/mounts"):
            f = ln.split()
            if len(f) > 3 and f[1].replace("\\040", " ") == mp:
                return "ro" in f[3].split(",")
    except OSError:
        pass
    return False


def _udisks(*args):
    try:
        return subprocess.run(["udisksctl", *args, "--no-user-interaction"], capture_output=True,
                              timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def rekordbox(mp):
    """is mp a Rekordbox export? Its music lives in a top-level Contents/ folder"""
    c = os.path.join(mp, "Contents")
    if not os.path.isdir(c):
        return False
    try:
        for n in os.listdir(c):
            if os.path.isdir(os.path.join(c, n)) or n.lower().endswith(AUDIO):
                return True
    except OSError:
        pass
    return False


def root_of(path, mounts):
    """the mount point of mounts that holds path, else None"""
    a = os.path.abspath(path)
    for mp in mounts:
        m = os.path.abspath(mp)
        if a == m or a.startswith(m.rstrip(os.sep) + os.sep):
            return mp
    return None
