#!/usr/bin/env python3
"""Compile cost of the app's own sources: every src/app module and every `python -c` helper
czdj.py spawns (NULLSINK, LIVE_MP3, VID_MUX...). Prints size, compile ms (best of a few runs)
and the tracemalloc peak MiB of one compile. Read-only; nothing is imported or executed."""
import ast
import os
import time
import tracemalloc

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
APP = os.path.join(ROOT, "src", "app")
REPEAT = 5


def measure(source, name):
    """(source bytes, best compile ms, tracemalloc peak bytes)"""
    if isinstance(source, str):
        source = source.encode()
    best = None
    for _ in range(REPEAT):
        t0 = time.perf_counter()
        compile(source, name, "exec")
        ms = (time.perf_counter() - t0) * 1000.0
        best = ms if best is None else min(best, ms)
    tracemalloc.start()
    compile(source, name, "exec")
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return len(source), best, peak


def helpers(path):
    """[(name, source)] for each `[sys.executable, "-c", NAME]` (or NAME % ...) in czdj.py"""
    with open(path, "rb") as f:
        tree = ast.parse(f.read(), path)
    consts = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and \
                isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Constant) and \
                isinstance(node.value.value, str):
            consts[node.targets[0].id] = node.value.value
    out, seen = [], set()

    def take(seq):
        if len(seq) < 3 or not (isinstance(seq[1], ast.Constant) and seq[1].value == "-c"):
            return
        arg, fmt = seq[2], False
        if isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Mod) and isinstance(arg.left, ast.Name):
            arg, fmt = arg.left, True
        if not isinstance(arg, ast.Name) or arg.id not in consts or arg.id in seen:
            return
        seen.add(arg.id)
        src = consts[arg.id]
        if fmt:                                # the helper is formatted before it is passed
            src = src % 192000
        out.append((arg.id, src))

    for node in ast.walk(tree):
        if isinstance(node, ast.List):
            take(node.elts)
        elif isinstance(node, ast.Call):
            take(node.args)
    return out


def main():
    rows = []
    for f in sorted(os.listdir(APP)):
        if not f.endswith(".py"):
            continue
        with open(os.path.join(APP, f), "rb") as fh:
            src = fh.read()
        rows.append((f, src))
    for name, src in helpers(os.path.join(APP, "czdj.py")):
        rows.append((name + " (-c)", src))
    out = []
    for name, src in rows:
        size, ms, peak = measure(src, name)
        out.append((ms, name, size, peak))
    out.sort(reverse=True)
    print("%-18s %8s %9s %9s" % ("name", "bytes", "compile ms", "peak MB"))
    for ms, name, size, peak in out:
        print("%-18s %8d %9.2f %9.2f" % (name, size, ms, peak / (1 << 20)))


if __name__ == "__main__":
    main()
