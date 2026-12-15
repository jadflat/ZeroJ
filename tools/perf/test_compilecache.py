#!/usr/bin/env python3
"""Gate for czdj_run's compile cache: every src/app module's code object from a cold cache and
from a warm cache must marshal-equal a fresh compile. Uses the finder and loader directly (nothing
is executed), on a throwaway cache dir. Prints one line per module and a mismatch count."""
import importlib.util
import marshal
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
APP = os.path.join(ROOT, "src", "app")
sys.path.insert(0, APP)
import czdj_run  # noqa: E402


def main():
    os.environ["XDG_CACHE_HOME"] = tempfile.mkdtemp(prefix="czdj-cache-")
    finder = czdj_run.install()
    names = sorted(f[:-3] for f in os.listdir(APP) if f.endswith(".py") and f != "czdj_run.py")
    bad = 0
    for n in names:
        spec = finder.find_spec(n)
        if spec is None or spec.origin != os.path.join(APP, n + ".py"):
            print("%-14s MISS" % n)
            bad += 1
            continue
        cold = spec.loader.get_code(n)             # compiles, fills the cache
        cp = czdj_run._cache_path(n)
        before = os.stat(cp).st_mtime_ns
        warm = spec.loader.get_code(n)             # must come from the cache (no rewrite)
        unchanged = os.stat(cp).st_mtime_ns == before
        with open(spec.origin, "rb") as f:
            fresh = compile(f.read(), spec.origin, "exec")
        # marshal v2 has no back-references: a loaded code object can share strings differently
        # from a compiled one and still be the same code, so v4 dumps would differ falsely.
        d = lambda c: marshal.dumps(c, 2)  # noqa: E731
        ok = unchanged and d(cold) == d(warm) == d(fresh)
        print("%-14s %s" % (n, "ok" if ok else "MISMATCH"))
        bad += 0 if ok else 1
    for other in ("json", "numpy", "os"):
        if finder.find_spec(other) is not None:
            print("%-14s CLAIMED" % other)
            bad += 1
    print("modules %d  mismatches %d" % (len(names), bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
