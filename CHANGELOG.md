# Changelog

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
- **303 Lead** menu entry removed for now.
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
