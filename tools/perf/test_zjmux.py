"""zjmux, the native MP4 muxer for recordings: build it for the board and the PC, mux the
reference H.264/WAV/MP4 set in stage/muxtest, and check the result against ffmpeg's.

  python tools/perf/test_zjmux.py

The board build must be warning-free at -Wall.  On a Windows host the PC build only takes the
.mp3 audio path (the WAV encoder needs libmp3lame loaded with dlopen), so that is what is run.
Every check prints PASS or FAIL; the exit status is non-zero if any failed.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SRC = os.path.join(ROOT, "src", "native", "zjmux.c")
MUX = os.path.join(ROOT, "stage", "muxtest")
V = os.path.join(MUX, "v.h264")
WAV = os.path.join(MUX, "a.wav")
REF = os.path.join(MUX, "o.mp4")
BOARD = os.path.join(ROOT, "stage", "zjmux")
PC = os.path.join(ROOT, "stage", "zjmux.exe" if os.name == "nt" else "zjmux_pc")

bad = 0


def check(name, ok, detail=""):
    global bad
    print(("PASS " if ok else "FAIL ") + name + ("" if ok or not detail else "  " + detail))
    if not ok:
        bad += 1


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def need(*tools):
    missing = [t for t in tools if not shutil.which(t)]
    for t in missing:
        check("tool " + t, False, "not found")
    return not missing


def mux(exe, args):
    return run([exe] + [str(a) for a in args])


def probe(path):
    p = run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path])
    if p.returncode != 0:
        return None
    return json.loads(p.stdout)


def md5s(path, stream):
    args = ["ffmpeg", "-v", "error", "-i", path, "-map", "0:" + stream, "-c", "copy"]
    if stream == "v":
        args += ["-bsf:v", "filter_units=remove_types=7|8"]
    args += ["-f", "framemd5", "-"]
    p = run(args)
    if p.returncode != 0:
        return None
    out = []
    for line in p.stdout.splitlines():
        if not line or line.startswith("#"):
            continue
        out.append([x.strip() for x in line.split(",")][5])
    return out


def pictures(path):
    """the same rule as count_pics() in czdj.py: one picture per first slice"""
    d = open(path, "rb").read()
    out = []
    i, end = 0, len(d) - 4
    while True:
        i = d.find(b"\x00\x00\x01", i)
        if i < 0 or i >= end:
            return out
        if d[i + 3] & 31 in (1, 5) and d[i + 4] & 128:
            out.append((d[i + 3] & 31) == 5)
        i += 3


def ticks(t, scale=90000):
    return int(t * scale + (0.5 if t >= 0 else -0.5))


def samples(t):
    return int(t * 48000 + 0.5)


def video_range(pics, fps, vskip, total):
    vs, tt = ticks(vskip), ticks(total)
    first = count = 0
    for i, idr in enumerate(pics):
        st = ticks(i / fps)
        if st < vs:
            continue
        if count == 0:
            if not idr:
                continue
            first = i
        if st - vs >= tt:
            break
        count += 1
    return first, count


def close(a, b, tol=1e-3):
    return a is not None and abs(a - b) <= tol


def check_mp4(name, path, vframes, aframes, vdur, adur, vstart=0.0):
    info = probe(path)
    check(name + ": probes", info is not None)
    if info is None:
        return
    streams = info.get("streams", [])
    check(name + ": 2 streams", len(streams) == 2, "got %d" % len(streams))
    if len(streams) != 2:
        return
    check(name + ": h264 + mp3", [s.get("codec_name") for s in streams] == ["h264", "mp3"],
          str([s.get("codec_name") for s in streams]))
    check(name + ": video frames %d" % vframes, int(streams[0].get("nb_frames", -1)) == vframes,
          str(streams[0].get("nb_frames")))
    check(name + ": audio frames %d" % aframes, int(streams[1].get("nb_frames", -1)) == aframes,
          str(streams[1].get("nb_frames")))
    check(name + ": video duration", close(float(streams[0].get("duration", -1)), vdur, 1.0 / 10),
          streams[0].get("duration"))
    check(name + ": video start", close(float(streams[0].get("start_time", -1)), vstart, 1.0 / 10),
          streams[0].get("start_time"))
    check(name + ": audio duration", close(float(streams[1].get("duration", -1)), adur, 1152.0 / 48000),
          streams[1].get("duration"))
    p = run(["ffmpeg", "-v", "error", "-i", path, "-f", "null", "-"])
    check(name + ": decodes cleanly", p.returncode == 0 and not p.stderr.strip(), p.stderr.strip()[:200])


def main():
    if not need("zig", "ffmpeg", "ffprobe"):
        return 1
    for f in (V, WAV, REF):
        if not os.path.exists(f):
            check("input " + f, False, "missing")
            return 1

    # 1. the board binary, warning-free at -Wall
    p = run(["zig", "cc", "-target", "aarch64-linux-gnu.2.36", "-mcpu=cortex_a53-crypto-aes-sha2", "-O2", "-s",
             "-std=gnu99", "-Wall", "-o", BOARD, SRC, "-ldl"])
    check("board build (aarch64)", p.returncode == 0 and "warning:" not in p.stderr,
          p.stderr.strip()[:400])
    if p.returncode == 0:
        check("board binary", os.path.getsize(BOARD) < 200000,
              "%d bytes" % os.path.getsize(BOARD))

    # 2. the PC binary
    p = run(["zig", "cc", "-O2", "-Wall", "-o", PC, SRC])
    check("PC build", p.returncode == 0 and "warning:" not in p.stderr, p.stderr.strip()[:400])
    if p.returncode != 0:
        return 1

    tmp = tempfile.mkdtemp(prefix="zjmux-test-")
    mp3 = os.path.join(tmp, "a.mp3")
    p = run(["ffmpeg", "-v", "error", "-y", "-i", WAV, "-c:a", "libmp3lame", "-b:a", "320k", mp3])
    check("make a.mp3", p.returncode == 0, p.stderr.strip()[:200])
    if p.returncode != 0:
        return 1

    pics = pictures(V)
    fps = 10.0

    # 3. full length
    x1 = os.path.join(tmp, "x1.mp4")
    p = mux(PC, [V, fps, 0, mp3, 0, 46.9, x1])
    check("mux full: exit 0", p.returncode == 0, p.stderr.strip()[:200])
    check("mux full: progress=end", p.stdout.strip().endswith("progress=end"))
    check("mux full: out_time lines", p.stdout.count("out_time_us=") > 10)
    if p.returncode == 0:
        nv = len([1 for i in range(len(pics)) if ticks(i / fps) < ticks(46.9)])
        na = (samples(46.9) + 1151) // 1152
        check_mp4("full", x1, nv, na, nv / fps, na * 1152 / 48000)
        rv, ra = md5s(x1, "v"), md5s(REF, "v")
        check("full: video frames match o.mp4", rv is not None and ra is not None and rv == ra[:len(rv)],
              "%s vs %s" % (None if rv is None else len(rv), None if ra is None else len(ra)))
        rm = md5s(mp3, "a")
        xa = md5s(x1, "a")
        check("full: audio frames match a.mp3", xa is not None and rm is not None and xa == rm[:len(xa)],
              "%s vs %s" % (None if xa is None else len(xa), None if rm is None else len(rm)))

    # 4. trimmed: vskip 1.5, askip 0.7, total 20
    x2 = os.path.join(tmp, "x2.mp4")
    p = mux(PC, [V, fps, 1.5, mp3, 0.7, 20, x2])
    check("mux trim: exit 0", p.returncode == 0, p.stderr.strip()[:200])
    if p.returncode == 0:
        first, nv = video_range(pics, fps, 1.5, 20)
        astart = samples(0.7) // 1152
        aend = (samples(0.7) + samples(20) + 1151) // 1152
        na = aend - astart
        vstart = (ticks(first / fps) - ticks(1.5)) / 90000.0
        vdur = (ticks((first + nv) / fps) - ticks(first / fps)) / 90000.0
        check_mp4("trim", x2, nv, na, vdur, na * 1152 / 48000, vstart)
        rv, ra = md5s(x2, "v"), md5s(REF, "v")
        check("trim: video frames match o.mp4", rv is not None and ra is not None and rv == ra[first:first + len(rv)],
              "first=%d n=%s" % (first, None if rv is None else len(rv)))
        rm = md5s(mp3, "a")
        xa = md5s(x2, "a")
        check("trim: audio frames match a.mp3", xa is not None and rm is not None and xa == rm[astart:astart + len(xa)],
              "start=%d n=%s" % (astart, None if xa is None else len(xa)))
        info = probe(x2)
        if info:
            vs = info["streams"][0]
            check("trim: video ends at total", close(float(vs["start_time"]) + float(vs["duration"]), 20, 0.1),
                  "%s + %s" % (vs["start_time"], vs["duration"]))

    # 5. a broken input must fail (the caller then falls back to ffmpeg)
    badout = os.path.join(tmp, "bad.mp4")
    p = run([PC, V, "nope", "0", mp3, "0", "5", badout])
    check("bad fps fails", p.returncode != 0 and not os.path.exists(badout))

    if bad == 0:
        shutil.rmtree(tmp, ignore_errors=True)
    else:
        print("kept " + tmp)
    print("OK" if bad == 0 else "FAIL %d" % bad)
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
