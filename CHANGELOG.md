# Changelog

## 0.8.39

- Pressing play while a deck is still loading starts it as soon as it's ready (press again to cancel).
- A single track loads without the extra wait; the wait for the board to calm down only follows another deck's load.

## 0.8.38

- Dropout log says whether the player or the speaker's driver fell behind, and names the output in use.
- The track analysis uses one maths thread, which saves memory at start-up.

## 0.8.37

- Loading two tracks no longer stacks their memory use: one deck prepares at a time, and the next waits (up to 3 s) until the board has stopped swapping. Fewer dropouts when a deck loads while the other plays.
- Dropout log names which audio process waited on memory, to find the rest.

## 0.8.36

- Recording waits until a Bluetooth speaker has been connected for 8 s with no dropout, so the start of a mix isn't caught while the link settles (never more than 30 s). A countdown shows how long is left; End recording cancels it.
- Timed record starts (In 10/15/30 s) count down on screen.

## 0.8.35

- Fewer audio dropouts: the output runs a wider PipeWire cycle (1024 samples, 21 ms), so a short stall of the board no longer reaches the speaker.
- Just after a boot the splash waits (up to 20 s, any key skips) until the board stops swapping, before anything plays.
- The dropout counter runs at the lowest priority, so it never competes with the audio.

## 0.8.34

- Faster buttons: key presses are read between the drawing steps of each frame, so play, cue and hot cues react in a few ms instead of waiting for the screen (up to 55-85 ms before).

## 0.8.33

- Less memory: the jog wheels' cached pictures from an old background are freed instead of kept.

## 0.8.32

- Faster mix screen: the title line and the REC clock are drawn as one strip per colour instead of one per letter (same picture, tested pixel for pixel).

## 0.8.31

- Less memory: cached buttons keep only their own pixels, and the text-strip cache is capped at 8 MB (less swapping, fewer start-up dropouts).

## 0.8.30

- The intro rests on the current version for 1.5 seconds.

## 0.8.29

- The library cursor skips the Artist / BPM / Date header rows.
- The library opens on the row you left it on.
- "Again to load" over a playing deck now expires after 3 seconds.
- A hot cue or beat jump out of a loop shows "Loop A off".

## 0.8.28

- New icon: a dot-matrix controller with twin RGB waveforms and ZeroJ's hot cue colours.

## 0.8.27

- Bluetooth: music profile only. A speaker can no longer drop into its hands-free/headset mode
  (mono, 8 kHz, often muted) when its music link fails. ZeroJ updates its own WirePlumber settings
  file at start; a file written by someone else is left alone.

## 0.8.26

- The start-up screen counts up through every ZeroJ release to this version.
- Video recording reads "REC" like audio: "REC ● video", "REC mm:ss VID" in the menu.
- One message for a recording that is still saving: "Still saving the last recording".
- Recordings list: space no longer offers video playback (it is off for now).
- An empty folder says "No music in this folder." and how to go back up.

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

## 0.8.20 - 0.8.24

- Internal builds, not released.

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
