"""ZeroJ network music: browse an SMB share (a NAS) with smbclient and copy tracks to the card to play.

Settings in the cfg under "net": host, share, user. The password is kept apart in an smbclient auth file
(~/.config/cardputerzero/czdj-nas.auth, mode 600), never in the cfg.
A track is copied to <cache>/net/<host>/<share>/<path> (kept, oldest dropped past NET_CAP) and then
analysed and played like any local track, so playback never touches the network.

Fail-safes (the NAS is only ever read):
- every smbclient call is built by _cmd, which allows only "ls" and "get" (to the card or stdout);
  smbclient has no other way to change a share, so nothing is ever written, renamed or deleted there
- smbclient's -c splits commands at ';' even inside quotes, so a path or file name with ';', '"' or a
  control character is refused (and not listed): a NAS file name can't smuggle in a second command
- after "wrong user or password" the same login is not sent again until host/user/password change (or
  Test connection is pressed), so a stale password can't trip a NAS's auto-block (10 failures / 5 min)
- a copy can only land under <cache>/net (no '..' path parts)"""
import hashlib, os, re, socket, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor

AUTH = os.path.expanduser(os.environ.get("CZDJ_NET_AUTH", "~/.config/cardputerzero/czdj-nas.auth"))
NET_CAP = 4 << 30                       # copied tracks kept on the card
TIMEOUT = 20
GET_TIMEOUT = 600                            # 0.3.51: a whole paced get (see _cmd)
GET_PROTO = os.environ.get("CZDJ_SMB_GET", "SMB2_02")
# smbclient's ls: "  name    DAH   1234  Mon Nov 25 10:00:00 2024"
_LS = re.compile(r"^  (.+?)\s+([A-Z]*)\s+(\d+)\s+(\w{3} \w{3}\s+\d+ \d\d:\d\d:\d\d \d{4})$")


_KEY = re.compile(r"[0-9a-f]{8}")
_EXTRA = {}                              # (host, share) of an extra NAS location -> its login key


def set_extra(m):
    """0.8.118: the app's extra NAS locations, {(host, share): key}, so a copy, a listing or a stream of one
    of them logs in with that location's own login (the main NAS keeps the main file)"""
    _EXTRA.clear()
    _EXTRA.update({k: v for k, v in m.items() if _KEY.fullmatch(str(v))})


def auth_path(host=None, share=None, key=None):
    """0.8.117: an extra NAS location has its own login file (czdj-nas-<key>.auth beside the main one), kept
    by location, not by host: a second share on the main NAS's server does not change the main login.
    The file need not exist yet (no login: guest)."""
    if key is None and host is not None:
        key = _EXTRA.get((host, share))
    if key and _KEY.fullmatch(str(key)):
        return os.path.join(os.path.dirname(AUTH), "czdj-nas-" + key + ".auth")
    return AUTH


def drop_auth(key):
    """a removed location's login goes with it"""
    if key and _KEY.fullmatch(str(key)):
        try:
            os.remove(auth_path(key=key))
        except OSError:
            pass


def read_auth(host=None, share=None, key=None):
    """(user, password) from the auth file"""
    u = p = ""
    try:
        for ln in open(auth_path(host, share, key)):
            k, _, v = ln.rstrip("\n").partition("=")
            if k.strip() == "username":
                u = v.strip()
            elif k.strip() == "password":
                p = v[1:] if v.startswith(" ") else v   # 0.8.92: only the one space write_auth puts there
    except OSError:
        pass
    return u, p


def write_auth(user, password, key=None):
    """key given: that location's own login file (0.8.117), else the main one"""
    path = auth_path(key=key)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    user, password = (str(x).replace("\r", "").replace("\n", "") for x in (user, password))   # 0.8.92: one line each
    with os.fdopen(fd, "w") as f:
        f.write(f"username = {user}\npassword = {password}\n")
    os.replace(path + ".tmp", path)


# 0.3.43: a copy while a deck plays must not take the radio from Bluetooth audio. A 64 KB receive buffer caps
# the TCP window, so the NAS sends in short bursts the pacer spreads out; nice/ionice keep it off the CPU/SD.
LOWPRI = ["nice", "-n", "19", "ionice", "-c3"] if os.name == "posix" and os.path.exists("/usr/bin/ionice") else []
SOCK = ["--option=socket options=TCP_NODELAY SO_RCVBUF=65536"]


def _base(host, share=None, key=None):
    a = LOWPRI + ["smbclient", "-m", "SMB3", "-t", str(TIMEOUT)] + SOCK
    u, _ = read_auth(host, share, key)
    return a + (["-A", auth_path(host, share, key)] if u else ["-N"])


class Unsafe(ValueError):
    pass


_BAD = re.compile(r'[;"\\\x00-\x1f\x7f]')
_HOST = re.compile(r"[A-Za-z0-9._-]+")
VERBS = ("ls", "get")


def safe(s):
    """a share, path or file name smbclient can be given (no ';', '"', '\\' or control characters)"""
    return not _BAD.search(s)


def _cmd(host, share, verb, path, dest=None, key=None):
    """the one smbclient command line used for a share: only ls / get, only safe names"""
    if verb not in VERBS:
        raise Unsafe("not allowed: " + verb)
    if not _HOST.fullmatch(host or ""):
        raise Unsafe("bad host name")
    if not share or not safe(share) or not safe(path) or \
            dest and dest != "-" and not safe(dest.replace(os.sep, "/")):
        raise Unsafe("unsafe name skipped")
    line = f"{verb} {_q(path)}"
    a = _base(host, share, key)
    if verb == "get":
        line += " -" if dest == "-" else f' "{dest}"'
        # 0.3.51: -t is smbclient's limit for the WHOLE get, so a paced copy over 8 MB (20 s at 400 KB/s) died
        # with "no answer"; the Fetch / Stream watchdogs still stop a copy that makes no progress for TIMEOUT.
        # SMB 2.0.2 reads 64 KB at a time, so the pacer holds the radio under 1 MB/s; SMB3 pulled the whole
        # track at 4.6 MB/s first (the stutter). Both measured on the Pi with nastest.py.
        a[a.index("-t") + 1] = str(GET_TIMEOUT)
        a[a.index("-m") + 1] = GET_PROTO
    return a + ["//" + host + "/" + share, "-c", line]


_LOCKED = set()                          # logins the NAS refused: (host, user, sha1(password))


def _login(host, share=None, key=None):
    u, p = read_auth(host, share, key)
    return host, u, hashlib.sha1(p.encode()).hexdigest()


def locked(host, share=None):
    return _login(host, share) in _LOCKED


LOCK_MSG = "wrong user or password (not retried: fix it in esc > Network)"


def _err(out):
    m = re.search(r"NT_STATUS_\w+", out)
    if not m:
        return out.strip().splitlines()[-1] if out.strip() else "no answer"
    return {"NT_STATUS_LOGON_FAILURE": "wrong user or password",
            "NT_STATUS_BAD_NETWORK_NAME": "no such share",
            "NT_STATUS_ACCESS_DENIED": "access denied",
            "NT_STATUS_IO_TIMEOUT": "no answer (host off?)",
            "NT_STATUS_HOST_UNREACHABLE": "host unreachable",
            "NT_STATUS_CONNECTION_REFUSED": "connection refused",
            "NT_STATUS_OBJECT_NAME_NOT_FOUND": "not found",
            "NT_STATUS_OBJECT_PATH_NOT_FOUND": "not found"}.get(m.group(0), m.group(0)[10:].lower().replace("_", " "))


def _run(host, args, force=False, timeout=TIMEOUT + 10, share=None, key=None):
    k = _login(host, share, key)
    if k in _LOCKED and not force:
        return None, LOCK_MSG
    try:
        r = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "no answer (timed out)"
    except OSError as e:
        return None, str(e)
    out = r.stdout + r.stderr
    if "NT_STATUS_LOGON_FAILURE" in out:
        _LOCKED.add(k)
    if r.returncode or "NT_STATUS_" in out:
        return None, _err(out)
    _LOCKED.discard(k)
    return r.stdout, ""


def shares(host, force=False, key=None):
    """the host's disk shares, or (None, error)"""
    if not _HOST.fullmatch(host or ""):
        return None, "bad host name"
    out, err = _run(host, _base(host, None, key) + ["-L", "//" + host], force, key=key)
    if out is None:
        return None, err
    s = []
    for ln in out.splitlines():
        m = re.match(r"^\s+(\S.*?)\s+Disk\b", ln)
        if m and not m.group(1).endswith("$"):
            s.append(m.group(1))
    return s, ""


def _q(path):
    """a share path for an smbclient command: backslashes, quoted (a '"' can't be in an SMB name)"""
    return '"' + ("\\" + path.strip("/").replace("/", "\\") if path.strip("/") else "\\") + '"'


def listdir(host, share, path, exts, force=False, key=None):
    """[(name, isdir, size, mtime)] of path ('' = the share's top), dirs first, or (None, error)"""
    p = path.strip("/")
    try:
        args = _cmd(host, share, "ls", p + "/*" if p else "*", key=key)
    except Unsafe as e:
        return None, str(e)
    out, err = _run(host, args, force, share=share, key=key)
    if out is None:
        return None, err
    dirs, files = [], []
    for ln in out.splitlines():
        m = _LS.match(ln)
        if not m:
            continue
        name, attr, size = m.group(1), m.group(2), int(m.group(3))
        try:
            mt = time.mktime(time.strptime(" ".join(m.group(4).split()), "%a %b %d %H:%M:%S %Y"))
        except ValueError:
            mt = 0.0
        if name in (".", "..") or name.startswith(".") or "H" in attr or "S" in attr or not safe(name):
            continue
        if "D" in attr:
            dirs.append((name, True, 0, mt))
        elif name.lower().endswith(exts):
            files.append((name, False, size, mt))
    k = lambda e: e[0].lower()
    return sorted(dirs, key=k) + sorted(files, key=k), ""


def stream_cmd(host, share, path, key=None):
    """smbclient writing one remote file to stdout (its status goes to stderr; an error text to stdout, so
    the reader checks the byte count and the exit code)"""
    return _cmd(host, share, "get", path, "-", key=key)


def local_path(cache, host, share, path):
    parts = [host, share] + path.strip("/").split("/")
    if any(x in ("", ".", "..") for x in parts):
        raise Unsafe("bad path")
    return os.path.join(cache, "net", *parts)


class Fetch:
    """copies one remote file to the card in a thread; .prog 0..1, .done, .err. The copy gets the remote
    mtime, so a track copied again later has the same cache key (analysis, cues and grid edits are kept)"""

    def __init__(self, host, share, path, size, mtime, dest, rate=0):
        self.prog, self.done, self.err, self.dest, self.mtime = 0.0, False, "", dest, mtime
        self.size, self.rate = max(1, size), rate      # rate: bytes/s, 0 = full speed
        threading.Thread(target=self._run, args=(host, share, path), daemon=True).start()

    def _run(self, host, share, path):
        try:
            self._copy(host, share, path)
        except Exception as e:                       # a full or failing card: never stuck at COPYING
            self.err = str(e)[:80] or "copy failed"
            try:
                os.remove(self.dest + ".part")
            except OSError:
                pass
        finally:
            self.done = True

    def _copy(self, host, share, path):
        tmp = self.dest + ".part"
        if locked(host, share):
            self.err, self.done = LOCK_MSG, True
            return
        try:
            os.makedirs(os.path.dirname(self.dest), exist_ok=True)
            # always paced (0.3.43): smbclient writes to stdout, this thread writes the card at .rate, which
            # the app changes while it runs (slow while a deck plays, full speed when nothing does)
            p = subprocess.Popen(_cmd(host, share, "get", path, "-"), stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE)
        except (OSError, Unsafe) as e:
            self.err, self.done = str(e), True
            return
        out = []
        t = threading.Thread(target=self._pace, args=(p, tmp, out), daemon=True)
        t.start()
        last, t_last = -1, time.monotonic()
        while p.poll() is None:
            time.sleep(0.2)
            try:
                n = os.path.getsize(tmp)
            except OSError:
                n = 0
            self.prog = min(0.99, n / self.size)
            if n != last:
                last, t_last = n, time.monotonic()
            elif time.monotonic() - t_last > TIMEOUT:       # stalled (network gone)
                p.kill()
        t.join(6)
        txt = "".join(out)
        try:
            ok = p.returncode == 0 and "NT_STATUS_" not in txt and os.path.getsize(tmp) == self.size
        except OSError:
            ok = False
        if ok:
            if self.mtime:
                os.utime(tmp, (time.time(), self.mtime))
            os.replace(tmp, self.dest)
            self.prog = 1.0
        else:
            if "NT_STATUS_LOGON_FAILURE" in txt:
                _LOCKED.add(_login(host, share))
            self.err = _err(txt) if "NT_STATUS_" in txt or txt.strip() else "copy failed"
            try:
                os.remove(tmp)
            except OSError:
                pass
        self.done = True

    def _pace(self, p, tmp, out):
        """copy smbclient's stdout to tmp at self.rate bytes/s in 16 KB reads: a slow reader keeps the TCP
        window small, so the NAS sends in short bursts and Bluetooth audio on the same radio keeps its air
        time. An error text (on stdout) makes the size wrong; it and stderr go to out for _err"""
        n, due, head = 0, time.monotonic(), b""
        err = []
        te = threading.Thread(target=lambda: err.append(p.stderr.read()), daemon=True)
        te.start()
        try:
            with open(tmp, "wb") as f:
                while True:
                    b = p.stdout.read1(16384)
                    if not b:
                        break
                    if not n:
                        head = b[:300]
                    n += len(b)
                    f.write(b)
                    now, r = time.monotonic(), self.rate
                    if r > 0:
                        due = max(due, now - 0.1) + len(b) / r       # live rate; no catch-up burst
                        if due > now:
                            time.sleep(due - now)
                    else:
                        due = now
        except OSError:
            p.kill()
        te.join(5)
        e = (err[0] if err else b"").decode("utf-8", "replace")
        h = head.decode("utf-8", "replace")
        if "NT_STATUS_" in h + e:                  # else a short or long copy: the caller says "copy failed"
            out.append(h + " " + e if "NT_STATUS_" in h else e)


def prune(cache, keep=()):
    """drop the least recently used copies past NET_CAP (a load sets the atime)"""
    fs = []
    for root, _, names in os.walk(os.path.join(cache, "net")):
        for n in names:
            if n.endswith(".part"):                    # a copy that is still coming in
                continue
            f = os.path.join(root, n)
            try:
                st = os.stat(f)
            except OSError:
                continue
            fs.append((st.st_atime, st.st_size, f))
    fs.sort(reverse=True)
    tot = 0
    for _, sz, f in fs:
        tot += sz
        if tot > NET_CAP and f not in keep:
            try:
                os.remove(f)
            except OSError:
                pass


# ---- finding the NAS: who on this network answers on the SMB port (445). No login is tried, so a scan
# can't count towards a NAS's failed-login block; a probe is one TCP connect, closed at once.
def own_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))        # UDP: picks the route, sends nothing
            return s.getsockname()[0]
    except OSError:
        return ""


def nb_name(ip):
    """the host's NetBIOS name (nmblookup), else its DNS name, else ''"""
    try:
        r = subprocess.run(["nmblookup", "-A", ip], capture_output=True, text=True, errors="replace", timeout=3)
        for ln in r.stdout.splitlines():
            m = re.match(r"^\s+(\S+)\s+<00> -\s+(<GROUP>)?", ln)
            if m and not m.group(2):
                return m.group(1)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        return socket.gethostbyaddr(ip)[0].split(".")[0]
    except OSError:
        return ""


def scan(on_host, on_prog=None, port=445, timeout=0.5, workers=48):
    """probe the /24 around this device's address; on_host(ip, name) per SMB host. '' or an error"""
    me = own_ip()
    if not me or me.startswith("127."):
        return "no network (Wi-Fi off?)"
    base = me.rsplit(".", 1)[0]
    ips = [f"{base}.{i}" for i in range(1, 255) if f"{base}.{i}" != me]
    done, lk = [0], threading.Lock()

    def probe(ip):
        try:
            with socket.create_connection((ip, port), timeout):
                ok = True
        except OSError:
            ok = False
        name = nb_name(ip) if ok else ""
        with lk:
            done[0] += 1
            if ok:
                on_host(ip, name)
            if on_prog:
                on_prog(done[0] / len(ips))
    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(probe, ips))
    return ""


if __name__ == "__main__" and sys.argv[1:2] == ["--scan"]:
    # run by the app as a separate, low-priority process: "N <subnet>", "P <0..1>", "H <ip> <name>", "E <err>"
    me = own_ip()
    print("N", me.rsplit(".", 1)[0] + ".x" if me else "", flush=True)
    last = [0.0]

    def prog(f):
        if f - last[0] >= 0.05 or f >= 1:
            last[0] = f
            print(f"P {f:.2f}", flush=True)
    e = scan(lambda ip, n: print("H", ip, n, flush=True), prog)
    if e:
        print("E", e, flush=True)
