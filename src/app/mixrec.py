"""Record ZeroJ's master output to a local WAV (stdlib only).

Device path: the C engine's audio thread taps every mixed block into a preallocated lock-free
ring; Recorder.pump() drains that ring with djeng_rec_take() and feeds a writer thread.
PC-test path (no djeng_start): the Python engine calls Recorder.push(bytes) with each block.

Neither push() nor pump() writes to disk; full chunks (default 64 KiB) go to a queue that a
separate writer thread drains. There is no allocation or file I/O in the block-sized path
beyond one reusable memoryview, and flush/fsync happens only when the file is closed.

0.8.65: the writer thread hands the file to the card every SYNC_STEP bytes as it goes
(os.sync_file_range, which queues writeback and never waits; os.fdatasync where that does not
exist), so the fsync at stop has little left to write and the card is not busy for seconds
right when the mux starts. The bytes written are unchanged.
"""

import ctypes as C
import os
import queue
import struct
import threading
import time

__all__ = ["Recorder", "free_bytes", "usb_mounted"]

_STOP = object()          # queue sentinel: everything before it has already been written
_KEEP = object()          # "no chunk this wakeup" for the writer's timeout
MIB = 1024 * 1024
SYNC_STEP = 4 * MIB       # 0.8.65: writeback step (about 22 s of 48 kHz stereo audio)
_PAGE = 4096


def _wav_header(data_bytes, rate):
    """44-byte RIFF/WAVE header for PCM s16 stereo at `rate`."""
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + int(data_bytes), b"WAVE",
                       b"fmt ", 16, 1, 2, int(rate), int(rate) * 4, 4, 16, b"data", int(data_bytes))


def free_bytes(path):
    """Free bytes on the filesystem holding `path`, or None when it cannot be determined."""
    try:
        st = os.statvfs(path)                          # POSIX
        return int(st.f_bavail) * int(st.f_frsize)
    except (AttributeError, OSError, ValueError, TypeError):
        pass
    if os.name == "nt":                                # Windows has no statvfs
        try:
            free = C.c_ulonglong(0)
            root = os.path.splitdrive(os.path.abspath(path))[0] + os.sep
            ok = C.windll.kernel32.GetDiskFreeSpaceExW(C.c_wchar_p(root), None, None,
                                                       C.byref(free))
            return int(free.value) if ok else None
        except Exception:
            return None
    return None


def _removable_block(dev):
    """True when a Linux /dev/sd* device is marked removable (USB card) or USB-connected."""
    name = os.path.basename(dev)
    if not name.startswith("sd") and not name.startswith("ub"):
        return False
    try:
        with open("/sys/block/" + name + "/removable", "r") as f:
            if f.read().strip() == "1":
                return True
    except OSError:
        pass
    try:
        link = os.path.realpath("/sys/block/" + name + "/device")
        return "usb" in link.lower()
    except OSError:
        return False


def usb_mounted(path):
    """Conservative check that `path` is not on a mounted USB/removable/read-only filesystem."""
    p = os.path.realpath(os.path.abspath(os.path.expanduser(path)))
    low = p.replace("\\", "/").lower()
    if low.startswith(("/media/", "/mnt/", "/run/media/", "/volumes/")):
        return True
    if os.name == "nt":
        try:
            root = os.path.splitdrive(p)[0] + os.sep
            t = C.windll.kernel32.GetDriveTypeW(C.c_wchar_p(root))
            if t in (1, 2, 5):                         # no root, removable, CD-ROM
                return True
        except Exception:
            pass
        return False
    mounts = ""
    for fn in ("/proc/mounts", "/etc/mtab"):
        try:
            with open(fn, "r", encoding="utf-8", errors="replace") as f:
                mounts = f.read()
            break
        except OSError:
            continue
    best = None
    for line in mounts.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        mp = parts[1].replace("\\040", " ")
        if p == mp or p.startswith(mp.rstrip("/") + "/"):
            if best is None or len(mp) > len(best[1]):
                best = (parts[0], mp, parts[3])
    if best is None:
        return False
    dev, _mp, opts = best
    return "ro" in opts.split(",") or _removable_block(dev) or "/usb" in dev.lower()


def _default_lib():
    """Find a patched djeng shared library next to this module (or via CZDJ_LIB), if present."""
    env = os.environ.get("CZDJ_LIB")
    here = os.path.dirname(os.path.abspath(__file__))
    names = ("libdjeng.so", "djeng.so", "djeng.dll",
             os.path.join("bin", "libdjeng.so"), os.path.join("bin", "djeng.dll"))
    for p in ([env] if env else []) + [os.path.join(here, n) for n in names]:
        if p and os.path.isfile(p):
            try:
                return C.CDLL(p)
            except OSError:
                continue
    return None


class Recorder:
    """Writer-side recorder. Construct with `lib=czdj.LIB` on the device to enable pump()."""

    def __init__(self, rate=48000, out_dir=os.path.expanduser("~/djmix"),
                 free_margin_mib=100, lib=None, chunk_frames=8192, take_frames=8192,
                 max_chunks=256, space_check_s=2.0):
        self.rate = int(rate)
        self.out_dir = os.path.abspath(os.path.expanduser(out_dir))
        self.free_margin_mib = float(free_margin_mib)
        self._margin = int(self.free_margin_mib * MIB)
        self._chunk_bytes = max(1, int(chunk_frames)) * 4
        self._take_frames = max(1, int(take_frames))
        self._max_chunks = max(1, int(max_chunks))
        self._space_check_s = max(0.05, float(space_check_s))
        self._sync_step = SYNC_STEP                  # 0.8.65: writeback step; 0 disables it
        self._synced = 0                             # file bytes handed to the card so far
        self._lock = threading.Lock()
        self._queue = queue.Queue()
        self._stage = bytearray(self._chunk_bytes)    # reused forever, no per-block allocation
        self._stage_n = 0
        self._carry = bytearray(4)                    # incomplete frame across two pushes
        self._carry_n = 0
        self._py_dropped = 0                          # chunks dropped when the queue backed up
        self._written = 0                             # audio data bytes handed to the file
        self._fed = 0                                 # 0.8.89 store: bytes fed so far, for fill_gap()
        self._active = False
        self._t0 = 0.0
        self._elapsed = 0.0
        self._path = None
        self._file = None
        self._writer = None
        self._last_message = ""
        self._auto_stopped = False                    # writer hit the disk-space guard
        self._stopping = False                        # 0.8.42: stop_async's finish is still running
        self._stopper = None
        self._cbuf = (C.c_int16 * (self._take_frames * 2))()   # reused by every pump()
        self._cbuf_mv = memoryview(self._cbuf).cast("B")
        self._statbuf = (C.c_int64 * 4)()
        self.attach_lib(_default_lib() if lib is None else lib)

    # -- C library (optional) -------------------------------------------------------------
    def attach_lib(self, lib):
        """Attach a ctypes CDLL exporting djeng_rec_{begin,end,take,stats}; None disables pump."""
        self._lib = lib
        self._take = getattr(lib, "djeng_rec_take", None) if lib is not None else None
        self._begin = getattr(lib, "djeng_rec_begin", None) if lib is not None else None
        self._end = getattr(lib, "djeng_rec_end", None) if lib is not None else None
        self._stats = getattr(lib, "djeng_rec_stats", None) if lib is not None else None
        try:
            if self._take is not None:
                self._take.argtypes = [C.POINTER(C.c_int16), C.c_int]
                self._take.restype = C.c_int
            if self._begin is not None:
                self._begin.argtypes = []
                self._begin.restype = C.c_int
            if self._end is not None:
                self._end.argtypes = []
                self._end.restype = None
            if self._stats is not None:
                self._stats.argtypes = [C.POINTER(C.c_int64)]
                self._stats.restype = None
        except Exception:
            pass                                       # plain Python fakes in tests are fine
        return self

    @property
    def lib(self):
        return self._lib

    @lib.setter
    def lib(self, value):
        self.attach_lib(value)

    # -- public API -----------------------------------------------------------------------
    @property
    def active(self):
        return self._active

    @property
    def path(self):
        return self._path

    @property
    def stopped_itself(self):
        """the writer gave up (write error, card full): stop() still has to be called"""
        return self._auto_stopped and self._writer is not None and not self._active and not self._stopping

    def start(self):
        """Create ~/djmix lazily, open a fresh WAV and start the writer thread."""
        with self._lock:
            if self._active:
                return (False, "already recording")
            if self._stopping:
                return (False, "still saving the last recording")
            if self._writer is not None and self._writer.is_alive():
                return (False, "writer still active")
            if usb_mounted(self.out_dir):
                return (False, "refusing mounted/USB path: " + self.out_dir)
            if not self._space_ok():
                return (False, "low disk space (need %d MiB free)" % self.free_margin_mib)
            try:
                os.makedirs(self.out_dir, exist_ok=True)
                path = self._pick_path()
                f = open(path, "wb", buffering=1 << 16)
                f.write(_wav_header(0, self.rate))     # a valid file even if we crash mid-mix
            except OSError as e:
                return (False, "cannot create WAV: %s" % e)
            self._file = f
            self._path = path
            self._queue = queue.Queue()       # nothing left over from a writer that stopped itself
            self._written = 0
            self._fed = 0
            self._synced = 0
            self._py_dropped = 0
            self._stage_n = self._carry_n = 0
            self._elapsed = 0.0
            self._t0 = time.perf_counter()
            self._last_message = ""
            self._auto_stopped = False
            self._active = True
            if self._begin is not None:                # device path: start the C tap
                try:
                    self._begin()
                except Exception:
                    pass
            self._writer = threading.Thread(target=self._writer_loop, daemon=True,
                                            name="mixrec-writer")
            self._writer.start()
            return (True, "recording " + os.path.basename(path))

    def stop(self):
        """Stop the C tap, drain its ring, finalize the RIFF sizes and fsync; idempotent."""
        t = self._stopper
        if self._stopping and t is not None and t is not threading.current_thread():
            t.join(timeout=10)                        # 0.8.42: quitting: let stop_async's finish end
            return (True, "saved " + os.path.basename(self._path or ""))
        w = self._stop_begin()
        if w is False:
            return (False, "not recording")
        return self._stop_finish(w)

    def stop_async(self, done):
        """0.8.42: as stop(), but the writer's finalize and fsync (100-300 ms on the card) run in a
        thread; done(ok, msg) is called there. Returns False when not recording."""
        w = self._stop_begin()
        if w is False:
            return False

        def fin():
            try:
                r = self._stop_finish(w)
            finally:
                self._stopping = False
            try:
                done(*r)
            except Exception:
                pass
        self._stopper = threading.Thread(target=fin, daemon=True, name="mixrec-stop")
        self._stopper.start()
        return True

    def _stop_begin(self):
        with self._lock:
            if self._stopping or (not self._active and not self._auto_stopped):
                return False
            self._active = False
            self._stopping = True
            w = self._writer
        if self._end is not None:                     # no more pushes from the audio thread
            try:
                self._end()
            except Exception:
                pass
        for _ in range(4096):                         # bounded tail drain (usually 1-2 calls)
            n = self._take_raw()
            if not n:
                break
            self._feed(self._cbuf_mv[:n * 4], force=True)
        self._close_stage()
        try:
            self._queue.put_nowait(_STOP)
        except Exception:
            pass
        return w

    def _stop_finish(self, w):
        if w is not None:
            try:
                w.join(timeout=10)
            except Exception:
                pass
        if self._t0:
            self._elapsed = time.perf_counter() - self._t0
        with self._lock:
            self._writer = None
            self._file = None
            self._auto_stopped = False
            self._stopping = False
        msg = self._last_message or "saved " + os.path.basename(self._path or "")
        return (not msg.startswith(("write failed", "finalize failed")), msg)

    def toggle(self):
        """Start when idle, stop when recording; always returns a (bool, str) tuple."""
        return self.stop() if self._active else self.start()

    def push(self, data):
        """Feed one PC-test engine block (bytes or memoryview). Never raises."""
        try:
            if not self._active:
                return
            mv = memoryview(data)
            if mv.ndim != 1 or mv.itemsize != 1 or not mv.c_contiguous:
                mv = mv.cast("B")
            if mv.ndim != 1:
                mv = mv.reshape(-1)
            self._feed(mv)
        except BaseException:
            return

    def pump(self):
        """Drain the C ring via djeng_rec_take() (device path). Never raises."""
        try:
            if not self._active:
                return
            n = self._take_raw()
            if n:
                self._feed(self._cbuf_mv[:n * 4], force=True)
        except BaseException:
            return

    def fill_gap(self, slack_s=0.5, min_s=0.0, max_s=4.0):
        """0.8.89 store: after the audio output came back (PipeWire restarted), write the silence the
        outage left, so the WAV keeps wall time and a screen video stays in step. Returns seconds added"""
        try:
            if not self._active or not self._t0:
                return 0.0
            want = int((time.perf_counter() - self._t0 - slack_s) * self.rate)
            gap = want - self._fed // 4
            if gap <= int(min_s * self.rate):
                return 0.0
            gap = min(gap, int(max_s * self.rate))    # 0.8.91: a long outage is caught up a few s per call
            z = memoryview(bytes(self._chunk_bytes))
            left = gap * 4
            while left > 0:
                k = min(left, self._chunk_bytes)
                self._feed(z[:k], force=True)
                left -= k
            return gap / self.rate
        except BaseException:
            return 0.0

    def status(self):
        """(recording, elapsed_seconds, MiB_written, dropped_frames)."""
        rec = bool(self._active)
        elapsed = (time.perf_counter() - self._t0) if (rec and self._t0) else self._elapsed
        dropped = self._py_dropped
        if self._stats is not None:
            try:
                self._stats(self._statbuf)
                dropped = max(dropped, int(self._statbuf[1]))
            except Exception:
                pass
        return (rec, float(elapsed), self._written / float(MIB), int(dropped))

    # -- internals ------------------------------------------------------------------------
    def _space_ok(self):
        if self._margin <= 0:
            return True
        try:
            free = free_bytes(self._path or self.out_dir)
        except Exception:
            return True
        return free is None or free >= self._margin

    def _pick_path(self):
        base = time.strftime("mix_%Y%m%d_%H%M%S")
        p = os.path.join(self.out_dir, base + ".wav")
        i = 1
        while os.path.exists(p):
            p = os.path.join(self.out_dir, "%s_%d.wav" % (base, i))
            i += 1
        return p

    def _take_raw(self):
        if self._take is None:
            return 0
        try:
            n = int(self._take(self._cbuf, self._take_frames))
            return n if 0 < n <= self._take_frames else 0
        except Exception:
            return 0

    def _enqueue(self, data):
        try:
            if self._queue.qsize() >= self._max_chunks:
                self._py_dropped += len(data) // 4
                return
            self._queue.put_nowait(data)
        except Exception:
            self._py_dropped += len(data) // 4

    def _flush_stage(self):
        if self._stage_n:
            self._enqueue(bytes(self._stage[:self._stage_n]))
            self._stage_n = 0

    def _close_stage(self):
        usable = self._stage_n & ~3                   # never write a partial frame
        if usable:
            self._enqueue(bytes(self._stage[:usable]))
        self._stage_n = self._carry_n = 0

    def _feed(self, mv, force=False):
        """Copy bytes into the reusable stage; queue a chunk only when it fills."""
        if not (force or self._active):
            return
        n = mv.nbytes
        self._fed += n
        off = 0
        if self._carry_n:                             # finish a frame split across two blocks
            k = min(4 - self._carry_n, n)
            self._carry[self._carry_n:self._carry_n + k] = mv[:k]
            self._carry_n += k
            off = k
            if self._carry_n == 4:
                self._stage[self._stage_n:self._stage_n + 4] = self._carry
                self._stage_n += 4
                self._carry_n = 0
                if self._stage_n == self._chunk_bytes:
                    self._flush_stage()
        whole = ((n - off) // 4) * 4
        pos = 0
        while pos < whole:
            k = min(self._chunk_bytes - self._stage_n, whole - pos)
            self._stage[self._stage_n:self._stage_n + k] = mv[off + pos:off + pos + k]
            self._stage_n += k
            pos += k
            if self._stage_n == self._chunk_bytes:
                self._flush_stage()
        off += whole
        if off < n:
            rem = n - off
            self._carry[:rem] = mv[off:]
            self._carry_n = rem

    def _write_chunk(self, f, data):
        try:
            f.write(data)
            self._written += len(data)
            return True
        except OSError as e:
            self._last_message = "write failed: %s" % e
            self._auto_stopped = True
            self._active = False
            return False

    def _ease_writeback(self, f):
        """0.8.65: every SYNC_STEP bytes, ask the kernel to write out what is in the file already (writer thread).
        sync_file_range only queues the writeback; where it is missing, fdatasync waits, but on this thread, never
        on the UI. Only our own file, and never a byte more or less than what was written"""
        end = 44 + self._written                     # 44: the RIFF header, rewritten when the file is closed
        if self._sync_step <= 0 or end - self._synced < self._sync_step:
            return
        sfr, fds = getattr(os, "sync_file_range", None), getattr(os, "fdatasync", None)
        if sfr is None and fds is None:              # Windows: no partial flush that does not block
            self._synced = end
            return
        start = self._synced & ~(_PAGE - 1)          # page-aligned, as the call wants
        try:
            f.flush()                                # the kernel must hold the bytes before it writes them
            if sfr is not None:
                sfr(f.fileno(), start, end - start, getattr(os, "SYNC_FILE_RANGE_WRITE", 2))
            else:
                fds(f.fileno())
        except (OSError, ValueError, AttributeError):
            pass                                     # a filesystem that will not: the final fsync still writes all
        self._synced = end

    def _writer_loop(self):
        f = self._file
        nxt = time.perf_counter() + self._space_check_s
        try:
            while True:
                try:
                    item = self._queue.get(timeout=0.2)
                except queue.Empty:
                    item = _KEEP
                if item is _STOP:
                    break
                if item is not _KEEP and not self._write_chunk(f, item):
                    break
                if item is not _KEEP:
                    self._ease_writeback(f)          # 0.8.65: spread the card's work over the recording
                now = time.perf_counter()
                if now >= nxt:
                    nxt = now + self._space_check_s
                    if not self._space_ok():
                        self._last_message = "stopped: low disk space"
                        self._auto_stopped = True
                        self._active = False
                        break
        finally:
            try:
                f.seek(0)
                f.write(_wav_header(self._written, self.rate))
                f.flush()
                os.fsync(f.fileno())
            except Exception as e:
                self._last_message = "finalize failed: %s" % e
            try:
                f.close()
            except Exception:
                pass


# 0.8.94: Normalise: raise a saved mix so its loudest sample sits at NORM_DB. ffmpeg measures (volumedetect)
# and applies one gain to every file of the mix (WAV, MP3, MP4: the video stream is copied, the audio
# re-encoded at 320k as recorded). Each file is written beside the original under a hidden name, then
# swapped in with its old mtime, so the Recordings order stays. Low priority (nice 19, idle I/O, 1 thread).
NORM_DB = -1.0
NORM_MIN = 0.1                      # dB: less than this is already normalised
NORM_FLOOR = -60.0                  # 0.8.98: quieter than this is silence (hiss), never raised


def _low():
    import shutil
    if os.name != "posix":
        return []
    return ["nice", "-n", "19"] + (["ionice", "-c", "3"] if shutil.which("ionice") else [])


def _ffl(ff):
    """ffmpeg as a command list: a name, a path or (tests) a list"""
    return list(ff) if isinstance(ff, (list, tuple)) else [ff]


_NORM = dict(proc=None, tmp=None, stop=False)     # 0.8.94: the running normalise, so quit can end it
_NORM_LOCK = threading.Lock()                     # 0.8.97: a stop never misses an ffmpeg that is just starting


def _norm_run(cmd, timeout, out=None):
    """run one ffmpeg that norm_stop() can kill: (returncode, stderr text); returncode None if stopped"""
    import subprocess
    with _NORM_LOCK:
        if _NORM["stop"]:
            return None, ""
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.PIPE if out else subprocess.DEVNULL, text=True, errors="replace")
        _NORM["proc"] = p
    try:
        err = p.communicate(timeout=timeout)[1] or ""
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        return None, ""
    finally:
        _NORM["proc"] = None
    return (None if _NORM["stop"] else p.returncode), err


def norm_stop(wait=True):
    """0.8.94: quit: end a running normalise; its hidden temp file goes, the mix stays as it was.
    0.8.99: wait=False for the UI thread (a recording start): no wait for ffmpeg to go"""
    with _NORM_LOCK:
        _NORM["stop"] = True
        p = _NORM["proc"]
    if p is not None:
        try:
            p.kill()
            if wait:
                p.wait(2)
        except Exception:
            pass
    if not wait:
        return                         # norm_file removes its own temp file once ffmpeg is gone
    t = _NORM["tmp"]
    if t:
        try:
            os.remove(t)
        except OSError:
            pass


def norm_sweep(d):
    """0.8.94: start: remove temp files a normalise cut short (power off) left in the recordings folder"""
    try:
        for n in os.listdir(d):
            if n.startswith(".") and n.endswith(".norm"):
                try:
                    os.remove(os.path.join(d, n))
                except OSError:
                    pass
    except OSError:
        pass


def norm_probe(ff, path, timeout=900):
    """0.8.97: (loudest sample in dBFS, float("-inf") for silence, None if unreadable; the audio codec, None
    when the file has no sound)"""
    import re
    try:
        rc, err = _norm_run(_low() + _ffl(ff) + ["-nostdin", "-hide_banner", "-nostats", "-threads", "1", "-i", path,
                                                 "-vn", "-af", "volumedetect", "-f", "null", "-"], timeout, out=True)
    except OSError:
        return None, None
    c = re.search(r"Stream #\S+.*?: Audio: (\w+)", err)
    codec = c.group(1) if c else None
    m = re.findall(r"max_volume:\s*(-?[0-9.]+|-inf) dB", err)
    if rc != 0 or not m:
        return None, codec
    return float(m[-1]), codec


def norm_peak(ff, path, timeout=900):
    """the loudest sample of path's audio in dBFS, float("-inf") for silence, None if it cannot be read"""
    return norm_probe(ff, path, timeout)[0]


def norm_args(path, tmp, gain_db, codec=None):
    """the ffmpeg arguments that write path's audio, gain_db louder, to tmp"""
    ext = os.path.splitext(path)[1].lower()
    vol = ["-af", "volume=%.2fdB" % gain_db]
    if ext == ".wav":                  # bitexact: a plain 44-byte header, as the recorder writes
        return ["-i", path, "-map_metadata", "-1"] + vol + ["-c:a", "pcm_s16le", "-fflags", "+bitexact",
                                                            "-flags:a", "+bitexact", "-f", "wav", tmp]
    if ext == ".mp3":
        return ["-i", path, "-map_metadata", "0"] + vol + ["-c:a", "libmp3lame", "-b:a", "320k", "-f", "mp3", tmp]
    if ext == ".mp4":
        ac = ["-c:a", "aac", "-b:a", "256k"] if codec == "aac" else ["-c:a", "libmp3lame", "-b:a", "320k"]
        return ["-i", path, "-map", "0", "-c", "copy"] + vol + ac + ["-f", "mp4", tmp]   # 0.8.97: AAC stays AAC
    return None


def norm_file(ff, path, gain_db, timeout=3600, codec=None):
    """make one file gain_db louder in place (mtime +1 s: its analysis cache key changes); True when done"""
    d, n = os.path.split(path)
    tmp = os.path.join(d, "." + n + ".norm")
    args = norm_args(path, tmp, gain_db, codec)
    if args is None:
        return False
    _NORM["tmp"] = tmp
    try:
        st = os.stat(path)
        rc, _ = _norm_run(_low() + _ffl(ff) + ["-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                                               "-threads", "1"] + args, timeout)
        if rc != 0 or os.path.getsize(tmp) <= 0:
            raise OSError("ffmpeg failed")
        os.replace(tmp, path)
        os.utime(path, (st.st_atime, st.st_mtime + 1))  # 0.8.99: a new cache key, even after a quit or power cut
        return True
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False
    finally:
        _NORM["tmp"] = None


def normalise(ff, paths, target=NORM_DB, changed=None, done_file=None):
    """paths: the files of one mix. (gain in dB or None, message for a pop up); changed (a list) gets each
    file rewritten, a failed run's too. Each file is measured on its
    own, so a second run (or one after a failure part way) changes nothing that is already done"""
    paths = [p for p in paths if p and os.path.splitext(p)[1].lower() in (".wav", ".mp3", ".mp4")]
    if not paths:
        return None, "No audio to normalise"
    paths.sort(key=lambda p: not p.lower().endswith(".wav"))     # the WAV's gain is the one reported
    shown = None
    for p in paths:
        if _NORM["stop"]:
            return None, "Normalise stopped"
        pk, codec = norm_probe(ff, p)
        if pk is None and codec is None and p.lower().endswith(".mp4"):
            continue                                              # 0.8.97: a video with no sound
        if _NORM["stop"]:
            return None, "Normalise stopped"
        if pk is None:
            return None, "Normalise failed: cannot read"
        if pk < NORM_FLOOR:                                       # -inf too
            return None, "Mix is silent"
        gain = target - pk
        if shown is None:
            shown = gain
        if gain >= NORM_MIN:
            if done_file is not None:
                done_file(p)                                      # 0.8.99: old caches go before the rewrite
            if not norm_file(ff, p, gain, codec=codec):
                if _NORM["stop"]:
                    return None, "Normalise stopped"
                return None, "Normalise failed: " + os.path.splitext(p)[1][1:].upper()
            if changed is not None:
                changed.append(p)
            if done_file is not None:
                done_file(p)
    if shown is None:
        return None, "No audio to normalise"
    if shown < NORM_MIN:
        return 0.0, ("Normalised" if changed else "Already normalised")
    return shown, "Normalised +%.1f dB" % shown
