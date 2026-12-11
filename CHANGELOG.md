# Changelog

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

- Removed the dormant synth text from the app help and public docs.
- Trimmed the README and controller notes.

## 0.8.16

- **Learned controllers fit more hardware:** the MIDI channel is ignored (a control on any
  channel works), a button that sends CC 0 when pressed keeps its polarity, a knob's CC+32 low
  half gives it 14-bit resolution, and with several MIDI devices plugged in Controller >
  Controller device picks the one to use.

## 0.8.15

- **The menu reopens where you left it, even after a restart:** each menu's row is saved in the
  settings (main menu, each group, Bluetooth, Audio outputs, HDMI).
- Removed the unused View / adaptor-switch code the new radio rows replaced.

## 0.8.14

- **Shorter main menu:** Record mix and Record video are only inside Recording, and
  Remap keys / Keys help moved into a Keys group - one row per thing (14 rows, was 17).

## 0.8.13

- **BlueALSA can be stopped with a password:** Fix BT audio first tries sudo without a password;
  if sudo refuses, a masked dialog asks for it (stdin only, never saved). Esc skips it and the rest
  of the repair still runs.

## 0.8.12

- **Fix BT audio handles no password:** the BlueALSA stop runs only when sudo needs no password;
  otherwise the line says BlueALSA needs admin (the Cleanup app). Unblocking, the WirePlumber
  restart and the speaker reconnect still run.
- Docs: `RELEASING.md`, `tools/check_version.py`.

## 0.8.11

- **One picker for every list setting:** enter on any row with choices (tempo range, pitch step,
  RB cue source/priority, phones cue, split cue, controller sound, FX buttons, speaker, compressor,
  safe buffer, BT codec/buffer, record start, HDMI mode, master/phones output and adaptor) opens all
  its choices in the same scrolling list; z/c still steps one for a quick nudge.

## 0.8.10

- **Every colour list is a picker:** Colours (the scheme) and Waveform colours open the same
  scrolling list as Artist / Track / CDJ colour; enter applies once, esc cancels.

## 0.8.9

- **Default artist colour:** Artist colour set back to Default shows the theme's artist colour
  again; a colour chosen before no longer sticks.

## 0.8.8

- **Colour picker:** enter on Artist / Track / CDJ colour opens every choice in one scrolling
  list; enter applies it once instead of stepping through the colours (each step rebuilt the whole
  background). esc cancels.
- **Menu position is kept:** each menu reopens at the row you last used, and the main menu reopens
  at the group you left (session only).
- **Time left follows the CDJ colour:** the remaining time in the info bar uses the CDJ display
  colour (red under 30 s), like the deck readouts.

## 0.8.7

- **Separate colours:** Display > Artist colour, Track colour and CDJ colour set each one on its
  own, over the colour scheme (Default follows the scheme). The Look row is gone: Pioneer is the
  only look, so there is nothing to choose.
- **Each radio on its own row:** Bluetooth > Internal BT and USB BT show On/Off, with `*` on the
  preferred one. enter uses a radio (turning it on if needed), z/c turns it on or off. Turning one on
  turns the other off, unless the speaker is paired only there (then it stays on and the line says
  so); turning the preferred radio off moves the preference to the other one. The choice is saved and
  survives a missing dongle: the other radio is used meanwhile and the choice comes back with it.
- **Master adaptor / Phones adaptor back** in Outputs > Audio outputs: each Bluetooth output keeps the
  radio it was set to (Internal or USB). No Auto entry; the choice is saved between sessions.
- **Outputs are explicit:** Master and Phones no longer offer Auto. An old Auto is resolved once to the
  output in use and saved.
- **Preferred speaker:** in Bluetooth > Devices, `p` marks or clears the preferred speaker (`P` in the
  list). Connecting a device no longer overrides a preference that was set.
- **Fix BT audio** in Bluetooth and Outputs: the same repair as the Cleanup app. Stops the BlueALSA
  services that take the A2DP transport, unblocks every paired device, restarts WirePlumber and then
  re-applies the chosen output and the speaker reconnect.
- Fail-safes: a radio that will not power on is never used to block the other; a failed adaptor switch
  leaves the saved preference and the output choices as they were; a known speaker stays selectable
  while it is disconnected.

## 0.8.6

- **Looks removed:** the 20 looks added in 0.8.4 are gone. Pioneer is the only look again, as before
  0.8.4, and a saved look setting falls back to Pioneer. The extra waveform colours, the knobs
  without rings and the wide CDJ view are unchanged.

## 0.8.5

- **Warm video capture:** the capture now starts before you press Record, so the H.264 encoder
  opens while the app is idle. On this board CMA is nearly full when the recorder starts, and the
  encoder's ~28 MB of buffers made the audio thread fault for a moment and the picture stall.
  Measured with two decks playing: the xruns at the record start went from 2 to 0.

## 0.8.4

- **Looks:** 20 new skins in Display > Look, after Pioneer: 14 tinted dark looks and 6 light ones
  (Ivory, Frost, Paper, Mint, Blush, Silver) with a light panel and dark text. The whole screen
  follows the look: panels, LCDs, jog, labels, buttons, library, dialogs and the waveform
  background. Existing looks and saved indices are unchanged (Pioneer stays 0).
- **Waveform colours:** 20 more palettes, including near-white White, Paper, Ivory, Pearl, Ash and
  Platinum for the dark lanes.
- **Knobs:** the rings round the knobs are gone; the pointer shows the value and the knob being
  adjusted gets a brighter body.

## 0.8.3

- **60 fps CDJ display on HDMI NATIVE:** a C clock lane draws pitch, BPM, remaining and elapsed
  at 60 fps; the panel path is unchanged. `CZDJ_CLOCK60=0` reverts.
- **Pop-ups off by default**, each kind switchable in Display > Pop up types; pop-ups are no
  longer painted under the 60 fps lanes.
- **Synth** menu entry removed for now.
- Start-up splash animation on the README.

## 0.8.2

- **Wide header:** one fixed A/B tag (clean coloured tag, letter in the LCD dot font), then
  `ARTIST  -  TRACK` with the artist in pink; the line only scrolls past the full 50-cell width.
- **60 fps on HDMI NATIVE:** the scroller drives the two waveform lanes and an overflowing title
  line; the rest of the screen keeps composing at the app rate.
- **CDJ display:** elapsed time counts up under the remaining time; the pitch decimal lines up with
  the BPM; the display carries the same ghost-dot grid as the track names.
- **CUE/PLAY** sit 2 px lower in the Wide layout; the jog hub shows only the headphone cue.
- `CZDJ_AUTOPLAY=1` starts the restored decks playing for a launch (not saved).
- **One view:** the split Twin CDJ screen is removed. Twin CDJ Wide (full-width waveforms) is the
  only mix screen; the Display menu no longer offers View.
- The deck tag's A / B uses the same dot font and size as the track names (bare dots over the
  coloured tag).
- Colour choice follows the saved Wide colours.

## 0.8.1

- **Views:** the classic Controller screen is removed. Two layouts remain: Twin CDJ and
  Twin CDJ Wide (full-width waveforms); Wide is the default. Old configs migrate
  (`view` 0/1 -> Twin, 2 -> Wide; colours follow).
- **Twin CDJ Wide:** deck tags sized to their letter, LOOP as a rubber button opposite a
  matched SYNC, CUE/PLAY centred on the jog, 1 px lane gaps.
- **Frame rate:** 50 fps by default on both screens (a 20 ms budget that clears the panel
  tail); `CZDJ_FPS` overrides (60, or 0 = uncapped).
- **HDMI:** MIRROR prefers the HVS overlay plane (`hvs_mirror --mirror`, 60 fps output,
  atomic page flips) and falls back to the CPU `fb_mirror` if HVS cannot take DRM master.
  `hvs_mirror` now loads libdrm at run time, so it is built and shipped with the package.
  The helper's output goes to `${XDG_RUNTIME_DIR:-/tmp}/cz-dj-mirror.log`.
- **Tail:** per-second `pw-top` PATH walk cached, config saves moved off moving frames.
- Removed: the unreachable classic render path (Controller).

## 0.8.0

- First packaged release: two decks, mixer, library, recordings, NATIVE 1080/MIRROR/OFF HDMI modes.
