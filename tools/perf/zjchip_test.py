#!/usr/bin/env python3
# 0.8.116: zjchip (VGM/VGZ/SID) and its use in djanalyze. Needs bin/zjchip(.exe) (tools/build_zjchip.py) and the
# sample files under ZJCHIP_SAMPLES (default M:/MegaVGMDrive); skips when they are not there.
# 0.8.119: MIDI, from a file made here, with the SoundFont in ZJCHIP_SF2 (skipped when it is not set).
# 0.8.121: NEZplug m3u reading (always), and game-music-emu rips from the folder ZJCHIP_GME (skipped if not set).
# 0.8.122: KSS through libkss: an FM KSS sounds, a KSS lists only the slots that play.
# 0.8.123: the MT-32 (mt32emu) with the user's own ROMs from the folder ZJCHIP_MT32 (skipped if not set): a song
#          with Roland MT-32 SysEx plays on it with no SoundFont, a plain one stays General MIDI, --synth forces.
import json, os, struct, subprocess, sys, tempfile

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


def make_mid(path, mt32=False):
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
    if mt32:      # the MT-32's display: F0 41 10 16 12 (DT1) 20 00 00, text, checksum, F7
        body = bytes([0x20, 0, 0]) + b"ZeroJ MT-32 test".ljust(20)
        sx = bytes([0x41, 0x10, 0x16, 0x12]) + body + bytes([(128 - sum(body) % 128) % 128, 0xF7])
        t0.append((0, b"\xF0" + vl(len(sx)) + sx))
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


def mt32(exe, bad):
    """-> True when the MT-32 part ran (ZJCHIP_MT32: a folder with ctrl_mt32_1_07.rom and pcm_mt32.rom)"""
    roms = os.environ.get("ZJCHIP_MT32", "")
    names = ("ctrl_mt32_1_07.rom", "pcm_mt32.rom")
    if not all(os.path.isfile(os.path.join(roms, n)) for n in names):
        return False
    import numpy as np, shutil
    with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as t2:   # t2: no ROMs on its way up
        song, plain, lone = os.path.join(td, "mt.mid"), os.path.join(td, "gm.mid"), os.path.join(t2, "mt.mid")
        for n in names:
            shutil.copy(os.path.join(roms, n), td)
        make_mid(song, mt32=True)
        make_mid(plain)
        make_mid(lone, mt32=True)
        env = dict(os.environ, ZJCHIP_SF2=os.path.join(td, "none.sf2"), HOME=os.path.join(td, "home"))
        run = lambda *a: subprocess.run([exe, "pcm", *a], capture_output=True, env=env)
        r = run(song)
        a = np.frombuffer(r.stdout, np.int16)
        if r.returncode or len(r.stdout) != 16 * 44100 * 4:
            bad.append(f"mt32: rc {r.returncode}, {len(r.stdout)} bytes for 16 s")
        elif not 32768 * 10 ** (-30 / 20) <= np.abs(a).max() < 32767:
            bad.append(f"mt32: peak {np.abs(a).max()}")
        elif b"ZeroJ" in r.stdout or r.stdout != run(song).stdout:
            bad.append("mt32: output not clean or not repeatable")
        if run(plain).returncode != 6:            # plain GM: the SoundFont (none here), not the MT-32
            bad.append("mt32: a plain GM song went to the MT-32")
        r = run(plain, "--synth", "mt32")
        if r.returncode or len(r.stdout) != 16 * 44100 * 4:
            bad.append(f"mt32: --synth mt32 rc {r.returncode}")
        if run(song, "--synth", "gm").returncode != 6:
            bad.append("mt32: --synth gm still used the MT-32")
        if run(lone).returncode != 6:             # no ROMs: falls back to the SoundFont
            bad.append("mt32: no ROMs did not fall back")
        os.environ["CZDJ_MIDI_SYNTH"] = "mt32"
        try:
            if A.chip_cmd(plain)[-2:] != ["--synth", "mt32"] or "--synth" in A.chip_cmd(song.replace(".mid", ".vgm")):
                bad.append(f"mt32: chip_cmd {A.chip_cmd(plain)}")
        finally:
            del os.environ["CZDJ_MIDI_SYNTH"]
        if "--synth" in A.chip_cmd(plain):
            bad.append("mt32: chip_cmd passes --synth on Auto")
    return True


def m3u(bad):
    """0.8.121: NEZplug m3u reading (needs no binary): numbering per format, hex, escapes, Shift-JIS, merging"""
    with tempfile.TemporaryDirectory() as d:
        def put(n, b):
            with open(os.path.join(d, n), "wb") as f:
                f.write(b)
        put("a.kss", b"x")
        put("a.nsf", b"x")
        put("album.m3u", b"# @TITLE G\n# @COMPOSER Comp A\na.kss::KSS,0,One - Bob\\, Al - Game - (c)1991,1:29,,10\n"
            b"a.kss::KSS,$0A,Ten,45,,5\nother.kss::KSS,3,Nope,1:00,,1\n")
        put("01.m3u", b"a.kss::KSS,0,One,,,\n")
        put("02.m3u", b"a.kss::KSS,2,\x83\x5e\x83\x43\x83\x67\x83\x8b,2:00,,3\n")      # Shift-JIS katakana
        put("n.m3u", b"a.nsf::NSF,1,First,0:30,,2\na.nsf::NSF,3,Third,1:00:00,,4\n")
        k = A.m3u_tunes(os.path.join(d, "a.kss"))
        want = [(0, "One", "Bob, Al", 89.0, 10.0), (10, "Ten", "Comp A", 45.0, 5.0), (2, "\u30bf\u30a4\u30c8\u30eb", "", 120.0, 3.0)]
        got = [(t["track"], t["title"], t["artist"], t["len"], t["fade"]) for t in k]
        if got != want:
            bad.append(f"m3u kss: {got}")
        n = [(t["track"], t["len"]) for t in A.m3u_tunes(os.path.join(d, "a.nsf"))]
        if n != [(0, 30.0), (2, 3600.0)]:
            bad.append(f"m3u nsf: {n}")
        st = A.tune_stubs(os.path.join(d, "a.kss"), os.path.join(d, "c"))
        names = list(st)
        if names != ["01 One", "02 Ten", "03 \u30bf\u30a4\u30c8\u30eb"]:
            bad.append(f"stubs: {names}")
        else:
            p = st["02 Ten"]
            m = os.stat(p).st_mtime_ns
            A.tune_stubs(os.path.join(d, "a.kss"), os.path.join(d, "c"))
            a = A.chip_cmd(p)
            if os.stat(p).st_mtime_ns != m or a[1:] != ["--type", "gme", "--track", "10", "--len", "45.000",
                                                        "--fade", "5.000"]:
                bad.append(f"stub rewritten or args {a}")


def gme(exe, bad):
    """0.8.121: the game-music-emu formats, from real rips in ZJCHIP_GME (skipped when it is not set)"""
    g = os.environ.get("ZJCHIP_GME")
    if not g or not os.path.isdir(g):
        return 0
    n = 0
    for f in sorted(os.listdir(g)):
        p = os.path.join(g, f)
        if A.chip_type(p) != "gme":
            continue
        try:
            t = json.loads(subprocess.run([exe, "tunes", p], capture_output=True, text=True).stdout)["tunes"]
        except (ValueError, KeyError):
            t = []
        if not t:
            bad.append(f"{f}: no tunes")
            continue
        kss = f.lower().endswith(".kss")
        if kss and len(t) >= 256:                 # 0.8.122: the empty slots of a KSS are left out
            bad.append(f"{f}: {len(t)} tunes listed, the empty slots too")
        import numpy as np
        loud = False                              # 0.8.122: every rip plays (was SPC only); a rip's first
        for tune in t[:3]:                        # tune may be a silent one (HES track 0): one of three
            pcm = subprocess.run([exe, "pcm", p, "--track", str(tune["track"]), "--len", "10", "--fade", "2"],
                                 capture_output=True).stdout
            if len(pcm) != 12 * 44100 * 4:
                bad.append(f"{f}: {len(pcm)} bytes for 12 s (tune {tune['track']})")
                break
            if np.abs(np.frombuffer(pcm, np.int16)).max() >= 32768 * 10 ** (-40 / 20):
                loud = True
                break
        else:
            bad.append(f"{f}: silent")
        if kss:                                   # 0.8.122: libkss plays MSX FM (gme gave silence)
            pf = subprocess.run([exe, "pcm", p, "--track", "17", "--len", "4", "--fade", "0"], capture_output=True).stdout
            if "Aleste 2" in f and np.abs(np.frombuffer(pf, np.int16)).max() < 32768 * 10 ** (-40 / 20):
                bad.append(f"{f}: the FM (OPLL) tune 17 is silent")
        n += 1
    return n


def main():
    exe = A.zjchip_bin()
    bad = []
    m3u(bad)
    if not os.path.isfile(exe) or not os.path.isdir(BASE):
        if bad:
            print("FAIL zjchip_test", *bad, sep="\n  ")
            return 1
        print("SKIP zjchip_test: m3u reading OK; no zjchip binary or no samples at", BASE)
        return 0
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
    mt = mt32(exe, bad)
    ng = gme(exe, bad)
    if bad:
        print("FAIL zjchip_test")
        for b in bad:
            print("  ", b)
        return 1
    print(f"OK zjchip_test: {len(CASES)} files, analyse on a VGM and a SID" +
          (", MIDI" if mid else " (MIDI skipped: set ZJCHIP_SF2)") +
          (", MT-32" if mt else " (MT-32 skipped: set ZJCHIP_MT32)") +
          (f", {ng} game-music-emu rips" if ng else " (game rips skipped: set ZJCHIP_GME)") + ", m3u reading")
    return 0


if __name__ == "__main__":
    sys.exit(main())
