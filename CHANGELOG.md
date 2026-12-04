# Changelog

## 0.8.2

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
