"""0.8.70: start czdj.py from a cached compile.

A script named on the command line is always compiled from source; for czdj.py that took 3.6 s
on the board and lifted the process to ~87 MB for a moment. glibc kept that heap, it went to swap,
and the app faulted it back in while playing. This keeps czdj.py's code object in the user's
cache (~1.4 MB), keyed on the source's size, mtime and ctime and on the Python version, and loads it in
about 50 ms. Nothing else changes: the module runs as "czdj" with its own __file__, then main().
Running czdj.py directly still works (the old, slow way).

The modules czdj.py imports from this folder (djanalyze, djnet, djusb, djbt, djradio, rbcue,
rbmeta, localmeta, mixrec, syntunes, cz) are served from the same cache by a small meta-path
finder, so -B does not compile them at every start either. Only files in this folder are
touched; the stdlib and numpy import as before. Any cache problem falls back to the normal
compile."""
import importlib.machinery
import importlib.util
import marshal
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "czdj.py")


def _cache_path(name):
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "cz-dj", "code", "%s.%s.bin" % (name, sys.implementation.cache_tag))


def _key(path):
    st = os.stat(path)
    # ctime too: the package gives every file the same date, so an update of the same size
    # (0.8.109 -> 0.8.110) kept running the old code
    return ("%s %d %d %d %s\n" % (importlib.util.MAGIC_NUMBER.hex(), st.st_size, st.st_mtime_ns,
                                 st.st_ctime_ns, path)).encode()


def _load(path, name):
    """path's code object from the cache, or a fresh compile (which then fills the cache)"""
    key = _key(path)
    cp = _cache_path(name)
    try:
        with open(cp, "rb") as f:
            if f.readline() == key:
                code = marshal.load(f)
                if isinstance(code, types.CodeType):
                    return code
    except (OSError, EOFError, ValueError, TypeError):
        pass
    with open(path, "rb") as f:
        code = compile(f.read(), path, "exec")
    try:
        os.makedirs(os.path.dirname(cp), exist_ok=True)
        tmp = "%s.%d.tmp" % (cp, os.getpid())
        with open(tmp, "wb") as f:
            f.write(key)
            marshal.dump(code, f)
        os.replace(tmp, cp)
    except OSError:
        pass
    return code


class _Loader(importlib.machinery.SourceFileLoader):
    """a src/app module: its code comes from the cache, or the normal compile if anything fails"""

    def get_code(self, fullname):
        try:
            return _load(self.path, fullname)
        except Exception:
            return super().get_code(fullname)


class _Finder:
    """serves only modules whose normal import would be the file in this folder"""

    def find_spec(self, fullname, path=None, target=None):
        if path is not None or "." in fullname:
            return None
        origin = os.path.join(HERE, fullname + ".py")
        if not os.path.isfile(origin):
            return None
        try:
            spec = importlib.machinery.PathFinder.find_spec(fullname)
        except Exception:
            return None
        if spec is None or not spec.origin or \
                os.path.normcase(os.path.abspath(spec.origin)) != os.path.normcase(origin):
            return None
        return importlib.util.spec_from_file_location(fullname, origin,
                                                     loader=_Loader(fullname, origin))


def install():
    """put the finder in front of sys.meta_path, once"""
    for f in sys.meta_path:
        if isinstance(f, _Finder):
            return f
    f = _Finder()
    sys.meta_path.insert(0, f)
    return f


def _code():
    return _load(SRC, "czdj")


def run():
    mod = types.ModuleType("czdj")
    mod.__file__ = SRC
    sys.modules["czdj"] = mod
    sys.argv[0] = SRC
    install()
    exec(_code(), mod.__dict__)
    mod.main()


if __name__ == "__main__":
    run()
