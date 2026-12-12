"""rbcue.py -- read Rekordbox export cue points, read-only, standard library only.

This module never writes to the drive it reads. It is meant for ZeroJ 0.3.27:
the app only needs ONE cue per track, in seconds. The caller chooses the source
with mode="memory" (default), "hotA" or "both"; loops, hot cues B/C/D and beat
grids are never used, so no multi-hot-cue UI is reintroduced.

What is actually in an export (verified against Deep Symmetry's Crate Digger
spec, pyrekordbox's struct definitions, and the Kaitai ANLZ spec -- see
RB_CUE_REPORT.md for URLs):

  PIONEER/rekordbox/export.pdb          DeviceSQL database (NOT parsed here)
  PIONEER/rekordbox/ANLZxxxx.DAT        tagged analysis: PMAI header, PPTH
  PIONEER/USBANLZ/Pxxx/yyyyyyyy/        (newer exports) hashed ANLZ folders
      ANLZ0000.DAT / .EXT / .2EX        PQTZ/PQT2 beat grid, PCOB/PCO2 cues

  * PMAI is the file magic / header, not a cue tag.
  * PQTZ (DAT) and PQT2 (EXT) are BEAT GRIDS; their times are beat positions in
    milliseconds. They are parsed here for context, but they are not a DJ's
    cue point, so they are NOT used as a fallback cue.
  * PCOB (DAT) and PCO2 (EXT) are CUE LISTS. A memory cue is list type 0,
    hot_cue 0, entry type 1; hot cue A is list type 1, hot_cue 1, entry type 1.
    `scan()` records both sources; `cue_for(path, mode)` selects one. `time`
    is a big-endian millisecond offset from the start of the track.
  * ANLZ files carry a PPTH tag with the audio path. That, plus the hashed
    USBANLZ folder name derived from the USB-relative audio path, is enough to
    map analyses to audio files without parsing export.pdb.

All numbers in ANLZ tags are big-endian. Malformed/truncated files are skipped;
no parser error is ever raised to the caller.

Public API:
  MODES                     -> ("memory", "hotA", "both")
  normalize_mode(value)     -> one of MODES (unknown values -> "memory")
  scan(root)                -> CueMap; dict view defaults to MEMORY cues
  cue_for(root, path, mode="memory"[, map]) -> cue seconds or None
  lookup(root, path[, map][, mode])         -> cue seconds or None
  parse_file(path)          -> parsed tag dict (for inspection/debugging)
  parse_anlz(bytes)         -> parsed tag dict
  anlz_hash(relpath)        -> (p, hash) used in PIONEER/USBANLZ/Pxxx/yyyyyyyy

CueMap extras: .cue_for(path, mode="memory"), .lookup(path, mode="memory"),
.details(path, mode="memory"), .track_id(path). Keep the CueMap returned by
scan() and pass it to later lookups to avoid rescanning.
"""

import os
import re
import struct
import unicodedata

MODES = ("memory", "hotA", "both")
AUDIO_EXTS = (".mp3", ".flac", ".wav", ".m4a", ".aac", ".ogg", ".opus",
              ".aiff", ".aif", ".wma", ".alac", ".mp4")
_ANLZ_NAME = re.compile(r"^ANLZ[0-9A-Za-z]{0,8}\.(DAT|EXT|2EX)$", re.I)
_P_DIR = re.compile(r"^P([0-9A-Fa-f]{3})$")
_P_HASH = re.compile(r"^([0-9A-Fa-f]{8})$")
_DRIVE = re.compile(r"^[A-Za-z]:/")

MAX_ANLZ_FILES = 4096
MAX_AUDIO_FILES = 20000
MAX_ANLZ_BYTES = 16 << 20
MAX_CUES = 256
MAX_BEATS = 4096
DAY_MS = 86400000


def _u16(b, o):
    if o < 0 or o + 2 > len(b):
        raise ValueError("truncated u16")
    return struct.unpack_from(">H", b, o)[0]


def _u32(b, o):
    if o < 0 or o + 4 > len(b):
        raise ValueError("truncated u32")
    return struct.unpack_from(">I", b, o)[0]


def _slashes(p):
    """POSIX separators, preserving case (for display keys)"""
    return str(p or "").replace("\\", "/")


def normalize_mode(value):
    """Accept the three documented mode names (plus harmless case/spacing)."""
    s = str(value or "memory").strip().lower().replace("_", "").replace("-", "")
    if s in ("hot", "hota"):
        return "hotA"
    if s in ("both", "all"):
        return "both"
    return "memory"


def _norm(p):
    """case-folded POSIX-style path with no leading slash / drive letter"""
    s = unicodedata.normalize("NFC", _slashes(p)).strip()
    if _DRIVE.match(s):
        s = s[3:]
    s = s.lstrip("/")
    out = []
    for part in s.split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            if out:
                out.pop()
            continue
        out.append(part)
    return "/".join(out).casefold()


def _keys(path):
    """possible index keys for a path: full, Contents tail, 3-part tail, basename"""
    n = _norm(path)
    parts = n.split("/") if n else []
    keys = []
    for k in ([n] if n else []):
        if k not in keys:
            keys.append(k)
    if "contents" in parts:
        k = "/".join(parts[parts.index("contents"):])
        if k not in keys:
            keys.append(k)
    if len(parts) > 3:
        k = "/".join(parts[-3:])
        if k not in keys:
            keys.append(k)
    if parts:
        k = parts[-1]
        if k not in keys:
            keys.append(k)
    return keys


def _read(path):
    """read a small file, returning b'' for anything unreadable/oversized"""
    try:
        if os.path.getsize(path) > MAX_ANLZ_BYTES:
            return b""
        with open(path, "rb") as f:
            return f.read(MAX_ANLZ_BYTES + 1)
    except Exception:
        return b""


def _path_tag(body):
    """PPTH: len_path then a UTF-16BE string with a trailing NUL"""
    n = _u32(body, 0)
    if n < 2 or n > len(body) + 2:
        raise ValueError("bad PPTH length")
    raw = body[4:4 + min(n - 2, max(0, len(body) - 4))]
    return raw.decode("utf-16-be", "replace").rstrip("\x00")


def _beat_tick(data, o):
    """8 bytes: bar beat (u16), tempo x100 (u16), time in ms (u32)"""
    return {"beat": _u16(data, o), "bpm": _u16(data, o + 2) / 100.0,
            "seconds": _u32(data, o + 4) / 1000.0}


def _pqtz(body, cap=MAX_BEATS):
    if len(body) < 12:
        raise ValueError("short PQTZ")
    count = min(_u32(body, 8), cap, max(0, (len(body) - 12) // 8))
    return [_beat_tick(body, 12 + 8 * i) for i in range(count)]


def _pqt2(body):
    """Extended beat grid: 44-byte header (after the 12-byte tag header) with
    two old-style 8-byte beat ticks at 12 and 20, then count 2-byte entries.
    The 2-byte entries are not public; we only need the two header ticks."""
    if len(body) < 44:
        raise ValueError("short PQT2")
    beats = [_beat_tick(body, 12), _beat_tick(body, 20)]
    _u32(body, 28)                                  # entry_count (validated)
    return [b for b in beats if b["seconds"] < DAY_MS]


def _cues(body, tag):
    """PCOB/PCO2 cue list; returns memory/hot points and loops for callers."""
    if tag == b"PCOB":
        if len(body) < 12:
            raise ValueError("short PCOB")
        ctype, count = _u32(body, 0), _u16(body, 6)
        pos, min_entry, default_len, magic = 12, 40, 56, b"PCPT"
    else:
        if len(body) < 8:
            raise ValueError("short PCO2")
        ctype, count = _u32(body, 0), _u16(body, 4)
        pos, min_entry, default_len, magic = 8, 48, 48, b"PCP2"
    out = []
    for _ in range(min(count, MAX_CUES)):
        if pos + 12 > len(body) or body[pos:pos + 4] != magic:
            break
        size = _u32(body, pos + 8) or default_len
        if size < min_entry or pos + size > len(body):
            break
        hot = _u32(body, pos + 12)
        if tag == b"PCOB":
            kind = body[pos + 28]                   # 1 = point, 2 = loop
            ms = _u32(body, pos + 32)
            loop_ms = _u32(body, pos + 36)
        else:
            kind = body[pos + 16]
            ms = _u32(body, pos + 20)
            loop_ms = _u32(body, pos + 24)
        if ms < DAY_MS:
            out.append({"seconds": ms / 1000.0, "ms": ms, "hot": hot,
                        "type": kind, "loop_seconds": loop_ms / 1000.0,
                        "kind": "memory" if ctype == 0 and hot == 0 else "hot",
                        "tag": tag.decode("ascii")})
        pos += size
    return out


def _cue_candidates(cues):
    """Return the two supported single-cue sources: memory points and hot A."""
    return {
        "memory": [c for c in cues if c["kind"] == "memory" and c["type"] == 1],
        "hotA": [c for c in cues
                 if c["kind"] == "hot" and c["hot"] == 1 and c["type"] == 1],
    }


def parse_anlz(data, filename="", max_beats=MAX_BEATS):
    """Parse one ANLZ file's bytes. Never raises; `error` describes a bad file.
    max_beats caps the PQTZ grid read (the scan keeps only the first 4).

    Result: {path, cues, beats, tags, filename, error}. `cues` contains both
    memory and hot entries; callers choose the ones they want.
    """
    out = {"path": "", "cues": [], "beats": [], "tags": [],
           "filename": filename, "error": ""}
    try:
        if len(data) < 12 or data[:4] != b"PMAI":
            raise ValueError("not an ANLZ (PMAI) file")
        hlen, flen = _u32(data, 4), _u32(data, 8)
        if hlen < 12 or hlen > len(data):
            raise ValueError("bad ANLZ header length")
        end = min(len(data), flen) if 12 <= flen <= len(data) else len(data)
        pos = hlen
        while pos + 12 <= end:
            tag = data[pos:pos + 4]
            tlen = _u32(data, pos + 8)
            if tlen < 12 or pos + tlen > end:
                break                                # stop at damage, keep what we have
            body = data[pos + 12:pos + tlen]
            out["tags"].append(tag.decode("ascii", "replace"))
            try:
                if tag == b"PPTH":
                    out["path"] = _path_tag(body)
                elif tag == b"PQTZ":
                    out["beats"].extend(_pqtz(body, max_beats))
                elif tag == b"PQT2":
                    out["beats"].extend(_pqt2(body))
                elif tag in (b"PCOB", b"PCO2"):
                    out["cues"].extend(_cues(body, tag))
            except Exception:
                pass                                 # one bad tag must not lose the file
            pos += tlen
    except Exception as e:
        out["error"] = str(e)
    return out


def parse_file(path):
    """parse_file(anlz_path) -> parse_anlz(bytes), never raises"""
    return parse_anlz(_read(path), os.path.basename(path))


def anlz_hash(relpath):
    """(p, hash) for /PIONEER/USBANLZ/P{p:03X}/{hash:08X}/ANLZ0000.*.

    Algorithm from the community reverse-engineering notes linked in
    RB_CUE_REPORT.md; now checked against real USBANLZ folder names.
    """
    s = _slashes(relpath).strip()
    if _DRIVE.match(s):
        s = s[3:]
    h = 0
    for ch in "/" + s.lstrip("/"):
        c = ord(ch) & 0xFFFF
        h = (h * 0x5BC9 + c) & 0xFFFFFFFF
        h = (h * 0x93B5 + c) & 0xFFFFFFFF
    v = h % 200003
    p = ((v >> 0) & 0x01) | ((v >> 1) & 0x02) | ((v >> 4) & 0x04) | \
        ((v >> 4) & 0x08) | ((v >> 5) & 0x10) | ((v >> 8) & 0x20) | \
        ((v >> 10) & 0x40)
    return p, v


class CueMap(dict):
    """{audio-relative-path: MEMORY cue seconds} plus mode-aware lookups.

    The dict view deliberately shows only the default "memory" mode. All
    supported sources are kept in _index/_hashed so the mode can change
    without rescanning the USB.
    """

    def __init__(self, root):
        dict.__init__(self)
        self.root = os.path.abspath(root)
        self.media_root = self.root
        if os.path.basename(self.root).casefold() == "contents":
            parent = os.path.dirname(self.root)
            if os.path.isdir(os.path.join(parent, "PIONEER")):
                self.media_root = parent
        self.details_map = {}
        self._index = {}
        self._hashed = {}
        self._names = {}                             # file name -> how many audio files have it
        self.scanned = False

    def _rel(self, path):
        if os.path.isabs(path) or str(path).startswith(("/", "\\")):
            try:
                return _norm(os.path.relpath(path, self.root))
            except Exception:
                return _norm(path)
        return _norm(path)

    def _for_mode(self, recs, mode):
        """Candidate records for one mode, narrowed to the best file priority.

        MEMORY and HOT A are separate sources; BOTH prefers any memory record
        over hot-A records, even if the hot A came from a higher-priority EXT.
        """
        mode = normalize_mode(mode)
        if mode == "memory":
            pool = [r for r in recs if r["source"] == "memory"]
        elif mode == "hotA":
            pool = [r for r in recs if r["source"] == "hotA"]
        else:
            pool = [r for r in recs if r["source"] == "memory"] or \
                   [r for r in recs if r["source"] == "hotA"]
        if not pool:
            return []
        priority = max(r["priority"] for r in pool)
        return [r for r in pool if r["priority"] == priority]

    def _best(self, recs, mode):
        pool = self._for_mode(recs, mode)
        return min(pool, key=lambda r: r["cue"]) if pool else None

    def _match(self, rel, mode):
        keys = _keys(rel)
        for i, key in enumerate(keys):
            recs = self._index.get(key)
            if not recs:
                continue
            pool = self._for_mode(recs, mode)
            if not pool:
                continue
            if i == len(keys) - 1:                   # the bare file name
                exact = [r for r in pool if _norm(r["path"]) == key]
                if exact:
                    pool = exact
                elif len({_norm(r["path"]) for r in recs}) > 1 or self._names.get(key, 0) > 1:
                    return None                      # ambiguous basename
            return min(pool, key=lambda r: r["cue"])
        return None

    def _rel_candidates(self, path):
        """Relative-path forms to try for an absolute, /Contents-style or bare path."""
        out = []

        def add(v):
            n = _norm(v)
            if n and n not in out:
                out.append(n)

        raw = _slashes(path)
        if os.path.isabs(path) or raw.startswith("/"):
            for base in (self.root, self.media_root):
                try:
                    add(os.path.relpath(path, base))
                except Exception:
                    pass
        add(raw)
        add(self._rel(path))
        return out

    def _case_rel_candidates(self, path):
        """Case-preserving paths for the hash (anlz_hash is case-sensitive)."""
        out = []

        def add(v):
            v = _slashes(v).lstrip("/")
            if v and v not in out:
                out.append(v)

        raw = _slashes(path)
        if os.path.isabs(path) or raw.startswith("/"):
            for base in (self.root, self.media_root):
                try:
                    add(os.path.relpath(path, base))
                except Exception:
                    pass
        add(raw)
        return out

    def _rec_for_rel(self, rel, mode):
        rec = self._match(rel, mode)
        if rec is not None:
            return rec
        try:
            recs = self._hashed.get(anlz_hash(rel), [])
        except Exception:
            recs = []
        return self._best(recs, mode)

    def _rec_for(self, path, mode):
        for rel in self._rel_candidates(path):
            rec = self._rec_for_rel(rel, mode)
            if rec is not None:
                return rec
        for rel in self._case_rel_candidates(path):
            try:
                recs = self._hashed.get(anlz_hash(rel), [])
            except Exception:
                recs = []
            rec = self._best(recs, mode)
            if rec is not None:
                return rec
        return None

    def scan(self):
        """Walk the export once (read-only), recording MEMORY and HOT A cues."""
        anlz, audio = [], []
        try:
            for dp, dirs, files in os.walk(self.media_root, onerror=lambda e: None,
                                           followlinks=False):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for name in files:
                    if _ANLZ_NAME.match(name):
                        anlz.append(os.path.join(dp, name))
                    elif name.lower().endswith(AUDIO_EXTS):
                        audio.append(_slashes(os.path.relpath(os.path.join(dp, name),
                                                               self.media_root)))
                    if len(anlz) >= MAX_ANLZ_FILES and len(audio) >= MAX_AUDIO_FILES:
                        break
                if len(anlz) >= MAX_ANLZ_FILES and len(audio) >= MAX_AUDIO_FILES:
                    break
        except Exception:
            pass
        self._names = {}
        for rel in audio:
            k = _norm(rel).split("/")[-1]
            self._names[k] = self._names.get(k, 0) + 1
        for fp in anlz:
            try:
                data = _read(fp)
                if not data:
                    continue
                info = parse_anlz(data, os.path.basename(fp), 4)
                candidates = _cue_candidates(info["cues"])
                upper = fp.upper()
                priority = 2 if upper.endswith(".EXT") else (1 if upper.endswith(".2EX") else 0)
                hdir = os.path.basename(os.path.dirname(fp))
                pdir = os.path.basename(os.path.dirname(os.path.dirname(fp)))
                hkey = ((int(pdir[1:], 16), int(hdir, 16))
                        if _P_DIR.match(pdir) and _P_HASH.match(hdir) else None)
                common = {"path": info["path"],
                          "anlz": _slashes(os.path.relpath(fp, self.media_root)),
                          "beats": [b["seconds"] for b in info["beats"][:4]],
                          "priority": priority}
                for source in ("memory", "hotA"):
                    group = candidates[source]
                    if not group:
                        continue
                    c = min(group, key=lambda c: c["seconds"])
                    rec = dict(common, source=source, cue=c["seconds"], tag=c["tag"])
                    for key in _keys(info["path"]):
                        self._index.setdefault(key, []).append(rec)
                    if hkey is not None:
                        self._hashed.setdefault(hkey, []).append(rec)
            except Exception:
                continue
        for rel in audio:
            rec = self._rec_for_rel(rel, "memory")
            if rec is not None:
                self[rel] = rec["cue"]
                self.details_map[rel] = dict(rec, audio=rel)
        self.scanned = True
        return self

    def cue_for(self, path, mode="memory"):
        """cue seconds for a path, using mode: memory | hotA | both."""
        rec = self._rec_for(path, mode)
        return rec["cue"] if rec is not None else None

    def lookup(self, path, mode="memory"):
        """Backwards-compatible alias for cue_for()."""
        return self.cue_for(path, mode)

    def details(self, path, mode="memory"):
        """{cue, source, tag, path, anlz, beats, audio} or None."""
        rec = self._rec_for(path, mode)
        if rec is None:
            return None
        return dict(rec, audio=self._rel(path))

    def track_id(self, path):
        """stable-ish identity for cfg keys: relative path + byte size"""
        rel = _norm(os.path.relpath(path, self.media_root)) if os.path.isabs(path) else self._rel(path)
        fp = os.path.join(self.media_root, rel.replace("/", os.sep))
        try:
            size = os.path.getsize(fp)
        except Exception:
            size = ""
        return rel + "|" + str(size)


def scan(root):
    """scan(root) -> CueMap whose dict view is the default MEMORY mapping."""
    return CueMap(root).scan()


def cue_for(root, path, mode="memory", cue_map=None):
    """cue_for(root, path, mode="memory"[, map]) -> seconds or None."""
    try:
        m = cue_map if cue_map is not None else scan(root)
        return m.cue_for(path, mode)
    except Exception:
        return None


def lookup(root, path, cue_map=None, mode="memory"):
    """lookup(root, path[, map][, mode]) -> cue seconds or None (never raises)."""
    return cue_for(root, path, mode, cue_map)
