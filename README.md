# ZeroJ 0.6.26

A two-deck DJ app for the M5Stack Cardputer Zero.

<p align="center"><img src="docs/twin-view.png" alt="ZeroJ Twin CDJ view: two decks, waveforms and the mixer"><br><sub>Twin CDJ view, the main view: two decks side by side during an auto mix</sub></p>

> **Status: pre-release (store edition).** This package has been tested on a PC and on a Cardputer Zero.

## Features

| | |
|---|---|
| **Decks** | Two decks with waveforms, beat grids, BPM, sync, cue, loops and four hot cues each |
| **Mixer** | Three-band EQ with kills, filter, volume and gain per deck, crossfader, auto mix with presets |
| **Sound** | 20-band master equaliser with ten presets and your own curve, speaker tone, compressor |
| **Tempo** | Pitch step of 0.02, 0.05 or 0.1 % per tap; tempo range in the menu |
| **Headphones** | Headphones can be used via the 3.5mm line out jack, USB/C to 3.5mm sound device or Bluetooth headphones. |
| **Outputs** | Master to a Bluetooth speaker, the built-in speaker or the jack; optional HDMI view |
| **Music** | mp3, flac, wav and m4a from the card, a USB drive or a NAS share (drives and shares are only read) |
| **Rekordbox** | Cue points are read from Rekordbox USB drives |
| **Recording** | The mix to WAV, or screen and mix to MP4 |
| **Keys** | Mixer keys can be remapped; a USB or Bluetooth keyboard works too |

It runs as the normal user: no root service, no admin rules, no install scripts. Settings (gains,
levels, equaliser, pitch step, view) are saved.

## Screenshots

<table>
<tr><td align="center"><img src="docs/twin-cues.png" alt="Twin CDJ view with loops and hot cues" width="420"><br><sub>Twin CDJ view with loops and hot cues</sub></td><td align="center"><img src="docs/mix-cues.png" alt="Controller view with loops and hot cues" width="420"><br><sub>Controller view with loops and hot cues</sub></td></tr>
<tr><td align="center"><img src="docs/mix.png" alt="Controller view during an auto mix" width="420"><br><sub>Controller view during an auto mix</sub></td><td align="center"><img src="docs/library.png" alt="Library" width="420"><br><sub>Library</sub></td></tr>
<tr><td align="center"><img src="docs/recordings.png" alt="Recordings" width="420"><br><sub>Recordings</sub></td><td align="center"><img src="docs/menu.png" alt="Menu" width="420"><br><sub>Menu</sub></td></tr>
<tr><td align="center"><img src="docs/equaliser.png" alt="20-band equaliser" width="420"><br><sub>20-band equaliser</sub></td><td align="center"><img src="docs/bluetooth.png" alt="Bluetooth audio" width="420"><br><sub>Bluetooth audio</sub></td></tr>
</table>

## You need

- A Cardputer Zero with its standard system (Debian 13, 64-bit) and app launcher.
- A speaker for the master: Bluetooth, the built-in speaker or the jack.
- Optional: USB headphones or a USB sound card (headphone cue), an HDMI monitor, a USB drive or a
  NAS with your music.

## Install on your Cardputer Zero

1. **Download** `cz-dj_0.6.26_arm64.deb` from the [Releases](../../releases) page.
2. **Copy it to the device**, either way:
   - From a PC on the same network: `scp cz-dj_0.6.26_arm64.deb USER@DEVICE:~/`
     (your login name and the device's name or address).
   - On a USB drive: copy the file to the drive, plug it into the device and copy it to your home
     folder.
3. **Install** in a terminal on the device, in the folder that holds the file:

   ```
   sudo apt install ./cz-dj_0.6.26_arm64.deb
   ```

   Use `apt`, not `dpkg`: apt also installs anything the package needs.
4. **Open ZeroJ** from the launcher.

On the first start the app writes `~/.config/wireplumber/wireplumber.conf.d/60-cz-dj.conf` and
restarts your sound session once. It lets Bluetooth audio work outside a login session and stops the
sound system moving streams between outputs by itself. These two settings apply to all your sound,
not only ZeroJ.

**Update:** install the newer `.deb` the same way (step 3). Your settings stay.

**Remove:**

1. Take the sound settings out again (deletes the WirePlumber file and restarts the sound session):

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

The time left on a track is shown as minutes:seconds:frames (75 frames a second).

## Help screens

The same pages are in the app: menu **Keys help**, left/right to change page. Long pages
scroll; the second picture shows the end.

<table>
<tr><td align="center"><img src="docs/help-1.png" alt="Decks A / B" width="420"><br><sub>Decks A / B</sub></td><td align="center"><img src="docs/help-1-end.png" alt="Decks A / B (end)" width="420"><br><sub>Decks A / B (end)</sub></td></tr>
<tr><td align="center"><img src="docs/help-2.png" alt="Nudge, search" width="420"><br><sub>Nudge, search</sub></td><td align="center"><img src="docs/help-3.png" alt="Mixer" width="420"><br><sub>Mixer</sub></td></tr>
<tr><td align="center"><img src="docs/help-4.png" alt="Crossfader, phones" width="420"><br><sub>Crossfader, phones</sub></td><td align="center"><img src="docs/help-4-end.png" alt="Crossfader, phones (end)" width="420"><br><sub>Crossfader, phones (end)</sub></td></tr>
<tr><td align="center"><img src="docs/help-5.png" alt="Library" width="420"><br><sub>Library</sub></td><td align="center"><img src="docs/help-5-end.png" alt="Library (end)" width="420"><br><sub>Library (end)</sub></td></tr>
<tr><td align="center"><img src="docs/help-6.png" alt="Recording" width="420"><br><sub>Recording</sub></td><td align="center"><img src="docs/help-6-end.png" alt="Recording (end)" width="420"><br><sub>Recording (end)</sub></td></tr>
<tr><td align="center"><img src="docs/help-7.png" alt="Menu" width="420"><br><sub>Menu</sub></td><td align="center"><img src="docs/help-7-end.png" alt="Menu (end)" width="420"><br><sub>Menu (end)</sub></td></tr>
<tr><td align="center"><img src="docs/help-8.png" alt="USB drives" width="420"><br><sub>USB drives</sub></td></tr>
</table>

## Speaker and headphones

| Setup | How |
|---|---|
| Bluetooth speaker | Pairing mode on the speaker, then menu **Bluetooth > Bluetooth audio**: **On/Off** to on, **Scan**, choose the speaker, **Connect** |
| USB headphones or sound card | Plug it in. It gets the cue (keys 1, 2, 3) |
| One pair of headphones, no USB card | Headphones in the jack, menu **Headphones > Split cue**: **L cue / R master** or **L master / R cue** (each ear in mono); stays off while the master is on Bluetooth |
| Bluetooth master, jack cue | Menu **Outputs > Audio outputs**: set **Phones** to **Line Out**. Bluetooth is heard later than the jack |

The built-in speaker and the jack cannot play at the same time (a plug in the jack cuts the speaker
off).

<table>
<tr><td align="center"><img src="docs/headphones.png" alt="Headphones > Split cue" width="420"><br><sub>Headphones > Split cue</sub></td></tr>
</table>

## Recording

| Menu | Does |
|---|---|
| **Record mix** | The master to a WAV file; again: stop |
| **Record video** | Screen and mix to an MP4 file; again: stop |
| **Recording > Record start** | Start now, on play, or after a delay |

Saved files are in `~/djmix`, shown as **Recordings** in the library (**n** renames; **z** / **c** load
the WAV to a deck). Video playback is off for now.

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

## Known issues

- **Video playback is off.** Playing a recording's video in the app is disabled: a 1080p clip over HDMI once
  froze the device (cause not found). Copy the MP4 to a PC to watch it. Recording is unchanged.
- **Record video at 1080p over HDMI is heavy.** The sound may gap. If it does, record only the mix (**Record mix**, WAV).
- **Two Bluetooth outputs at once** (speaker and headphones) dropped often in testing. Two Bluetooth adapters
  (internal and USB) are not used at once: the app uses one at a time, the USB one if it is plugged in. Use
  one Bluetooth output and one wired.
- **Bluetooth is heard later than the jack.** Keep that in mind when the master is on Bluetooth and the cue on the jack.
- **A USB drive may not mount for the app** on some systems; see above.
- **Sound settings are system-wide.** The first start writes a WirePlumber file that applies to all your sound
  (see Install; `cz-dj --remove-settings` undoes it).

## Building from source

```
python3 -B build_deb.py --zig PATH_TO_ZIG
```

Plain Python plus [Zig](https://ziglang.org) for the four aarch64 binaries; no dpkg needed. The package
is written to `dist/`.

| Folder | Holds |
|---|---|
| `src/app` | The app (Python) |
| `src/native` | C sources: audio engine, HDMI output, screen drawing, HDMI mirror |
| `src/files` | Launcher entry, icon, README and copyright that go into the package |
| `listing` | App store text and pictures |
| `docs` | Pictures for this page |

## Licence

MIT, see [LICENSE](LICENSE).
