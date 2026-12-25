"""ZeroJ track analysis: decode a track with ffmpeg to raw PCM and work out its waveform, BPM and beat grid.

    python3 djanalyze.py <track> [cache_dir]      -> prints "P <0..1>" progress lines, then "OK <npz path>"

Cache: <cache>/<key>.pcm  s16le stereo 44100 Hz (the deck plays it with np.memmap)
       <cache>/<key>.npz  frames, bpm, grid0 (s), gain, wave (N x 4 uint8: peak, low, mid, high per 1/100 s),
                          title, artist
Run as its own process (nice) so the player's audio thread never waits on it."""
import hashlib, json, os, re, subprocess, sys, tempfile, threading, time, zipfile
import numpy as np

SR = 44100
HOP = 441                    # analysis frames per second = 100
WIN = 1024
BLOCK = 256                  # beat_score: frames per block
CACHE = os.path.expanduser("~/.cache/czdj")
EXTS = (".mp3", ".flac", ".wav", ".m4a", ".aac", ".ogg", ".opus", ".aiff", ".aif", ".wma", ".alac", ".mp4",
        ".vgm", ".vgz", ".sid", ".mid", ".midi", ".kar",
        ".s98", ".gym", ".spc", ".nsf", ".nsfe", ".kss", ".gbs", ".hes", ".ay", ".sap",
        ".mod", ".xm", ".it", ".s3m")
# 0.8.116: chip music (VGM/VGZ through libvgm, C64 SID through libsidplayfp) is played by zjchip, a separate
# GPL program beside this file: it renders s16le stereo 44.1 kHz, which goes through the same ffmpeg chain
# 0.8.119: MIDI too, through TinySoundFont and the system's General MIDI SoundFont (timgm6mb-soundfont)
# 0.8.121: S98 (PC-88/98, X1) and GYM through libvgm too; SNES SPC and the multi-tune game rips (NSF/NSFE,
# KSS, GBS, HES, AY, SAP) through game-music-emu in zjchip. MOD/XM/IT/S3M are plain ffmpeg (libopenmpt).
# A multi-tune file shows as a folder of its tunes; each tune is a small stub file (.zjt, JSON) under
# <cache>/tunes, so a tune is a real file to the rest of the app (cache key, deck, bulk run)
CHIP = {".vgm": "vgm", ".vgz": "vgm", ".sid": "sid", ".mid": "mid", ".midi": "mid", ".kar": "mid",
        ".s98": "vgm", ".gym": "vgm", ".spc": "gme", ".zjt": "tune"}
# 0.8.123: a tracker file played with every subsong in a row (-subsong all): Amiga game rips hold several
# tunes, and the first is often a silent pattern looping on itself (Legend, Klax, Outrun Europa played 0-8 s)
TRACKER = (".mod", ".xm", ".it", ".s3m")
MULTI = (".nsf", ".nsfe", ".kss", ".gbs", ".hes", ".ay", ".sap")
for _e in MULTI:
    CHIP[_e] = "gme"


def chip_type(path):
    return CHIP.get(os.path.splitext(path)[1].lower())


def is_multi(path):
    """a multi-tune file (listed as a folder of its tunes)"""
    return path.lower().endswith(MULTI)


def _m3u_text(b):
    """NEZplug m3u bytes: UTF-8, Shift-JIS (if it gives Japanese) or Latin-1"""
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        t = b.decode("cp932")
        if re.search("[\u3000-\u30ff\u4e00-\u9fff\uff01-\uff5e]", t):
            return t
    except UnicodeDecodeError:
        pass
    return b.decode("latin-1")


def _secs(t):
    """an m3u time ("1:29", "0:03", "45", "1:02:03") in seconds, or None"""
    t = t.strip()
    if not re.fullmatch(r"\d+(:\d+){0,2}(\.\d+)?", t):
        return None
    v = 0.0
    for x in t.split(":"):
        v = v * 60 + float(x)
    return v


def _fields(line):
    """split on commas not escaped by a backslash"""
    out, cur, i = [], "", 0
    while i < len(line):
        c = line[i]
        if c == "\\" and i + 1 < len(line):
            cur += line[i + 1]
            i += 2
            continue
        if c == ",":
            out.append(cur)
            cur = ""
        else:
            cur += c
        i += 1
    return out + [cur]


def m3u_tunes(container):
    """the tunes the NEZplug m3us beside a multi-tune file give it, in playlist order:
    [{track (0-based, as the emulator counts), title, artist, len, fade}]. Album playlists (several lines)
    come first, then the one-line ones; a tune listed twice keeps its first entry, with a length if any"""
    d, base = os.path.split(os.path.abspath(container))
    try:
        names = [n for n in os.listdir(d) if n.lower().endswith(".m3u")]
    except OSError:
        return []
    found = []
    for n in names:
        try:
            with open(os.path.join(d, n), "rb") as f:
                txt = _m3u_text(f.read(1 << 20))
        except OSError:
            continue
        head, rows = {}, []
        for ln in txt.splitlines():
            ln = ln.strip()
            m = re.match(r"#\s*@(\w+)\s+(.*)", ln)
            if m:
                head[m.group(1).upper()] = m.group(2).strip()
                continue
            if ln.startswith("#") or "::" not in ln:
                continue
            fn, rest = ln.split("::", 1)
            if fn.strip().lower() != base.lower():
                continue
            f = _fields(rest)
            if len(f) < 2:
                continue
            num = f[1].strip()
            if num.startswith("$"):
                try:
                    tr, dec = int(num[1:], 16), False
                except ValueError:
                    continue
            elif num.isdigit():
                tr, dec = int(num), True
            else:
                continue
            title = f[2].strip() if len(f) > 2 else ""
            ln_s = _secs(f[3]) if len(f) > 3 else None
            fade = _secs(f[5]) if len(f) > 5 else None
            rows.append({"n": tr, "dec": dec, "title": title, "len": ln_s, "fade": fade})
        if rows:
            found.append((head, rows))
    if not found:
        return []
    found.sort(key=lambda x: -len(x[1]))
    # decimal numbers: NSF/GBS/HES/AY/SAP count from 1, KSS from 0, as game-music-emu reads them; a rip set
    # that uses 0 anywhere counts from 0
    zero = base.lower().endswith(".kss") or any(r["dec"] and r["n"] == 0 for _, rows in found for r in rows)
    out, seen = [], {}
    for head, rows in found:
        art = head.get("COMPOSER") or head.get("ARTIST") or ""
        for r in rows:
            tr = r["n"] - (1 if r["dec"] and not zero else 0)
            if tr < 0:
                continue
            title, artist = r["title"], art
            parts = title.split(" - ")              # "Title - composer - game - (c)date maker" (KSS/GBS sets)
            if len(parts) >= 3:
                title = parts[0].strip()
                if parts[1].strip() not in ("", "?"):
                    artist = parts[1].strip()
            e = {"track": tr, "title": title, "artist": artist, "len": r["len"], "fade": r["fade"]}
            if tr in seen:
                o = seen[tr]
                if o["len"] is None and e["len"] is not None:
                    o["len"], o["fade"] = e["len"], e["fade"]
                continue
            seen[tr] = e
            out.append(e)
    return out


TUNES_LIST = 1      # the cached zjchip tune list's version (0.8.122: a KSS's empty slots are left out)


def tunes(container, cache_dir=None):
    """every tune of a multi-tune file: the m3us' list, else the file's own (zjchip tunes). The file's own list
    is kept in cache_dir/list.json: for a KSS without an m3u zjchip runs every one of its 256 slots to find the
    tunes, which takes seconds"""
    t = m3u_tunes(container)
    if t:
        return t
    try:
        st = os.stat(container)
    except OSError:
        return []
    key = {"v": TUNES_LIST, "size": st.st_size, "mtime": int(st.st_mtime)}
    lp = os.path.join(cache_dir, "list.json") if cache_dir else None
    if lp:
        try:
            with open(lp, encoding="utf-8") as f:
                c = json.load(f)
            if all(c.get(k) == v for k, v in key.items()):
                return c["tunes"]
        except (OSError, ValueError, KeyError, AttributeError):
            pass
    try:
        r = subprocess.run([zjchip_bin(), "tunes", container], capture_output=True, text=True, timeout=90)
        j = json.loads(r.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    out = [{"track": int(x["track"]), "title": x.get("title") or "", "artist": x.get("artist") or "",
            "len": None, "fade": None} for x in j.get("tunes", [])]
    if lp and out:
        try:
            with open(lp + ".tmp", "w", encoding="utf-8", newline="") as f:
                json.dump(dict(key, tunes=out), f, ensure_ascii=False)
            os.replace(lp + ".tmp", lp)
        except OSError:
            pass
    return out


def tune_stubs(container, cache=CACHE):
    """{list name: stub path} for a multi-tune file's tunes, in tune order. A stub is rewritten only when
    what it says changes, so its cache key (path, size, mtime) holds while the file and its m3us do"""
    container = os.path.abspath(container)
    try:
        st = os.stat(container)
    except OSError:
        return {}
    d = os.path.join(cache, "tunes", hashlib.sha1(container.encode("utf-8", "surrogateescape")).hexdigest()[:16])
    os.makedirs(d, exist_ok=True)
    ts = tunes(container, d)
    w = 3 if len(ts) > 99 else 2
    game = os.path.splitext(os.path.basename(container))[0]
    out = {}
    for i, t in enumerate(ts):
        title = re.sub(r"[\x00-\x1f/\\]", " ", t["title"]).strip()[:100]
        name = f"{i + 1:0{w}d} {title or 'Tune ' + str(t['track'] + 1)}"
        body = json.dumps({"src": container, "size": st.st_size, "mtime": int(st.st_mtime), "track": t["track"],
                           "len": t["len"], "fade": t["fade"], "title": t["title"] or name,
                           "artist": t["artist"] or "", "game": game}, ensure_ascii=False)
        p = os.path.join(d, name + ".zjt")
        try:
            with open(p, encoding="utf-8") as f:
                same = f.read() == body
        except (OSError, UnicodeDecodeError):
            same = False
        if not same:
            with open(p + ".tmp", "w", encoding="utf-8", newline="") as f:
                f.write(body)
            os.replace(p + ".tmp", p)
        out[name] = p
    keep = set(out.values())
    for n in os.listdir(d):                              # tunes no longer listed (an m3u changed)
        if n.endswith((".zjt", ".zjt.tmp")) and os.path.join(d, n) not in keep:
            try:
                os.remove(os.path.join(d, n))
            except OSError:
                pass
    return out


def read_stub(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def chip_cmd(path, stream=False):
    """zjchip's arguments (after "pcm"/"info") for a chip track or a tune stub"""
    ct = chip_type(path)
    if ct != "tune":
        a = ["-" if stream else path, "--type", ct]
        if ct == "mid" and os.environ.get("CZDJ_MIDI_SYNTH", "auto") != "auto":   # 0.8.123: Sound > MIDI synth
            a += ["--synth", os.environ["CZDJ_MIDI_SYNTH"]]
        return a
    s = read_stub(path)
    a = [s["src"], "--type", "gme", "--track", str(int(s["track"]))]
    if s.get("len"):
        a += ["--len", f"{float(s['len']):.3f}"]
    if s.get("fade") is not None and s.get("len"):
        a += ["--fade", f"{float(s['fade']):.3f}"]
    return a


def zjchip_bin():
    """CZDJ_ZJCHIP_BIN, else zjchip beside this file (the package), else the repo's bin/ (PC tests)"""
    exe = "zjchip.exe" if os.name == "nt" else "zjchip"
    here = os.path.dirname(os.path.abspath(__file__))
    for c in (os.environ.get("CZDJ_ZJCHIP_BIN"), os.path.join(here, exe),
              os.path.join(here, "..", "..", "bin", exe)):
        if c and os.path.isfile(c):
            return c
    return exe
BPM_LO, BPM_HI = 85.0, 175.0
# VERSION: bump when the analysis changes: older caches are redone on load
# 3: decoded 3 dB down (MP3s decode up to +1.8 dBFS: s16 clipped 27 of 29 tracks), with TPDF dither (soxr if
#    the track is not 44.1 kHz). The auto gain makes up the 3 dB, so tracks play as loud as before
HEADROOM = 10 ** (-3 / 20)
VERSION = 4
# 4: the gain levels perceived loudness: EBU R128 integrated loudness (K-weighted, gated, so quiet intros and
#    breaks don't count) from ffmpeg's ebur128 during the decode, instead of the plain RMS. A v3 cache is
#    re-measured from its .pcm (no decode, no change to BPM, grid or waveform)
TARGET_LUFS = -12.0          # played loudness (decoded 3 dB down, times the gain): the v3 RMS gains gave a median of -11.8
# A track is playable once its first minute has a tempo/grid: the rest of the decode and analysis
# carries on in the background. CZDJ_READY_SEC is a test hook (short values exercise the same path).
READY_SEC = max(5.0, float(os.environ.get("CZDJ_READY_SEC", "60")))
REPORT_SEC = 10                       # decoded-frontier updates while a partial track is playing


def gain_for(lufs):
    return float(np.clip(10 ** ((TARGET_LUFS - lufs) / 20), 0.3 / HEADROOM, 2.0 / HEADROOM))   # -7.5 .. +9 dB


def lufs_of(log):
    """integrated loudness from an ffmpeg log with ebur128's summary, or None"""
    m = re.findall(r"I:\s+(-?[\d.]+|-inf) LUFS", log)
    return None if not m else (-70.0 if m[-1] == "-inf" else float(m[-1]))


def wave_of(fe):
    """normalise the four feature bands into the waveform the player draws"""
    w = fe[:, :4].copy()
    for i in range(4):
        s = np.percentile(w[:, i], 99.5) + 1e-9
        w[:, i] = np.clip(w[:, i] / s, 0, 1) ** (0.8 if i else 1.0)
    return (w * 255).astype(np.uint8)


NET = {}    # a NAS track streamed without a copy: its would-be path on the card -> (size, mtime) on the NAS


def key_of(path):
    """the cache key: path, size and mtime. A NAS track has the same key streamed or copied (a copy gets
    the NAS mtime), so both share one analysis"""
    try:
        st = os.stat(path)
        size, mt = st.st_size, st.st_mtime
    except OSError:
        if path not in NET:
            raise
        size, mt = NET[path]
    # surrogateescape: a name that is not UTF-8 (from a Windows/FAT stick) still has a stable key
    ext = os.path.splitext(path)[1].lower()
    tag = "|sub" if ext in TRACKER else ""         # 0.8.123: all subsongs: the older, shorter analyses are redone
    if CHIP.get(ext) == "mid" and os.environ.get("CZDJ_MIDI_SYNTH", "auto") != "auto":
        tag = "|" + os.environ["CZDJ_MIDI_SYNTH"]   # 0.8.123: each forced MIDI synth has its own analysis
    return hashlib.sha1(f"{os.path.abspath(path)}|{size}|{int(mt)}{tag}".encode("utf-8", "surrogateescape")).hexdigest()[:16]


def ff_sub(path):
    """ffmpeg/ffprobe input options for a tracker file: every subsong (see TRACKER)"""
    return ["-subsong", "all"] if os.path.splitext(path)[1].lower() in TRACKER else []


def paths(path, cache=CACHE):
    k = key_of(path)
    return os.path.join(cache, k + ".pcm"), os.path.join(cache, k + ".npz")


def probe(path):
    """duration (s), title, artist from the file's tags"""
    if chip_type(path):
        try:
            r = subprocess.run([zjchip_bin(), "info", *chip_cmd(path)], capture_output=True, text=True, timeout=20)
            f = json.loads(r.stdout)
            if chip_type(path) == "tune":               # the m3u's names over the file's
                s = read_stub(path)
                return float(f.get("duration") or 0), s.get("title") or f.get("title", ""), \
                    s.get("artist") or f.get("artist", "")
            return float(f.get("duration") or 0), f.get("title", ""), f.get("artist", "")
        except (OSError, ValueError, subprocess.SubprocessError):
            return 0.0, "", ""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", *ff_sub(path), "-show_entries", "format=duration:format_tags=title,artist",
                            "-of", "json", path], capture_output=True, text=True, timeout=20)
        f = json.loads(r.stdout).get("format", {})
        tags = {k.lower(): v for k, v in f.get("tags", {}).items()}
        return float(f.get("duration") or 0), tags.get("title", ""), tags.get("artist", "")
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0, "", ""


def _bands(freqs, edges):
    return [(freqs >= lo) & (freqs < hi) for lo, hi in zip(edges[:-1], edges[1:])]


class Features:
    """streamed: feed() mono float blocks; per HOP: peak, low/mid/high RMS and an onset strength"""

    def __init__(self):
        self.win = np.hanning(WIN).astype(np.float32)
        f = np.fft.rfftfreq(WIN, 1 / SR)
        self.wb = _bands(f, [20, 200, 2500, 20000])                       # waveform colours
        self.ob = _bands(f, list(np.geomspace(30, 9000, 13)))             # onset bands
        self.ow = np.array([3, 3, 2.5, 2, 1.5, 1.2, 1, 1, 1, 1, 1.2, 1.2], np.float32)   # kick first
        self.tail = np.zeros(WIN - HOP, np.float32)
        self.idx = np.arange(128)[:, None] * HOP + np.arange(WIN)[None, :]  # 1 s of frames, reused
        self.prev = None
        self.out = []

    def feed(self, mono):
        x = np.concatenate([self.tail, mono])
        n = (len(x) - WIN) // HOP + 1
        if n <= 0:
            self.tail = x
            return
        fr = x[self.idx[:n]]
        hop_part = fr[:, (WIN - HOP) // 2:(WIN - HOP) // 2 + HOP]
        peak = np.abs(hop_part).max(axis=1)
        p = np.abs(np.fft.rfft(fr * self.win, axis=1)) ** 2
        wb = np.stack([np.sqrt(p[:, b].sum(axis=1)) for b in self.wb], axis=1)
        ob = np.log1p(np.stack([p[:, b].sum(axis=1) for b in self.ob], axis=1) * 50)
        prev = self.prev if self.prev is not None else ob[:1]
        d = np.diff(np.concatenate([prev, ob]), axis=0)
        flux = (np.maximum(d, 0) * self.ow).sum(axis=1)
        self.prev = ob[-1:]
        self.out.append(np.column_stack([peak, wb, flux]).astype(np.float32))
        self.tail = x[n * HOP:]

    def result(self):
        return np.concatenate(self.out) if self.out else np.zeros((0, 5), np.float32)


def beat_score(env, bpms):
    """|sum env * e^(-2 pi i t f)| at each tempo (plus its 2x harmonic): a long, steady beat scores high"""
    # 0.3.104: t = a * BLOCK + b splits each exponential, so every tempo shares two small matrix products
    # instead of a complex exp per frame and tempo (half the whole analysis time on the Pi)
    n, m = len(env), len(bpms)
    rows = (n + BLOCK - 1) // BLOCK
    e = np.zeros(rows * BLOCK)
    e[:n] = env
    e = e.reshape(rows, BLOCK)
    w = 2 * np.pi * np.asarray(bpms, np.float64) / 6000.0
    b = np.arange(BLOCK, dtype=np.float64)[:, None]
    a = np.arange(rows, dtype=np.float64)[:, None] * BLOCK
    s = []
    for h in (1, 2):
        inner = b * (h * w)
        c = e @ np.cos(inner)                  # rows x m: each block's sum, as c - i q
        q = e @ np.sin(inner)
        outer = a * (h * w)
        co, so = np.cos(outer), np.sin(outer)
        re = np.einsum("ij,ij->j", co, c) - np.einsum("ij,ij->j", so, q)
        im = -np.einsum("ij,ij->j", so, c) - np.einsum("ij,ij->j", co, q)
        s.append(re + 1j * im)
    return np.abs(s[0]) + 0.5 * np.abs(s[1]), np.angle(s[0])


def tempo(flux):
    """bpm and the first beat (in 1/100 s) from the onset curve"""
    if len(flux) < 600:
        return 120.0, 0.0
    e = flux - np.convolve(flux, np.ones(50) / 50, mode="same")
    e = np.maximum(e, 0)
    e /= e.std() + 1e-9
    # coarse: autocorrelation peaks between 60 and 200 BPM
    n = 1 << int(np.ceil(np.log2(len(e) * 2)))
    F = np.fft.rfft(e, n)
    ac = np.fft.irfft(F * np.conj(F), n)[:400]
    lags = np.arange(30, 101)
    a = ac[lags]
    cands = []
    for i in np.argsort(a)[::-1]:
        if 0 < i < len(a) - 1 and a[i] >= a[i - 1] and a[i] >= a[i + 1]:
            y0, y1, y2 = a[i - 1], a[i], a[i + 1]
            off = 0.5 * (y0 - y2) / (y0 - 2 * y1 + y2 + 1e-12)
            b = 6000.0 / (lags[i] + off)
            while b < BPM_LO:
                b *= 2
            while b >= BPM_HI:
                b /= 2
            if all(abs(b - c) > 1.0 for c in cands):
                cands.append(b)
        if len(cands) >= 3:
            break
    if not cands:
        cands = [120.0]
    # fine: a tempo scan around each candidate (and its double/half where they stay in range)
    sub = e[::1]
    best = (-1, 120.0, 0.0)
    for c in cands:
        for m in (1.0, 2.0, 0.5, 1.5, 2 / 3):
            b0 = c * m
            if not (BPM_LO <= b0 < BPM_HI):
                continue
            bpms = np.arange(b0 - 1.5, b0 + 1.5, 0.02)
            sc, ph = beat_score(sub, bpms)
            j = int(np.argmax(sc))
            s = sc[j] * (1.0 if m == 1.0 else 0.92)    # prefer what the autocorrelation said
            if s > best[0]:
                best = (s, bpms[j], ph[j], sc[j])
    _, bpm, phase, sbest = best
    # refine: the same whole-track score on a finer grid (a phase-slope fit wandered off by 0.2 BPM)
    bpms = np.arange(bpm - 0.04, bpm + 0.0401, 0.005)
    sc, _ = beat_score(sub, bpms)
    bpm = float(bpms[int(np.argmax(sc))])
    # produced music is nearly always a whole number of BPM
    r = round(bpm)
    if abs(r - bpm) < 0.12:
        bpm = float(r)
    elif abs(round(bpm * 2) / 2 - bpm) < 0.05:
        bpm = round(bpm * 2) / 2
    # grid phase: the pieces with the strongest beat decide
    seg = 800
    w = 2 * np.pi * bpm / 6000.0
    z = e * np.exp(-1j * w * np.arange(len(e)))
    S = np.array([z[i:i + seg].sum() for i in range(0, max(1, len(e) - seg + 1), seg // 2)])
    phase = np.angle((S * np.abs(S)).sum())
    period = 6000.0 / bpm
    first = (-phase / (2 * np.pi)) * period % period
    return float(bpm), float(first)


RATE = int(os.environ.get("CZDJ_NET_RATE", 0) or 0)     # NAS stream bytes/s, 0 = full speed


class Stream:
    """a NAS track fed to ffmpeg through RAM (smbclient to stdout), never stored;
    finish() is True when every byte came"""

    def __init__(self, cmd, size):
        self.cmd, self.size, self.got, self.head, self.err = cmd, size, 0, b"", tempfile.TemporaryFile("w+b")

    def start(self, sink):
        self.sp = subprocess.Popen(self.cmd, stdout=subprocess.PIPE, stderr=self.err)
        self.t = threading.Thread(target=self.relay, args=(sink,), daemon=True)
        self.t.start()
        threading.Thread(target=self.watch, daemon=True).start()

    def watch(self, stall=20):
        """0.3.51: smbclient's own -t now covers a whole paced get (600 s), so a network gone silent is
        caught here instead: no byte for 20 s kills it"""
        last, t = -1, time.monotonic()
        while self.sp.poll() is None:
            time.sleep(0.5)
            if self.got != last:
                last, t = self.got, time.monotonic()
            elif time.monotonic() - t > stall:
                self.sp.kill()
                return

    def relay(self, sink):
        due = time.monotonic()
        try:
            while True:
                b = self.sp.stdout.read1(16384) if RATE > 0 else self.sp.stdout.read(65536)
                if not b:
                    break
                if not self.got:
                    self.head = b[:300]                # an error text comes on stdout
                self.got += len(b)
                sink.write(b)
                if RATE > 0:                       # 0.3.43: paced like a NAS copy while a deck plays
                    now = time.monotonic()
                    due = max(due, now - 0.1) + len(b) / RATE
                    if due > now:
                        time.sleep(due - now)
        except (OSError, ValueError):            # ffmpeg stopped reading
            self.sp.kill()
        try:
            sink.close()
        except OSError:
            pass

    def finish(self):
        self.t.join()
        self.sp.wait()
        return self.sp.returncode == 0 and self.got == self.size

    def why(self):
        self.err.seek(0)
        t = self.head.decode("latin-1") + " " + self.err.read().decode("utf-8", "replace")
        m = re.search(r"NT_STATUS_\w+", t)
        return m.group(0) if m else f"stream broke ({self.got} of {self.size} bytes)"


def analyse(path, cache=CACHE, progress=None, stream=None):
    os.makedirs(cache, exist_ok=True)
    pcm, npz = paths(path, cache)
    dur, title, artist = probe(path) if stream is None else (0.0, "", "")
    # Long tracks become playable after their first minute; the rest is filled in behind the decks.
    # --whole (0.3.86, the bulk run): no partial files, so a deck never maps one that may be stopped
    early = (dur <= 0 or dur > READY_SEC * 1.2) and "--whole" not in sys.argv
    # If a partial cache is already playing, build the rest in a new file and swap at the end: overwriting
    # the mapped file (or its npz) underneath a deck would confuse that deck's idea of the track.
    old_partial = False
    try:
        old_partial = int(load(npz).get("partial", 0)) == 1
    except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile):   # a cache cut short by a power loss
        pass
    report = early and not old_partial       # no R/U for a restarted analysis: its pcm is a different file
    inplace = report
    if inplace:
        for f in (pcm, npz):
            try:
                os.remove(f)
            except OSError:
                pass
    log = tempfile.TemporaryFile("w+b")        # ffmpeg's log (a file: a full pipe would stall the decode)
    ct = chip_type(path)
    chip = None
    if ct:                                     # zjchip renders, ffmpeg levels/measures it as for any track
        chip = subprocess.Popen([zjchip_bin(), "pcm", *chip_cmd(path, stream)],
                                stdin=subprocess.PIPE if stream else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=log)
    src = ["-f", "s16le", "-ar", str(SR), "-ac", "2", "-i", "pipe:0"] if chip else \
        [*ff_sub(path), "-i", path if stream is None else "pipe:0"]
    p = subprocess.Popen(["ffmpeg", "-v", "info", "-nostats", "-hide_banner", "-nostdin" if stream is None and
                          not chip else "-y", *src, "-map", "0:a:0",
                          "-af", f"aformat=channel_layouts=stereo,volume={HEADROOM:.6f},ebur128=framelog=quiet,"
                          f"aresample=osr={SR}:osf=s16:resampler=soxr:dither_method=triangular",
                          "-f", "s16le", "-ac", "2", "-ar", str(SR), "-"], stdout=subprocess.PIPE, stderr=log,
                         stdin=chip.stdout if chip else None if stream is None else subprocess.PIPE)
    if chip:
        chip.stdout.close()                    # ffmpeg holds it now: zjchip sees a closed pipe if ffmpeg stops
    if stream:
        stream.start(chip.stdin if chip else p.stdin)
    feat = Features()
    total = 0
    sq = 0.0
    ready_at = int(READY_SEC * SR)
    early_done, last_report = not report, 0
    tmp = pcm if inplace else pcm + f".{os.getpid()}.tmp"
    with open(tmp, "wb") as f:
        while True:
            b = p.stdout.read(SR * 4)          # 1 s
            if not b:
                break
            if len(b) % 4:
                b += p.stdout.read(4 - len(b) % 4)
            f.write(b)
            if total and total % (SR * 8) < len(b) // 4 and hasattr(os, "posix_fadvise"):
                # every 8 s: drop the decoded audio from the page cache so it never floods the memory
                # the decks need. No fdatasync: a synchronous SD flush here can delay a deck's pread.
                f.flush()
                os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            a = np.frombuffer(b, np.int16).reshape(-1, 2).astype(np.float32) / 32768
            m = a.mean(axis=1)
            sq += float(np.dot(m, m))
            feat.feed(m)
            total += len(a)
            if progress and dur > 0:
                progress(min(0.95, total / SR / dur * 0.9))
            elif progress and stream:
                progress(min(0.95, stream.got / max(1, stream.size) * 0.95))
            if report and not early_done and total >= ready_at:
                fe0 = feat.result()
                b0, g0 = tempo(fe0[:, 4])
                l0 = 20 * np.log10(max(np.sqrt(sq / total), 1e-4)) - 1.0
                first0 = (g0 * HOP + WIN / 2 - HOP / 2) / SR
                np.savez(npz + f".{os.getpid()}.early.npz", ver=VERSION, frames=total, bpm=b0, grid0=first0,
                         gain=gain_for(l0), lufs=l0, wave=wave_of(fe0), title=title, artist=artist,
                         partial=1, dur=dur)
                os.replace(npz + f".{os.getpid()}.early.npz", npz)
                print("R %s %d" % (npz, total), flush=True)
                early_done, last_report = True, total
            elif report and total - last_report >= REPORT_SEC * SR:
                print("U %d" % total, flush=True)       # let the playing deck read further as it arrives
                last_report = total
    p.wait()
    if chip and chip.wait() and total:         # zjchip failed part way: not a final cache
        p.returncode = p.returncode or chip.returncode
    if stream and not stream.finish():                 # a broken stream must not become a final cache
        if not inplace:
            try:
                os.remove(tmp)
            except OSError:
                pass
        raise SystemExit("E " + stream.why())
    if total == 0 or p.returncode:
        if not inplace or total == 0:            # 0.8.90: an empty in-place .pcm was left in the cache
            try:
                os.remove(tmp)
            except OSError:
                pass
        if chip and chip.returncode == 6:      # zjchip: no SoundFont for a MIDI file
            raise SystemExit("E MIDI needs a SoundFont: install timgm6mb-soundfont")
        raise SystemExit("no audio" if total == 0 else "E the file could not be decoded to its end")
    if not inplace:
        os.replace(tmp, pcm)
    fe = feat.result()
    bpm, first = tempo(fe[:, 4])
    first_s = (first * HOP + WIN / 2 - HOP / 2) / SR
    log.seek(0)
    txt = log.read().decode("utf-8", "replace")     # a file name that is not UTF-8 is in the log
    lufs = lufs_of(txt)
    log.close()
    zi = re.search(r"^ZJINFO (\{.*\})\r?$", txt, re.M) if chip and stream else None
    if zi:                                             # a chip stream: zjchip's tags (no ffmpeg tags on raw PCM)
        try:
            j = json.loads(zi.group(1))
            title, artist, dur = j.get("title", ""), j.get("artist", ""), float(j.get("duration") or 0)
        except ValueError:
            pass
    elif stream:                                       # no ffprobe on a stream: the tags from ffmpeg's log
        for k in ("title", "artist"):
            m = re.search(rf"^\s+{k}\s+: (.*)$", txt, re.M | re.I)
            if m and k == "title":
                title = m.group(1).strip()
            elif m:
                artist = m.group(1).strip()
    if lufs is None:                            # no summary: about the same from the RMS
        lufs = 20 * np.log10(max(np.sqrt(sq / total), 1e-4)) - 1.0
    if not title:
        title = os.path.splitext(os.path.basename(path))[0]
    np.savez(npz + f".{os.getpid()}.npz", ver=VERSION, frames=total, bpm=bpm, grid0=first_s, gain=gain_for(lufs),
             lufs=lufs, wave=wave_of(fe), title=title, artist=artist, partial=0, dur=dur)
    os.replace(npz + f".{os.getpid()}.npz", npz)
    if progress:
        progress(1.0)
    return npz


def relevel(path, cache=CACHE):
    """a v3 cache with its .pcm: measure the loudness from the .pcm and update the gain; the npz, or None"""
    pcm, npz = paths(path, cache)
    try:
        d = load(npz)
        if int(d.get("ver", 1)) != 3 or os.path.getsize(pcm) != int(d["frames"]) * 4:
            return None
    except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile):
        return None
    r = subprocess.run(["ffmpeg", "-v", "info", "-nostats", "-hide_banner", "-nostdin", "-f", "s16le", "-ar", str(SR),
                        "-ac", "2", "-i", pcm, "-af", "ebur128=framelog=quiet", "-f", "null", "-"],
                       capture_output=True, text=True)
    lufs = lufs_of(r.stderr)
    if lufs is None:
        return None
    d.update(ver=VERSION, gain=gain_for(lufs), lufs=lufs)
    np.savez(npz + f".{os.getpid()}.npz", **d)
    os.replace(npz + f".{os.getpid()}.npz", npz)
    return npz


def load(npz):
    d = np.load(npz, allow_pickle=False)
    return {k: (d[k].item() if d[k].ndim == 0 else d[k]) for k in d.files}


if __name__ == "__main__":
    track = sys.argv[1]
    cache = sys.argv[2] if len(sys.argv) > 2 else CACHE
    try:
        os.nice(19)
    except (OSError, AttributeError):
        pass
    stream = None
    if len(sys.argv) > 3 and sys.argv[3] == "--smb":       # a NAS track through RAM: host share path size mtime
        import djnet
        host, share, rp, size, mt = sys.argv[4:9]
        NET[track] = (int(size), float(mt))
        key = sys.argv[9] if len(sys.argv) > 9 else None         # 0.8.118: an extra NAS location's login
        stream = Stream(djnet.stream_cmd(host, share, rp, key), int(size))
    print("P 0.000", flush=True)
    try:
        out = relevel(track, cache) or analyse(track, cache, lambda x: print(f"P {x:.3f}", flush=True), stream)
    except SystemExit as e:
        if str(e).startswith("E "):
            import djnet
            print("E", djnet._err(str(e)[2:]) if "NT_STATUS" in str(e) else str(e)[2:], flush=True)
            sys.exit(1)
        raise
    print("OK", out, flush=True)
