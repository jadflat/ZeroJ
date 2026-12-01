# ZeroJ 0.6.5 (store edition)

A two-deck DJ app for the M5Stack Cardputer Zero. It runs as the normal user: no root service,
no admin rules, no install scripts.

## You need

- A Cardputer Zero with its standard system (Debian 13, 64-bit) and app launcher.
- A speaker for the main output: Bluetooth, or the built-in speaker or jack.
- Optional: USB headphones or a USB sound card (headphone cue), an HDMI monitor,
  a USB drive or a NAS with your music.

Open **ZeroJ** from the launcher.

On the first start the app writes `~/.config/wireplumber/wireplumber.conf.d/60-cz-dj.conf` and
restarts your sound session once. It lets Bluetooth audio work outside a login session and stops
the sound system moving streams between outputs by itself. These two settings apply to all your
sound, not only ZeroJ.

## First steps

Press **esc** for the menu (twice from the library). **Keys help** lists the keys: up/down
choose, left/right change page, esc goes back.

**Music.** Copy mp3, flac, wav or m4a files into `~/djmusic`, plug in a USB drive (only read,
never written), or set up a NAS or PC share in menu **Network** (only read).

**tab** opens the library; **z** / **c** load a track to deck A / B.

**Speaker.** Put it in pairing mode, then menu **Bluetooth > Bluetooth audio**: **On/Off** to on,
**Scan**, choose the speaker, **Connect**.

**Headphones.** Plug in the USB sound card. It gets the cue (keys 1, 2, 3).

**Without a USB sound card.** Plug headphones into the jack and choose menu
**Headphones > Split cue** (**L cue / R master** or **L master / R cue**): one ear gets the cue, the
other the master, each in mono. Or, with the main output on a Bluetooth speaker, set **Phones** to
**Line Out** in menu **Outputs > Audio outputs**; Bluetooth is heard later than the jack. The
internal speaker and the jack cannot play at the same time (a plug in the jack cuts the speaker off).

**Bluetooth with two radios.** With a USB Bluetooth adaptor plugged in, **Audio outputs** has
**Master adaptor** and **Phones adaptor** (Auto, USB, Internal). **Enter** pairs on the chosen one
when needed. Two Bluetooth outputs at once can drop out; one on Bluetooth and one wired is safer.

## Mixing

- **w** / **o** play or pause deck A / B, **q** / **p** cue, **e** / **i** sync on or off.
- Tempo down / up: **a** / **s** (deck A), **l** / **OK** (deck B). The step per tap is in menu
  **Mixing > Pitch step** (0.02, 0.05 or 0.1 %).
- **5** / **6** loop on or off; **del** / **0** double or halve a running loop.
- Hot cues A-D: **shift+1-4** (deck A), **shift+7-0** (deck B). Set an empty one, tap to jump,
  hold 2 s to clear.
- **v** / **b** move the crossfader, **c** centres it. **space** starts or stops auto mix; its
  presets are in menu **Mixing > Auto mix**.
- Menu **Sound > Equaliser**: 20 bands with presets.
- Menu **Remap keys** changes the mixer keys. A USB or Bluetooth keyboard can be used too.

The time left on a track is shown as minutes:seconds:frames (75 frames a second). Settings such as
gains, levels, equaliser, pitch step and screen view are saved.

## Recording

Menu **Record mix** saves the mix as a WAV file; **Record video** saves screen and mix as MP4.
Choose it again to stop. Menu **Recording > Record start** sets when it starts: now, on play, or
after a delay. Saved files are in `~/djmix`, shown as **Recordings** in the library.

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

- **Real-time** shows whether the sound thread has real-time priority. If it says "no", the app
  picks the biggest buffer, unless you have chosen one.
- **Safe buffer**: bigger rides out longer stalls; the keys are heard a little later.
- **LAN / Wi-Fi / Bluetooth while DJ**: switch a radio off while the app runs. It comes back when
  the app ends. "n/a" means your system does not let a normal user switch it. Switching off the
  network you use to reach the device cuts that connection.
- If the app was ended by pulling the power, Wi-Fi may stay off: open ZeroJ and quit it, or turn
  it on in the system settings.
- Do not copy files to or from the device while mixing.
- Menu **Bluetooth > BT buffer**: a bigger value may ride out Bluetooth gaps. A change takes effect
  after Bluetooth audio restarts (restart the device).

## Removing

    cz-dj --remove-settings
    sudo apt remove cz-dj

Your settings, `~/djmusic` and `~/djmix` stay.

## Screenshots

![Mixer](listing/screenshots/1-mix.png)
![Twin CDJ view](listing/screenshots/2-twin-view.png)
![Library](listing/screenshots/3-library.png)
![Equaliser](listing/screenshots/4-equaliser.png)
![Menu](listing/screenshots/5-menu.png)
![Bluetooth](listing/screenshots/6-bluetooth.png)

## Building

    python3 -B build_deb.py --zig PATH_TO_ZIG

Plain Python plus [Zig](https://ziglang.org) for the four aarch64 binaries; no dpkg needed.
The package is written to `dist/`. `listing/` holds the app store text and pictures.
