"""Unit test for czdj.py's pin_thread / unpin_thread (0.8.64, CZDJ_PIN): the real function source is loaded on
its own with a mocked os / threading, so no app, board or Linux is needed.

    python tools/perf/merge_pin.py

Checks: CZDJ_PIN=0 (and an os without sched_setaffinity, as on Windows) makes no syscall at all; CZDJ_PIN=1
puts the calling thread on the core it is given (0: the UI, 1: the HDMI worker) and can put a tid (the audio
engine's) back on every core; an OSError (a board with RLIMIT_RTPRIO 0) is swallowed; and the module's
default is 0.
"""
import ast
import io
import os
import sys
import unittest.mock as mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SRC = os.path.join(ROOT, "src", "app", "czdj.py")
TID = 4242
CORES = {0, 1, 2, 3}


def load(name, pin, osmod):
    """czdj.py's function `name` alone, with os / threading / PIN of our own"""
    tree = ast.parse(io.open(SRC, newline="", encoding="utf-8").read())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    th = mock.Mock()
    th.get_native_id.return_value = TID
    g = {"PIN": pin, "os": osmod, "threading": th}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "czdj.py", "exec"), g)
    return g[name]


def os_with(sched, cpu_count=4):
    """an os module with only the attributes the two functions may touch (spec=[]: like Windows)"""
    spec = ["sched_setaffinity", "cpu_count"] if sched else []
    o = mock.Mock(spec=spec)
    if sched:
        o.sched_setaffinity = sched
        o.cpu_count.return_value = cpu_count
    return o


def main():
    src = io.open(SRC, newline="", encoding="utf-8").read()
    assert 'PIN = int(os.environ.get("CZDJ_PIN") or 0)' in src, "CZDJ_PIN must default to 0"
    assert "pin_thread(0)" in src and "pin_thread(1)" in src, "main is core 0, the HDMI worker core 1"
    bad = []

    calls = []
    load("pin_thread", 0, os_with(lambda *a: calls.append(a)))(1)      # CZDJ_PIN=0: nothing at all
    load("unpin_thread", 0, os_with(lambda *a: calls.append(a)))(7)
    if calls:
        bad.append("PIN=0 called sched_setaffinity %r" % (calls,))

    load("pin_thread", 1, os_with(None))(1)                           # no sched_setaffinity (Windows): a no-op
    load("unpin_thread", 1, os_with(None))(7)

    for core in (0, 1):
        calls = []
        load("pin_thread", 1, os_with(lambda *a: calls.append(a)))(core)
        if calls != [(TID, {core})]:
            bad.append("core %d: %r" % (core, calls))

    calls = []
    load("unpin_thread", 1, os_with(lambda *a: calls.append(a)))(7)
    if calls != [(7, CORES)]:
        bad.append("unpin 7: %r" % (calls,))

    calls = []
    load("unpin_thread", 1, os_with(lambda *a: calls.append(a)))(0)     # djeng_tid not up yet: not ourselves
    if calls:
        bad.append("unpin 0 touched this thread: %r" % (calls,))

    def denied(*a):
        raise OSError(1, "Operation not permitted")
    load("pin_thread", 1, os_with(denied))(0)                         # RLIMIT / no permission: swallowed
    load("unpin_thread", 1, os_with(denied))(7)

    for b in bad:
        print("FAIL", b)
    print("pin_thread / unpin_thread: %s" % ("FAIL" if bad else "PASS"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
