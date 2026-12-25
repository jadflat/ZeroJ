# zjchip

A small separate program that ZeroJ runs to play chip music: VGM and VGZ
(through libvgm), C64 SID (through libsidplayfp) and MIDI (through TinySoundFont). It writes raw
16-bit stereo 44.1 kHz PCM to stdout, which ZeroJ feeds to ffmpeg.

    zjchip info <file|-> [--type vgm|sid|mid]   -> {"duration":s,"title":..,"artist":..}
    zjchip pcm  <file|-> [--type vgm|sid|mid] [--sf2 FILE]   -> s16le stereo 44100 on stdout

VGM loops twice, then fades over 8 s. SID length comes from HVSC
`Songlengths.md5` when it is found above the file; otherwise it is 3 minutes.

MIDI (.mid, .midi, .kar) plays to its last event plus 2 s, through a General
MIDI SoundFont: `--sf2`, else `$ZJCHIP_SF2`, else `/usr/share/sounds/sf2/`
(Debian's `timgm6mb-soundfont`, which the package recommends; a system file over
32 MB is skipped, as its samples would take twice that in memory). No SoundFont is bundled.

Build: `python tools/build_zjchip.py --zig <zig> --target pi|win`.

## Licence

zjchip is distributed under the **GNU GPL version 2** (see
`libsidplayfp-COPYING`). It is a separate program from ZeroJ, which stays
under its own MIT licence; ZeroJ only runs it and reads its output.

| Part | Version | Licence |
|---|---|---|
| libvgm (ValleyBell) | git faa326b | per core: BSD-3-Clause, GPL-2.0, LGPL-2.1, MIT |
| libsidplayfp | 3.2.0 | GPL-2.0-or-later |
| zlib | 1.4.0.1 (git 3a4e515) | zlib licence (`zlib-LICENSE`) |
| TinySoundFont (tsf.h, tml.h) | git a3621a1 | MIT (`TinySoundFont-LICENSE`) |
| zjchip.cpp | ZeroJ | GPL-2.0-or-later |

Source for all of it is in `src/zjchip/` of the ZeroJ repository.
