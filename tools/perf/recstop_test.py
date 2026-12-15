"""0.8.65: the WAV recorder at a video stop. Four things are proved here, on the PC, without a board:

  A  byte-identical files: the same pushed audio through the old writer (one fsync at the end) and the new one
     (os.sync_file_range every 4 MiB from the writer thread) gives the same WAV, byte for byte, header included,
     and the step covers the file it was given and no more. Also run on the fdatasync fallback path.
  B  the UI thread through a stop: fsync, wait() and Popen each take 1 s (a slow card). The frame loop - pump()
     each frame, then a stop that mirrors VidRec.finish (wav_stop, the capture's wait, the mux Popen) - must keep
     every frame under 30 ms. The old shape (the whole stop on the UI thread) is timed for comparison.
  C  what the step costs / saves: a card model (fsync writes back everything still pending, at CARD_MS_PER_MIB)
     gives the finalize time before and after; and the real cost of the step on this PC's filesystem.
  D  czdj's log queue: a write that takes a second on the caller must not hold the caller at all.

  python tools/perf/recstop_test.py [--runs N]
"""
import argparse
import atexit
import io
import os
import queue
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
CZDJ = os.path.join(ROOT, "src", "app", "czdj.py")
sys.path.insert(0, os.path.join(ROOT, "src", "app"))

import mixrec                                             # noqa: E402  (the writer under test)

CARD_MS_PER_MIB = 40.0             # a slow SD card: a 46 MiB mix takes ~2 s to write back
FSYNC_S = 1.0                      # test B: every blocking call above takes a whole second


def blocks(n, seed=12345, sizes=(4096, 4092, 8188)):
    """n pseudo-random blocks; the odd sizes make a frame straddle two pushes (the carry path)"""
    out, x = [], seed
    for i in range(n):
        k = sizes[i % len(sizes)]
        x = (1103515245 * x + 12345) & 0x7FFFFFFF
        out.append(bytes((x >> (8 * (j % 4))) & 0xFF for j in range(k)))
    return out


def wav_rows(path):
    """(riff size, data size, body length, raw bytes) of a WAV: what the header claims against what is there"""
    with open(path, "rb") as f:
        data = f.read()
    riff = struct.unpack("<I", data[4:8])[0]
    datasize = struct.unpack("<I", data[40:44])[0]
    return riff, datasize, len(data) - 44, data


class FakeProc:
    """what the capture process and the mux hand back; wait() sleeps (see the patch below)"""

    def __init__(self, delay=0.0):
        self.delay, self.returncode = delay, 0
        self.stdout = iter(())

    def poll(self):
        return None

    def wait(self, timeout=None):
        if self.delay:
            time.sleep(self.delay)
        self.returncode = 0
        return 0

    def send_signal(self, sig):
        pass


def patch(os_fsync=0.0, proc_delay=0.0, popen_delay=0.0):
    """swap in the slow-call stand-ins; returns a restore() that puts everything back"""
    saved = {k: getattr(os, k, None) for k in ("fsync", "sync_file_range", "fdatasync")}
    real_popen = subprocess.Popen

    def fsync(fd):
        if os_fsync:
            time.sleep(os_fsync)
        return saved["fsync"](fd) if saved["fsync"] else None

    def popen(*a, **kw):
        if popen_delay:
            time.sleep(popen_delay)
        return FakeProc(proc_delay)

    os.fsync = fsync
    subprocess.Popen = popen

    def restore():
        for k, v in saved.items():
            if v is None:
                if hasattr(os, k):
                    delattr(os, k)
            else:
                setattr(os, k, v)
        subprocess.Popen = real_popen
    return restore


# -- A: byte-identical files -------------------------------------------------------------
def test_identical(runs=8):
    """the same audio through the old writer and the new one: identical bytes, valid header, and the step covers
    the file it was given and nothing else"""
    bad = 0
    data = blocks(1500)
    total = sum(len(b) for b in data) // 4 * 4
    tmp = tempfile.mkdtemp(prefix="zjwav-")
    saved = getattr(os, "sync_file_range", None)
    calls = []

    def sfr(fd, off, n, flags=0):
        calls.append((off, n))
    os.sync_file_range = sfr
    try:
        for i in range(runs):
            got = []
            for step in (0, mixrec.SYNC_STEP, 8192):
                d = os.path.join(tmp, "r%d-%d" % (i, step))
                os.makedirs(d, exist_ok=True)
                calls.clear()
                rec = mixrec.Recorder(rate=48000, out_dir=d, lib=None)
                rec._sync_step = step
                assert rec.start()[0]
                for b in data:
                    rec.push(b)
                ok, msg = rec.stop()
                assert ok, msg
                riff, dsize, real, raw = wav_rows(rec.path)
                assert riff == 36 + total and dsize == total and real == total, (riff, dsize, real, total)
                if step:                          # every byte of the file, once, in order
                    pos = 0
                    for off, n in calls:
                        assert off <= pos and off + n > pos, (off, n, pos)
                        pos = max(pos, off + n)
                    assert pos >= max(0, 44 + total - step), (pos, 44 + total)
                got.append(raw)
            if not (got[0] == got[1] == got[2]):
                bad += 1
    finally:
        if saved is None:
            del os.sync_file_range
        else:
            os.sync_file_range = saved
        shutil.rmtree(tmp, ignore_errors=True)
    return bad, runs, total


def test_fallback_path(runs=4):
    """no sync_file_range on this box (Windows): the fdatasync fallback must still give the same file"""
    saved = getattr(os, "sync_file_range", None)
    if saved is not None:
        delattr(os, "sync_file_range")
    calls = []
    os.fdatasync = lambda fd: calls.append(fd)
    data = blocks(120)
    tmp = tempfile.mkdtemp(prefix="zjwav-")
    bad = 0
    try:
        for i in range(runs):
            raw = []
            for step in (0, 8192):
                d = os.path.join(tmp, "f%d-%d" % (i, step))
                os.makedirs(d, exist_ok=True)
                rec = mixrec.Recorder(rate=48000, out_dir=d, lib=None)
                rec._sync_step = step
                assert rec.start()[0]
                for b in data:
                    rec.push(b)
                assert rec.stop()[0]
                raw.append(wav_rows(rec.path)[3])
            bad += raw[0] != raw[1]
    finally:
        del os.fdatasync
        if saved is not None:
            os.sync_file_range = saved
        shutil.rmtree(tmp, ignore_errors=True)
    return bad, runs, len(calls)


# -- B: the UI thread through a slow stop ------------------------------------------------
def run_frames(mode, stop_at=2):
    """the frame loop with no sleeping in it (this PC's sleep is too coarse to time 16.7 ms frames): the period
    of each frame is then what the UI thread had to wait. At stop_at it stops the way the app does. mode: "new"
    (stop_async + the fin thread, as vid_stop / VidRec.finish do) or "old" (wav_stop, p.wait, Popen on the loop)"""
    tmp = tempfile.mkdtemp(prefix="zjstop-")
    restore = patch(os_fsync=FSYNC_S, proc_delay=FSYNC_S, popen_delay=FSYNC_S)
    errs = []
    rec = mixrec.Recorder(rate=48000, out_dir=tmp, lib=None)
    cap = FakeProc(FSYNC_S)                       # the capture process (ffmpeg / fbenc)
    closing = [False]

    def fin_seq():                                # VidRec.finish: wav_stop(), p.wait(10), Popen(VID_MUX)
        try:
            rec.stop()
            cap.wait(10)
            p = subprocess.Popen([sys.executable, "-c", "pass"], stdin=subprocess.DEVNULL)
            p.wait()
        finally:
            closing[0] = False

    def strike():
        closing[0] = True
        if mode == "new":                         # vid_stop: rec.stop goes to the fin thread
            threading.Thread(target=fin_seq, daemon=True).start()
        else:                                     # the old shape: everything on the frame loop
            rec.stop()
            cap.wait(10)
            p = subprocess.Popen([sys.executable, "-c", "pass"])
            closing[0] = False
            p.wait()

    try:
        assert rec.start()[0]
        for b in blocks(64):                      # 256 KiB of audio waiting in the queue at the stop
            rec.push(b)
        n, over, work, worst = 0, 0, 0.0, 0.0
        t_prev = time.monotonic()
        t_end = t_prev + 0.5                      # at least this long, then until the fin thread is done
        while time.monotonic() < t_end or closing[0]:
            t0 = time.monotonic()
            worst = max(worst, t0 - t_prev)       # the period of the frame that just ended, idle time included
            t_prev = t0
            if not closing[0]:
                rec.pump()                        # main loop: one drain a frame
            if n == stop_at:
                strike()
            gap = time.monotonic() - t0           # what this frame cost the UI thread: the number that counts
            if gap > 0.030:
                over += 1
            work = max(work, gap)
            n += 1
        if rec.active or rec._stopping:
            rec.stop()
    except Exception as exc:                      # noqa: BLE001 - reported, not raised, so both modes run
        errs.append(repr(exc))
    finally:
        restore()
        shutil.rmtree(tmp, ignore_errors=True)
    return n, work, over, worst, errs


def paced(rec, chunk, n):
    """push n chunks without overflowing the writer queue (the drop guard is not what is being timed)"""
    for _ in range(n):
        while rec._queue.qsize() > 64:
            time.sleep(0.001)
        rec.push(chunk)


# -- C: the card model, and what the step costs ------------------------------------------
def finalize_time(step, mib=48, runs=5):
    """the fsync at stop, on a card model: bytes still pending cost CARD_MS_PER_MIB a MiB. step=0 is the old
    writer (one fsync, everything pending); otherwise the step leaves at most one step for it"""
    tmp = tempfile.mkdtemp(prefix="zjfin-")
    saved = {k: getattr(os, k, None) for k in ("fsync", "sync_file_range", "fdatasync")}
    state = {"synced": 0, "rec": None, "left": 0}
    out = []
    try:
        def sfr(fd, off, n, flags=0):
            state["synced"] = max(state["synced"], off + n)      # writeback queued, nobody waits

        def fsync(fd):
            left = max(0, 44 + state["rec"]._written - state["synced"])
            state["synced"] += left
            state["left"] = left
            time.sleep(left * CARD_MS_PER_MIB / 1048576.0 / 1000.0)

        def put(k, v):
            if v is None:
                if hasattr(os, k):
                    delattr(os, k)
            else:
                setattr(os, k, v)

        for i in range(runs):
            d = os.path.join(tmp, "s%d-%d" % (step, i))
            os.makedirs(d, exist_ok=True)
            os.fsync, os.sync_file_range = fsync, sfr
            rec = mixrec.Recorder(rate=48000, out_dir=d, lib=None)
            state["synced"], state["rec"] = 0, rec
            rec._sync_step = step
            assert rec.start()[0]
            paced(rec, b"\0" * 65536, mib * 16)
            rec.stop()
            out.append(state["left"] * CARD_MS_PER_MIB / 1048576.0)     # how long that fsync took
            for k, v in saved.items():
                put(k, v)
    finally:
        for k, v in saved.items():
            put(k, v)
        shutil.rmtree(tmp, ignore_errors=True)
    return statistics.median(out), state["left"]


def step_cost(mib=48, runs=5):
    """the real cost of the step on this PC: 48 MiB written and stopped, step off vs on (fsync left alone)"""
    tmp = tempfile.mkdtemp(prefix="zjcost-")
    out = {}
    try:
        for step in (0, mixrec.SYNC_STEP):
            times = []
            for i in range(runs):
                d = os.path.join(tmp, "c%d-%d" % (step, i))
                os.makedirs(d, exist_ok=True)
                rec = mixrec.Recorder(rate=48000, out_dir=d, lib=None)
                rec._sync_step = step
                assert rec.start()[0]
                t0 = time.monotonic()
                paced(rec, b"\0" * 65536, mib * 16)
                rec.stop()
                times.append((time.monotonic() - t0) * 1000.0)
            out[step] = statistics.median(times)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out


def test_log_async(cost_s=1.0):
    """czdj's log_async/log_drain, taken from czdj.py as it is (that module cannot be imported here: it wants the
    native libraries). A write that takes a second on the caller must not hold the caller at all"""
    src = io.open(CZDJ, newline="", encoding="utf-8").read()
    i, j = src.index("_LOGQ = queue.Queue()"), src.index("class DropLog:")
    ns = {"queue": queue, "threading": threading, "time": time, "atexit": atexit}
    exec(compile(src[i:j], CZDJ, "exec"), ns)      # noqa: S102 - the point: test the code that ships
    log_async, log_drain = ns["log_async"], ns["log_drain"]
    tmp = tempfile.mkdtemp(prefix="zjlog-")
    path = os.path.join(tmp, "crash.log")

    def slow_write(text):
        time.sleep(cost_s)
        with open(path, "a") as f:
            f.write(text)
    try:
        t0 = time.monotonic()
        for k in range(5):
            log_async(slow_write, "line %d\n" % k)
        submit = (time.monotonic() - t0) * 1000.0
        log_drain(10.0)
        with open(path) as f:
            lines = f.read().splitlines()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return submit, lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=8)
    a = ap.parse_args()
    fails = 0

    bad, runs, total = test_identical(a.runs)
    print("A  identical WAVs (old vs 4 MiB step vs 8 KiB step): %d/%d runs differ, %d bytes each"
          % (bad, runs, total))
    fails += bad != 0
    bad, runs, calls = test_fallback_path(4)
    print("A' fdatasync fallback (no sync_file_range): %d/%d runs differ, %d fdatasync calls"
          % (bad, runs, calls))
    fails += bad != 0

    for mode in ("old", "new"):
        n, work, over, worst, errs = run_frames(mode)
        print("B  %-3s frame loop, stop with 1 s fsync/wait/Popen: frames %d  worst frame work %.1f ms  "
              "(worst period %.0f ms)  over 30 ms: %d %s"
              % (mode, n, work * 1000.0, worst * 1000.0, over, ("err " + errs[0]) if errs else ""))
        if mode == "new":
            fails += bool(errs) or over != 0

    before, left_b = finalize_time(0)
    after, left_a = finalize_time(mixrec.SYNC_STEP)
    print("C  card model (40 ms a MiB), the fsync at stop of a 48 MiB mix: before %.0f ms (%d MiB left)  "
          "after %.0f ms (%d MiB left)  median of 5" % (before, left_b // 1048576, after, left_a // 1048576))
    fails += after > before * 0.2

    cost = step_cost()
    print("C' real 48 MiB record+stop on this PC: step off %.0f ms  step on %.0f ms (median of 5)"
          % (cost[0], cost[mixrec.SYNC_STEP]))

    submit, lines = test_log_async()
    print("D  czdj's log queue (the write sleeps 1 s): 5 lines queued in %.3f ms on the caller, %d written, "
          "in order: %s" % (submit, len(lines), lines == ["line %d" % i for i in range(5)]))
    fails += submit > 5.0 or lines != ["line %d" % i for i in range(5)]

    print("RESULT", "PASS" if fails == 0 else "FAIL (%d)" % fails)
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
