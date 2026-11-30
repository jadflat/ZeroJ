# CZ DJ 0.5.2 (store edition)

A two-deck DJ app for the M5Stack Cardputer Zero. It runs as the normal user: no root service,
no admin rules, no install scripts.

## You need

- A Cardputer Zero with its standard system (Debian 13, 64-bit) and app launcher.
- A Bluetooth speaker (the main output).
- Optional: USB headphones or a USB sound card (headphone cue), an HDMI monitor,
  a USB drive or a NAS with your music.

Open **CZ DJ** from the launcher.

On the first start the app writes `~/.config/wireplumber/wireplumber.conf.d/60-cz-dj.conf` and
restarts your sound session once. It lets Bluetooth audio work outside a login session and stops
the sound system moving streams between outputs by itself. These two settings apply to all your
sound, not only CZ DJ.

## First steps

Press **esc** for the menu (twice from the library). **Keys help** lists the keys: up/down
choose, left/right change page, esc goes back.

**Music.** Copy mp3, flac, wav or m4a files into `~/djmusic`, plug in a USB drive (only read,
never written), or set up a NAS or PC share in menu **Network** (only read).

**tab** opens the library; **z** / **c** load a track to deck A / B.

**Speaker.** Put it in pairing mode, then menu **Bluetooth > Bluetooth audio**: **On/Off** to on,
**Scan**, choose the speaker, **Connect**.

**Headphones.** Plug in the USB sound card. It gets the cue (keys 1, 2, 3).

## If a USB drive is refused

Many systems let only an administrator mount a drive for an app started from the launcher. CZ DJ
never asks for your password; it shows the command to run. Each time, in a terminal:

```
sudo mount -o ro /dev/sda1 /mnt
```

(use the device name CZ DJ shows), then open the drive in the library. `sudo umount /mnt` clears it
after unplugging.

Or allow it permanently, once. This lets members of the `plugdev` group mount drives without a
password, from any app, not only CZ DJ. Paste into a terminal:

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
  picks the biggest buffer by itself.
- **Safe buffer**: bigger rides out longer stalls; the keys are heard a little later.
- **LAN / Wi-Fi / Bluetooth while DJ**: switch a radio off while the app runs. It comes back when
  the app ends. "n/a" means your system does not let a normal user switch it. Switching off the
  network you use to reach the device cuts that connection.
- If the app was ended by pulling the power, Wi-Fi may stay off: open CZ DJ and quit it, or turn
  it on in the system settings.
- Do not copy files to or from the device while mixing.

## Removing

    cz-dj --remove-settings
    sudo apt remove cz-dj

Your settings, `~/djmusic` and `~/djmix` stay.

## Building

    python3 -B build_deb.py --zig PATH_TO_ZIG

Plain Python plus [Zig](https://ziglang.org) for the four aarch64 binaries; no dpkg needed.
The package is written to `dist/`. `listing/` holds the app store text and pictures.
