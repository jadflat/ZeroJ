#!/usr/bin/env python3
# 0.8.116: zjchip (VGM/VGZ/SID) and its use in djanalyze. Needs bin/zjchip(.exe) (tools/build_zjchip.py) and the
# sample files under ZJCHIP_SAMPLES (default M:/MegaVGMDrive); skips when they are not there.
# 0.8.119: MIDI, from a file made here, with the SoundFont in ZJCHIP_SF2 (skipped when it is not set).
import os, struct, subprocess, sys, tempfile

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


def make_mid(path):
    """4 tracks at 120 bpm: name + tempo, piano, bass, drums on channel 10; 28 beats = 14 s"""
    def vl(n):
        b = [n & 0x7F]
        n >>= 7
        while n:
            b.insert(0, (n & 0x7F) | 0x80)
            n >>= 7
        return bytes(b)

    def trk(evs):
        d = b"".join(vl(dt) + e for dt, e in evs) + b"\x00\xFF\x2F\x00"
        return b"MTrk" + struct.pack(">I", len(d)) + d
    name = b"ZJ MIDI test"
    t0 = [(0, b"\xFF\x03" + bytes([len(name)]) + name), (0, b"\xFF\x51\x03\x07\xA1\x20")]
    mel = [(0, b"\xC0\x00")]
    for k in [60, 64, 67, 72, 67, 64, 60, 62, 65, 69, 74, 69, 65, 62] * 4:
        mel += [(0, bytes([0x90, k, 100])), (240, bytes([0x80, k, 0]))]
    bass = [(0, b"\xC1\x21")]
    for k in [36, 36, 41, 41, 43, 43, 36, 36] * 4:
        bass += [(0, bytes([0x91, k, 110])), (420, bytes([0x81, k, 0]))]
    dr = []
    for i in range(56):
        k = 36 if i % 2 == 0 else 38
        dr += [(0, bytes([0x99, k, 110])), (0, bytes([0x99, 42, 80])), (240, bytes([0x89, k, 0]))]
    with open(path, "wb") as f:
        f.write(b"MThd" + struct.pack(">IHHH", 6, 1, 4, 480) + trk(t0) + trk(mel) + trk(bass) + trk(dr))


def midi(exe, bad):
    """-> True when the MIDI part ran"""
    sf2 = os.environ.get("ZJCHIP_SF2", "")
    if not os.path.isfile(sf2):
        return False
    import numpy as np
    with tempfile.TemporaryDirectory() as td:
        f = os.path.join(td, "test.mid")
        make_mid(f)
        dur, t, _ = A.probe(f)
        if abs(dur - 16.0) > 0.01 or t != "ZJ MIDI test":
            bad.append(f"mid: info {dur} {t!r}")
        pcm = subprocess.run([exe, "pcm", f], capture_output=True).stdout
        a = np.frombuffer(pcm, np.int16)
        if len(pcm) != 16 * 44100 * 4:
            bad.append(f"mid: {len(pcm)} bytes for 16 s")
        elif np.abs(a).max() < 32768 * 10 ** (-20 / 20) or np.abs(a).max() >= 32767:
            bad.append(f"mid: peak {np.abs(a).max()}")
        with open(f, "rb") as fh:
            if subprocess.run([exe, "pcm", "-"], stdin=fh, capture_output=True).stdout != pcm:
                bad.append("mid: stdin differs")
        with tempfile.TemporaryDirectory() as c:
            d = A.load(A.analyse(f, c))
            if not (100 <= d["bpm"] <= 140 and len(d["wave"]) >= 1598 and d["title"] == "ZJ MIDI test"):
                bad.append(f"mid: analyse bpm {d['bpm']} wave {len(d['wave'])} {d['title']!r}")
        g = os.path.join(td, "notitle.mid")      # delta 16259 is written FF 03: not a track name
        trk = b"\xFF\x03\x80\x05\x40\x00\x90\x3C\x64\x00\x80\x3C\x00\x00\xFF\x2F\x00"
        with open(g, "wb") as fh:
            fh.write(b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + b"MTrk" + struct.pack(">I", len(trk)) + trk)
        r = subprocess.run([exe, "info", g], capture_output=True, text=True)
        if r.returncode or '"title": ""' not in r.stdout.replace('"title":""', '"title": ""'):
            bad.append(f"mid: delta passed for a title: {r.stdout!r}")
        env = dict(os.environ, ZJCHIP_SF2=os.path.join(td, "none.sf2"))
        r = subprocess.run([exe, "pcm", f], capture_output=True, env=env)
        if r.returncode != 6 or r.stdout:
            bad.append(f"mid: no SoundFont gave rc {r.returncode}")
        r = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "src", "app", "djanalyze.py"), f, td],
                           capture_output=True, text=True, env=env)
        if "SoundFont" not in (r.stdout + r.stderr):
            bad.append(f"mid: no SoundFont message: {(r.stdout + r.stderr)[-200:]!r}")
    return True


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
    mid = midi(exe, bad)
    if bad:
        print("FAIL zjchip_test")
        for b in bad:
            print("  ", b)
        return 1
    print(f"OK zjchip_test: {len(CASES)} files, analyse on a VGM and a SID" +
          (", MIDI" if mid else " (MIDI skipped: set ZJCHIP_SF2)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
