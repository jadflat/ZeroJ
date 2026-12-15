# UX review (Fable, 2026-12-15, on 0.8.79). Line numbers = src/app/czdj.py at 5008c11; may drift.

## 1. Pop ups, toasts, banners, dialogs, footers
1.1 Refusals hidden by default: toast() gates every kind (:10430, toast_kind :8896); all kinds but warnings start off (:10027-10029). Refusals that miss WARN_RE (:8884) are silent: "Load both decks to sync" :12044, "Play a deck to mix from" :12556, "Stop both decks to change the codec" :14629, "Stop the decks before video" :10893, "Video playback is off for now" :10885, "Bluetooth is off" :12833, "Tick files and folders..." :11654, limits :14329-14383, "Turn BROWSE..." :9778. Fix: a "refusal" class that always shows.
1.2 Master "Pop ups" switch also mutes warnings/faults incl. "SOUND FAULT..." (:11149): :14216-14221. Keep warnings/faults always on.
1.3 Menu value "Pop ups" reads cfg["popups"] (:16015), not the real per-kind state.
1.4 Video saved "Saved <file> <len>" (:10875) is kind record, off by default; mix-only save says "Saved <full path>" (:11166). "MIX SAVED" dialog (:19100) only from rename (:15814). One save message format, shown by default.
1.5 Two positions/fonts: mix screen UPPERCASE cut to 29 cells with "." (:17953-17960); elsewhere centred F10B box cut at 50 chars with "..." (:19211-19217), can overflow 320 px. Cap by pixel width (fit_text).
1.6 Messages over 29 chars unreadable on mix screen: :14227, :20178, :13559, :11149. Rewrite to <=29.
1.7 Durations differ for the same message: "Busy: an adaptor change is running" 2.5 s :10504 vs 3.0 :10989 :11022; "Phones volume" 0.8 :15965 vs 1.0 :12850; "Deck X: live, analysing the rest" 1.6 :11524 vs 2.0 :11844; sentence hints at 1.0-1.2 s too short :12381 :12454 :9802. Fix: duration by length, e.g. max(1.2, 0.06*len).
1.8 Capitals: "SOUND FAULT:" :11149 vs "Sound fault:" :11145; "REC PAUSE:" :10639 vs "REC error:" :10648 vs "Record cancelled" :10603; "s again" :11673, "R again" :14541, "D again" :14352; lowercase start "space ticks..." :11675.
1.9 Punctuation: "Restarting Bluetooth..." :10995 vs "…" :11028 :11328; "Loading deck X" :11527 none; " - " separator :13383 :14692 where others use ":".
1.10 Dialog fonts: dot-matrix "ok" popup :19092, fxpick :19126; proportional "usb" popup :19104, quit :19143; footer "enter / esc close" :19102.
1.11 Quit dialog hint wrong: "Enter / esc keeps the app open." :19146 but Enter quits on QUIT ANYWAY; y quits, n cancels, not shown (:12666-12675).
1.12 Rec-arm banner "press Record again to cancel · starts at real start" :19173: no Record key, jargon. Suggest "Shift+R: cancel".
1.13 Failed video join shows dialog AND toast :10879-10880. Drop the toast.
1.14 Raw exception text: "Video error: {exc}" :10678 :10827; "REC error: " :10648 :11165; "USB: " :11273 :11337; "NAS: " :11741 :11881. Map common errors (ENOSPC -> "Card full", EIO/ENODEV -> "Unplug and replug", EACCES -> "No permission", timeout) to short actions; keep raw text in the log.

## 2. Polish
2.1 Help rows >37 cells cut (:9057): Controller 48, Outputs 45, Display 44, "Fix BT audio..." 40, Bluetooth 39, "Record end" 38, "Record format" 38. Key "Start recording" 15 cells > 13-cell key column.
2.2 Help out of date: "Now, on play, or after 10-30 s" vs real "Immediately / On play / In 10/15/30 s" (:900, :9115); MENU page lacks "Recording" and "Resume" (:9124-9139).
2.3 Shift spelled four ways: "Shift + R" (REC_ENDS :908), "Shift+R", "SHIFT+R", "shift+del/0". "Auto @ last track end" uses "@". Use "Shift+X".
2.4 Footer verbs: "ok open" (library :19721) vs "enter" vs "OK"; "esc up" :19713 vs "esc back" vs "esc cancels" vs "esc" (:19385). Help footer UPPERCASE "F/X select ... ESC back" (:19530). Use lowercase, "enter", "esc back".
2.5 Library footers leave keys out: no esc, Shift+B, s in plain mode (:19719-19721); "a analyse" missing in USB mode.
2.6 Menu footer has no per-item help "f/x select  z/c change  enter  esc" (:19385). Add a one-line help dict for every menu item (Quantize, Tempo range, Pitch step, RB cue source/priority, BT codec/buffer, Beat lights, ...).
2.7 Sound footer shows compressor "reducing X dB" (:19358) on every Sound item except Speaker/Safe buffer, incl. Equaliser. Show it only on compressor/limiter items.
2.8 Jargon: "RB cue source/priority" (say Rekordbox), "BlueALSA skipped" :11085, "Real-time" :14211, "Zoom N px/s" :12872, "MIRROR - NATIVE 1080 sharp - OFF panel only" :19364.
2.9 Units: "{mib:.1f}M" menu :16082 vs "MB" library :19700. Remaining time "-1:36:00" (m:ss:ff) reads as h:mm:ss.
2.10 Possible bug: save_cfg writes col1=self.cols[0] (:10335); probably cols[1]. Check.
2.11 Menu value "Start recording" shows REC_KINDS when idle (:16084), same as "Record type" row. Redundant.

## 3. Quality of life
3.1 = 1.1.
3.2 HDMI mode "applies on next launch" (:13383, :19363), no offer to restart now.
3.3 "BT buffer: restart the device to apply" (:13314, :14187): no restart offer.
3.4 "Smaller buffer from the next start" :13368 :14667: say when; offer restart.
3.5 Load onto the playing deck asks for a second press (:11510); also confirm while a recording runs.
3.6 "Reset devices" footer gives no consequence.
3.7 Check rec_view and NAS path are remembered across launches.
3.8 Analyse-all progress only on the menu row (:19374); add a small library header counter.
3.9 "Not recording" (:10727) on End recording: grey out the End recording value instead.
3.10 Auto-mix preset limits silent by default (see 1.1).
3.11 First launch: pop ups off by default. Ship record, library, bluetooth kinds on; loop, fx, sync, tempo off.

## 4. UX and navigation
4.1 Wrap differs: menus wrap :14095-14097; library wraps on f/x :13010-13016 not on page :13025; controller learn clamps :13577 wraps :13590. One rule: wrap on single steps, clamp on page.
4.2 Cancel keys differ: quit/fxpick esc, tab, backspace (:12661, :12670); popups enter/esc; menus esc only. Allow backspace as back everywhere.
4.3 fxpick footer controller-only "BROWSE turn  FX1 pick  FX2 back" (:19141) even from keyboard. Pick footer by input source.
4.4 Toast not cleared on screen change: library message carries onto mix header. Clear toast_msg on mode switch.
4.5 Adjust mode 4 s (ADJ_IDLE :8935); ": Del / 0" hint only with general pops (adj_pop :12302). Make sure the active control is visible by default.
4.6 USB-not-allowed help points to README in usr/lib, unreadable on the device.
4.7 Settings toggles also toast (:14208) while the row value changes. Drop where the row shows the state.

## 5. Built-in screen vs HDMI
5.1 Mix-screen toast goes into deck B header cells (:18686); check HDMI native 1080 draws the same.
5.2 Truncation in cells, not pixels (hdr_toast 30 cells, popup 38, footer hint[:52] F9 :19727). Use fit_text by width.
5.3 Toast on non-mix screens drawn before the overlay pass (:19010); check it shows on HDMI with a dialog up.
5.4 HDMI menu footer "current: X - applies on next launch" (:19363) hyphen/lowercase unlike others.
