#!/usr/bin/env python3
# 0.8.116: zjchip (VGM/VGZ/SID) and its use in djanalyze. Needs bin/zjchip(.exe) (tools/build_zjchip.py) and the
# sample files under ZJCHIP_SAMPLES (default M:/MegaVGMDrive); skips when they are not there.
import os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "src", "app"))
import djanalyze as A  # noqa: E402

BASE = os.environ.get("ZJCHIP_SAMPLES", "M:/MegaVGMDrive")
CASES = [   # path, duration (s), title
    ("Arcade/Cobra-Command_(Arcade)/02 Demo.vgm", 25.848, "Demo (Cobra-Command)"),
    ("Computers/Atari/5th_Gear_(Atari_ST)/01 Title.vgm", 788.261, None),
    ("Columns (MSX, FM)/Columns (FM) - 01 - Filthy.vgm", 19.428, None),
    ("Arcade/U.S._Classic_(Seta_1)/03 Hole in One.vgz", 4.837, "Hole in One (U.S. Classic)"),
    ("Arcade/SegaSys/Thunder_Blade_(Sega_X)/09 Thunder Blade (3D Thunder Blade Version).vgz", 481.558, None),
    ("SID/C64Music/MUSICIANS/H/Hubbard_Rob/Commando.sid", 235.594, "Commando"),
]


def main():
    exe = A.zjchip_bin()
    if not os.path.isfile(exe) or not os.path.isdir(BASE):
        print("SKIP zjchip_test: no zjchip binary or no samples at", BASE)
        return 0
    bad = []
    for rel, want, title in CASES:
        f = os.path.join(BASE, rel)
        dur, t, _ = A.probe(f)
        if abs(dur - want) > 0.01 or (title and t != title):
            bad.append(f"{rel}: info {dur} {t!r}")
            continue
        pcm = subprocess.run([exe, "pcm", f], capture_output=True).stdout
        if len(pcm) % 4 or abs(len(pcm) / 4 - want * 44100) > 45:     # info prints to 1 ms
            bad.append(f"{rel}: {len(pcm)} bytes for {want} s")
        import numpy as np
        a = np.frombuffer(pcm, np.int16)
        if not len(a) or np.abs(a).max() < 32768 * 10 ** (-30 / 20):
            bad.append(f"{rel}: silent")
        if rel.endswith(".vgz"):     # stdin gives the same bytes
            with open(f, "rb") as fh:
                p2 = subprocess.run([exe, "pcm", "-", "--type", "vgm"], stdin=fh, capture_output=True).stdout
            if p2 != pcm:
                bad.append(f"{rel}: stdin differs")
    with tempfile.TemporaryDirectory() as c:
        for rel, want, title in (CASES[0], CASES[5]):
            d = A.load(A.analyse(os.path.join(BASE, rel), c))
            if not (60 <= d["bpm"] <= 200 and len(d["wave"]) >= int(want * 100) - 2 and d["title"] == title):
                bad.append(f"{rel}: analyse bpm {d['bpm']} wave {len(d['wave'])} {d['title']!r}")
    if bad:
        print("FAIL zjchip_test")
        for b in bad:
            print("  ", b)
        return 1
    print(f"OK zjchip_test: {len(CASES)} files, analyse on a VGM and a SID")
    return 0


if __name__ == "__main__":
    sys.exit(main())
