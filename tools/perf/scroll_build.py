"""build czhdmi.c twice for the PC benches: the working tree (new) and a git ref (orig).

    python tools/perf/scroll_build.py --orig HEAD~1        # both DLLs into tools/perf/.build/
    from scroll_build import build; build("HEAD")          # .../orig.dll, .../new.dll
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
OUT = os.path.join(HERE, ".build")
SELF = os.path.abspath(__file__)
ZIG = os.environ.get("ZIG") or "zig"


def _compile(src, dst):
    cmd = [ZIG, "cc", "-target", "x86_64-windows-gnu", "-O2", "-ffast-math", "-shared", "-std=gnu99",
           "-Wall", "-Wno-nan-infinity-disabled", "-o", dst, src]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or r.stderr.strip() or r.stdout.strip():
        sys.exit(f"zig cc failed for {os.path.basename(dst)}:\n{r.stdout}{r.stderr}")
    return dst


def build(ref="HEAD", force=False):
    """(orig.dll from ref, new.dll from src/native/czhdmi.c); a ref of None skips the orig build"""
    os.makedirs(OUT, exist_ok=True)
    new = os.path.join(OUT, "new.dll")
    _compile(os.path.join(ROOT, "src", "native", "czhdmi.c"), new)
    if ref is None:
        return None, new
    orig_src = os.path.join(OUT, "czhdmi_orig.c")
    text = subprocess.run(["git", "-C", ROOT, "show", f"{ref}:src/native/czhdmi.c"],
                          capture_output=True, text=True)
    if text.returncode != 0:
        sys.exit(f"git show {ref}:src/native/czhdmi.c: {text.stderr.strip()}")
    with open(orig_src, "w", newline="") as f:
        f.write(text.stdout)
    return _compile(orig_src, os.path.join(OUT, "orig.dll")), new


if __name__ == "__main__":
    ref = sys.argv[sys.argv.index("--orig") + 1] if "--orig" in sys.argv else "HEAD"
    print(build(ref))
