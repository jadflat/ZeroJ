# zjchip

A small separate program that ZeroJ runs to play chip music: VGM, VGZ, S98 and GYM
(through libvgm), C64 SID (through libsidplayfp), MIDI (through TinySoundFont) and the
game rips SPC, NSF/NSFE, GBS, HES, AY and SAP (through game-music-emu) and MSX KSS, FM included
(through libkss). MIDI made for the Roland MT-32 plays on munt's mt32emu. It writes raw
16-bit stereo 44.1 kHz PCM to stdout, which ZeroJ feeds to ffmpeg.

    zjchip info  <file|-> [--type vgm|sid|mid|gme] [--track N --len S --fade S]   -> {"duration":s,"title":..,"artist":..}
    zjchip pcm   <file|-> [--type vgm|sid|mid|gme] [--sf2 FILE] [--synth auto|gm|mt32] [--track N --len S --fade S]   -> s16le stereo 44100 on stdout
    zjchip tunes <file>   -> {"tunes":[{"track","title","game","artist","duration"}..]} (game-music-emu files)

VGM loops twice, then fades over 8 s. SID length comes from HVSC
`Songlengths.md5` when it is found above the file; otherwise it is 3 minutes.

MIDI (.mid, .midi, .kar) plays to its last event plus 2 s, through a General
MIDI SoundFont: `--sf2`, else `$ZJCHIP_SF2`, else `/usr/share/sounds/sf2/`
(Debian's `timgm6mb-soundfont`, which the package recommends; a system file over
32 MB is skipped, as its samples would take twice that in memory). No SoundFont is bundled.

A game-music-emu tune (`--track`, from 0) plays for `--len` seconds (else the file's own
length, else 150 s) and fades over `--fade` seconds (else the file's, else 8 s). ZeroJ takes
the tune list, lengths and fades from the NEZplug `.m3u` files beside the rip when there are any.

Build: `python tools/build_zjchip.py --zig <zig> --target pi|win`.

## Licence

zjchip is distributed under the **GNU GPL version 2** (see
`libsidplayfp-COPYING`). It is a separate program from ZeroJ, which stays
under its own MIT licence; ZeroJ only runs it and reads its output.

| Part | Version | Licence |
|---|---|---|
| libvgm (ValleyBell; one ZeroJ change in player/vgmplayer.cpp: the OPL4 ROM area is always reserved) | git faa326b | per core: BSD-3-Clause, GPL-2.0, LGPL-2.1, MIT |
| libsidplayfp | 3.2.0 | GPL-2.0-or-later |
| zlib | 1.4.0.1 (git 3a4e515) | zlib licence (`zlib-LICENSE`) |
| TinySoundFont (tsf.h, tml.h; one ZeroJ change in tml.h: SysEx can be handed to the caller) | git a3621a1 | MIT (`TinySoundFont-LICENSE`) |
| game-music-emu (libgme; Ay, Gbs, Hes, Kss, Nsf/Nsfe, Sap, Spc emulators and emu2413) | git 579fc3b | LGPL-2.1-or-later (`game-music-emu-LICENSE`) |
| libkss (Mitsutaka Okazaki; kss-drivers left out) | git f773522 | ISC (`libkss-LICENSE.md`) |
| emu2149, emu2212, emu2413, emu76489, emu8950 (in libkss) | as libkss | MIT (`emu*-LICENSE`) |
| kmz80 (in libkss) | as libkss | public domain (`kmz80.txt`) |
| mt32emu (munt; the library only, config.h written for a static build) | 2.8.6 (git f5b968c) | LGPL-2.1-or-later (`mt32emu-COPYING.LESSER.txt`, `mt32emu-COPYING.txt`) |
| sha1 (in mt32emu, Micael Hildenborg) | as mt32emu | BSD-3-Clause (`mt32emu-sha1-LICENSE.txt`) |
| zjchip.cpp | ZeroJ | GPL-2.0-or-later |

Source for all of it is in `src/zjchip/` of the ZeroJ repository.

OPL4 (YMF278B) music that uses the MoonSound's built-in sounds needs Yamaha's `yrw801.rom`, which is not
included: put your own copy beside the music, in a folder above it, or in `~/.config/cardputerzero/roms`.

MT-32 music needs Roland's MT-32 or CM-32L ROMs, which are not included either: your own control and PCM ROM
in the same places, named as mt32-pi names them (`ctrl_mt32_1_07.rom` + `pcm_mt32.rom`, other
`ctrl_mt32_1_0x.rom`, `ctrl_cm32l_1_0x.rom` + `pcm_cm32l.rom`) or as Munt does (`MT32_CONTROL.ROM` +
`MT32_PCM.ROM`, `CM32L_CONTROL.ROM` + `CM32L_PCM.ROM`). With `--synth auto` (the default) a song plays on
the MT-32 when it sends Roland MT-32 SysEx and the ROMs are there, and on the SoundFont otherwise; ZeroJ's
Sound > MIDI synth can force either.
