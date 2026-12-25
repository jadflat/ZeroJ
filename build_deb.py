#!/usr/bin/env python3
"""Build dist/cz-dj_<version>_arm64.deb with plain Python (no dpkg needed).

    python3 -B build_deb.py --zig PATH      # --zig (re)builds the aarch64 binaries into bin/

There are no maintainer scripts. The build fails on a file outside the allowed paths, on units, polkit
files or other modes than 644/755.
"""
import gzip
import hashlib
import io
import os
import re
import subprocess
import sys
import tarfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "src")
MTIME = int(os.environ.get("SOURCE_DATE_EPOCH", "1764374400"))
PKG = "cz-dj"
LIB_DIR = "usr/lib/cz-dj"
APP_FILES = ("czdj.py", "czdj_run.py", "czdj_launch.py", "cz.py", "djanalyze.py", "djbt.py", "djnet.py", "djradio.py",
             "djusb.py", "localmeta.py", "mixrec.py", "rbcue.py", "rbmeta.py", "syntunes.py")
# library: (source, extra compiler flags)
LIBS = {"libdjeng.so": ("djeng.c", ["-ffast-math"]), "libczhdmi.so": ("czhdmi.c", ["-ffast-math"]),
        "libczmix.so": ("czmix.c", []), "libpwlock.so": ("pwlock.c", [])}
PROGRAMS = {"fb_mirror": "fb_mirror.c", "hvs_mirror": "hvs_mirror.c", "fbenc": "fbenc.c", "zjmux": "zjmux.c"}
# (package path, path under src/ or bin/, mode)
FILES = ([(f"{LIB_DIR}/{n}", f"app/{n}", 0o644) for n in APP_FILES] +
         [(f"{LIB_DIR}/60-cz-dj.conf", "app/60-cz-dj.conf", 0o644)] +
         [(f"{LIB_DIR}/bin/{n}", f"bin/{n}", 0o644) for n in LIBS] +
         [(f"{LIB_DIR}/{n}", f"bin/{n}", 0o755) for n in PROGRAMS] +
         [("usr/bin/cz-dj", "files/cz-dj", 0o755),
          ("usr/share/APPLaunch/applications/cz-dj.desktop", "files/cz-dj.desktop", 0o644),
          ("usr/share/APPLaunch/share/images/cz-dj.png", "files/cz-dj.png", 0o644),
          (f"{LIB_DIR}/copyright", "files/copyright", 0o644),
          (f"{LIB_DIR}/README.md", "files/README.md", 0o644)] +
         # 0.8.116: zjchip, the separate GPL chip-music decoder (VGM/VGZ/SID), and its licences
         [(f"{LIB_DIR}/zjchip", "bin/zjchip", 0o755),
          (f"{LIB_DIR}/zjchip-licences/README.md", "zjchip/README.md", 0o644),
          (f"{LIB_DIR}/zjchip-licences/libsidplayfp-COPYING", "zjchip/third_party/libsidplayfp/COPYING", 0o644),
          (f"{LIB_DIR}/zjchip-licences/zlib-LICENSE", "zjchip/third_party/zlib/LICENSE", 0o644),
          (f"{LIB_DIR}/zjchip-licences/TinySoundFont-LICENSE", "zjchip/third_party/tsf/LICENSE", 0o644),
          (f"{LIB_DIR}/zjchip-licences/game-music-emu-LICENSE", "zjchip/third_party/gme/LICENSE", 0o644),
          (f"{LIB_DIR}/zjchip-licences/libkss-LICENSE.md", "zjchip/third_party/libkss/LICENSE.md", 0o644),
          (f"{LIB_DIR}/zjchip-licences/emu2149-LICENSE", "zjchip/third_party/libkss/modules/emu2149/LICENSE", 0o644),
          (f"{LIB_DIR}/zjchip-licences/emu2212-LICENSE", "zjchip/third_party/libkss/modules/emu2212/LICENSE", 0o644),
          (f"{LIB_DIR}/zjchip-licences/emu2413-LICENSE", "zjchip/third_party/libkss/modules/emu2413/LICENSE", 0o644),
          (f"{LIB_DIR}/zjchip-licences/emu76489-LICENSE", "zjchip/third_party/libkss/modules/emu76489/LICENSE", 0o644),
          (f"{LIB_DIR}/zjchip-licences/emu8950-LICENSE", "zjchip/third_party/libkss/modules/emu8950/LICENSE", 0o644),
          (f"{LIB_DIR}/zjchip-licences/kmz80.txt", "zjchip/third_party/libkss/modules/kmz80/kmz80.txt", 0o644),
          (f"{LIB_DIR}/zjchip-licences/mt32emu-COPYING.LESSER.txt", "zjchip/third_party/mt32emu/COPYING.LESSER.txt", 0o644),
          (f"{LIB_DIR}/zjchip-licences/mt32emu-COPYING.txt", "zjchip/third_party/mt32emu/COPYING.txt", 0o644),
          (f"{LIB_DIR}/zjchip-licences/mt32emu-sha1-LICENSE.txt", "zjchip/third_party/mt32emu/sha1-LICENSE.txt", 0o644)])
# the store accepts only /usr/bin/cz-dj, /usr/lib/cz-dj, the desktop entry and the APPLaunch icon
ALLOWED = (r"usr/bin/cz[-_.]?dj[^/]*", r"usr/(share|lib)/cz[-_.]?dj[^/]*/.+", r"usr/share/APPLaunch/.+")


def read(rel):
    base = HERE if rel.startswith("bin/") else SRC
    with open(os.path.join(base, *rel.split("/")), "rb") as f:
        data = f.read()
    if not (rel.endswith((".so", ".png")) or data.startswith(b"\x7fELF")):
        data = data.replace(b"\r\n", b"\n")
    return data


def entry(tar, name, data=None, mode=0o755):
    t = tarfile.TarInfo("./" + name if name else "./")
    t.mtime, t.mode = MTIME, mode
    t.uid = t.gid = 0
    t.uname = t.gname = "root"
    if data is None:
        t.type = tarfile.DIRTYPE
        tar.addfile(t)
    else:
        t.size = len(data)
        tar.addfile(t, io.BytesIO(data))


def tarball(files, comp):
    """files: [(path, data, mode)]; parent directories are added"""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as tar:
        entry(tar, "")
        seen = set()
        for path, data, mode in sorted(files):
            parts = path.split("/")[:-1]
            for i in range(1, len(parts) + 1):
                d = "/".join(parts[:i])
                if d not in seen:
                    seen.add(d)
                    entry(tar, d + "/")
            entry(tar, path, data, mode)
    if comp == "xz":
        import lzma
        return lzma.compress(raw.getvalue(), preset=9)
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0, filename="") as z:
        z.write(raw.getvalue())
    return out.getvalue()


def ar(members):
    out = bytearray(b"!<arch>\n")
    for name, data in members:
        out += f"{name:<16}{MTIME:<12}{0:<6}{0:<6}{'100644':<8}{len(data):<10}`\n".encode()
        out += data
        if len(data) & 1:
            out += b"\n"
    return bytes(out)


def policy(files, scripts):
    bad = []
    for path, data, mode in files:
        if not any(re.fullmatch(a, path) for a in ALLOWED):
            bad.append(f"{path}: path not allowed")
        if mode not in (0o644, 0o755):
            bad.append(f"{path}: mode {mode:o}")
        if path.endswith((".service", ".rules", ".timer", ".socket", ".pyc")) or "/sudoers" in path:
            bad.append(f"{path}: kind not shipped by this edition")
        if path.endswith((".so", *PROGRAMS)):            # 0.8.92: every built program, fbenc and zjmux too
            if data[:4] != b"\x7fELF" or data[18:20] != b"\xb7\x00":
                bad.append(f"{path}: not an aarch64 ELF file")
    if scripts:
        bad.append("maintainer scripts: " + ", ".join(scripts))
    desktop = dict(files_by(files))["usr/share/APPLaunch/applications/cz-dj.desktop"]
    icon = re.search(rb"^Icon=(.+)$", desktop, re.M).group(1).decode()
    if "usr/share/APPLaunch/" + icon not in dict(files_by(files)):
        bad.append("the .desktop icon is not in the package")
    return bad


def files_by(files):
    return [(p, d) for p, d, _ in files]


def build_libs(zig):
    out = os.path.join(HERE, "bin")
    os.makedirs(out, exist_ok=True)
    for name, (c, flags) in list(LIBS.items()) + [(n, (c, None)) for n, c in PROGRAMS.items()]:
        shared = [] if flags is None else [*flags, "-fPIC", "-shared"]
        subprocess.run([zig, "cc", "-target", "aarch64-linux-gnu.2.36", "-mcpu=cortex_a53-crypto-aes-sha2", "-O2", *shared,
                        "-s", "-std=gnu99", "-o", os.path.join(out, name), os.path.join(SRC, "native", c),
                        *([] if flags is None else ["-lm"])], check=True)
    subprocess.run([sys.executable, os.path.join(HERE, "tools", "build_zjchip.py"), "--zig", zig, "--target", "pi"],
                   check=True)


def main():
    if "--zig" in sys.argv:
        build_libs(sys.argv[sys.argv.index("--zig") + 1])
    ver = re.search(rb'^VERSION = "([\d.]+)"', read("app/czdj.py"), re.M).group(1).decode()
    data = [(dst, read(src), mode) for dst, src, mode in FILES]
    with open(os.path.join(HERE, "control"), "rb") as f:
        control = f.read().replace(b"\r\n", b"\n").decode()
    size = sum((len(d) + 1023) // 1024 for _, d, _ in data)
    control = control.replace("@VERSION@", ver).replace("@SIZE@", str(size))
    md5 = "".join(f"{hashlib.md5(d).hexdigest()}  {p}\n" for p, d, _ in sorted(data))
    meta = [("control", control.encode(), 0o644), ("md5sums", md5.encode(), 0o644)]
    bad = policy(data, [])
    if bad:
        sys.exit("not built:\n  " + "\n  ".join(bad))
    deb = ar([("debian-binary", b"2.0\n"), ("control.tar.gz", tarball(meta, "gz")),
              ("data.tar.xz", tarball(data, "xz"))])
    os.makedirs(os.path.join(HERE, "dist"), exist_ok=True)
    out = os.path.join(HERE, "dist", f"{PKG}_{ver}_arm64.deb")
    with open(out, "wb") as f:
        f.write(deb)
    print(f"{out}\n{len(deb)} bytes, {len(data)} files, sha256 {hashlib.sha256(deb).hexdigest()}")


if __name__ == "__main__":
    main()
