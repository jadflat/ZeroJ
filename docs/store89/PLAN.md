# ZeroJ: before the store submission (plan, 2026-12-15, base 0.8.88)

Store build rules apply: app-only fixes, no system config, no look changes (perf pixel-identical).
General code review is excluded (the user does it just before release).
Size: S < half a day, M about a day, L more.

## Must-do before the store

1. **Store pack refresh for 0.8.88 (S/M).** The pack in dj/store-0.8.18 is 70 versions old.
   Why: reviewers check version, sha256, manifest and screenshots against the .deb; the
   screenshots predate the 0.8.80 wording/footers; the demo video is still missing.
   Change: listing/meta.json (description: playhead setting, saved crossfader; reviewer notes:
   the video save that finishes after quit is a child of the app's run, not a service),
   listing/screenshots, CHECKLIST.md, release manifest. Test: store_meta_policy.py,
   install_path_policy.py on the board, fresh `dpkg -i` of the released .deb, record the demo clip.

2. **Real-time UI thread fail-safe (M).** 0.8.88 makes the UI thread RT through rtkit.
   Why: a stuck RT thread on 4 cores can starve audio and the launcher; if the czmix guard ever
   misses, rtkit's RLIMIT_RTTIME kills the whole app mid-set (lost recording).
   Change: czdj.py `_uirt` area (~20740), czmix.c guard thread: add a test switch that stalls the
   UI loop 300 ms once; confirm guard demotes at 80 ms, no SIGXCPU/SIGKILL; if the guard thread
   ends or czmix is old, the UI thread must drop to SCHED_OTHER first. Test on the board: stall
   switch while playing and while recording (audio unbroken, frame log shows demote, recording file
   whole); no rtkit (stop rtkit-daemon in a test boot is a system change: instead CZDJ_UIRTK=0 and a
   faked refusal); after quit `ps -eLo cls,comm | grep -i czdj` shows nothing left RT.

3. **Uninstall leaves device-wide sound settings (S).** czdj_launch.py writes 60-cz-dj.conf
   (+ 61-czdj-btbuf.conf from czdj.py ~16474) into ~/.config/wireplumber: follow-default-target
   off, no BT headset profile, seat monitoring off. A store uninstall runs no scripts, so these
   stay and change other apps' audio.
   Change: a menu item "Remove sound settings" (calls the same `remove_settings()`; also checks
   61-czdj-btbuf.conf is in WP_FILES), one line in listing + README "before uninstalling run it or
   `cz-dj --remove-settings`". Test: run app, use item, list the folder, BT headset call profile back.

4. **sudo password dialog in the store build (S).** "Fix BT audio" asks the admin password
   (czdj.py ~11461-11500, dialog ~19619). Why: a password prompt is the likeliest policy
   rejection, and it contradicts "runs as the normal user".
   Change: store build shows the command to type (as the USB mount hint already does) instead of
   the masked dialog; keep `sudo -n` try. Test: board with bluealsa running: item shows the command,
   no prompt; after typing it in a terminal, BT works.

5. **Clean first run and settings migration (S).** Store users arrive fresh or from 0.8.18.
   Why: a corrupt or old czdj.json must never stop the app; `load_cfg` returns {} on a bad file
   and the next `save_cfg` overwrites it, losing cues and settings silently.
   Change: czdj.py `load_cfg`/`save_cfg` (~10638): on a parse error keep `czdj.json.bad` and show
   one pop up; check every key read is clamped (most are `% len(...)`; check `audio`, `last_tracks`,
   `tracks`, `net_path`). Test: (a) new user: remove ~/.config/cardputerzero, ~/djmusic, the WP
   files; start with no HDMI, no BT, no USB: splash, "No music on this device yet" with where to
   put music, quit back to the launcher; (b) start with a 0.8.18 czdj.json; (c) truncated json.

6. **Full card while recording/saving (S fix, M test).** ENOSPC is classified (~1985) and bulk
   copy checks free space (~6773). Why: a DJ set lost to a full card is the worst store review.
   Test: `fallocate` a filler leaving ~50 MB; record WAV and MP4 past it, run a library analysis
   and a USB copy. Expect: stop with a plain pop up, the partial WAV/MP4 playable, no crash, no
   .tmp left, the cache not filling the card. Fix what fails.

7. **Audio output lost (M).** pw-cat death is restarted (~4910). Test: `systemctl --user restart
   pipewire wireplumber` while playing and while recording; BT speaker switched off mid-track; USB
   sound adaptor (cue) pulled. Expect: falls back to the built-in output with a pop up, the deck
   keeps its place, recording goes on or stops cleanly. Files: czdj.py audio player class (~4825),
   djbt.py.

8. **USB drive pulled (M).** Test: pull the stick while a track from it plays, while it loads,
   while it is analysed, and while the library shows it. Expect: playing deck stops or plays its
   buffer, "Drive removed" pop up, library goes back to the card, no hang on the next plug.
   Files: djusb.py, czdj.py `_usb_ok` (~8587), deck loader (0.8.86 background load).

## Nice-to-have

9. **Bad files (S/M).** 0-byte mp3, truncated flac, text renamed .mp3, a 2 h mix, 96 kHz/8-ch wav,
   non-UTF-8 names. Expect: "Can't play this file" pop up, deck not stuck in loading, analysis
   skips it once. Files: djanalyze.py, loader thread in czdj.py.

10. **Freeze test switches (S).** About 50 CZDJ_* switches. Make sure each default equals what was
   measured for 0.8.88 and the store build cannot be left in a test mode (CZDJ_NULL etc. only
   from the environment). Log: confirm the rotate at ~4679 caps size; put its path in Help.

11. **Quick start (S, text only).** A Help page "Quick start" (load, play, cue, sync, record,
   quit) reachable from the empty library, and a README troubleshooting block (BT, USB mount
   rule, remove sound settings, where recordings go). No look change: uses the existing help page.

12. **Self-update notice (M, optional).** Tell the user when the store has a newer ZeroJ
   (cardputer-store skill: app checks the store for its own update). Network is already declared.
   Test: fake an older version, see the notice once, none offline.

## Order
1 and 4 first (policy), then 2 (newest risk), 3, 5, 6-8 as one board session, then 9-11.
