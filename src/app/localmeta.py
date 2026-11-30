"""localmeta.py -- tiny, read-only tag reader for local music files (stdlib only).

Reads only file headers/tails (no ffmpeg, no audio decode):

* MP3: ID3v2.2/2.3/2.4 text frames (TIT2/TT2, TPE1/TP1, TBPM/TBP,
  TDRC/TYER/TDAT/TYE) and an ID3v1 tail fallback.
* FLAC: Vorbis comment metadata block.  OGG Vorbis: first ``\\x03vorbis`` packet.
* M4A/MP4: moov/udta/meta/ilst atoms (©nam, ©ART, ©day, tmpo).

Release date: ID3v2 TDRC or v2.3 TYER/TDAT, Vorbis DATE/YEAR, ilst ©day are
parsed to ``YYYY`` or ``YYYY-MM-DD``.  Nothing is guessed from mtimes.

The grouped CDJ-style view API lives in rbmeta.py and is re-exported here so a
caller can import just one of the two modules.  Never raises on bad files.
"""

from __future__ import annotations

import os
import re
import struct
from collections import OrderedDict
from dataclasses import dataclass
from typing import Optional

from rbmeta import (Entry, SOURCE_LOCAL, SOURCE_NAS, SOURCE_USB, group_entries,
                    iter_grouped, make_entry)  # re-export, no circular import

_YEAR_RE = re.compile(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)")
_DATE_RE = re.compile(r"^(\d{4})[-/.]?(\d{2})?[-/.]?(\d{2})?")
_HEAD = 256 * 1024          # enough for ID3/FLAC/OGG headers
_MP4_HEAD = 2 * 1024 * 1024  # moov can sit late in an m4a
_MAX_COMMENTS = 512


@dataclass(frozen=True)
class Tags:
    title: str = ""
    artist: str = ""
    bpm: float = 0.0
    date: str = ""
    album: str = ""

    def any(self) -> bool:
        return bool(self.title or self.artist or self.bpm or self.date or self.album)


def _clean(s: str) -> str:
    return (s or "").replace("\x00", " ").strip()


def _date(s: str) -> str:
    """Return YYYY or YYYY-MM-DD from a tag, or "" if nothing plausible."""
    try:
        s = _clean(s)
        m = _DATE_RE.match(s)
        if m:
            y = int(m.group(1))
            if 1900 <= y <= 2100:
                mo, d = m.group(2), m.group(3)
                if mo and d and 1 <= int(mo) <= 12 and 1 <= int(d) <= 31:
                    return f"{y}-{int(mo):02d}-{int(d):02d}"
                return str(y)
        m = _YEAR_RE.search(s)
        return m.group(1) if m else ""
    except Exception:
        return ""


def _bpm(s: str) -> float:
    try:
        v = float(_clean(s).split("\x00")[0].replace(",", "."))
        return v if 20 <= v <= 400 else 0.0
    except Exception:
        return 0.0


def _syncsafe(b: bytes) -> int:
    try:
        return ((b[0] & 0x7F) << 21) | ((b[1] & 0x7F) << 14) | ((b[2] & 0x7F) << 7) | (b[3] & 0x7F)
    except Exception:
        return 0


def _text(body: bytes) -> str:
    """Decode an ID3 text frame payload (first value only)."""
    try:
        if not body:
            return ""
        enc, raw = body[0], body[1:]
        if enc == 0:
            s = raw.decode("latin-1", "replace")
        elif enc == 1:
            s = raw.decode("utf-16", "replace")
        elif enc == 2:
            s = raw.decode("utf-16-be", "replace")
        elif enc == 3:
            s = raw.decode("utf-8", "replace")
        else:
            s = raw.decode("latin-1", "replace")
        return _clean(s.split("\x00")[0])
    except Exception:
        return ""


def _id3v2(head: bytes) -> Tags:
    try:
        if len(head) < 10 or head[:3] != b"ID3":
            return Tags()
        ver, flags = head[3], head[5]
        size = _syncsafe(head[6:10])
        if size <= 0:
            return Tags()
        end = min(10 + size, len(head))
        pos = 10
        if flags & 0x40:                      # extended header
            ext = _syncsafe(head[pos + 4:pos + 8]) + 4 if ver == 4 and pos + 8 <= end else \
                  int.from_bytes(head[pos:pos + 4], "big") if pos + 4 <= end else 0
            pos += min(max(ext, 0), end - pos)
        title = artist = album = date = ""
        bpm = 0.0
        short = ver == 2
        keys = {(b"TIT2" if not short else b"TT2"): "title",
                (b"TPE1" if not short else b"TP1"): "artist",
                (b"TALB" if not short else b"TAL"): "album",
                (b"TBPM" if not short else b"TBP"): "bpm",
                b"TDRC": "date", b"TYER": "date", b"TDAT": "date2", b"TYE": "date",
                b"TDRL": "date"}
        hops = 0
        while pos + (6 if short else 10) <= end and hops < 256:
            hops += 1
            n = 6 if short else 10
            fid = head[pos:pos + (3 if short else 4)]
            fsz = int.from_bytes(head[pos + 3:pos + 6], "big") if short else \
                  (_syncsafe(head[pos + 4:pos + 8]) if ver == 4 else
                   int.from_bytes(head[pos + 4:pos + 8], "big"))
            if not fid.strip(b"\x00") or fsz <= 0 or pos + n + fsz > end:
                break
            body = head[pos + n:pos + n + fsz]
            k = keys.get(fid)
            v = _text(body)
            if k == "title":
                title = title or v
            elif k == "artist":
                artist = artist or v
            elif k == "album":
                album = album or v
            elif k == "bpm":
                bpm = bpm or _bpm(v)
            elif k == "date":
                date = date or _date(v)
            elif k == "date2" and not date:     # v2.3 TDAT is DDMM; combine with TYER later
                date = date or v
            pos += n + fsz
        return Tags(title, artist, bpm, date, album)
    except Exception:
        return Tags()


def _id3v1(tail: bytes) -> Tags:
    try:
        if len(tail) < 128 or tail[:3] != b"TAG":
            return Tags()
        return Tags(_clean(tail[3:33].decode("latin-1", "replace")),
                    _clean(tail[33:63].decode("latin-1", "replace")),
                    0.0, _date(_clean(tail[93:97].decode("latin-1", "replace"))),
                    _clean(tail[63:93].decode("latin-1", "replace")))
    except Exception:
        return Tags()


def _vorbis(buf: bytes, offset: int) -> Tags:
    """Parse a Vorbis comment block at ``offset`` (little-endian lengths)."""
    try:
        p = offset
        vl = struct.unpack_from("<I", buf, p)[0]
        p += 4 + min(vl, len(buf))
        cnt = min(struct.unpack_from("<I", buf, p)[0], _MAX_COMMENTS)
        p += 4
        title = artist = album = date = ""
        bpm = 0.0
        for _ in range(cnt):
            n = struct.unpack_from("<I", buf, p)[0]
            p += 4
            if n > len(buf) - p:
                break
            s = buf[p:p + n].decode("utf-8", "replace")
            p += n
            if "=" not in s:
                continue
            k, v = s.split("=", 1)
            k, v = k.strip().upper(), _clean(v)
            if k in ("TITLE", "TIT2"):
                title = title or v
            elif k in ("ARTIST", "TPE1"):
                artist = artist or v
            elif k in ("ALBUM", "TALB"):
                album = album or v
            elif k in ("BPM", "TBPM"):
                bpm = bpm or _bpm(v)
            elif k in ("DATE", "YEAR", "RELEASEDATE", "TDRL"):
                date = date or _date(v)
        return Tags(title, artist, bpm, date, album)
    except Exception:
        return Tags()


def _flac(head: bytes) -> Tags:
    try:
        if head[:4] != b"fLaC":
            return Tags()
        p, blocks = 4, 0
        while p + 4 <= len(head) and blocks < 64:
            blocks += 1
            h = head[p]
            ln = int.from_bytes(head[p + 1:p + 4], "big")
            p += 4
            if ln > len(head) - p:
                break
            if (h & 0x7F) == 4:                 # VORBIS_COMMENT
                return _vorbis(head, p)
            p += ln
            if h & 0x80:                        # last block
                break
    except Exception:
        pass
    return Tags()


def _ogg(head: bytes) -> Tags:
    try:
        i = head.find(b"\x03vorbis")
        if i < 0:
            return Tags()
        return _vorbis(head, i + 7)
    except Exception:
        return Tags()


def _atoms(data: bytes, start: int, end: int, depth: int = 0):
    """(type, payload_start, atom_end) for atoms in [start, end)."""
    p = start
    while p + 8 <= end and depth < 8:
        size = struct.unpack_from(">I", data, p)[0]
        typ = data[p + 4:p + 8]
        hdr = 8
        if size == 1 and p + 16 <= end:
            size = struct.unpack_from(">Q", data, p + 8)[0]
            hdr = 16
        elif size == 0:
            size = end - p
        if size < hdr or p + size > end:
            return
        yield typ, p + hdr, p + size
        p += size


def _mp4(data: bytes) -> Tags:
    try:
        ilst = None
        for t, s, e in _atoms(data, 0, len(data)):
            if t != b"moov":
                continue
            for t2, s2, e2 in _atoms(data, s, e, 1):
                if t2 != b"udta":
                    continue
                for t3, s3, e3 in _atoms(data, s2, e2, 2):
                    if t3 != b"meta":
                        continue
                    for t4, s4, e4 in _atoms(data, s3 + 4, e3, 3):  # meta has 4B version/flags
                        if t4 == b"ilst":
                            ilst = (s4, e4)
                            break
        if not ilst:
            return Tags()
        title = artist = album = date = ""
        bpm = 0.0
        wanted = {b"\xa9nam": "title", b"\xa9ART": "artist", b"\xa9alb": "album",
                  b"\xa9day": "date", b"tmpo": "bpm"}
        for t, s, e in _atoms(data, ilst[0], ilst[1]):
            k = wanted.get(t)
            if not k:
                continue
            for t2, s2, e2 in _atoms(data, s, e, 1):
                if t2 != b"data" or s2 + 8 > e2:
                    continue
                raw = data[s2 + 8:e2]                 # skip 4B type/locale + 4B flags
                v = _clean(raw.decode("utf-8", "replace"))
                if k == "title":
                    title = title or v
                elif k == "artist":
                    artist = artist or v
                elif k == "album":
                    album = album or v
                elif k == "date":
                    date = date or _date(v)
                elif k == "bpm":
                    bpm = bpm or _bpm(str(int.from_bytes(raw[:2], "big")))
        return Tags(title, artist, bpm, date, album)
    except Exception:
        return Tags()


def read_tags(path: str) -> Tags:
    """Read title/artist/BPM/date from a local audio file.  Never raises."""
    try:
        with open(path, "rb") as f:
            head = f.read(_MP4_HEAD if str(path).lower().endswith((".m4a", ".mp4")) else _HEAD)
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 128), os.SEEK_SET)
            tail = f.read(128) if size >= 128 else b""
        if not head:
            return Tags()
        ext = os.path.splitext(str(path))[1].lower()
        if head[:3] == b"ID3":
            t = _id3v2(head)
            v1 = _id3v1(tail)
            return Tags(t.title or v1.title, t.artist or v1.artist,
                        t.bpm, t.date or v1.date, t.album or v1.album)
        if ext in (".m4a", ".mp4", ".aac", ".alac"):
            return _mp4(head)
        if head[:4] == b"fLaC":
            return _flac(head)
        if head[:4] == b"OggS":
            return _ogg(head)
        if ext in (".mp3", ".aif", ".aiff", ".wav"):
            return _id3v1(tail)                      # AIF/WAV rarely carry ID3, harmless
        return Tags()
    except Exception:
        return Tags()


def as_entry(path: str, tags: Optional[Tags] = None, key: str = "",
             size: float = 0.0, folder: str = "") -> Entry:
    """Turn a local file + tags into a grouped-view Entry."""
    try:
        t = tags or read_tags(path)
        return make_entry(key or f"local:{path}", path, SOURCE_LOCAL, t.title, t.artist,
                          t.bpm, t.date, 0.0, size, folder)
    except Exception:
        return make_entry(key or f"local:{path}", path, SOURCE_LOCAL)


class TagCache:
    """Small LRU keyed by path with an (mtime, size) signature; UI-thread safe."""

    def __init__(self, maxsize: int = 128):
        self.maxsize = max(1, int(maxsize or 128))
        self._d: OrderedDict[str, tuple[tuple, Tags]] = OrderedDict()

    def get(self, path: str) -> Tags:
        try:
            st = os.stat(path)
            sig = (int(st.st_mtime), st.st_size)
            hit = self._d.get(path)
            if hit and hit[0] == sig:
                self._d.move_to_end(path)
                return hit[1]
            tags = read_tags(path)
            self._d[path] = (sig, tags)
            if len(self._d) > self.maxsize:
                self._d.popitem(last=False)
            return tags
        except Exception:
            return Tags()

    def clear(self) -> None:
        try:
            self._d.clear()
        except Exception:
            pass


__all__ = ["Tags", "TagCache", "read_tags", "as_entry", "Entry", "make_entry",
           "iter_grouped", "group_entries", "SOURCE_LOCAL", "SOURCE_USB", "SOURCE_NAS"]
