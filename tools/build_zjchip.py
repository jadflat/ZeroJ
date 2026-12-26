#!/usr/bin/env python3
"""Build bin/zjchip (aarch64 Pi) or bin/zjchip.exe (Windows, PC tests) with zig.

    python tools/build_zjchip.py --zig ZIG [--target pi|win] [-j N]

Sources: src/zjchip/zjchip.cpp + src/zjchip/third_party/{libvgm,libsidplayfp,zlib,gme,libkss}
(see src/zjchip/README.md). Objects are cached in build/zjchip-<target>/ and rebuilt when the source is newer.
"""
import glob
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZJ = os.path.join(ROOT, "src", "zjchip")
TP = os.path.join(ZJ, "third_party")
VGM, SID, ZLIB = (os.path.join(TP, n) for n in ("libvgm", "libsidplayfp", "zlib"))
TARGETS = {
    "pi": (["-target", "aarch64-linux-gnu.2.36", "-mcpu=cortex_a53-crypto-aes-sha2"], os.path.join("bin", "zjchip")),
    "win": (["-target", "x86_64-windows-gnu"], os.path.join("bin", "zjchip.exe")),
}
ZLIB_C = "adler32 compress crc32 deflate gzclose gzlib gzread gzwrite infback inffast inflate inftrees trees uncompr zutil"


KSS = os.path.join(TP, "libkss")                               # libkss (KSS with MSX FM: OPLL, MSX-AUDIO)
KSS_FLAGS = ["-DEXCLUDE_DRIVER_ALL", "-include", os.path.join(KSS, "zjkss_prefix.h"),
             "-I", os.path.join(KSS, "src"), "-I", os.path.join(KSS, "modules"), "-I", os.path.join(KSS, "modules", "kmz80")]


def kss_sources():
    s = [os.path.join(KSS, "src", "kssplay.c")]
    for sub in ("kss", "vm", "filters", "rconv"):
        s += sorted(glob.glob(os.path.join(KSS, "src", sub, "*.c")))
    for m in ("emu2149", "emu2212", "emu2413", "emu76489", "emu8950"):
        s += sorted(glob.glob(os.path.join(KSS, "modules", m, "*.c")))
    s += [os.path.join(KSS, "modules", "kmz80", n + ".c") for n in ("kmdmg", "kmevent", "kmr800", "kmz80", "kmz80c", "kmz80t")]
    return s


def sources(target):
    win = target == "win"
    c = [os.path.join(ZLIB, n + ".c") for n in ZLIB_C.split()]
    skip = ("scsplfo.c", "adlibemu_opl_inc.c")            # #included by other cores
    c += sorted(f for f in glob.glob(os.path.join(VGM, "emu", "*.c")) + glob.glob(os.path.join(VGM, "emu", "cores", "*.c"))
                if os.path.basename(f) not in skip)
    c += sorted(glob.glob(os.path.join(VGM, "player", "*.c")))
    c += sorted(glob.glob(os.path.join(SID, "src", "libs", "*", "*.c")))   # emu8950 (SFX Sound Expander OPL)
    os_kind = "Win" if win else "POSIX"
    c += [os.path.join(VGM, "utils", n) for n in
          ("DataLoader.c", "FileLoader.c", "MemoryLoader.c", f"OSMutex_{os_kind}.c", f"OSSignal_{os_kind}.c",
           f"OSThread_{os_kind}.c", "StrUtils-CPConv_Win.c" if win else "StrUtils-CPConv_IConv.c")]
    cpp = sorted(glob.glob(os.path.join(VGM, "player", "*.cpp")))
    cpp += sorted(glob.glob(os.path.join(VGM, "emu", "cores", "*.cpp")) +       # ymfm (YM2414 OPZ)
                  glob.glob(os.path.join(VGM, "emu", "cores", "ymfm", "*.cpp")))
    for dp, _, fs in os.walk(os.path.join(SID, "src")):
        if "residfp-builder" in dp:
            continue
        cpp += [os.path.join(dp, f) for f in sorted(fs) if f.endswith(".cpp")]
    gme = os.path.join(TP, "gme", "gme")                        # game-music-emu (NSF/KSS/GBS/HES/SPC/AY/SAP)
    c.append(os.path.join(gme, "ext", "emu2413.c"))
    cpp += sorted(glob.glob(os.path.join(gme, "*.cpp")))
    c += kss_sources()
    cpp.append(os.path.join(ZJ, "zjchip.cpp"))
    return c, cpp


def main():
    zig = sys.argv[sys.argv.index("--zig") + 1] if "--zig" in sys.argv else os.environ.get("ZIG", "zig")
    target = sys.argv[sys.argv.index("--target") + 1] if "--target" in sys.argv else "pi"
    jobs = int(sys.argv[sys.argv.index("-j") + 1]) if "-j" in sys.argv else os.cpu_count() or 4
    tflags, out = TARGETS[target]
    obj_dir = os.path.join(ROOT, "build", f"zjchip-{target}")
    os.makedirs(obj_dir, exist_ok=True)
    inc = ["-I", VGM, "-I", os.path.join(VGM, "emu"), "-I", ZLIB, "-I", os.path.join(SID, "src"),
           "-I", os.path.join(SID, "src", "builders", "sidlite-builder", "sidlite"), "-I", os.path.join(TP, "gme")]
    common = [*tflags, "-O2", "-w", "-DNDEBUG", "-DHAVE_CONFIG_H", "-DHAVE_ZLIB", "-DVGM_LITTLE_ENDIAN", "-DHAVE_STDINT_H", "-DBLARGG_LITTLE_ENDIAN=1", "-DSPC_ISOLATED_ECHO_BUFFER", *inc]
    if target == "win":
        common += ["-D_WIN32_WINNT=0x0601"]
    else:
        common += ["-D_GNU_SOURCE", "-fno-plt"]
    c, cpp = sources(target)

    def up_to_date(obj, cmd):
        """0.8.125: the same flags as last time, and newer than the source and every header it read"""
        try:
            if open(obj + ".cmd").read() != json.dumps(cmd[1:]):
                return False
            t = os.path.getmtime(obj)
            deps = open(obj + ".d").read().replace("\\\n", " ").split(": ", 1)[1]     # "x.o: src hdr ..."
            return all(os.path.getmtime(d.replace("\\ ", " ")) <= t for d in re.split(r"(?<!\\)\s+", deps.strip()) if d)
        except (OSError, IndexError):
            return False

    def compile_one(src, lang):
        rel = os.path.relpath(src, ROOT).replace(os.sep, "_").replace(":", "")
        obj = os.path.join(obj_dir, rel + ".o")
        extra = KSS_FLAGS if src.startswith(KSS + os.sep) or src.endswith("zjchip.cpp") else []
        cmd = [zig, "cc" if lang == "c" else "c++", *common, *extra, "-std=gnu11" if lang == "c" else "-std=gnu++17",
               "-c", src, "-o", obj, "-MMD", "-MF", obj + ".d"]
        if up_to_date(obj, cmd):
            return obj, None
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode:
            return obj, r.stderr
        with open(obj + ".cmd", "w", newline="") as f:
            f.write(json.dumps(cmd[1:]))
        return obj, None

    with ThreadPoolExecutor(jobs) as ex:
        res = list(ex.map(lambda a: compile_one(*a), [(s, "c") for s in c] + [(s, "cpp") for s in cpp]))
    errs = [e for _, e in res if e]
    if errs:
        sys.stderr.write("\n".join(errs[:5]))
        sys.exit(f"zjchip: {len(errs)} file(s) failed")
    rsp = os.path.join(obj_dir, "objects.rsp")                  # the object list is past Windows' command-line limit
    with open(rsp, "w", newline="") as f:
        f.write("\n".join('"%s"' % o.replace(os.sep, "/") for o, _ in res) + "\n")
    link = [zig, "c++", *tflags, "-O2", "-o", os.path.join(ROOT, out), "@" + rsp]
    link += ["-s"] if target == "pi" and not os.environ.get("ZJCHIP_NOSTRIP") else []
    r = subprocess.run(link, capture_output=True, text=True)
    if r.returncode:
        sys.exit("zjchip link failed:\n" + r.stderr[:4000])
    print(f"zjchip: built {out} ({os.path.getsize(os.path.join(ROOT, out))} B, {len(res)} objects)")


if __name__ == "__main__":
    main()
