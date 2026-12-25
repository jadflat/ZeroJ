# ZeroJ

A two-deck DJ app for the M5Stack Cardputer Zero.

![ZeroJ start-up](docs/splash.gif)

<p align="center"><img src="docs/zeroj-photo.jpg" alt="ZeroJ running on a Cardputer Zero, with DJ headphones"></p>

<p align="center"><img src="docs/twin-view.png" alt="ZeroJ Twin CDJ view: two decks, waveforms and the mixer"><br><sub>Twin CDJ view, the main view: two decks side by side during an auto mix</sub></p>

**Status:** stable releases on GitHub (see [Releases](../../releases)); not yet in the Cardputer Zero App Store.

## Features

| | |
|---|---|
| **Decks** | Two decks with waveforms, beat grids, BPM, sync, cue, loops and four hot cues each |
| **Mixer** | Three-band EQ with kills, filter, volume and gain per deck, crossfader, auto mix with presets |
| **Sound** | 20-band master equaliser with ten presets and your own curve, speaker tone, compressor |
| **Tempo** | Pitch step of 0.02, 0.05 or 0.1 % per tap; tempo range in the menu |
| **Headphones** | Headphones can be used via the 3.5mm line out jack, USB/C to 3.5mm sound device or Bluetooth headphones. |
| **Outputs** | Master to a Bluetooth speaker, the built-in speaker or the jack; optional HDMI view |
| **Music** | mp3, flac, wav and m4a, Amiga modules (MOD, XM, IT, S3M), plus chip music (VGM, VGZ, S98, GYM, C64 SID, SNES SPC, and NSF/NSFE, KSS, GBS, HES, AY, SAP rips, each shown as a folder of its tunes) and MIDI from the card, more folders, a USB drive or one or more NAS shares (drives and shares are only read); a first-start welcome sets up the music locations and the sound output |
| **Rekordbox** | Cue points are read from Rekordbox USB drives |
| **Recording** | The mix to WAV, or screen and mix to MP4 |
| **Keys** | Mixer keys can be remapped; a USB or Bluetooth keyboard works too |
| **Controllers** | Plug-and-play Pioneer DDJ-SB2: decks, mixer, pads, 50 FX and its sound card for master and headphone cue. Any class-compliant USB MIDI DJ controller can be taught in menu **Controller** ([details](#dj-controller-pioneer-ddj-sb2)) |

It runs as the normal user: no root service, no admin rules, no install scripts. Settings (gains,
levels, equaliser, pitch step) are saved.

## Screenshots

<p align="center"><img src="docs/demo.gif" alt="Two decks playing: loops set, shortened and released" width="640"><br><sub>Loops on both decks</sub></p>

<table>
<tr><td align="center"><img src="docs/twin-cues.png" alt="Twin CDJ view with loops and hot cues" width="420"><br><sub>Twin CDJ view with loops and hot cues</sub></td><td align="center"><img src="docs/library.png" alt="Library" width="420"><br><sub>Library</sub></td></tr>
<tr><td align="center"><img src="docs/menu.png" alt="Menu" width="420"><br><sub>Menu</sub></td><td align="center"><img src="docs/equaliser.png" alt="20-band equaliser" width="420"><br><sub>20-band equaliser</sub></td></tr>
<tr><td align="center"><img src="docs/compressor.png" alt="Compressor on the Punchy preset" width="420"><br><sub>Compressor on the Punchy preset</sub></td><td align="center"><img src="docs/bluetooth.png" alt="Bluetooth audio" width="420"><br><sub>Bluetooth audio</sub></td></tr>
<tr><td align="center"><img src="docs/recordings.png" alt="Recordings" width="420"><br><sub>Recordings</sub></td></tr>
</table>

<p align="center"><img src="docs/waveform-colours.png" alt="Some of the 36 waveform colour sets" width="860"><br><sub>Some of the 36 waveform colour sets (menu <b>Display &gt; Waveform colours</b>)</sub></p>

## You need

- A Cardputer Zero with its standard system (Debian 13, 64-bit) and app launcher.
- A speaker for the master: Bluetooth, the built-in speaker or the jack.
- Optional: USB headphones or a USB sound card (headphone cue), an HDMI monitor, a USB drive or a
  NAS with your music.

## Install on your Cardputer Zero

1. **Download** the newest `cz-dj_<version>_arm64.deb` from the [Releases](../../releases) page.
2. **Copy it to the device**, either way:
   - From a PC on the same network: `scp cz-dj_<version>_arm64.deb USER@DEVICE:~/`
     (your login name and the device's name or address).
   - On a USB drive: copy the file to the drive, plug it into the device and copy it to your home
     folder.
3. **Install** in a terminal on the device, in the folder that holds the file:

   ```
   sudo apt install ./cz-dj_<version>_arm64.deb
   ```

   Use `apt`, not `dpkg`: apt also installs anything the package needs.
4. **Open ZeroJ** from the launcher.

On the first start the app writes `~/.config/wireplumber/wireplumber.conf.d/60-cz-dj.conf` and
restarts your sound session once. It lets Bluetooth audio work outside a login session and stops the
sound system moving streams between outputs by itself. These two settings apply to all your sound,
not only ZeroJ.

**Update:** install the newer `.deb` the same way (step 3). Your settings stay.

**Remove:**

Before uninstalling, open Menu > Outputs > Remove sound settings (or run: cz-dj --remove-settings)

1. Take the sound settings out again (deletes the WirePlumber files and restarts the sound session):

   ```
   cz-dj --remove-settings
   ```

   If ZeroJ is already removed, do it by hand:

   ```
   rm ~/.config/wireplumber/wireplumber.conf.d/60-cz-dj.conf
   systemctl --user restart wireplumber
   ```
2. Remove the app:

   ```
   sudo apt remove cz-dj
   ```

Your settings (`~/.config/cardputerzero/czdj.json`), `~/djmusic` and `~/djmix` stay; delete them
yourself if you want them gone.

## Quick start

1. **Add music.** Copy tracks into `~/djmusic`, plug in a USB drive, or set up a share in menu
   **Network**.
2. **Load.** **tab** opens the library. **f** / **x** choose a track, **z** loads it to deck A,
   **c** to deck B.
3. **Play.** **w** plays deck A, **o** deck B. **q** / **p** are cue.
4. **Listen ahead.** **1** / **2** put deck A / B in the headphones, **3** the master.
5. **Match.** **e** / **i** sync a deck. Tempo: **a** / **s** (A), **l** / **OK** (B).
6. **Mix.** Hold **v** / **b** to move the crossfader, **c** centres it, or press **space** for an
   auto mix to the other deck.
7. **Record.** Menu **Record mix** (WAV) or **Record video** (MP4); choose it again to stop. Files go
   to `~/djmix`, shown as **Recordings** in the library.

**esc** opens the menu (twice from the library). **Keys help** in the menu lists every key:
up/down choose, left/right change page, esc goes back.

## Keys on the mix screen

<img src="docs/keyboard.png" alt="Keyboard map of the mix screen, on the unit">

<img src="docs/keyboard-grid.png" alt="Keyboard map of the mix screen">

Pairs like **q / p** are deck A / deck B.

| Deck A | Deck B | Does |
|---|---|---|
| q | p | Cue: playing, back to the cue; paused, set it; at the cue, hold to preview |
| w | o | Play / pause |
| e | i | Sync on / off |
| a s | l OK | Tempo down / up |
| d f g | h j k | EQ low / mid / high: tap to select, double-tap to kill |
| r | u | Filter: tap to select, double-tap to centre |
| t | y | Volume: tap to select |
| z x | n m | Nudge back / forward (hold); paused: step, hold to search; with shift: wind |
| 5 | 6 | Loop on / off |
| shift+1-4 | shift+7-0 | Hot cues A-D: empty sets it, tap jumps, hold 2 s clears |
| 8 | 9 | Gain (double-tap: -3 dB) |

| Key | Does |
|---|---|
| del / 0 | Change the selected control up / down; a running loop: double / halve |
| v / b | Crossfader left / right (hold); with shift: fully to deck A / B |
| c | Crossfader to the centre |
| space | Auto mix to the other deck; again: stop |
| 1 / 2 / 3 | Headphone cue: deck A / deck B / master |
| 4, - / = | Headphone volume |
| 7 | Master level |
| ctrl | Bluetooth volume |
| alt | Waveform zoom |
| tab | Library |
| esc | Menu |

Menu **Remap keys** changes the mixer keys. Menu **Mixing > Pitch step** sets the tempo step,
**Mixing > Auto mix** the auto mix presets, **Sound > Equaliser** the 20-band equaliser.

Menu **Display > Artist colour / Track colour / CDJ colour** sets each of those colours on its
own (Default follows the colour scheme).

Menu **Outputs > Audio outputs** keeps Master and Phones on the output you choose, and each
Bluetooth output on the radio you choose (**Master adaptor**, **Phones adaptor**: Internal or USB).
Menu **Bluetooth > Internal BT / USB BT** shows each radio On/Off (`*` preferred): enter uses one,
z/c switches it. If the preferred radio is not plugged in, the other one is used until it is back.

The time left on a track is shown as minutes:seconds:frames (75 frames a second).

## Help screens

Every key is explained in the app: menu **Keys help**, left/right to change page.

## DJ controller (Pioneer DDJ-SB2)

Plug a DDJ-SB2 into the USB port: ZeroJ finds it within a second. It works the decks, mixer and
pads, and its sound card: when it is plugged in, the master plays from the controller's MASTER out and
the phones from its headphone socket (its MASTER LEVEL and HEADPHONES LEVEL knobs set them). Unplug it
and the outputs chosen before come back. Menu **Controller > Controller sound** chooses this: **Auto**
(as above), **Manual** (the controller's Master and Phones are in **Audio outputs** to choose; nothing
switches by itself) or **Off** (the sound stays on the Cardputer).

| Control | Does |
|---|---|
| PLAY, CUE, SYNC | As on the keyboard |
| Jog side | Bend a playing deck; search a paused one |
| Jog top, touched | Bend harder; search a paused one |
| SHIFT + jog | Skip whole beats |
| TEMPO | Tempo (picks up once it reaches the deck's tempo) |
| Faders, TRIM, EQ, FILTER, crossfader | As on screen |
| Headphone CUE | That deck in the phones (SHIFT: the master in the phones) |
| Pads, HOT CUE mode | Set / jump to hot cues A-D; SHIFT + pad clears |
| Pads, AUTO or MANUAL LOOP mode | Loop on/off, half, double; SHIFT: back / forward 4 beats |
| BROWSE turn / press | Open the library, move, open a folder (SHIFT + press: leave the library) |
| SHIFT + BROWSE turn | Master level (the controller's MASTER LEVEL knob only works on its own outputs) |
| Push + turn BROWSE | Phones volume |
| Hold BROWSE | Leave the library |
| FX1 / FX2 buttons 1, 2, 3 | The effect set in menu **Controller** on deck A / B (press the lit one again: off) |
| FX1 / FX2 knob | The effect's volume: the bottom 5% is off, turned up more |
| SHIFT + FX1 / FX2 knob | The effect's own control (below); a new effect starts at its default |
| LOAD | Load the selected track on that deck |

The DDJ-SB2's FX buttons give 50 effects: filters, echoes and delays, reverb, roll/loop, crush, pitch, brake/backspin, noise, chorus, distortion, gate/compressor, formant and riser. Menu **Controller > FX button 1-3** sets the three defaults (JET, CRUSH, ALIEN); hold one FX button and press another on the same deck to choose any effect with BROWSE. SHIFT + the FX knob sets that effect's own control.

The sampler pads and the MASTER LEVEL, PHONES LEVEL and headphone MIX knobs are not used (they send
nothing to ZeroJ).

## Other controllers

Any class-compliant USB MIDI DJ controller can be taught. Plug it in, then menu **Controller**:

- **Set up controller**: ZeroJ asks for each control in turn (PLAY, CUE, SYNC, SHIFT, headphone CUE, jog,
  jog touch, volume, EQ, gain, tempo, filter, FX buttons and knob, hot cues, loop buttons for each deck;
  then crossfader, BROWSE, LOAD and master level). Press it, turn it clockwise, or move it all the way to the end the
  page names: that also tells ZeroJ which way it runs. If deck B sends deck A's numbers on another channel, the rest of
  deck B is filled in for you. c skips one the controller hasn't got (or keeps the job it has), x skips the whole part,
  z goes back, esc saves what was learned and stops.
- **Test controller**: shows what each control sends and the job it has. Nothing acts on this page.
- **Edit mapping**: enter learns one control again, z clears it, c turns a knob, fader or jog the
  other way. The top line forgets the controller (on a DDJ-SB2: back to its built-in map).

A learned controller does everything listed for the DDJ-SB2 above, and its buttons light where they
light from the same note. Its sound card is used as the DDJ-SB2's is: with 4 channels, master on 1/2
and phones on 3/4; with 2, the master only.

## Speaker and headphones

| Setup | How |
|---|---|
| Bluetooth speaker | Pairing mode on the speaker, then menu **Bluetooth > Bluetooth audio**: **On/Off** to on, **Scan**, choose the speaker, **Connect**. In **Devices**, `p` marks it preferred (`P`) |
| USB headphones or sound card | Plug it in. It gets the cue (keys 1, 2, 3) |
| One pair of headphones, no USB card | Headphones in the jack, menu **Headphones > Split cue**: **L cue / R master** or **L master / R cue** (each ear in mono); stays off while the master is on Bluetooth |
| Bluetooth master, jack cue | Menu **Outputs > Audio outputs**: set **Phones** to **Line Out**. Bluetooth is heard later than the jack |
| No Bluetooth sound | Menu **Bluetooth > Fix BT audio** (also in **Outputs**): BlueALSA off, devices unblocked, WirePlumber restarted. If it asks, type `sudo systemctl stop bluealsa bluealsa-aplay` in a terminal first |

The built-in speaker and the jack cannot play at the same time (a plug in the jack cuts the speaker
off).

## Recording

| Menu | Does |
|---|---|
| **Record mix** | The master to a WAV file; again: stop |
| **Record video** | Screen and mix to an MP4 file; again: stop |
| **Recording > Record start** | Start now, on play, or after a delay |

Saved files are in `~/djmix`, shown as **Recordings** in the library (**n** renames; **z** / **c** load
the WAV to a deck).

## If a USB drive is refused

Many systems let only an administrator mount a drive for an app started from the launcher. ZeroJ
never asks for your password; it shows the command to run. Each time, in a terminal:

```
sudo mount -o ro /dev/sda1 /mnt
```

(use the device name ZeroJ shows), then open the drive in the library. `sudo umount /mnt` clears it
after unplugging.

Or allow it permanently, once. This lets members of the `plugdev` group mount drives without a
password, from any app, not only ZeroJ. Paste into a terminal:

```
sudo tee /etc/polkit-1/rules.d/49-usb-mount.rules >/dev/null <<'EOF'
polkit.addRule(function(action, subject) {
    if (subject.isInGroup("plugdev") &&
        (action.id == "org.freedesktop.udisks2.filesystem-mount" ||
         action.id == "org.freedesktop.udisks2.filesystem-mount-other-seat")) {
        return polkit.Result.YES;
    }
});
EOF
```

To undo: `sudo rm /etc/polkit-1/rules.d/49-usb-mount.rules`

## Gaps in the sound

Menu **Performance**:

| Item | What it does |
|---|---|
| **Real-time** | Shows whether the sound thread has real-time priority. If "no", the app picks the biggest buffer, unless you have chosen one |
| **Safe buffer** | Bigger rides out longer stalls; the keys are heard a little later |
| **LAN / Wi-Fi / Bluetooth while DJ** | Switch a radio off while the app runs; it comes back when the app ends. "n/a": your system does not let a normal user switch it |

- Switching off the network you use to reach the device cuts that connection.
- If the app was ended by pulling the power, Wi-Fi may stay off: open ZeroJ and quit it, or turn it
  on in the system settings.
- Do not copy files to or from the device while mixing.
- Menu **Bluetooth > BT buffer**: a bigger value may ride out Bluetooth gaps. It takes effect after
  Bluetooth audio restarts (restart the device).

## Troubleshooting

- **No sound from the Bluetooth speaker:** Menu > Bluetooth > Bluetooth audio on, then Menu > Outputs > Fix BT audio. If that needs a password, ZeroJ shows the command to type in a terminal.
- **USB drive not shown:** see [If a USB drive is refused](#if-a-usb-drive-is-refused).
- **Crackles or gaps:** see [Gaps in the sound](#gaps-in-the-sound); Menu > Performance > Dropouts shows the last one.
- **Where things are:** music in `~/djmusic`, recordings in `~/djmix`, logs in `~/.cache/czdj/crash.log` and `dropouts.log` (each kept under 200 KB, with one older copy).
- **Before uninstalling:** Menu > Outputs > Remove sound settings (or `cz-dj --remove-settings`).
- **Help on the device:** Menu > Keys > Keys help; the first page is a quick start.

## Known issues

- **A USB drive may not mount for the app** on some systems; see above.

## Building from source

```
python3 -B build_deb.py --zig PATH_TO_ZIG
```

Plain Python plus [Zig](https://ziglang.org) for the seven aarch64 binaries (`libdjeng.so`, `libczhdmi.so`, `libczmix.so`, `libpwlock.so`, `fb_mirror`, `hvs_mirror`, `fbenc`); no dpkg needed. The package is written to `dist/`.

| Folder | Holds |
|---|---|
| `src/app` | The app (Python) |
| `src/native` | C sources: audio engine, HDMI output, screen drawing, HDMI mirror |
| `src/files` | Launcher entry, icon, README and copyright that go into the package |
| `listing` | App store text and pictures |
| `docs` | Pictures for this page |
| `tools` | Maintenance, test and benchmark scripts |
| `packaging` | Store manifest |
| `RELEASING.md` | Release checklist |

## Licence

MIT, see [LICENSE](LICENSE).

The chip-music decoder `zjchip` (VGM/VGZ/S98/GYM/SID/MIDI and the game-music-emu formats) is a separate program
under the GNU GPL v2, built from libvgm, libsidplayfp, TinySoundFont, game-music-emu, libkss, mt32emu and zlib; see [src/zjchip/README.md](src/zjchip/README.md). The
package installs its licences in `/usr/lib/cz-dj/zjchip-licences/`.
