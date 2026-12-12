# Changelog

## 0.8.25

- **Loops:** three shorter sizes, 1/8, 1/16 and 1/32 of a beat. Loops shorter than a beat roll:
  they sit on the beat grid, stay in time while they repeat or change size, and on release the
  track goes on where it would have been, still in time with the other deck.
- The LOOP button's coloured frame fills once per pass, in time with the loop length.
- **Recording:** Shift+R starts and ends a recording. The Recording menu has Start recording,
  End recording, Record type and Record end. Record end "Auto @ last track end" stops when the
  last playing deck reaches its track end.
- A red dot and the recording time sit at the end of deck A's title row; while a recording
  waits (REC PAUSE or the countdown) the banner shows a blinking dot and "--:--".
- Video recording films the screen at half size straight into the hardware encoder (fbenc),
  so under a playing set the picture starts within seconds instead of ~25 s late.
- The Rekordbox scan reads only the beats it keeps.

## 0.8.19

- A damaged analysis cache (for example after a power loss) no longer stops a track from
  loading: the analyser rebuilds it.
- The waveforms and jog wheels hold 60 fps on HDMI 1080: their draw threads now run at a
  low real-time priority, so a busy moment no longer makes them skip a frame.
- The audio engine also locks the maths library, the C library calls it makes and its own
  stack in memory, so a swapped-out page can no longer stall the sound (one 128 ms hitch with
  Bluetooth and video recording on, before the fix).

## 0.8.18

- **Store prep:** the package keeps its documentation in `/usr/lib/cz-dj` (the store's
  install-path rule), `sudo` is a dependency, and the listing now says that the Bluetooth audio
  repair can ask for the administrator password (opening a USB drive never does).
- **Crash fixes:** unplugging a USB or Bluetooth keyboard, a damaged analysis cache, a damaged
  settings value at start-up, and the Master/Phones/HDMI choice lists each stopped the app.
- The Rekordbox scan cannot leave the USB look off, a NAS copy in progress is not pruned, and a
  host name that is not valid UTF-8 no longer stops Find NAS.
- The launcher writes its HDMI state atomically, and the analyser reads ffmpeg's log for a track
  whose name is not UTF-8.

## 0.8.17

- Removed dormant synth text; trimmed docs.

## 0.8.16

- Learned controllers: any MIDI channel, 14-bit knobs, device picker.
- Shorter menu; menu positions saved across restarts.

## 0.8.15

- Menus remember their row.

## 0.8.14

- Shorter main menu; Keys group.

## 0.8.13 - 0.8.12

- Bluetooth audio repair asks for admin only when needed.

## 0.8.11 - 0.8.8

- One scrolling picker for list settings, colours and menu rows.

## 0.8.7

- Explicit audio outputs, per-radio Bluetooth, preferred speaker, Fix BT audio.

## 0.8.6

- Removed the 20 looks; Pioneer is the only look.

## 0.8.5

- Warm video capture removes record-start dropouts.

## 0.8.4

- Added 20 looks, 20 waveform palettes and cleaner knobs.

## 0.8.3

- 60 fps HDMI clock lane; pop-ups off; synth entry removed.

## 0.8.2

- Wide header, 60 fps HDMI waveforms, one Twin CDJ view.

## 0.8.1

- HDMI mirror, 50 fps default, removed classic controller view.

## 0.8.0

- First packaged release.
