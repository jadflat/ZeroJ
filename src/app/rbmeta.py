"""rbmeta.py -- read-only metadata for Rekordbox USB exports (stdlib only).

What is established from the real stick (ZeroJ 0.3.27, export dated 2022):

* ``PIONEER/rekordbox/export.pdb`` is a DeviceSQL file: 4096-byte pages, a
  table directory at 0x1C, linked data pages, and rows in a page heap.  The
  Tracks table (type 0x00) has fixed fields at:
      0x38 u32 tempo (BPM * 100), 0x44 u32 artist id, 0x48 u32 track id,
      0x50 u16 year, 0x54 u16 duration (seconds), 0x5E u16[21] string offsets.
  String slots: 14 ANLZ path, 17 title, 19 filename, 20 full /Contents path,
  10 date added, 11 release date (empty on this stick).
* Artists table (type 0x02) maps the u32 id at +4 to a DeviceSQL name.
* A track's BPM can be 0 when it has not been analysed.  Its ANLZ file
  (``PIONEER/USBANLZ/Pxxx/xxxxxxxx/ANLZ0000.DAT``) is a PMAI container with
  child tags PPTH (UTF-16BE audio path) and PQTZ (beat grid); each PQTZ beat
  entry is ``u16 beat, u16 tempo(BPM*100), u32 time_ms``.  Empty PQTZ means
  there is no analyser BPM to recover.

Release date: the ``release_date`` string is preferred.  On the real export it
is empty for every track, so the fixed ``year`` field is used when it is a
plausible 1900..2100 value.  ``date_added`` is NOT treated as a release date.
Anything else is returned as "" (unknown); no guessing.

No file is ever written.  Every public function is defensive: malformed data
yields empty results rather than an exception.
"""

from __future__ import annotations

import os
import re
import struct
from collections import OrderedDict
from dataclasses import dataclass
from typing import Iterable, Iterator, Optional

SOURCE_USB = "USB"
SOURCE_LOCAL = "LOCAL"
SOURCE_NAS = "NAS"

_PAGE_HEADER = 0x28
_ROW_GROUP = 0x24
_TRACK_FIXED = struct.Struct("<HHIIIIIHH12I5H HBBHH")   # 94 bytes, 31 fields
_STR_OFFS = struct.Struct("<21H")
_MAX_PAGES = 20000
_MAX_TAG_FILE = 512 * 1024

_YEAR_RE = re.compile(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)")
_DATE_RE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})")


# --------------------------------------------------------------------------- small helpers
def _u16(buf: bytes, off: int) -> int:
    if 0 <= off <= len(buf) - 2:
        return struct.unpack_from("<H", buf, off)[0]
    return 0


def _u32(buf: bytes, off: int) -> int:
    if 0 <= off <= len(buf) - 4:
        return struct.unpack_from("<I", buf, off)[0]
    return 0


def _be16(buf: bytes, off: int) -> int:
    if 0 <= off <= len(buf) - 2:
        return struct.unpack_from(">H", buf, off)[0]
    return 0


def _be32(buf: bytes, off: int) -> int:
    if 0 <= off <= len(buf) - 4:
        return struct.unpack_from(">I", buf, off)[0]
    return 0


def norm_rel(path: str) -> str:
    """Normalise a Rekordbox path to a path relative to the USB's Contents/."""
    try:
        p = str(path or "").replace("\\", "/").strip().lstrip("/")
        if p[:9].upper() == "CONTENTS/":
            p = p[9:]
        return p
    except Exception:
        return ""


def base_of(path: str) -> str:
    return norm_rel(path).rsplit("/", 1)[-1]


def decode_devicesql(buf: bytes, off: int) -> str:
    """Decode one DeviceSQL string.  Short ASCII: odd length byte.  Long:
    ``0x40`` ASCII / ``0x90`` UTF-16LE plus a u16 total length.  Bad strings
    decode to "".
    """
    try:
        if off < 0 or off >= len(buf):
            return ""
        b0 = buf[off]
        if b0 in (0x00, 0x40):
            return ""
        if b0 & 1:                                   # short ASCII
            n = (b0 >> 1) - 1
            if n <= 0 or off + 1 + n > len(buf):
                return ""
            return buf[off + 1:off + 1 + n].decode("ascii", "replace").rstrip("\x00")
        total = _u16(buf, off + 1)
        if total < 4 or off + total > len(buf):
            return ""
        raw = buf[off + 4:off + total]
        enc = "utf-16-le" if (b0 & 0x90) == 0x90 else "utf-16-be" if (b0 & 0x10) else "latin-1"
        return raw.decode(enc, "replace").rstrip("\x00")
    except Exception:
        return ""


def parse_date(release: str = "", year: int = 0) -> str:
    """Return ``YYYY-MM-DD`` / ``YYYY`` / "" from a RB release string or year."""
    try:
        s = (release or "").strip()
        m = _DATE_RE.match(s)
        if m:
            y, mo, d = (int(x) for x in m.groups())
            if 1900 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31:
                return f"{y:04d}-{mo:02d}-{d:02d}"
        m = _YEAR_RE.search(s)
        if m:
            return m.group(1)
        y = int(year or 0)
        if 1900 <= y <= 2100:
            return str(y)
    except Exception:
        pass
    return ""


# --------------------------------------------------------------------------- public data
@dataclass(frozen=True)
class Meta:
    """One resolved track.  ``bpm``/``date``/``seconds`` are 0/"" when unknown."""
    key: str = ""
    path: str = ""                 # relative path under Contents/ (USB) or a local/NAS path
    basename: str = ""
    title: str = ""
    artist: str = ""
    bpm: float = 0.0
    date: str = ""
    seconds: float = 0.0
    anlz: str = ""
    extra: str = ""                # date_added, kept for diagnostics only


@dataclass(frozen=True)
class Entry:
    """Ready-to-display item for the grouped CDJ-style views."""
    key: str                       # stable: rb:<id> / local:<path> / nas:<host/share/path>
    label: str                     # what draw_lib() shows before any decoration
    path: str                      # passed to load_to() (LOCAL/USB) or net_load() (NAS)
    source: str = SOURCE_LOCAL
    title: str = ""
    artist: str = ""
    bpm: float = 0.0
    date: str = ""
    seconds: float = 0.0
    size: float = 0.0
    folder: str = ""


def make_entry(key: str, path: str, source: str = SOURCE_LOCAL, title: str = "",
               artist: str = "", bpm: float = 0.0, date: str = "", seconds: float = 0.0,
               size: float = 0.0, folder: str = "", label: str = "") -> Entry:
    """Build an Entry from whatever metadata the caller has (used by czdj.py)."""
    try:
        title = str(title or "")
        artist = str(artist or "")
        bpm = float(bpm or 0.0)
        path = str(path or "")
        folder = str(folder or (os.path.dirname(path.replace("\\", "/")) if path else ""))
        if not label:
            label = title or os.path.splitext(path.rsplit("/", 1)[-1])[0] or path
        return Entry(key=key or f"{source.lower()}:{path}", label=label, path=path,
                     source=source, title=title, artist=artist, bpm=bpm,
                     date=str(date or ""), seconds=float(seconds or 0.0),
                     size=float(size or 0.0), folder=folder)
    except Exception:
        return Entry(key=str(key or ""), label=str(label or ""), path=str(path or ""), source=source)


def entry_from_meta(m: Meta) -> Entry:
    """Convert a USB Meta into a grouped-view Entry."""
    return make_entry(m.key, m.path, SOURCE_USB, m.title, m.artist, m.bpm,
                      m.date, m.seconds, folder=os.path.dirname(m.path))


# --------------------------------------------------------------------------- DeviceSQL container
def _table_dir(data: bytes) -> Iterator[tuple[int, int, int]]:
    """(type, first_page, last_page) from page 0, defensively."""
    try:
        ps = _u32(data, 4)
        if not (128 <= ps <= 65536) or len(data) < ps:
            return
        n = min(_u32(data, 8), 64)
        for i in range(n):
            off = 0x1C + i * 16
            if off + 16 > len(data):
                break
            yield _u32(data, off), _u32(data, off + 8), _u32(data, off + 12)
    except Exception:
        return


def _page_rows(page: bytes, page_size: int) -> list[int]:
    """Offsets of present rows in a data page (row groups grow down from end)."""
    out: list[int] = []
    try:
        if len(page) < page_size or (page[27] & 0x40):
            return out
        n = page[24] + 0x100 * (page[25] & 1)
        if not n or n > 4096:
            return out
        groups = (n + 15) // 16
        for g in range(groups):
            base = page_size - g * _ROW_GROUP
            if base < _PAGE_HEADER + 8 or base - 6 > page_size:
                break
            mask = _u16(page, base - 4)
            cnt = 16 if g < groups - 1 else (n - 1) % 16 + 1
            for i in range(cnt):
                if (mask >> i) & 1:
                    off = _PAGE_HEADER + _u16(page, base - 6 - 2 * i)
                    if _PAGE_HEADER <= off < page_size - 8:
                        out.append(off)
    except Exception:
        pass
    return out


def _table_rows(data: bytes, page_size: int, first: int, last: int) -> Iterator[tuple[bytes, int]]:
    """Yield (page_bytes, row_offset) for a linked table, with cycle protection."""
    seen: set[int] = set()
    page = first
    total = len(data) // page_size
    try:
        while 0 <= page < total and page not in seen and len(seen) < _MAX_PAGES:
            seen.add(page)
            pg = data[page * page_size:(page + 1) * page_size]
            for off in _page_rows(pg, page_size):
                yield pg, off
            if page == last:
                break
            page = _u32(pg, 12)                 # next_page
    except Exception:
        return


def _artists(data: bytes, page_size: int) -> dict[int, str]:
    out: dict[int, str] = {}
    for typ, first, last in _table_dir(data):
        if typ != 2:
            continue
        for pg, off in _table_rows(data, page_size, first, last):
            try:
                subtype = _u16(pg, off)
                aid = _u32(pg, off + 4)
                if not aid:
                    continue
                if subtype == 0x64:
                    noff = _u16(pg, off + 0x0A)
                else:
                    noff = pg[off + 9] if off + 9 < len(pg) else 0
                name = decode_devicesql(pg, off + noff)
                if name:
                    out[aid] = name
            except Exception:
                continue
        break
    return out


def _parse_tracks(data: bytes) -> list[Meta]:
    """Parse export.pdb into Meta records.  A malformed row is skipped."""
    out: list[Meta] = []
    try:
        ps = _u32(data, 4)
        if not (128 <= ps <= 65536) or len(data) < ps:
            return out
        names = _artists(data, ps)
        for typ, first, last in _table_dir(data):
            if typ != 0:
                continue
            for pg, off in _table_rows(data, ps, first, last):
                if off + _TRACK_FIXED.size + 42 > len(pg):
                    continue
                try:
                    f = _TRACK_FIXED.unpack_from(pg, off)
                    if f[0] != 0x24:                # track row subtype
                        continue
                    tempo, aid, tid = f[16], f[19], f[20]
                    year, duration = f[23], f[25]
                    so = _STR_OFFS.unpack_from(pg, off + _TRACK_FIXED.size)
                    # only the slots the app reads (11 release, 14 ANLZ, 17 title,
                    # 19/20 path); slot 10 (date_added) is diagnostics-only: not decoded
                    rel = norm_rel(decode_devicesql(pg, off + so[20])
                                   or decode_devicesql(pg, off + so[19]))
                    if not rel:
                        continue
                    bpm = tempo / 100.0 if 2000 <= tempo <= 40000 else 0.0
                    title = decode_devicesql(pg, off + so[17]).strip()
                    if not title:
                        title = os.path.splitext(base_of(rel))[0]
                    out.append(Meta(
                        key=f"rb:{tid}", path=rel, basename=base_of(rel),
                        title=title, artist=(names.get(aid) or "").strip(),
                        bpm=bpm, date=parse_date(decode_devicesql(pg, off + so[11]), year),
                        seconds=float(duration) if 0 < duration < 10000 else 0.0,
                        anlz=decode_devicesql(pg, off + so[14]),
                    ))
                except Exception:
                    continue
            break
    except Exception:
        pass
    return out


# --------------------------------------------------------------------------- ANLZ (lazy BPM)
def parse_anlz(data: bytes) -> tuple[str, float]:
    """(UTF-16BE PPTH path, first PQTZ tempo).  Empty on any parse problem."""
    path, bpm = "", 0.0
    try:
        if len(data) < 28 or data[:4] != b"PMAI":
            return path, bpm
        lh, total = _be32(data, 4), _be32(data, 8)
        if not (12 <= lh <= len(data)) or not (0 < total <= len(data)):
            return path, bpm
        off, hops = lh, 0
        while off + 12 <= len(data) and hops < 128:
            hops += 1
            tag = data[off:off + 4]
            if not all(65 <= c <= 90 or 48 <= c <= 57 for c in tag):
                break
            ch, lt = _be32(data, off + 4), _be32(data, off + 8)
            if lt < 12 or off + lt > len(data) or ch > lt:
                break
            if tag == b"PPTH" and lt >= 16:
                # PPTH header = type(4) + len_header(4) + len_tag(4) + len_path(4)
                n = _be32(data, off + 12)
                avail = lt - 16
                n = min(max(n, 0), avail)
                if n >= 2:
                    path = data[off + 16:off + 16 + n].decode("utf-16-be", "replace").rstrip("\x00")
            elif tag == b"PQTZ" and lt >= 28:
                cnt = min(_be32(data, off + 20), 64)
                for i in range(cnt):
                    p = off + ch + i * 8
                    if p + 8 > off + lt:
                        break
                    t = _be16(data, p + 2) / 100.0
                    if 20 < t < 400:
                        bpm = t
                        break
            off += lt
    except Exception:
        pass
    return path, bpm


class RbIndex:
    """Compact in-memory index of one export.pdb, plus lazy ANLZ tempo lookup."""

    def __init__(self, root: str = "", tracks: Optional[Iterable[Meta]] = None):
        self.root = str(root or "")
        self.tracks: list[Meta] = []
        self.by_path: dict[str, Meta] = {}
        self.by_base: dict[str, list[Meta]] = {}
        self._anlz_cache: OrderedDict[str, float] = OrderedDict()
        for m in tracks or ():
            self.add(m)

    def add(self, m: Meta) -> None:
        try:
            self.tracks.append(m)
            self.by_path[norm_rel(m.path).lower()] = m
            self.by_base.setdefault(base_of(m.path).lower(), []).append(m)
        except Exception:
            pass

    def get(self, path_or_name: str) -> Optional[Meta]:
        """Lookup by relative path under Contents/, absolute mounted path, or basename."""
        try:
            key = norm_rel(path_or_name).lower()
            if not key:
                return None
            m = self.by_path.get(key)
            if m:
                return m
            # absolute path on the mounted stick: use the path after Contents/
            k = key.replace("\\", "/")
            if "/contents/" in "/" + k:
                m = self.by_path.get(k.split("/contents/", 1)[1])
                if m:
                    return m
            hits = self.by_base.get(key.rsplit("/", 1)[-1], [])
            return hits[0] if len(hits) == 1 else None
        except Exception:
            return None

    def bpm_for(self, m: Optional[Meta]) -> float:
        """DB BPM first; otherwise read one small ANLZ file (cached, on demand)."""
        if not m:
            return 0.0
        if m.bpm:
            return m.bpm
        if not m.anlz or not self.root:
            return 0.0
        try:
            p = os.path.join(self.root, m.anlz.lstrip("/"))
            k = os.path.normcase(os.path.abspath(p))
            if k in self._anlz_cache:
                self._anlz_cache.move_to_end(k)
                return self._anlz_cache[k]
            if not os.path.isfile(p) or os.path.getsize(p) > _MAX_TAG_FILE:
                return 0.0
            with open(p, "rb") as f:
                _, bpm = parse_anlz(f.read())
            self._anlz_cache[k] = bpm
            if len(self._anlz_cache) > 64:
                self._anlz_cache.popitem(last=False)
            return bpm
        except Exception:
            return 0.0

    def entries(self, lazy_bpm: bool = True) -> Iterator[Entry]:
        for m in self.tracks:
            try:
                if lazy_bpm and not m.bpm:
                    bpm = self.bpm_for(m)
                    m = Meta(**{**m.__dict__, "bpm": bpm})
                yield entry_from_meta(m)
            except Exception:
                continue


def pdb_path(root: str) -> str:
    """Accept a mount point, the rekordbox dir, or export.pdb itself."""
    try:
        r = str(root or "")
        if not r:
            return ""
        if os.path.isfile(r):
            return r
        a = os.path.join(r, "PIONEER", "rekordbox", "export.pdb")
        if os.path.isfile(a):
            return a
        b = os.path.join(r, "export.pdb")
        return b if os.path.isfile(b) else ""
    except Exception:
        return ""


def scan(root: str) -> RbIndex:
    """Read a Rekordbox export root read-only.  Never raises."""
    idx = RbIndex(root)
    try:
        p = pdb_path(root)
        if not p or os.path.getsize(p) > 16 * 1024 * 1024:
            return idx
        with open(p, "rb") as f:
            data = f.read()
        for m in _parse_tracks(data):
            idx.add(m)
    except Exception:
        pass
    return idx


# --------------------------------------------------------------------------- CDJ-style grouping
_MODES = ("folder", "artist", "bpm", "date", "title")


def _group_of(e: Entry, mode: str, bucket: int) -> tuple[tuple, str]:
    """(sort key, display label) for one entry."""
    try:
        if mode == "artist":
            label = e.artist.strip() or "Unknown artist"
            return ((1, "", label.lower()), label)
        if mode == "bpm":
            bpm = e.bpm
            if not bpm or bpm <= 0:
                return ((1, 0, ""), "No BPM")
            b = max(1, int(bucket or 1))
            lo = int(round(bpm)) if b == 1 else int(bpm) // b * b
            label = f"{lo} BPM" if b == 1 else f"{lo}-{lo + b - 1} BPM"
            return ((0, lo, ""), label)
        if mode == "date":
            y = (e.date or "")[:4]
            if not y.isdigit():
                return ((1, 0, ""), "No date")
            return ((0, int(y), ""), y)
        if mode == "title":
            return ((0, 0, e.title.lower()), "A-Z")
        # folder: native tree position; fall back to the path's directory
        label = e.folder.strip() or os.path.dirname(e.path.replace("\\", "/")) or "."
        return ((0, 0, label.lower()), label)
    except Exception:
        return ((1, 0, ""), "Other")


def _normalise_mode(mode: str) -> str:
    m = str(mode or "folder").lower()
    if m in ("folders", "tree"):
        return "folder"
    if m in ("years", "year"):
        return "date"
    return m if m in _MODES else "folder"


def iter_grouped(entries: Iterable[Entry], mode: str = "folder", bpm_bucket: int = 1,
                 max_tracks: Optional[int] = None) -> Iterator[tuple[str, str, Optional[Entry]]]:
    """Stream ``("group"|"track", label, entry)`` tuples for a CDJ-style view.

    Only references to the caller's Entry objects are kept; no metadata is
    copied.  ``max_tracks`` caps the emitted tracks (groups still close
    cleanly).  Suitable for building the 8 visible rows on the Pi.
    """
    mode = _normalise_mode(mode)
    buckets: dict[str, list[tuple[tuple, Entry]]] = {}
    try:
        for e in entries:
            k, label = _group_of(e, mode, bpm_bucket)
            buckets.setdefault(label, []).append((k, e))
    except Exception:
        return
    emitted = 0
    for label in sorted(buckets, key=lambda lab: buckets[lab][0][0]):
        yield "group", label, None
        for _, e in sorted(buckets[label], key=lambda t: (t[1].title.lower(),
                                                          t[1].artist.lower(),
                                                          t[1].path.lower())):
            if max_tracks is not None and emitted >= max_tracks:
                return
            yield "track", label, e
            emitted += 1


def group_entries(entries: Iterable[Entry], mode: str = "folder", bpm_bucket: int = 1,
                  max_tracks: Optional[int] = None) -> list[tuple[str, list[Entry]]]:
    """Materialised form of :func:`iter_grouped` (small, capped UI lists)."""
    out: list[tuple[str, list[Entry]]] = []
    try:
        for kind, label, e in iter_grouped(entries, mode, bpm_bucket, max_tracks):
            if kind == "group":
                out.append((label, []))
            elif out:
                out[-1][1].append(e)
    except Exception:
        pass
    return out


__all__ = [
    "SOURCE_USB", "SOURCE_LOCAL", "SOURCE_NAS", "Meta", "Entry", "make_entry",
    "entry_from_meta", "norm_rel", "base_of", "decode_devicesql", "parse_date",
    "parse_anlz", "RbIndex", "scan", "pdb_path", "iter_grouped", "group_entries",
]
