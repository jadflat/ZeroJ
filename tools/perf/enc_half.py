"""fbenc's half-size grab: equivalence and PC timing, plus the board build.

  python tools/perf/enc_half.py [--zig PATH] [--cases N]

Equivalence: tools/perf/enc_half_test.c runs the real kernel from src/native/enc_half.h with the NEON calls
emulated in plain C (tools/perf/enc_neon_emu.h) and compares it with the exact loop fbenc.c had before (every
other row memcpy'd, then scalar avg2), over thousands of random buffers and odd widths, checking the guard bytes
past the picture too. The same test file is then cross-compiled for aarch64 with the real <arm_neon.h>: that
proves the call sites type-check against the real intrinsics (it cannot be run on a PC).

Timing: enc_half_bench.c built from the same file (old memcpy+scalar, new scalar, new vector) over a 960x540
grab, median of 15 batches. The PC is x86: it says how the memory traffic changed, not how fast A53 NEON is (the
vector row is the emulated kernel, so its time means nothing; the checksums must match across all three builds).
"""
import argparse
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
NATIVE = os.path.join(ROOT, "src", "native")
ZIG = os.environ.get("ZIG") or "zig"
BOARD = ["-target", "aarch64-linux-gnu.2.36", "-mcpu=cortex_a53-crypto-aes-sha2", "-O2", "-std=gnu99", "-Wall",
         "-Wno-nan-infinity-disabled"]
X86 = ["-target", "x86_64-windows-gnu", "-O2", "-std=gnu99", "-Wall", "-Wno-nan-infinity-disabled"]


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode or p.stderr.strip():
        print((p.stdout + p.stderr).strip()[:2000])
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--zig", default=os.environ.get("CZDJ_ZIG", ZIG))
    ap.add_argument("--cases", type=int, default=5000)
    ap.add_argument("--frames", type=int, default=300)
    a = ap.parse_args()
    out = os.environ.get("TEMP") or os.environ.get("TMPDIR") or "/tmp"
    ok = True

    def build(name, src, flags):
        exe = os.path.join(out, name + (".exe" if os.name == "nt" else ""))
        p = run([a.zig, "cc", *flags, "-I", NATIVE, "-I", HERE, "-o", exe, src])
        return exe if p.returncode == 0 and not p.stderr.strip() else None

    test = os.path.join(HERE, "enc_half_test.c")
    exe = build("enc_half_test", test, X86 + ["-DCZ_ENC_NEON_EMU"])
    if exe:
        p = run([exe, str(a.cases)])
        print("emulated NEON vs scalar:", p.stdout.strip())
        ok = ok and p.returncode == 0 and "mismatch=0" in p.stdout
    else:
        ok = False
    a64 = build("enc_half_test_a64", test, BOARD)
    print("aarch64 test build (real arm_neon.h, not run here):", "ok" if a64 else "FAILED")
    ok = ok and bool(a64)

    bench = os.path.join(HERE, "enc_half_bench.c")
    for name, flags in (("ref (memcpy+scalar)", ["-DREF"]), ("new scalar", []),
                        ("new vector (emulated on x86)", ["-DCZ_ENC_NEON_EMU"])):
        b = build("enc_half_bench_" + re.sub(r"\W+", "_", name), bench, X86 + flags)
        if not b:
            ok = False
            continue
        print("%-22s %s" % (name, run([b, str(a.frames)]).stdout.strip()))
    board = os.path.join(out, "fbenc_a64")
    p = run([a.zig, "cc", *BOARD, "-s", "-o", board, os.path.join(NATIVE, "fbenc.c")])
    print("fbenc for the board:", "ok, no warnings" if p.returncode == 0 and not p.stderr.strip() else "FAILED")
    ok = ok and p.returncode == 0 and not p.stderr.strip()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
