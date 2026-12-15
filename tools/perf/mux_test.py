"""VID_MUX (the recording mux child) with knobs unset must run exactly what it ran before, and CZDJ_MUX_CPU must
only add one sched_setaffinity before ffmpeg starts.

  python tools/perf/mux_test.py [--base REV]

Loads the VID_MUX string from the working tree and from REV (default HEAD, i.e. the code before this branch's
change), runs both with os and subprocess faked (nothing is executed and no file is touched), and compares every
command the child would have run. Then runs the new one with CZDJ_MUX_CPU=2 and checks: one
sched_setaffinity(0, {2}) call, recorded before the first ffmpeg/ffprobe command, the ffmpeg command identical to
the base's, -threads 1 still there, and the output file only advised (DONTNEED) after ffmpeg exited.
"""
import argparse
import contextlib
import io
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
APP = os.path.join(ROOT, "src", "app", "czdj.py")
ENV = {"CZDJ_MUX_IDLE": "1"}          # the board's default: idle mux on
ARG = json.dumps([["ffmpeg"], ["ffprobe"], "rec/a_screen.h264", "rec/a.wav", "rec/a.mp4", ["nice", "-n", "19"],
                  -0.4, True, True, 1700000000.5, 10.0, 20.0])


def vimux(text):
    m = re.search(r'^VID_MUX = r"""(.*?)"""$', text, re.S | re.M)
    if not m:
        raise SystemExit("VID_MUX not found")
    return m.group(1)


class FakePath:
    def __getattr__(self, k):
        return getattr(os.path, k)

    def getsize(self, p):
        return 2400000 if p.endswith(".wav") else 900000


class FakeProc:
    def __init__(self, cmd, rec):
        self.cmd, self.stdout, self.returncode = cmd, iter(()), 0
        rec.append(cmd)

    def poll(self):
        return 0

    def wait(self):
        return 0

    def kill(self):
        pass


class FakeOs:
    """the real os plus the posix-only calls the mux makes, all recorded"""

    def __init__(self, env, log):
        self.environ, self.log, self.fds = env, log, []
        self.path = FakePath()
        self.SCHED_IDLE = 5
        self.POSIX_FADV_SEQUENTIAL = 2
        self.POSIX_FADV_DONTNEED = 4

    def __getattr__(self, k):
        return getattr(os, k)

    def sched_param(self, n):
        return n

    def sched_setscheduler(self, pid, policy, param):
        self.log.append(("sched", pid, policy, param))

    def sched_setaffinity(self, pid, cpus):
        self.log.append(("affinity", pid, sorted(cpus)))

    def open(self, *a, **k):
        self.fds.append(a[0])
        return len(self.fds) - 1

    def close(self, fd):
        pass

    def posix_fadvise(self, fd, off, n, advice):
        self.log.append(("fadvise", self.fds[fd], advice))

    def remove(self, p):
        self.log.append(("remove", p))

    def replace(self, a, b):
        self.log.append(("replace", a, b))

    def getpid(self):
        return 4242

    def exists(self, p):
        return False if p == "/usr/bin/ionice" else os.path.exists(p)


class FakeSubprocess:
    def __init__(self, log):
        self.log, self.probes = log, [json.dumps({"format": {"duration": "20.4", "start_time": "0.35"}}), b"200\n"]

    def Popen(self, cmd, **k):
        self.log.append(("popen", list(cmd)))
        return FakeProc(list(cmd), [])

    def check_output(self, cmd, **k):
        self.log.append(("check_output", list(cmd)))
        return self.probes.pop(0) if self.probes else b"0\n"

    def call(self, cmd, **k):
        self.log.append(("call", list(cmd)))
        return 0

    DEVNULL = subprocess.DEVNULL
    PIPE = subprocess.PIPE


class FakeOsWin(FakeOs):
    """a Windows box: none of the posix calls exist, so the knobs must quietly do nothing"""

    def __getattr__(self, k):
        if k in ("sched_setaffinity", "sched_setscheduler", "posix_fadvise", "SCHED_IDLE"):
            raise AttributeError(k)
        return getattr(os, k)


def run(src, env_extra, win=False):
    env = dict(ENV)
    env.update(env_extra)
    log = []
    fake_os, fake_sub = (FakeOsWin if win else FakeOs)(env, log), FakeSubprocess(log)
    saved = {k: sys.modules.get(k) for k in ("os", "subprocess")}
    sys.modules["os"], sys.modules["subprocess"] = fake_os, fake_sub
    argv = sys.argv
    try:
        sys.argv = ["-c", ARG]
        ns = {"__name__": "__main__"}
        with contextlib.redirect_stdout(io.StringIO()) as out:
            exec(compile(src, "<VID_MUX>", "exec"), ns)
    finally:
        sys.argv = argv
        for k, v in saved.items():
            if v is None:
                del sys.modules[k]
            else:
                sys.modules[k] = v
    return log, out.getvalue()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="HEAD")
    a = ap.parse_args()
    with open(APP, "rb") as f:
        new = vimux(f.read().replace(b"\r\n", b"\n").decode())
    p = subprocess.run(["git", "-C", ROOT, "show", a.base + ":src/app/czdj.py"], capture_output=True)
    old = vimux(p.stdout.replace(b"\r\n", b"\n").decode()) if p.returncode == 0 else None
    bad = 0

    log_new, out_new = run(new, {})
    cmds_new = [c for c in log_new if c[0] in ("popen", "check_output", "call")]
    print("knobs unset: commands=%d affinity=%d" % (len(cmds_new), sum(1 for c in log_new if c[0] == "affinity")))
    bad += sum(1 for c in log_new if c[0] == "affinity")
    if old is not None:
        log_old, out_old = run(old, {})
        cmds_old = [c for c in log_old if c[0] in ("popen", "check_output", "call")]
        same = cmds_new == cmds_old
        print("same commands as %s: %s (%d commands, progress lines equal: %s)"
              % (a.base, "yes" if same else "NO", len(cmds_old), out_new == out_old))
        bad += 0 if same and out_new == out_old else 1
    ffmpeg = [c[1] for c in cmds_new if c[0] == "popen"]
    threads = [c for c in ffmpeg if "-threads" in c]
    print("-threads 1 kept:", "yes" if threads else "no")
    bad += 0 if threads else 1

    log_cpu, _ = run(new, {"CZDJ_MUX_CPU": "2"})
    aff = [(i, c) for i, c in enumerate(log_cpu) if c[0] == "affinity"]
    first = next(i for i, c in enumerate(log_cpu) if c[0] in ("popen", "check_output"))
    print("CZDJ_MUX_CPU=2: affinity calls=%s before first ffmpeg/ffprobe=%s"
          % ([c[1:] for _, c in aff], bool(aff) and aff[0][0] < first))
    bad += 0 if len(aff) == 1 and aff[0][1][1:] == (0, [2]) and aff[0][0] < first else 1
    cmds_cpu = [c for c in log_cpu if c[0] in ("popen", "check_output", "call")]
    same = cmds_cpu == cmds_new
    print("CZDJ_MUX_CPU=2: ffmpeg command unchanged:", "yes" if same else "NO")
    bad += 0 if same else 1
    last_popen = max(j for j, c in enumerate(log_cpu) if c[0] == "popen")
    adv = [(i, c) for i, c in enumerate(log_cpu) if c[0] == "fadvise" and c[2] == 4]   # POSIX_FADV_DONTNEED
    ok = len(adv) == 1 and adv[0][0] > last_popen and adv[0][1][1].endswith(".mp4.part")
    print("DONTNEED on the written output, after ffmpeg was done: %s %s" % ("yes" if ok else "NO", adv))
    bad += 0 if ok else 1
    log_win, _ = run(new, {"CZDJ_MUX_CPU": "2", "CZDJ_MUX_IDLE": "1"}, win=True)
    cmds_win = [c for c in log_win if c[0] in ("popen", "check_output", "call")]
    print("Windows (no sched_*): same commands, no failure:", "yes" if cmds_win == cmds_new else "NO")
    bad += 0 if cmds_win == cmds_new else 1
    print("FAIL" if bad else "OK", bad)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
