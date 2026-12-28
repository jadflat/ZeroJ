# Changelog

## 0.8.131

- The controller sound card message fits the built-in display.

## 0.8.130

- Fix: deck A's long track name (and its wave's smooth lane) no longer goes away while a video is being saved.
- A controller's sound card goes to 100% before ZeroJ sends sound to it, and only from the system's own starting level
  (40-60%): a level you had set yourself is kept. The message about it now always shows.

## 0.8.129

- Fix: with HDMI on, artist and track names too long for the title row were missing on the built-in display; they
  scroll there now too.

## 0.8.128

- Fix: a controller's pitch fader stayed dead after SYNC had put the deck's tempo past the pitch range (such as +10.69%
  at 8%): it waited for a place the fader cannot reach. It now takes hold at that end of the fader.
- Fix: moving the fader while SYNC was on could make the tempo jump at the first move after SYNC went off.

## 0.8.127

- Fix: the phones (and master) out of a DJ controller's own sound card were very quiet: the system starts a new card
  at 50% (-18 dB). ZeroJ now sets the card to 100% the first time it connects (a level you set later is kept); Phones
  volume and the controller's knobs set the level.

## 0.8.126

- Fix: the progress bar of a loading track (analysing, copying, streaming) ran through its text in the deck's
  title row; it now sits beside it.

## 0.8.125

- Fix: in the controller check page, holding SHIFT while setting a missing SHIFT control (hot cues 1-4,
  jog back/forward) no longer saves SHIFT itself as that control and loses the SHIFT layer.
- Fix: a damaged or very short chip-music file can no longer crash the player.

## 0.8.124

- MIDI files (.mid, .midi, .kar) are no longer played: the SoundFont and MT-32 players and Sound > MIDI synth
  are gone. USB MIDI controllers work as before.

## 0.8.123

- MIDI on a Roland MT-32: songs written for the MT-32 (they set it up with Roland SysEx) play through munt's
  mt32emu with your own MT-32 or CM-32L ROMs (not included), put beside the music or in
  ~/.config/cardputerzero/roms. Sound > MIDI synth: Auto (the MT-32 for those songs, the SoundFont for the
  rest), MT-32 or SoundFont.
- Fix: Amiga game-rip MODs played silence or a few seconds (Legend, Klax, Outrun Europa...): tracker files
  now play every tune they hold, in a row.

## 0.8.122

- Fix: VGZ files played nothing on the Cardputer Zero (zjchip used a CPU instruction the Pi's chip lacks).
- Fix: OPL4 (YMF278B) VGMs with their own samples were silent (Daytona USA, Virtua Cop, Wing War, Dragon
  Half...). OPL4 music that uses the MoonSound's built-in sounds needs the user's own `yrw801.rom`, beside
  the music or in a folder above it, or in ~/.config/cardputerzero/roms.
- MSX KSS plays through libkss, so the FM tunes (MSX-MUSIC, MSX-AUDIO) are no longer silent.
- A KSS rip without an .m3u lists only the tunes that make a sound, not all 256 slots, and the tune list of
  every rip is kept beside its analysis, so a folder opens at once the second time.

## 0.8.121

- More music formats: S98 (PC-88/PC-98/X1) and GYM through libvgm; SNES SPC and the game rips NSF/NSFE, KSS,
  GBS, HES, AY and SAP through game-music-emu (LGPL, now part of zjchip); Amiga MOD, XM, IT and S3M through
  ffmpeg. A rip with several tunes shows as a folder: its tunes, names, lengths and fades come from the
  NEZplug .m3u files beside it, else from the file itself.
- Analyse chosen folders: SPACE ticks card folders and tracks too (boxes show once something is ticked), and A
  analyses everything ticked, folders included, in the background like Analyse all. S still copies only
  ticked USB/NAS items.

## 0.8.120

- Fixes from a code review of MIDI: a system SoundFont over 32 MB is skipped (a full-size one would take the
  memory the decks need), and the title is read only from the names before the first note, so stray bytes
  can no longer pass for a title.

## 0.8.119

- MIDI files (.mid, .midi, .kar) play like any track, through a General MIDI SoundFont: the system's
  timgm6mb-soundfont (already on the Cardputer Zero, and now a recommended package). The title is the first
  track's name; the length is the last note plus 2 s.

## 0.8.118

- Run the setup wizard again at any time: esc > Music locations > Run setup wizard.
- Fixes from a code review: an extra NAS share keeps its own login by location (a second share on the main NAS's
  server no longer changes the main login; a new share starts with no login; removing one deletes its login).
  Add folder refuses a folder that holds the library (home, /) or another location, and Analyse all counts a
  track once. A C64 tune that never makes a sound no longer stalls the analysis. Pop ups now show on the menu, help and synth screens too (they had been hidden there since 0.8.83).

## 0.8.117

- Music locations (esc > Music locations): add more local folders and more NAS shares. Each shows as a row at the top of
  the library, beside NAS, Recordings and any USB drive; d twice removes one. An extra share keeps its own login and
  its own folder of copies in From NAS. Analyse all covers the extra folders too.
- First start: a short welcome sets up where the music is, then the sound output (speaker, headphones, USB or a
  Bluetooth speaker, with pairing on the spot).

## 0.8.116

- Chip music: VGM, VGZ and C64 SID files play like any track, from the card, a USB drive or a NAS share. VGM plays its
  loop twice and fades; SID takes its length from HVSC's Songlengths.md5 when it sits above the file (3 minutes
  otherwise, and always over a NAS share). Played by `zjchip`, a separate GPL program built from libvgm and
  libsidplayfp.

## 0.8.115

- Pioneer CDJ-350 over USB: plays a deck next to another controller, or two of them play one each (Controller > CDJ
  deck). Play, cue, jog, tempo, search, loops, sync and picking tracks. Not tried on a real one yet.
- Set up controller ends with a check page: what is missing or runs the wrong way, set right from there.
- Set up controller asks for SHIFT + pads and the jog's top as well; a DDJ-SB2 with a saved map keeps its SHIFT pads.

## 0.8.114

- Controllers: the PLAY light flashes while a deck has a track ready and is not playing, as on the screen.

## 0.8.113

- Set up controller: a fader moved from one end to the other has to stay there a moment, so a pause at the wrong end no
  longer learns it backwards; a control that was kept can't be taken by a later one; a DDJ-SB2 keeps its own controls
  when only some are changed.
- Numark Mixtrack Go: known without a saved map when another MIDI device is plugged in; FADE FX no longer leaves the
  other effects turned low or comes back as the effect to restore.

## 0.8.112

- Set up controller: it learns which way each fader, knob and jog wheel runs; says so when a control already has a job;
  fills in deck B when it sends deck A's numbers on another channel; asks for SHIFT held, not tapped; asks for a
  MASTER LEVEL knob; x skips a whole part, and what deck A hasn't got is not asked for on deck B.
- Set up controller starts from the controller's map: a skipped control keeps its job, and leaving without learning
  anything changes nothing.
- Fixed: after PLAY was learned, a SHIFT 32 notes above it (Numark Mixtrack Go) was ignored.

## 0.8.111

- An update always starts its own code: the start-up cache could keep the last version when the new file had the same size.

## 0.8.110

- A cued deck's level meter shows its level before the volume fader and crossfader, so its gain can be set by ear and
  eye before it is mixed in.

## 0.8.109

- Numark Mixtrack Go: LOAD 1 and LOAD 2 change the FILTER/LOW knob of their own deck.

## 0.8.108

- Numark Mixtrack Go: LOAD on the mix screen changes the FILTER/LOW knobs between filter and low.

## 0.8.107

- Controllers: SHIFT + BROWSE press closes the library, from any folder.

## 0.8.106

- Numark Mixtrack Go: the LEVEL knobs are the gain, and the volume faders while MODE is held. They act once they pass
  the value set, so nothing jumps.
- The tempo faders on the screen move the right way: down is faster, as on the decks and controllers.

## 0.8.105

- Numark Mixtrack Go: MAIN LEVEL sets the master level, from the moment it passes the level set.
- Numark Mixtrack Go: the mode lights show what the pads do (hot cue, loops, FX).
- Mixtrack Go FADE FX: while it is on, the crossfader brings in an effect on the deck it leaves. SHIFT + FADE FX
  changes the effect.
- Mixtrack Go ACAPEL and INSTRU light while pressed; they have no function yet.

## 0.8.104

- Numark Mixtrack Go: its idle light show is turned off when it connects.

## 0.8.103

- Numark Mixtrack Go, as in its manual: the FILTER/LOW knobs are filter, and SHIFT + LOAD 1 switches them to bass
  and back (kept over a quit); SHIFT + CUE goes back to the start of the track.

## 0.8.102

- Numark Mixtrack Go: the FILTER/LOW knobs are bass, and filter while MODE is held; after a change a knob acts once
  it passes the value set.

## 0.8.101

- Numark Mixtrack Go: the tempo faders went the wrong way.

## 0.8.100

- Numark Mixtrack Go: works when plugged in, no setup. Hold MODE for SHIFT; tap it to change the pads (hot cue,
  loops, FX); SHIFT + LOAD 1 switches the FILTER/LOW knobs between filter and low.
- Set up controller: the same button on deck A and B is now told apart (B was refused on controllers that send
  the same notes for both decks on different channels).

## 0.8.99

- Normalise (second code review): a mix can't be renamed while it is normalised; a quit or power cut part way can
  no longer leave the old, quiet waveform cached; an MP3 recording is normalised only once its MP3 is finished;
  one blocked mix no longer holds up the others; mixes waiting to be normalised are kept over a quit; setting
  Normalise Off drops the automatic ones waiting; starting a recording during a normalise no longer pauses the
  screen or covers the REC pop up; a refused rename now always says why.
- Record format MP3 with Record type video now saves the MP3 (it was left as an unfinished _live.mp3 beside the
  WAV until ZeroJ quit); a video started during a mix recording keeps that mix's MP3 too.
- BT dongle check: a slow answer from the Bluetooth service no longer reports a working dongle as stuck or gone.

## 0.8.98

- Normalise: a silent recording (quieter than -60 dB) is left alone instead of raising its hiss; a normalise stopped
  by a new recording says so.

## 0.8.97

- Normalise (code review fixes): a video with AAC sound keeps AAC; a video with no sound is skipped; a mix half done
  by an earlier run has its waveform and cues kept right; starting a recording stops a running normalise and redoes
  it once the recording is saved; several recordings in a row are each normalised; a mix can't be loaded while it
  is being rewritten.

## 0.8.96

- Normalise: its pop ups now show (they follow Display > Pop up types > Record); the refusals always show.

## 0.8.95

- Normalise: quitting part way stops it cleanly (the mix stays as it was, no temp file left); a temp file left by a
  power cut is removed at start.

## 0.8.94

- Recordings: S normalises a saved mix (WAV, MP3 and the video's sound) to a -1 dB peak. Settings > Recording >
  Normalise = On does it after each recording is saved. Cue points are kept.
- Bluetooth: a USB dongle that is plugged in but locked up gets a pop up ("BT dongle stuck: replug it"); when it
  comes back the speaker reconnects by itself. Both, and a dongle vanishing, go in dropouts.log with what the app
  was doing.

## 0.8.93

- Package: the copyright file names the licence holder (jadflat), as LICENSE does. No app changes.

## 0.8.92

- Code review fixes: the SIGXCPU limit is set back even when the guard is gone; the audio thread goes back to
  real-time after a catch; counters are atomic.
- Remove sound settings says it is working, blocks play while sound restarts, then routes outputs again.
- `cz-dj --remove-settings` refuses while ZeroJ runs; a quick relaunch no longer says "already running".
- Video: encoder buffers bounded.
- NAS: passwords keep leading spaces; line breaks are dropped from saved logins.
- Update check: off means off, a notice is only marked seen once shown, the list is read gently and stops if a
  deck starts.
- Build: every bundled program is checked as aarch64; a stale duplicate sound config is gone.

## 0.8.91

- Last tracks come back on the right deck when deck A was empty.
- The SIGXCPU catcher re-arms its limit after each catch, saves errno, and counts as a demote.
- Remove sound settings refuses while playing, recording or busy, and no longer blocks the screen.
- Update check: never reads another app's version; new switch Performance > Update check.
- Recording: a long audio outage is filled with silence a few seconds at a time.

## 0.8.90

- Keys help opens on a new Quick start page (the empty library says where to find it); the README has a Troubleshooting section.
- Once a day, with no deck playing, ZeroJ looks in the AppStore's public app list and says once when a newer ZeroJ is there. It never downloads or installs anything (CZDJ_UPDCHECK=0 turns it off).
- An empty music file is refused at once instead of waiting for the analyser, which no longer leaves an empty file in the cache.
- crash.log is kept under 200 KB with one older copy, like dropouts.log.

## 0.8.89

- Menu > Outputs > Remove sound settings undoes ZeroJ's sound settings (do this before uninstalling; `cz-dj --remove-settings` does the same).
- Fix BT audio never asks for a password: when it needs admin rights it shows the command to type in a terminal.
- A damaged settings file is kept as czdj.json.bad and the app starts fresh with a pop up; every saved setting is checked, so an old or hand-edited file can't stop the app.
- The screen thread only goes real-time while its watchdog is running, and goes back to normal priority on quit (CZDJ_UISTALL=<ms> is a test switch that stalls it once).

## 0.8.88

- The screen thread asks for real-time priority (through rtkit, like the audio thread), so recording and saving stay at about 60 fps. A watchdog in libczmix puts it back to normal priority if a frame ever runs past 80 ms, so the app can't be stopped by the system's real-time limit (CZDJ_UIRTK, 0 turns it off).

## 0.8.87

- Preparing a loaded track hands the CPU back to the screen more often (shorter steps), so the screen stays smoother while a deck loads (CZDJ_PREPZW, CZDJ_PREPOV; 0 turns each off).

## 0.8.86

- Loading a track and changing folder in the library no longer hold up the screen: the file work runs in the background (CZDJ_LOADBG, CZDJ_LISTBG; 0 turns each off).

## 0.8.85

- Display > Playhead help: "Below 50% moves left, above moves right".

## 0.8.84

- Display > Playhead: move the playhead marker anywhere from 10% to 90% across the lanes (both decks); it is saved. Default: middle.
- Saved between runs: crossfader position, the network folder (no longer lost after the Recordings view) and the library row.
- Pop ups: shorter wording, no jargon, fewer value pop ups while changing a setting. Zoom shows as "Zoom n/N".

## 0.8.83

- HDMI: the playhead marker is drawn with each row of the lanes, so it no longer blinks out while recording.
- Quitting while a video saves: the save now finishes after the app closes (it used to stop half-way). A save a quit cut short before is finished at the next start.

## 0.8.82

- HDMI: a late frame of the moving lanes waits for the next screen refresh instead of drawing mid-refresh (the flicker while recording).
- Library, menus and help: 60 fps while a key is used (was 25), so scrolling answers at once.

## 0.8.81

- Bluetooth > Internal BT / USB BT: a radio turned off with z/c stays off, also after a restart, until it is turned on or used again.

## 0.8.80

- Pop ups: refusals and warnings always show; each stays up long enough to read; texts shortened to fit the mix screen; one "Saved" format; plain error messages.
- New users get record, library and Bluetooth pop ups on.
- Menus: a help line for every item; footers, dialogs and help pages use the same words and keys.
- HDMI mode and buffer changes offer "Restart now?" (not while playing or recording).
- Loading onto a deck while recording asks for a second press; backspace works as back everywhere; lists wrap the same way.

## 0.8.79

- Less work per frame (fewer garbage collections while decks move, overlays and prep reused when unchanged): about 0.7 ms less CPU a frame and fewer slow frames. The screen looks the same.

## 0.8.78

- Video recordings are now 30 fps (were 10). The Video fps setting from 0.8.77 is gone.

## 0.8.77

- New setting Recording > Video fps: 10 (default) or 30. At 30 the recorded video is smoother; the app may drop a few frames while recording.

## 0.8.76

- More of each frame's work moves into C (deck motion, the panel clock, control and prep trims): about 1 fps more and steadier frames with two decks playing. The screen looks the same.

## 0.8.75

- The Saving percentage follows the real save, rising evenly to 100, instead of racing to 89% and sitting there.

## 0.8.74

- Bar lines on the waveform lanes are 2 px wide, so they flicker less on the built-in screen while recording.
- The Bluetooth scan lists only devices that give a name, not nameless ones shown as their address.

## 0.8.73

- Smoother screen on the mix screen: parts of the deck view that have not changed are reused instead of drawn again.
- Saving shows its progress, and then "Saved", as pop ups (Pop up types > record), not a banner and a dialog. Rename a mix from the recordings list (n).

## 0.8.72

- Saving a recording no longer needs ffmpeg; a small built-in helper writes the file.
- Warnings, errors and "press again" prompts have their own pop up switch.

## 0.8.66

- The built-in screen's frame is packed and sent by its own thread, not the drawing thread.
- The LOOP and SYNC buttons are drawn once per state and reused.

## 0.8.65

- Recording a mix writes to the card as it goes, so stopping a recording no longer has seconds of writing to catch up on.
- Log lines are written by a background thread, not the screen's thread.
- Test switches for frame timing: lock frames to the display's refresh (CZDJ_VLOCK), keep garbage collection out of frames (CZDJ_GC=freeze), slow-frame stats (CZDJ_STATS=1).

## 0.8.64

- Cheaper jog wheels: the glow ring is kept between frames and only the parts that change are repainted.
- The mix screen's header and still waveform lanes are drawn only when they change.
- Lighter video recording: the screen grab reads the picture once and halves it with vector instructions.

## 0.8.63

- Less work for each frame of the mix screen: drawing hits, argument buffers, meter strips and screen boxes are reused, not rebuilt.
- Each deck's position, beat and loop are read once a frame instead of many times.

## 0.8.62

- Lighter waveform thread: the scrolling waveform is drawn once and moved, not redrawn every frame, and a stopped deck's waveform costs nothing.
- Cheaper jog wheels and deck text: the cue dot, the row compare and unchanged titles, times and pads take less work each frame.
- The audio check (pw-top) runs once a minute, and only while a deck plays.

## 0.8.61

- Smoother screen: the beat-light thread sleeps until the next beat edge instead of waking 100 times a second (about +1.5 fps while playing).
- The drawing index keeps up after a bake instead of being rebuilt (and a float box can no longer misalign it).

## 0.8.59

- Going back up from a short loop (1/2 to 1 beat) lands on the whole beat, in time: 1 to 1/2 and back no longer creeps off the beat.
- SYNC no longer pulls a looping deck off the beat: it follows where the track would be, not the loop's jumps.

## 0.8.58

- Short loops no longer slip late when you change their size (1 to 1/2, 1/4 ...) or switch them off: back and forth stays on the beat.

## 0.8.57

- Loops shorter than a beat: the LOOP frame flashes on each pass and fades, instead of tracing.

## 0.8.56

- Loops shorter than a beat: the LOOP frame makes one lap a beat, in step with the loop.

## 0.8.55

- The LOOP frame no longer sits empty at the start of each lap: it follows the loop as heard, the whole way round.

## 0.8.54

- The LOOP frame makes one full lap per loop pass, short loops too.

## 0.8.53

- Beat lights: Fill is the default.
- The LOOP frame on short loops stays locked to the audio: each trip starts on a loop start.

## 0.8.52

- Beat lights patterns: Bounce, Downbeat, Fill, Pulse, Bars, Phrase, Decks (sync check), Status (loop/recording), or Off.

## 0.8.51

- Bars start at the cue: the bar lines, jog ring and beat lights count beat 1 from the cue point (set a cue on a "1" to move the bar).

## 0.8.50

- Beat lights: the Sym, Shift and Fn key lights follow the beat of the deck you hear (Settings > Display > Beat lights).

## 0.8.49

- Smoother mix screen with a dialog open (the MIX SAVED box): about 51 fps, was 26-39.

## 0.8.48

- Smoother mix screen: about 49 fps with two decks, also while recording; no slowdown when recording starts.
- No green dot on the tempo fader (the 0 mark is enough).

## 0.8.47

- Faster mix screen on HDMI: about 43 fps with two decks and audio recording.

## 0.8.46

- The built-in screen's clocks stay on while a video saves.

## 0.8.45

- Clocks no longer go blank while a message shows.
- Saving a video only uses spare CPU and disk time.

## 0.8.44

- Faster screen: buttons are drawn once and reused, and the panel no longer holds up each frame.
- Saving a video keeps the jog wheels and clocks smooth.

## 0.8.43

- Fewer hitches: the panel's clock digits no longer push other text out of the cache.
- Stopping an audio recording no longer freezes the screen while the file is saved.

## 0.8.42

- Smoother screen: the app no longer waits for the HDMI draw threads, and the overlays are drawn in one pass.

## 0.8.41

- The LOOP button's frame stays smooth on short loops: below about a second it traces once every 2, 4, 8 ... passes.
- A small space between LOOP and its length.

## 0.8.40

- Test builds (CZDJ_STATS) log frame rate and key response every 10 s.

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
