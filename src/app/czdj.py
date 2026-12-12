#!/usr/bin/env python3
"""ZeroJ: a two-deck DJ mixer for the Cardputer Zero, in the style of rekordbox.

Music: ~/djmusic (folders allowed; mp3 flac wav m4a aac ogg opus aiff). Each track is analysed once
(ffmpeg decode, 3-band waveform, BPM, beat grid, auto gain) into ~/.cache/czdj.

Keys (left half = deck A, right half = deck B, mirrored):
           deck A          deck B
  loop     5               6              tap: on/off; hold + Del / 0 (or just Del / 0 while it runs): double / halve
  CUE      q               p
  1 2 3    phones cue A / B / master (toggle)
  PLAY     w               o
  SYNC     e               i              
  FILTER   r               u              tap: Del / 0 sweep it, double-tap resets it
  VOLUME   t               y              tap: Del / 0 move the channel fader
  -/+      a s             l enter        pitch step (always tempo)
  EQ L M H d f g           h j k          tap: Del / 0 set the level, double-tap: kill
  0.3.65 / 0.3.125: a tapped EQ / filter / volume key lights up and stays active until it is tapped
          again; Del = up and 0 = down adjust it, or hold its key + Del / 0
  MASTER   7 (tap, then Del / 0): the master level knob (0.3.66); esc > BT volume: the speaker's own volume;
           esc > BT buffer: latency applied when the speaker reconnects (0.3.68)
  0.3.69: framebuffers are found by geometry (fb0/fb1 can swap after a monitor replug)
  nudge    z x             n m            playing: pitch bend; paused: tap = fine step, hold = search
  shift    1 2 3 4         7 8 9 0        hot cues A-D
  crossfader: v left, b right, c centre; space: auto mix to the other deck (the active Auto mix preset)
  USB headphones (a USB sound card): the cued (PFL) decks, or the master, go to them
  Bluetooth audio (esc > Bluetooth): the MASTER only goes to the chosen speaker; phones cue stays on USB
  alt zoom, tab library, esc menu (phones, tempo, network, Bluetooth, help, quit)
Library: f / x select (hold to keep scrolling), r / v page by 8 rows,
         z / c load deck A / B, enter open, a analyse the folder, b cycles CDJ views
         (shift+b sorts by BPM), backspace up a folder, tab back. esc > Record mix saves a WAV to ~/djmix.
Network: the library's top has the NAS (an SMB share, djnet.py); a track is copied to the card, then loaded.
         Set it up in esc > Network: Find NAS scans the local network for file servers (pick one), then user,
         password and share (host, share, user, password, test). Copy to card: "On" keeps the
         file for good in the library folder "From NAS"; "Off" streams it through RAM into the decoder and keeps only the decoded audio
         (the audio cache every track has). The NAS is only read (see djnet.py's fail-safes).
USB:     USB drives show at the library's top too (djusb.py): only read, never written, browsed like a folder
         (a Rekordbox USB export: its tracks are in Contents/)."""
import array, itertools, json, math, os, re, select, signal, struct, subprocess, sys, threading, time, weakref
from shutil import which as shutil_which
for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"):   # 0.8.38: one BLAS thread (the analysis runs on one core)
    os.environ.setdefault(_v, "1")
import numpy as np
import zipfile  # noqa: F401  0.3.51: np.load imports it on the first .npz (17 ms on the PC): now at startup
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)          # the modules (and cz.py) beside this file win over any other copy
import djanalyze as A
A.EXTS = tuple(e for e in A.EXTS if e != ".mp4")      # 0.3.174: video files are not music
import djnet as N
import djusb as U
import djbt as BT
import djradio as RAD
try:
    import rbmeta, localmeta                   # staged, stdlib-only metadata helpers
except Exception:
    rbmeta = localmeta = None                  # an older install still runs
import rbcue as R                              # read-only Rekordbox cue reader (0.3.27)
import mixrec                                  # master WAV recorder; writes only under ~/djmix
import syntunes                                # 0.8.2: the written lead-tune bank

VERSION = "0.8.39"
W, H = 320, 170
# Native HDMI rendering: keep the 320x170 design grid, but draw text/shapes at full size.
# Off by default; the live 320x170 app and its framebuffer mirror are unchanged.
HIRES = bool(int(os.environ.get("CZDJ_HIRES", "0")))
if HIRES and not (os.environ.get("CZDJ_SHOT") or os.environ.get("CZDJ_HDMI_FB")):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from cz import find_fb
    _n = max(1, int(os.environ.get("CZDJ_SCALE", "6")))
    if find_fb(min_w=W * _n, min_h=H * _n, bpp=16) is None:
        HIRES = False
        print("no HDMI screen big enough: built-in screen only", file=sys.stderr, flush=True)
SCALE = max(1, int(os.environ.get("CZDJ_SCALE", "6"))) if HIRES else 1
SR, BLOCK, FFTN = 44100, 512, 1024
# SR: the tracks
OSR = 48000                              # the engine's output (PipeWire runs at 48 kHz: no second resampler)
PIPE_BYTES = 8192
# 0.8.35: the output's PipeWire quantum (was 512): a wider cycle gives pw-cat and the graph a whole
# 21 ms of slack, so a short stall of the board (swap, a busy start) no longer reaches the speaker
QUANTUM = int(os.environ.get("CZDJ_Q", "1024"))
PWQ = max(1, int(os.environ.get("CZDJ_PWQ", "1")))   # 0.8.38: pw-cat latency in quanta (test switch)
LAT = BLOCK + PIPE_BYTES // 4 + (1 + PWQ) * QUANTUM + 479  # output frames between the engine and the speaker (479: the limiter's lookahead)
# 0.3.75: the frame rate. CZDJ_FPS (0 = no cap) while something on the mix screen moves, CZDJ_IDLE_FPS
# otherwise (and in the library / menu). Everything that moves is timed by the clock, not by counting frames.
# 0.8.2: 60 fps by default again: the waveform scroll is the frame-rate-critical part. CZDJ_FPS=50
# gives the panel a 20 ms budget, CZDJ_FPS=0 is uncapped.
FPS = max(0, int(os.environ.get("CZDJ_FPS") or 60))
IDLE_FPS = max(1, int(os.environ.get("CZDJ_IDLE_FPS") or 25))
IDLE_FPS = min(FPS or IDLE_FPS, IDLE_FPS)
SMOOTH = (not FPS or FPS > 25) and os.environ.get("CZDJ_SMOOTH", "1") != "0"  # playhead on the clock (Deck.vis_step)
KEY_STATS = bool(os.environ.get("CZDJ_STATS"))      # 0.8.34: key press ages (EvKeys.ages)
SEARCH_STEP = 1.0 / 25                        # held search: jumps at most this often at any frame rate
# 0.8.1: the panel's fbdev is deferred-IO (the stock driver sends 50 ms after a write): fsync() runs that
# work now, so a frame reaches the glass on the next refresh instead of up to 50 ms late. CZDJ_FSYNC=0 for A/B.
FSYNC = os.environ.get("CZDJ_FSYNC", "1") != "0"
# 0.8.1: on the panel, send only the rows that changed (the SPI link is 50 MHz: a full 320x170 frame
# is 17.6 ms, so full frames cannot reach 60). CZDJ_PDIFF=0 keeps the old full-frame behaviour.
PDIFF = os.environ.get("CZDJ_PDIFF", "0") != "0"
# fps/p95 (1): DropLog.tick used to walk PATH with shutil.which("pw-top") once a second ON the UI
# thread (measured ~3 ms per call even on a fast PC, and it ran even for the test engine). The answer
# is now cached per process and the whole check is skipped when no real output exists. CZDJ_DROPSLIM=0
# restores the per-tick PATH lookup.
DROPSLIM = os.environ.get("CZDJ_DROPSLIM", "1") != "0"
# fps/p95 (2): the debounced config save (json dump + flush + fsync + replace, ~5 ms on the PC and
# much more on the SD card) no longer lands inside a moving 60 fps frame: it waits for a frame that
# draws nothing (25 fps idle) or, if the mix never stops, runs at a 10 s backstop. The quit-time save
# is untouched, so nothing is lost if the app dies. CZDJ_SAVEIDLE=0 saves 0.5 s after any change.
SAVEIDLE = os.environ.get("CZDJ_SAVEIDLE", "1") != "0"


class FrameDbg:
    """fps/p95 tooling (no behaviour change): with CZDJ_FRAMEDBG set, the main loop prints one
    'FD,n,t,period,...' CSV line per frame with the loop time split into sections, plus 'FD+'
    lines for rare synchronous work. Sections (ms): period = frame start to frame start;
    pre = rec.pump/rec_check/vis_step; draw = draw_mix/draw_lib/overlay; prep = scroll_lanes/
    scroll_jogs/panel_titles; show = screen.show; keys = the whole poll window (sleep included);
    keyh = the key handlers inside it; tail = ctl.tick/held/polls/usb/cfg; sec = the 1 s block;
    gc = GC pauses seen on any thread since the previous line; work = real loop work."""

    def __init__(self):
        import gc
        self.seq, self.t0 = 0, time.perf_counter()
        self.gcp, self._gts = 0.0, None
        self.gcc, self.gcm = [0, 0, 0], [0.0, 0.0, 0.0]   # collections + pause ms per generation
        gc.callbacks.append(self._gcb)
        if sys.platform == "win32":               # PC harness only: time.monotonic() here is GetTickCount64
            try:                                  # (15.6 ms grid) and sleeps round to it: 1 ms granularity
                import ctypes                     # makes the frame period column mean what it says
                ctypes.windll.winmm.timeBeginPeriod(1)
            except Exception:
                pass
        print("FD,n,t,period,pre,draw,prep,show,keys,keyh,tail,drops,aud,eng,prefetch,gc,work", flush=True)

    def _gcb(self, phase, info):
        if phase == "start":
            self._gts = time.perf_counter()
        elif self._gts is not None:
            ms = (time.perf_counter() - self._gts) * 1000.0
            self.gcp += ms
            g = info.get("generation", 0)
            if g < 3:
                self.gcc[g] += 1
                self.gcm[g] += ms
            self._gts = None

    def start(self):
        self.seq += 1
        now = time.perf_counter()
        self.v = {}
        if getattr(self, "startpc", None) is not None:
            self.v["period"] = (now - self.startpc) * 1000.0   # frame start to frame start
        self.startpc, self.now = now, now

    def mark(self, name):                     # everything since the last mark belongs to `name`
        now = time.perf_counter()
        self.v[name] = self.v.get(name, 0.0) + (now - self.now) * 1000.0
        self.now = now

    def add(self, name, ms):                  # add ms to a bucket without moving the cursor
        self.v[name] = self.v.get(name, 0.0) + ms

    def sync(self, name, secs):               # rare synchronous work, printed as it happens
        print("FD+ %s %.3f %.1f ms" % (name, time.perf_counter() - self.t0, secs * 1000.0), flush=True)

    def end(self):
        v, self.v = self.v, None
        work = sum(v.get(k, 0.0) for k in ("pre", "draw", "prep", "show", "keyh", "tail",
                                           "drops", "aud", "eng", "prefetch"))
        gcp, self.gcp = self.gcp, 0.0
        row = ["%d" % self.seq, "%.3f" % (time.perf_counter() - self.t0), "%.2f" % v.get("period", 0.0)]
        row += ["%.2f" % v.get(k, 0.0) for k in ("pre", "draw", "prep", "show", "keys", "keyh",
                                                 "tail", "drops", "aud", "eng", "prefetch")]
        print("FD," + ",".join(row + ["%.2f" % gcp, "%.2f" % work]), flush=True)
        if self.seq % 600 == 0:               # ~every 10 s of busy frames
            print("FD+ gc-summary %.1f ms: gen0 %d  gen1 %d  gen2 %d" %
                  (sum(self.gcm), self.gcc[0], self.gcc[1], self.gcc[2]), flush=True)


MUSIC =os.path.expanduser(os.environ.get("CZDJ_MUSIC", "~/djmusic"))
CACHE = os.path.expanduser(os.environ.get("CZDJ_CACHE", A.CACHE))
CFG = os.path.expanduser(os.environ.get("CZDJ_CFG", "~/.config/cardputerzero/czdj.json"))
CFG_LK = threading.Lock()                    # 0.8.18: the NAS and scan threads save too
# 0.3.101: the recordings browser, the rename editor and the external video player.
REC_LABEL = "Recordings"
VIDEO_TOOL_ENV = "CZDJ_VIDEO"                 # "python|fake.py" for the PC test; ffmpeg on the device
VIDEO_FB_SIZE = {"fb0": (320, 170), "fb1": (1920, 1080)}   # fallback when the screen is unknown
REC_STARTS = ("Immediately", "On play", "In 10 s", "In 15 s", "In 30 s")
REC_START_DELAY = (0, 0, 10, 15, 30)
# 0.8.36: a recording waits until a Bluetooth speaker has been connected this long with no dropout
# (a new A2DP link settles for a few seconds); it never waits more than BT_SETTLE_MAX for that
BT_SETTLE = float(os.environ.get("CZDJ_BT_SETTLE", "8"))
BT_SETTLE_MAX = 30.0
REC_KINDS = ("Video", "Mix only")                # 0.8.20: what Start recording / Shift+R records
REC_ENDS = ("Shift + R", "Auto @ last track end")   # 0.8.20: Shift+R always ends it too
WARM_PREFIX = "mix_warm"                         # pre-started capture, removed if Record is cancelled
# 0.3.101 task E: each skip measure is separately switchable for an A/B test; all default Off.
E_NO_ANALYSE = bool(int(os.environ.get("CZDJ_E_NO_ANALYSE", "0")))
E_NO_PREFETCH = bool(int(os.environ.get("CZDJ_E_NO_PREFETCH", "0")))
# 0.8.37 memory-pressure A/B switches (dropouts after a cold start line up with swapping):
PREFETCH_S = float(os.environ.get("CZDJ_PREFETCH_S", "30"))   # seconds of track read ahead per deck
LOAD_CALM = float(os.environ.get("CZDJ_LOAD_CALM", "3"))      # after a deck load: wait up to this for swapping to stop
PWLOCK = os.environ.get("CZDJ_PWLOCK", "0") == "1"            # lock our pw-cat players' pages (libpwlock.so)
E_SAVE_THREADS = bool(int(os.environ.get("CZDJ_E_SAVE_THREADS", "0")))
E_SAVE_FADVISE = bool(int(os.environ.get("CZDJ_E_SAVE_FADVISE", "0")))
E_VIDEO_WARM = bool(int(os.environ.get("CZDJ_E_VIDEO_WARM", "0")))
PCM_CAP = 3 << 30                           # decoded audio kept on the card (oldest go first)
ZOOMS = (25, 50, 100)                       # waveform pixels per second
RANGES = (8, 16, 50)
HOLD = 0.35                                 # a key held this long repeats smoothly
NUDGE = 0.025                               # pitch bend while a nudge key is held (2.5%)
NUDGE_START = 0.012                         # the bend begins gently at 1.2%
NUDGE_RAMP = 0.8                            # ...and reaches NUDGE after 0.8 s held
# space: the auto mix's crossfader path, (bars, how far across at the end of them); 0 = all the outgoing deck,
# 0.5 = the centre, 1 = all the incoming one.
AUTO_PLAN = ((8, .25), (8, .25), (16, .5), (32, .5), (16, .75), (8, .75), (8, 1.0))
AUTO_BARS = sum(b for b, _ in AUTO_PLAN)    # 96


def plan_at(f, plan=AUTO_PLAN):
    """how far across the auto mix crossfader is at fraction f of the plan"""
    t, x = f * sum(b for b, _ in plan), 0.0
    for bars, y in plan:
        if t <= bars:
            return x + (y - x) * t / bars
        t, x = t - bars, y
    return 1.0


def plan_find(c, plan=AUTO_PLAN):
    """the earliest fraction of the plan at which the crossfader is c across (to start from where it is)"""
    t, x = 0.0, 0.0
    for bars, y in plan:
        if y >= c > x or (c <= x and y == x):
            return (t + (bars * (c - x) / (y - x) if y > x else 0)) / sum(b for b, _ in plan)
        t, x = t + bars, y
    return 1.0


# 0.3.134: the presets, saved as cfg automix = [{"name", "steps": [[bars, percent across], ...]}], automix_i
AM_PRESETS, AM_STEPS, AM_BARS, AM_NAME = 16, 16, 128, 40
AM_BUILTIN = (("Classic 96", tuple((b, int(round(y * 100))) for b, y in AUTO_PLAN)),
              ("Quick 32", ((4, 25), (4, 25), (8, 50), (8, 50), (4, 75), (4, 100))),
              ("Long 128", ((16, 25), (16, 25), (16, 50), (32, 50), (16, 75), (16, 75), (16, 100))),
              ("Cut 8", ((7, 0), (1, 100))))


def am_steps(v):
    """the steps v made valid (bars 1-128, 0-100 %, never backwards, ending at 100), or None"""
    out, x = [], 0
    for st in v if isinstance(v, (list, tuple)) else ():
        if not (isinstance(st, (list, tuple)) and len(st) == 2 and
                all(type(n) in (int, float) and -1e9 < n < 1e9 for n in st)):
            continue
        x = max(x, min(100, int(round(st[1]))))
        out.append([min(AM_BARS, max(1, int(round(st[0])))), x])
        if len(out) == AM_STEPS:
            break
    if not out:
        return None
    out[-1][1] = 100
    return out


def am_unique(name, taken):
    """name, with a number added when another preset has it"""
    t, n = name[:AM_NAME], 2
    while t in taken:
        tail = f" {n}"
        t, n = name[:AM_NAME - len(tail)] + tail, n + 1
    return t


def am_migrate(cfg):
    """validate and repair cfg's presets and the active one (an old config gets the built-in ones)"""
    out = []
    v = cfg.get("automix")
    for p in v if isinstance(v, list) else ():
        st = am_steps(p.get("steps")) if isinstance(p, dict) else None
        if st is None:
            continue
        name = p.get("name")
        name = name.strip() if isinstance(name, str) else ""
        out.append({"name": am_unique(name or f"Preset {len(out) + 1}", [q["name"] for q in out]),
                    "steps": st})
        if len(out) == AM_PRESETS:
            break
    if not out:
        out = [{"name": n, "steps": [list(x) for x in st]} for n, st in AM_BUILTIN]
    i = cfg.get("automix_i")
    cfg["automix"] = out
    cfg["automix_i"] = i if type(i) is int and 0 <= i < len(out) else 0


FONTS = {False: ["/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed.ttf", "C:/Windows/Fonts/arialn.ttf",
                 "C:/Windows/Fonts/arial.ttf"],
         True: ["/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed-Bold.ttf", "C:/Windows/Fonts/arialnb.ttf",
                "C:/Windows/Fonts/arialbd.ttf"]}


def font(size, bold=False):
    for p in FONTS[bold]:
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            pass
    return ImageFont.load_default()


F8, F9, F10, F8B, F9B, F10B, F12B, F14B = (font(8), font(9), font(10), font(8, True), font(9, True),
                                           font(10, True), font(12, True), font(14, True))
F11, F13 = font(11), font(13)
F4B, F7B = font(4, True), font(7, True)     # 0.3.76: Twin CDJ master column

# Matching large fonts for the native HDMI layer. Layout/fitting still uses the small fonts so the
# existing 8-row browser and all key handling stay identical.
HIFONTS = {}
if HIRES:
    for _name, _f in tuple(globals().items()):
        if re.fullmatch(r"F\d+B?", _name) and hasattr(_f, "size"):
            HIFONTS[id(_f)] = font(_f.size * SCALE, _name.endswith("B"))


def hifont(f):
    h = HIFONTS.get(id(f)) if f is not None else None
    if h is not None:
        return h
    if hasattr(f, "size"):
        p = getattr(f, "path", "") or ""
        h = HIFONTS.setdefault(id(f), font(f.size * SCALE, "bold" in p.lower()))
        return h
    return f

BG, PANEL, LINE = (8, 8, 12), (22, 22, 30), (50, 50, 64)
TXT, DIM, FAINT = (232, 232, 240), (135, 135, 155), (70, 70, 86)
DECK_COL = [(40, 170, 255), (40, 170, 255)]
CUE_COL, PLAY_COL, SYNC_COL, LOOP_COL = (255, 140, 0), (40, 220, 90), (60, 150, 255), (255, 190, 0)
CUE_LIGHT = (30, 125, 255)              # 0.3.40: the CUE button and cue markers are blue
# 0.3.39: waveform palettes (low, mid, high), picked in esc > Waveform colours; LOW_C/MID_C/HIGH_C follow it
WAVE_PALS = [("Classic", ((25, 95, 255), (255, 150, 30), (245, 245, 255))),
             ("RGB", ((235, 40, 50), (60, 220, 90), (80, 150, 255))),
             ("CDJ blue", ((20, 70, 190), (60, 170, 255), (215, 240, 255))),
             ("Fire", ((190, 25, 20), (255, 125, 0), (255, 235, 120))),
             ("Neon", ((180, 40, 255), (0, 225, 215), (255, 255, 255))),
             ("Mono", ((85, 85, 98), (165, 165, 178), (250, 250, 255))),
             ("Sunset", ((120, 30, 165), (255, 80, 90), (255, 205, 90))),
             ("Forest", ((15, 105, 45), (115, 210, 45), (240, 255, 170))),
             ("Ocean", ((15, 55, 130), (0, 170, 155), (165, 255, 220))),
             ("Candy", ((225, 35, 135), (255, 145, 205), (150, 235, 255))),
             ("Gold", ((135, 70, 10), (235, 165, 20), (255, 240, 185))),
             ("Purple", ((70, 30, 165), (165, 85, 255), (235, 210, 255))),
             ("Crimson", ((125, 10, 35), (235, 40, 60), (255, 190, 190))),
             ("Toxic", ((135, 0, 190), (85, 240, 20), (240, 255, 110))),
             ("Vapor", ((255, 55, 175), (135, 100, 255), (60, 240, 255))),
             ("Tropic", ((0, 135, 150), (255, 115, 40), (255, 235, 75))),
             # 0.3.191: appended only (saved cfg stores the index)
             ("Glacier", ((105, 205, 255), (70, 145, 230), (245, 250, 255))),
             ("Rose Gold", ((160, 55, 40), (240, 135, 95), (255, 228, 205))),
             ("Mint Ice", ((0, 130, 95), (75, 235, 195), (225, 255, 245))),
             ("Lavender", ((95, 60, 170), (175, 145, 255), (240, 232, 255))),
             ("Ember", ((150, 25, 10), (255, 115, 25), (255, 235, 185))),
             ("Lagoon", ((0, 85, 130), (30, 205, 225), (200, 255, 255))),
             ("Lemon", ((130, 115, 0), (235, 220, 45), (255, 252, 190))),
             ("Bubblegum", ((195, 25, 115), (255, 125, 195), (255, 232, 246))),
             ("Steel", ((45, 60, 78), (115, 145, 180), (235, 245, 255))),
             ("Copper", ((125, 50, 12), (225, 125, 45), (255, 228, 195))),
             ("Ultraviolet", ((75, 0, 125), (155, 65, 255), (225, 195, 255))),
             ("Seafoam", ((0, 100, 75), (60, 205, 155), (210, 255, 232))),
             ("Rust", ((115, 30, 15), (205, 85, 45), (255, 205, 165))),
             ("Sky", ((25, 95, 195), (85, 175, 255), (238, 250, 255))),
             ("White", ((195, 198, 210), (238, 240, 246), (255, 255, 255))),
             ("Paper", ((172, 165, 148), (226, 220, 202), (255, 255, 248))),
             ("Ivory", ((188, 172, 126), (240, 230, 188), (255, 255, 238))),
             ("Pearl", ((168, 178, 200), (220, 228, 240), (255, 255, 255))),
             ("Ash", ((112, 117, 128), (182, 188, 198), (250, 252, 255))),
             ("Platinum", ((150, 156, 168), (212, 218, 228), (255, 255, 255)))]
LOW_C, MID_C, HIGH_C = (np.array(c, np.uint8) for c in WAVE_PALS[0][1])
WAVE_BG = np.array((10, 10, 16), np.uint8)
KILL_COL = (230, 40, 40)
# 0.3.191: looks, esc > Display > Look. A look is a colour table: the chrome, the panels, the LCD, the jog's
# unlit ring, the wave background, the text and the accents. Pioneer (index 0) is the skin exactly as it was.
# 0.8.6: the twenty looks added in 0.8.4 were removed, so Pioneer is the only look; a saved look index falls
# back to it (App.look takes the index modulo the number of looks).
_DARK = dict(bg=(8, 8, 12), panel=(22, 22, 30), line=(50, 50, 64),
             txt=(232, 232, 240), dim=(135, 135, 155), faint=(70, 70, 86),
             deck=(27, 28, 33), mix=(14, 14, 17), lcd=(4, 7, 10), lcd_edge=(62, 64, 76),
             ring=(50, 50, 58), wave=(10, 10, 16), acc=(40, 170, 255),
             seg=(92, 178, 255), seg_red=(255, 72, 60), artist=(120, 170, 200), hdr=(92, 178, 255),
             hdr_red=(255, 72, 60),
             sel=(36, 52, 86), sel_txt=(255, 255, 255), sub=(170, 200, 225),
             pop=(12, 14, 22), over=(16, 16, 24), toast=(20, 20, 28), scan_sel=(40, 60, 100),
             good=(150, 230, 160), good_txt=(10, 10, 10), fold=(240, 210, 120), link=(120, 200, 255),
             bad=(255, 90, 90), warn=(255, 180, 40),
             mix_lab=(150, 150, 165), lab=(120, 120, 138), dark_txt=(135, 135, 155),
             ind=(175, 175, 185), ind_off=(90, 90, 105), bt=(80, 160, 255), hp=(60, 235, 110),
             cue=(255, 140, 0), play=(40, 220, 90), sync=(60, 150, 255), loop=(255, 190, 0),
             edge=(6, 6, 8), strip=(12, 12, 18), grid=(22, 22, 30), acc_txt=(0, 0, 0),
             loop_txt=(255, 190, 0), group=(28, 40, 64), trim=True,
             cell=(15, 15, 22), cell_on=(26, 34, 52), cell_sel=(255, 255, 255), cell_line=(72, 86, 112),
             key=(18, 18, 26), key_on=(30, 70, 45))


def _look(name, **kw):
    """one row of THEMES: Pioneer's colours, then this look's own colours"""
    t = dict(_DARK)
    t.update(kw)
    t["name"], t["light"] = name, False
    return t


THEMES = (
    _look("Pioneer"),)
LOOKS = tuple(t["name"] for t in THEMES)
# 0.3.191: the look's colours, set by set_look(); the values here are Pioneer's so imports see the old skin
HDR_C, HDR_RED = (92, 178, 255), (255, 72, 60)
SEL_BG, SEL_TXT, SUB_TXT = (36, 52, 86), (255, 255, 255), (170, 200, 225)
POP_BG, OVER_BG, TOAST_BG, SCAN_SEL = (12, 14, 22), (16, 16, 24), (20, 20, 28), (40, 60, 100)
GOOD_C, GOOD_TXT, FOLD_C, LINK_C = (150, 230, 160), (10, 10, 10), (240, 210, 120), (120, 200, 255)
BAD_C, WARN_C = (255, 90, 90), (255, 180, 40)
MIX_LAB, LAB_C, DARK_TXT = (150, 150, 165), (120, 120, 138), (135, 135, 155)
IND_C, IND_OFF_C, BT_C = (175, 175, 185), (90, 90, 105), (80, 160, 255)
EDGE, STRIP, GRID, ACC_TXT, LOOP_TXT = (6, 6, 8), (12, 12, 18), (22, 22, 30), (0, 0, 0), (255, 190, 0)
GROUP_BG = (28, 40, 64)
CELL_OFF, CELL_ON, CELL_SEL, CELL_LINE = (15, 15, 22), (26, 34, 52), (255, 255, 255), (72, 86, 112)
KEY_OFF, KEY_ON = (18, 18, 26), (30, 70, 45)
LIGHT, DM_CLEAR, TRIM = False, False, True
# 0.3.67: esc > View -> the CDJ screen. 0.8.0: the classic Controller view was removed;
# the two layouts are Twin CDJ (two side-by-side decks) and Twin CDJ Wide (full-width waveforms).
VIEWS = ("Twin CDJ Wide",)
CYBER = True
# 0.3.115: esc > Display > Colours; each view keeps its own choice. "Default" is the look as it was.
SCHEMES = (
    (("Default", None, None, None),
     ("Amber", (255, 175, 35), (255, 95, 45), (1.35, 1.1, 0.75)),
     ("Emerald", (40, 220, 120), (190, 230, 40), (0.8, 1.3, 0.95)),
     ("Crimson", (255, 75, 75), (255, 165, 90), (1.45, 0.8, 0.8)),
     ("Violet", (165, 115, 255), (255, 100, 215), (1.15, 0.85, 1.45)),
     ("Ice", (110, 220, 255), (225, 235, 255), (0.85, 1.1, 1.3)),
     ("Gold", (255, 205, 60), (230, 230, 210), (1.3, 1.12, 0.65)),
     ("Mint", (80, 235, 200), (255, 135, 130), (0.8, 1.2, 1.15)),
     ("Graphite", (210, 210, 220), (135, 150, 175), (0.75, 0.75, 0.78)),
     ("Midnight", (85, 140, 255), (40, 220, 230), (0.7, 0.8, 1.5)),
     ("Rose", (255, 130, 175), (255, 200, 120), (1.3, 0.9, 1.05))),
    (("Default", None, None, None),
     ("Sunset", (255, 140, 40), (230, 70, 170), (1.35, 0.9, 0.95)),
     ("Lime", (170, 240, 40), (255, 150, 30), (1.0, 1.25, 0.75)),
     ("Cobalt", (70, 120, 255), (120, 200, 255), (0.75, 0.9, 1.5)),
     ("Magma", (255, 90, 30), (255, 200, 40), (1.5, 0.85, 0.7)),
     ("Aqua", (30, 225, 215), (120, 160, 255), (0.75, 1.2, 1.25)),
     ("Grape", (195, 100, 255), (110, 230, 140), (1.2, 0.85, 1.35)),
     ("Copper", (240, 150, 90), (90, 210, 190), (1.35, 1.0, 0.75)),
     ("Arctic", (235, 245, 255), (80, 185, 255), (0.95, 1.1, 1.25)),
     ("Forest", (110, 200, 80), (235, 200, 110), (0.85, 1.15, 0.75)),
     ("Candy", (255, 105, 190), (90, 225, 255), (1.2, 0.95, 1.3))))
SCHEMES = (SCHEMES[1],)              # the one remaining view uses the Twin colour sets
TINT = None                 # the chosen scheme's panel tint (r, g, b), or None
# 0.8.7: esc > Display > Artist / Track / CDJ colour: each one separately, over the scheme
COLOUR_CHOICES = (("Default", None), ("White", (255, 255, 255)), ("Amber", (255, 175, 35)),
                  ("Emerald", (40, 220, 120)), ("Crimson", (255, 75, 75)), ("Violet", (165, 115, 255)),
                  ("Ice", (110, 220, 255)), ("Gold", (255, 205, 60)), ("Mint", (80, 235, 200)),
                  ("Rose", (255, 130, 175)), ("Sunset", (255, 140, 40)), ("Cobalt", (70, 120, 255)),
                  ("Lime", (170, 240, 40)), ("Magenta", (255, 100, 215)), ("Graphite", (210, 210, 220)))
COLOUR_ITEMS = {"Artist colour": "artist_c", "Track colour": "track_c", "CDJ colour": "cdj_c"}

# 0.3.140: the loop section's colour per scheme, chosen to stand out against it (others: LOOP_AMBER)
LOOP_AMBER = (255, 190, 0)
LOOP_COLS = {"Amber": (0, 200, 255), "Emerald": (255, 60, 200), "Crimson": (0, 230, 255),
             "Violet": (190, 255, 0), "Ice": (255, 120, 0), "Gold": (190, 90, 255), "Mint": (255, 80, 170),
             "Midnight": (255, 150, 0), "Rose": (0, 235, 190), "Sunset": (0, 220, 255), "Lime": (200, 70, 255),
             "Magma": (0, 210, 255), "Aqua": (255, 100, 60), "Grape": (255, 230, 0), "Copper": (0, 225, 255),
             "Arctic": (255, 140, 0), "Forest": (255, 80, 200), "Candy": (200, 255, 0)}


def push_loop_col():
    """hand LOOP_COL to the two C renderers"""
    for stem, fn in (("czmix", "cmix_loop_col"), ("czhdmi", "hd_loop_col")):
        name = stem + ".dll" if sys.platform == "win32" else "lib" + stem + ".so"
        try:
            getattr(C.CDLL(os.path.join(HERE, "bin", name)), fn)(*LOOP_COL)
        except (OSError, AttributeError) as exc:
            print("loop colour:", exc, file=sys.stderr, flush=True)
NEON_MIX, NEON_Y = (118, 84, 196), (226, 204, 74)        # 0.3.43: toned down


def _bb(xy, w=1):
    """the low-res box (x0, y0, x1, y1), end exclusive, that a PIL shape over xy can touch"""
    n = xy if isinstance(xy[0], (int, float)) else [v for p in xy for v in p]
    e = (w or 1) // 2
    return (int(math.floor(min(n[0::2]))) - e, int(math.floor(min(n[1::2]))) - e,
            int(math.ceil(max(n[0::2]))) + 1 + e, int(math.ceil(max(n[1::2]))) + 1 + e)


def _rgb(c):
    if isinstance(c, (tuple, list)):
        return tuple(int(v) for v in c[:3])
    if isinstance(c, str):
        from PIL import ImageColor
        return ImageColor.getrgb(c)[:3]
    return (int(c or 0),) * 3


_ROW = struct.Struct("8i")


class FastDraw(ImageDraw.ImageDraw):
    """ImageDraw whose text() pastes cached glyph masks (PIL text rendering is slow on the CM0).

    0.3.57 native HDMI (CZDJ_HIRES=1): everything is drawn at 320x170 as usual (the panel shows that).
    Beside it the drawer keeps `ov`, the text and 7-segment numbers as full-resolution overlays, whose
    low-res pastes wait until frame(): the image before them is the base NativeOut (czhdmi.c) scales by SCALE
    and blends the overlays over. A shape drawn over a waiting overlay bakes it first (pasted at low res and
    dropped, with any earlier overlay under it), so a menu still covers the text.
    Each overlay is [low-res box, key, X, Y, pixels, channels, rgb, (pos, paste source, paste mask),
    hd_frame row (ch, w, h, X, Y, r, g, b as int32 bytes), pixels' address].
    0.7.8: on the panel (no HDMI) the canvas is the numpy frame itself: no PIL image is made, so the
    frame is not copied into PIL and back every frame. The few shapes numpy cannot do exactly
    (rounded rectangles, ellipses, arcs, polygons) turn the canvas into a PIL image for the rest of it.
    """
    masks, lens = {}, {}
    cur = None                # native HDMI: the latest frame's drawer, taken by the screen
    dirty = None              # 0.3.71: or, from draw_mix_dirty, the latest DirtyFrame
    log = None                # 0.3.71: draw_lib records its calls here, to see that nothing changed
    himasks, hibytes = {}, 0  # (text, id(font)) -> full-resolution alpha mask, L, T, its address
    dm_keys = []              # the LCD strips in ovc, oldest first: (key, bytes)
    dm_bytes = 0
    lcd = False               # 0.3.114: text() draws LCD strips (dark, ghost dots) instead of bare dots
    ovc = {}                  # (what, where) -> its overlay, () when off the frame: most repeat every frame
    bakes = 0

    def __init__(self, img):
        if isinstance(img, np.ndarray):
            # 0.7.8: the panel's canvas: the frame is a numpy array, drawn in place
            self._np = img
            self._npp = img.ctypes.data
            self._pil = None
            self.img = img
            self.ov = self.fr = self.basearr = None
            self.panel_only = []        # 0.8.3: strips only the built-in panel sees (the HDMI clock lane draws those)
            self.palette = None
            self._image = None
            self.im = None
            self.draw = None
            self.mode = "RGB"
            self.ink = 0
            self.fill = False
            self.fontmode = "L"
            return
        super().__init__(img)
        self.img = img
        self.ov = self.fr = self.basearr = None
        self.panel_only = []        # 0.8.3: strips only the built-in panel sees (the HDMI clock lane draws those)
        self._np = None
        self._npp = None
        self._pil = img
        if HIRES:
            self.ov = []
            FastDraw.cur = self

    def _to_pil(self):
        """0.7.8: a shape the numpy canvas cannot do: the frame becomes a PIL image for the rest of it"""
        if self._np is None:
            return
        self._pil = Image.fromarray(self._np)
        self._np = None
        self.img = self._pil
        self._image = self._pil
        self.im = self._pil.im
        self.draw = Image.core.draw(self.im, 0)
        self.ink = self.draw.draw_ink(-1)
        self.palette = self._pil.palette

    def _np_shape(self, name, xy, a, kw):
        """0.7.8: the shapes the numpy canvas does exactly like PIL; the rest goes to PIL"""
        d = dict(zip(_NP_SHAPE_ARGS[name], a))
        d.update(kw)
        if name == "rectangle" and d.get("width", 1) == 1:
            fill, outline = d.get("fill"), d.get("outline")
            if (fill is None or isinstance(fill, tuple)) and (outline is None or isinstance(outline, tuple)) \
                    and not (xy[0] > xy[2] or xy[1] > xy[3]):
                return self._np_rect(xy, fill, outline)
        if name == "line" and d.get("width", 1) == 1:
            p = xy
            if len(p) == 4 and all(isinstance(v, int) for v in p):   # PIL's (x0, y0, x1, y1)
                p = ((p[0], p[1]), (p[2], p[3]))
            if len(p) == 2 and all(isinstance(v, int) for pt in p for v in pt):
                if p[0][1] == p[1][1]:
                    return self._np_hline(p, d.get("fill"))
                if p[0][0] == p[1][0]:
                    return self._np_vline(p, d.get("fill"))
        self._to_pil()
        return getattr(ImageDraw.ImageDraw, name)(self, xy, *a, **kw)

    def _np_rect(self, xy, fill, outline):
        """PIL's rectangle: the whole box filled, then a 1 px outline over its own edges"""
        x0, y0, x1, y1 = (int(v) for v in xy)
        hf = 0 if fill is None else 1
        ho = 0 if (outline is None or outline == fill) else 1
        CMIX.cmix_rect(self._npp, W, H, x0, y0, x1, y1, hf,
                       fill[0] if hf else 0, fill[1] if hf else 0, fill[2] if hf else 0,
                       ho, outline[0] if ho else 0, outline[1] if ho else 0, outline[2] if ho else 0)

    def _np_hline(self, p, fill):
        """PIL's 1 px horizontal line"""
        if fill is None:
            return
        fr = self._np
        h, w = fr.shape[:2]
        y = p[0][1]
        if y < 0 or y >= h:
            return
        x0, x1 = p[0][0], p[1][0]
        if x1 < x0:
            x0, x1 = x1, x0
        if x1 < 0 or x0 >= w:
            return
        if x0 < 0:
            x0 = 0
        if x1 >= w:
            x1 = w - 1
        fr[y, x0:x1 + 1] = fill

    def _np_vline(self, p, fill):
        """PIL's 1 px vertical line"""
        if fill is None:
            return
        fr = self._np
        h, w = fr.shape[:2]
        x = p[0][0]
        if x < 0 or x >= w:
            return
        y0, y1 = p[0][1], p[1][1]
        if y1 < y0:
            y0, y1 = y1, y0
        if y1 < 0 or y0 >= h:
            return
        if y0 < 0:
            y0 = 0
        if y1 >= h:
            y1 = h - 1
        fr[y0:y1 + 1, x] = fill

    def dm_paste(self, lo, arr, ptr, pos, clear):
        """0.7.8: an LCD strip over the frame: PIL's paste (the alpha blends it) or the numpy canvas"""
        if self._np is None:
            self.img.paste(lo, pos, lo if clear else None)
            return
        CMIX.cmix_rgba(self._npp, W, H, pos[0], pos[1], ptr, arr.shape[1], arr.shape[0],
                       1 if clear else 0)

    def textlength(self, s, font=None, **kw):
        if dm_able(s):
            return max(0, len(s) * 6 - 1)
        k = (s, id(font))
        v = self.lens.get(k)
        if v is None:
            if len(self.lens) > 4000:
                self.lens.clear()
            v = self.lens[k] = font.getlength(s)
        return v

    def text(self, xy, s, fill=None, font=None, **kw):
        if dm_able(s) and isinstance(fill, (tuple, list)):     # 0.3.114: the dot-matrix font
            if s.strip():
                rgb, clear = _fill_rgb(fill, self.lcd)            # 0.7.8: the colour is cached
                dm_text(self, int(round(xy[0])), int(round(xy[1])) + dm_dy(font), s, len(s),
                        rgb, clear=clear)
            return
        if self.log is not None:
            self.log.append((xy, s, id(font), fill, kw))
        k = (s, id(font))
        if self.ov is not None:                    # HIRES: the same text in the same place is one dict hit
            ck = (k, xy[0], xy[1], fill)
            e = self.ovc.get(ck)
            if e is not None:
                if e:
                    self.ov.append(e)
                return
        m = self.masks.get(k)
        if m is None:
            if len(self.masks) > 1500:
                self.masks.clear()
            l, t, r, b = font.getbbox(s)
            mk = Image.new("L", (max(1, r - l), max(1, b - t)))
            ImageDraw.Draw(mk).text((-l, -t), s, font=font, fill=255)
            marr = np.asarray(mk)
            m = self.masks[k] = (mk, l, t, marr, marr.ctypes.data)
        mk, l, t, marr, mptr = m
        pos = (int(round(xy[0])) + l, int(round(xy[1])) + t)
        if self.ov is None:
            if self._np is not None:               # 0.7.8: the text over the numpy frame
                if isinstance(fill, (tuple, list)) and len(fill) >= 3:
                    CMIX.cmix_mask(self._npp, W, H, pos[0], pos[1], mptr, marr.shape[1],
                                   marr.shape[0], int(fill[0]), int(fill[1]), int(fill[2]))
                    return
                self._to_pil()                     # a colour numpy cannot use
                self.img.paste(fill, pos, mk)
                return
            self.img.paste(fill, pos, mk)
            return
        if not s.strip():
            self._keep(ck, ())
            return
        hm = self.himasks.get(k)
        if hm is None:
            if FastDraw.hibytes > 6 << 20:
                FastDraw.himasks.clear()
                FastDraw.hibytes = 0
            hf = hifont(font)
            L, T, R, B = hf.getbbox(s)
            im = Image.new("L", (max(1, R - L), max(1, B - T)))
            ImageDraw.Draw(im).text((-L, -T), s, font=hf, fill=255)
            lw = (mk.size[0] + 1) * SCALE                  # the layout measured the small font: never wider
            if im.size[0] > lw:
                im = im.resize((lw, im.size[1]), _lanczos())
            a = np.ascontiguousarray(np.asarray(im))
            hm = self.himasks[k] = (a, L, T, a.ctypes.data)
            FastDraw.hibytes += a.size
        a, L, T, ptr = hm
        X, Y = int(round(xy[0] * SCALE)) + L, int(round(xy[1] * SCALE)) + T
        self._keep(ck, self._entry(("t",) + k, X, Y, a, ptr, 1, _rgb(fill), (pos, fill, mk), mk.size))

    def seg_char(self, c, h, col, pos):
        """HIRES: a 7-segment character at pos (low res), with its full-resolution twin as the overlay"""
        ck = ("g", c, h, col, pos)
        e = self.ovc.get(ck)
        if e is None:
            p, hi = seg_glyph(c, h, col), seg_glyph(c, h, col, SCALE)
            e = self._entry(("g", c, h, col), pos[0] * SCALE, pos[1] * SCALE, hi, hi.ctypes.data, 4, (0, 0, 0),
                            (pos, p, p), p.size)
            if len(self.ovc) > 2000:
                self.ovc.clear()
            self.ovc[ck] = e
        if e:
            self.ov.append(e)

    def sprite(self, p, pos):
        """0.3.61 HIRES: a Skin patch p (RGBA) at pos (low res), its full-resolution twin as the overlay"""
        ck = ("s", id(p), pos)
        e = self.ovc.get(ck)
        if e is None:
            hi = Skin.hires(p)
            lo = Image.fromarray(p, "RGBA")
            self._keep(ck, self._entry(("s", id(p)), pos[0] * SCALE, pos[1] * SCALE, hi, hi.ctypes.data, 4,
                                       (0, 0, 0), (pos, lo, lo), lo.size))
        elif e:
            self.ov.append(e)

    _NOP = None

    def live(self, key, hi, pos):
        """0.3.64 HIRES: a full-resolution patch made this frame (its low-res twin is already in the frame).
        0.3.70: JogHi's ready RGB565 patch is already packed, so it goes to hd_over as ch 2."""
        if FastDraw._NOP is None:
            FastDraw._NOP = Image.new("L", (1, 1), 0)
        ch = 2 if hi.ndim == 2 and hi.dtype == np.uint16 else 4
        e = self._entry(key, pos[0] * SCALE, pos[1] * SCALE, hi, hi.ctypes.data, ch, (0, 0, 0),
                        (pos, (0, 0, 0), FastDraw._NOP), (1, 1))
        if e:
            self.ov.append(e)

    def dm_patch(self, key, lo, hi, pos):
        """0.3.62 HIRES: a dot-matrix strip lo (PIL RGBA) at pos (low res), hi its round-dot twin"""
        ck = ("d", key, pos)
        e = self.ovc.get(ck)
        if e is None:
            dk = self.dm_keys                    # 0.3.87: scrolling titles must not pile up in ovc
            while dk and (len(dk) >= DM_KEEP or FastDraw.dm_bytes + hi.nbytes > DM_KEEP_BYTES):
                k_old, nb = dk.pop(0)
                FastDraw.dm_bytes -= nb
                old = self.ovc.pop(k_old, None)
                if old:
                    _LOW.pop(id(old), None)          # 0.3.112: else _box_rows keeps its full-res pixels
            dk.append((ck, hi.nbytes))
            FastDraw.dm_bytes += hi.nbytes
            self._keep(ck, self._entry(("d",) + key, pos[0] * SCALE, pos[1] * SCALE, hi, hi.ctypes.data, 4,
                                       (0, 0, 0), (pos, lo, lo), lo.size))
        elif e:
            self.ov.append(e)

    def _keep(self, ck, e):
        try:
            if len(self.ovc) > 2000:
                self.ovc.clear()
            self.ovc[ck] = e
        except TypeError:                          # an unhashable fill: no caching
            pass
        if e:
            self.ov.append(e)

    @staticmethod
    def _entry(key, X, Y, a, ptr, ch, rgb, low, lsize):
        """an overlay (see the class doc); () when it is off the frame"""
        S = SCALE
        lx, ly = low[0]
        x0, y0 = max(0, min(lx, X // S)), max(0, min(ly, Y // S))
        x1 = min(W, max(lx + lsize[0], -(-(X + a.shape[1]) // S)))
        y1 = min(H, max(ly + lsize[1], -(-(Y + a.shape[0]) // S)))
        if x1 > x0 and y1 > y0:
            return ((x0, y0, x1, y1), key + (X, Y, rgb), X, Y, a, ch, rgb, low,
                    _ROW.pack(ch, a.shape[1], a.shape[0], X, Y, *rgb), ptr)
        return ()

    def _bake(self, xy, w):
        try:
            bx0, by0, bx1, by1 = _bb(xy, w)
        except (TypeError, IndexError, ValueError):
            bx0, by0, bx1, by1 = 0, 0, W, H
        ov = self.ov
        hit, hs = [], set()                        # newest first: an earlier overlay under a baked one goes too
        for i in range(len(ov) - 1, -1, -1):
            x0, y0, x1, y1 = b = ov[i][0]
            if x0 < bx1 and bx0 < x1 and y0 < by1 and by0 < y1:
                hit.append(b)
                hs.add(i)
            elif hit and any(x0 < q[2] and q[0] < x1 and y0 < q[3] and q[1] < y1 for q in hit):
                hit.append(b)
                hs.add(i)
        if hs:
            FastDraw.bakes += len(hs)
            keep = []
            for i, o in enumerate(ov):             # the baked ones go into the image in drawing order
                if i in hs:
                    pos, src, mk = o[7]
                    self.img.paste(src, pos, mk)
                else:
                    keep.append(o)
            self.ov = keep

    def frame(self):
        """the finished frame (an array); in HIRES also keeps basearr, the frame without the waiting overlays"""
        if self._np is not None:                   # 0.7.8: the numpy canvas is the frame
            return self._np
        if self.ov is None:
            return np.asarray(self.img)
        self.basearr = np.asarray(self.img)
        po = self.panel_only
        if po:                                     # 0.8.3: the HDMI clock lane owns these boxes: basearr stays clean
            for pos, src in po:                    # the panel frame gets its LCD digits, the HDMI overlays never see them
                self.img.paste(src, pos)
        if not self.ov and not po:
            self.fr = self.basearr
            return self.fr
        for o in self.ov:
            pos, src, mk = o[7]
            self.img.paste(src, pos, mk)
        self.fr = np.asarray(self.img)
        return self.fr


class DirtyFrame:
    """0.3.71 CZDJ_DIRTY: what draw_mix_dirty changed. fr: the finished low-res frame (kept between frames),
    base: the same without the waiting overlays, ov: all waiting overlays, rects: the redrawn boxes."""
    __slots__ = ("fr", "base", "ov", "rects")

    def __init__(self, fr, base, ov, rects):
        self.fr, self.base, self.ov, self.rects = fr, base, ov, rects


# -- 0.3.75 CZDJ_CDRAW: helpers for the czmix v3 calls (wave, overview, dirty boxes, jog without numpy)
_PTR = {}                         # id(array) -> (weakref to it, its data address or None)
_LOW = {}                         # id(overlay) -> (overlay, its cmix_box row, its pixels)
_OVROW = struct.Struct("=8iQ")    # cmix_ov in czmix.c
_F4 = struct.Struct("4f")
_CUE_B = bytes(CUE_LIGHT)
_NP32 = type(np.float32(1) * 255) is np.float32      # NumPy 2 keeps float32 here, NumPy 1 goes to double
_JCOL = {}                        # (deck colour, downbeat red) -> the ring colours (float32 4x3, uint8 bytes)


def _ptr(a):
    """a.ctypes.data, cached (None when a is not contiguous): making the ctypes object costs more than the C call"""
    e = _PTR.get(id(a))
    if e is not None and e[0]() is a:
        return e[1]
    if len(_PTR) > 800:
        _PTR.clear()
    p = a.ctypes.data if a.flags.c_contiguous else None
    _PTR[id(a)] = (weakref.ref(a), p)
    return p


def _box_rows(ov):
    """(rows, n) for cmix_box: the low-res pastes of the overlays ov; None when one of them needs PIL"""
    if len(_LOW) > 600:                    # (it holds the overlays, with their full-res pixels)
        _LOW.clear()
    rows = []
    for o in ov:
        pos, src, mk = o[7]
        if mk is FastDraw._NOP:
            continue
        e = _LOW.get(id(o))
        if e is None or e[0] is not o:
            if o[5] == 1 and type(src) is tuple and mk.mode == "L":
                kind, rgb = 1, o[6]
            elif src is mk and mk.mode == "RGBA":
                kind, rgb = 4, (0, 0, 0)
            else:
                return None
            a = np.ascontiguousarray(np.asarray(mk))
            e = _LOW[id(o)] = (o, _OVROW.pack(kind, pos[0], pos[1], a.shape[1], a.shape[0], *rgb, a.ctypes.data), a)
        rows.append(e[1])
    return b"".join(rows), len(rows)


def _jog_col(c, red):
    k = (tuple(c), red)
    v = _JCOL.get(k)
    if v is None:
        col = np.tile(np.array(c, np.float32), (4, 1))
        if red:
            col[0] = (255, 60, 60)
        v = _JCOL[k] = (col, np.clip(col, 0, 255).astype(np.uint8).tobytes())
    return v


_NP_SHAPE_ARGS = {"rectangle": ("fill", "outline", "width"), "line": ("fill", "width"),
                  "rounded_rectangle": ("radius", "fill", "outline", "width"),
                  "ellipse": ("fill", "outline", "width"), "polygon": ("fill", "outline"),
                  "arc": ("start", "end", "fill", "width"), "point": ("fill",)}


def _fd_shape(name):
    plain = getattr(ImageDraw.ImageDraw, name)

    def f(self, xy, *a, **kw):
        if self.log is not None:
            self.log.append((name, xy, a, kw))
        if self.ov:
            self._bake(xy, kw.get("width", a[1] if name == "line" and len(a) > 1 else 1))
        if self._np is not None:                   # 0.7.8: the numpy canvas
            return self._np_shape(name, xy, a, kw)
        return plain(self, xy, *a, **kw)
    f.__name__ = name
    return f


for _n in ("rectangle", "line", "rounded_rectangle", "ellipse", "polygon", "arc", "point"):
    setattr(FastDraw, _n, _fd_shape(_n))


PITCH_STEPS = (0.02, 0.05, 0.1)   # 0.3.143: % of tempo per tap


def mmssf(s):
    """0.3.142: m:ss:ff, ff = CD frames, 75 a second"""
    f = max(0, int(s * 75))
    return f"{f // 4500}:{f // 75 % 60:02d}:{f % 75:02d}"


def mmss(s):
    s = max(0, int(s))
    return f"{s // 60}:{s % 60:02d}"


def fit_text(dr, t, font, maxw):
    t = str(t or "")
    if dr.textlength(t, font=font) <= maxw:
        return t
    while t and dr.textlength(t + "\u2026", font=font) > maxw:
        t = t[:-1]
    return t + "\u2026"


# 0.3.43: CDJ-100 style 7-segment numbers: blue lit segments over dim ghost 8s, slightly slanted, a soft glow
SEG_ON, SEG_RED = (92, 178, 255), (255, 72, 60)
SEG_CACHE = {}
SEG_DM = True                            # 0.3.66: numbers in the dot-matrix font (False: 7-segment)
_SEGS = {"0": "abcdef", "1": "bc", "2": "abged", "3": "abgcd", "4": "fgbc", "5": "afgcd", "6": "afgedc",
         "7": "abc", "8": "abcdefg", "9": "abcdfg", "-": "g", "+": "g", " ": ""}


def _seg_w(ch, h):
    return max(2, round(h * 0.22)) if ch in ".:" else round(h * 0.75) if ch == "%" else         round(h * 0.5) if ch in "+-" else round(h * 0.6)


def seg_glyph(ch, h, col, k=1):
    """one character as an RGBA patch, (w + 2) x (h + 2) times k: a 1 px border holds the glow"""
    key = (ch, h, col, k)
    p = SEG_CACHE.get(key)
    if p is not None:
        return p
    from PIL import ImageFilter
    s, w = 4 if k == 1 else 2 * k, _seg_w(ch, h)
    W2, H2 = (w + 2) * s, (h + 2) * s
    lit = Image.new("RGBA", (W2, H2), (0, 0, 0, 0))
    ghost = Image.new("RGBA", (W2, H2), (0, 0, 0, 0))
    sk = 0.11 * h                                          # slant: the top leans right by this many pixels

    def tx(x, y):
        return ((1 + x + sk * (1 - y / h)) * s, (1 + y) * s)
    t = max(1.2, h * 0.15)
    t2, g = t / 2, max(0.25, h * 0.035)
    L, R, T, M, B = t2, w - sk - t2, t2, h / 2, h - t2

    def hz(x1, x2, y):
        return [tx(*q) for q in ((x1 + g, y), (x1 + g + t2, y - t2), (x2 - g - t2, y - t2), (x2 - g, y),
                                 (x2 - g - t2, y + t2), (x1 + g + t2, y + t2))]

    def vt(x, y1, y2):
        return [tx(*q) for q in ((x, y1 + g), (x + t2, y1 + g + t2), (x + t2, y2 - g - t2), (x, y2 - g),
                                 (x - t2, y2 - g - t2), (x - t2, y1 + g + t2))]
    shapes = {"a": hz(L, R, T), "g": hz(L, R, M), "d": hz(L, R, B), "f": vt(L, T, M), "b": vt(R, T, M),
              "e": vt(L, M, B), "c": vt(R, M, B)}
    dl, dg = ImageDraw.Draw(lit), ImageDraw.Draw(ghost)
    on = col + (255,)
    if ch in _SEGS:
        gc = tuple(int(v * 0.16) + 8 for v in col) + (255,)
        for name, poly in shapes.items():
            if ch not in "+- ":                            # signs and the blank sign cell: no ghost 8
                dg.polygon(poly, fill=gc)
        for name in _SEGS[ch]:
            dl.polygon(shapes[name], fill=on)
        if ch == "+":
            cx = (L + R) / 2
            dl.polygon(vt(cx, M - (R - L) / 2 + g, M + (R - L) / 2 - g), fill=on)
    elif ch in ".:":
        for y in ((B,) if ch == "." else (h * 0.3, h * 0.72)):
            dl.polygon([tx(w / 2 - sk * 0.3 - t2, y - t2), tx(w / 2 - sk * 0.3 + t2, y - t2),
                        tx(w / 2 - sk * 0.3 + t2, y + t2), tx(w / 2 - sk * 0.3 - t2, y + t2)], fill=on)
    elif ch == "%":
        r = h * 0.17
        for cx, cy in ((r + 0.3, r + 0.3), (w - sk - r - 0.3, h - r - 0.3)):
            dl.polygon([tx(cx - r, cy - r), tx(cx + r, cy - r), tx(cx + r, cy + r), tx(cx - r, cy + r)], fill=on)
        dl.line([tx(w - sk - 0.5, 0.5), tx(0.5, h - 0.5)], fill=on, width=max(1, int(t * s * 0.7)))
    a = np.array(lit.getchannel("A"), np.float32)
    glow = np.array(lit.getchannel("A").filter(ImageFilter.GaussianBlur(s * 0.9)), np.float32) * 0.55
    base = Image.alpha_composite(ghost, lit)
    arr = np.array(base, np.float32)
    ga = glow / 255
    aa = arr[..., 3] / 255
    outa = aa + ga * (1 - aa)
    for c in range(3):                                     # glow under the segments, in the lit colour
        arr[..., c] = (arr[..., c] * aa + col[c] * ga * (1 - aa)) / np.maximum(outa, 1e-6)
    arr[..., 3] = outa * 255
    del a
    big = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGBA").convert("RGBa")
    p = big.resize(((w + 2) * k, (h + 2) * k), getattr(getattr(Image, "Resampling", Image), "LANCZOS")).convert("RGBA")
    if k > 1:
        p = np.ascontiguousarray(np.asarray(p))       # native HDMI twin, blended by czhdmi
    if len(SEG_CACHE) > 300:
        SEG_CACHE.clear()
    SEG_CACHE[key] = p
    return p


def seg_width(text, h):
    if SEG_DM:
        return len(text) * 6 - 1
    return sum(_seg_w(c, h) for c in text) + max(0, len(text) - 1)


def seg_text(dr, x, y, text, h, col=None):
    """paste text as 7-segment glyphs with (x, y) the top-left of the first cell; returns the end x"""
    col = SEG_ON if col is None else col
    img = getattr(dr, "img", None)
    if SEG_DM and img is not None:                     # 0.3.66: the dot-matrix font instead
        dm_text(dr, int(round(x)), int(y) + (h - 9) // 2, text, len(text), col)
        return int(round(x)) + len(text) * 6 - 1
    if img is None:
        dr.text((x, y - 2), text, font=F12B if h >= 10 else F10B, fill=col)
        return x + dr.textlength(text, font=F12B if h >= 10 else F10B)
    x = int(round(x))
    if getattr(dr, "ov", None) is not None:            # 0.3.57: a full-resolution twin for the HDMI
        y = int(y) - 1
        for c in text:
            dr.seg_char(c, h, col, (x - 1, y))
            x += _seg_w(c, h) + 1
        return x - 1
    for c in text:
        p = seg_glyph(c, h, col)
        img.paste(p, (x - 1, int(y) - 1), p)
        x += _seg_w(c, h) + 1
    return x - 1


def clock_text(dr, x, y, text, col):
    """0.3.146: a time ending in frames, as two strips: "-m:ss:" (new once a second) and "ff" (75 in all)"""
    head = text[:-2]
    seg_text(dr, x, y, head, 9, col)
    seg_text(dr, x + len(head) * 6, y, text[-2:], 9, col)


# ------------------------------------------------------------------------------------- dot-matrix LCD
# 0.3.62: the track titles on a 5x7 dot-matrix LCD (HD44780 style, unlit dots faintly visible).
# Panel: 1 px dots, 6 px cells. NATIVE 1080: the same strip with round dots, one overlay per title.
DM_BG, DM_GHOST = (4, 7, 10), (14, 24, 34)
ARTIST_C = (120, 170, 200)
ART_PINK_BASE = (255, 120, 200)
ART_PINK = ART_PINK_BASE                      # 0.8.2: the artist name in the Wide header
DM_FONT = {k: v.split() for k, v in dict(
    A="01110 10001 10001 10001 11111 10001 10001", B="11110 10001 10001 11110 10001 10001 11110",
    C="01110 10001 10000 10000 10000 10001 01110", D="11100 10010 10001 10001 10001 10010 11100",
    E="11111 10000 10000 11110 10000 10000 11111", F="11111 10000 10000 11110 10000 10000 10000",
    G="01110 10001 10000 10111 10001 10001 01111", H="10001 10001 10001 11111 10001 10001 10001",
    I="01110 00100 00100 00100 00100 00100 01110", J="00111 00010 00010 00010 00010 10010 01100",
    K="10001 10010 10100 11000 10100 10010 10001", L="10000 10000 10000 10000 10000 10000 11111",
    M="10001 11011 10101 10101 10001 10001 10001", N="10001 10001 11001 10101 10011 10001 10001",
    O="01110 10001 10001 10001 10001 10001 01110", P="11110 10001 10001 11110 10000 10000 10000",
    Q="01110 10001 10001 10001 10101 10010 01101", R="11110 10001 10001 11110 10100 10010 10001",
    S="01111 10000 10000 01110 00001 00001 11110", T="11111 00100 00100 00100 00100 00100 00100",
    U="10001 10001 10001 10001 10001 10001 01110", V="10001 10001 10001 10001 10001 01010 00100",
    W="10001 10001 10001 10101 10101 10101 01010", X="10001 10001 01010 00100 01010 10001 10001",
    Y="10001 10001 10001 01010 00100 00100 00100", Z="11111 00001 00010 00100 01000 10000 11111",
    **{"0": "01110 10001 10011 10101 11001 10001 01110", "1": "00100 01100 00100 00100 00100 00100 01110",
       "2": "01110 10001 00001 00010 00100 01000 11111", "3": "11111 00010 00100 00010 00001 10001 01110",
       "4": "00010 00110 01010 10010 11111 00010 00010", "5": "11111 10000 11110 00001 00001 10001 01110",
       "6": "00110 01000 10000 11110 10001 10001 01110", "7": "11111 00001 00010 00100 01000 01000 01000",
       "8": "01110 10001 10001 01110 10001 10001 01110", "9": "01110 10001 10001 01111 00001 00010 01100",
       " ": "00000 00000 00000 00000 00000 00000 00000", "/": "00000 00001 00010 00100 01000 10000 00000",
       "-": "00000 00000 00000 11111 00000 00000 00000", ":": "00000 01100 01100 00000 01100 01100 00000",
       ".": "00000 00000 00000 00000 00000 01100 01100", ",": "00000 00000 00000 00000 01100 00100 01000",
       "'": "01100 00100 01000 00000 00000 00000 00000", '"': "01010 01010 01010 00000 00000 00000 00000",
       "!": "00100 00100 00100 00100 00100 00000 00100", "?": "01110 10001 00001 00010 00100 00000 00100",
       "(": "00010 00100 01000 01000 01000 00100 00010", ")": "01000 00100 00010 00010 00010 00100 01000",
       "[": "01110 01000 01000 01000 01000 01000 01110", "]": "01110 00010 00010 00010 00010 00010 01110",
       "&": "01100 10010 10100 01000 10101 10010 01101", "+": "00000 00100 00100 11111 00100 00100 00000",
       "#": "01010 01010 11111 01010 11111 01010 01010", "%": "11000 11001 00010 00100 01000 10011 00011",
       "_": "00000 00000 00000 00000 00000 00000 11111", "=": "00000 00000 11111 00000 11111 00000 00000",
       "*": "00000 00100 10101 01110 10101 00100 00000", "@": "01110 10001 00001 01101 10101 10101 01110",
       "$": "00100 01111 10100 01110 00101 11110 00100", "~": "00000 00000 01000 10101 00010 00000 00000",
       "<": "00010 00100 01000 10000 01000 00100 00010", ">": "01000 00100 00010 00001 00010 00100 01000",
       ";": "00000 01100 01100 00000 01100 00100 01000", "\u2026": "00000 00000 00000 00000 00000 00000 10101",
       "\u00b1": "00100 00100 11111 00100 00100 00000 11111"}).items()}
DM_FOLD = {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-", "|": "/",
           "{": "(", "}": ")", "\\": "/", "^": "'", "`": "'", "·": "-", "▸": ">", "•": "*", "\u2212": "-"}
DM_CACHE = {}
DM_BYTES = [0]                                  # 0.8.31: bytes of the hi-res strips in DM_CACHE
DM_CACHE_BYTES = 8 << 20                        # 0.8.31: and a cap on them (256 x 400 KB reached ~100 MB)
DM_KEEP = 256                                   # strips kept, and no more than DM_KEEP_BYTES of
DM_KEEP_BYTES = 20 << 20                        # full-res pixels (a 36 cell strip: 280 KB at SCALE 6)
MARQ_HOLD, MARQ_RATE, MARQ_GAP = 2.0, 4.0, "    "   # 0.3.87: s still at the start, characters / s


def marquee_win(text, cols, t):
    """marquee() plus the source offset of the window (to colour individual characters)"""
    if len(text) <= cols:
        return text, 0
    loop = text + MARQ_GAP
    t %= MARQ_HOLD + len(loop) / MARQ_RATE
    k = int(max(0.0, t - MARQ_HOLD) * MARQ_RATE) % len(loop)
    return (loop + text)[k:k + cols], k


def marquee(text, cols, t):
    """the cols characters of text to show t seconds after it appeared: still, one pass, still again..."""
    if len(text) <= cols:
        return text
    loop = text + MARQ_GAP
    t %= MARQ_HOLD + len(loop) / MARQ_RATE
    k = int(max(0.0, t - MARQ_HOLD) * MARQ_RATE) % len(loop)
    return (loop + text)[k:k + cols]



DM_FONT.update({k: tuple(v.split()) for k, v in {
    "\u25cf": "00000 01110 11111 11111 11111 01110 00000", "\u25cb": "00000 01110 10001 10001 10001 01110 00000",
    "\u25c0": "00010 00110 01110 11110 01110 00110 00010", "\u25b6": "01000 01100 01110 01111 01110 01100 01000",
    "\u2713": "00000 00001 00010 10100 01000 00000 00000", "\u2605": "00100 00100 11111 01110 01110 11011 10001",
}.items()})
DM_FONT.update({"↑": ("00100", "01110", "10101", "00100", "00100", "00100", "00100"),
                "↓": ("00100", "00100", "00100", "00100", "10101", "01110", "00100"),
                "←": ("00000", "00100", "01000", "11111", "01000", "00100", "00000"),
                "→": ("00000", "00100", "00010", "11111", "00010", "00100", "00000")})


DM_NAME = ("ZeroJ", "ZJ")   # 0.3.133: the one word shown in mixed case
DM_FONT.update({k: tuple(v.split()) for k, v in {
    "": "00000 00000 01110 10001 11111 10000 01110",     # e
    "": "00000 00000 10110 11001 10000 10000 10000",     # r
    "": "00000 00000 01110 10001 10001 10001 01110",     # o
}.items()})


def dm_fold(ch):
    """one character as a dot-matrix glyph name: accents dropped, unknown -> a blank cell"""
    ch = DM_FOLD.get(ch, ch).upper()
    if ch in DM_FONT:
        return ch
    import unicodedata
    b = unicodedata.normalize("NFKD", ch)[:1].upper()
    return b if b in DM_FONT else " "


DM_TILES = {}        # 0.3.75: per glyph pieces of the strips, so a new string costs no PIL shapes


def _dm_dot():
    """one round dot's coverage, SCALE x SCALE, 4x supersampled"""
    t = DM_TILES.get("dot")
    if t is None:
        q = SCALE * 4
        im = Image.new("L", (q, q))
        r = q * 0.42
        ImageDraw.Draw(im).ellipse((q / 2 - r, q / 2 - r, q / 2 + r, q / 2 + r), fill=255)
        t = DM_TILES["dot"] = np.asarray(im.resize((SCALE, SCALE), _lanczos()), np.int32)
    return t


def _dm_tile(g, col):
    """the hi-res cell (6 x 9 dots, RGBA) of the glyph g"""
    k = ("hi", g, col)
    t = DM_TILES.get(k)
    if t is None:
        S = SCALE
        bg = np.array(DM_BG, np.int32)
        ink = np.array([[col if b == "1" else DM_GHOST for b in r] for r in DM_FONT[g]], np.int32)
        ink = ink.repeat(S, 0).repeat(S, 1) - bg
        t = np.empty((9 * S, 6 * S, 4), np.uint8)
        t[:] = DM_BG + (255,)
        t[S:8 * S, :5 * S, :3] = bg + (ink * np.tile(_dm_dot(), (7, 5))[..., None] + 127) // 255
        if len(DM_TILES) > 1200:
            DM_TILES.clear()
        DM_TILES[k] = t
    return t


def _dm_hi(txt, col):
    """the hi-res strip of the glyphs txt"""
    a = np.concatenate([_dm_tile(g, col) for g in txt], axis=1)
    return np.ascontiguousarray(a[:, :(len(txt) * 6 - 1) * SCALE])


def _dm_cell(g, col):
    """the 5 x 7 low-res dots of g"""
    k = (g, col)
    t = DM_TILES.get(k)
    if t is None:
        t = DM_TILES[k] = np.array([[col if b == "1" else DM_GHOST for b in r] for r in DM_FONT[g]], np.uint8)
    return t


_FILL_RGB = {}


def _fill_rgb(fill, lcd):
    """0.7.8: a text's colour as a tuple and the dot-matrix clear flag (cached)"""
    k = (fill if type(fill) is tuple else tuple(fill), lcd)
    v = _FILL_RGB.get(k)
    if v is None:
        if len(_FILL_RGB) > 500:
            _FILL_RGB.clear()
        rgb = tuple(int(c) for c in fill[:3])
        v = _FILL_RGB[k] = (rgb, (not lcd) or (DM_CLEAR and max(rgb) < 230)
                            or max(fill[:3]) < 64)   # dark text sits on a coloured box
    return v


_DM_ARR = {}


def _dm_arr(lo):
    """0.7.8: an LCD strip's pixels as an array (the PIL image it was made from)"""
    a = _DM_ARR.get(id(lo))
    if a is None:
        if len(_DM_ARR) > 400:
            _DM_ARR.clear()
        a = _DM_ARR[id(lo)] = np.ascontiguousarray(np.asarray(lo))
    return a


def dm_able(s):
    """can every character of s be shown in the dot-matrix font? (else the TrueType font is used)"""
    v = DM_ABLE.get(s)
    if v is None:
        if len(DM_ABLE) > 4000:
            DM_ABLE.clear()
        v = DM_ABLE[s] = all(c.isspace() or dm_fold(c) != " " for c in s)
    return v


DM_ABLE, DM_DY = {}, {}


def dm_dy(font):
    """the strip's y for a text drawn at y in font: the dots centred where the capitals were"""
    v = DM_DY.get(id(font))
    if v is None:
        t, b = font.getbbox("H")[1::2] if font is not None else (2, 9)
        v = DM_DY[id(font)] = int((t + b) / 2 - 4)
    return v


def dm_strip(text, cols, col=SEG_ON, clear=False, gap=None):
    """an LCD strip of cols cells (6 x 9 px each, the dots on rows 1..7): (PIL RGBA, hi-res RGBA array).
    0.8.31: gap, an RGB: the 1 px column between cells in that colour, so one strip of n cells is the
    same picture as n one-cell strips drawn 6 px apart over that colour"""
    k = (text, cols, col, clear, gap)
    v = DM_CACHE.pop(k, None)
    if v is not None:
        DM_CACHE[k] = v                             # 0.8.31: used again: now the newest, evicted last
        return v
    named = text.replace(*DM_NAME)
    txt = [dm_fold(c) for c in named[:cols]] + [" "] * max(0, cols - len(text))
    w, h = cols * 6 - 1, 9
    lo = np.empty((h, w, 4), np.uint8)
    lo[:] = DM_BG + (255,)
    for i, g in enumerate(txt):
        if CDRAW:
            lo[1:8, i * 6:i * 6 + 5, :3] = _dm_cell(g, col)
            continue
        rows = DM_FONT[g]
        for y in range(7):
            r = rows[y]
            for x in range(5):
                lo[1 + y, i * 6 + x, :3] = col if r[x] == "1" else DM_GHOST
    hi = None
    if HIRES:
        hi = _dm_hi(txt, col)
    if clear:                                       # bare dots: nothing but the lit ones is painted
        lit = np.array([[b == "1" for b in r] for g in txt for r in DM_FONT[g]]).reshape(len(txt), 7, 5)
        lo[..., 3] = 0
        for i in range(len(txt)):
            lo[1:8, i * 6:i * 6 + 5, 3] = lit[i] * 255
        if hi is not None:
            S = SCALE
            dot = np.tile(_dm_dot(), (7, 5))
            hi = hi.copy()
            hi[..., :3] = col
            hi[..., 3] = 0
            for i in range(len(txt)):
                a = (lit[i].repeat(S, 0).repeat(S, 1) * dot).astype(np.uint8)
                hi[S:8 * S, i * 6 * S:(i * 6 + 5) * S, 3] = a
    if gap is not None and not clear and cols > 1:
        lo[:, 5::6, :3] = gap
        if hi is not None:
            S = SCALE
            hi = np.array(hi)                       # own copy: _dm_hi may hand back shared tiles
            for i in range(cols - 1):
                hi[:, (i * 6 + 5) * S:(i * 6 + 6) * S, :3] = gap
    v = (Image.fromarray(lo, "RGBA"), hi, lo, lo.ctypes.data)   # 0.7.8: the array too, for the canvas
    nb = (hi.nbytes if hi is not None else 0) + lo.nbytes
    while DM_CACHE and (len(DM_CACHE) >= DM_KEEP or DM_BYTES[0] + nb > DM_CACHE_BYTES):
        old = DM_CACHE.pop(next(iter(DM_CACHE)))
        DM_BYTES[0] -= (old[1].nbytes if old[1] is not None else 0) + old[2].nbytes
    DM_CACHE[k] = v
    DM_BYTES[0] += nb
    return v


def dm_text(dr, x, y, text, cols, col=None, clear=False, gap=None):
    """an LCD strip at (x, y) (top-left, low res): the panel pastes it, NATIVE 1080 overlays its twin"""
    col = SEG_ON if col is None else col
    if DM_CLEAR and max(col[:3]) < 230:              # 0.3.191: a light look: dark dots straight on the panel
        clear = True
    if cols <= 0:
        return
    if clear:
        gap = None                                   # see-through gaps already
    lo, hi, arr, ptr = dm_strip(text, cols, col, clear, gap)
    pos = (int(x), int(y))
    if getattr(dr, "log", None) is not None:
        dr.log.append(("dm", pos, text, cols, col, clear, gap))
    if getattr(dr, "ov", None) is not None and hi is not None:
        dr.dm_patch((text, cols, col, clear, gap), lo, hi, pos)
    else:
        dr.dm_paste(lo, arr, ptr, pos, clear)   # 0.7.8: the numpy canvas pastes it itself


# ------------------------------------------------------------------------------------- Pioneer skin
# 0.3.36: CDJ/DJM-style controls. Each control is drawn once, 4x supersampled, into an RGB patch over
# its panel colour; a frame only copies small arrays (no PIL shapes per frame on the CM0).
DECK_BG, MIX_BG = (27, 28, 33), (14, 14, 17)
LCD_BG, LCD_EDGE = (4, 7, 10), (62, 64, 76)
RING_OFF = (50, 50, 58)
FILT_NEG, FILT_POS = (170, 90, 255), (60, 220, 230)
MVOL_C, MVOL_LIT = None, (225, 225, 235)                # 0.3.94: the master level knob; no value arc


def _lanczos():
    return getattr(getattr(Image, "Resampling", Image), "LANCZOS")


def _arc(dr, box, a0, a1, **kw):
    """PIL arc for any a0 < a1 in degrees (0 = 3 o'clock, clockwise); split where it crosses 360"""
    a0, a1 = a0 % 360, a0 % 360 + (a1 - a0)
    if a1 <= 360:
        dr.arc(box, a0, a1, **kw)
    else:
        dr.arc(box, a0, 360, **kw)
        dr.arc(box, 0, a1 - 360, **kw)


def _chamf(dr, x0, y0, x1, y1, c, fill):
    """a box with its top-left and bottom-right corners cut at 45 degrees"""
    dr.polygon([(x0 + c, y0), (x1, y0), (x1, y1 - c), (x1 - c, y1), (x0, y1), (x0, y0 + c)], fill=fill)


MINI_FONT = {k: v.split() for k, v in {
    "C": "111 100 100 100 111", "U": "101 101 101 101 111", "E": "111 100 111 100 111",
    "L": "100 100 100 100 111", "O": "111 101 101 101 111", "P": "111 101 111 100 100",
    "0": "111 101 101 101 111", "1": "010 110 010 010 111", "2": "111 001 111 100 111",
    "3": "111 001 111 001 111", "4": "101 101 111 001 001", "5": "111 100 111 001 111",
    "6": "111 100 111 101 111", "7": "111 001 001 001 001", "8": "111 101 111 101 111",
    "9": "111 101 111 001 111", "/": "001 001 010 100 100", ".": "000 000 000 000 010"}.items()}


def dot_label(dr, cx, cy, text, pitch, col, big=False):
    """text in square-ish dots centred on (cx, cy); pitch: one low-res pixel in the painter's units.
    big: the 5x7 font, else 3x5. The origin snaps to the low-res grid so the panel stays sharp."""
    glyphs = [(DM_FONT if big else MINI_FONT).get(c) for c in text]
    if not text or any(g is None for g in glyphs):
        return
    gw, gh = (5, 7) if big else (3, 5)
    x0 = round((cx - (len(text) * (gw + 1) - 1) * pitch / 2) / pitch) * pitch
    y0 = round((cy - gh * pitch / 2) / pitch) * pitch
    d = pitch * (0.9 if pitch >= 8 else 1.0)
    for i, g in enumerate(glyphs):
        for r, row in enumerate(g):
            for c, b in enumerate(row):
                if b == "1":
                    x, y = x0 + (i * (gw + 1) + c) * pitch, y0 + r * pitch
                    dr.rectangle((x, y, x + d - 1, y + d - 1), fill=col)


class Skin:
    SS = 4
    cache = {}

    @classmethod
    def _make(cls, w, h, bg, paint):
        s = cls.SS
        im = Image.new("RGBA", (w * s, h * s), tuple(bg) + (0,))   # 0.3.42: RGBA, blended by App.put
        paint(ImageDraw.Draw(im), s)
        p = np.array(im.resize((w, h), _lanczos()))
        if HIRES:                                                  # 0.3.61: kept to draw again at full res
            cls.paints[id(p)] = (p, w, h, bg, paint)
        return p

    paints, hic = {}, {}

    @classmethod
    def hires(cls, p):
        """0.3.61 NATIVE 1080: the patch p painted again at SCALE (2x supersampled), RGBA, contiguous"""
        v = cls.hic.get(id(p))
        if v is not None and v[0] is p:
            return v[1]
        _, w, h, bg, paint = cls.paints[id(p)]
        hi = cls.paint_hi(w, h, bg, paint)
        if len(cls.hic) > 160:                  # 0.3.64: knobs have many states; about 4 MB at most
            cls.hic.clear()
            FastDraw.ovc.clear()
        cls.hic[id(p)] = (p, hi)
        return hi

    @staticmethod
    def paint_hi(w, h, bg, paint):
        """paint(dr, s) at 2*SCALE, lanczos to SCALE: an RGBA array, contiguous"""
        s = 2 * SCALE
        im = Image.new("RGBA", (w * s, h * s), tuple(bg) + (0,))
        paint(ImageDraw.Draw(im), s)
        return np.ascontiguousarray(np.array(im.resize((w * SCALE, h * SCALE), _lanczos())))

    @classmethod
    def knob(cls, q, col, ring, kill, lit=False, uni=False):
        """13x13 DJM knob; q in -20..20 (0 = centre detent) turns the pointer; 0.3.191: no arcs round
        it, col is the control's colour and lit (F / X adjust) makes the body and its outline brighter"""
        k = ("knob", q, col, ring, kill, lit, uni)
        p = cls.cache.get(k)
        if p is None:
            def paint(dr, s):
                def bright(c):
                    return tuple(int(v * 0.7 + 255 * 0.3) for v in c)
                if CYBER:
                    return cls._knob_cyber(dr, s, q, col and bright(col), ring, kill, uni, lit)
                # 0.3.191: no arcs round the knob: the pointer alone shows the value, `lit` brightens the body
                c, r2 = 6.5 * s, 4.1 * s
                a = 270 + q / 20 * 135                              # uni is kept in the signature, unused
                dr.ellipse((c - r2, c - r2, c + r2, c + r2),
                           fill=(160, 22, 22) if kill else (86, 86, 96) if lit else (62, 62, 70),
                           outline=bright(ring) if lit and not kill else (110, 110, 122), width=max(1, s // 2))
                h = 2.2 * s
                dr.ellipse((c - h - s, c - h - s, c + h - s, c + h - s),
                           fill=(205, 40, 40) if kill else (105, 105, 118) if lit else (78, 78, 88))
                ra = math.radians(a)
                dr.line((c + 1.0 * s * math.cos(ra), c + 1.0 * s * math.sin(ra),
                         c + r2 * math.cos(ra), c + r2 * math.sin(ra)), fill=bright((250, 250, 252)), width=int(1.2 * s))
            p = cls.cache[k] = cls._make(13, 13, MIX_BG, paint)
        return p

    @staticmethod
    def _knob_cyber(dr, s, q, col, ring, kill, uni=False, lit=False):
        """0.3.191: the neon value arc is gone; the pointer shows the value and `lit` brightens the body"""
        c, r2 = 6.5 * s, 3.9 * s
        a = 270 + q / 20 * 135
        dr.ellipse((c - r2, c - r2, c + r2, c + r2),
                   fill=(150, 15, 60) if kill else (46, 40, 82) if lit else (18, 16, 34),
                   outline=(255, 60, 110) if kill else tuple(min(255, int(v * 0.6 + 110)) for v in ring)
                   if lit else (84, 70, 135), width=max(1, s // 2))
        ra = math.radians(a)
        pc = tuple(int(v * 0.7 + 255 * 0.3) for v in (225, 250, 255))
        dr.line((c + 0.6 * s * math.cos(ra), c + 0.6 * s * math.sin(ra),
                 c + r2 * math.cos(ra), c + r2 * math.sin(ra)), fill=pc, width=int(1.2 * s))

    @classmethod
    def disc(cls, kind, lit, size=28):
        """CDJ CUE / PLAY button (drawn at 28 px, scaled to size): rubber disc, its ring lit blue / green"""
        k = ("disc", kind, lit, size)
        p = cls.cache.get(k)
        if p is None:
            col = CUE_LIGHT if kind == "cue" else PLAY_COL
            def paint(dr, s0):
                s = s0 * size / 28
                if CYBER:
                    return cls._disc_cyber(dr, s, kind, lit, col, s0, size >= 24)
                c = 14 * s
                def circ(r, **kw):
                    dr.ellipse((c - r, c - r, c + r, c + r), **kw)
                circ(13.8 * s, fill=(10, 10, 12))
                if lit:
                    circ(13.6 * s, fill=tuple(int(v * 0.35) for v in col))
                circ(12.6 * s, fill=col if lit else tuple(int(v * 0.28) for v in col))
                circ(10.4 * s, fill=(36, 36, 41))
                circ(9.2 * s, fill=(48, 48, 54))
                dr.ellipse((c - 7.5 * s, c - 8.6 * s, c + 5.5 * s, c + 2 * s), fill=(56, 56, 63))
                tc = (245, 245, 250) if lit else (150, 150, 162)
                if kind == "cue":
                    dot_label(dr, c, c, "CUE", s0, tc, big=size >= 24)
                else:
                    u = s
                    dr.polygon([(c - 6.5 * u, c - 4 * u), (c - 6.5 * u, c + 4 * u), (c - 0.5 * u, c)], fill=tc)
                    dr.rectangle((c + 1.5 * u, c - 4 * u, c + 3.2 * u, c + 4 * u), fill=tc)
                    dr.rectangle((c + 4.8 * u, c - 4 * u, c + 6.5 * u, c + 4 * u), fill=tc)
            p = cls.cache[k] = cls._make(size, size, DECK_BG, paint)
        return p

    @staticmethod
    def _disc_cyber(dr, s, kind, lit, col, s0, big):
        """neon ring with a halo when lit, a dark glass centre"""
        c = 14 * s

        def circ(r, **kw):
            dr.ellipse((c - r, c - r, c + r, c + r), **kw)
        if lit:
            for i in range(12):                                   # halo: faint at the edge, brighter inwards
                circ((14 - i * 0.2) * s, fill=tuple(col) + (int(8 + i * 5),))
        circ(11.8 * s, fill=col if lit else tuple(int(v * 0.34) for v in col))
        circ(10.5 * s, fill=(8, 7, 18))
        circ(9.6 * s, fill=(20, 18, 36))
        dr.arc((c - 7.6 * s, c - 7.6 * s, c + 7.6 * s, c + 7.6 * s), 200, 250,
               fill=tuple(int(v * 0.5) for v in col) if lit else (44, 40, 70), width=int(max(1, s // 2)))
        tc = tuple(min(255, v // 3 + 175) for v in col) if lit else tuple(int(v * 0.55) for v in col)
        if kind == "cue":
            dot_label(dr, c, c, "CUE", s0, tc, big)
        else:
            u = s
            dr.polygon([(c - 6.5 * u, c - 4 * u), (c - 6.5 * u, c + 4 * u), (c - 0.5 * u, c)], fill=tc)
            dr.rectangle((c + 1.5 * u, c - 4 * u, c + 3.2 * u, c + 4 * u), fill=tc)
            dr.rectangle((c + 4.8 * u, c - 4 * u, c + 6.5 * u, c + 4 * u), fill=tc)

    JOG = 46                                         # 0.3.47 jog wheel box (the platter is 41 px across)
    JOG_N = 90                                       # rotation steps (4 degrees)

    @classmethod
    def set_jog(cls, n):
        """0.3.75: the jog's size for the current view (caches are keyed by size, JogHi's are dropped)"""
        if n != cls.JOG:
            cls.JOG = n
            JogHi.m = None
            JogHi.pl.clear()
            JogHi.st.clear()
            JogHi.pb.clear()

    @classmethod
    def hub_w(cls):
        """the hub's size in low-res pixels (even; cmix_jog uses the same formula)"""
        return (24 * cls.JOG // 46 + 1) & ~1

    @classmethod
    def jog(cls, step):
        """0.3.47: the CDJ jog platter at rotation step: a dark bezel, the LED ring track (the glow is laid
        over it per frame), a silver flange with finger ridges and a white position mark, black rubber inside;
        the hub (centre display) is drawn over it. Lit from the top left; the lighting does not turn."""
        k = ("jog", step, cls.JOG)
        p = cls.cache.get(k)
        if p is None:
            p = cls.cache[k] = cls._make(cls.JOG, cls.JOG, DECK_BG, cls.jog_paint(step * 360.0 / cls.JOG_N))
        return p

    @classmethod
    def jog_paint(cls, a0, mark=True):
        """the platter's paint at angle a0; mark: the white position mark (0.3.64: hd_jog draws it at full res)"""
        n = cls.JOG
        if True:
            def paint(dr, s):
                s = s * n / 46
                c = 23 * s

                def circ(r, **kw):
                    dr.ellipse((c - r * s, c - r * s, c + r * s, c + r * s), **kw)

                def pt(r, a):
                    ra = math.radians(a)
                    return c + r * s * math.sin(ra), c - r * s * math.cos(ra)
                circ(22.2, fill=(6, 6, 8))
                circ(21.4, fill=(20, 20, 24))                         # LED ring track
                circ(19.0, fill=(8, 8, 10))
                circ(18.4, fill=(96, 98, 108))                        # silver flange, lit from the top left
                dr.ellipse((c - 18.4 * s, c - 18.4 * s, c + 17.0 * s, c + 17.0 * s), fill=(168, 170, 180))
                circ(17.6, fill=(140, 142, 152))
                for i in range(30):                                   # finger ridges
                    a = a0 + i * 12
                    dr.line((*pt(15.3, a), *pt(17.7, a)), fill=(78, 80, 90), width=int(1.1 * s))
                circ(15.2, fill=(10, 10, 12))
                circ(14.6, fill=(34, 34, 39))                         # black rubber, fine grooves
                for i in range(40):
                    a = a0 + 4.5 + i * 9
                    dr.line((*pt(12.8, a), *pt(14.3, a)), fill=(24, 24, 28), width=int(0.8 * s))
                if mark:
                    dr.line((*pt(12.6, a0), *pt(18.2, a0)), fill=(250, 250, 255), width=int(1.7 * s))
                circ(12.4, fill=(6, 6, 8))
        return paint

    @classmethod
    def jog_glow(cls):
        """0.3.47: alpha maps of the jog's LED ring, one per beat of the bar (beat 1 at the top, clockwise)"""
        g = cls.cache.get(("jog_glow", cls.JOG))
        if g is None:
            n = cls.JOG
            yy, xx = (np.mgrid[0:n, 0:n].astype(np.float32) + 0.5 - n / 2) * (46 / n)
            r = np.hypot(xx, yy)
            th = np.degrees(np.arctan2(xx, -yy)) % 360
            core = np.clip(1.2 - np.abs(r - 20.2) / 0.85, 0, 1)
            halo = 0.5 * np.exp(-((r - 20.2) / 1.9) ** 2)
            a = np.clip(np.maximum(core, halo), 0, 1)
            arcs = []
            for i in range(4):
                dist = np.abs((th - (i * 90 + 45) + 180) % 360 - 180)
                arcs.append((a * np.clip((41.5 - dist) / 2.0 + 0.5, 0, 1))[:, :, None])
            g = cls.cache[("jog_glow", n)] = np.array(arcs, np.float32)
        return g

    @classmethod
    def jog_lit(cls, step):
        """0.3.50: the platter at step with the CDJ playhead arc and its fading trail baked in (RGB)"""
        k = ("jogl", step, cls.JOG)
        p = cls.cache.get(k)
        if p is None:
            pa = step * 360.0 / cls.JOG_N
            rr, th = cls.jog_ring()
            band = np.clip((2.2 - np.abs(rr - 13.7)) / 0.8, 0, 1)
            beh = (pa - th) % 360.0
            ah = np.where(beh <= 180.0, np.clip((12.0 - beh) / 3.0, 0, 1), 0.0)
            at = np.where(beh <= 180.0, np.clip(1 - beh / 100.0, 0, 1) ** 2 * 0.55, 0.0)
            ahd = np.clip(1 - np.abs((th - pa + 180) % 360 - 180) / 12.0, 0, 1)
            aw = (band * np.maximum(np.maximum(ah, at), ahd))[:, :, None]
            pl = cls.jog(step)
            a = pl[:, :, 3:4].astype(np.float32) / 255
            rgb = np.array(DECK_BG, np.float32) * (1 - a) + pl[:, :, :3] * a
            p = cls.cache[k] = (rgb * (1 - aw) + 255.0 * aw + 0.5).astype(np.uint8)
        return p

    @classmethod
    def jog_sparse(cls):
        """0.3.50: glow pixels (flat index, alpha, arc) and cue-band pixels (flat index, radius, angle)"""
        g = cls.cache.get(("jog_sparse", cls.JOG))
        if g is None:
            m = cls.jog_glow()[:, :, :, 0]
            tot = m.sum(0).ravel()
            gi = np.nonzero(tot > 0.004)[0]
            arc = m.reshape(4, -1)[:, gi].argmax(0)
            rr, th = cls.jog_ring()
            ci = np.nonzero(np.abs(rr.ravel() - 13.7) < 2.0)[0]
            g = cls.cache[("jog_sparse", cls.JOG)] = (gi, np.minimum(tot[gi], 1)[:, None].astype(np.float32), arc,
                                           ci, rr.ravel()[ci], th.ravel()[ci])
        return g

    @classmethod
    def jog_sparse_c(cls):
        """C-friendly copy of jog_sparse(): int32 indices, flat float32 arrays (cached)."""
        g = cls.cache.get(("jog_sparse_c", cls.JOG))
        if g is None:
            gi, ga, arc, ci, cr, cth = cls.jog_sparse()
            g = cls.cache[("jog_sparse_c", cls.JOG)] = (np.ascontiguousarray(gi, np.int32),
                                             np.ascontiguousarray(ga, np.float32).ravel(),
                                             np.ascontiguousarray(arc, np.int32),
                                             np.ascontiguousarray(ci, np.int32),
                                             np.ascontiguousarray(cr, np.float32),
                                             np.ascontiguousarray(cth, np.float32))
        return g

    @classmethod
    def jog_hub_px(cls, loop_lab, loop_on, pfl):
        """0.3.50: the hub's pixels (flat index into its 24x24 box) pre-blended over the platter's hole"""
        k = ("hubpx", loop_lab, loop_on, pfl, cls.JOG)
        g = cls.cache.get(k)
        if g is None:
            h = cls.jog_hub(loop_lab, loop_on, pfl).reshape(-1, 4)
            i = np.nonzero(h[:, 3] > 0)[0]
            a = h[i, 3:4].astype(np.float32) / 255
            g = cls.cache[k] = (i, (np.array((6, 6, 8), np.float32) * (1 - a) + h[i, :3] * a + 0.5).astype(np.uint8))
        return g

    @classmethod
    def jog_hub_px_c(cls, loop_lab, loop_on, pfl):
        """int32 hub indices for cmix_jog (cached alongside the RGB values)."""
        k = ("hubpxc", loop_lab, loop_on, pfl, cls.JOG)
        g = cls.cache.get(k)
        if g is None:
            hi = cls.jog_hub_px(loop_lab, loop_on, pfl)[0]
            g = cls.cache[k] = np.ascontiguousarray(hi, np.int32)
        return g

    @classmethod
    def jog_ring(cls):
        """0.3.48: radius and angle (clockwise from 12 o'clock) maps of the jog display ring, 46x46 float32"""
        g = cls.cache.get(("jog_ring", cls.JOG))
        if g is None:
            n = cls.JOG
            yy, xx = (np.mgrid[0:n, 0:n].astype(np.float32) + 0.5 - n / 2) * (46 / n)
            g = cls.cache[("jog_ring", n)] = (np.hypot(xx, yy).astype(np.float32),
                                         (np.degrees(np.arctan2(xx, -yy)) % 360).astype(np.float32))
        return g

    @classmethod
    def jog_hub(cls, loop_lab, loop_on, pfl):
        """0.3.47: the jog's centre display (24 px): LOOP and its size (orange when looping), the headphone
        cue under them (yellow when cued)"""
        w = cls.hub_w()
        k = ("hub", loop_lab, loop_on, pfl, w)
        p = cls.cache.get(k)
        if p is None:
            def paint(dr, s):
                s = s * w / 24
                c = 12 * s
                dr.ellipse((0, 0, 24 * s - 1, 24 * s - 1), fill=(4, 4, 6))
                dr.ellipse((0.8 * s, 0.8 * s, 23.2 * s, 23.2 * s), fill=(12, 16, 26))
                lc = LOOP_COL if loop_on else tuple(int(v * 0.6) for v in LOOP_COL)   # 0.3.63: dimmer when off
                for txt, y in (("LOOP", c - 7.6 * s), (str(loop_lab), c - 2.0 * s)) if loop_lab else ():
                    dot_label(dr, c, y, txt, s * 24 / w, lc)
                ic = HP_ADJ if pfl == 2 else (255, 215, 50) if pfl else (78, 70, 40)
                cy = (5.6 if loop_lab else -1.0) * s        # 0.3.86: 13.6 x 9; centred without the loop
                dr.arc((c - 6.2 * s, c + cy - 4.2 * s, c + 6.2 * s, c + cy + 6.2 * s), 180, 360, fill=ic,
                       width=int(1.5 * s))
                for x in (c - 6.8 * s, c + 3.6 * s):
                    dr.rounded_rectangle((x, c + cy - 0.4 * s, x + 3.2 * s, c + cy + 4.6 * s), 1.2 * s, fill=ic)
            p = cls.cache[k] = cls._make(w, w, (12, 16, 26), paint)
        return p

    @classmethod
    def mst_phones(cls, lit):
        """0.3.94 Twin CDJ: 11x9 headphones under the master knob, yellow when the master is cued"""
        k = ("mst_phones", lit)
        p = cls.cache.get(k)
        if p is None:
            def paint(dr, s):
                ic = HP_ADJ if lit == 2 else (255, 215, 50) if lit else (78, 70, 40)
                dr.arc((0.6 * s, 0.4 * s, 10.4 * s, 10 * s), 180, 360, fill=ic, width=int(1.3 * s))
                for x in (0.2 * s, 8.0 * s):
                    dr.rounded_rectangle((x, 4.2 * s, x + 2.8 * s, 8.8 * s), 1 * s, fill=ic)
            p = cls.cache[k] = cls._make(11, 9, PANEL, paint)
        return p

    @classmethod
    def phones(cls, lit):
        """0.3.41: the headphone CUE button (was PFL), 35x12: "CUE" inside a headphone outline"""
        k = ("phones", lit)
        p = cls.cache.get(k)
        if p is None:
            def paint(dr, s):
                if CYBER:
                    col = NEON_Y
                    ic = (12, 10, 22) if lit else tuple(int(v * 0.75) for v in col)
                    _chamf(dr, 0, 0, 35 * s - 1, 12 * s - 1, 3 * s, col if lit else tuple(int(v * 0.5) for v in col))
                    if not lit:
                        _chamf(dr, s, s, 34 * s - 1, 11 * s - 1, 2.6 * s, (12, 10, 24))
                else:
                    col = (255, 215, 50)
                    bgc = col if lit else (40, 40, 46)
                    ic = (14, 14, 16) if lit else tuple(int(v * 0.8) for v in col)
                    dr.rounded_rectangle((0, 0, 35 * s - 1, 12 * s - 1), 2 * s, fill=bgc,
                                         outline=bgc if lit else (12, 12, 14), width=s)
                    if not lit:
                        dr.line((2 * s, 1.2 * s, 33 * s, 1.2 * s), fill=(62, 62, 70), width=s // 2)
                cx = 17.5 * s
                dr.arc((cx - 13.5 * s, 1.4 * s, cx + 13.5 * s, 20 * s), 200, 340, fill=ic, width=int(1.2 * s))
                for x in (cx - 15 * s, cx + 12.6 * s):                    # ear cups
                    dr.rounded_rectangle((x, 5 * s, x + 2.4 * s, 10.6 * s), 1 * s, fill=ic)
                dot_label(dr, cx, 7.2 * s, "CUE", s, ic)
            p = cls.cache[k] = cls._make(35, 12, DECK_BG, paint)
        return p

    @classmethod
    def cap(cls, w, h, tint=None):
        """fader cap: brushed grey, a dark centre line (tint: the auto mix's orange)"""
        k = ("cap", w, h, tint)
        p = cls.cache.get(k)
        if p is None:
            base = np.array(tint or ((92, 84, 140) if CYBER else (200, 200, 208)), np.float32)
            p = np.empty((h, w, 3), np.float32)
            for y in range(h):
                p[y] = base * (1.08 - 0.32 * y / max(1, h - 1))
            p[0, :], p[-1, :], p[:, 0], p[:, -1] = base * 0.45, base * 0.3, base * 0.4, base * 0.4
            mark = (230, 250, 255) if CYBER and not tint else (20, 20, 24)     # 0.3.42 Cyber: a lit centre line
            if w > h:
                p[h // 2, 1:-1] = mark
            else:
                p[1:-1, w // 2] = mark
            p = cls.cache[k] = np.clip(p, 0, 255).astype(np.uint8)
        return p

    @classmethod
    def cap_rgba(cls, w, h, tint=None):
        """0.3.64 HIRES: the cap as an RGBA patch (same pixels) whose full-res twin is painted smooth"""
        k = ("capa", w, h, tint)
        p = cls.cache.get(k)
        if p is None:
            lo = cls.cap(w, h, tint)
            p = np.ascontiguousarray(np.dstack((lo, np.full((h, w), 255, np.uint8))))
            base = np.array(tint or ((92, 84, 140) if CYBER else (200, 200, 208)), np.float32)
            mark = (230, 250, 255) if CYBER and not tint else (20, 20, 24)

            def paint(dr, s):
                X, Y = w * s, h * s
                dr.rounded_rectangle((0, 0, X - 1, Y - 1), 1.1 * s, fill=tuple(int(v * 0.38) for v in base))
                e = int(0.55 * s)
                for y in range(e, Y - e):           # brushed: lighter at the top
                    f = 1.08 - 0.32 * min(1.0, max(0.0, (y / s - 0.5) / max(1, h - 1)))
                    dr.line((e, y, X - 1 - e, y), fill=tuple(int(min(255, v * f)) for v in base))
                dr.line((e, e, X - 1 - e, e), fill=tuple(int(min(255, v * 1.2)) for v in base), width=max(1, s // 4))
                lw = max(1, int(0.7 * s))
                if w > h:
                    dr.line((e, Y / 2, X - 1 - e, Y / 2), fill=mark, width=lw)
                else:
                    dr.line((X / 2, e, X / 2, Y - 1 - e), fill=mark, width=lw)
            cls.paints[id(p)] = (p, w, h, MIX_BG, paint)
            cls.cache[k] = p
        return p

    @classmethod
    def master_meter(cls, n=20):
        """0.3.76: meter(n) widened to 4 px, for the left and right master columns"""
        p = cls.cache.get(("master_meter", n))
        if p is None:
            p = cls.cache["master_meter", n] = tuple(np.repeat(a[:, :1], 4, axis=1) for a in cls.meter(n))
        return p

    @classmethod
    def meter(cls, n):
        """(lit, unlit) LED strips of n segments (3 px: 2 lit + 1 gap), green / amber / red"""
        k = ("meter", n)
        p = cls.cache.get(k)
        if p is None:
            lit = np.zeros((n * 3, 3, 3), np.uint8)
            dim = np.zeros((n * 3, 3, 3), np.uint8)
            for i in range(n):
                f = (i + 1) / n
                c = (255, 45, 40) if f > 0.88 else (255, 190, 30) if f > 0.7 else (40, 225, 90)
                y = n * 3 - (i + 1) * 3
                lit[y:y + 2] = c
                dim[y:y + 2] = tuple(v // 6 + 6 for v in c)
            p = cls.cache[k] = (lit, dim)
        return p


def tx(di, x, w):
    """0.3.75 Twin CDJ: a w-wide box at x on deck A, mirrored for deck B"""
    return x if di == 0 else W - x - w


def tdx(di, x):
    """0.3.115: a place among a deck's own controls: the same layout on both sides"""
    return x + di * 216


HOT_KEYS = {k: (i // 4, i % 4) for i, k in enumerate("12347890")}
HOT_HOLD = 2.0
HOT_TAP = 0.5            # a set pad let go within this jumps
HOT_COLS = [CUE_COL, PLAY_COL, (255, 150, 30), (200, 80, 255)]      # pads A-D (set_look recolours A/B)


def twin_pad(di, j):
    """0.3.75 Twin CDJ: (x, width) of hot-cue pad j; A..D stay left to right on both decks"""
    x, w = ((3, 23), (28, 23), (53, 23), (78, 23))[j]
    return tdx(di, x), w


class JogHi:
    """0.3.64 NATIVE 1080: the jog wheel composed each frame at full resolution by czhdmi's hd_jog:
    the panel behind, the platter (9 paintings: the ridges repeat every 36 degrees), the position mark,
    the playhead arc + trail, the LED ring glow, the cue dot and the hub. Two buffers a deck (the HDMI
    worker reads the last frame's while this one is made); nothing is made again while nothing changed."""
    L, tried, m, pl, st, pb, bgv = None, False, None, {}, {}, {}, 0
    ver = itertools.count(1)          # 0.3.71: patch keys never repeat, also after st.clear() (a look change)
    # 0.3.71: the full-res composes of this frame, run by the HDMI thread just before it blends them
    # (CZDJ_JOGASYNC=0: at once, on the drawing thread)
    later, pending = os.environ.get("CZDJ_JOGASYNC", "1") != "0", []
    split = fast = False              # 0.3.70: split / RGB565 fast path (CZDJ_JOGSPLIT=0: old one-call path)

    @classmethod
    def lib(cls):
        if not cls.tried:
            cls.tried = True
            try:
                L = C.CDLL(os.path.join(HERE, "bin", "czhdmi.dll" if sys.platform == "win32" else "libczhdmi.so"))
                if L.hd_version() >= 4:
                    vp, i, f = C.c_void_p, C.c_int, C.c_float
                    L.hd_jog.argtypes = [vp, vp, vp, i, f, f, i, f, i, vp, vp, vp, i, f, vp,
                                         i, vp, vp, vp, vp, vp, vp, i, i, i]
                    L.hd_jog.restype = None
                    if os.environ.get("CZDJ_JOGSPLIT", "1") != "0":
                        if L.hd_version() >= 6:
                            # 0.3.70: preblend the nine platters, then write ready RGB565 for hd_over.
                            L.hd_jog565_pre.argtypes = [vp, vp, vp, vp, i]
                            L.hd_jog565.argtypes = [vp, vp, vp, vp, i, f, f, i, f, i, vp, vp, vp, i, f, vp,
                                                    i, vp, vp, vp, vp, vp, vp, i, i, i]
                            L.hd_jog565_pre.restype = L.hd_jog565.restype = None
                            cls.fast = True
                        elif L.hd_version() >= 5:
                            # The static half depends only on the step and the background under the wheel.
                            L.hd_jog_static.argtypes = [vp, vp, vp, i, f, f, i, i, vp, vp, vp]
                            L.hd_jog_finish.argtypes = [vp, i, i, vp, vp, vp, i, f, vp, i, vp, vp, vp, vp, vp, vp,
                                                       i, i, i]
                            L.hd_jog_static.restype = L.hd_jog_finish.restype = None
                            cls.split = True
                    cls.L = L
            except Exception as e:
                print(f"JogHi: {e!r}", file=sys.stderr, flush=True)
        return cls.L

    @classmethod
    def maps(cls):
        """full-res glow (index, alpha, arc) and playhead band (index, radius, angle), as Skin.jog_glow/ring"""
        if cls.m is None:
            S, n = SCALE, Skin.JOG * SCALE
            yy, xx = ((np.mgrid[0:n, 0:n].astype(np.float32) + 0.5) / S - Skin.JOG / 2) * (46 / Skin.JOG)
            r = np.hypot(xx, yy)
            th = np.degrees(np.arctan2(xx, -yy)) % 360
            a = np.maximum(np.clip(1.2 - np.abs(r - 20.2) / 0.85, 0, 1), 0.5 * np.exp(-((r - 20.2) / 1.9) ** 2))
            m = np.array([a * np.clip((41.5 - np.abs((th - (i * 90 + 45) + 180) % 360 - 180)) / 2.0 + 0.5, 0, 1)
                          for i in range(4)], np.float32).reshape(4, -1)
            tot = m.sum(0)
            gi = np.nonzero(tot > 0.004)[0]
            bi = np.nonzero(np.abs(r.ravel() - 13.7) < 2.2)[0]
            cls.m = (np.ascontiguousarray(gi, np.int32), (np.minimum(tot[gi], 1) * 255 + 0.5).astype(np.uint8),
                     np.ascontiguousarray(m[:, gi].argmax(0), np.uint8), np.ascontiguousarray(bi, np.int32),
                     np.ascontiguousarray(r.ravel()[bi], np.float32), np.ascontiguousarray(th.ravel()[bi], np.float32))
        return cls.m

    @classmethod
    def plat(cls, step):
        v = step % 9
        p = cls.pl.get(v)
        if p is None:
            p = cls.pl[v] = Skin.paint_hi(Skin.JOG, Skin.JOG, DECK_BG, Skin.jog_paint(v * 4.0, False))
        return p

    @classmethod
    def prebase(cls, uk, under, step):
        """(ready RGB565, RGB888 scratch seed) for one platter painting over one panel patch"""
        k = (uk, step % 9)
        p = cls.pb.get(k)
        if p is None:
            n = Skin.JOG * SCALE
            # 0.8.33: drop patches of an older background, and keep at most 4 panel spots (2 decks x 2
            # views); C holds its own references (Scroller.jkeep, the args tuple), so this frees only spares
            if not any(o[0] == uk for o in cls.pb):
                uks = list(dict.fromkeys(o[0] for o in cls.pb if o[0][0] == cls.bgv))[-3:]
                for o in [o for o in cls.pb if o[0] not in uks]:
                    del cls.pb[o]
            p = cls.pb[k] = (np.zeros((n, n), np.uint16), np.zeros((n, n, 3), np.uint8))
            cls.L.hd_jog565_pre(p[0].ctypes.data, p[1].ctypes.data, under.ctypes.data,
                                cls.plat(step).ctypes.data, n)
        return p

    @classmethod
    def warm(cls):
        cls.bgv += 1                          # make_bg: a new background behind the wheels
        if cls.lib():
            cls.maps()
            for v in range(9):
                cls.plat(v)

    sm = None                         # 0.3.108: (maps(), bi, brr, bth sorted by angle) for the jog thread

    @classmethod
    def cargs(cls, app, d, jx, jy, hub, bg=None):
        """0.3.108: Scroller.jog()'s arguments for one deck: the C jog thread draws it from the clock"""
        S, n = SCALE, Skin.JOG * SCALE
        base = app.bg if bg is None else bg
        uk = (cls.bgv, id(bg) if bg is not None else 0, jx, jy)
        pre = [cls.pb.get((uk, v)) for v in range(9)]
        if None in pre:
            under = np.ascontiguousarray(np.repeat(np.repeat(base[jy:jy + Skin.JOG, jx:jx + Skin.JOG], S, 0), S, 1))
            pre = [cls.prebase(uk, under, v) for v in range(9)]
        m = cls.maps()
        if cls.sm is None or cls.sm[0] is not m:
            o = np.argsort(m[5], kind="stable")
            cls.sm = (m,) + tuple(np.ascontiguousarray(a[o]) for a in m[3:6])
        gi, ga, garc = m[:3]
        bi, brr, bth = cls.sm[1:]
        hh = Skin.hires(hub)
        loaded, run, lp = bool(d.loaded), d.playing or d.preview, d.loop
        t0 = d.vis_t if d.vis is not None else time.monotonic()
        k = d.idx
        ints = (jx * S, jy * S, n, len(bi), len(gi), hh.shape[1], (Skin.JOG // 2 - Skin.hub_w() // 2) * S,
                int(loaded), int(bool(d.playing)))
        dbl = (d.heard() / SR if loaded else 0.0, d.rate_now if loaded and run else 0.0, t0,
               lp[0] / SR if lp else 0.0, lp[1] / SR if lp else 0.0, d.grid0, d.bpm / 60.0,
               d.cue / SR if loaded else 0.0, app.jog_a[k], app.jog_v[k], app.jog_t, float(S) * Skin.JOG / 46)
        arrs = [p[0] for p in pre] + [p[1] for p in pre] + [bi, brr, bth, gi, ga, garc, hh]
        cols = _jog_col(DECK_COL[k], False)[1][:12] + _jog_col(DECK_COL[k], True)[1][:12] + bytes(CUE_LIGHT)
        return ints, dbl, [_ptr(a) for a in arrs], cols, (jx, jy, jx + Skin.JOG, jy + Skin.JOG), arrs

    @classmethod
    def frame(cls, app, d, jx, jy, step, lv, col, ca, hub, bg=None):
        """("J" / "J5", deck, version, full-res patch) for FastDraw.live (bg: Twin CDJ)"""
        S, n = SCALE, Skin.JOG * SCALE
        g = cls.st.get(d.idx)
        if g is None:
            px = np.zeros((n, n), np.uint16) if cls.fast else np.zeros((n, n, 4), np.uint8)
            g = cls.st[d.idx] = [None, 0, [px, px.copy()], 0, None, None, None, None,
                                 np.zeros((n, n, 3 if cls.fast else 4), np.uint8)]
        uk = (cls.bgv, id(bg) if bg is not None else 0, jx, jy)
        if g[5] != uk:
            g[5] = uk
            base = app.bg if bg is None else bg
            g[6] = np.ascontiguousarray(np.repeat(np.repeat(base[jy:jy + Skin.JOG, jx:jx + Skin.JOG], S, 0), S, 1))
            g[0] = g[7] = None
        quick = type(lv) is bytes      # 0.3.75 (fast only): lv = 4 floats, col = the ring colours, both as bytes
        if quick:
            cf = col
            v = _F4.unpack(lv)
            v = (v[0] * 255, v[1] * 255, v[2] * 255, v[3] * 255)
            if _NP32:
                v = _F4.unpack(_F4.pack(*v))
            dyn = ((int(v[0]), int(v[1]), int(v[2]), int(v[3])), cf, None if ca is None else int(ca * 4), id(hub))
            cc = _CUE_B
        else:
            cf = np.ascontiguousarray(np.clip(col, 0, 255), np.uint8).ravel()
            dyn = (tuple(int(v * 255) for v in lv), cf.tobytes(),
                   None if ca is None else int(ca * 4), id(hub))
            cc = np.array(CUE_LIGHT, np.uint8)
        ho = (Skin.JOG // 2 - Skin.hub_w() // 2) * S
        sk46 = float(S) * Skin.JOG / 46   # full-res pixels per 46 px-unit
        a0 = step * 360.0 / Skin.JOG_N
        hh = Skin.hires(hub)
        lvf = lv if quick else np.ascontiguousarray(lv, np.float32)
        if cls.fast:
            # 0.3.70: the platter-over-panel blend is cached per (panel, painting); every frame
            # copies that seed and repacks only the pixels its effects touch, straight to RGB565.
            key = (step, d.loaded) + dyn
            if key != g[0]:
                gi, ga, garc, bi, brr, bth = cls.maps()
                pre565, pre8 = cls.prebase(uk, g[6], step)
                g[0], g[1], g[3] = key, next(cls.ver), g[3] ^ 1
                out = g[2][g[3]]
                pcc, plv, pcf = (cc, lvf, cf) if quick else (cc.ctypes.data, lvf.ctypes.data, cf.ctypes.data)
                args = (_ptr(out), _ptr(g[8]), _ptr(pre565), _ptr(pre8),
                        n, sk46, a0, int(d.loaded), a0, len(bi), _ptr(bi), _ptr(brr),
                        _ptr(bth), int(ca is not None), float(ca or 0.0), pcc,
                        len(gi), _ptr(gi), _ptr(ga), _ptr(garc), plv,
                        pcf, _ptr(hh), hh.shape[1], ho, ho)
                if cls.later:           # (the tuple keeps the arrays behind the addresses alive)
                    cls.pending.append((cls.L.hd_jog565, args, (out, g[8], pre565, pre8, cc, lvf, cf, hh)))
                else:
                    cls.L.hd_jog565(*args)
                g[4] = ("J5", d.idx, g[1], out)
        elif cls.split:
            # v5 library: platter + mark + playhead cached per step; only the finish repeats.
            if dyn != g[0]:
                gi, ga, garc, bi, brr, bth = cls.maps()
                sk = (uk, step, int(d.loaded))
                if g[7] != sk:
                    p = cls.plat(step)
                    cls.L.hd_jog_static(g[8].ctypes.data, g[6].ctypes.data, p.ctypes.data, n, sk46,
                                        a0, int(d.loaded), len(bi), bi.ctypes.data, brr.ctypes.data, bth.ctypes.data)
                    g[7] = sk
                g[0], g[1], g[3] = dyn, next(cls.ver), g[3] ^ 1
                out = g[2][g[3]]
                np.copyto(out, g[8])
                cls.L.hd_jog_finish(out.ctypes.data, n, len(bi), bi.ctypes.data, brr.ctypes.data, bth.ctypes.data,
                                    int(ca is not None), float(ca or 0.0), cc.ctypes.data,
                                    len(gi), gi.ctypes.data, ga.ctypes.data, garc.ctypes.data, lvf.ctypes.data,
                                    cf.ctypes.data, hh.ctypes.data, hh.shape[1], ho, ho)
                g[4] = ("J", d.idx, g[1], out)
        else:
            # original 0.3.64 one-call RGBA overlay (also the A/B fallback: CZDJ_JOGSPLIT=0)
            key = (step, d.loaded) + dyn
            if key != g[0]:
                g[0], g[1], g[3] = key, next(cls.ver), g[3] ^ 1
                out = g[2][g[3]]
                gi, ga, garc, bi, brr, bth = cls.maps()
                p = cls.plat(step)
                cls.L.hd_jog(out.ctypes.data, g[6].ctypes.data, p.ctypes.data, n, sk46, a0,
                             int(d.loaded), a0, len(bi), bi.ctypes.data, brr.ctypes.data, bth.ctypes.data,
                             int(ca is not None), float(ca or 0.0), cc.ctypes.data,
                             len(gi), gi.ctypes.data, ga.ctypes.data, garc.ctypes.data, lvf.ctypes.data, cf.ctypes.data,
                             hh.ctypes.data, hh.shape[1], ho, ho)
                g[4] = ("J", d.idx, g[1], out)
        return g[4]


def set_look(i, sc=("Default", None, None, None), extra=None):
    """0.3.191: switch the panel colours from THEMES (Skin patches are redrawn; the caller rebuilds the background).
    extra: {"artist", "track", "cdj"} colours that win over the theme and the scheme (0.8.7)."""
    global CYBER, BG, PANEL, LINE, TXT, DIM, FAINT, DECK_BG, MIX_BG, LCD_BG, LCD_EDGE, RING_OFF, WAVE_BG
    global TINT, LOOP_COL, CUE_COL, PLAY_COL, SYNC_COL, SEG_ON, SEG_RED, ARTIST_C, ART_PINK, HDR_C, HDR_RED
    global SEL_BG, SEL_TXT, SUB_TXT, POP_BG, OVER_BG, TOAST_BG, SCAN_SEL, GOOD_C, GOOD_TXT, FOLD_C, LINK_C
    global BAD_C, WARN_C, MIX_LAB, LAB_C, DARK_TXT, IND_C, IND_OFF_C, BT_C, HP_ADJ
    global EDGE, STRIP, GRID, ACC_TXT, LOOP_TXT, GROUP_BG, LIGHT, DM_CLEAR, TRIM
    th = THEMES[i % len(THEMES)]
    CYBER = False
    LIGHT, DM_CLEAR, TRIM = th["light"], th["light"], th["trim"]
    BG, PANEL, LINE = th["bg"], th["panel"], th["line"]
    TXT, DIM, FAINT = th["txt"], th["dim"], th["faint"]
    DECK_BG, MIX_BG = th["deck"], th["mix"]
    LCD_BG, LCD_EDGE = th["lcd"], th["lcd_edge"]
    RING_OFF = th["ring"]
    WAVE_BG = np.array(th["wave"], np.uint8)
    SEG_ON, SEG_RED = th["seg"], th["seg_red"]
    ARTIST_C, HDR_C, HDR_RED = th["artist"], th["hdr"], th["hdr_red"]
    ART_PINK = ART_PINK_BASE          # 0.8.9: a colour chosen before must not stick after Default
    SEL_BG, SEL_TXT, SUB_TXT = th["sel"], th["sel_txt"], th["sub"]
    POP_BG, OVER_BG, TOAST_BG, SCAN_SEL = th["pop"], th["over"], th["toast"], th["scan_sel"]
    GOOD_C, GOOD_TXT, FOLD_C, LINK_C = th["good"], th["good_txt"], th["fold"], th["link"]
    BAD_C, WARN_C = th["bad"], th["warn"]
    MIX_LAB, LAB_C, DARK_TXT = th["mix_lab"], th["lab"], th["dark_txt"]
    IND_C, IND_OFF_C, BT_C, HP_ADJ = th["ind"], th["ind_off"], th["bt"], th["hp"]
    CUE_COL, PLAY_COL, SYNC_COL = th["cue"], th["play"], th["sync"]
    EDGE, STRIP, GRID, ACC_TXT, LOOP_TXT = th["edge"], th["strip"], th["grid"], th["acc_txt"], th["loop_txt"]
    GROUP_BG = th["group"]
    global CELL_OFF, CELL_ON, CELL_SEL, CELL_LINE, KEY_OFF, KEY_ON
    CELL_OFF, CELL_ON, CELL_SEL = th["cell"], th["cell_on"], th["cell_sel"]
    CELL_LINE, KEY_OFF, KEY_ON = th["cell_line"], th["key"], th["key_on"]
    DECK_COL[:] = [th["acc"], th["acc"]]
    HOT_COLS[:] = [CUE_COL, PLAY_COL, (255, 150, 30), (200, 80, 255)]
    TINT = sc[3]
    LOOP_COL = LOOP_COLS.get(sc[0], th["loop"])
    push_loop_col()
    if sc[1]:
        c = sc[1]
        if LIGHT and max(c) > 165:                  # a bright scheme colour would vanish on a light panel
            c = tuple(int(v * 165 / max(1, max(c))) for v in c)
        DECK_COL[:] = [c, c]
    if extra:                                      # 0.8.7: each of the three chosen on its own
        if extra.get("artist"):
            ARTIST_C = ART_PINK = extra["artist"]   # the Wide header uses ART_PINK on the dark theme
        if extra.get("track"):
            HDR_C = extra["track"]
        if extra.get("cdj"):
            SEG_ON = extra["cdj"]
    Skin.cache.clear()
    Skin.paints.clear()
    Skin.hic.clear()
    FastDraw.ovc.clear()
    JogHi.pl.clear()
    JogHi.st.clear()
    JogHi.pb.clear()
    _LOW.clear()
    _JCOL.clear()
    _FILL_RGB.clear()                               # 0.8.4: the clear flag follows the look


def set_wave_pal(i):
    global LOW_C, MID_C, HIGH_C
    LOW_C, MID_C, HIGH_C = (np.array(c, np.uint8) for c in WAVE_PALS[i][1])


def eq_gain(k):
    return 1.0 + (k - 0.5) * 2 * (10 ** (6 / 20) - 1) if k >= 0.5 else (2 * k) ** 2


# ---------------------------------------------------------------------------------------------- decks
import ctypes as C


class DjDeck(C.Structure):
    _fields_ = [("pcm", C.c_void_p), ("n", C.c_int64)] + \
        [(k, C.c_double) for k in ("bpm", "grid0", "gain", "tempo", "nudge", "sync_mult", "loop_s", "loop_e", "jump")] + \
        [(k, C.c_int32) for k in ("playing", "preview", "sync", "snap", "loop_on", "jump_req", "pfl", "ended")] + \
        [("eq", C.c_float * 3), ("filt", C.c_float), ("vol", C.c_float), ("kill", C.c_int32 * 3)] + \
        [(k, C.c_double) for k in ("pos", "rate_now", "trim", "ofs")] + \
        [(k, C.c_float) for k in ("level", "amp", "g")] + [("snap_n", C.c_int32), ("blip", C.c_int32)] + \
        [("fx", C.c_int32), ("fx_dir", C.c_int32), ("fx_pos", C.c_float), ("fx_k_on", C.c_int32), ("fx_k", C.c_float), ("fx_p_on", C.c_int32), ("fx_p", C.c_float)] + \
        [("spos", C.c_double)]                  # 0.8.25: the loop's shadow position


class DjMix(C.Structure):
    _fields_ = [("d", DjDeck * 2), ("master", C.c_int32), ("split", C.c_int32)] + \
        [(k, C.c_float) for k in ("xf", "lim", "mlevel", "busy", "worst", "gap")] +         [("late", C.c_int32), ("cue_mst", C.c_int32), ("pvol", C.c_float), ("grace_ms", C.c_int32), ("mvol", C.c_float),
         ("mlevel_l", C.c_float), ("mlevel_r", C.c_float)] + \
        [(k, C.c_float) for k in ("comp_thr", "comp_ratio", "comp_att", "comp_rel", "comp_mk", "comp_gr")] + \
        [(k, C.c_float) for k in ("spk_hp", "spk_lo", "spk_hi")] + [("deck_db", C.c_float * 2),
        ("geq", C.c_float * 20)] + \
        [("syn_on", C.c_int32), ("syn_play", C.c_int32), ("syn_sync", C.c_int32), ("syn_wave", C.c_int32),
         ("syn_bpm", C.c_float), ("syn_level", C.c_float), ("syn_cutoff", C.c_float), ("syn_res", C.c_float),
         ("syn_env", C.c_float), ("syn_decay", C.c_float), ("syn_accent", C.c_float), ("syn_slide", C.c_float),
         ("syn_gate", C.c_float), ("syn_len", C.c_int32), ("syn_note", C.c_int32 * 64),
         ("syn_gate_s", C.c_int32 * 64), ("syn_acc", C.c_int32 * 64), ("syn_slide_s", C.c_int32 * 64),
         ("syn_peak", C.c_float),
         ("syn_cur", C.c_int32), ("syn_live_on", C.c_int32), ("syn_live_note", C.c_int32),
         ("syn_live_acc", C.c_int32), ("syn_live_slide", C.c_int32)]


def _lib():
    name = "djeng.dll" if sys.platform == "win32" else "libdjeng.so"
    lib = C.CDLL(os.path.join(HERE, "bin", name))
    lib.djeng_mix.argtypes = [C.POINTER(DjMix), C.c_int, C.c_void_p]
    lib.djeng_reset.argtypes = [C.POINTER(DjMix), C.c_int]
    if hasattr(lib, "djeng_start"):
        lib.djeng_start.argtypes = [C.POINTER(DjMix), C.c_int, C.c_int]
        lib.djeng_track.argtypes = [C.c_int, C.c_int, C.c_int64]
        if hasattr(lib, "djeng_grow"):
            lib.djeng_grow.argtypes = [C.c_int, C.c_int, C.c_int64]
        lib.djeng_ringstats.argtypes = [C.POINTER(C.c_int64)]
    if hasattr(lib, "djeng_ptarget"):
        lib.djeng_ptarget.argtypes = [C.c_int]
    if hasattr(lib, "djeng_diag"):
        lib.djeng_diag.argtypes = [C.POINTER(C.c_int64)]
    if hasattr(lib, "djeng_tid"):
        lib.djeng_tid.restype = C.c_long
        lib.djeng_phones.argtypes = [C.c_int]
    if hasattr(lib, "djeng_swap"):
        lib.djeng_swap.argtypes = [C.POINTER(DjMix), C.c_int, C.c_void_p, C.c_int64, C.c_int, C.c_int,
                                   C.POINTER(C.c_double)]
    assert lib.djeng_sizeof() == C.sizeof(DjMix), "djeng.c and czdj.py disagree on DjMix"
    return lib


LIB = _lib()
MIX = DjMix()

# GIL: a plain ctypes CDLL call releases the GIL. With the app's background threads that turned a
# 1.3 us call into 1700 us (measured on the PC). PYFUNCTYPE keeps the GIL; the signature is read off
# the CDLL function, so its argtypes / restype stay exactly as declared below.
# czhdmi and NativeOut are deliberately NOT wrapped: they run on the worker thread and must keep
# releasing the GIL so the Python UI can run.
def _keep_gil(lib, names):
    for _name in names:
        _fn = getattr(lib, _name)
        setattr(lib, _name, C.PYFUNCTYPE(_fn.restype, *_fn.argtypes)((_name, lib)))


# 0.3.70 C pixel renderer for draw_mix, on when the library loads; CZDJ_CMIX=0 selects the Python path.
CMIX = None
if os.environ.get("CZDJ_CMIX", "1") == "1":
    try:
        _cn = "czmix.dll" if sys.platform == "win32" else "libczmix.so"
        CMIX = C.CDLL(os.path.join(HERE, "bin", _cn))
        _vp, _i, _f, _d = C.c_void_p, C.c_int, C.c_float, C.c_double
        CMIX.cmix_version.restype = _i
        if CMIX.cmix_version() < 2:
            raise RuntimeError("czmix library is too old")
        CMIX.cmix_copy.argtypes = [_vp, _vp, _i]
        CMIX.cmix_fill.argtypes = [_vp, _i, _i, _i, _i, _i, C.c_uint8, C.c_uint8, C.c_uint8]
        CMIX.cmix_copy_rows.argtypes = [_vp, _vp, _i, _i, _i]
        CMIX.cmix_overview.argtypes = [_vp, _i, _i, _i, _i, _vp, _vp, _i, _i, _i, _i, _i]
        CMIX.cmix_wave.argtypes = [_vp, _i, _i, _i, _i, _vp, _vp, _vp, _vp, _vp, _i, _i, _i, _i, _d, _d, _i, _i, _i, _i, _d, _i]
        CMIX.cmix_blit_rgb.argtypes = [_vp, _i, _i, _i, _i, _vp, _i, _i]
        CMIX.cmix_put_rgba.argtypes = [_vp, _vp, _i, _i, _i, _i, _vp, _i, _i]
        CMIX.cmix_jog.argtypes = [_vp, _vp, _i, _i, _i, _i, _i, _vp, _vp, _i, _vp, _vp, _vp, _vp, _vp,
                                  _i, _vp, _vp, _vp, _f, _i, _i, _vp, _vp]
        # the v2 draw calls run on the UI thread: keep the GIL across them (same signatures)
        _keep_gil(CMIX, ("cmix_copy", "cmix_overview", "cmix_wave",
                         "cmix_blit_rgb", "cmix_put_rgba", "cmix_jog"))
    except Exception as _e:
        print("cmix load failed:", _e, file=sys.stderr, flush=True)
        CMIX = None

# 0.7.8: czmix v4 blends the panel's text and LCD strips into the numpy frame itself, so the frame
# never goes through a PIL image (no copy in, no copy out). The panel only: the HDMI keeps its overlays.
NPANEL = False
if CMIX is not None:
    try:
        if CMIX.cmix_version() >= 4:
            # 0.7.8: PYFUNCTYPE keeps the GIL: a CDLL call drops it, and with the app's background
            # threads that costs more than the drawing itself (a ctypes call was 1700 us, not 5 us)
            _P = C.PYFUNCTYPE
            CMIX.cmix_rgba = _P(None, _vp, _i, _i, _i, _i, _vp, _i, _i, _i)(("cmix_rgba", CMIX))
            CMIX.cmix_mask = _P(None, _vp, _i, _i, _i, _i, _vp, _i, _i, _i, _i, _i, _i)(("cmix_mask", CMIX))
            CMIX.cmix_rect = _P(None, _vp, _i, _i, _i, _i, _i, _i, _i, _i, _i, _i, _i, _i, _i)(("cmix_rect", CMIX))
            NPANEL = not HIRES
    except Exception as _e:
        print("czmix v4:", _e, file=sys.stderr, flush=True)

# 0.3.75: czmix v3 draws both waveforms and overviews (Classic and Twin) and the dirty boxes' composite, the
# jog calls skip numpy, and a full-screen menu / help page no longer draws the mix under it.
# CZDJ_CDRAW=0, or an older libczmix: the 0.3.74 paths.
CDRAW = False
if CMIX is not None and os.environ.get("CZDJ_CDRAW", "1") != "0":
    try:
        if CMIX.cmix_version() >= 3:
            CMIX.cmix_wave_x.argtypes = [_vp, _i, _i, _i, _i, _i, _i, _vp, _vp, _i, _i, _vp, _vp, _vp,
                                         _i, _i, _i, _i, _d, _d, _i, _i, _d]
            CMIX.cmix_ovx.argtypes = [_vp, _i, _i, _i, _i, _i, _vp, _vp, _i, _i, _i, _i, _i]
            CMIX.cmix_box.argtypes = [_vp, _vp, _i, _i, _i, _i, _i, _vp, _i]
            CMIX.cmix_wave_x.restype = CMIX.cmix_ovx.restype = CMIX.cmix_box.restype = None
            _keep_gil(CMIX, ("cmix_wave_x", "cmix_ovx", "cmix_box"))
            CDRAW = True
        else:
            print("czmix v%d: CDRAW off" % CMIX.cmix_version(), file=sys.stderr, flush=True)
    except Exception as _e:
        print("cdraw off:", _e, file=sys.stderr, flush=True)


def _field(name):
    return property(lambda s: getattr(s.c, name), lambda s, v: setattr(s.c, name, v))


def _flag(name):
    return property(lambda s: bool(getattr(s.c, name)), lambda s, v: setattr(s.c, name, int(bool(v))))


class Deck:
    """UI side of a deck; the engine's fields live in MIX.d[idx] (shared with djeng.c)"""
    for _n in ("bpm", "grid0", "gain", "tempo", "nudge", "sync_mult", "pos", "rate_now", "trim", "level",
               "filt", "vol", "eq", "kill"):
        locals()[_n] = _field(_n)
    for _n in ("playing", "preview", "sync", "snap", "pfl", "end"):
        locals()[_n] = _flag("ended" if _n == "end" else _n)
    del _n

    def __init__(self, idx):
        self.idx, self.name = idx, "AB"[idx]
        self.c = MIX.d[idx]
        self.lock = threading.Lock()
        self.pcm, self.n, self.info, self.path, self.key = None, 0, None, None, None
        self.fd, self.pcm_path, self.pending = None, None, None
        self.partial, self.autoplay = False, False
        self.auto_bpm, self.auto_tempo = None, None     # BPM match applied on load (until the DJ edits tempo)
        self.sync_mult, self.vol = 1.0, 1.0
        self.nudge_sign, self.nudge_t0 = 0, 0.0
        self.cue = 0.0
        self.hot = [None] * 4                           # 0.3.116: hot cues A-D, in samples
        self.loop_beats = 4
        for i in range(3):
            self.eq[i] = 0.5
        self.bpm, self.gain = 120.0, 1.0
        self.title, self.artist = "", ""
        self.status, self.progress = "", 0.0
        self.zw, self.ov = None, None

    @property
    def loop(self):
        return (self.c.loop_s, self.c.loop_e) if self.c.loop_on else None

    @loop.setter
    def loop(self, v):
        if v is None:
            self.c.loop_on = 0
        else:
            self.c.loop_s, self.c.loop_e = v
            self.c.loop_on = 1

    @property
    def jump(self):
        return self.c.jump if self.c.jump_req else None

    @jump.setter
    def jump(self, v):
        if v is None:
            self.c.jump_req = 0
        else:
            self.c.jump = float(v)
            self.c.jump_req = 1

    @property
    def loaded(self):
        return self.pcm is not None

    def base_rate(self):
        return 1.0 + self.tempo / 100.0

    def eff_bpm(self):
        return self.bpm * self.rate_now

    def beatlen(self):
        return SR * 60.0 / self.bpm

    def beat(self, pos):
        return (pos / SR - self.grid0) * self.bpm / 60.0

    def beat_pos(self, b):
        return (self.grid0 + b * 60.0 / self.bpm) * SR

    def nearest_beat(self, pos):
        return self.beat_pos(round(self.beat(pos)))

    def floor_beat(self, pos):
        return self.beat_pos(math.floor(self.beat(pos) + 1e-6))

    vis, vis_t = None, 0.0                       # 0.3.75: the smoothed pos for the picture, and its time

    def vis_step(self, now):
        """0.3.75: the audio thread moves pos a block at a time (10.7 ms, in bursts), so above 25 fps the
        waveform and jog would judder: the picture runs on the clock and leans on pos. Display only."""
        dt, self.vis_t = now - self.vis_t, now
        lp = self.loop
        if not (self.playing or self.preview) or (lp and lp[1] - lp[0] < 0.5 * SR):
            self.vis = None
            return
        pos, old = self.pos, self.vis
        x = None if old is None else old + dt * self.rate_now * SR
        if x is None or dt > 0.2 or pos < old - 0.05 * SR or abs(pos - x) > 0.08 * SR:
            x = pos                                  # start, stall, jump or loop wrap: no gliding
        else:
            x = min(x, pos + 0.04 * SR)              # an audio stall: do not run away
            x += (pos - x) * min(1.0, dt / 0.25)
        self.vis = max(0.0, min(float(self.n), x))

    def heard(self):
        if self.playing or self.preview:
            p = self.pos if self.vis is None else self.vis
            return max(0.0, p - LAT * self.rate_now * SR / OSR)
        return self.pos


# ---------------------------------------------------------------------------------------------- audio
NULLSINK = """import sys, time
out = open(sys.argv[1], 'wb') if len(sys.argv) > 1 else None
t, n = time.monotonic(), 0
while True:
    b = sys.stdin.buffer.read(4096)
    if not b:
        break
    if out:
        out.write(b)
    n += len(b)
    w = t + n / %d - 0.05 - time.monotonic()
    if w > 0:
        time.sleep(w)
"""


class _CLock:
    """the C engine's mutex (held while a deck's track is swapped)"""

    def __enter__(self):
        LIB.djeng_lock()

    def __exit__(self, *a):
        LIB.djeng_unlock()


def sinks():
    """(built-in sink, USB sink) node names from PipeWire, None where there is none"""
    try:
        r = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=8)
        objs = json.loads(r.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, None
    builtin = usb = None
    for o in objs if isinstance(objs, list) else []:
        p = ((o.get("info") or {}).get("props")) or {}
        if p.get("media.class") != "Audio/Sink":
            continue
        name = str(p.get("node.name", ""))
        if name.startswith("zeroj_ctl_"):
            continue                                # 0.3.176: the controller's halves are neither
        if ".usb-" in name or "usb" in str(p.get("device.bus", "")).lower():
            usb = usb or name
        elif "hdmi" not in name.lower():
            builtin = builtin or name
    return builtin, usb


def bt_sink():
    """0.3.66: the first Bluetooth (bluez) output sink's name, or None (read-only)"""
    try:
        r = subprocess.run(["pactl", "list", "short", "sinks"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in r.stdout.splitlines():
        f = line.split("\t")
        if len(f) > 1 and f[1].startswith("bluez_output"):
            return f[1]
    return None


def sink_volume(sink):
    """0.3.66: a sink's volume in % (its first channel), or None"""
    try:
        r = subprocess.run(["pactl", "get-sink-volume", sink], capture_output=True, text=True, timeout=5)
        m = re.search(r"(\d+)%", r.stdout)
        return int(m.group(1)) if m else None
    except (OSError, subprocess.SubprocessError):
        return None


def set_sink_volume(sink, pct):
    try:
        subprocess.run(["pactl", "set-sink-volume", sink, f"{int(pct)}%"], capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


def set_sink_mute(sink, mute=False):
    """0.7.4: choosing an output must unmute it: a muted built-in sink looks exactly like a dead speaker."""
    try:
        subprocess.run(["pactl", "set-sink-mute", sink, "1" if mute else "0"],
                       capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


def default_sink():
    """PipeWire's current default sink node name, or None (read-only)."""
    try:
        r = subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return r.stdout.strip() or None


def ind_classify(name):
    n = (name or "").lower()
    if "bluez" in n:
        return "BT"
    if "hdmi" in n:
        return "HDMI"
    if ".usb-" in n or "usb" in n:
        return "USB"
    return "LINE"


def ind_wifi():
    fake = os.environ.get("CZDJ_WIFI_FAKE")
    if fake is not None:
        return fake == "1"
    try:
        for ifn in os.listdir("/sys/class/net"):
            p = "/sys/class/net/" + ifn
            if not os.path.exists(p + "/wireless"):
                continue
            try:
                with open(p + "/operstate") as f:
                    if f.read().strip() == "up":
                        return True
            except OSError:
                pass
    except OSError:
        pass
    return False


def ind_lan():
    """a wired network port (not the radio, not a virtual interface) that is up"""
    fake = os.environ.get("CZDJ_LAN_FAKE")
    if fake is not None:
        return fake == "1"
    try:
        for ifn in os.listdir("/sys/class/net"):
            p = "/sys/class/net/" + ifn
            if not ifn.startswith(("eth", "en")) or os.path.exists(p + "/wireless"):
                continue
            try:
                with open(p + "/operstate") as f:
                    if f.read().strip() == "up":
                        return True
            except OSError:
                pass
    except OSError:
        pass
    return False


def ind_sink_parse(line):
    """One pw-metadata -m 0 line: sink name, '' on removal, None if unrelated."""
    if "key:'default.audio.sink'" not in line:
        return None
    m = re.search(r"value:'(.*)'\s+type:'", line)
    if not m:
        return ""
    try:
        v = json.loads(m.group(1))
    except (ValueError, TypeError):
        return ""
    name = v.get("name", "") if isinstance(v, dict) else ""
    return str(name) if name else ""


def jack_in():
    """0.3.148: True when something is in the headphone jack (the codec then mutes the speaker).
    CZDJ_JACK=1/0 stands in on the PC."""
    v = os.environ.get("CZDJ_JACK")
    if v is not None:
        return v == "1"
    try:
        r = subprocess.run(["amixer", "-c", "ES8389Audio", "cget",
                            "iface=CARD,name='Headphones Jack'"],
                           capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return False
    return "values=on" in r.stdout


SPLIT_LABELS = ("Off", "L cue / R master", "L master / R cue")


def amix(*args):
    """amixer on the unit's own sound card: its output, "" on failure"""
    try:
        return subprocess.run(["amixer", "-c", "ES8389Audio", *args], capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


class SpeakerKeep:
    """0.3.149: while want() is true the speaker is switched back on (a plug in the jack switches it off).
    When want() ends it goes off again, if the plug is still in."""

    def __init__(self, want, run=amix, plugged=None):
        self.want, self.run, self.plugged = want, run, plugged
        self.forced, self.done, self.thread = False, threading.Event(), None

    def step(self):
        if self.want():
            if ": values=off" in self.run("cget", "name='Speaker Switch'"):
                self.run("-q", "cset", "name='Speaker Switch'", "on")
                self.forced = True
        elif self.forced:
            self.forced = False
            if (self.plugged or jack_in)():
                self.run("-q", "cset", "name='Speaker Switch'", "off")

    def start(self):
        def loop():
            while not self.done.wait(1.0):
                self.step()
        self.thread = threading.Thread(target=loop, daemon=True)
        self.thread.start()

    def close(self):
        self.done.set()
        if self.thread is not None:
            self.thread.join(5)
        self.want = lambda: False
        self.step()


SPK = "#spk"                                # 0.3.151: key suffix of "Internal Speaker" (same node as "Line Out")


def own_clash(a, b):
    """0.3.153: one is Internal Speaker, the other Line Out (a plug in the jack cuts the speaker off)"""
    own = lambda k: k.startswith("alsa_output.") and "hdmi" not in k and ".usb-" not in k
    return own(a) and own(b) and a.endswith(SPK) != b.endswith(SPK)


def own_route(master, phones, dm, dp, current=None):
    """The Audio outputs choices on the unit's own sound card -> (split or None, speaker kept on, no phones
    stream, note). dm / dp: the chosen devices or None; current: the node an "auto" master is on (None: unknown)."""
    own = lambda d: bool(d) and d["kind"] == "builtin"
    spk = lambda k, d: own(d) and k.endswith(SPK)
    if own(dp) and (own(dm) or (master == "auto" and current in (None, dp["node"]))):
        if own(dm) and spk(master, dm) != spk(phones, dp):
            return None, False, True, "Speaker and Line Out can't play together"
        return None, spk(phones, dp), True, "Phones: same output as the master, no cue"
    return None, spk(master, dm) or spk(phones, dp), False, ""


def bt_norm(name):
    """0.3.155: the same device can be called "X" on one radio and "LE_X" on the other"""
    return re.sub(r"^LE[_-]", "", str(name or "").strip())


def bt_key(key):
    return "bt:" + bt_norm(key[3:]) if key.startswith("bt:") else key


def bt_addrs(objs, name):
    """0.3.155: addresses of every device that carries this name (alias or own name) on any radio"""
    want, out = bt_norm(name), set()
    for p in objs.values():
        d = p.get("org.bluez.Device1")
        if d and want and want in (bt_norm(d.get(k, {}).get("data")) for k in ("Alias", "Name")):
            out.add(str(d.get("Address", {}).get("data")).upper())
    return out


BT_BACK = "Not answering: back on the other adaptor"


def bt_rank(d):
    """0.3.156: 0 takes music, 1 not known, 2 paired and known not to (such as an "LE_" twin)"""
    u = [str(x).lower() for x in d.get("UUIDs") or []]
    if any(x.startswith("0000110b") for x in u):
        return 0
    return 2 if u and d.get("Paired") else 1


def bt_named(name, mac):
    """a "name" that is only the address (djbt does that for unnamed devices) is no name"""
    name = str(name or "")
    return "" if name.replace("-", ":").upper() == str(mac).upper() else name


def audio_devices():
    """0.3.62: every PipeWire output as dicts (key, node, label, kind). The key stays the same across boots:
    the ALSA node name, or "bt:<speaker name>" for Bluetooth (never the MAC). Read-only (pw-dump).
    CZDJ_AUDIO_FAKE = JSON [[node, description, bus], ...] stands in on the PC."""
    fake = os.environ.get("CZDJ_AUDIO_FAKE")
    rows = []
    if fake:
        try:
            rows = [tuple(map(str, r[:3])) for r in json.loads(fake)]
        except (ValueError, TypeError):
            rows = []
    else:
        try:
            objs = json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=8).stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
        for o in objs if isinstance(objs, list) else []:
            p = ((o.get("info") or {}).get("props")) or {}
            if p.get("media.class") == "Audio/Sink":
                rows.append((str(p.get("node.name", "")), str(p.get("node.description", "")),
                             str(p.get("device.bus", "")).lower()))
    out = []
    split = any(r[0].startswith("zeroj_ctl_") for r in rows)
    for node, desc, bus in rows:
        low = node.lower()
        if not node or "czdj" in low:
            continue
        if split and ("ddj-sb2" in low or node in CTL_HIDE) and not low.startswith("zeroj_"):
            continue                                # 0.3.176: shown as its master and phones halves
        if low.startswith("zeroj_ctl_"):
            kind, key, label = "usb", node, desc.replace("-", " ") or node
        elif bus == "bluetooth" or "bluez" in low:
            kind, key, label = "bt", "bt:" + (bt_norm(desc) or node), bt_norm(desc) or "Bluetooth"
        elif "hdmi" in low:
            kind, key, label = "hdmi", node, "HDMI screen"
        elif ".usb-" in low or bus == "usb":
            kind, key, label = "usb", node, "USB " + (desc.split(" Analog")[0].split(" Digital")[0] or "audio")
        else:
            kind, key, label = "builtin", node, "Line Out"
            if not any(d["key"] == node + SPK for d in out):
                out.append({"key": node + SPK, "node": node, "label": "Internal Speaker", "kind": kind})
        if any(d["key"] == key for d in out):
            continue
        d = {"key": key, "node": node, "label": label[:24], "kind": kind}
        if len(label) > 24:
            d["full"] = label                       # 0.3.133: for the scrolling selected row
        out.append(d)
    return out


_BT_SINKS, _BT_AT = set(), 0.0


def is_bluetooth_sink(name):
    """True if node.name is a Bluetooth sink (cached pw-dump lookup, 2 s)."""
    if not name:
        return False
    low = name.lower()
    if "bluez" in low or "a2dp" in low:
        return True
    global _BT_AT, _BT_SINKS
    now = time.monotonic()
    if now - _BT_AT > 2.0:
        try:
            objs = json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=8).stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            objs = []
        _BT_SINKS = set()
        for o in objs if isinstance(objs, list) else []:
            p = ((o.get("info") or {}).get("props")) or {}
            if p.get("media.class") == "Audio/Sink" and str(p.get("device.bus", "")).lower() == "bluetooth":
                _BT_SINKS.add(str(p.get("node.name", "")))
        _BT_AT = now
    return name in _BT_SINKS


def usb_cards():
    """the USB sound cards ALSA sees (a cheap check, read once a second)"""
    try:
        with open("/proc/asound/cards") as f:
            return tuple(ln.split("[")[1].split("]")[0].strip() for ln in f if "USB-Audio" in ln and "[" in ln)
    except (OSError, IndexError):
        return ()


def bt_policy(objs):
    """0.3.166: djbt's adapter choice for raw BlueZ objects: (path of BT.current(), {paths it marked bad}); ("", set()) if unknown"""
    try:
        raw = {p: {i: {k: v.get("data") for k, v in props.items()} for i, props in ifs.items()}
               for p, ifs in objs.items()}
        cur = BT.current(raw)
        bad = {p for p, t in BT._BAD.items() if time.monotonic() - t <= BT.BAD_SECS}
        return (cur["path"] if cur else ""), bad
    except (OSError, ValueError, KeyError, AttributeError, TypeError, subprocess.SubprocessError):
        return "", set()


def bt_reconnect(names, run=subprocess.run, held=(), stop=lambda: False):
    """0.3.82: connect each named speaker that is paired, not blocked and not connected, on whichever
    radio allows it (djbt's chosen adaptor first, then the others). Not a device whose address is in held (looked
    at again after the connect, which can take 20 s: then it is disconnected again); stop() ends it likewise.
    Returns the names it connected"""
    def bus(*a, secs=8):
        return run(["busctl", "--system", "--timeout=%d" % secs, *a], capture_output=True, text=True,
                   timeout=secs + 5)
    done = []
    try:
        r = bus("--json=short", "call", "org.bluez", "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")
        objs = bt_objs_json(r.stdout)
        val = lambda p, i, k: p.get(i, {}).get(k, {}).get("data")
        cur, bad = bt_policy(objs)
        for name in names:
            addrs = bt_addrs(objs, name)
            dev = [(path, p) for path, p in objs.items()
                   if str(val(p, "org.bluez.Device1", "Address")).upper() in addrs
                   and bt_rank({k: v.get("data") for k, v in p["org.bluez.Device1"].items()}) < 2]
            if any(val(p, "org.bluez.Device1", "Connected") for _, p in dev):
                continue
            macs = {str(val(p, "org.bluez.Device1", "Address")).upper() for _, p in dev}
            unwanted = lambda: stop() or any(m in held for m in macs)
            ok = []
            for path, p in dev:
                a = objs.get(val(p, "org.bluez.Device1", "Adapter"), {})
                if (val(p, "org.bluez.Device1", "Paired") and not val(p, "org.bluez.Device1", "Blocked")
                        and val(a, "org.bluez.Adapter1", "Powered")):
                    ap = val(p, "org.bluez.Device1", "Adapter")      # djbt's policy: chosen adaptor, then not-bad ones
                    ok.append((ap != cur, ap in bad, path))
            for *_, path in sorted(ok):
                if unwanted():
                    break
                if bus("call", "org.bluez", path, "org.bluez.Device1", "Connect", secs=20).returncode == 0:
                    if unwanted():
                        bus("call", "org.bluez", path, "org.bluez.Device1", "Disconnect")
                    else:
                        done.append(name)
                    break
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError):
        pass
    return done


PAIR_SECS = 45
BTSPK_MAC = ""


def _bus(run, *a, secs=8):
    return run(["busctl", "--system", "--timeout=%d" % secs, *a], capture_output=True, text=True,
               timeout=secs + 5)


def _usb_radio(hci):
    """the built-in radio hangs off a UART, the dongle off USB"""
    return os.path.realpath("/sys/class/bluetooth/" + hci).find("/usb") >= 0


def bt_objs_json(text):
    """GetManagedObjects as busctl's JSON; when it cannot print it, rebuilt from djbt's one-by-one read"""
    try:
        return json.loads(text)["data"][0]
    except (ValueError, LookupError, TypeError):
        return {p: {i: {k: {"data": v} for k, v in pr.items()} for i, pr in ifs.items()}
                for p, ifs in BT.bluez()[0].items()}


def bt_look(name, want, run, usb=_usb_radio, mac=None):
    """(wanted adapter path or None, its address, {device path: properties} of this name on any adapter)"""
    r = _bus(run, "--json=short", "call", "org.bluez", "/", "org.freedesktop.DBus.ObjectManager",
             "GetManagedObjects")
    objs = bt_objs_json(r.stdout)
    val = lambda p, i, k: p.get(i, {}).get(k, {}).get("data")
    if want == "auto":                                  # 0.3.166: djbt's choice, not "the first non-USB one"
        ad = bt_policy(objs)[0] or None
    else:
        ad = next((path for path, p in sorted(objs.items()) if "org.bluez.Adapter1" in p
                   and usb(path.split("/")[-1]) == (want == "adaptor")), None)
    addr = val(objs.get(ad, {}), "org.bluez.Adapter1", "Address")
    extra = [mac] if isinstance(mac, str) else mac or ()
    addrs = bt_addrs(objs, name) | {str(m).upper() for m in extra}
    devs = {path: {k: v.get("data") for k, v in p["org.bluez.Device1"].items()} for path, p in objs.items()
            if "org.bluez.Device1" in p
            and str(val(p, "org.bluez.Device1", "Address")).upper() in addrs}
    return ad, addr, devs


def bt_macs(name, run=subprocess.run):
    """the addresses known under this name; empty when BlueZ cannot be asked"""
    try:
        return {str(d.get("Address")).upper() for d in bt_look(name, "auto", run)[2].values()}
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError):
        return set()


def bt_set(run, path, key, on, iface="org.bluez.Device1"):
    return _bus(run, "set-property", "org.bluez", path, iface, key, "b", "true" if on else "false").returncode == 0


def bt_place(name, want, run=subprocess.run, connect=True, usb=_usb_radio):
    """0.3.154: keep the Bluetooth device called name on the wanted radio: Blocked on the others (its pairing
    there stays), unblocked on this one, and connected if asked. -> (ok, message); message "unpaired": it
    still needs pairing on that radio (nothing was changed). "auto" or a missing radio: unblocked everywhere"""
    try:
        ad, _, devs = bt_look(name, want, run, usb)
        if want == "auto" or ad is None:
            for path, p in devs.items():
                if p.get("Paired") and p.get("Blocked"):
                    bt_set(run, path, "Blocked", False)
            if want == "auto":
                return True, "Adaptor: automatic"
            return False, PLACE_LABELS[want] + " adaptor not found"
        mine = min((path for path, p in devs.items() if p.get("Adapter") == ad and p.get("Paired")
                    and bt_rank(p) < 2), default=None,
                   key=lambda path: (bt_rank(devs[path]), not devs[path].get("Connected"), path))
        if mine is None:
            for path, p in devs.items():
                if p.get("Paired") and p.get("Blocked"):
                    bt_set(run, path, "Blocked", False)
            return False, "unpaired"
        if not bt_set(run, ad, "Powered", True, "org.bluez.Adapter1"):   # never block the others for a dead one
            return False, PLACE_LABELS[want] + " adaptor will not power on"
        addr = str(devs[mine].get("Address")).upper()
        blocked = []                                    # only this device: another of the same name stays
        for path, p in devs.items():
            if path != mine and str(p.get("Address")).upper() == addr and not p.get("Blocked"):
                bt_set(run, path, "Blocked", True)
                blocked.append(path)
        if devs[mine].get("Blocked"):
            bt_set(run, mine, "Blocked", False)
        if not devs[mine].get("Trusted"):
            bt_set(run, mine, "Trusted", True)
        if connect and not devs[mine].get("Connected"):
            if _bus(run, "call", "org.bluez", mine, "org.bluez.Device1", "Connect", secs=20).returncode != 0:
                back = False
                for path in blocked:                    # as it was: it plays on where it played
                    bt_set(run, path, "Blocked", False)
                    if devs[path].get("Connected"):
                        back = _bus(run, "call", "org.bluez", path, "org.bluez.Device1", "Connect",
                                    secs=20).returncode == 0 or back
                return False, BT_BACK if back else "Not answering: switch it on, then enter"
        return True, name[:24] + " on " + PLACE_LABELS[want]
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        return False, "Bluetooth: " + str(exc)[:40]


def bt_pair_on(name, want, run=subprocess.run, popen=subprocess.Popen, usb=_usb_radio, secs=PAIR_SECS):
    """pair the device on the wanted radio with one bluetoothctl session (it must be in pairing mode)
    -> (ok, message)"""
    p, ok = None, False
    others = []
    try:
        ad, addr, devs = bt_look(name, want, run, usb)
        macs = {str(d.get("Address")).upper() for d in devs.values() if d.get("Address")}
        if ad is None or not addr:
            return False, PLACE_LABELS[want] + " adaptor not found"
        if not macs:
            return False, "Unknown device: pair it once in Bluetooth"
        mac = ""
        bt_set(run, ad, "Powered", True, "org.bluez.Adapter1")
        for path, d in devs.items():                    # not back onto the other radio meanwhile
            if d.get("Adapter") != ad and not d.get("Blocked") and bt_rank(d) < 2:
                bt_set(run, path, "Blocked", True)
                others.append((path, str(d.get("Address")).upper()))
            elif d.get("Adapter") == ad and d.get("Blocked"):
                bt_set(run, path, "Blocked", False)
        p = popen(["bluetoothctl", "--agent", "NoInputNoOutput"], stdin=subprocess.PIPE,
                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        said, asked = bytearray(), [0]
        out = getattr(p, "stdout", None)

        def read():                                     # kept drained; the agent's questions are in it
            try:
                while True:
                    b = os.read(out.fileno(), 4096)
                    if not b:
                        return
                    said.extend(b)
            except (OSError, ValueError):
                pass
        if out is not None:
            threading.Thread(target=read, daemon=True).start()

        def send(c):
            p.stdin.write(c + "\n")
            p.stdin.flush()
        time.sleep(1.5)
        send("default-agent")
        send("select " + addr)
        send("scan on")
        end, sent = time.monotonic() + secs, -100.0
        while time.monotonic() < end and not ok:
            until = time.monotonic() + min(2.0, secs / 4)
            while time.monotonic() < until:
                time.sleep(0.1)
                n = bytes(said).count(b"(yes/no)")      # "just works" devices may still ask
                if n > asked[0]:
                    asked[0] = n
                    send("yes")
            found = bt_look(name, want, run, usb, macs)[2].values()
            here = sorted((d for d in found if d.get("Adapter") == ad and bt_rank(d) < 2), key=bt_rank)
            got = next((d for d in here if d.get("Paired")), None)
            if got:
                ok, mac = True, str(got.get("Address")).upper()
                continue
            d = next((d for d in here if "RSSI" in d), None)           # seen just now
            if d and time.monotonic() - sent > 12:
                sent = time.monotonic()
                send("pair " + str(d.get("Address")))
        send("scan off")
        send("quit")
        time.sleep(0.5)
        return (True, "Paired") if ok else (False, "Not paired: pairing mode, then enter again")
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        return False, "Pairing: " + str(exc)[:40]
    finally:
        if p is not None:
            try:
                p.kill()
                p.wait(timeout=3)
            except (OSError, subprocess.SubprocessError):
                pass
        for path, other in others:                      # success: only this device stays blocked
            if not ok or other != mac:
                try:
                    bt_set(run, path, "Blocked", False)
                except (OSError, subprocess.SubprocessError):
                    pass


def headset_mode(sinks):
    """is a Bluetooth sink in headset mode (mono, 8 or 16 kHz); sinks = djbt.sinks()"""
    return any(n.startswith("bluez") and (" 1ch 8000Hz" in f or " 1ch 16000Hz" in f) for _, n, f in sinks)


def xrun_counts(text):
    """{node id: ERR} from `pw-top -b -n 2`: our pw-cat players and the drivers they run on (last block only)"""
    block = []
    for ln in text.splitlines():
        p = ln.split()
        if len(p) > 9 and p[1] == "ID":
            block = []
        elif len(p) > 9 and p[1].isdigit():
            block.append(p)
    out, driver = {}, None
    for p in block:
        if "+" not in p[9:-1]:
            driver = p
        if p[-1] == "pw-cat" and p[8].isdigit():
            out["c" + p[1]] = int(p[8])                  # 0.8.38: c = our player, d = its driver
            if driver is not None and driver[8].isdigit():
                out["d" + driver[1]] = int(driver[8])
    return out


class DropLog:
    """0.3.85: once a second: late writes (the C thread), PipeWire xruns (every 5 s), dropped headphone
    blocks and player restarts. Each change is one time-stamped line with what the machine was doing.
    The first 8 s (the players starting) are not counted"""
    KINDS = ("late", "xrun", "phones", "restart")
    LIMIT = 200000

    def __init__(self, eng, path):
        self.eng, self.path = eng, path
        self.n = dict.fromkeys(self.KINDS, 0)
        self.gap_max, self.last, self.born = 0.0, "", None
        self.seen, self.err, self.xnew, self.busy, self.due = {}, {}, 0, False, 0.0
        self.xsplit = [0, 0]
        self.vm = (0, 0)
        self.flt = 0
        self.diag = None
        self.storm = 0                     # 0.3.111: reports in a row with constant underruns
        self.pids, self.pids_t, self.pf = {}, -1e9, {}   # 0.8.37: major faults per audio process

    @property
    def total(self):
        return sum(self.n.values())

    def write(self, text):
        line = time.strftime("%Y-%m-%d %H:%M:%S ") + text
        try:
            if os.path.exists(self.path) and os.path.getsize(self.path) > self.LIMIT:
                os.replace(self.path, self.path + ".1")
            with open(self.path, "a") as f:
                f.write(line + chr(10))
        except OSError:
            pass

    def _xruns(self):
        try:
            out = subprocess.run(["nice", "-n", "19", "pw-top", "-b", "-n", "2"],   # 0.8.35: the probe yields to audio
                                  capture_output=True, text=True, timeout=8).stdout
            now = xrun_counts(out)
            got = 0
            for k, v in now.items():
                if k in self.err:
                    g = max(0, v - self.err[k])
                    got += g
                    self.xsplit[k[0] == "d"] += g
                self.err[k] = max(v, self.err.get(k, 0))
            self.xnew += got
            self.storm = self.storm + 1 if got >= 100 else 0
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        finally:
            self.busy = False

    @staticmethod
    def _read(path):
        try:
            with open(path) as f:
                return f.read()
        except OSError:
            return ""

    PF_NAMES = {"pipewire": "pw", "wireplumber": "wp", "pipewire-pulse": "pulse", "pw-cat": "cat",
                "bluetoothd": "bt"}

    def pfaults(self, now):
        """0.8.37: major page faults per audio process since the last written line"""
        if now - self.pids_t > 10.0:
            self.pids_t, pids = now, {os.getpid(): "app"}
            try:
                for d in os.listdir("/proc"):
                    if d.isdigit():
                        n = self.PF_NAMES.get(self._read(f"/proc/{d}/comm").strip())
                        if n:
                            pids[int(d)] = n
            except OSError:
                pass
            self.pids = pids
        out = {}
        for pid, n in self.pids.items():
            st = self._read(f"/proc/{pid}/stat")
            try:
                mf = int(st[st.rindex(")") + 2:].split()[9])
            except ValueError:
                continue
            out[n] = out.get(n, 0) + max(0, mf - self.pf.get(pid, mf))
            self.pf[pid] = mf
        return "pf " + " ".join(f"{n}+{v}" for n, v in sorted(out.items()))

    def context(self):
        mhz = self._read("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq").strip()
        load = self._read("/proc/loadavg").split()[:1]
        vm = dict(ln.split() for ln in self._read("/proc/vmstat").splitlines() if ln.startswith(("pswpin ", "pgmajfault ")))
        now = (int(vm.get("pswpin", 0)), int(vm.get("pgmajfault", 0)))
        d, self.vm = (now[0] - self.vm[0], now[1] - self.vm[1]), now
        return (f"cpu {int(mhz) // 1000 if mhz.isdigit() else '?'} MHz  load {''.join(load) or '?'}  "
                f"swapin +{d[0]} majfault +{d[1]}")

    _pw = None                           # fps/p95: shutil.which("pw-top") walked PATH every second

    @classmethod
    def pw_top(cls):                     # on the UI thread (DROPSLIM); the answer cannot change here
        if cls._pw is None:
            cls._pw = shutil_which("pw-top") or ""
        return cls._pw

    def tick(self, playing, screen, now):
        m = self.eng.m
        rs = self.eng.ringstats()
        cur = {"late": int(m.late), "phones": int(rs[5]), "restart": getattr(self.eng, "revivals", 0),
               "miss": int(rs[1] + rs[3])}
        gap, m.gap = float(m.gap), 0.0
        if self.born is None:
            self.born = now
            self.context()
            self.pfaults(now)
            self.write(f"start v{VERSION}" + "  pwlock" * PWLOCK + f"  pwq {PWQ}  sink {bt_sink() or default_sink() or '?'}")
        if (self.pw_top() if DROPSLIM else shutil_which("pw-top")) and not self.busy \
                and now >= self.due and not self.eng.test_null:
            self.busy, self.due = True, now + 5.0
            threading.Thread(target=self._xruns, daemon=True).start()
        old, self.seen = self.seen, cur
        xnew, self.xnew = self.xnew, 0
        if now - self.born < 8.0:
            return
        self.gap_max = max(self.gap_max, gap)
        new = {k: max(0, cur[k] - old.get(k, cur[k])) for k in cur}
        new["xrun"] = xnew
        split, self.xsplit = self.xsplit, [0, 0]
        why = ""
        if self.diag is not None:                  # 0.3.85 engine: why the slowest block of this second was slow
            a = (C.c_int64 * 6)()                  # 0.8.19: [5] = minor faults of the slowest block
            self.diag(a)
            new["fault"], self.flt = max(0, a[0] - self.flt), a[0]
            why = (f"  mix {a[2] / 1000:.0f} ms (cpu {a[3] / 1000:.0f}, faults {a[4]}, minor {a[5]}) lock {a[1] / 1000:.0f} ms")
        new.setdefault("fault", 0)
        hit = [k for k in self.KINDS if new[k]]
        for k in hit:
            self.n[k] += new[k]
        ctx = self.context()                      # every second: the deltas are for the last second
        more = [k for k in ("miss", "fault") if new[k]]
        if hit or more:
            what = " ".join(f"{k}+{new[k]}" for k in hit + more)
            if new["xrun"]:
                what += f" (cat {split[0]} drv {split[1]})"
            self.last = f"{time.strftime('%H:%M:%S')} {what}"
            self.write(f"{what}  gap {gap * 1000:.0f} ms{why}  playing {playing} {screen}  {ctx}  {self.pfaults(now)}")

    def summary(self):
        return " ".join(f"{k} {v}" for k, v in self.n.items()) + f"  gap max {self.gap_max * 1000:.0f} ms"


class _Held:
    """`mac in held`, read from the app at the moment of asking"""

    def __init__(self, app):
        self.app = app

    def __contains__(self, mac):
        return mac in self.app.bt_held


def pw_env():
    """0.8.37: our pw-cat players' environment; CZDJ_PWLOCK=1 preloads libpwlock.so into them only"""
    lib = os.path.join(HERE, "bin", "libpwlock.so")
    if not PWLOCK or not os.path.exists(lib):
        return None
    env = dict(os.environ)
    env["LD_PRELOAD"] = (lib + " " + env.get("LD_PRELOAD", "")).strip()
    return env


class Engine:
    """feeds djeng_mix() blocks to pw-cat (or a null sink in tests)"""

    def __init__(self, decks, rec=None):
        self.decks = decks
        self.m = MIX
        self.m.xf, self.m.lim = 0.5, 1.0
        self.lock = threading.Lock()          # held while mixing; loading a track takes it too
        self.buf = C.create_string_buffer(BLOCK * 4)
        self.rec = rec                        # PC loop only; the device taps djeng.c's C ring
        self.cards, self.builtin = (), None
        self._msink = None                      # explicit pw-cat --target; None = PipeWire default
        self.phones, self.phones_name, self.phones_msg, self.phones_busy = None, None, "", False
        self.split_want = 0
        self.route, self.spk_on = None, False    # 0.3.151: set by Audio outputs
        self.phones_pref, self.phones_label = None, ""   # 0.3.62: None = auto (a USB card), "" = off, else a sink node
        wav = os.environ.get("CZDJ_WAV")
        # a test run (null sink, WAV, or CZDJ_SINK: a PipeWire null sink) never reaches the speaker or the USB
        # headphones; CZDJ_PHONES_SINK sends its headphone output to a (null) sink too
        self.test = bool(wav or os.environ.get("CZDJ_NULL") or os.environ.get("CZDJ_SINK"))
        self.test_null = bool(wav or os.environ.get("CZDJ_NULL"))     # no PipeWire: no xruns to read
        self.revivals = 0
        if wav or os.environ.get("CZDJ_NULL") or sys.platform == "win32":
            cmd = [sys.executable, "-c", NULLSINK % (OSR * 4)] + ([wav] if wav else [])
        else:
            cmd = ["pw-cat", "--playback", "--raw", "--format", "s16", "--rate", str(OSR), "--channels", "2",
                   "--latency", "%dms" % (PWQ * QUANTUM * 1000 // OSR), "-P", "{ node.force-quantum = %d " % QUANTUM + MASTER_PROP + " }", "-"]
            if os.environ.get("CZDJ_SINK"):        # never falls back to the speaker if the sink is missing
                self.master_sink = os.environ["CZDJ_SINK"]
                cmd[-1:-1] = ["--target", self.master_sink]
                cmd[-4] = "{ node.force-quantum = %d node.dont-fallback = true " % QUANTUM + MASTER_PROP + " }"
            elif usb_cards():
                # a USB card is in: pin the master to the built-in output (or PipeWire may send it to the USB one)
                self.builtin, _ = sinks()
                if self.builtin:
                    self.master_sink = self.builtin
                    cmd[-1:-1] = ["--target", self.master_sink]
        self.cmd, self.revived = cmd, []
        self.play()
        self.run = True
        if hasattr(LIB, "djeng_start"):
            # Linux: the C engine runs its own audio thread, so Python (and its GIL) never stalls the sound
            self.rt = LIB.djeng_start(C.byref(self.m), self.fd, BLOCK)
            if self.rt == 0 and hasattr(LIB, "djeng_tid"):
                self.rt = self.rtkit()
            self.lock = _CLock()
            self.t = None
        else:
            self.rt = -1
            self.t = threading.Thread(target=self.loop, daemon=True)
            self.t.start()

    def set_buffer(self, size):
        """0.3.85: the master pipe's size, live; the headphones are delayed by the same amount. False when the
        pipe would not shrink yet (it holds more than that): it takes effect at the next start"""
        global PIPE_BYTES, LAT
        PIPE_BYTES = size
        LAT = BLOCK + size // 4 + (1 + PWQ) * QUANTUM + 479
        if hasattr(LIB, "djeng_ptarget"):
            LIB.djeng_ptarget((size - 8192) // 4)
        try:
            import fcntl
            fcntl.fcntl(self.fd, 1031, size)
        except ImportError:
            pass
        except (OSError, ValueError):
            return False
        return True

    def play(self):
        """start the master player; self.fd feeds it"""
        self.out = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, env=pw_env() if self.cmd[0] == "pw-cat" else None)
        if self.cmd[0] == "pw-cat":
            rt_player(self.out)
        try:
            import fcntl
            fcntl.fcntl(self.out.stdin.fileno(), 1031, PIPE_BYTES)     # F_SETPIPE_SZ: keys feel live
        except (ImportError, OSError, ValueError):
            pass
        self.fd = self.out.stdin.fileno()

    def revive(self):
        """0.3.84: once a second. The player died (PipeWire restarted, a crash): the C audio thread has
        stopped on the broken pipe, so start both again. At most 5 times a minute. True when it did"""
        if self.t or not self.run or self.out.poll() is None:
            return False
        now = time.monotonic()
        self.revived = [t for t in self.revived if now - t < 60]
        if len(self.revived) >= 5:
            return False
        self.revived.append(now)
        self.revivals += 1
        LIB.djeng_stop()
        try:
            self.out.stdin.close()
        except OSError:
            pass
        try:
            self.play()
        except OSError:
            return False                            # still dead: the next second tries again
        self.rt = LIB.djeng_start(C.byref(self.m), self.fd, BLOCK)
        if self.rt == 0 and hasattr(LIB, "djeng_tid"):
            self.rt = self.rtkit()
        return True

    @staticmethod
    def rtkit():
        """no RT rlimit for this user: ask rtkit (as PipeWire does) to make the audio thread real-time.
        2 when it worked, else 0"""
        try:
            import resource
            resource.setrlimit(resource.RLIMIT_RTTIME, (200000, 200000))   # rtkit insists on a limit
            tid = 0
            for _ in range(100):
                tid = LIB.djeng_tid()
                if tid:
                    break
                time.sleep(0.005)
            r = subprocess.run(["busctl", "--system", "call", "org.freedesktop.RealtimeKit1",
                                "/org/freedesktop/RealtimeKit1", "org.freedesktop.RealtimeKit1",
                                "MakeThreadRealtimeWithPID", "ttu", str(os.getpid()), str(tid), "18"],
                               capture_output=True, timeout=5)
            return 2 if tid and r.returncode == 0 else 0
        except (ImportError, OSError, ValueError, subprocess.SubprocessError):
            return 0

    master = property(lambda s: s.m.master, lambda s, v: setattr(s.m, "master", v))
    xf = property(lambda s: s.m.xf, lambda s, v: setattr(s.m, "xf", v))
    @property
    def split(self):
        return self.split_want

    @property
    def master_sink(self):
        return self._msink

    @master_sink.setter
    def master_sink(self, v):
        self._msink = v
        if hasattr(self, "m") and hasattr(self, "split_want"):
            self.split = self.split_want            # the split follows where the master goes

    @property
    def master_bt(self):
        """a Bluetooth master: split cue has no use there (the speaker mixes both sides to one)"""
        return "bluez" in str(self._msink or "").lower()

    @split.setter
    def split(self, v):
        self.split_want = int(v)                    # SPLIT_LABELS; djeng: 1 L cue / R master, 2 L master / R cue
        self.m.split = min(self.split_eff, 2) if self.phones is None and not self.master_bt else 0   # USB headphones, Bluetooth master: stereo

    @property
    def split_eff(self):
        return self.split_want if self.route is None else self.route
    mlevel = property(lambda s: s.m.mlevel)
    busy = property(lambda s: s.m.busy)
    worst = property(lambda s: s.m.worst)

    def reset(self, i):
        LIB.djeng_reset(C.byref(self.m), i)

    def loop(self):
        """PC tests only: the same job as the C audio thread"""
        p = C.byref(self.m)
        mv = memoryview(self.buf)[:BLOCK * 4]
        tr = os.environ.get("CZDJ_TRACE")            # one line per block: each deck's state (hitch hunting)
        tf = open(tr, "w") if tr else None
        while self.run:
            t0 = time.perf_counter()
            with self.lock:
                LIB.djeng_mix(p, BLOCK, self.buf)
                # PC-test path only: the device taps djeng.c's C ring instead.
                if self.test and self.rec is not None and self.rec.active:
                    self.rec.push(mv)            # memoryview of self.buf, no allocation in the loop
                if tf:
                    m = self.m
                    tf.write(f"{m.master} {m.xf:.4f} " + " ".join(
                        f"{d.pos:.1f} {d.rate_now:.6f} {d.trim:.6f} {d.amp:.2f} {d.eq[0]:.3f} {d.kill[0]} "
                        f"{d.playing} {d.sync} {d.snap}" for d in m.d) + chr(10))
            dt = time.perf_counter() - t0
            self.m.busy = 0.9 * self.m.busy + 0.1 * dt / (BLOCK / OSR)
            self.m.worst = max(self.m.worst, dt)
            try:
                v = mv
                while v:
                    k = os.write(self.fd, v)
                    v = v[k:]
            except (BrokenPipeError, OSError, ValueError):
                return

    def ringstats(self):
        a = (C.c_int64 * 10)()
        if hasattr(LIB, "djeng_ringstats"):
            LIB.djeng_ringstats(a)
        return list(a)

    def vol_sink(self):
        """Sink the Fn volume/mute keys must control (None -> @DEFAULT_SINK@).

        The master stream is pinned with --target when a USB card is present, so its sink must be
        used even though PipeWire's default is the USB card. With no pin, follow the current
        default; a connected Bluetooth sink is named explicitly so the keys keep working if the
        default flips for another stream. PFL/USB headphones are a separate pw-cat stream and are
        deliberately left alone.
        """
        if self.master_sink:
            return self.master_sink
        d = default_sink()
        if d and is_bluetooth_sink(d):
            return d
        return None

    def poll_phones(self):
        """once a second: a USB sound card came or went -> start or stop the headphone output"""
        if self.t or self.phones_busy or not hasattr(LIB, "djeng_phones"):
            return
        pref = self.phones_pref
        if pref is not None:                      # 0.3.62: esc > Audio outputs > Phones (off, or a chosen output)
            cards = (pref,) if pref else ()
        elif self.test:
            cards = ("test",) if os.environ.get("CZDJ_PHONES_SINK") else ()
        else:
            cards = usb_cards()
        lost = self.phones is not None and (self.phones.poll() is not None or self.ringstats()[6] < 0)
        if cards == self.cards and not lost and not (cards and self.phones is None and self.phones_try > 0):
            return
        if cards != self.cards:
            self.phones_try = 6                   # PipeWire takes a moment to make the new sink
        self.cards = cards
        self.phones_busy = True
        threading.Thread(target=self._phones_job, args=(bool(cards), pref or None), daemon=True).start()

    phones_try = 0

    def _phones_job(self, want, node=None):
        try:
            if self.phones is not None:
                self._phones_off()
            if not want:
                return
            if self.phones_try > 0:
                self.phones_try -= 1
            if self.test:                         # a test never reaches a real output
                usb = os.environ.get("CZDJ_PHONES_SINK")
            else:
                usb = node or sinks()[1]
            if not usb:
                return
            self.phones_try = 0
            nofb = self.test or node is not None  # a chosen output never falls back to the master's speaker
            p = subprocess.Popen(["pw-cat", "--playback", "--raw", "--format", "s16", "--rate", str(OSR), "--channels",
                                  "2", "--latency", "%dms" % (PWQ * QUANTUM * 1000 // OSR), "-P", "{ node.force-quantum = %s%s %s }" % (os.environ.get("CZDJ_PQ", str(QUANTUM)), " node.dont-fallback = true" * nofb, PHONES_PROP),
                                  "--target", usb, "-"], stdin=subprocess.PIPE,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=pw_env())
            fd = p.stdin.fileno()
            try:
                import fcntl
                fcntl.fcntl(fd, 1031, 131072)           # 16 slots: a pipe fills by pages, not bytes
                fcntl.fcntl(fd, fcntl.F_SETFL, fcntl.fcntl(fd, fcntl.F_GETFL) | os.O_NONBLOCK)
            except (ImportError, OSError, ValueError):
                pass
            rt_player(p)
            self.phones, self.phones_name = p, usb
            self.split = self.split_want
            LIB.djeng_phones(fd)
            self.phones_msg = ("Phones: " + self.phones_label) if node and self.phones_label else "USB headphones on"
        finally:
            self.phones_busy = False

    def _phones_off(self):
        p, self.phones = self.phones, None
        if p is None:                             # already off (a job and close ran into each other)
            return
        LIB.djeng_phones(-1)
        time.sleep(0.05)                          # let the audio thread finish a write in progress
        self.split = self.split_want
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.terminate()
            p.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            pass
        self.phones_msg = "Phones off" if self.phones_pref is not None else "USB headphones off"

    def close(self):
        self.run = False
        if self.t:
            self.t.join(timeout=0.5)
        else:
            if self.phones is not None:
                self._phones_off()
            # 0.3.81: a player stuck on a dead device would block the audio thread's write, and so the quit
            unstick = threading.Timer(2.0, self.out.kill)
            unstick.start()
            LIB.djeng_stop()
            unstick.cancel()
        try:
            self.out.stdin.close()
        except OSError:
            pass
        try:
            self.out.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.out.terminate()


# ---------------------------------------------------------------------------------------------- analysis
BULK_IDLE = 10.0                            # s without a playing deck before "Analyse all" goes on
BULK_MIN_FREE = 600 << 20                   # it stops below this much room on the card


def needs_bulk(path):
    """no complete current analysis. The decoded audio is not asked for: it is dropped when the cache is full"""
    try:
        with np.load(A.paths(path, CACHE)[1], allow_pickle=False) as z:
            return int(z["ver"]) < A.VERSION or bool("partial" in z.files and int(z["partial"]))
    except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile):
        return True


def local_tracks(root):
    out = []
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(n for n in dirs if not n.startswith("."))
        out += [os.path.join(base, n) for n in sorted(files)
                if not n.startswith(".") and n.lower().endswith(A.EXTS)]
    return out


def cache_room():
    """is the decoded audio still within its cap (so keeping the newest pushes nothing out)?"""
    try:
        return sum(e.stat().st_size for e in os.scandir(CACHE) if e.name.endswith(".pcm")) <= PCM_CAP
    except OSError:
        return False


def analysis_prefix(one_core=True):
    """0.3.94: what djanalyze.py is started through: idle disk priority, and the last core only"""
    if sys.platform == "win32":
        return []
    cmd = ["ionice", "-c3"] if os.path.exists("/usr/bin/ionice") else []
    n = os.cpu_count() or 1
    if one_core and n > 1 and os.path.exists("/usr/bin/taskset"):
        cmd = ["taskset", "-c", str(n - 1)] + cmd
    return cmd


def disk_free(path):
    """free bytes where path is (or will be); plenty when it cannot be told"""
    import shutil
    try:
        return shutil.disk_usage(path if os.path.isdir(path) else os.path.dirname(path) or ".").free
    except OSError:
        return 1 << 62


VID_FPS = int(os.environ.get("CZDJ_VID_FPS", "10"))   # 0.8.19: tests try 25 (fbenc paces itself)
VID_HALF = os.environ.get("CZDJ_VID_HALF", "1") != "0"   # 0.8.19: H.264 at half size: its CMA grab is 5 MB, not 18
FBENC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fbenc")   # 0.8.19: half-size grab + hardware H.264
VID_SESSION = os.environ.get("CZDJ_VID_SESSION", "0") == "1"   # 0.8.19: the session encoder (test only)
VID_MIN_FREE = 500 << 20                       # video + WAV + the MP4 made from them


def lit_window(col):
    """0.8.19: a lit button's "lit window" look: (body, inner rim, label, label halo). The key looks pressed in
    (dark body in its colour, coloured rim, sunken lip) and its label glows"""
    def sc(k):
        return tuple(max(0, min(255, int(c * k))) for c in col)
    return sc(0.16), sc(0.55), tuple(int(c * 0.55 + 255 * 0.45) for c in col), sc(0.40)


PBTN_CACHE = {}                                  # 0.8.19: pbutton sprites
LIT_LIP = ((3, 3, 5), (60, 60, 70))                # sunken lip: top/left shadow, bottom/right highlight


def lit_text(dr, xy, label, f, fg, halo):
    """a glowing label: a 1 px halo in the button's colour, then the bright label"""
    x, y = xy
    for ox, oy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        dr.text((x + ox, y + oy), label, font=f, fill=halo)
    dr.text((x, y), label, font=f, fill=fg)


def ffmpeg_seconds(line):
    """the out_time of one -progress line, in seconds (ffmpeg calls microseconds out_time_ms)"""
    for k in ("out_time_us=", "out_time_ms="):
        if line.startswith(k):
            try:
                v = float(line[len(k):].strip())
            except ValueError:
                return None
            return v / 1e6  # ffmpeg's out_time_ms is microseconds too (older builds name it that way)
    return None


def tool_cmd(name):
    """the command for a tool: tests set CZDJ_FFMPEG/CZDJ_FFPROBE to "python|fake.py" """
    v = os.environ.get("CZDJ_" + name.upper())
    return v.split("|") if v else [name]


def recording_files(d):
    """Recordings: base name -> {'wav', 'mp4', 'mtime'}; one row per mix, newest first"""
    out = {}
    try:
        names = os.listdir(d)
    except OSError:
        return out
    for n in names:
        ext = os.path.splitext(n)[1].lower()
        if ext not in (".wav", ".mp4") or n.startswith("."):
            continue
        p = os.path.join(d, n)
        try:
            mt = os.path.getmtime(p)
        except OSError:
            continue
        e = out.setdefault(os.path.splitext(n)[0], {"wav": None, "mp4": None, "mtime": 0.0})
        e[ext[1:]] = p
        e["mtime"] = max(e["mtime"], mt)
    return out


def rec_info(r):
    """(tag, seconds, megabytes) of a recording row: WAV (audio, loads to a deck) or WAV+MP4"""
    import wave
    wav, mp4 = r.get("wav"), r.get("mp4")
    tag = "WAV+MP4" if wav and mp4 else ("WAV" if wav else "VIDEO")
    secs = 0
    try:
        with wave.open(wav, "rb") as w:
            secs = int(w.getnframes() / max(1, w.getframerate()))
    except Exception:
        pass
    try:
        mb = sum(os.path.getsize(p) for p in (wav, mp4) if p) / 1e6
    except OSError:
        mb = 0.0
    return tag, secs, mb


def valid_mix_name(t):
    """False for empty, paths, dots and control characters; the extension is added by the caller"""
    t = str(t or "").strip()
    return bool(t) and t not in (".", "..") and len(t) <= 48 and not any(
        c in t for c in ("/", "\\", "\x00", "\n", "\r")) and all(ord(c) >= 32 for c in t)


VID_ENCODERS = (("h264_v4l2m2m", ["-b:v", "2M", "-num_output_buffers", "2"]),
                ("mpeg4", ["-q:v", "5"]))                                       # hardware first
# run on its own after the recording (it outlives a quit): screen + WAV into one MP4; the WAV is always kept
VID_MUX = r"""
import json, os, subprocess, sys, threading, time
data = json.loads(sys.argv[1])
ff, probe, video, wav, out, nice = data[:6]
lead = float(data[6]) if len(data) > 6 else 0.0      # video pre-roll before the WAV opened
threads = bool(data[7]) if len(data) > 7 else False
fadv = bool(data[8]) if len(data) > 8 else False
wav_t0 = float(data[9]) if len(data) > 9 else 0.0    # 0.3.102: wall clock when the WAV opened
raw = float(data[10]) if len(data) > 10 else 0.0    # 0.8.19: frames per second of a raw H.264 stream (0: an MKV)
vin = ["-r", "%g" % raw, "-f", "h264"] if raw else []   # -r: the stream's own timing would win over -framerate
pin = ["-f", "h264"] if raw else []                 # ffprobe has no -r
secs = float(data[11]) if len(data) > 11 else 0.0   # 0.8.19: how long fbenc filmed, wall seconds   # 0.8.19: the raw stream has no timestamps
a = max(0.0, (os.path.getsize(wav) - 44) / 192000.0)
def fnum(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0
start = 0.0
try:
    info = json.loads(subprocess.check_output(
        probe + ["-v", "error", "-show_entries", "format=duration,start_time",
                 "-of", "json", *pin, video]))
    fmt = info.get("format") or {}
    dur = fnum(fmt.get("duration"))
    start = fnum(fmt.get("start_time"))
except (OSError, ValueError, TypeError, KeyError, subprocess.CalledProcessError):
    dur = 0.0
if raw:                                              # 0.8.19: a raw stream has no duration: count its pictures
    try:
        n = subprocess.check_output(probe + ["-v", "error", *pin, "-count_packets", "-select_streams", "v:0",
                                             "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", video])
        n = int(n.split()[0])
        if secs > 1.0 and abs(n / secs - raw) > 0.02 * raw:
            raw = n / secs                           # the encoder dropped pictures (25 fps under load): keep time
            vin = ["-r", "%.4f" % raw, "-f", "h264"]
        dur, start = n / raw, 0.0
    except (OSError, ValueError, IndexError, subprocess.CalledProcessError):
        dur = 0.0
epoch = start > 1e8                                  # 0.3.102: -copyts writes wall-clock times
d = dur - start if epoch else dur                    # format=duration is the END epoch then
if d <= 0:
    d = max(0.1, a)
VID_AV_TRIM = 0.15                                  # 0.3.100: sound trailed the picture by 0.11 and 0.26 s
offset = start - wav_t0 if epoch and wav_t0 > 0 else None
if raw:
    # 0.8.19: the session encoder starts the file at its next IDR, so the picture is late by lead: the audio
    # skips exactly that and the video is kept whole.
    vskip, askip = max(0.0, -lead), max(0.0, lead)   # fbenc: lead < 0 when the picture began first
elif offset is not None and abs(offset) <= 60:
    # 0.3.102: real timestamps. This covers the warm pre-roll, so lead is not subtracted as well.
    askip = max(0.0, offset)
    vskip = max(0.0, -offset)
else:
    # 0.3.100 estimate: both stopped together, so the extra WAV is at the start. The optional warm
    # pre-roll shortens the video first, so it is not subtracted from the audio a second time.
    vskip = min(max(0.0, lead), max(0.0, d - 0.1))
    askip = max(0.0, (a - max(0.1, d - vskip) if vskip else a - d) + VID_AV_TRIM)
vskip = min(vskip, max(0.0, d - 0.1))
askip = min(askip, max(0.0, a - 0.1))
total = max(0.1, min(max(0.0, d - vskip), max(0.0, a - askip)))
expected = os.path.getsize(video) + total * 192000.0 / 8.0   # 0.3.102: size-based mux progress
if fadv and hasattr(os, "posix_fadvise"):
    for p in (wav, video):
        try:
            fd = os.open(p, os.O_RDONLY)
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_SEQUENTIAL)
            os.close(fd)
        except OSError:
            pass
part = out + ".part"
try:
    os.remove(part)
except OSError:
    pass
last = [0.0]
lock = threading.Lock()
def emit(frac):
    frac = min(0.99, max(0.0, frac))
    with lock:
        if frac <= last[0] + 1e-6:
            return
        last[0] = frac
        print("P %.4f" % frac, flush=True)
def part_frac():
    try:
        return os.path.getsize(part) / expected if expected > 0 else 0.0
    except OSError:
        return 0.0
def join(codec):
    th = ["-threads", "1"] if threads else []
    cmd = nice + ff + ["-nostdin", "-loglevel", "error", *th, "-progress", "pipe:1", "-y",
        *([] if raw and not vskip else ["-ss", "%.3f" % vskip]), *vin, "-i", video,
        "-ss", "%.3f" % askip, "-i", wav,
        "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a"] + codec + [
        "-b:a", "192k", *(["-t", "%.3f" % total] if raw else ["-shortest", "-shortest_buf_duration", "1"]),
        "-flush_packets", "1",
        "-f", "mp4", part]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
    def relay():
        for line in p.stdout:                        # ffmpeg's own out_time, when it comes
            for k in ("out_time_us=", "out_time_ms="):
                if line.startswith(k):
                    try:
                        v = float(line[len(k):].strip())
                    except ValueError:
                        continue
                    emit(v / 1e6 / total)
                    break
    t = threading.Thread(target=relay, daemon=True)
    t.start()
    while p.poll() is None:                          # 0.3.102: keep moving when ffmpeg is silent
        emit(part_frac())
        time.sleep(0.5)
    t.join(0.5)
    emit(part_frac())
    return p.wait()
if join(["libmp3lame", "-compression_level", "7"]) and join(["aac", "-aac_coder", "fast"]):
    try:
        os.remove(part)                          # no half-muxed .part left beside the recordings
    except OSError:
        pass
    sys.exit(1)
if fadv and hasattr(os, "posix_fadvise"):
    try:
        fd = os.open(part, os.O_RDONLY)
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        os.close(fd)
    except OSError:
        pass
os.replace(part, out)
os.remove(video)
print("DONE", flush=True)
"""


class VidRec:
    """0.3.97: ffmpeg reads the framebuffer (so the scroller's lanes are in the picture); sound is the mix WAV"""

    def __init__(self):
        self.p = self.mux = self.fin = None
        self.said = ""                             # the toast if no MP4 comes of it
        self.dev, self.size, self.wav, self.enc, self.t0 = "", (0, 0), "", 0, 0.0
        self.video = self.out = ""
        self.dur = 0.0                             # known length of the finished capture
        self.stage, self.pct = "", 0.0              # current stage, monotonic 0..99 until the file exists
        self.cap_s, self.mux_f = 0.0, 0.0           # last real ffmpeg out_time / mux fraction
        self.done = False                           # only set when the final MP4 is in place
        self.warm_wait, self.warm_t, self.lead = False, 0.0, 0.0   # task D/E video pre-roll
        self.wav_t0 = 0.0                          # 0.3.102: time.time() when the WAV opened
        self.cap_t0 = 0.0                          # 0.3.103: first wall-clock capture out_time
        self.save_t0, self.shown, self.shown_t = None, 0.0, None   # 0.3.103: save creep state
        self.now = None                            # 0.3.103: optional test clock
        self.sess = self.se = None                 # 0.8.19: the session encoder / this recording running on it
        self.first_t = 0.0                         # 0.8.19: fbenc's wall clock of its first frame
        self.film_s = 0.0                           # 0.8.19: how long fbenc filmed (seconds), 0: unknown
        self.rd = None                             # the capture's progress reader thread

    def bump(self, lo, hi, frac=1.0):
        """stage weights: advance, never go backwards, and never claim 100 early"""
        v = lo + (hi - lo) * min(1.0, max(0.0, float(frac)))
        self.pct = max(self.pct, min(99.0, v))

    def save_percent(self):
        """0.3.103: real progress wins; otherwise creep towards 89 so the bar never freezes"""
        if self.done:
            return 100
        now = (self.now or time.monotonic)()
        if self.saving:
            if self.save_t0 is None:
                self.save_t0 = now                 # a save seen before stop(): start the creep now
            if self.shown < self.pct:              # real progress always wins when it is higher
                self.shown = self.pct
            if self.shown_t is None:
                self.shown_t = self.save_t0        # catch up the time already spent saving
            dt = max(0.0, now - self.shown_t)
            self.shown_t = now
            if self.shown < 89.0 and dt > 0.0:
                expected = 5.0 + 0.25 * max(0.0, self.dur)   # mux start + a quarter of the clip
                step = (89.0 - self.shown) * min(1.0, dt / max(0.2, expected))
                step = max(step, 0.6 * dt)     # never let the banner sit still: 1% every ~1.7 s
                self.shown = min(89.0, self.shown + step)
        return max(0, min(99, int(max(self.shown, self.pct))))

    def read_progress(self, pipe, cap):
        """a daemon reader: -progress lines never touch the audio or the UI thread's read path"""
        try:
            for line in pipe:
                if cap and line.startswith("t0="):   # 0.8.19: fbenc's first frame, for the mux's offset
                    try:
                        self.first_t = float(line[3:])
                    except ValueError:
                        pass
                    continue
                if cap and line.startswith("frames="):   # 0.8.19: fbenc's last line: "frames=<n> secs=<s>"
                    try:
                        self.film_s = float(line.split()[1].split("=")[1])   # the seconds it ran
                    except (ValueError, IndexError):
                        pass
                    continue
                sec = ffmpeg_seconds(line)
                if sec is None:
                    continue
                if cap:
                    if sec > 1e8:                  # 0.3.103: -copyts gives wall-clock epochs
                        if self.cap_t0 <= 0.0:
                            self.cap_t0 = sec
                            sec = 0.0
                        else:
                            sec = max(0.0, sec - self.cap_t0)
                    self.cap_s = max(self.cap_s, sec)
                    self.bump(12, 32, sec / max(0.2, self.dur))
                else:
                    self.mux_f = max(self.mux_f, sec)
                    if line.startswith("out_time"):
                        self.bump(32, 99, self.mux_f)
        except (OSError, ValueError):
            pass

    def read_mux(self, pipe):
        try:
            for line in pipe:
                if line.startswith("P "):
                    try:
                        f = float(line[2:])
                    except ValueError:
                        continue
                    self.mux_f = max(self.mux_f, f)
                    self.bump(32, 99, f)
                elif line.strip() == "DONE":
                    self.bump(32, 99, 1.0)         # still not 100: vid_tick checks the file first
        except (OSError, ValueError):
            pass

    @property
    def active(self):
        return self.p is not None or self.se is not None

    @property
    def closing(self):
        """0.3.99: the thread that closes the WAV and the capture is still at it (it owns the recorder)"""
        return self.fin is not None and self.fin.is_alive()

    @property
    def saving(self):
        return self.closing or self.mux is not None and self.mux.poll() is None

    def tool(self, name):
        v = os.environ.get("CZDJ_" + name.upper())               # tests: "python|fake.py"
        return v.split("|") if v else [name]

    def nice(self, n):
        return ["nice", "-n", str(n)] if os.path.exists("/usr/bin/nice") else []

    def half(self):
        """0.8.19: True when fbenc films the screen: half size, straight into the hardware encoder. ffmpeg spent
        ~22 s paging in its libraries under a playing set before its first frame; fbenc starts in 0.04 s"""
        w, h = self.size
        return (VID_HALF and VID_ENCODERS[self.enc][0] == "h264_v4l2m2m" and 640 < w <= 1920 and h <= 1088
                and os.access(FBENC, os.X_OK))

    def command(self):
        w, h = self.size
        enc, opts = VID_ENCODERS[self.enc]
        if self.half():
            # 0.8.19: every other row, pixel pairs averaged (17.6 ms of CPU a frame); at 960x540 the encoder takes
            # ~5 MB of CMA, not ~18 MB, which stalled PipeWire when a recording started. Raw H.264 out; stdout
            # has t0= (its first frame's wall clock) and out_time_us= progress lines
            return self.nice(5) + [FBENC, self.dev, str(VID_FPS), self.video]
        if enc == "h264_v4l2m2m" and 640 < w <= 1920 and h <= 1088 and not VID_HALF:
            pix, opts = ["-pix_fmt", "rgb565le"], ["-b:v", "3M", "-num_output_buffers", "2"]   # 0.3.98
        else:
            w, h = (w // 2, h // 2) if w > 640 else (w * 2, h * 2)
            pix = ["-vf", f"scale={w}:{h}:flags=fast_bilinear,format=yuv420p"]
        th = ["-threads", "1"] if E_SAVE_THREADS else []
        return (self.nice(5) + self.tool("ffmpeg") +
                ["-nostdin", "-loglevel", "error", *th, "-progress", "pipe:1", "-y", "-copyts",
                 "-f", "fbdev",
                 "-framerate", str(VID_FPS), "-i", self.dev,
                 *pix, "-c:v", enc, *opts,
                 "-g", str(VID_FPS * 2), self.video])

    def spawn(self):
        self.t0 = time.monotonic()
        self.cap_t0 = 0.0                          # 0.3.103: each capture has its own epoch base
        self.first_t, self.film_s = 0.0, 0.0
        if self.half():
            self.video = os.path.splitext(self.video)[0] + ".h264"
        elif self.video.endswith(".h264"):         # fbenc gave out: ffmpeg writes an MKV again
            self.video = os.path.splitext(self.video)[0] + ".mkv"
        self.p = subprocess.Popen(self.command(), stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.rd = threading.Thread(target=self.read_progress, args=(self.p.stdout, True), daemon=True)
        self.rd.start()

    def start(self, dev, size, wav, warm=False):
        self.dev, self.size, self.wav, self.enc = dev, size, wav, 0
        base = os.path.splitext(wav)[0]
        self.video, self.out = base + "_screen.mkv", base + ".mp4"
        self.warm_wait, self.warm_t, self.lead = bool(warm), time.monotonic() if warm else 0.0, 0.0
        s = None if warm else self.sess            # 0.8.19: a ready session encoder films this one instead
        if s is not None and s.ok and s.dev == dev and s.size == size:
            self.se, self.video = s, base + "_screen.h264"
            self.t0, self.cap_t0 = time.monotonic(), 0.0
            s.record_begin(self.video, self.wav_t0)
            return
        self.spawn()

    def retarget(self, wav):
        """a pre-started capture is adopted when the WAV opens; the mux trims its lead"""
        if not self.warm_wait:
            return
        old, base = self.video, os.path.splitext(wav)[0]
        self.wav, self.video, self.out = wav, base + "_screen" + os.path.splitext(old)[1], base + ".mp4"
        self.lead = max(0.0, time.monotonic() - self.warm_t)
        if old != self.video:
            try:
                if os.path.exists(old):
                    os.replace(old, self.video)
            except OSError:
                pass
        self.t0 += self.lead                      # the real start is now, not the warm-up time
        self.pct, self.cap_s = 0.0, 0.0
        self.warm_wait = False

    def cancel_warm(self):
        p, self.p = self.p, None
        self.warm_wait = False
        if p is not None and p.poll() is None:
            p.send_signal(signal.SIGINT if os.name != "nt" else signal.SIGTERM)
            try:
                p.wait(2)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        try:
            if self.video:
                os.remove(self.video)
        except OSError:
            pass
        self.video = self.out = self.wav = ""
        self.warm_t = self.lead = 0.0

    def died(self):
        """True: the capture stopped by itself and no other encoder is left to try"""
        if self.p is None or self.p.poll() is None:
            return False if self.se is None else not self.se.alive   # 0.8.19: the session encoder gave out
        if time.monotonic() - self.t0 < 8 and self.enc + 1 < len(VID_ENCODERS):
            self.enc += 1
            try:
                self.spawn()
                return False
            except OSError:
                pass
        return True

    def stop(self, wav_stop):
        """end the capture; a thread then ends the WAV (wav_stop: an fsync, seconds on the card) and starts
        the mux"""
        p, self.p = self.p, None
        s, self.se = self.se, None                 # 0.8.19: the session encoder stays, its recording ends here
        self.done, self.pct = False, 0.0
        self.dur = max(0.2, time.monotonic() - self.t0)
        self.save_t0 = (self.now or time.monotonic)()   # 0.3.103: save creep starts at stop
        self.shown, self.shown_t = 0.0, None
        self.cap_t0 = 0.0                          # 0.3.103: rebase the capture flush after stop
        self.warm_wait = False
        self.stage = "wav"
        if p is None and s is None:
            return
        if p is not None and p.poll() is None:
            p.send_signal(signal.SIGINT if os.name != "nt" else signal.SIGTERM)
        self.fin = threading.Thread(target=self.finish, args=(p, wav_stop, s))
        self.fin.start()

    def finish(self, p, wav_stop, s=None):
        self.bump(0, 12, 0.0)                       # WAV close: no signal from mixrec, so mark entry and exit
        try:
            if s is not None:                       # 0.8.19: the last pictures come out and close the file
                s.record_end()
                self.lead = s.lead                  # how late the first one was: the mux skips that much audio
            elif self.video.endswith(".h264") and self.first_t > 0 and self.wav_t0 > 0:
                self.lead = self.first_t - self.wav_t0   # 0.8.19 fbenc: < 0 when a warm start began before the WAV
            wav_stop()
        finally:
            self.bump(0, 12, 1.0)
            self.stage = "capture"
            if p is not None:
                try:
                    p.wait(10)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
                if self.rd is not None:
                    self.rd.join(2.0)               # 0.8.19: fbenc's frames= line is read before the mux
            self.bump(12, 32, 1.0)                  # the capture file is complete
        if not (os.path.isfile(self.video) and os.path.getsize(self.video)):
            self.stage = "failed"
            return
        self.stage = "mux"
        arg = json.dumps([self.tool("ffmpeg"), self.tool("ffprobe"), self.video, self.wav, self.out,
                          self.nice(19), self.lead, E_SAVE_THREADS, E_SAVE_FADVISE, self.wav_t0,
                          VID_FPS if self.video.endswith(".h264") else 0, self.film_s])
        self.mux = subprocess.Popen([sys.executable, "-c", VID_MUX, arg], stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                    bufsize=1, start_new_session=True)
        threading.Thread(target=self.read_mux, args=(self.mux.stdout,), daemon=True).start()


class VidSession:
    """0.8.19: one h264_v4l2m2m encoder for the whole session. Starting it takes ~28 MB of CMA, which stalls PipeWire
    while a deck plays, so it starts while nothing is audible, is primed with one frame and is then fed only while
    a recording lasts. It reads the framebuffer itself; its Annex-B output is cut at IDR pictures: one file per
    recording, which VID_MUX then takes as a raw H.264 stream"""

    def __init__(self, vid, dev, size):
        self.vid, self.dev, self.size = vid, dev, size
        self.p, self.th = None, None                # the encoder and its feeder thread
        self.lk, self.go = threading.Lock(), threading.Event()   # go: set when a recording begins
        self.quit, self.fail = False, ""            # the app is closing / why it is unusable
        self.primed, self.fed = False, 0.0          # its first picture came out / when the priming frame was taken
        self.rec, self.t0, self.n, self.last = None, 0.0, 0, -1e9   # the recording being fed
        self.n_out = self.n_in = 0                  # frames ever fed / pictures the encoder returned
        self.want, self.k = False, 0                # waiting for the IDR / pictures dropped before it
        self.path, self.fh, self.frames = "", None, 0   # the .h264 being written and its pictures
        self.lead, self.wav_t0, self.wall0 = 0.0, 0.0, 0.0   # the first picture's time against the WAV's
        self.sps, self.pps = b"", b""               # the latest parameter sets, written before a file's IDR

    @staticmethod
    def fits(size):
        """the picture the old path gives to h264_v4l2m2m as rgb565le: the HDMI framebuffer"""
        w, h = size
        return VID_ENCODERS[0][0] == "h264_v4l2m2m" and 640 < w <= 1920 and h <= 1088

    @property
    def alive(self):
        return self.p is not None and self.p.poll() is None and not self.fail

    @property
    def ok(self):
        """ready to film. Primed once a picture came out (the CMA is taken by then); an encoder that holds its
        one frame until a second arrives counts as primed 2 s after it took the first"""
        return self.alive and (self.primed or self.fed > 0 and self.fed + 2.0 < time.monotonic())

    def command(self):
        w, h = self.size
        return (self.vid.nice(5) + self.vid.tool("ffmpeg") +
                ["-nostdin", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb565le", "-s", f"{w}x{h}",
                 "-framerate", str(VID_FPS), "-i", "pipe:0", "-c:v", "h264_v4l2m2m", "-b:v", "3M",
                 "-num_output_buffers", "2", "-g", str(VID_FPS * 2), "-f", "h264", "pipe:1"])

    def start(self):
        if self.th is None and not self.quit:
            self.th = threading.Thread(target=self._run, daemon=True)   # the first frame takes seconds
            self.th.start()

    def _snap(self, mm, stride):
        """W*H*2 bytes as ffmpeg expects them: rows are copied when the framebuffer's stride is wider"""
        w, h = self.size
        if stride == w * 2:
            # 0.8.19: a view, not a copy: os.write() reads the framebuffer in the kernel with the GIL released;
            # a Python copy of its 4 MB (uncached memory) takes ~30 ms with the GIL held
            return memoryview(mm)[:stride * h]
        return b"".join(mm[y * stride:y * stride + w * 2] for y in range(h))

    def _put(self, frame):
        with self.lk:
            self.n += 1
            self.n_out += 1
        fd = self.p.stdin.fileno()
        while frame:
            frame = frame[os.write(fd, frame):]

    def _run(self):
        """the feeder: opens the framebuffer, starts the encoder, primes it with one frame, then feeds VID_FPS
        frames a second while a recording lasts. On time each frame is a new picture; behind schedule the same
        one is sent again, so the frame count keeps the wall clock the mux expects"""
        import mmap
        w, h = self.size
        try:
            stride = w * 2
            try:
                with open("/sys/class/graphics/%s/stride" % os.path.basename(self.dev)) as f:
                    stride = max(stride, int(f.read().split()[0]))
            except (OSError, ValueError, IndexError):
                pass
            fd = os.open(self.dev, os.O_RDONLY)
            try:
                mm = mmap.mmap(fd, stride * h, access=mmap.ACCESS_READ)
            finally:
                os.close(fd)
            self.p = subprocess.Popen(self.command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL)
            threading.Thread(target=self._read, daemon=True).start()
            self._put(self._snap(mm, stride))      # prime: the encoder takes its memory now, while nothing plays
            self.fed = time.monotonic()
            frame = None
            while not self.quit:
                with self.lk:
                    rec = self.rec
                if rec is None:
                    frame = None
                    self.go.wait()                 # nothing to do until a recording begins
                    self.go.clear()
                    continue
                due = rec + self.n / VID_FPS
                now = time.monotonic()
                if now < due:
                    time.sleep(min(0.004, due - now))
                    continue
                if due > self.last + 0.5 / VID_FPS:   # on time: a fresh picture
                    frame, self.last = self._snap(mm, stride), due
                self._put(frame)                   # behind: the same picture again, to catch up
        except (OSError, ValueError) as exc:
            self.fail = self.fail or str(exc) or type(exc).__name__

    def _quiet(self, fd):
        """True when the encoder has said all it has for now (a fifth of a second without a byte)"""
        try:
            return not select.select([fd], [], [], 0.2)[0]
        except (OSError, ValueError):                # a pipe this system cannot wait on: never assume
            return False

    def _cut(self, buf):
        """feeds every complete NAL unit at the start of buf to _nal(); returns the unfinished rest"""
        if not buf.startswith(b"\x00\x00\x01") and not buf.startswith(b"\x00\x00\x00\x01"):
            j = buf.find(b"\x00\x00\x01")           # anything before the first start code is not a NAL unit
            if j < 0:
                return buf[-2:]                     # a start code may be split across reads
            buf = buf[j:]
        while True:
            i = buf.find(b"\x00\x00\x01", 3)         # never the leading start code's own bytes
            if i < 0:
                return buf
            self._nal(buf[:i - 1 if buf[i - 1] == 0 else i])   # a leading zero belongs to the next one
            buf = buf[i:]

    def _read(self):
        """always drains the encoder, even idle: idle output is dropped, a recording keeps what follows its IDR.
        A NAL unit ends at the next start code, so when the encoder falls silent the last one is taken as it is"""
        buf = b""
        try:
            fd = self.p.stdout.fileno()
            while True:
                data = os.read(fd, 1 << 16)         # blocks: nothing happens while the encoder is idle
                while data:
                    buf = self._cut(buf + data)
                    if self._quiet(fd):
                        break
                    data = os.read(fd, 1 << 16)
                if buf:                             # quiet, or the end: the last NAL unit is complete
                    self._nal(buf)
                    buf = b""
                if not data:
                    return
        except (OSError, ValueError) as exc:
            self.fail = self.fail or str(exc) or "encoder output"

    def _nal(self, nal):
        """one NAL unit with its start code. Type is header & 0x1f: 1 a P picture's slice, 5 an IDR's, 7 SPS, 8 PPS"""
        k = 3 if nal[2] == 1 else 4                 # the header follows 00 00 01, or 00 00 00 01
        if len(nal) <= k:
            return
        t = nal[k] & 0x1f
        with self.lk:
            if t == 7:
                self.sps = nal
            elif t == 8:
                self.pps = nal
            elif 1 <= t <= 5 and len(nal) > k + 1 and nal[k + 1] & 0x80:   # the first slice of a picture
                self.n_in += 1
                self.primed = True
                if self.fh is None:
                    if not (self.want and t == 5):
                        if self.want:
                            self.k += 1            # before the IDR this recording starts at
                        return
                    self.lead = max(0.0, self.wall0 - self.wav_t0 + self.k / VID_FPS)   # the picture's real time
                    self.fh = open(self.path, "wb")
                    for x in (self.sps, self.pps):
                        self.fh.write(x)
                self.frames += 1
            if self.fh is None:
                return                             # idle, or a later slice of a dropped picture
            self.fh.write(nal)
            if self.rec is None and self.n_in >= self.n_out:
                self._shut()                       # the recording ended and the last picture is in the file

    def _shut(self):
        fh, self.fh = self.fh, None
        if fh is not None:
            fh.close()

    def record_begin(self, path, wav_t0):
        """feed from now on; the file starts at the next IDR, up to 2 s away (-g 20)"""
        with self.lk:
            self.path, self.wav_t0, self.wall0 = path, wav_t0, time.time()
            self.rec = self.t0 = time.monotonic()
            self.want, self.k, self.frames, self.lead, self.n, self.last = True, 0, 0, 0.0, 0, -1e9
        self.go.set()

    def record_end(self):
        """no more frames; True once the file is closed with a picture in it. An encoder that returned nothing
        for over 3 s is given up on, so later recordings take the old path"""
        with self.lk:
            self.rec, self.want = None, False
        end = time.monotonic() + 2.0
        while self.fh is not None and self.alive and time.monotonic() < end:
            time.sleep(0.01)                        # the encoder still holds the last pictures
        with self.lk:
            self._shut()
            if not self.frames and time.monotonic() - self.t0 > 3.0:
                self.fail = self.fail or "no picture"
            return self.frames > 0

    def close(self):
        """app quit: its input ends, so the encoder flushes and leaves; it is killed 2 s later if it is still there"""
        self.quit = True
        self.go.set()
        p, self.p = self.p, None
        if p is None:
            return
        try:
            p.stdin.close()
            p.wait(2)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            p.kill()


class VideoPlay:
    """0.3.103: one ffmpeg player: fbdev picture and pulse sound, software decode only."""

    def __init__(self, path, tool, fb, size, sink, null, probe=None, signaller=None):
        self.path, self.tool, self.fb, self.size = path, tool, fb, size
        self.sink, self.null, self.probe = sink, null, probe or ["ffprobe"]
        self.p = None
        self.paused = False
        self.failed_flag = False
        self.pos, self.cur = 0.0, 0.0                # media seconds before this run / this run
        self.base = 0.0                              # 0.3.103: media seconds when this run resumed
        self.signaller = signaller                   # 0.3.103: tests inject; default os.kill
        self.dim = None
        self.vf = None

    def video_size(self):
        """the clip's width,height from ffprobe; (0, 0) when it cannot be told"""
        if self.dim is None:
            self.dim = (0, 0)
            try:
                out = subprocess.run(
                    self.probe + ["-v", "error", "-select_streams", "v:0",
                                  "-show_entries", "stream=width,height",
                                  "-of", "csv=p=0:s=x", self.path],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                    timeout=10).stdout
                n = re.findall(r"\d+", out or "")
                if len(n) >= 2:
                    self.dim = (int(n[0]), int(n[1]))
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        return self.dim

    def _filter(self):
        w, h = self.size if self.size else (0, 0)
        if w <= 0 or h <= 0:
            return None
        if self.video_size() == (w, h):
            return None
        return ("scale=%d:%d:force_original_aspect_ratio=decrease:flags=fast_bilinear,"
                "pad=%d:%d:-1:-1" % (w, h, w, h))

    def command(self):
        """0.3.103: pace in the filters (realtime/arealtime), never -re, and no seek on resume"""
        cmd = self.tool + ["-nostdin", "-loglevel", "error", "-progress", "pipe:1"]
        cmd += ["-i", self.path, "-map", "0:v"]
        vf = self._filter()
        cmd += ["-vf", (vf + "," if vf else "") + "realtime=limit=0.5"]
        cmd += ["-pix_fmt", "rgb565le", "-f", "fbdev", self.fb]
        if not self.null:                            # CZDJ_NULL=1: no pulse output at all
            cmd += ["-map", "0:a", "-af", "arealtime=limit=0.5", "-f", "pulse",
                    "-buffer_duration", "100", "-device", str(self.sink or "default"), "czdj-video"]
        return cmd

    def _spawn(self):
        self.cur, self.base, self.pos = 0.0, 0.0, 0.0
        p = subprocess.Popen(self.command(), stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                             bufsize=1)
        self.p = p
        threading.Thread(target=self.read_progress, args=(p.stdout,), daemon=True).start()
        return p

    def read_progress(self, pipe):
        try:
            for line in pipe:
                sec = ffmpeg_seconds(line)
                if sec is not None:
                    self.cur = max(self.cur, max(0.0, sec - self.base))
        except (OSError, ValueError):
            pass

    def start(self):
        return self._spawn()

    def alive(self):
        if self.failed_flag:
            return False
        if self.paused:                              # a stopped pause is not "playback ended"
            return True
        return self.p is not None and self.p.poll() is None

    def failed(self):
        if self.failed_flag:
            return True
        return (self.p is not None and self.p.poll() is not None
                and self.p.returncode not in (0, None))

    def _signal(self, p, name):
        """0.3.103: SIGSTOP/SIGCONT the child we started; never by a name pattern"""
        if p is None:
            return False
        if self.signaller is not None:              # the PC tests have no SIGSTOP
            try:
                return self.signaller(p, name) is not False
            except OSError:
                return False
        sig = getattr(signal, name, None)
        if sig is None or not hasattr(os, "kill"):
            return False
        try:
            os.kill(p.pid, sig)
            return True
        except OSError:
            return False

    def _kill(self, p):
        if p is None:
            return
        if p.poll() is None:
            self._signal(p, "SIGCONT")              # a stopped child acts on SIGTERM only once continued
            try:
                p.terminate()                       # always by the PID we started, never by a name
            except OSError:
                pass
        try:
            p.wait(2)
        except subprocess.TimeoutExpired:
            try:
                p.kill()
            except OSError:
                pass
            try:
                p.wait()
            except subprocess.TimeoutExpired:
                pass

    def toggle(self):
        """space: SIGSTOP our ffmpeg and SIGCONT it in place (0.3.103: no respawn, no -ss)"""
        if self.paused:
            self.paused = False
            self._signal(self.p, "SIGCONT")
            return False
        p = self.p
        if p is None or p.poll() is not None:
            return False
        if not self._signal(p, "SIGSTOP"):
            return False
        self.paused = True
        self.pos += max(0.0, self.cur)              # position so far; the process keeps its place
        self.cur, self.base = 0.0, self.pos
        return True

    def stop(self):
        p, self.p = self.p, None
        self.paused = False
        self._kill(p)


USB_KEEP = "From USB"                  # 0.3.114: the library folder for tagged USB copies
COPY_RESERVE = 500 << 20               # room left free on the card
COPY_PLAY_RATE = 1 << 20               # USB bytes/s while a deck plays (NAS: the NAS pace setting)
COPY_MAX = 5000                        # files in one run


class _CopyFetch(N.Fetch):
    """a NAS copy that can be stopped"""
    proc = None

    def _pace(self, p, tmp, out):
        self.proc = p
        super()._pace(p, tmp, out)


class CardCopy:
    """0.3.114: copy tagged USB / NAS files and folders to the card, one file at a time in one thread.
    items: [{key, kind "usb"/"nas", src, root, dest, isdir, size, mtime, host, share}]. The sources are
    only read. Each file is written beside its place and renamed when complete; a file already there with
    the same size is skipped. held(): why the copy must wait now ('' = go); rate(kind): bytes/s, 0 = full;
    busy(dest): a deck is fetching that file itself."""

    def __init__(self, items, held, rate, busy, root):
        self.items, self.held, self.rate, self.busy, self.root = list(items), held, rate, busy, root
        self.stop, self.done, self.err, self.waiting = threading.Event(), False, "", ""
        self.scanning, self.files, self.n = True, 0, 0
        self.bytes, self.total = 0, 0
        self.copied = self.skipped = self.failed = 0
        self.ok_keys, self.fetch, self.lasterr = set(), None, ""
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def cancel(self):
        self.stop.set()
        f = self.fetch
        if f is not None and f.proc is not None:
            try:
                f.proc.kill()
            except OSError:
                pass

    def _inside(self, p):
        root = os.path.abspath(self.root)
        return os.path.abspath(p).startswith(root + os.sep)

    def _scan(self):
        """every file to copy: (item key, kind, src, dest, size, mtime, item)"""
        out, seen = [], set()

        def add(it, src, dest, size, mtime):
            if dest in seen or not self._inside(dest):
                return
            seen.add(dest)
            if len(out) >= COPY_MAX:
                raise OSError(f"more than {COPY_MAX} files: tag less")
            out.append((it["key"], it["kind"], src, dest, size, mtime, it))

        for it in self.items:
            if self.stop.is_set():
                break
            if it["kind"] == "usb":
                src = it["src"]
                if not os.path.exists(src):
                    self.failed += 1
                    self.lasterr = "source gone"
                    continue
                if not it["isdir"]:
                    try:
                        st = os.stat(src)           # the stick can be pulled while the scan runs
                    except OSError:
                        self.failed += 1
                        self.lasterr = "source gone"
                        continue
                    add(it, src, it["dest"], st.st_size, st.st_mtime)
                    continue

                def bad(e):
                    raise e
                for base, dirs, names in os.walk(src, onerror=bad):
                    dirs[:] = sorted(d for d in dirs if not d.startswith(".")
                                     and not os.path.islink(os.path.join(base, d)))
                    for n in sorted(names, key=str.lower):
                        p = os.path.join(base, n)
                        if n.startswith(".") or not n.lower().endswith(A.EXTS) or os.path.islink(p):
                            continue
                        try:
                            st = os.stat(p)         # the stick can be pulled while the scan runs
                        except OSError:
                            self.failed += 1
                            self.lasterr = "source gone"
                            continue
                        add(it, p, os.path.join(it["dest"], os.path.relpath(p, src)), st.st_size, st.st_mtime)
                    if self.stop.is_set():
                        break
                continue
            if not it["isdir"]:
                add(it, it["src"], it["dest"], it["size"], it["mtime"])
                continue
            stack = [(it["src"], it["dest"], 0)]
            while stack and not self.stop.is_set():
                rp, dest, depth = stack.pop()
                lst, err = N.listdir(it["host"], it["share"], rp, A.EXTS)
                if lst is None:
                    raise OSError("NAS: " + err)
                for name, isdir, size, mt in lst:
                    sub_rp = (rp + "/" + name).strip("/")
                    if not N.safe(sub_rp) or "/" in name or name in (".", ".."):
                        continue
                    if isdir:
                        if depth < 8:
                            stack.append((sub_rp, os.path.join(dest, name), depth + 1))
                    else:
                        add(it, sub_rp, os.path.join(dest, name), size, mt)
        return out

    def _run(self):
        try:
            self._copy_all()
        except Exception as e:                       # the app stays up whatever the drive or share does
            self.err = (getattr(e, "strerror", None) or str(e) or "copy failed")[:48]
        self.fetch, self.waiting, self.done = None, "", True

    def _copy_all(self):
        files = self._scan()
        todo = []
        for f in files:
            try:
                if os.path.getsize(f[3]) == f[4]:
                    self.skipped += 1
                    continue
            except OSError:
                pass
            todo.append(f)
        self.files = len(todo)
        self.total = sum(f[4] for f in todo)
        self.scanning = False
        if self.total and disk_free(self.root) - self.total < COPY_RESERVE:
            self.err = f"card too full: needs {self.total / 1e6:.0f} MB"
            return
        bad_keys, nas_fails, before = set(), 0, 0
        for key, kind, src, dest, size, mtime, it in todo:
            while not self.stop.is_set():
                self.waiting = self.held() or ("deck loading it" if self.busy(dest) else "")
                if not self.waiting:
                    break
                time.sleep(0.3)
            if self.stop.is_set():
                break
            self.n += 1
            self.bytes = before
            if disk_free(self.root) - size < COPY_RESERVE:
                self.err = "card full"
                break
            try:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                if kind == "usb":
                    self._usb_file(src, dest, size, mtime, before)
                else:
                    self._nas_file(it, src, dest, size, mtime, before)
                    nas_fails = 0
                if self.stop.is_set():
                    break
                self.copied += 1
            except OSError as e:
                if self.stop.is_set():
                    break
                self.failed += 1
                bad_keys.add(key)
                self.lasterr = (e.strerror or str(e))[:48]
                if kind == "usb" and not os.path.exists(it["src"]):
                    self.err = "USB drive removed"
                    break
                if kind == "nas":
                    nas_fails += 1
                    if nas_fails >= 2 or N.locked(it["host"]):     # never hammer a NAS that refuses us
                        self.err = "NAS: " + self.lasterr
                        break
            before += size
        if not self.stop.is_set() and not self.err:
            self.ok_keys = {it["key"] for it in self.items if os.path.exists(it["dest"])} - bad_keys

    def _usb_file(self, src, dest, size, mtime, before):
        tmp = dest + ".copy"
        adv = getattr(os, "posix_fadvise", None)
        sync = getattr(os, "fdatasync", os.fsync)
        ok = False
        try:
            with open(src, "rb") as fi, open(tmp, "wb") as fo:
                due, n, flushed = time.monotonic(), 0, 0
                while not self.stop.is_set():
                    w = self.held()
                    if w:                                # a recording starts: stop writing until it ends
                        self.waiting = w
                        time.sleep(0.3)
                        continue
                    self.waiting = ""
                    b = fi.read(65536)
                    if not b:
                        break
                    fo.write(b)
                    n += len(b)
                    self.bytes = before + n
                    if n - flushed >= 1 << 20:           # small writebacks, and no page cache build-up
                        fo.flush()
                        sync(fo.fileno())
                        if adv:
                            adv(fo.fileno(), 0, n, os.POSIX_FADV_DONTNEED)
                            adv(fi.fileno(), 0, n, os.POSIX_FADV_DONTNEED)
                        flushed = n
                    r = self.rate("usb")
                    now = time.monotonic()
                    if r > 0:
                        due = max(due, now - 0.1) + len(b) / r
                        if due > now:
                            self.stop.wait(due - now)
                    else:
                        due = now
                if self.stop.is_set():
                    return
                if n != size:
                    raise OSError("short copy")
                fo.flush()
                os.fsync(fo.fileno())
                if adv:
                    adv(fo.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                    adv(fi.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            if mtime:
                os.utime(tmp, (time.time(), mtime))
            os.replace(tmp, dest)
            ok = True
        finally:
            if not ok:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def _nas_file(self, it, src, dest, size, mtime, before):
        tmp = dest + ".copy"
        F = self.fetch = _CopyFetch(it["host"], it["share"], src, size, mtime, tmp, rate=self.rate("nas"))
        while not F.done:
            w = self.held()
            self.waiting = w
            F.rate = 32768 if w else self.rate("nas")       # a crawl while recording (a stall would end it)
            self.bytes = before + int(F.prog * size)
            if self.stop.is_set():
                self.cancel()
            time.sleep(0.2)
        self.fetch = None
        if F.err or self.stop.is_set():
            for p in (tmp, tmp + ".part"):
                try:
                    os.remove(p)
                except OSError:
                    pass
            if F.err and not self.stop.is_set():
                raise OSError(F.err)
            return
        os.replace(tmp, dest)


class Jobs:
    """runs djanalyze.py one track at a time in its own (niced) process"""

    def __init__(self):
        self.q, self.cur, self.prog = [], None, 0.0
        self.err = {}                    # path -> the analyser's error line (a NAS stream that failed)
        self.cv = threading.Condition()
        self.run = True
        self.rate = None                 # set by the app: NAS bytes/s now (a stream is paced while a deck plays)
        self.bulk, self.bulk_on, self.bulk_msg, self.bulk_bad = [], False, "", 0      # 0.3.86 "Analyse all"
        self.bulk_cur, self.bulk_proc, self.bulk_gen = False, None, 0
        self.bulk_total = 0              # 0.3.89: tracks to do when the run started (the progress bar)
        self.hold = lambda: False        # set by the app: a deck is playing
        self.held_t = -1e9
        threading.Thread(target=self.loop, daemon=True).start()

    def held(self):
        if self.hold():
            self.held_t = time.monotonic()
        return time.monotonic() - self.held_t < BULK_IDLE

    def bulk_start(self, root):
        with self.cv:
            if self.bulk_on:
                return
            self.bulk, self.bulk_on, self.bulk_msg, self.bulk_bad = [], True, "scanning", 0
            self.bulk_gen += 1
            gen = self.bulk_gen
            self.bulk_total = 0

        def scan():
            found = local_tracks(root)
            todo = [p for p in found if needs_bulk(p)]
            with self.cv:
                if gen != self.bulk_gen:
                    return
                self.bulk, self.bulk_msg, self.bulk_total = todo, "", len(todo)
                if not todo:
                    self.bulk_on, self.bulk_msg = False, "all done" if found else "no tracks"
                self.cv.notify()
        threading.Thread(target=scan, daemon=True).start()

    def bulk_stop(self, msg="stopped"):
        with self.cv:
            if not self.bulk_on:
                return
            self.bulk, self.bulk_on, self.bulk_msg = [], False, msg
            self.bulk_gen += 1
            self._bulk_kill()

    def bulk_progress(self):
        """(tracks done, total, the whole run 0..1, the current track 0..1 or None while waiting)"""
        total = self.bulk_total
        cur = min(1.0, max(0.0, self.prog)) if self.bulk_cur else None
        done = min(total, max(0, total - self.bulk_left()))
        return done, total, min(1.0, (done + (cur or 0.0)) / total) if total else 0.0, cur

    def _bulk_kill(self):
        if self.bulk_proc is not None:
            try:
                self.bulk_proc.terminate()
            except OSError:
                pass

    def bulk_why(self):
        """why no track of the run is being analysed now"""
        if self.q or self.cur:
            return "deck loading"
        return "deck playing" if self.held() else "starting"

    def bulk_left(self):
        return len(self.bulk) + bool(self.bulk_cur and self.bulk_on)

    def _next(self):
        """(job, bulk generation or None); the decks' jobs always first"""
        if self.q:
            return self.q.pop(0), None
        if self.bulk and not self.held():
            return (self.bulk.pop(0), [], [], [], []), self.bulk_gen
        return None, None

    def _bulk_run(self, path, gen):
        """one track of the bulk run; it stops at once for a deck's job, a playing deck or "stop" """
        import shutil
        try:
            if not needs_bulk(path):
                return
            pcm, npz = A.paths(path, CACHE)
            os.makedirs(CACHE, exist_ok=True)
            if shutil.disk_usage(CACHE).free < BULK_MIN_FREE:
                self.bulk_stop("card full")
                return
            had = os.path.exists(pcm)
            io = analysis_prefix()
            with self.cv:
                if gen != self.bulk_gen or self.q:
                    if gen == self.bulk_gen:
                        self.bulk.insert(0, path)
                    return
                p = self.bulk_proc = subprocess.Popen(
                    io + [sys.executable, "-B", os.path.join(HERE, "djanalyze.py"), path, CACHE, "--whole"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            ok = stopped = False
            for line in p.stdout:
                if line.startswith("OK "):
                    ok = True
                elif gen != self.bulk_gen or self.q or self.held() or not self.run:
                    stopped = True
                    p.terminate()
                    break
                elif line.startswith("P "):
                    self.prog = float(line[2:])
            p.wait()
            with self.cv:
                self.bulk_proc = None
                if not ok:
                    for f in (f"{pcm}.{p.pid}.tmp", f"{npz}.{p.pid}.npz"):
                        if os.path.exists(f):
                            os.remove(f)
                    if stopped or self.q or gen != self.bulk_gen:       # stopped, not a bad file
                        if gen == self.bulk_gen:
                            self.bulk.insert(0, path)                   # again later
                    else:
                        self.bulk_bad += 1
                    return
                wanted = any(j[0] == path for j in self.q) or os.path.basename(pcm)[:-4] in _busy_keys
            if not had and not wanted and not cache_room():
                os.remove(pcm)                  # the BPM and waveform stay; the audio is decoded again on load
        except (OSError, ValueError):
            self.bulk_bad += 1

    def add(self, path, cb=None, early=None, grow=None, front=False, extra=()):
        with self.cv:
            if self.bulk_cur:
                self._bulk_kill()                       # a deck (or "a") is waiting: it goes first
            if self.cur and self.cur[0] == path and not self.bulk_cur:
                if cb:
                    self.cur[1].append(cb)
                if early:
                    self.cur[2].append(early)
                if grow:
                    self.cur[3].append(grow)
                return
            for j in self.q:
                if j[0] == path:
                    if cb:
                        j[1].append(cb)
                    if early:
                        j[2].append(early)
                    if grow:
                        j[3].append(grow)
                    if front:
                        self.q.remove(j)
                        self.q.insert(0, j)
                    return
            j = (path, [cb] if cb else [], [early] if early else [], [grow] if grow else [], list(extra))
            self.q.insert(0, j) if front else self.q.append(j)
            self.cv.notify()

    def pending(self, path):
        return (self.cur and not self.bulk_cur and self.cur[0] == path) or any(j[0] == path for j in self.q)

    def loop(self):
        while self.run:
            with self.cv:
                job, gen = None, None
                while self.run:
                    job, gen = self._next()
                    if job is not None:
                        break
                    self.cv.wait(0.5)
                if not self.run:
                    return
                self.cur, self.bulk_cur = job, gen is not None
                self.prog = 0.0
            path, cbs, earlys, grows, extra = self.cur
            if gen is not None:
                self._bulk_run(path, gen)
                with self.cv:
                    self.cur, self.bulk_cur, self.bulk_proc = None, False, None
                    if gen == self.bulk_gen and self.bulk_on and not self.bulk:
                        bad = self.bulk_bad
                        self.bulk_on, self.bulk_msg = False, f"done, {bad} failed" if bad else "all done"
                continue
            npz = p = None
            try:
                # idle disk priority: its writes must not hold up the decks' reads from the SD card
                io = analysis_prefix(self.hold())
                try:
                    env = dict(os.environ, CZDJ_NET_RATE=str(self.rate())) if extra and self.rate else None
                except (AttributeError, KeyError):
                    env = None
                p = subprocess.Popen(io + [sys.executable, "-B", os.path.join(HERE, "djanalyze.py"), path, CACHE]
                                     + extra,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env)
                for line in p.stdout:
                    if line.startswith("P "):
                        self.prog = float(line[2:])
                    elif line.startswith("R "):
                        for fn in earlys:                 # first minute: playable now, analysis continues
                            try:
                                fn(path, line[2:].split()[0])
                            except Exception as e:
                                sys.stderr.write(f"early load: {e!r}\n")
                    elif line.startswith("U "):
                        n = int(line[2:].strip())
                        for fn in grows:
                            try:
                                fn(path, n)
                            except Exception as e:
                                sys.stderr.write(f"grow: {e!r}\n")
                    elif line.startswith("OK "):
                        npz = line[3:].strip()
                    elif line.startswith("E "):
                        self.err[path] = line[2:].strip()
                p.wait()
            except (OSError, ValueError):            # a cut-off progress line, or no child at all
                npz = None
                if p is not None:
                    try:
                        p.kill()
                        p.wait()
                    except (OSError, subprocess.SubprocessError):
                        pass
            prune_cache()
            with self.cv:
                self.cur = None
            for cb in cbs:
                try:
                    cb(path, npz)
                except Exception as e:
                    sys.stderr.write(f"load: {e!r}\n")


_busy_keys = set()


def stale_temps():
    """at start: temporary analysis files whose analyser is gone"""
    try:
        for f in os.listdir(CACHE):
            m = re.search(r"\.(?:pcm\.(\d+)\.tmp|npz\.(\d+)(?:\.early)?\.npz)$", f)
            if m and not os.path.exists("/proc/" + (m.group(1) or m.group(2))):
                try:
                    os.remove(os.path.join(CACHE, f))
                except OSError:
                    pass
    except OSError:
        pass


def prune_cache():
    try:
        fs = [os.path.join(CACHE, f) for f in os.listdir(CACHE) if f.endswith(".pcm")]
        fs = sorted(((os.path.getmtime(f), os.path.getsize(f), f) for f in fs), reverse=True)
    except OSError:
        return
    tot = 0
    for _, sz, f in fs:
        tot += sz
        if tot > PCM_CAP and os.path.basename(f)[:-4] not in _busy_keys:
            try:
                os.remove(f)
            except OSError:
                pass


_meta = {}

_rb_index = None                 # rbmeta.RbIndex, built in a background thread
_rb_root = None                  # its Contents/ mount point
_flat = None                     # reserved for the flat view's source list
_tags = localmeta.TagCache(96) if localmeta else None
MODES = ("FOLDER", "ARTIST", "BPM", "DATE", "TITLE")


def _under(path, root):
    try:
        p, r = os.path.abspath(path), os.path.abspath(root)
        return p == r or p.startswith(r + os.sep)
    except Exception:
        return False


def current(npz):
    """the cached analysis is from this version of djanalyze"""
    try:
        return int(A.load(npz).get("ver", 1)) >= A.VERSION
    except (OSError, ValueError, EOFError, zipfile.BadZipFile):   # a cache cut short: analyse again
        return False


def _looks_like_filename(title, path):
    """True when a cache/tag title is just the file name (with or without its extension)."""
    try:
        t = str(title or "").strip().lower()
        n = os.path.basename(str(path)).strip().lower()
        return bool(t) and t in (n, os.path.splitext(n)[0])
    except Exception:
        return False


_PENDING = ("", "", -1.0, 0.0)                    # 0.3.51: a row whose metadata waits for a later frame
_meta_dl = [0.0]                                   # 0.3.51: draw_lib's deadline for metadata reads this frame


def track_meta(path, lazy=False):
    """(title, artist, bpm, seconds) from cache > Rekordbox DB > file tags, or None.

    DISPLAY ONLY. Any cache with usable metadata is accepted, including ver 2/3:
    those NPZs still hold valid title/artist/bpm/dur.  Playback is unaffected -
    load_to() keeps the current()/ver>=4 check and re-analyses stale caches.
    """
    try:
        k = A.key_of(path)
    except OSError:
        k = ""
    if k and k in _meta:
        return _meta[k]
    if lazy and time.monotonic() > _meta_dl[0]:    # 0.3.51: one read per frame past the budget, not a page
        return _PENDING                            # at once (opening the library stalled the audio)
    m = None                                       # cache metadata, if any
    if k:
        npz = os.path.join(CACHE, k + ".npz")
        if os.path.exists(npz):
            try:
                # 0.3.51: only the scalars: A.load decoded every array, the waveform too, for each row
                with np.load(npz, allow_pickle=False) as d:
                    # a partially analysed track has only its first minute decoded: show its real duration
                    secs = (float(d["dur"]) if "dur" in d.files else 0.0) or float(d["frames"]) / SR
                    m = (str(d["title"]), str(d["artist"]), float(d["bpm"]), secs)
                if not any((m[0], m[1], m[2])):
                    m = None
            except (OSError, ValueError, KeyError, TypeError, EOFError, zipfile.BadZipFile):
                m = None
    # meta_patch.diff: repair a poor cache row from embedded tags only when its title is
    # the raw filename or its artist is blank. Cache BPM/duration always win; with no
    # cache, fall through to Rekordbox then tags below. Header reads only, no analysis.
    if m is not None and _tags is not None and (
            not m[0].strip() or _looks_like_filename(m[0], path) or not m[1].strip()):
        t = _tags.get(path)
        if t.any():
            title = t.title if t.title and not _looks_like_filename(t.title, path) else m[0]
            m = (title, t.artist or m[1], m[2], m[3])
    if m is not None:
        if k:
            _meta[k] = m
        return m

    # A Rekordbox track: the small in-memory DB, never a filesystem walk here.
    idx = _rb_index                                  # one read: the USB scan thread clears it
    if rbmeta and idx is not None and _rb_root and _under(path, _rb_root):
        rm = idx.get(path)
        if rm:
            r = (rm.title, rm.artist, idx.bpm_for(rm), rm.seconds)
            if any(r):
                return r

    # An unanalysed local file: header tags only (ID3 / Vorbis / MP4 atoms).
    if _tags is not None:
        t = _tags.get(path)
        if t.any():
            return (t.title, t.artist, t.bpm, 0.0)   # duration unknown until analysed
    return None


def needs_analysis(path):
    """True when no current cache exists: the explicit folder 'a' key, not DISPLAY.

    Relaxing track_meta() to show ver 2/3 caches must not stop 'a' upgrading them.
    """
    try:
        pcm, npz = A.paths(path, CACHE)
        return not (os.path.exists(pcm) and os.path.exists(npz) and current(npz))
    except OSError:
        return True


# ---------------------------------------------------------------------------------------------- I/O
# 0.3.71: redraw, compare and convert only what changed (NATIVE 1080); CZDJ_DIRTY=0: every frame in full.
DIRTY = os.environ.get("CZDJ_DIRTY", "1") == "1"
_HDL = []


def hd_lib():
    """czhdmi with the 0.3.71 box functions (version 7), or None"""
    if not _HDL:
        L = None
        try:
            L = C.CDLL(os.path.join(HERE, "bin", "czhdmi.dll" if sys.platform == "win32" else "libczhdmi.so"))
            if L.hd_version() < 7:
                L = None
            else:
                vp, i = C.c_void_p, C.c_int
                L.hd_copy_rects.argtypes = [vp, vp, i, i, vp]
                L.hd_565.argtypes = [vp, i, vp, i, i, vp]
                L.hd_frame_r.argtypes = [vp, vp, i, i, i, i, vp, i, i, vp, i, vp, i, vp, vp, vp, i, i, i, i, i]
        except (OSError, AttributeError) as exc:
            print("czhdmi load failed:", exc, file=sys.stderr, flush=True)
            L = None
        _HDL.append(L)
    return _HDL[0]


def rect_array(rects):
    return array.array("i", [v for r in rects for v in r] or [0, 0, 0, 0])


def rect_cut(rects, holes):
    """rects with the holes removed: FbScreen leaves the lanes its C scroller writes alone"""
    out = []
    for x0, y0, x1, y1 in rects:
        parts = [(x0, y0, x1, y1)]
        for hx0, hy0, hx1, hy1 in holes:
            nxt = []
            for a, b, c, d in parts:
                if hx1 <= a or c <= hx0 or hy1 <= b or d <= hy0:
                    nxt.append((a, b, c, d))
                    continue
                if b < hy0:
                    nxt.append((a, b, c, hy0))
                if hy1 < d:
                    nxt.append((a, hy1, c, d))
                if a < hx0:
                    nxt.append((a, max(b, hy0), hx0, min(d, hy1)))
                if hx1 < c:
                    nxt.append((hx1, max(b, hy0), c, min(d, hy1)))
            parts = nxt
        out.extend(p for p in parts if p[2] > p[0] and p[3] > p[1])
    return out


def changed_rects(a, b):
    """0.3.133: one box for each run of rows in which frame b differs from frame a"""
    diff = (a != b).any(axis=2)
    rows = np.flatnonzero(diff.any(axis=1))
    out = []
    if len(rows):
        for run in np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1):
            y0, y1 = int(run[0]), int(run[-1]) + 1
            cols = np.flatnonzero(diff[y0:y1].any(axis=0))
            out.append((int(cols[0]), y0, int(cols[-1]) + 1, y1))
    return out


class FbScreen:
    def __init__(self):
        from cz import Screen
        self.s = Screen()
        self.L = hd_lib() if DIRTY else None
        self.view, self.full_t = None, 0.0
        self.owned = ()                # 0.3.106: low-res boxes the C panel scroller writes

    last = None
    motion = None                      # 0.3.110: without HDMI, the C thread for the jogs and titles
    still = False                      # 0.3.133: a still page (library, settings, help) is showing
    shadow = None                      # its last frame

    def start_motion(self):
        if self.L is None:
            return
        try:
            m = Scroller(None, None, None, 0, 0, 0, 0, 0, self, run=True)
        except (OSError, AttributeError) as exc:
            print(f"no panel motion: {exc!r}", file=sys.stderr, flush=True)
            return
        if m.jthread is None:
            m.stop()
        else:
            self.motion = m

    def save(self, name):
        d = os.environ.get("CZDJ_SHOTDIR")
        if d and self.last is not None:
            os.makedirs(d, exist_ok=True)
            Image.fromarray(self.last).save(os.path.join(d, name + ".png"))

    def show(self, fr, rects=None):
        """rects (0.3.71): only these boxes changed; the whole frame still goes out once a second"""
        self.last = fr
        if self.L is not None and fr.flags.c_contiguous:
            s, now = self.s, time.monotonic()
            if self.view is None:
                self.view = np.frombuffer(s.mm, dtype=np.uint16)
                rects = None
            if not self.still:
                if PDIFF and rects is None:            # panel-only: send only changed rows
                    rects = None if self.shadow is None else changed_rects(self.shadow, fr)
                    self.shadow = fr.copy()
                else:
                    self.shadow = None
            else:
                rects = None if self.shadow is None else changed_rects(self.shadow, fr)
                self.shadow = fr.copy()
            if rects is None or now - self.full_t > 1.0:
                rects, self.full_t = [(0, 0, W, H)], now
            if self.owned:
                rects = rect_cut(rects, self.owned)
            if rects:
                ra = rect_array(rects)
                self.L.hd_565(fr.ctypes.data, W, self.view.ctypes.data, s.stride // 2, len(rects),
                              ra.buffer_info()[0])
            if FSYNC:                                  # also flushes the scroller's lane writes
                try:
                    os.fsync(s.f.fileno())
                except OSError:
                    pass
            return
        a = fr.astype(np.uint16)
        px = ((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)
        b = px.astype("<u2")
        s = self.s
        if s.stride == W * 2:
            s.mm[:] = b.tobytes()
        else:
            for y in range(H):
                s.mm[y * s.stride:y * s.stride + W * 2] = b[y].tobytes()
        if FSYNC:
            try:
                os.fsync(s.f.fileno())
            except OSError:
                pass

    def close(self):
        if self.motion is not None:
            if not self.motion.stop():
                return                  # it still writes the mapping: left for the exit
            self.motion = None
        self.view = None                # the numpy view exports the mmap
        self.s.close()


def rgb565_to_rgb(px):
    r, g, b = (px >> 11) & 31, (px >> 5) & 63, px & 31
    return np.dstack(((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2))).astype(np.uint8)


STATS_CELLS = bool(os.environ.get("CZDJ_HDCELLS"))
HD_INLINE = bool(os.environ.get("CZDJ_HDINLINE"))      # tests: no worker thread


class NativeOut:
    """0.3.57 native HDMI: the frame without its overlays (FastDraw), nearest-scaled by SCALE, plus the
    full-resolution overlays, written by czhdmi.c into an RGB565 buffer only where something changed (8x8
    low-res cells). The C part runs on a worker thread (ctypes drops the GIL), beside the next frame's draw;
    sync() waits for it."""
    CELL = 8

    def __init__(self):
        name = "czhdmi.dll" if sys.platform == "win32" else "libczhdmi.so"
        L = C.CDLL(os.path.join(HERE, "bin", name))
        vp, i = C.c_void_p, C.c_int
        L.hd_frame.argtypes = [vp, vp, vp, i, i, i, i, vp, i, i, vp, vp, i, vp, i, vp, vp, vp, i, i, i, i, i]
        self.L = L
        self.shadow = None                      # 0.3.87: the frame is composed here, then copied
        self.present = getattr(L, "hd_present", None)
        if self.present is not None:
            self.present.argtypes = [vp, vp, i, i, i, i, i, vp, i, i, i, i]
        self.gw, self.gh = -(-W // self.CELL), -(-H // self.CELL)
        self.base = np.zeros((H, W, 3), np.uint8)
        self.prev = np.zeros((H, W, 3), np.uint8)
        self.dirty = np.zeros((self.gh, self.gw), np.uint8)
        self.ptrs = (self.base.ctypes.data, self.prev.ctypes.data, self.dirty.ctypes.data)
        self.first, self.prev_ov = True, {}
        self.cells = 0                      # dirty cells in the last frame (CZDJ_STATS)
        self.redraw = []                    # 0.3.94: low-res boxes to compose again whatever the diff says
        self.job, self.alive = None, True
        self.go = threading.Condition()
        threading.Thread(target=self._work, name="hdmi", daemon=True).start()

    def _work(self):
        while True:
            with self.go:
                while self.job is None and self.alive:
                    self.go.wait()
                if not self.alive:
                    return
                job = self.job
            try:
                self.cells = job[1](*job[0])
            except Exception:
                self.cells = 0
            with self.go:
                self.job = None
                self.go.notify_all()

    def sync(self):
        """wait until the last frame is in the buffer"""
        with self.go:
            while self.job is not None:
                self.go.wait()

    def stop(self):
        self.sync()
        with self.go:
            self.alive = False
            self.go.notify_all()

    def reset(self):
        """redraw everything next frame"""
        self.sync()
        self.first = True

    def render(self, fr, fb, stride, ox, oy, cw, chh):
        """fb: address of the target buffer; stride in pixels; (ox, oy) the frame's top-left in it"""
        d, FastDraw.cur = FastDraw.cur, None
        dd, FastDraw.dirty = FastDraw.dirty, None
        jobs, JogHi.pending = JogHi.pending, []
        if not self.alive:                          # after stop(): no worker to take a job
            return
        if dd is not None and dd.fr is fr:          # 0.3.71: only the redrawn boxes
            return self._render_dirty(dd, fb, stride, ox, oy, cw, chh, jobs)
        if d is not None and d.fr is fr and d.basearr is not None:
            ov, src = d.ov, d.basearr
        else:                                       # not a FastDraw frame: no overlays
            ov, src = [], np.ascontiguousarray(fr)
        marks, nu, oi, op, mk = self._overlays(ov)
        self.sync()
        first, self.first = self.first, False
        bp, pp, dp = self.ptrs
        args = (src.ctypes.data, bp, pp, W, H, self.CELL, SCALE, dp, first, 0, None, None, len(marks), mk.buffer_info()[0],
                nu, oi, op.buffer_info()[0], fb, stride, ox, oy, cw, chh)
        if HD_INLINE:
            self.cells = self._compose(jobs, self.L.hd_frame, args)
            return True
        self._post(self._compose, (jobs, self.L.hd_frame, args), (src, ov, oi, op, mk))
        return True

    def _overlays(self, ov):
        """what C needs: the boxes of overlays that came or went, and every overlay's row and pixels"""
        now = {o[1]: o[0] for o in ov}
        old = self.prev_ov
        marks = []
        if now.keys() != old.keys():
            marks = [b for k, b in now.items() if k not in old] + [b for k, b in old.items() if k not in now]
        self.prev_ov = now
        if self.redraw:
            marks, self.redraw = marks + self.redraw, []
        nu = len(ov)
        oi = b"".join([o[8] for o in ov]) or bytes(32)               # read-only for C
        op = array.array("Q", [o[9] for o in ov] or [0])
        mk = array.array("i", [v for b in marks for v in b] or [0])
        return marks, nu, oi, op, mk

    def _post(self, fn, args, keep):
        with self.go:
            self.job = (args, fn, keep)                 # keeps every buffer alive until done
            self.go.notify_all()

    def _compose(self, jobs, fn, args):
        for f, a, _ in jobs:
            f(*a)
        if self.present is None:
            return fn(*args)
        fb, stride, ox, oy, cw, chh = args[-6:]
        if self.shadow is None or self.shadow.shape != (chh, cw):
            self.shadow = np.zeros((chh, cw), np.uint16)
        sh = self.shadow.ctypes.data
        n = fn(*args[:-6], sh, cw, 0, 0, cw, chh)
        if n:                                   # every dirty cell is whole in the shadow
            self.present(sh, fb, stride, ox, oy, cw, chh, self.ptrs[2], W, H, self.CELL, SCALE)
        return n

    def _render_dirty(self, dd, fb, stride, ox, oy, cw, chh, jobs):
        rects = dd.rects
        if not rects and not self.first and not jobs and not self.redraw:
            return True                             # nothing was redrawn: the overlays are the same too
        L = hd_lib()
        marks, nu, oi, op, mk = self._overlays(dd.ov)
        self.sync()
        first, self.first = self.first, False
        if first:
            rects = [(0, 0, W, H)]
        ra = rect_array(rects)
        bp, pp, dp = self.ptrs
        # the worker is idle and owns self.base: the canvas is copied now, so the next draw may change it
        L.hd_copy_rects(dd.base.ctypes.data, bp, W, len(rects), ra.buffer_info()[0])
        args = (bp, pp, W, H, self.CELL, SCALE, dp, first, len(rects), ra.buffer_info()[0], len(marks),
                mk.buffer_info()[0], nu, oi, op.buffer_info()[0], fb, stride, ox, oy, cw, chh)
        if HD_INLINE:
            self.cells = self._compose(jobs, L.hd_frame_r, args)
            return True
        self._post(self._compose, (jobs, L.hd_frame_r, args), (ra, dd.ov, oi, op, mk))
        return True


TEXT_PXS = 120                # 0.3.95: title scroll, HDMI pixels a second: 2 a frame at 60 Hz
PANEL_PXS = TEXT_PXS / 6      # 0.3.110: the same speed on the panel, in its own pixels: 20 a second


def title_strip_lo(text, col):
    """0.3.110: title_strip for the panel: the loop in dm_strip's low-res dots, RGB565, 9 rows"""
    t = text + MARQ_GAP
    a = np.empty((9, 6 * len(t), 3), np.uint8)
    a[:] = DM_BG
    for i, c in enumerate(t):
        a[1:8, i * 6:i * 6 + 5] = _dm_cell(dm_fold(c), col)
    a = a.astype(np.uint16)
    return np.ascontiguousarray(((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3))


def title_strip(text, col):
    """0.3.95: a whole marquee loop (text and gap) of the dot-matrix font as RGB565 HDMI pixels"""
    a = np.concatenate([_dm_tile(dm_fold(c), col) for c in text + MARQ_GAP], axis=1).astype(np.uint16)
    return np.ascontiguousarray(((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3))


class Scroller:
    """0.3.94: czhdmi's waveform thread. lane() hands it a deck's lane, or takes it back"""

    def __init__(self, out, fd, fb, stride, ox, oy, cw, chh, panel=None, run=False):
        L = self.L = C.CDLL(os.path.join(HERE, "bin", "czhdmi.dll" if sys.platform == "win32" else "libczhdmi.so"))
        vp, i = C.c_void_p, C.c_int
        L.hd_scroll_set.argtypes = [i, i, vp, vp, vp, vp, vp, vp]
        L.hd_scroll_run.argtypes = [i, C.c_double, i, vp, i, i, i, i, i, vp]
        L.hd_scroll_draw.argtypes = [C.c_double, i, vp, i, i, i, i, i]
        L.hd_text_set.argtypes = [i, vp, vp, vp]
        L.hd_text_draw.argtypes = [C.c_double, vp, i, i, i, i, i]
        L.hd_scroll_set.restype = L.hd_scroll_run.restype = L.hd_text_set.restype = None
        self.tkeep = [None] * 4
        self.out, self.keep = out, [None, None]
        self.stats = (C.c_uint32 * 2)()
        self.panel, self.pboxes, self.pview = panel, [None, None], None
        self.pscroll = False                     # the panel lanes really have a C thread
        run2 = getattr(L, "hd_scroll_run2", None)
        if panel is None or run2 is None or os.environ.get("CZDJ_PSCROLL", "1") == "0":
            run2 = None
        else:
            run2.argtypes = [i, C.c_double, i, vp, i, i, i, i, i, vp, i, i, i, vp]
        # 0.3.108: the jog wheels have their own C thread (CZDJ_JOG60=0: drawn by Python as before)
        # 0.3.110: the same thread also draws the built-in panel's jogs and pixel-scrolled titles
        self.jkeep, self.jstats, self.jthread = [None, None], (C.c_uint32 * 4)(), None
        jrun = getattr(L, "hd_jog_run2", None)
        want = jrun is not None and os.environ.get("CZDJ_JOG60", "1") != "0"
        self.jogs = want and out is not None
        has_panel = jrun is not None and panel is not None and panel.L is not None
        self.pjogs = want and has_panel and os.environ.get("CZDJ_PJOG", "1") != "0"
        self.ptitles = has_panel and os.environ.get("CZDJ_PTITLE", "1") != "0"
        self.pjkeep, self.ptkeep, self.pj_pix = [None, None], [None] * 4, None
        if self.pjogs or self.ptitles:
            self.pj_pix = np.frombuffer(panel.s.mm, dtype=np.uint16)
        if jrun is not None:
            L.hd_jog_set.argtypes = [i, vp, vp, vp, C.c_char_p]
            L.hd_pjog_set.argtypes = [i, vp, vp, vp]
            L.hd_ptext_set.argtypes = [i, vp, vp, vp]
            jrun.argtypes = [i, C.c_double, vp, i, i, i, i, i, vp, i, i, i, vp]
            L.hd_jog_draw.argtypes = [C.c_double, vp, i, i, i, i, i]
            L.hd_panel_draw.argtypes = [C.c_double, vp, i, i, i]
            L.hd_jog_set.restype = L.hd_pjog_set.restype = L.hd_ptext_set.restype = jrun.restype = None
        if self.jogs or self.pjogs or self.ptitles:
            L.hd_jog_start()
            if fd is not None or run:            # else: tests call hd_jog_draw / hd_panel_draw themselves
                jfps = float(os.environ.get("CZDJ_JOG_FPS") or 60)
                p = self.pj_pix
                self.jthread = threading.Thread(
                    target=jrun, name="jog", daemon=True,
                    args=(-1 if fd is None else fd, jfps, fb, stride, ox, oy, cw, chh,
                          None if p is None else p.ctypes.data, 0 if p is None else panel.s.stride // 2, W, H,
                          self.jstats))
                self.jthread.start()
        # 0.8.3: the CDJ clock LCDs have their own 60 fps lane (CZDJ_CLOCK60=0: drawn by Python as before).
        # An older libczhdmi (hd_version < 12) has no clock symbols: the lane stays off, nothing changes.
        self.ckeep = [None, None]
        self.clocks = bool(out is not None and getattr(L, "hd_clock_set", None) is not None and
                           L.hd_version() >= 12 and os.environ.get("CZDJ_CLOCK60", "1") != "0")
        if self.clocks:
            L.hd_clock_set.argtypes = [i, i, vp, vp, vp, vp]
            L.hd_clock_set.restype = None
            L.hd_clock_draw.argtypes = [C.c_double, i, vp, i, i, i, i, i]
            L.hd_clock_draw.restype = i
        L.hd_scroll_start()
        self.thread = None
        if fd is not None:                       # None: tests call hd_scroll_draw themselves
            fps = float(os.environ.get("CZDJ_SCROLL_FPS") or 60)
            if run2 is not None:
                self.pview = np.frombuffer(panel.s.mm, dtype=np.uint16)
                self.thread = threading.Thread(target=run2, name="wave", daemon=True,
                                               args=(fd, fps, SCALE, fb, stride, ox, oy, cw, chh,
                                                     self.pview.ctypes.data, panel.s.stride // 2, W, H, self.stats))
                self.pscroll = True
            else:
                self.thread = threading.Thread(target=L.hd_scroll_run, name="wave", daemon=True,
                                               args=(fd, fps, SCALE, fb, stride, ox, oy, cw, chh, self.stats))
            self.thread.start()

    def lane(self, k, v=None, d=None, refs=None):
        if v is None:
            if self.keep[k] is not None:
                self.L.hd_scroll_set(k, SCALE, None, None, None, None, None, None)
                self.out.redraw.append(self.keep[k][0])          # the compositor takes the box back
                self.keep[k] = None
            if self.pscroll:
                self.pboxes[k] = None
                self.own_panel()
                self.panel.full_t = 0.0                          # one full panel frame without the lane
            return
        ints, dbl = (C.c_int32 * 8)(*v), (C.c_double * 8)(*d)
        arr, bg, cols, cue = refs
        self.L.hd_scroll_set(k, SCALE, ints, dbl, arr.ctypes.data, bg.ctypes.data, cols.ctypes.data, cue.ctypes.data)
        box = ((v[0], v[3], v[1], v[3] + v[4]), refs)            # alive while C may read them
        self.keep[k] = box
        if self.pscroll:
            self.pboxes[k] = box[0]
            self.own_panel()

    def text(self, k, strip=None, x=0, y=0, w=0, t0=0.0):
        """0.3.95: a title / artist line (x, y, w in HDMI pixels), or hand it back"""
        old = self.tkeep[k]
        if strip is None:
            if old is not None:
                self.L.hd_text_set(k, None, None, None)
                self.out.redraw.append(old[0])
                self.tkeep[k] = None
            return
        h, n = strip.shape
        ints, dbl = (C.c_int32 * 5)(x, y, w, h, n), (C.c_double * 3)(t0, MARQ_HOLD, TEXT_PXS)
        self.L.hd_text_set(k, ints, dbl, strip.ctypes.data)
        box = (x // SCALE, y // SCALE, -(-(x + w) // SCALE), -(-(y + h) // SCALE))
        self.tkeep[k] = (box, strip)             # alive while C may read it

    def clock(self, k, v=None, d=None, bg=None, tiles=None, refs=None):
        """0.8.3: hand a deck's CDJ clock LCD to the clock thread, or take it back (v None).
        v: (x0, y0, fresh) low-res px; d: (pos, speed, t0, la, lb, dur, tempo, eff_bpm) in seconds / %;
        bg: (18*SCALE, 100*SCALE) and tiles: (4 colours, 16 chars, 9*SCALE, 6*SCALE) uint16 RGB565,
        kept alive by refs while C may read them."""
        old = self.ckeep[k]
        if v is None:
            if old is not None:
                self.L.hd_clock_set(k, SCALE, None, None, None, None)
                self.out.redraw.append(old[0])           # the compositor takes the box back
                self.ckeep[k] = None
            return
        if old is None:
            self.out.sync()                      # a frame still being copied must not land on top
        ints, dbl = (C.c_int32 * 3)(*v), (C.c_double * 8)(*d)
        self.L.hd_clock_set(k, SCALE, ints, dbl, _ptr(bg), _ptr(tiles))
        self.ckeep[k] = ((v[0], v[1], v[0] + 100, v[1] + 18), refs)    # alive while C may read them

    def jog(self, k, v=None, d=None, ptrs=None, cols=None, box=None, refs=None):
        """0.3.108: hand a deck's jog wheel to the jog thread (JogHi.cargs), or take it back"""
        old = self.jkeep[k]
        if v is None:
            if old is not None:
                self.L.hd_jog_set(k, None, None, None, None)
                self.out.redraw.append(old[0])           # the compositor takes the box back
                self.jkeep[k] = None
            return
        if old is None:
            self.out.sync()                      # a frame still being copied must not land on top
        elif old[0] != box:                      # 0.3.110: Twin <-> Classic: the old place goes back
            self.out.sync()
            self.out.redraw.append(old[0])
        ints, dbl, pa = (C.c_int32 * 9)(*v), (C.c_double * 12)(*d), (C.c_uint64 * 25)(*ptrs)
        self.L.hd_jog_set(k, ints, dbl, pa, cols)
        self.jkeep[k] = (box, refs)              # alive while C may read them

    def own_panel(self):
        """0.3.110: the panel boxes the C threads write (lanes, jogs, titles): Python leaves them alone"""
        self.panel.owned = tuple([b for b in self.pboxes if b] + [k[0] for k in self.pjkeep + self.ptkeep if k])

    def _panel_slot(self, keep, k, new):
        """a panel box was taken (new), moved or given back (None)"""
        old, keep[k] = keep[k], new
        if old is None or new is None or old[0] != new[0]:
            self.own_panel()
            if old is not None:
                self.panel.full_t = 0.0                          # one full panel frame without it

    def pjog(self, k, v=None, d=None, ptrs=None, box=None, refs=None):
        """0.3.110: a deck's built-in panel jog (App.pjog_args), or take it back"""
        if v is None:
            if self.pjkeep[k] is not None:
                self.L.hd_pjog_set(k, None, None, None)
                self._panel_slot(self.pjkeep, k, None)
            return
        ints, dbl, pa = (C.c_int32 * 8)(*v), (C.c_double * 11)(*d), (C.c_uint64 * 192)(*ptrs)
        self.L.hd_pjog_set(k, ints, dbl, pa)
        self._panel_slot(self.pjkeep, k, (box, refs))            # alive while C may read them

    def ptext(self, k, strip=None, x=0, y=0, w=0, t0=0.0):
        """0.3.110: a long title / artist line on the panel (low-res pixels), or hand it back"""
        if strip is None:
            if self.ptkeep[k] is not None:
                self.L.hd_ptext_set(k, None, None, None)
                self._panel_slot(self.ptkeep, k, None)
            return
        h, n = strip.shape
        ints, dbl = (C.c_int32 * 5)(x, y, w, h, n), (C.c_double * 3)(t0, MARQ_HOLD, PANEL_PXS)
        self.L.hd_ptext_set(k, ints, dbl, strip.ctypes.data)
        self._panel_slot(self.ptkeep, k, ((x, y, x + w, y + h), strip))

    def stop(self):
        """False: a thread did not end"""
        self.L.hd_scroll_stop()
        if self.jogs or self.pjogs or self.ptitles:
            self.L.hd_jog_stop()
        if self.thread is not None:
            self.thread.join(1.0)
        if self.jthread is not None:
            self.jthread.join(1.0)
        for k in (0, 1):
            self.jog(k)
        for k in (0, 1):
            self.clock(k)
        for k in (0, 1):
            self.lane(k)
        for k in (0, 1):
            self.pjog(k)
        for k in range(4):
            self.text(k)
            self.ptext(k)
        ok = self.thread is None or not self.thread.is_alive()
        if self.jthread is None or not self.jthread.is_alive():
            self.pj_pix = None                   # release the panel mmap before FbScreen.close()
        if ok:
            self.pscroll = False
            self.pview = None                    # release the panel mmap before FbScreen.close()
        return ok and (self.jthread is None or not self.jthread.is_alive())


class HdmiScreen:
    """Native full-resolution ZeroJ output on the large RGB565 framebuffer (HDMI), centred with
    black bars (NativeOut). The 320x170 panel keeps showing the normal low-res frame. 0.3.69:
    both framebuffers are found by geometry, because fb0/fb1 can swap after a monitor replug."""

    def __init__(self, path=None):
        if path is None:
            from cz import find_fb
            path = (os.environ.get("CZDJ_HDMI_FB") or
                    find_fb(min_w=W * SCALE, min_h=H * SCALE, bpp=16))
        if path is None:
            raise SystemExit("no HDMI framebuffer")
        import fcntl, mmap, struct
        self.f = open(path, "r+b", buffering=0)
        try:
            fcntl.ioctl(self.f, 0x4611, 0)          # 0.3.178: FBIOBLANK unblank (a monitor plugged in after boot)
        except OSError:
            pass
        v = struct.unpack("40I", fcntl.ioctl(self.f, 0x4600, bytes(160)))
        self.w, self.h, bits = v[0], v[1], v[6]
        fix = fcntl.ioctl(self.f, 0x4602, bytes(80))
        self.stride = struct.unpack_from("I", fix, 48)[0]
        if bits != 16:
            raise SystemExit(f"unexpected HDMI framebuffer {self.w}x{self.h} {bits} bpp")
        self.mm = mmap.mmap(self.f.fileno(), self.stride * self.h)
        self.mm[:] = bytes(self.stride * self.h)          # black bars
        self.fbarr = np.frombuffer(self.mm, dtype=np.uint16)
        self.cw, self.ch = min(W * SCALE, self.w), min(H * SCALE, self.h)
        self.ox, self.oy = (self.w - self.cw) // 2, (self.h - self.ch) // 2
        self.out = NativeOut()
        self.last = None
        self._panel_warned = False
        # Keep the built-in 320x170 panel live. Absent on PC tests.
        self.panel = None
        try:
            self.panel = FbScreen()
        except Exception as exc:
            # The launcher SIGSTOPs APPLaunch: nobody else refreshes the panel while we run.
            print(f"HdmiScreen: cannot open panel framebuffer: {exc!r}", file=sys.stderr, flush=True)
        self.scroll = None
        if os.environ.get("CZDJ_SCROLL", "1") != "0" and self.out.present is not None:
            try:
                self.scroll = Scroller(self.out, self.f.fileno(), self.fbarr.ctypes.data, self.stride // 2,
                                       self.ox, self.oy, self.cw, self.ch, self.panel)
            except (OSError, AttributeError) as exc:
                print(f"no waveform scroller: {exc!r}", file=sys.stderr, flush=True)

    def save(self, name):
        d = os.environ.get("CZDJ_SHOTDIR")
        if d and self.fbarr is not None:
            self.out.sync()
            os.makedirs(d, exist_ok=True)
            v = self.fbarr.reshape(self.h, self.stride // 2)[self.oy:self.oy + self.ch, self.ox:self.ox + self.cw]
            Image.fromarray(rgb565_to_rgb(v)).save(os.path.join(d, name + ".png"))

    def show(self, fr):
        self.last = fr
        dd = FastDraw.dirty
        rects = dd.rects if dd is not None and dd.fr is fr else None
        self.out.render(fr, self.fbarr.ctypes.data, self.stride // 2, self.ox, self.oy, self.cw, self.ch)
        if self.panel is not None:                 # the built-in panel: low-res original
            try:
                self.panel.show(fr, rects)
            except OSError as exc:
                # A transient panel write failure used to be swallowed for the whole
                # session, freezing the panel while HDMI kept updating. Reopen once.
                try:
                    self.panel.close()
                except OSError:
                    pass
                try:
                    self.panel = FbScreen()
                    self.panel.show(fr)
                except Exception as exc2:
                    self.panel = None
                    if not self._panel_warned:
                        self._panel_warned = True
                        print(f"HdmiScreen: panel write failed: {exc!r}; reopen failed: {exc2!r}",
                              file=sys.stderr, flush=True)

    def close(self):
        # On quit the HDMI output must not keep our last frame when the mirror
        # service is not running (NATIVE 1080 mode).
        if self.scroll is not None and not self.scroll.stop():
            return                          # it still writes the mapping: left for the exit
        self.out.stop()
        try:
            self.mm[:] = bytes(self.stride * self.h)
        except (OSError, ValueError):
            pass
        if self.panel is not None:
            try:
                self.panel.close()          # cz.Screen.close() restores the panel's saved image
            except OSError:
                pass
        self.fbarr = None                   # numpy view exports the mmap; drop it before close
        try:
            self.mm.close()
        except BufferError:                 # a stray view is still alive: the OS frees it at exit
            pass
        self.f.close()


class ShotScreen:
    """tests: keep the last frame; 'shot' lines in the script save it (HIRES: the NativeOut picture)"""

    def __init__(self, outdir):
        self.dir, self.last = outdir, None
        os.makedirs(outdir, exist_ok=True)
        if HIRES:
            self.out = NativeOut()
            self.fb = np.zeros((H * SCALE, W * SCALE), np.uint16)

    def show(self, fr):
        self.last = fr
        if HIRES:
            self.out.render(fr, self.fb.ctypes.data, W * SCALE, 0, 0, W * SCALE, H * SCALE)

    def save(self, name):
        if self.last is not None:
            if HIRES:
                self.out.sync()
                Image.fromarray(rgb565_to_rgb(self.fb)).save(os.path.join(self.dir, name + ".png"))
                Image.fromarray(self.last).resize((W * 2, H * 2), Image.NEAREST).save(
                    os.path.join(self.dir, name + "_panel.png"))
            else:
                Image.fromarray(self.last).resize((W * 2, H * 2), Image.NEAREST).save(os.path.join(self.dir, name + ".png"))

    def close(self):
        if HIRES:
            self.out.stop()


class EvKeys:
    """the keyboard with press (1), repeat (2) and release (0) events"""

    MAP = {"kpenter": "enter", "delete": "backspace",
           "kp0": "0", "kp1": "1", "kp2": "2", "kp3": "3", "kp4": "4",
           "kp5": "5", "kp6": "6", "kp7": "7", "kp8": "8", "kp9": "9"}

    def __init__(self):
        import cz, evdev
        self.cz, self.ev = cz, evdev
        self.ages = []                   # 0.8.34 (CZDJ_STATS): seconds from a key press to its handling
        self.vol = cz.VOL_CMDS           # key names only; commands are rebuilt per press from the sink
        self.k = cz.Keys(volume=True, sink=lambda: self.app.eng.vol_sink()
                         if getattr(self, "app", None) else None)
        self.kids = []                   # volume-key shells: reaped, or each press leaves a zombie
        self.extra = {}                  # path -> USB/Bluetooth keyboard read beside the built-in one
        self.rejected = set()            # non-keyboard paths: skipped until they disappear
        self.down = {}                   # path -> keys that device is holding
        self.held = {}                   # key -> paths still holding it
        self.scanned = False
        self.next_scan = 0.0

    def _path(self, dev):
        p = getattr(dev, "path", None)
        return p if p is not None else id(dev)

    def _usb_ok(self, dev, name):
        """A USB keyboard often has no keyboard word in its name ("Logitech USB Receiver"): judge by its keys."""
        if self.cz._keyboard_hint_score(dev, name) is None:     # named as something else
            return False
        try:
            codes = frozenset(dev.capabilities().get(1, ()))
        except (AttributeError, OSError, TypeError, ValueError):
            return False
        letters = sum(1 for c in range(16, 51) if c in codes and (c <= 25 or 30 <= c <= 38 or c >= 44))
        if letters < 20 or 28 not in codes or 57 not in codes:   # Enter and Space
            return False
        return letters == 26 or not codes & set(range(272, 280))  # mouse buttons need a full set

    def _note(self, dev, on):
        app = getattr(self, "app", None)
        if app is None or not hasattr(app, "toast"):
            return
        bus = getattr(getattr(dev, "info", None), "bustype", 0)
        kind = "USB" if bus == 0x03 else "BT"
        app.toast(f"{kind} keyboard {'on' if on else 'off'}", 1.2)

    def _scan(self):
        """Hotplug: pick up USB/Bluetooth keyboards that connect after start (every 2 s, cheap)."""
        now = time.monotonic()
        if now < self.next_scan:
            return
        self.next_scan = now + 2.0
        try:
            paths = [str(p) for p in self.ev.list_devices()]
        except (OSError, ValueError):
            return
        first = not self.scanned
        self.scanned = True
        present = set(paths)
        for p in list(self.rejected):
            if p not in present:
                self.rejected.discard(p)
        main = getattr(self.k.dev, "path", None)
        for p in paths:
            if p == main or p in self.extra or p in self.rejected:
                continue
            try:
                d = self.ev.InputDevice(p)
            except (OSError, ValueError):
                self.rejected.add(p)
                continue
            name = str(getattr(d, "name", ""))
            bus = getattr(getattr(d, "info", None), "bustype", 0)
            ok = bus in (0x03, 0x05) and "cz-kbd-merge" not in name.lower()
            if ok:
                try:
                    ok = self._usb_ok(d, name) if bus == 0x03 else self.cz._is_keyboard_caps(d, name)
                except (AttributeError, OSError, TypeError, ValueError):
                    ok = False
            if not ok:
                self.rejected.add(p)
                try:
                    d.close()
                except (AttributeError, OSError, ValueError):
                    pass
                continue
            try:
                d.grab()
            except OSError:
                pass
            self.extra[p] = d
            if not first:
                self._note(d, True)

    def _drop(self, dev, note=True):
        """Forget one device; return releases for keys no other keyboard still holds."""
        for p, d in list(self.extra.items()):
            if d is not dev:
                continue
            self.extra.pop(p, None)
            out = []
            for n in self.down.pop(p, ()):
                owners = self.held.get(n)
                if owners is None:
                    continue
                owners.discard(p)
                if not owners:
                    self.held.pop(n, None)
                    out.append((n, 0))
            if note:
                self._note(d, False)
            try:
                d.close()
            except (AttributeError, OSError, ValueError):
                pass
            return out
        return []

    def poll(self, timeout):
        self._scan()
        devs = [self.k.dev] + list(self.extra.values())
        by_fd = {}
        for d in devs:
            try:
                fd = d.fd
            except (AttributeError, OSError, ValueError):
                fd = -1
            if fd is not None and fd >= 0:
                by_fd.setdefault(fd, d)
            else:
                yield from self._drop(d)
        try:
            w = getattr(getattr(self, "wake", None), "fd", -1)
            ready = select.select(list(by_fd) + ([w] if w >= 0 else []), [], [], max(0.0, timeout))[0]
        except (OSError, ValueError):
            for d in list(self.extra.values()):
                yield from self._drop(d)
            return
        for fd in ready:
            dev = by_fd.get(fd)
            if dev is not None:
                yield from self._read(dev)

    def _read(self, dev):
        path = self._path(dev)
        try:
            for e in dev.read():
                if e.type == getattr(self.ev.ecodes, "EV_SYN", 0) and e.code == getattr(self.ev.ecodes, "SYN_DROPPED", 3):
                    yield from self._resync(dev, path)
                    continue
                if e.type != self.ev.ecodes.EV_KEY:
                    continue
                n = self.ev.ecodes.KEY.get(e.code, "")
                if isinstance(n, (list, tuple)):
                    n = n[0]
                n = n.removeprefix("KEY_").lower()
                if n in self.vol:
                    if e.value == 1 or (e.value == 2 and n != "mute"):
                        self.kids = [p for p in self.kids if p is not None and p.poll() is None]
                        p = self.cz.run_volume_cmd(self.k.vol()[n])
                        if p is not None:
                            self.kids.append(p)
                    continue
                if dev is not self.k.dev:
                    n = self.MAP.get(n, n)
                if not n:
                    continue
                if e.value == 1:
                    self.down.setdefault(path, set()).add(n)
                    self.held.setdefault(n, set()).add(path)
                elif e.value == 0:
                    owners = self.held.get(n)
                    if owners is not None:
                        owners.discard(path)
                        if not owners:
                            self.held.pop(n, None)
                    self.down.get(path, set()).discard(n)
                    if owners:            # another keyboard still holds it: no double release
                        continue
                if e.value == 1 and KEY_STATS and len(self.ages) < 10000:
                    self.ages.append(time.time() - e.timestamp())
                yield n, e.value
        except BlockingIOError:
            return
        except (OSError, ValueError):     # an extra keyboard went away
            yield from self._drop(dev)

    def _resync(self, dev, path):
        """events were dropped: a release may be lost, so let go of keys the device does not hold"""
        try:
            live = set()
            for c in dev.active_keys():
                n = self.ev.ecodes.KEY.get(c, "")
                if isinstance(n, (list, tuple)):
                    n = n[0]
                n = n.removeprefix("KEY_").lower()
                live.add(self.MAP.get(n, n) if dev is not self.k.dev else n)
        except (AttributeError, OSError, ValueError):
            return
        for n in list(self.down.get(path, ())):
            if n in live:
                continue
            self.down[path].discard(n)
            owners = self.held.get(n)
            if owners is not None:
                owners.discard(path)
                if not owners:
                    self.held.pop(n, None)
            if not owners:
                yield n, 0

    def close(self):
        for d in list(self.extra.values()):
            try:
                d.ungrab()
            except (AttributeError, OSError, ValueError):
                pass
            self._drop(d, note=False)
        self.k.close()


class ScriptKeys:
    """tests: CZDJ_SCRIPT lines '<seconds> <key> [down|up|tap]' or '<seconds> shot <name>' or '<s> quit'"""

    def __init__(self, path, screen):
        self.ev, self.screen, self.t0 = [], screen, time.monotonic()
        for ln in open(path):
            p = ln.split()
            if not p or p[0].startswith("#"):
                continue
            t, k = float(p[0]), p[1]
            act = p[2] if len(p) > 2 else "tap"
            if k in ("shot", "quit", "say"):
                self.ev.append((t, k, " ".join(p[2:])))
            elif act == "tap":
                self.ev += [(t, k, 1), (t + 0.08, k, 0)]
            else:
                self.ev.append((t, k, 1 if act == "down" else 0))
        self.ev.sort(key=lambda e: e[0])
        self.quit = False

    def poll(self, timeout):
        time.sleep(max(0.0, timeout))
        now = time.monotonic() - self.t0
        while self.ev and self.ev[0][0] <= now:
            t, k, v = self.ev.pop(0)
            if k == "shot":
                self.screen.save(v)
            elif k == "say":
                app = getattr(self, "app", None)
                print(f"[{now:6.2f}] {v}  {app.debug() if app else ''}", flush=True)
            elif k == "quit":
                self.quit = True
            else:
                yield k, v

    def close(self):
        pass


# 0.3.139 esc > Remap keys: the mixer's keys by their standard name. cfg "keymap" is a swap table
# {pressed key: the standard key it acts as}; menus, the browser and typing always use the keys as printed.
KM_ACTIONS = [(k, f"{d} {n}") for d, keys in (("A", ("w", "q", "e", "5", "z", "x", "a", "s", "d", "f", "g", "r", "t")),
                                             ("B", ("o", "p", "i", "6", "n", "m", "l", "enter", "h", "j", "k", "u", "y")))
              for k, n in zip(keys, ("play / pause", "cue", "sync", "loop", "nudge back", "nudge forward",
                                     "tempo down", "tempo up", "EQ low", "EQ mid", "EQ high", "filter", "volume"))]
KM_ACTIONS += [("backspace", "Adjust up"), ("0", "Adjust down"), ("v", "Crossfader to A"), ("b", "Crossfader to B"),
               ("c", "Crossfader centre"), ("space", "Auto mix"), ("1", "Phones cue A"), ("2", "Phones cue B"),
               ("3", "Phones cue master"), ("4", "Phones volume knob"), ("minus", "Phones volume down"),
               ("equal", "Phones volume up"), ("7", "Master level"), ("8", "Gain A"), ("9", "Gain B"),
               ("leftctrl", "BT volume"), ("leftalt", "Waveform zoom"), ("tab", "Track browser"), ("esc", "Menu")]
KM_FIXED = ("leftshift", "rightshift")
KM_NAMES = {"backspace": "DEL", "enter": "OK", "space": "SPACE", "minus": "-", "equal": "=", "leftctrl": "CTRL",
            "rightctrl": "R CTRL", "leftalt": "ALT", "rightalt": "R ALT"}


def km_load(d):
    """the saved swap table, or none of it unless it is a true swap table"""
    if not isinstance(d, dict) or not all(isinstance(x, str) for kv in d.items() for x in kv):
        return {}
    if sorted(d) != sorted(d.values()) or any(k in KM_FIXED for k in d):
        return {}
    return {k: v for k, v in d.items() if k != v}


def km_key_of(table, action):
    """the key to press for a standard key's action"""
    return next((p for p, a in table.items() if a == action), action)


def km_assign(table, action, key):
    """action moves to key; whatever key did moves to the action's old key"""
    old, other = km_key_of(table, action), table.get(key, key)
    t = dict(table)
    t[key], t[old] = action, other
    return {k: v for k, v in t.items() if k != v}


DECK_KEYS = [
    dict(loop="5", cue="q", play="w", sync="e", filt="r", vol="t",
         minus="a", plus="s", bands=("d", "f", "g"), nback="z", nfwd="x"),
    dict(loop="6", cue="p", play="o", sync="i", filt="u", vol="y",
         minus="l", plus="enter", bands=("h", "j", "k"), nback="n", nfwd="m"),
]
LOOP_SIZES = (0.03125, 0.0625, 0.125, 0.25, 0.5, 1, 2, 4, 8, 16, 32)   # 0.8.24: 1/32 1/16 1/8 added
DTAP = 0.35                            # double-tap window (EQ kill, filter centre)
RB_CUE_MODES = R.MODES                       # ("memory", "hotA", "both")
RB_CUE_LABELS = {"memory": "MEMORY", "hotA": "HOT A", "both": "BOTH"}
RB_PRIORITIES = ("local", "rb")
RB_PRIORITY_LABELS = {"local": "Local", "rb": "RB"}
# 0.8.14: one row per thing: Record mix/video live in Recording, the key pages in Keys
MENU = ["Resume", "Recording", "Analyse all", "Mixing", "Headphones", "Controller", "Sound",
        "Performance", "Outputs", "Bluetooth", "Display", "Network", "Keys", "Quit"]
# 0.8.2: lead synth. Notes are MIDI numbers; 16 steps per page, 32 in a tune.
SYN_STEPS, SYN_PAGE = 64, 16
SYN_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
SYN_PARAMS = (("Cutoff", "cutoff"), ("Resonance", "res"), ("Env mod", "env"), ("Decay", "decay"),
              ("Accent", "accent"), ("Level", "level"), ("Tempo", "bpm"))
SYN_DEFAULT = {
    "on": False, "play": False, "sync": True, "wave": 0, "bpm": 128.0,
    "level": 0.70, "cutoff": 0.50, "res": 0.65, "env": 0.70, "decay": 0.30,
    "accent": 0.75, "slide": 0.25, "gate": 0.60,
    "notes": [36, 36, 36, 43, 36, 36, 46, 36, 36, 48, 36, 43, 36, 36, 39, 36],
    "gates": [1] * 16,
    "acc": [1, 0, 0, 1, 0, 0, 1, 0, 1, 0, 0, 1, 0, 0, 1, 0],
    "slides": [0, 0, 1, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0],
}
# the live keys: a two-row piano layout, C3 upwards (the sequencer's own notes are usually lower)
SYN_LIVE = (("a", 0), ("w", 1), ("s", 2), ("e", 3), ("d", 4), ("f", 5), ("t", 6), ("g", 7),
            ("y", 8), ("h", 9), ("u", 10), ("j", 11), ("k", 12), ("o", 13), ("l", 14), ("p", 15))


def syn_note_name(n):
    n = max(0, min(127, int(n)))
    return SYN_NAMES[n % 12] + str(n // 12 - 1)


# 0.7.5: the pattern library. Each preset is 16 steps; acc/slides are step indexes and the
# sound is loaded with it, so a preset is a whole lead idea rather than just a note row.
SYN_SOUND = {k: SYN_DEFAULT[k] for k in ("wave", "cutoff", "res", "env", "decay", "accent", "slide", "gate")}


def _syn_pat(name, notes, gates=None, acc=(), slides=(), **sound):
    tr = int(sound.pop("transpose", 0))
    snd = dict(SYN_SOUND)
    snd.update(sound)
    return {"name": name, "notes": [n + tr for n in notes],
            "gates": list(gates) if gates is not None else [1] * 16,
            "acc": [int(i in acc) for i in range(16)],
            "slides": [int(i in slides) for i in range(16)],
            "sound": snd}


SYN_PRESETS = syntunes.TUNES
RADIOS = {"LAN while DJ": ("lan_off", False), "Wi-Fi while DJ": ("wifi_off", False),
          "Bluetooth while DJ": ("bt_off", False)}
CFG_VER = 4
# the HDMI mirror is a program beside this file, run by the launcher
HAS_MIRROR = os.path.isfile(os.environ.get("CZDJ_MIRROR_BIN") or os.path.join(HERE, "fb_mirror"))
# 0.3.72 esc > BT adaptor: which radio the speaker is on (internal / the USB dongle); enter switches with
# the launcher's "USB BT" tool (the speaker must be paired on both).
# 16 entries: the adaptive pitch below keeps them visible; waveform zoom stays on the alt key.
MENU_VIS = 16
# 0.3.68 esc > BT buffer: WirePlumber's bluez node latency (samples at 48 kHz); 0 = no override.
BT_BUF_LABELS = ("Off", "85 ms", "170 ms", "340 ms")
BT_BUF_SAMPLES = (0, 4096, 8192, 16384)
NETMENU = ["Find NAS", "Host", "Share", "User", "Password", "Copy to card", "Copy speed", "Test connection", "Back"]
# esc > HDMI output: launcher-side output mode. The choice is saved in cfg.json and applied
# at the NEXT launch by czdj_launch.py (called by /usr/bin/cz-dj). NATIVE 1080 is the default (0.3.59).
HDMI_MENU = (["MIRROR"] if HAS_MIRROR else []) + ["NATIVE 1080", "OFF", "Back"]
HDMI_MODES = HDMI_MENU[:-1]
# 0.3.85 esc > Audio settings. Compressor: threshold dB, ratio, attack ms, release ms, make-up dB
COMP_PRESETS = {"Off": None, "Gentle": (-12, 2, 20, 200, 4), "Club": (-16, 3, 10, 150, 7),
                "Punchy": (-18, 4, 35, 100, 9), "Loud": (-22, 6, 3, 120, 14)}
COMP_ITEMS = ("Threshold", "Ratio", "Attack", "Release", "Make-up")
COMP_STEPS = (tuple(range(-30, -5, 2)), (1.5, 2, 3, 4, 6, 10), (1, 3, 10, 20, 35, 60),
              (50, 100, 120, 150, 200, 300, 500), tuple(range(0, 19)))
COMP_UNITS = ("{} dB", "{}:1", "{} ms", "{} ms", "+{} dB")
BUFFERS = {"Low": 8192, "Safe": 16384, "Max": 32768}      # the master pipe, bytes (43 / 85 / 170 ms)
# 0.3.86 esc > Sound > Speaker: low cut on / off, bass dB, treble dB
SPEAKERS = {"Off": (0, 0, 0), "Bass boost": (0, 5, 0), "Treble boost": (0, 0, 4), "Loudness": (0, 4, 3),
            "Small speaker": (1, 4, 1), "Bass cut": (0, -5, 0)}
SPEAKER_HINTS = {"Off": "the master as it is", "Bass boost": "+5 dB below 120 Hz",
                 "Treble boost": "+4 dB above 5 kHz", "Loudness": "+4 dB bass, +3 dB treble: quiet listening",
                 "Small speaker": "cuts below 90 Hz, lifts the bass above it",
                 "Bass cut": "-5 dB below 120 Hz"}
EQ_BANDS = ("31", "44", "63", "88", "125", "175", "250", "350", "500", "700",
            "1k", "1.4k", "2k", "2.8k", "4k", "5.6k", "8k", "10k", "12.5k", "16k")
EQ_PRESETS = {
    "Flat": (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
    "Club": (4, 4, 4, 3, 2, 0, -1, -2, -2, -1, 0, 0, 0, 1, 1, 2, 3, 3, 3, 2),
    "House": (3, 4, 5, 4, 2, 0, -2, -3, -2, -1, 0, 0, 1, 1, 2, 2, 3, 3, 3, 2),
    "Hip Hop": (5, 6, 6, 5, 3, 1, 0, -1, -1, -1, 0, 0, 0, -1, 0, 1, 1, 2, 2, 1),
    "Bass Boost": (5, 5, 5, 4, 3, 2, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
    "Bass Cut": (-6, -6, -5, -4, -3, -2, -1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
    "Vocal": (-3, -3, -3, -2, -2, -1, 0, 0, 1, 2, 3, 3, 3, 3, 2, 1, 0, -1, -1, -2),
    "Bright": (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 2, 3, 4, 4, 5, 5),
    "Warm": (2, 2, 3, 3, 3, 2, 2, 1, 0, 0, 0, 0, -1, -1, -2, -2, -3, -3, -4, -4),
    "Small Speaker": (-12, -10, -6, -1, 3, 4, 3, 2, 0, 0, 0, 0, 1, 1, 2, 2, 1, 1, 0, 0),
}
EQ_CUSTOM = "Custom"


def _geq_curve(v):
    """a clamped 20-band config curve, or None when the value is not one"""
    if not (isinstance(v, list) and len(v) == 20 and
            all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v)):
        return None
    return [int(max(-12, min(12, x))) for x in v]


def geq_migrate(cfg):
    """0.3.129: remember the preset; 0.3.128 configs are classified by their saved curve"""
    curve = _geq_curve(cfg.get("geq"))
    cfg["geq"] = curve if curve is not None else [0] * 20
    user = _geq_curve(cfg.get("geq_user"))
    if user is None:
        cfg.pop("geq_user", None)
    else:
        cfg["geq_user"] = user
    name = cfg.get("geq_preset")
    if not isinstance(name, str) or (name not in EQ_PRESETS and name != EQ_CUSTOM):
        name = None
    if name == EQ_CUSTOM and "geq_user" not in cfg:
        name = None
    if name in EQ_PRESETS and cfg["geq"] != list(EQ_PRESETS[name]):
        name = None
    if name is None:
        name = "Flat" if not any(cfg["geq"]) else next(
            (n for n, v in EQ_PRESETS.items() if cfg["geq"] == list(v)), EQ_CUSTOM)
        if name == EQ_CUSTOM:
            cfg["geq_user"] = list(cfg["geq"])
    if name == EQ_CUSTOM:
        cfg["geq"] = list(cfg["geq_user"])
    cfg["geq_preset"] = name
    return name
GAIN_ITEMS = ("Gain A", "Gain B")
GAIN_MAX = 12.0
GAIN_DEF = -3.0            # 0.3.124: where each channel's gain starts, and double-tap returns to
GAIN_C = (235, 235, 242)                # 0.3.94: the Twin CDJ gain knobs


def a2dp_profiles(text, dev):
    """(current index, [(index, codec name)]) of the A2DP playback profiles in `pw-dump <dev>`; None if none"""
    for o in json.loads(text):
        if o.get("id") != dev:
            continue
        p = o.get("info", {}).get("params", {})
        out = [(e["index"], e.get("description", "").rpartition("codec ")[2].rstrip(")") or e["name"])
               for e in p.get("EnumProfile", ()) if str(e.get("name", "")).startswith("a2dp-sink")]
        cur = (p.get("Profile") or [{}])[0].get("index")
        if out:
            return cur, out
    return None


def bt_cards(text):
    """[(id, device.name)] of the Bluetooth cards in `pw-cli ls Device`"""
    out, dev = [], None
    for ln in text.splitlines():
        m = re.match(r"\s*id (\d+),", ln)
        if m:
            dev = int(m.group(1))
        m = re.search(r'device\.name = "(bluez_card\.[^"]+)"', ln)
        if m and dev is not None:
            out.append((dev, m.group(1)))
    return out


AUDIO_ITEMS = ("Speaker", "Equaliser", "Compressor", *COMP_ITEMS, "Safe buffer")
# the main menu's groups, each a menu of its own
POPUP_KINDS = ("general", "loop", "sync", "tempo", "cue", "fx", "record", "bluetooth",
               "usb", "network", "library", "hdmi", "mix", "analysis", "cpu")
POPUP_ALIASES = {"bt": "bluetooth", "wifi": "network", "lan": "network", "track": "library",
                 "analysing": "analysis", "analysed": "analysis", "recording": "record",
                 "phones": "cue", "speaker": "hdmi"}


def popup_kind(msg):
    """classify a pop up by its first word, for the per-kind switches"""
    w = (msg.split() or [""])[0].strip(":,.!?").lower() if msg else ""
    w = POPUP_ALIASES.get(w, w)
    return w if w in POPUP_KINDS else "general"


GROUPS = {
    "Mixing": ["Gain A", "Gain B", "Quantize", "Tempo range", "Pitch step", "RB cue source", "RB cue priority", "Auto mix",
               "Back"],
    "Headphones": ["Phones cue", "Phones volume", "Split cue", "Back"],
    "Controller": ["Controller sound", "Controller device", "Set up controller", "Test controller",   # 0.3.190
                   "Edit mapping", "FX button 1", "FX button 2", "FX button 3", "Back"],   # 0.3.183
    "Sound": ["Speaker", "Equaliser", "Compressor", *COMP_ITEMS, "Back"],
    "Performance": ["Safe buffer", "LAN while DJ", "Wi-Fi while DJ", "Bluetooth while DJ",
                    "Real-time", "Dropouts", "Back"],
    "Outputs": ["Audio outputs", "HDMI output", "Fix BT audio", "Reset devices", "Back"],
    "Bluetooth": ["Bluetooth audio", "BT volume", "BT codec", "BT buffer", "Internal BT", "USB BT",
                  "Fix BT audio", "Reset devices", "Back"],
    "Display": ["Colours", "Artist colour", "Track colour", "CDJ colour", "Waveform colours",
                "Pop ups", "Pop up types", "Back"],
    "Keys": ["Remap keys", "Keys help", "Back"],
    "Pop up types": ["All", *POPUP_KINDS, "Back"],
    "Recording": ["Start recording", "End recording", "Record type", "Record start", "Record end", "Back"],
}


if os.path.exists(os.environ.get("CZDJ_SMBD", "/usr/sbin/smbd")):     # a device that shares files
    GROUPS["Performance"].insert(GROUPS["Performance"].index("Dropouts"), "File server")


def menu_group(menu):
    """the name of the group this menu is, else None"""
    return next((n for n, g in GROUPS.items() if g is menu), None)
# 0.3.62 esc > Audio outputs: the master and the phones on any PipeWire output, each output with a nickname
# 0.8.7: Master adaptor / Phones adaptor are back: each Bluetooth output keeps the radio it was set to
AUDMENU = ["Master", "Master adaptor", "Phones", "Phones adaptor", "Rename", "Refresh", "Back"]
# 0.3.154: which radio a Bluetooth output uses; 0.8.7: only explicit choices (Auto is a fallback only)
PLACE_CHOICES = ("builtin", "adaptor")            # step order in the menu: Internal, USB
PLACE_LABELS = {"auto": "Auto", "adaptor": "USB", "builtin": "Internal"}
HDMI_DEFAULT = "NATIVE 1080"
ADJ_IDLE = 4.0             # 0.3.124 (was 2): adjust mode ends after this long without Del / P
HP_ADJ = (60, 235, 110)    # 0.3.118: headphone symbols in phones volume mode
BLIP = int(os.environ.get("CZDJ_BLIP_MS", 100)) * OSR // 1000  # 0.3.56: paused step/search plays this much (CDJ pause sound)
GRACE_MS = int(os.environ.get("CZDJ_GRACE_MS", 0))        # 0.3.56 (off; 150 to try): Quantize on, a synced PLAY/CUE this late
GRACE_BT_MS = int(os.environ.get("CZDJ_GRACE_BT_MS", 0))    # (350 to try) starts at once (master on Bluetooth: heard ~0.3 s late)
NET_PACE = int(os.environ.get("CZDJ_NET_PACE", 1200000))  # 0.3.55; 0.3.53 800, was 400 KB/s; NAS bytes/s while a deck plays or the master is on BT
NET_PACES = (400, 600, 800, 1200, 2000)  # 0.3.53: esc > NAS > Copy speed choices, KB/s (cfg net.pace)
NET_DEFAULT = {"host": "", "share": "", "mode": "copy"}   # set up in esc > Network
NET_MODES = {"copy": "On", "ram": "Off"}
def nas_view(d):
    """for a library folder in "From NAS": (its path below, the real folders it shows); else None.
    The NAS folders above a "rekordbox" folder are skipped: From NAS/x shows every */rekordbox/x"""
    top = os.path.abspath(os.path.join(MUSIC, NAS_KEEP))
    d = os.path.abspath(d)
    if d != top and not d.startswith(top + os.sep):
        return None

    def subs(p):
        try:
            return sorted((n for n in os.listdir(p)
                           if not n.startswith(".") and os.path.isdir(os.path.join(p, n))), key=str.lower)
        except OSError:
            return []

    roots = []
    for a in subs(top):
        if a.lower() == "rekordbox":
            roots.append(os.path.join(top, a))
        else:
            roots += [os.path.join(top, a, b) for b in subs(os.path.join(top, a)) if b.lower() == "rekordbox"]
    for r in roots:                              # a folder saved by an older version: the short form
        if d == r or d.startswith(r + os.sep):
            d = top + d[len(r):]
            break
    rel = d[len(top) + 1:]
    src = [os.path.join(p, rel) if rel else p for p in [top] + roots]
    return rel, [p for p in src if os.path.isdir(p)], top, roots


def nas_list(view):
    """(folder names, {file name: its real path}) of a nas_view"""
    rel, src, top, roots = view
    dirs, files = set(), {}
    for p in src:
        try:
            names = os.listdir(p)
        except OSError:
            continue
        for n in names:
            f = os.path.join(p, n)
            if n.startswith("."):
                continue
            if os.path.isdir(f):
                if not rel and p == top:         # skip rekordbox, and folders holding nothing else
                    if f in roots or all(any(t.startswith(r + os.sep) for r in roots)
                                         for t in local_tracks(f)):
                        continue
                dirs.add(n)
            elif n.lower().endswith(A.EXTS):
                files.setdefault(n, f)
    return sorted(dirs, key=str.lower), files


NAS_KEEP = "From NAS"                  # 0.3.36: the library folder that keeps NAS copies
# esc > Bluetooth: NETMENU-style submenu. No A2DP sink exists until WirePlumber registers
# endpoints again and the speaker connects, so the status line says so instead of promising audio.
BTMENU = ["On/Off", "Scan", "Devices", "Trust/Pair", "Connect", "Disconnect", "Forget", "Back"]
BT_SCAN_SEC = 15
MASTER_PROP = 'application.name = "czdj-master" state.restore-props = false'   # 0.3.34: never a remembered 40%
PHONES_PROP = 'application.name = "czdj-phones" state.restore-props = false'
# 0.3.74: pw-cat mixes on its main thread at normal priority, so library browsing and track analysis made it
# miss PipeWire's deadline (dropouts). Below the mix thread and PipeWire itself (18-20).
PLAYER_RT = 15


def rt_player(p):
    """make a pw-cat child real-time: directly when the launcher's RT rlimit allows it, else through rtkit.
    Runs in a thread, after pw-cat has set itself up; a failure just leaves the player as it was"""
    def job():
        time.sleep(1.0)
        try:
            tids = [int(t) for t in os.listdir(f"/proc/{p.pid}/task")] if p.poll() is None else []
        except OSError:
            return
        for tid in tids:
            try:
                os.sched_setscheduler(tid, os.SCHED_RR | os.SCHED_RESET_ON_FORK, os.sched_param(PLAYER_RT))
                continue
            except (AttributeError, OSError):
                pass
            try:
                import resource
                resource.prlimit(p.pid, resource.RLIMIT_RTTIME, (200000, 200000))     # rtkit insists on a limit
                subprocess.run(["busctl", "--system", "call", "org.freedesktop.RealtimeKit1",
                                "/org/freedesktop/RealtimeKit1", "org.freedesktop.RealtimeKit1",
                                "MakeThreadRealtimeWithPID", "ttu", str(p.pid), str(tid), str(PLAYER_RT)],
                               capture_output=True, timeout=30)
            except (ImportError, AttributeError, OSError, ValueError, subprocess.SubprocessError):
                return
    threading.Thread(target=job, daemon=True).start()


NO_STREAM = (".m4a", ".mp4", ".alac")      # MP4 files need seeking (their index can be at the end): always copied
# text entry (US layout): key name -> (plain, shifted)
CHARS = {**{c: (c, c.upper()) for c in "abcdefghijklmnopqrstuvwxyz"},
         **dict(zip("1234567890", zip("1234567890", "!@#$%^&*()"))),
         "minus": ("-", "_"), "equal": ("=", "+"), "dot": (".", ">"), "comma": (",", "<"), "slash": ("/", "?"),
         "semicolon": (";", ":"), "apostrophe": ("'", '"'), "grave": ("`", "~"), "leftbrace": ("[", "{"),
         "rightbrace": ("]", "}"), "backslash": ("\\", "|"), "space": (" ", " ")}
# 0.3.61: help pages as (key, what) rows, the key column in orange; a "" key is a dim note under the row above
FX_NAMES = ("", "JET", "ZIP", "WAH", "ECHO", "CRUSH", "TRANS", "PHASER", "ROLL", "ALIEN",
            "FILTER", "DELAY", "DUB ECHO", "SPIRAL", "REVERB", "FLANGER", "NOISE", "PITCH", "ROBOT",    # 0.3.185: 18
            "BRAKE", "BACKSPIN", "REV ROLL", "HPF ECHO", "LPF ECHO", "CRUSH ECHO", "PING PONG", "TAPE ECHO", "UP ECHO", "DOWN ECHO", "REV DELAY", "TREMOLO", "AUTOPAN", "FILTER LFO", "NOISE LFO", "CHORUS", "DISTORTION", "GATE COMP", "SPACE", "SWEEP", "REVERB UP", "REVERB DOWN", "SPIRAL UP", "SPIRAL DOWN", "MOBIUS SAW", "MOBIUS TRI", "ENIGMA JET", "MT DELAY", "SLICER", "REV GRAIN", "FORMANT", "RISER")    # 0.3.187: 50
FX_CTRL = ("", "feedback", "speed", "cutoff", "feedback", "crush", "rate", "feedback", "length", "pitch",
           "cutoff", "time", "feedback", "time", "room", "cycle", "tone", "pitch", "pitch",
           "time", "length", "length", "cutoff", "cutoff", "crush", "time", "feedback", "interval", "interval", "length", "rate", "rate", "rate", "rate", "depth", "drive", "gate/comp", "tone", "gate/band", "shimmer", "shimmer", "time", "time", "rate", "rate", "feedback", "feedback", "pattern", "length", "vowel", "length")    # SHIFT + the knob    # 0.3.135: DjDeck.fx (0.3.183: 8)
FXB_ITEMS = ["FX button 1", "FX button 2", "FX button 3"]
FX_DEAD = 0.05                                  # 0.3.186: the FX knob's bottom 5% is off
FXB_DEF = (1, 5, 9)                             # 0.3.184: JET, CRUSH, ALIEN   # 0.3.183: the controller's FX buttons
FX_ON = False                            # 0.3.139: effects parked: no keys, no help; the code stays
FX_SEL = {"5": 0, "6": 1}               # with Shift: the next effect on deck A / B
FX_COL = (255, 90, 200)
HELP_KEYS, HELP_TEXT = 13, 37          # 0.3.104: dot cells of the key and the text column
HELP = [
    ("DECKS  A / B", [
        ("Q / P", "Cue: playing: back to the cue"),
        ("", "Paused: set the cue here"),
        ("", "At the cue: hold to preview"),
        ("W / O", "Play / pause"),
        ("E / I", "Sync on / off"),
        ("A S / L OK", "Tempo - / + (always)"),
        ("Hold + DEL/0", "A held EQ/filt/vol: change it"),
        ("5 / 6", "Loop on / off"),
        ("5 6 + DEL 0", "Held: double / halve the loop"),
        ("DEL / 0", "Loop running: double / halve it")]),
    ("NUDGE, SEARCH", [
        ("Z X / N M", "Playing: hold to nudge (bend)"),
        ("", "Paused: tap 1/32 beat, hold search"),
        ("SHIFT+Z X", "Playing: wind, deck A (N M: B)"),
        ("ALT", "Waveform zoom")]),
    ("MIXER", [
        ("D F G / H J K", "EQ low, mid, high: tap to select"),
        ("", "Double-tap: kill"),
        ("R / U", "Filter: tap   double-tap: centre"),
        ("T / Y", "Volume: tap to select"),
        ("8 / 9", "Gain A / B  double-tap: -3 dB"),
        ("7", "Master level: tap to select"),
        ("DEL / 0", "Held key + DEL / 0: change it"),
        ("", "Tap its key again to let go")]),
    ("CROSSFADER, PHONES", [
        ("V / B", "Crossfader left / right (hold)"),
        ("C", "Crossfader to the centre"),
        ("SHIFT+V / B", "Crossfader full to deck A / B"),
        ("SPACE", "Auto mix to the other deck"),
        ("", "SPACE again: stop it"),
        ("SHIFT+1-4", "Hot cue A-D, deck A"),
        ("SHIFT+7-0", "Hot cue A-D, deck B"),
        ("", "Empty: set it. Set: tap to jump"),
        ("", "Hold 2 s: clear it, no jump"),
        ("1 / 2", "Phones cue: deck A / B"),
        ("3", "Phones cue: master"),
        ("4", "Phones volume: tap, then DEL / 0"), ("CTRL", "BT volume: tap, then DEL / 0")]),
    ("LIBRARY", [
        ("TAB", "Library / back to the decks"),
        ("F / X", "Select, hold to scroll fast"),
        ("R / V", "Page up / down"),
        ("OK", "Open a folder, load to a free deck"),
        ("Z / C", "Load to deck A / B"),
        ("B", "View: folder/artist/BPM/date/title"),
        ("SHIFT+B", "Sort by BPM / name"),
        ("A", "Analyse the tracks shown"),
        ("ESC", "Up a folder; at the top: the decks"),
        ("SPACE", "USB/NAS: tick a file or folder"),
        ("S", "Copy ticked to the card; again: stop"),
        ("SHIFT+SPACE", "Clear all ticks"),
        ("USB", "Rekordbox drives open at Contents")]),
    ("RECORDING", [
        ("Start recording", "Video or mix only (Record type)"),
        ("End recording", "Stop and save; cancels a wait"),
        ("SHIFT+R", "Mix screen: start / end recording"),
        ("Record start", "Now, on play, or after 10-30 s"),
        ("Record end", "Shift+R, or auto at the last track end"),
        ("N", "After a save: rename   OK: close"),
        ("Recordings", "Library folder of the saved mixes"),
        ("N", "There: rename the mix"),
        ("Z / C", "There: load the WAV to a deck")]),
    ("MENU  (ESC)", [
        ("F / X", "Choose"),
        ("Z / C", "Change a value"),
        ("OK", "Open, start, stop"),
        ("ESC", "Back, close"),
        ("Analyse all", "Every track, waits while decks play"),
        ("Mixing", "Gain, quantize, tempo, auto mix"),
        ("Headphones", "Phones cue, volume, split cue"),
        ("Controller", "Sound, device, set up, test, mapping, FX buttons"),
        ("Sound", "Speaker tone, EQ presets, compressor"),
        ("Performance", "Buffer, radios, dropouts"),
        ("Outputs", "Audio outputs and their adaptors, HDMI output"),
        ("", "Fix BT audio: BlueALSA, unblock, restart"),
        ("", "Reset devices: restart Bluetooth, asks"),
        ("Bluetooth", "Speaker, volume, codec, buffer, adaptor"),
        ("Display", "Colours (artist, track, CDJ), waves, pop ups"),
        ("Keys", "Remap keys, the key help pages"),
        ("Network", "NAS: find, user, password, share")]),
    ("USB DRIVES", [
        ("Refused?", "some systems let only an"),
        ("", "administrator mount drives"),
        ("Once", "open the drive: the message shows"),
        ("", "what to type in a terminal"),
        ("Always", "one-time rule: see README.md in"),
        ("", "the cz-dj folder in usr/lib"),
        ("Unplug", "any time: nothing is written")]),
]


SPLASH_FONT = {k: v.split() for k, v in {
    "Z": "11111 00001 00010 00100 01000 10000 11111",
    "J": "00111 00010 00010 00010 00010 10010 01100",
    "e": "00000 00000 01110 10001 11111 10000 01110",
    "r": "00000 00000 10110 11001 10000 10000 10000",
    "o": "00000 00000 01110 10001 10001 10001 01110",
    "0": "01110 10001 10011 10101 11001 10001 01110",
    "1": "00100 01100 00100 00100 00100 00100 01110",
    "2": "01110 10001 00001 00010 00100 01000 11111",
    "3": "11111 00010 00100 00010 00001 10001 01110",
    "4": "00010 00110 01010 10010 11111 00010 00010",
    "5": "11111 10000 11110 00001 00001 10001 01110",
    "6": "00110 01000 10000 11110 10001 10001 01110",
    "7": "11111 00001 00010 00100 01000 01000 01000",
    "8": "01110 10001 10001 01110 10001 10001 01110",
    "9": "01110 10001 10001 01111 00001 00010 01100",
    ".": "00000 00000 00000 00000 00000 01100 01100",
}.items()}


RELEASES = ("0.6.26", "0.6.27", "0.6.42", "0.8.3", "0.8.16", "0.8.17", "0.8.18", "0.8.25")   # 0.8.26: the git tags


def splash_versions():
    """0.8.26: the splash counts up through the real releases to this one"""
    key = lambda v: tuple(int(x) for x in v.split("."))
    return [v for v in RELEASES if key(v) < key(VERSION)] + [VERSION]


def splash_version(progress):
    vs = splash_versions()
    return vs[int(min(1.0, max(0.0, progress)) * (len(vs) - 1) + .5)]


def splash_frame(progress, version=""):
    """the rings fill with progress; the words stay still"""
    k = 3
    bg, ghost, white = (4, 7, 10), (22, 36, 50), (236, 244, 255)
    blue, amber, dim = (40, 170, 255), (255, 170, 40), (110, 120, 135)
    im = Image.new("RGB", (320 * k, 170 * k), bg)
    d = ImageDraw.Draw(im)

    def dot(x, y, r, c):
        d.ellipse(((x - r) * k, (y - r) * k, (x + r) * k, (y + r) * k), fill=c)

    def text(s, x, y, p, cols):
        for i, ch in enumerate(s):
            for row, bits in enumerate(SPLASH_FONT.get(ch, ())):
                for col, b in enumerate(bits):
                    if b == "1":
                        dot(x + (i * 6 + col) * p, y + row * p, p * .43, cols[min(i, len(cols) - 1)])

    def width(s, p):
        return (len(s) * 6 - 2) * p

    p = min(1.0, max(0.0, progress))
    for radius, n, size, colour, share in ((66, 48, 3.0, blue, .75), (54, 40, 2.5, amber, .43)):
        lit = round(n * share * p)
        for i in range(n):
            a = math.radians(i * 360 / n - 90)
            dot(84 + radius * math.cos(a), 85 + radius * math.sin(a), size, colour if i < lit else ghost)
    s = 6.2
    text("ZJ", 84 - width("ZJ", s) / 2, 85 - 3 * s, s, [white, blue])
    s = 5.0
    x = 238 - width("ZeroJ", s) / 2
    text("ZeroJ", x, 62, s, [white] * 4 + [blue])
    if version:
        v = 1.6
        text(version, 238 - width(version, v) / 2, 112, v, [dim])
    return im.resize((320, 170), Image.LANCZOS)



# ----------------------------------------------------------------------------------------------- 0.3.176
CTL_AUDIO = os.environ.get("CZDJ_CTL_AUDIO", "1") != "0"    # 0.3.189: on (0.3.177 had it off)
CTL_NAMES = ("DDJSB2",)                     # /proc/asound/cards ids of the controllers ZeroJ knows
CTL_SINK = ("zeroj_ctl_master", "zeroj_ctl_phones")
CTL_PAD_MODES = {0x1B: "HOT CUE", 0x1E: "AUTO LOOP", 0x20: "MANUAL LOOP", 0x22: "SAMPLER"}
CTL_14 = {0x00: "tempo", 0x13: "vol", 0x07: 2, 0x0B: 1, 0x0F: 0, 0x04: "gain"}   # EQ: djeng eq[0] low .. eq[2] high


CL_SOUND = ("auto", "manual", "off")             # 0.3.190: menu Controller sound
CL_SOUND_LABELS = {"auto": "Auto", "manual": "Manual", "off": "Off"}
CTL_HIDE = set()                                  # 0.3.190: a controller's own sink, shown as its halves


def _cl_funcs():
    """0.3.190: what Set up controller asks for, in order: (id, label, kind, the DDJ-SB2 message it stands for).
    kind b: a button (note, or CC 127/0); a: a knob or fader (CC, or pitch bend); r: a turn (jog, BROWSE)"""
    out = []
    for di, dn in ((0, "A"), (1, "B")):
        n, cc = 0x90 + di, 0xB0 + di
        out += [(f"play{di}", f"{dn} PLAY", "b", (n, 0x0B)), (f"cue{di}", f"{dn} CUE", "b", (n, 0x0C)),
                (f"sync{di}", f"{dn} SYNC", "b", (n, 0x58)), (f"shift{di}", f"{dn} SHIFT", "b", (n, 0x3F)),
                (f"pfl{di}", f"{dn} HEADPHONE CUE", "b", (n, 0x54)),
                (f"jog{di}", f"{dn} JOG turn", "r", (cc, 0x21)), (f"touch{di}", f"{dn} JOG touch", "b", (n, 0x35)),
                (f"vol{di}", f"{dn} VOLUME", "a", (cc, 0x13)), (f"hi{di}", f"{dn} EQ HIGH", "a", (cc, 0x07)),
                (f"mid{di}", f"{dn} EQ MID", "a", (cc, 0x0B)), (f"low{di}", f"{dn} EQ LOW", "a", (cc, 0x0F)),
                (f"gain{di}", f"{dn} GAIN", "a", (cc, 0x04)), (f"tempo{di}", f"{dn} TEMPO", "a", (cc, 0x00)),
                (f"filt{di}", f"{dn} FILTER", "a", (0xB6, 0x17 + di))]
        out += [(f"fx{j + 1}{di}", f"{dn} FX {j + 1}", "b", (0x94 + di, 0x47 + j)) for j in range(3)]
        out += [(f"fxk{di}", f"{dn} FX knob", "a", (0xB4 + di, 0x06))]
        out += [(f"hc{j + 1}{di}", f"{dn} HOT CUE {j + 1}", "b", (0x97 + di, j)) for j in range(4)]
        out += [(f"loop{di}", f"{dn} LOOP on/off", "b", (0x97 + di, 0x10)),
                (f"lhalf{di}", f"{dn} LOOP half", "b", (0x97 + di, 0x11)),
                (f"ldbl{di}", f"{dn} LOOP double", "b", (0x97 + di, 0x12))]
    return out + [("xf", "CROSSFADER", "a", (0xB6, 0x1F)), ("brw", "BROWSE turn", "r", (0xB6, 0x40)),
                  ("brp", "BROWSE press", "b", (0x96, 0x41)), ("lda", "LOAD A", "b", (0x96, 0x46)),
                  ("ldb", "LOAD B", "b", (0x96, 0x47))]


CL_FUNCS = _cl_funcs()
CL_BY_ID = {f[0]: f for f in CL_FUNCS}


def cl_key(st, d1):
    """The lookup key of a message: note off as note on, pitch bend without its data.
    0.8.16: the MIDI channel is not part of it - one control can arrive on any channel."""
    k = st & 0xF0
    if k == 0x80:
        k = 0x90
    return (k, 0 if k == 0xE0 else d1)


def cl_status(st):
    """The status byte as stored (channel kept, for its lights): note off as note on."""
    k = st & 0xF0
    return ((0x90 if k == 0x80 else k) | (st & 0x0F))


def cl_text(st, d1, d2=None):
    """0.3.190: a message as text: 'CC 1 13 = 64'"""
    k = st & 0xF0
    k = 0x90 if k == 0x80 else k
    t = {0x90: "note", 0xB0: "CC", 0xE0: "bend"}.get(k, f"{k:02X}")
    t += f" {(st & 0x0F) + 1}" + ("" if k == 0xE0 else f" {d1:02X}")
    if d2 is not None:
        t += f" = {(d2 << 7 | d1) if k == 0xE0 else d2}"
    return t


def cl_card_name(cid):
    return "DDJ-SB2" if cid == "DDJSB2" else cid


def ctl_cards():
    """[(card number, id)] of every ALSA card with a raw MIDI endpoint"""
    cards = []
    try:
        with open("/proc/asound/cards") as f:
            for ln in f:
                m = re.match(r"\s*(\d+)\s+\[(\S+)\s*\]", ln)
                if m and os.path.exists(f"/dev/snd/midiC{m.group(1)}D0"):
                    cards.append((int(m.group(1)), m.group(2)))
    except OSError:
        pass
    return cards


def ctl_card(known=(), want=""):
    """(card number, id): the chosen one (0.8.16), else a controller ZeroJ knows or has learned,
    else any other USB MIDI card (0.3.190)"""
    cards = ctl_cards()
    if want:
        hit = next((c for c in cards if want in (c[1], str(c[0]), f"{c[0]}:{c[1]}")), None)
        if hit:
            return hit
    for cd in cards:
        if cd[1] in CTL_NAMES or cd[1] in known:
            return cd
    return cards[0] if cards else None


def ctl_sink(card):
    """0.3.190: (PipeWire sink, channels) of ALSA card number `card`, or None"""
    out, _, rc = BT._pactl(["list", "sinks"], 6)
    if rc:
        return None
    name, chans = None, 2
    for ln in out.splitlines() + ["Sink #"]:
        t = ln.strip()
        if t.startswith("Sink #"):
            name, chans, hit = None, 2, False
        elif t.startswith("Name:"):
            name = t.split(":", 1)[1].strip()
        elif t.startswith("Sample Specification:"):
            m = re.search(r"(\d+)ch", t)
            chans = int(m.group(1)) if m else 2
        elif t.startswith("alsa.card =") and t.split("=", 1)[1].strip().strip('"') == str(card):
            if name and not name.startswith("zeroj_") and not name.startswith("alsa_input"):
                return name, chans
    return None


def ctl_msgs(buf, run=0):
    """split raw MIDI bytes into (status, d1, d2); running status kept. -> (messages, rest, running status)"""
    out, i, n = [], 0, len(buf)
    while i < n:
        b = buf[i]
        if b >= 0xF8:                            # real-time bytes can sit anywhere
            i += 1
            continue
        if b >= 0x80:
            run, i = (b if b < 0xF0 else 0), i + 1
            continue
        if not run:
            i += 1
            continue
        size = 1 if run & 0xF0 in (0xC0, 0xD0) else 2
        if i + size > n:
            break
        out.append((run, buf[i], buf[i + 1] if size == 2 else 0))
        i += size
    return out, buf[i:], run


class Ctl:
    """0.3.176: a Pioneer DDJ-SB2 (class-compliant USB): MIDI in from /dev/snd/midiC<n>D0, LEDs back out,
    and its 4-channel sound card split into two PipeWire sinks: master (1/2) and phones (3/4). The master
    and phones go there while Audio outputs are on Auto. CZDJ_CTL=0 turns it off."""

    def __init__(self, app):
        self.app, self.fd, self.card, self.buf, self.run = app, -1, None, b"", 0
        self.off = os.environ.get("CZDJ_CTL", "1") == "0"
        self.next_scan, self.quiet, self.led_t = 0.0, 0.0, 0.0
        self.shift, self.touch, self.jog_t = [False, False], [False, False], [0.0, 0.0]
        self.msb, self.leds = {}, {}
        self.taken, self.tset, self.tprev = [False, False], [None, None], [None, None]
        self.mods, self.routed, self.busy, self.moving = [], False, False, False
        self.seek_acc = [0, 0]
        self.lmap = self.lprof = None             # 0.3.190: a learned controller: key -> function, function -> message
        self.msb14 = {}                           # 0.8.16: a knob's high half, for its CC+32 low half
        self.lled = {}
        self.ddj, self.cname, self.halves = False, "", 0

    def sound(self):
        """0.3.190: menu Controller sound"""
        v = self.app.cfg.get("ctl_sound", "auto") if CTL_AUDIO else "off"
        return v if v in CL_SOUND else "auto"

    def sound_set(self, v):
        if v == "auto" and self.mods and not self.busy:
            threading.Thread(target=self.take_outputs, daemon=True).start()

    def load_prof(self):
        """0.3.190: the learned map of the controller plugged in (cfg ctl_prof[card id])"""
        self.lmap = self.lprof = None
        self.lled = {}
        if not self.card:
            return
        p = (self.app.cfg.get("ctl_prof") or {}).get(self.card[1])
        if not isinstance(p, dict) or not p:
            return
        self.lprof = {k: list(v) for k, v in p.items() if k in CL_BY_ID and isinstance(v, list) and len(v) == 4}
        self.lmap = {cl_key(v[0], v[1]): k for k, v in self.lprof.items()}
        for k, v in self.lprof.items():           # its buttons' lights: the same note back
            f = CL_BY_ID[k]
            if f[2] == "b" and v[2] == "n":
                self.lled[f[3]] = (0x90 | (v[0] & 0x0F), v[1])

    @property
    def fileno(self):
        return self.fd

    # -- connection
    def scan(self, now):
        if now < self.next_scan:
            return
        self.next_scan = now + 1.0
        c = None if self.off else ctl_card(tuple((self.app.cfg.get("ctl_prof") or {}).keys()),
                                          self.app.cfg.get("ctl_card") or "")
        if c and self.fd >= 0 and c != self.card:
            self.close_midi()                     # another controller came first
        if c and self.fd < 0:
            try:
                self.fd = os.open(f"/dev/snd/midiC{c[0]}D0", os.O_RDWR | os.O_NONBLOCK)
            except OSError:
                return                            # busy or not ready yet: the next second tries again
            self.card, self.buf, self.run, self.leds = c, b"", 0, {}
            self.ddj, self.cname = c[1] in CTL_NAMES, cl_card_name(c[1])
            self.load_prof()
            self.taken = [False, False]
            self.quiet = now + 1.5                # the position dump below: no pop ups
            if self.ddj:
                self.send(0x9B, 0x09, 0x7F)      # ask for every knob and fader position
            known = self.ddj or self.lmap is not None
            self.app.toast(f"{self.cname} connected" + ("" if known else ": menu Controller > Set up controller"),
                           2.0 if known else 4.0)
        elif not c and self.fd >= 0:
            self.close_midi()
            self.app.toast(f"{self.cname} disconnected", 2.0)
        want = bool(c) and self.sound() != "off"       # 0.3.190: Controller sound Off: no sinks
        if CTL_AUDIO and not self.busy and (want != bool(self.mods)) and not self.app.eng.test:
            self.busy = True
            threading.Thread(target=self.audio_job, args=(want,), daemon=True).start()
        if CTL_AUDIO and not c and not self.busy and not self.mods and                 (self.app.aud["master"] in CTL_SINK or self.app.aud["phones"] in CTL_SINK):
            self.busy = True                      # 0.3.189: started without it: the outputs from before
            threading.Thread(target=self.audio_job, args=(False,), daemon=True).start()
        if self.mods:
            self.route()

    def close_midi(self):
        if self.fd >= 0:
            try:
                os.close(self.fd)
            except OSError:
                pass
        self.fd, self.card = -1, None
        self.lmap = self.lprof = None
        self.msb14 = {}
        self.lled = {}

    def close(self):
        """quit: LEDs off, the two sinks removed"""
        for (st, d1), v in list(self.leds.items()):
            if v:
                self.send(st, d1, 0)
        self.close_midi()
        if self.mods:
            self.audio_job(False, quit=True)

    def send(self, *b):
        if self.fd >= 0:
            try:
                os.write(self.fd, bytes(b))
            except OSError:
                pass

    # -- sound: the controller's outputs
    def audio_job(self, want, quit=False):
        try:
            if want:
                time.sleep(1.0)                   # PipeWire makes the card's sink a moment after ALSA
                out, _, rc = BT._pactl(["list", "short", "sinks"], 6)
                names = [ln.split("\t")[1] for ln in out.splitlines() if ln.count("\t") >= 2]
                card = self.card
                hit = ctl_sink(card[0]) if card else None     # 0.3.190: any controller's own sound card
                ddj, chans = hit if hit else (next((n for n in names if "DDJ-SB2" in n and not n.startswith("zeroj_")), None), 4)
                if not ddj:
                    return
                CTL_HIDE.add(ddj)
                self.halves = 2 if chans >= 4 else 1   # 4 channels: master + phones; 2: the master only
                for s in CTL_SINK[:self.halves]:   # left over from a crash: reuse
                    if s in names:
                        self.mods.append(s)
                maps = ("front-left,front-right", "rear-left,rear-right")
                nm = (self.cname or "Controller").replace(" ", "-")
                for s, ch, lab in list(zip(CTL_SINK, maps, (nm + "-Master", nm + "-Phones")))[:self.halves]:
                    if s in self.mods:
                        continue
                    out, err, rc = BT._pactl(["load-module", "module-remap-sink", "sink_name=" + s,
                                              "sink_properties=device.description=" + lab, "master=" + ddj,
                                              "channels=2", "master_channel_map=" + ch,
                                              "channel_map=front-left,front-right", "remix=no"], 6)
                    if not rc and out.strip().isdigit():
                        self.mods.append(out.strip())
                if self.sound() == "auto":         # 0.3.190: Manual: the outputs are there to choose
                    self.take_outputs()
            else:
                self.unroute()
                out, _, _ = BT._pactl(["list", "short", "modules"], 6)
                for ln in out.splitlines():
                    p = ln.split("\t")
                    if len(p) >= 3 and "module-remap-sink" in p[1] and any(s in p[2] for s in CTL_SINK):
                        BT._pactl(["unload-module", p[0]], 6)
                self.mods = []
                self.give_outputs(apply=not quit)
        finally:
            self.busy = False

    def take_outputs(self):
        """0.3.189: (thread) the controller's sinks are up: master and phones go to them; the choices before are kept"""
        app = self.app
        ds = audio_devices()
        if ds is not None:
            app.aud_devs = ds
        sinks = CTL_SINK[:max(1, self.halves)]
        if not all(any(d["key"] == s for d in app.aud_devs) for s in sinks):
            app.aud_refresh()
            return
        now = [app.aud["master"], app.aud["phones"]]
        if now[:len(sinks)] != list(sinks):
            if "aud_pre_ctl" not in app.cfg:
                app.cfg["aud_pre_ctl"] = now
            for k, sk in zip(("master", "phones"), sinks):
                app.aud[k] = sk
            app.cfg_dirty = time.monotonic()
        app.aud_apply()
        app.toast(f"Sound out of the {self.cname or 'controller'}", 2.5)

    def give_outputs(self, apply=True):
        """0.3.189: (thread) the controller went: each output still on it goes back to the choice before it"""
        app = self.app
        pre = app.cfg.pop("aud_pre_ctl", None) or ["auto", "auto"]
        for i, k in enumerate(("master", "phones")):
            if app.aud[k] == CTL_SINK[i]:
                app.aud[k] = bt_key(str(pre[i] or "auto"))
                app.cfg_dirty = time.monotonic()
        if not apply:
            return
        ds = audio_devices()
        if ds is not None:
            app.aud_devs = ds
        app.aud_apply()

    def route(self):
        """once a second while the sinks are up: Audio outputs on Auto send master and phones to the controller
        (checked again each time, as a change in Audio outputs puts Auto back on the unit's own outputs)"""
        a, e = self.app.aud, self.app.eng
        if self.busy or self.sound() != "auto":    # 0.3.190: Manual: nothing switches by itself
            return
        if a["phones"] == "auto" and e.phones_pref is None and self.halves == 2:
            e.phones_pref, e.phones_label = CTL_SINK[1], self.cname
            self.routed = True
        if a["master"] == "auto" and e.master_sink != CTL_SINK[0] and not self.moving:
            self.moving = True

            def job():
                try:
                    if BT.move_master(CTL_SINK[0])[0]:
                        e.master_sink = CTL_SINK[0]
                        self.routed = True
                finally:
                    self.moving = False
            threading.Thread(target=job, daemon=True).start()

    def unroute(self):
        a, e = self.app.aud, self.app.eng
        if not self.routed:
            return
        self.routed = False
        if a["phones"] == "auto" and e.phones_pref == CTL_SINK[1]:
            e.phones_pref, e.phones_label = None, ""
        if a["master"] == "auto" and e.master_sink == CTL_SINK[0]:
            b = BT.builtin_sink()
            if b:
                BT.move_master(b)
            e.master_sink = b if usb_cards() else None

    # -- input
    def tick(self, now):
        self.scan(now)
        if self.fd < 0:
            return
        if getattr(self, "bdown", False) and not self.bturned and now - self.bt0 >= 0.6:
            self.bturned = True                     # 0.3.181: BROWSE held: back to the mix screen
            if self.app.mode == "lib":
                self.app.lib_key("tab")
        try:
            while True:
                b = os.read(self.fd, 256)
                if not b:
                    break
                self.buf += b
        except BlockingIOError:
            pass
        except OSError:
            self.close_midi()
            return
        msgs, self.buf, self.run = ctl_msgs(self.buf, self.run)
        for m in msgs:
            try:
                self.handle(now, *m)
            except Exception as ex:                # one bad message must never stop the mix
                print("ctl:", m, ex, file=sys.stderr, flush=True)
        for di, d in enumerate(self.app.decks):   # the jog let go: the bend ends
            if self.jog_t[di] and now - self.jog_t[di] > 0.08:
                self.jog_t[di] = 0.0
                if not d.nudge_sign:
                    d.nudge = 0.0
        if now - self.led_t > 1 / 15:
            self.led_t = now
            self.lights()

    def pop(self, text, secs=0.8):
        if time.monotonic() >= self.quiet:
            self.app.pop(text, secs)

    def handle(self, now, st, d1, d2):
        """0.3.190: setting up or testing: to that page only; a learned map first; else the DDJ-SB2's own"""
        if self.app.cl is not None:
            self.app.cl_midi(st, d1, d2)
            return
        if self.lmap is not None:
            self.learned(now, st, d1, d2)
        elif self.ddj:
            self.ddj_handle(now, st, d1, d2)

    def learned(self, now, st, d1, d2):
        """0.3.190: a learned control, sent on as the DDJ-SB2 message for its function.
        0.8.16: the channel is ignored, a button's polarity is kept, and a CC+32 is the low half
        of a 14-bit knob when the CC it belongs to is mapped."""
        kind = st & 0xF0
        if kind == 0x80:
            kind, d2 = 0x90, 0
        fid = self.lmap.get(cl_key(st, d1))
        lsb = False
        if fid is None and kind == 0xB0 and d1 >= 0x20:
            fid = self.lmap.get((kind, d1 - 0x20))
            lsb = fid is not None
        if fid is None:
            return
        _, _, fk, (ost, od1) = CL_BY_ID[fid]
        mode, inv = self.lprof[fid][2], self.lprof[fid][3]
        if fk == "b":
            on = d2 > 0 if kind == 0x90 else d2 >= 64
            if inv:
                on = not on
            if (ost & 0x0F) in (7, 8) and self.shift[(ost & 0x0F) - 7]:
                od1 |= 0x08                         # SHIFT + pad
            self.ddj_handle(now, ost, od1, 0x7F if on else 0)
        elif fk == "a":
            if kind == 0xE0:
                v = ((d2 << 7) | d1) / 16383.0
            elif lsb:
                v = ((self.msb14.get(fid, 0) << 7) | d2) / 16383.0
            else:
                self.msb14[fid] = d2                # the high half, if a low one follows
                v = d2 / 127.0
            n = round((1.0 - v if inv else v) * 16383)
            self.ddj_handle(now, ost, od1, n >> 7)
            self.ddj_handle(now, ost, od1 + 0x20, n & 0x7F)
        else:
            dl = d2 - 64 if mode == "r64" else (d2 if d2 < 64 else d2 - 128)
            dl = -dl if inv else dl
            if dl:
                self.ddj_handle(now, ost, od1, dl & 0x7F if od1 == 0x40 else max(1, min(127, 64 + dl)))

    def ddj_handle(self, now, st, d1, d2):
        app, kind, ch = self.app, st & 0xF0, st & 0x0F
        if kind == 0x80:
            kind, d2 = 0x90, 0
        if kind == 0x90:
            on = d2 > 0
            if ch in (0, 1):
                self.deck_button(ch, d1, on)
            elif ch == 6:
                self.mid_button(d1, on)
            elif ch in (7, 8) and on:
                self.pad(ch - 7, d1)
            elif ch in (4, 5) and (0x47 <= d1 <= 0x49 or 0x63 <= d1 <= 0x65):
                self.fx_button(ch - 4, (d1 - 0x47) % 0x1C + 1, on)
        elif kind == 0xB0 and ch in (4, 5) and d1 & 0xCF in (0x06, 0x00):    # 0.3.186: 06/26 the knob, 00/20 with SHIFT
            if d1 < 0x20:
                self.msb[(ch, d1)] = d2
            else:
                v = ((self.msb.get((ch, d1 - 0x20), 0) << 7) | d2) / 16383.0
                self.fx_knob(ch - 4, v, (d1 & 0x0F) == 0 or bool(d1 & 0x10) or self.shift[ch - 4])
        elif kind == 0xB0:
            if ch in (0, 1):
                d = app.decks[ch]
                if d1 in (0x21, 0x23):
                    self.jog(ch, d2 - 64, d1 == 0x23)
                elif d1 in CTL_14:
                    self.msb[(ch, d1)] = d2
                elif d1 - 0x20 in CTL_14:
                    v = ((self.msb.get((ch, d1 - 0x20), d2) << 7) | d2) / 16383.0
                    self.knob(ch, CTL_14[d1 - 0x20], v)
            elif ch == 6:
                if d1 in (0x17, 0x18, 0x1F):
                    self.msb[(6, d1)] = d2
                elif d1 in (0x37, 0x38, 0x3F):
                    v = ((self.msb.get((6, d1 - 0x20), d2) << 7) | d2) / 16383.0
                    if d1 == 0x3F:
                        if abs(v - 0.5) < 0.01:
                            v = 0.5
                        if abs(app.eng.xf - v) > 1e-4:
                            app.cancel_auto()
                            app.eng.xf = v
                            if time.monotonic() >= self.quiet:
                                app.xf_pop()
                    else:
                        self.knob(d1 - 0x37, "filt", v)
                elif d1 == 0x40:
                    self.browse(d2 if d2 < 64 else d2 - 128)
                elif d1 == 0x64:                    # 0.3.179: SHIFT + BROWSE turn: the master level
                    n = d2 if d2 < 64 else d2 - 128
                    for _ in range(min(4, abs(n))):
                        app.mvol_step(1 if n > 0 else -1)

    def deck_button(self, di, n, on):
        app = self.app
        d = app.decks[di]
        if n == 0x3F:
            self.shift[di] = on
        elif n == 0x35:
            self.touch[di] = on
            if not on and not d.nudge_sign:
                d.nudge = 0.0
        elif n == 0x0C:
            (app.cue_down if on else app.cue_up)(d)
        elif not on:
            return
        elif n == 0x0B:
            app.play(d)
        elif n == 0x58:
            app.do_sync(d)
        elif n == 0x54:
            if any(self.shift):                     # 0.3.180: SHIFT + CUE: the master in the phones
                app.toggle_cue_mst()
            else:
                app.toggle_cue_deck(di)
        elif n in CTL_PAD_MODES:
            m = CTL_PAD_MODES[n]
            self.pop(f"Pads {d.name}: {m}" + (" (not in ZeroJ)" if m == "SAMPLER" else ""), 1.0)

    def mid_button(self, n, on=True):
        app = self.app
        shift = any(self.shift)
        if n == 0x41:                               # BROWSE press: acts on release, unless turned (phones volume)
            if on:
                self.bdown, self.bturned, self.bt0 = True, False, time.monotonic()
                return
            was = getattr(self, "bdown", False) and not getattr(self, "bturned", False)
            self.bdown = False
            if not was:
                return
            if app.fxpick is not None:              # 0.3.188: the effect list: pick
                app.fxpick_key("enter")
            elif app.mode == "lib":
                app.go_up() if shift else app.lib_key("enter")
            elif app.mode == "mix":
                app.mode = "lib"
                app.list_dir()
        elif n in (0x46, 0x47) and on:              # LOAD A / B
            if app.mode == "lib":
                app.lib_key("z" if n == 0x46 else "c")
            else:
                self.pop("Turn BROWSE to pick a track", 1.2)

    def fx_button(self, di, kind, on=True):
        """0.3.182: FX1 / FX2 button 1-3 on deck A / B (0.3.183: the effect set in menu FX buttons); the one that is on: off
        0.3.188: one held and another pressed: the effect list for the held one"""
        app = self.app
        d = app.decks[di]
        held = self.__dict__.setdefault("fx_held", ({}, {}))[di]     # button -> (effect, control set) before it
        if not on:
            held.pop(kind, None)
            return
        if app.fxpick is not None:
            if kind in (1, 2):
                app.fxpick_key("enter" if kind == 1 else "esc")
            return
        if held and kind not in held:
            j = next(iter(held))                    # the button held first: its press is undone
            d.c.fx, d.c.fx_p_on = held[j]
            held.clear()
            app.fxpick_open(di, j - 1)
            return
        held[kind] = (d.c.fx, d.c.fx_p_on)
        kind = app.fx_buttons[kind - 1]
        if not d.loaded:
            self.pop(f"Deck {d.name}: load a track first", 1.0)
            return
        d.c.fx = 0 if d.c.fx == kind else kind
        d.c.fx_p_on = 0                         # 0.3.185: a new effect starts at its own control's default
        app.fx_last = di
        self.pop(f"Effect {d.name}: {FX_NAMES[d.c.fx] or 'off'}", 1.0)

    def fx_knob(self, di, v, shift=False):
        """0.3.182: the FX knob: the effect's volume from the bottom up (0.3.185); with SHIFT its own control"""
        d = self.app.decks[di]
        v = max(0.0, min(1.0, v))
        if not shift:
            v = max(0.0, (v - FX_DEAD) / (1 - FX_DEAD))     # 0.3.186: a dead spot at the bottom
            d.c.fx_k, d.c.fx_k_on = v, 1
            return
        d.c.fx_p, d.c.fx_p_on = v, 1
        if not d.c.fx_k_on:
            d.c.fx_k, d.c.fx_k_on = 1.0, 1      # the volume knob not reported yet: full
        if d.c.fx:
            self.pop(f"{FX_NAMES[d.c.fx]} {d.name}: {FX_CTRL[d.c.fx]} {round(v * 100)}%", 0.8)

    def browse(self, delta):
        app = self.app
        if getattr(self, "bdown", False):           # 0.3.180: push + turn: the phones volume
            self.bturned = True
            for _ in range(min(4, abs(delta))):
                app.pvol_step(1 if delta > 0 else -1)
            return
        if app.fxpick is not None:                  # 0.3.188: the effect list
            if delta:
                app.fxpick_key("down" if delta > 0 else "up", min(abs(delta), 8))
            return
        if app.mode == "mix":
            app.mode = "lib"
            app.list_dir()
            return
        if app.mode != "lib" or not delta:
            return
        k = "down" if delta > 0 else "up"
        for _ in range(min(abs(delta), 8)):
            app.lib_key(k)

    def pad(self, di, n):
        app = self.app
        d = app.decks[di]
        grp, shifted, j = n & 0x30, bool(n & 0x08), n & 0x03
        if grp == 0x00:
            app.hot_cue(d, j, clear=shifted)
        elif grp in (0x10, 0x20):
            if shifted:
                if j in (1, 2):
                    app.seek(d, -4 if j == 1 else 4)
            elif j in (0, 3):
                app.loop_toggle(d)
            else:
                app.loop_size(d, -1 if j == 1 else 1)
        else:
            self.pop("Sampler pads: not in ZeroJ", 1.0)

    def knob(self, di, what, v):
        app = self.app
        d = app.decks[di]
        if what == "tempo":
            if d.sync and di != app.eng.master:
                self.pop(f"SYNC on: tempo {d.name} follows the other deck", 1.0)
                return
            r = RANGES[app.range_i]
            want = (0.5 - v) * 2 * r                # Pioneer: the far end is minus
            if abs(want) < r * 0.004:
                want = 0.0
            if self.tset[di] is None or abs(d.tempo - self.tset[di]) > 1e-6:
                self.taken[di] = False              # changed elsewhere (keys, auto match): pick it up again
            if not self.taken[di]:
                p = self.tprev[di]
                if abs(want - d.tempo) <= max(0.05, r * 0.02) or (p is not None and (p - d.tempo) * (want - d.tempo) <= 0):
                    self.taken[di] = True
                else:
                    self.tprev[di] = want
                    self.pop(f"Tempo {d.name}: slider to {d.tempo:+.2f}% to pick it up", 1.0)
                    return
            self.tprev[di] = want
            app.set_tempo(d, want)
            self.tset[di] = d.tempo
            self.pop(app.adj_text(di, "tempo"))
            return
        if what == "gain":
            db = (v - 0.5) * 2 * GAIN_MAX
            db = 0.0 if abs(db) < 0.3 else round(db * 10) / 10
            MIX.deck_db[di] = db
            app.cfg["gains"][di] = db
            app.cfg_dirty = app.cfg_dirty or time.monotonic()
            self.pop(app.adj_text(di, "gain"))
            return
        if what == "filt":
            f = (v - 0.5) * 2
            d.filt = 0.0 if abs(f) < 0.04 else float(max(-1.0, min(1.0, f)))
            self.pop(app.adj_text(di, "filt"))
            return
        if what == "vol":
            d.vol = float(v)
            self.pop(app.adj_text(di, "vol"))
            return
        i = what                                    # EQ band
        d.kill[i] = False
        d.eq[i] = 0.5 if abs(v - 0.5) < 0.02 else float(v)
        self.pop(app.adj_text(di, "eq", i))

    def jog(self, di, delta, top):
        """the side ring bends a playing deck; the top, touched, bends harder; paused, either searches.
        SHIFT + jog skips whole beats (the mix stays in phase)"""
        app = self.app
        d = app.decks[di]
        if not d.loaded or not delta:
            return
        if self.shift[di]:
            self.seek_acc[di] += delta
            beats = int(self.seek_acc[di] / 12)
            if beats:
                self.seek_acc[di] -= beats * 12
                app.seek(d, beats)
            return
        if d.playing:
            k = 0.03 if top and self.touch[di] else 0.01
            d.nudge = float(max(-0.5, min(0.5, delta * k)))
            self.jog_t[di] = time.monotonic()
            return
        base = d.jump if d.c.jump_req else d.pos
        step = SR * (0.004 if top and self.touch[di] else 0.002)
        d.end = False
        d.jump = max(0.0, min(d.n - 1.0, base + delta * step))
        d.c.blip = BLIP

    # -- output
    def led(self, st, d1, on):
        if self.lmap is not None:                   # 0.3.190
            t = self.lled.get((st, d1))
            if t is None:
                return
            st, d1 = t
        elif not self.ddj:
            return
        v = 0x7F if on else 0
        if self.leds.get((st, d1)) != v:
            self.leds[(st, d1)] = v
            self.send(st, d1, v)

    def lights(self):
        for di, d in enumerate(self.app.decks):
            self.led(0x90 + di, 0x0B, d.playing)
            self.led(0x90 + di, 0x0C, d.loaded and (d.preview or not d.playing))
            self.led(0x90 + di, 0x58, d.sync)
            self.led(0x90 + di, 0x54, d.pfl)
            for j in range(3):                      # 0.3.182: the FX buttons show the effect
                self.led(0x94 + di, 0x47 + j, d.loaded and d.c.fx == self.app.fx_buttons[j])
            for j in range(4):
                lit = d.loaded and d.hot[j] is not None
                self.led(0x97 + di, j, lit)
                self.led(0x97 + di, 0x08 + j, lit)
            for g in (0x10, 0x20):
                self.led(0x97 + di, g, bool(d.loaded and d.loop))
                self.led(0x97 + di, g + 3, bool(d.loaded and d.loop))
            lv = int(max(0.0, min(1.0, float(d.level))) * 117) if d.playing or d.preview else 0
            if self.ddj and self.lmap is None and self.leds.get((0xB0 + di, 2)) != lv:
                self.leds[(0xB0 + di, 2)] = lv
                self.send(0xB0 + di, 2, lv)


class App:
    def __init__(self):
        self.cfg = self.load_cfg()
        self.decks = [Deck(0), Deck(1)]
        # Attach the already-loaded library so pump() can drain the C ring on the device.
        # On PC tests (unpatched library) this is None and push() is used instead.
        _rec_lib = LIB if hasattr(LIB, "djeng_rec_take") else None
        self.rec = mixrec.Recorder(rate=OSR, lib=_rec_lib)
        self.rec_wall = 0.0                      # 0.3.102: time.time() when the WAV opened
        self.eng = Engine(self.decks, self.rec)
        for d in self.decks:
            d.pfl = False                # headphones: no cue at start, the master off
        MIX.cue_mst = 0
        for _k, _d in (("pvol", 0.8), ("mvol", 0.4)):      # 0.8.18: a hand-edited value must not stop the start
            try:
                setattr(MIX, _k, min(1.0, max(0.0, float(self.cfg.get(_k, _d)))))
            except (TypeError, ValueError):
                setattr(MIX, _k, _d)
        self.btv, self.btv_acc = (None, None), 0.0   # 0.3.66: (Bluetooth sink, its volume %) for esc > BT volume
        try:
            self.btbuf = int(self.cfg.get("btbuf", 0)) % len(BT_BUF_LABELS)
        except (TypeError, ValueError):
            self.btbuf = 0                   # 0.3.68: esc > BT buffer, cfg index (Off by default)
        if not self.eng.test:
            self.btbuf_apply()               # 0.3.156: replaces a broken file of an earlier version
        sp = self.cfg.get("split", 0)
        self.eng.split = 2 if sp == 3 else sp if sp in (0, 1, 2) else 0    # 3: the removed speaker split
        self.spk = None
        if not self.eng.test:
            self.spk = SpeakerKeep(lambda: self.eng.spk_on or jack_in())   # 0.3.175: the jack needs the switch on too
            self.spk.start()
        self.quant = bool(self.cfg.get("quant", True))
        try:                                               # 0.8.18: a hand-edited value must not stop the start
            self.pstep_i = int(self.cfg.get("pstep", 0)) % len(PITCH_STEPS)
            self.range_i = int(self.cfg.get("trange", 0)) % len(RANGES)   # default ±8%
        except (TypeError, ValueError):
            self.pstep_i, self.range_i = 0, 0
        self.cfg_dirty = 0.0             # cue points changed: saved half a second later
        self.cfg["cfg_ver"] = CFG_VER
        for k in ("bt_adapter", "bt_speaker", "bt_speaker_name"):    # always there: threads only change them
            if not isinstance(self.cfg.get(k), str):
                self.cfg[k] = ""
        if not re.match(r"^(internal|usb)\d*$", self.cfg["bt_adapter"]):
            self.cfg["bt_adapter"] = ""      # 0.8.7: an old or hand-edited radio name is no preference
        BT.configure(adapter=self.cfg["bt_adapter"], speaker=self.cfg["bt_speaker"])
        self.seek_acc = [0.0, 0.0]
        # 0.3.32: a loaded track auto CUES (playhead on its cue, paused), never
        # auto plays. The old cfg "autoplay" is dropped: a restart restored both decks and played
        # them at once, unsynced.
        self.cfg.pop("autoplay", None)
        # 0.8.2: a launch-only request (CZDJ_AUTOPLAY=1) starts each restored deck playing. It is not
        # a saved setting: the next normal launch is back to cue-paused.
        self.autoplay = os.environ.get("CZDJ_AUTOPLAY", "0") == "1"
        self.popup_on = dict(self.cfg.get("popup_on") or {})
        if "popup_on" not in self.cfg:                 # migrate: the old master switch seeds every kind
            for _k in POPUP_KINDS:
                self.popup_on[_k] = bool(self.cfg.get("popups", False))
        self.pf_t = 0.0
        os.makedirs(CACHE, exist_ok=True)
        self.drops = DropLog(self.eng, os.path.join(CACHE, "dropouts.log"))
        self.drops.diag = getattr(LIB, "djeng_diag", None)
        # 0.8.2: one view only, Twin CDJ Wide (the split Twin screen is gone). The saved view is
        # ignored; the Wide colours were col2 on older builds, or col1 on a view2 cfg.
        self.view = 0
        try:                                                # 0.8.18: a hand-edited value must not stop the start
            self.zoom = int(self.cfg.get("zoom", 1)) % len(ZOOMS)
            self.wpal = int(self.cfg.get("wpal", 2)) % len(WAVE_PALS)   # 0.3.46: CDJ blue by default
            self.look = int(self.cfg.get("look", 0)) % len(LOOKS)   # 0.3.44: Pioneer (0) by default
            _c = self.cfg.get("col2", self.cfg.get("col1", 0)) if not self.cfg.get("view2")             else self.cfg.get("col1", 0)
            self.cols = [int(_c) % len(SCHEMES[0])]
        except (TypeError, ValueError):
            self.zoom, self.wpal, self.look, self.cols = 1, 2, 0, [0]
        set_wave_pal(self.wpal)
        self.set_colours()
        if self.cfg.get("comp") not in (*COMP_PRESETS, "Custom"):
            self.cfg["comp"] = "Off"
        if self.cfg.get("buffer") not in BUFFERS:
            self.cfg["buffer"] = "Safe"
        no_rt = self.eng.rt == 0
        if not self.cfg.get("buffer_user"):        # never chosen in the menu: follow real-time
            if no_rt and self.cfg["buffer"] == "Safe":
                self.cfg["buffer"], self.cfg["buffer_auto"] = "Max", True
            elif not no_rt and self.cfg.pop("buffer_auto", False):
                self.cfg["buffer"] = "Safe"
        self.comp_apply()
        if self.cfg.get("speaker") not in SPEAKERS:
            self.cfg["speaker"] = "Off"
        self.speaker_apply()
        self.cfg["geq_preset"] = geq_migrate(self.cfg)
        self.cfg["geq_on"] = bool(self.cfg.get("geq_on", True))
        self.geq_ui, self.geq_i, self.geq_flat_t = False, 0, 0.0
        self.geq_apply()
        self.syn = self.syn_load()                    # 0.7.0: lead synth settings and pattern
        self.syn_row, self.syn_step = 0, 0             # page focus: 0 steps, 1..7 a parameter
        self.syn_live, self.syn_live_key = {}, None
        self.syn_swallow = set()                       # live keys held when the page closed
        self.syn_pick, self.syn_pick_top = None, 0      # the lead tune list
        self.syn_follow = True                          # follow the playing page
        self.syn_live_oct = 60                         # live keys start at C4 for the lead
        self.syn_apply(dirty=False)
        am_migrate(self.cfg)                           # 0.3.134
        self.am_ui, self.am_i, self.am_step = None, 0, 0   # None, "list" or "edit"; preset and step shown
        self.am_del = (-1, 0.0)                        # d pressed once on this preset, at this time
        g = self.cfg.get("gains")                      # 0.3.124: each channel's gain, kept between sessions
        ok = isinstance(g, list) and len(g) == 2 and all(isinstance(v, (int, float)) for v in g)
        self.cfg["gains"] = [float(min(GAIN_MAX, max(-GAIN_MAX, v))) for v in g] if ok else [GAIN_DEF] * 2
        MIX.deck_db[0], MIX.deck_db[1] = self.cfg["gains"]
        self.btc = None                  # 0.3.86: esc > BT codec: (card id, current, choices) or a message
        self.btc_busy = False
        self.eng.set_buffer(BUFFERS[self.cfg["buffer"]])
        self.bt_on = bool(self.cfg.get("bt_on", False))  # esc > Bluetooth > On/Off, saved in the cfg
        self.rb_mode = R.normalize_mode(self.cfg.get("rb_cue", "memory"))
        self.rb_priority = self.cfg.get("rb_priority", "local")
        if self.rb_priority not in RB_PRIORITIES:
            self.rb_priority = "local"
        hm = self.cfg.get("hdmi_mode", HDMI_DEFAULT)
        self.hdmi_mode = hm if hm in HDMI_MODES else HDMI_DEFAULT   # esc > HDMI output; next launch
        a = self.cfg.get("audio") if isinstance(self.cfg.get("audio"), dict) else {}
        self.aud = {"master": bt_key(str(a.get("master") or "auto")),
                    "phones": bt_key(str(a.get("phones") or "auto")),
                    "names": {bt_key(str(k)): str(v) for k, v in (a.get("names") or {}).items()}}
        self.aud_devs, self.aud_busy, self.aud_t, self.aud_msg = [], False, -99.0, ""
        self.aud_moved = own_clash(self.aud["master"], self.aud["phones"])
        if self.aud_moved:                   # 0.3.156: a pair saved before 0.3.153
            self.aud["phones"] = "off"        # 0.8.7: no Auto to fall back to
        self.aud_migrate()                   # 0.8.7: an old Auto becomes the output in use, saved
        # seeded here: threads only change these keys, never add them while the settings are written
        if not isinstance(self.cfg.get("bt_radio"), dict):
            self.cfg["bt_radio"] = {}
        else:                                # 0.8.7: keep only explicit radio choices
            self.cfg["bt_radio"] = {k: v for k, v in self.cfg["bt_radio"].items()
                                    if k in ("master", "phones") and v in ("adaptor", "builtin")}
        if not isinstance(self.cfg.get("bt_pinned"), list):
            self.cfg["bt_pinned"] = []
        self.aud_ren, self.aud_due, self.aud_on = 0, 0.0, ""   # Rename's pick; when a change applies; the master's node
        self.jobs = Jobs()
        self.jobs.rate = self.net_rate
        self.jobs.hold = lambda: ((E_NO_ANALYSE and (self.rec.active or self.vid.saving or
                                                        self.rec_arm is not None)) or
                                  any(d.playing for d in getattr(self, "decks", ())))
        shot = os.environ.get("CZDJ_SHOT")
        if HIRES:
            self.screen = ShotScreen(shot) if shot else HdmiScreen()
        else:
            self.screen = ShotScreen(shot) if shot else FbScreen()
            if not shot:
                self.screen.start_motion()
        script = os.environ.get("CZDJ_SCRIPT")
        self.keys = ScriptKeys(script, self.screen) if script else EvKeys()
        # 0.8.33: keys are also read between the drawing steps of a frame, so a press waits for one
        # step (a few ms), not a whole frame (55-85 ms), before the deck reacts (CZDJ_MIDKEYS=0: off)
        self.midkeys = not script and os.environ.get("CZDJ_MIDKEYS", "1") != "0"
        self.keys.app = self
        self.ctl = Ctl(self)                 # 0.3.176: a DJ controller
        self.keys.wake = self.ctl            # its MIDI wakes the key wait
        self.splash(0.3)                 # 0.3.136
        self.down = {}                   # key -> press time
        self.search = {}                 # 0.3.75: held search key -> [press time, next step, dt not yet applied]
        self.used = set()                # held keys that took a -/+ (so their release is not a tap)
        self.loop_last = 0               # 0.3.120: the deck Del / 0 size when both loops run
        self.act = None                  # 0.3.65: [deck, what, band, time] F/X and the arrows adjust, until re-tapped
        self.fx_sel_held = set()                 # 0.3.135: Shift+5 / 6 presses taken
        self.fx_swp, self.fx_last = set(), 0     # 0.3.139: Del / 0 sweeping; the effect changed last
        self.phys = {}                           # 0.3.139: pressed key -> the name it acts as
        self.ffw = set()                         # 0.3.139: nudge keys pressed with Shift on a playing deck
        self.nfetch = {}                         # card path -> its running NAS copy
        stale_temps()
        self.name_key = None                     # Audio outputs > Rename: the output being named
        self.km_ui, self.km_i, self.km_wait = False, 0, False
        self.cl = None                           # 0.3.190: Set up / Test controller / Edit mapping page
        self.fx_keys = set()             # Del / 0 pressed while a control was active or its key is held
        self.tap_t = {}                  # key -> last tap time (double-tap: EQ kill, filter centre)
        self.mode = "mix"
        self.menu_i, self.help_i = 0, 0
        # 0.8.15: menu name -> the row last used there, kept in the cfg between sessions
        self.menu_mem = {k: v for k, v in (self.cfg.get("menu_pos") or {}).items()
                         if isinstance(k, str) and isinstance(v, int)} if isinstance(self.cfg.get("menu_pos"), dict) else {}
        self.pick_menu, self.pick = [], None   # 0.8.11: the one scrolling picker for every setting
        self.help_row = self.help_top = 0
        self.menu = MENU                 # or NETMENU / BTMENU (esc > Network / Bluetooth)
        self.edit = None                 # text entry in the network menu: [field, text]
        self.net_shares, self.net_msg, self.net_job = [], "", False
        self.toast_msg, self.toast_t = "", 0.0
        self.radio_ok, self.smbd = None, None     # which radios this user may pause (None: not asked yet)
        threading.Thread(target=self.radio_start, daemon=True).start()
        if no_rt:
            self.toast("No real-time priority: buffer " + self.cfg["buffer"], 4.0)
        self.confirm = None
        self.ask = None                  # 0.3.97 the confirm dialog: None, else 0 = NO, 1 = YES chosen
        self.ask_what = "reset"          # 0.8.7: "reset" (devices) or "fix" (Bluetooth audio)
        self.pw = None                   # 0.8.13: the masked sudo password dialog {buf, msg, busy}
        self.reset_t = 0.0               # when a reset was asked for, until the service has finished it
        self.reset_seen = 0.0            # when the service took the request
        self.head_t = 0.0                # 0.3.111 sound-fault watch: headset mode since,
        self.fix_last, self.fix_quiet = -1e9, 0.0      # last own reset, no action before
        self.key_last = 0.0
        self.vid = VidRec()
        self.vids = None                            # 0.8.19: the session encoder; vid_tick starts it while silent
        src = self.vid_source() if E_VIDEO_WARM else None
        if src is not None and VID_SESSION and VidSession.fits(src[1]):
            self.vids = VidSession(self.vid, src[0], src[1])
            self.vid.sess = self.vids
        self.popup = None                        # 0.3.101 finished / failed save dialog
        self.quit_ask = None                     # quit while saving / playing: None, 0 = keep open, 1 = quit
        self.fxpick = None                       # 0.3.188: the effect list: [deck, FX button, effect]
        self.rec_view = False                    # library > Recordings
        self.tags = {}                           # 0.3.114: key -> what to copy to the card
        self.card_copy = None                    # the CardCopy that runs
        self.copy_stop_t = 0.0
        self.rec_map = {}
        self.video_play = None                   # the external player, if any
        self._scroll_saved = False
        self.rename_from = None                  # the MixName editor's source base name
        try:                                     # 0.3.101 task D: a saved Record start mode
            self.rec_start_i = int(self.cfg.get("rec_start", 0)) % len(REC_STARTS)
        except (TypeError, ValueError):
            self.rec_start_i = 0
        try:                                     # 0.8.20: Record type and Record end
            self.rec_kind_i = int(self.cfg.get("rec_kind", 0)) % len(REC_KINDS)
            self.rec_end_i = int(self.cfg.get("rec_end", 0)) % len(REC_ENDS)
        except (TypeError, ValueError):
            self.rec_kind_i = self.rec_end_i = 0
        self.rec_end_seen = False                 # 0.8.20: a deck played out since last frame
        try:                                     # 0.3.183: the effect on each controller FX button
            self.cfg.pop("fx_buttons", None)     # 0.3.184: new defaults, new key
            fb = [int(v) for v in self.cfg.get("fx_btn", FXB_DEF)]
            assert len(fb) == 3 and all(1 <= v < len(FX_NAMES) for v in fb)
        except (TypeError, ValueError, AssertionError):
            fb = list(FXB_DEF)
        self.fx_buttons = fb
        self.rec_arm = None                      # None or {"kind", "mode", "at", "src", "warm", "t0", "shown"}
        self._bt_seen, self._bt_up_t, self._drop_n, self._drop_t = "", 0.0, 0, -1e9   # 0.8.36 BT settle
        self.xf_jumped = {}              # v / b -> press time of a Shift jump
        self.auto = None                 # auto mix in progress (a dict, see auto_mix)
        self.run = True
        self.frame_ms = self.show_ms = 0.0
        self.fd = FrameDbg() if os.environ.get("CZDJ_FRAMEDBG") else None   # fps/p95 tooling
        self.fps_n, self.fps_s, self.fps_late = [0, 0], [0.0, 0.0], 0  # 0.3.75: [idle, busy] frames / seconds
        # library
        self.dir = self.cfg.get("dir", MUSIC)
        self.vmap = {}                       # "From NAS": file name -> real path
        view = nas_view(self.dir)
        if view and view[1]:
            self.dir = os.path.join(view[2], view[0]) if view[0] else view[2]
        elif not os.path.isdir(self.dir) or not os.path.abspath(self.dir).startswith(os.path.abspath(MUSIC)):
            self.dir = MUSIC
        os.makedirs(MUSIC, exist_ok=True)
        self.sort_bpm = bool(self.cfg.get("sort_bpm", False))
        self.lib_scroll_acc = 0.0            # held library scroll: rows/s accumulator, not deck seek_acc
        self.browse_mode = int(self.cfg.get("browse", 0)) % len(MODES)   # 0 = native folder tree
        self.flat_entries = []               # [(label, "group"|False)] for the 16 px rows
        self.flat_by_key = {}                # label -> rbmeta.Entry (first wins)
        self.flat_rows = []                  # row-aligned entries; survives duplicate labels
        self.native_entries = []             # source listing used to rebuild flat views
        self.entries, self.sel, self.top = [], 0, 0
        n = self.cfg.setdefault("net", dict(NET_DEFAULT))
        for k, v in NET_DEFAULT.items():
            n.setdefault(k, v)
        self.net_last = None             # 0.3.53: the NAS folder a track was last loaded from (this session only)
        self.net_path = None             # browsing the NAS: the path in the share ("" = its top), else None
        self.net_list, self.net_err, self.net_busy = [], "", False
        self.net_info = {}               # name -> (size, mtime) in the NAS folder shown
        self.fetch = [None, None]        # per deck: (Fetch, local path) while a track is copied from the NAS
        self._reselect = None
        self._first = False              # 0.3.44: a folder just opened: put the cursor on its first item
        self.scan = None                 # esc > Network > Find NAS: {hosts, prog, sub, err, i, proc}
        # esc > Bluetooth: all reads/writes happen in daemon threads; the UI only reads this cache.
        self.bt = {"ui": "", "devs": [], "sel": BT.SPEAKER, "i": 0, "devbusy": False, "msg": "",
                   "scan": None, "job": None, "busy": False, "busy_route": False, "poll": 0.0,
                   "status": {"power": "", "controller": "", "mac": "", "name": "", "sink": "",
                              "paired": 0, "note": "", "err": ""},
                   "routed": "", "prev": ""}
        # 0.3.72 BT adaptor: the adaptors found (None: not read yet) and the one in use
        self.radio = {"list": None, "cur": "", "busy": False, "poll": 0.0, "msg": ""}
        self.usb = []                    # [(dev, label, size, mountpoint)] of the USB drives in
        self.usb_mp = {}                 # mount point -> (dev, label) of drives opened
        self.usb_t, self.usb_busy = -9.0, False
        self.rb, self.rb_root = None, None      # Rekordbox USB: mount point and its Contents/ root
        self.rb_off = set()                     # drives the DJ closed: don't auto-open them again
        self.rb_cues = None                     # rbcue.CueMap for the detected RB export
        self.ind_tag = "LINE"
        self.ind_wifi_on = False
        self.ind_lan_on = False
        self._ind_sink = ""
        self._ind_sink_t = 0.0
        self._ind_mon = None
        self._ind_mon_t = 0.0
        self._ind_mon_seen = False
        self._ind_mon_stop = threading.Event()
        threading.Thread(target=self._ind_loop, daemon=True, name="ind").start()
        self.usb_scan(True)
        if self.bt_on:                          # a saved On setting: find the sink in the background
            self.bt_status_start()
        self.splash(0.6)
        self.list_dir()
        if self.browse_mode:                 # 0.3.142: the first call listed the folder, this one the saved view
            self.list_dir()
        loops = self.cfg.get("loop")
        if isinstance(loops, list):
            for d, v in zip(self.decks, loops):
                if v in LOOP_SIZES:
                    d.loop_beats = v
        # Silent/scripted tests drive their own loads; a normal launch restores the
        # two decks from the previous session (local files/NAS cache only).
        if not (script or shot or os.environ.get("CZDJ_NULL")):
            row = self.cfg.get("lib_row")         # 0.8.29: back on the row the library was left on
            i = next((i for i, e in enumerate(self.entries) if e[0] == row and e[1] != "group"), None)
            if i is not None:
                self.sel = i
                self.lib_show()
            self.restore_last_tracks()
        if not os.path.exists(CFG) and not self.has_music():     # first run: show where music comes from
            self.mode = "lib"
        self.bg = self.make_bg()

    def splash(self, progress):
        """0.3.136: the start-up picture; a screen that cannot show it must not stop the start.
        0.8.26: the version counts up through the releases, one frame each, rings filling along"""
        try:
            vs = splash_versions()
            p0, i0 = getattr(self, "_splash_at", (0.0, -1))
            i1 = vs.index(splash_version(progress))
            for i in range(i0 + 1, i1 + 1):
                p = p0 + (progress - p0) * (i - i0) / (i1 - i0)
                self.screen.show(np.array(splash_frame(p, vs[i])))
            if i1 <= i0:
                self.screen.show(np.array(splash_frame(progress, vs[i1])))
            self._splash_at = (progress, max(i0, i1))
        except Exception as exc:
            print(f"splash: {exc!r}", file=sys.stderr, flush=True)

    # -- settings
    def load_cfg(self):
        try:
            with open(CFG) as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_cfg(self):
        last = []
        for d in self.decks:
            p = d.path or getattr(d, "pending", None)
            last.append(p if isinstance(p, str) and p else None)
        if os.environ.get("CZDJ_NULL"):                  # 0.3.174: a silent test never replaces the user's last tracks
            last = self.cfg.get("last_tracks", last)
        self.cfg.update(split=self.eng.split, pvol=round(MIX.pvol, 2), mvol=round(MIX.mvol, 2), quant=self.quant, trange=self.range_i, zoom=self.zoom, wpal=self.wpal, look=self.look, view=self.view, view2=True, col0=self.cols[0], col1=self.cols[0], dir=self.dir, lib_row=self.entries[self.sel][0] if 0 <= self.sel < len(self.entries) else None,
                        rb_cue=self.rb_mode, rb_priority=self.rb_priority, bt_on=self.bt_on,
                        btbuf=self.btbuf,
                        last_tracks=last, hdmi_mode=self.hdmi_mode, audio=self.aud, synth=self.syn,
                        loop=[d.loop_beats for d in self.decks], rec_start=self.rec_start_i, rec_kind=self.rec_kind_i, rec_end=self.rec_end_i, fx_btn=list(self.fx_buttons), sort_bpm=self.sort_bpm, browse=self.browse_mode, pstep=self.pstep_i)
        self.cfg.pop("range", None)
        self.cfg_dirty = 0.0
        _c0 = time.perf_counter()
        try:
            os.makedirs(os.path.dirname(CFG), exist_ok=True)
            with CFG_LK:                             # two writers must not interleave in the .tmp
                with open(CFG + ".tmp", "w") as f:
                    json.dump(dict(self.cfg), f)     # a copy: a worker may add a key meanwhile
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(CFG + ".tmp", CFG)
        except (OSError, RuntimeError):
            pass
        if getattr(self, "fd", None) is not None:
            self.fd.sync("save_cfg", time.perf_counter() - _c0)

    def track_cfg(self, d):
        return self.cfg.setdefault("tracks", {}).setdefault(d.key, {})

    def store_cues(self, d):
        if d.key:
            t = self.track_cfg(d)
            cue = d.cue / SR
            if "rb_cue" in t and abs(cue - t["rb_cue"]) > 1e-3:
                t.pop("rb_cue")                     # DJ moved the imported cue
            t["cue"] = cue
            t["grid0"], t["bpm"] = d.grid0, d.bpm
            self.cfg_dirty = self.cfg_dirty or time.monotonic()

    def debug(self):
        out = []
        for d in self.decks:
            if d.loaded:
                b = d.beat(d.pos)
                out.append(f"{d.name}: beat {b:8.3f} cue {d.beat(d.cue):8.3f} tempo {d.tempo:+.2f} trim {d.trim * 100:+.3f}% xf {self.eng.xf:.2f}")
        out.append(f"syn on={MIX.syn_on} play={MIX.syn_play} sync={MIX.syn_sync} step={MIX.syn_cur} "
                   f"peak={MIX.syn_peak:.3f} live={MIX.syn_live_on}:{MIX.syn_live_note}")
        rs = self.eng.ringstats()
        out.append(f"late {self.eng.m.late} worst {self.eng.worst * 1000:.0f} gap {self.eng.m.gap * 1000:.0f} "
                   f"ring {rs[0]}/{rs[1]} {rs[2]}/{rs[3]} pin {rs[4]}" +
                   (f" phones drop {rs[5]} fill {rs[8]} rate {rs[9]:+d}ppm adj {rs[7]}" if self.eng.phones is not None else ""))
        if len(out) == 3 and self.decks[1].sync:
            a, b = self.decks
            out.append(f"err {((b.beat(b.pos) - a.beat(a.pos) * b.sync_mult + 0.5) % 1 - 0.5) * 1000 * 60 / b.eff_bpm():+.1f} ms")
        if os.environ.get("CZDJ_BT_TEST"):     # silent scripted tests print this with 'say'
            b = self.bt
            job = b["job"]["what"] if b["job"] else "-"
            out.append(f"BT on={int(self.bt_on)} sub={int(self.menu is BTMENU)} ui={b['ui'] or '-'} "
                       f"scan={int(bool(b['scan']))} "
                       f"devs={len(b['devs'])} sel={b['sel'] or '-'} power={b['status'].get('power') or '-'} "
                       f"name={b['status'].get('name') or '-'} sink={b['status'].get('sink') or '-'} "
                       f"routed={b['routed'] or '-'} job={job} msg={b['msg'] or '-'}")
        if os.environ.get("CZDJ_AUD_TEST"):      # silent scripted tests print this with 'say'
            out.append(f"AUD master={self.aud['master']} phones={self.aud['phones']} on={self.aud_on or '-'} "
                       f"pref={self.eng.phones_pref!r} devs={len(self.aud_devs)} names={self.aud['names']} "
                       f"msg={self.aud_msg or '-'}")
        if os.environ.get("CZDJ_BT_TEST"):
            out.append(f"ADP cur={self.radio['cur'] or '-'} n={len(self.radio['list'] or [])} "
                       f"label={self.radio_label()} busy={int(self.radio['busy'])} msg={self.radio['msg'] or '-'} "
                       f"speaker={self.cfg['bt_speaker'] or '-'} adapter={self.cfg['bt_adapter'] or '-'}")
        if os.environ.get("CZDJ_NET_TEST"):
            out.append(f"NET host={self.net.get('host') or '-'} share={self.net.get('share') or '-'} "
                       f"mode={self.mode} sub={int(self.menu is NETMENU)} edit={self.edit[0] if self.edit else '-'} "
                       f"msg={self.net_msg or '-'}")
        if os.environ.get("CZDJ_HDMI_TEST"):     # silent scripted tests print this with 'say'
            out.append(f"HDMI mode={self.hdmi_mode} sub={int(self.menu is HDMI_MENU)} "
                       f"toast={self.toast_msg or '-'}")
        out.append(f"LOOK {LOOKS[self.look]} ({self.look}/{len(LOOKS)}) "
                   f"WAVE {WAVE_PALS[self.wpal][0]} ({self.wpal}/{len(WAVE_PALS)})")
        if self.mode == "lib":
            out.append(f"LIB sel={self.sel} top={self.top} n={len(self.entries)} "
                       f"row={self.entries[self.sel][0] if self.entries else ''}")
        return "  ".join(out)

    def toast(self, msg, secs=1.6):
        self.toast_msg, self.toast_t = msg, time.monotonic() + secs

    def pop(self, msg, secs=1.6):
        """0.3.139: a key's pop up. Off by default since 0.8.2; Display > Pop up types switches each
        kind, Display > Pop ups is the master switch. Warnings (toast) still show."""
        if not self.popup_on.get(popup_kind(msg), False):
            return
        self.toast(msg, secs)

    def radio_start(self):
        """in a thread at start: what may be paused here, then pause what the settings say"""
        self.smbd = RAD.smbd_state()
        self.radio_ok = RAD.available()
        RAD.apply(self.cfg)

    def radios_apply(self, name, kind):
        def job():
            if kind in RAD.apply(self.cfg):
                self.toast(f"Could not switch {name}", 3.0)
        threading.Thread(target=job, daemon=True).start()

    def radio_poll(self):
        """0.3.72: ask in a thread which Bluetooth adaptors there are and which one holds the speaker
        (every 15 s while the menu shows it)"""
        r, now = self.radio, time.monotonic()
        if r["busy"] or (r["poll"] and now - r["poll"] < 15):
            return
        r["poll"] = now

        def job():
            objs = BT.bluez()[0]
            ads = BT.adapters(objs)
            cur = BT.current(objs, ads)
            if not r["busy"]:
                r["list"], r["cur"] = ads, cur["key"] if cur else ""
        threading.Thread(target=job, daemon=True).start()

    def radio_label(self):
        """one short line for the hint: which radio is in use and which one is preferred"""
        r = self.radio
        if r["busy"]:
            return "changing\u2026"
        if r["list"] is None:
            return "\u2026"
        if not r["list"]:
            return "none found"
        a = next((x for x in r["list"] if x["key"] == r["cur"]), None)
        p = next((x for x in r["list"] if x["key"] == self.cfg.get("bt_adapter")), None)
        s = (a["label"] + " in use") if a else "none in use"
        if p and (not a or p["key"] != a["key"]):
            s += ", " + p["label"] + " preferred"
        return s + ("" if len(r["list"]) > 1 else " (only one)")

    def radio_power(self, kind):
        """the Internal / USB row: On/Off of that radio, * = the preferred one"""
        r = self.radio
        self.radio_poll()
        if r["list"] is None:
            return "\u2026"
        a = next((x for x in r["list"] if x["key"].startswith(kind)), None)
        if a is None:
            return "not found"
        return ("On" if a["powered"] else "Off") + (" *" if self.cfg.get("bt_adapter") == a["key"] else "")

    def radio_toggle(self, kind, prefer=False):
        """0.8.7: enter uses the Internal / USB radio (turning it on if needed), z/c turns it on or off.
        A radio turned on becomes preferred; turning the preferred one off moves it to another."""
        r = self.radio
        if r["busy"] or self.fix_busy or self.place_busy:
            self.toast("Busy: an adaptor change is running", 2.5)
            return
        r["busy"] = True
        run = self.bt_run or subprocess.run

        def job():
            try:
                objs, err = BT.bluez()
                ads = BT.adapters(objs)
                r["list"] = ads or r["list"]
                a = next((x for x in ads if x["key"].startswith(kind)), None)
                if a is None:
                    r["msg"] = ("Internal" if kind == "internal" else "USB") + " adaptor not found"
                    return
                if prefer:
                    on = a["powered"] or BT._set(a["path"], BT.ADAPTER_IF, "Powered", True)[0]
                    if not on:
                        r["msg"] = a["label"] + " will not power on"
                        return
                    self.cfg["bt_adapter"] = a["key"]
                    r["msg"] = a["label"] + " preferred"
                else:
                    on = not a["powered"]
                    ok, why = BT._set(a["path"], BT.ADAPTER_IF, "Powered", on)
                    if not ok:
                        r["msg"] = "could not turn " + a["label"] + (" on" if on else " off") + ": " + why[:16]
                        return
                    if on:
                        self.cfg["bt_adapter"] = a["key"]
                    elif self.cfg.get("bt_adapter") == a["key"]:
                        other = next((x for x in ads if x["key"] != a["key"] and x["powered"]), None)
                        self.cfg["bt_adapter"] = other["key"] if other else ""
                    r["msg"] = a["label"] + (" on" if on else " off")
                if on:                                  # one radio at a time, when it is safe
                    r["msg"] += self.radio_exclusive(a, ads, run)
                self.cfg_dirty = time.monotonic()
                r["list"], r["poll"] = None, 0.0       # read the new power state again
                self.bt["routed"] = ""
                self.bt_status_start(True)
                self.aud_refresh(True)
            except Exception as exc:             # a radio that vanished must not wedge the menu
                r["msg"] = "failed: " + str(exc)[:30]
            finally:
                r["busy"] = False
                self.toast("BT " + r["msg"], 3.0)
        threading.Thread(target=job, daemon=True).start()

    def radio_exclusive(self, a, ads, run):
        """After radio a was turned on: turn the other powered radios off. Not when the speaker is
        paired only there - that would lose it. Returns a message suffix."""
        others = [x for x in ads if x["key"] != a["key"] and x["powered"]]
        if not others:
            return ""
        mac = BT.SPEAKER or ""
        name = self.cfg.get("bt_speaker_name") or mac
        if name:
            want = "adaptor" if a["key"].startswith("usb") else "builtin"
            ad, _addr, devs = bt_look(name, want, run, mac=mac)
            if not (ad and any(p.get("Paired") and p.get("Adapter") == ad for p in devs.values())):
                return "; speaker not paired on " + a["label"] + ", other radio stays on"
        off = [x["label"] for x in others if BT._set(x["path"], BT.ADAPTER_IF, "Powered", False)[0]]
        return ("; " + ", ".join(off) + " off") if off else ""

    def use_speaker(self, mac, name):
        """remember the speaker picked in the app ("" = none)"""
        BT.configure(speaker=mac)
        self.cfg["bt_speaker"], self.cfg["bt_speaker_name"] = BT.SPEAKER, name
        self.cfg_dirty = self.cfg_dirty or time.monotonic()

    def has_music(self):
        """anything to play in the library folder (a file or a folder)?"""
        try:
            return any(not n.startswith(".") and (n.lower().endswith(A.EXTS) or
                       os.path.isdir(os.path.join(MUSIC, n))) for n in os.listdir(MUSIC))
        except OSError:
            return False

    def master_audible(self):
        """True only when a playing deck reaches the master (not a paused CUE preview or a cue-only deck)"""
        if MIX.mvol <= 0.01:
            return False
        xf = min(1.0, max(0.0, float(MIX.xf)))
        for k, d in enumerate(self.decks):
            if not d.playing or d.preview or d.vol <= 0.02 or all(d.kill):
                continue
            if k == 0:
                gx = 1.0 if xf <= 0.5 else math.cos((xf - 0.5) * math.pi)
            else:
                gx = 1.0 if xf >= 0.5 else math.cos((0.5 - xf) * math.pi)
            if gx > 0.02:                           # crossfaded all the way out: silent
                return True
        return False

    def rec_arm_cancel(self):
        a, self.rec_arm = self.rec_arm, None
        if a is None:
            return
        if a.get("warm"):                           # a pre-started MKV is not a finished file
            self.vid.cancel_warm()
        self.toast("Record cancelled: no files", 2.0)

    def bt_settle_left(self, now):
        """0.8.36: seconds until the Bluetooth speaker counts as settled (0 without one)"""
        sink = (self.bt["status"].get("sink") or "") if self.bt_on else ""
        if sink != self._bt_seen:
            self._bt_seen, self._bt_up_t = sink, now
        n = self.drops.total
        if n != self._drop_n:
            self._drop_n, self._drop_t = n, now
        if not sink or BT_SETTLE <= 0:
            return 0.0
        return max(0.0, self._bt_up_t + BT_SETTLE - now, self._drop_t + min(3.0, BT_SETTLE) - now)

    def rec_arm_left(self, a, now):
        """0.8.36: (seconds left, waiting for the speaker) of an armed timed start"""
        t = max(0.0, a["at"] - now) if a["mode"] != 1 else 0.0
        bt = self.bt_settle_left(now) if now - a["t0"] < BT_SETTLE_MAX else 0.0
        return max(t, bt), bt > t

    def rec_arm_start(self, kind, src=None, mode=None):
        mode = self.rec_start_i if mode is None else mode
        now = time.monotonic()
        arm = {"kind": kind, "mode": mode, "at": now + REC_START_DELAY[mode],
               "src": src, "warm": False, "t0": now, "shown": -1}
        if (kind == "video" and E_VIDEO_WARM and mode and src is not None
                and not (self.vids is not None and self.vids.ok)):   # 0.8.19: a primed encoder needs no pre-start
            try:
                self.vid.start(src[0], src[1], os.path.join(self.rec.out_dir, WARM_PREFIX), warm=True)
                arm["warm"] = True
            except OSError as exc:
                self.toast("Video warm-up: " + str(exc)[:32], 3.0)
                return
        self.rec_arm = arm
        if mode == 1:
            self.toast("REC PAUSE: waiting for play", 2.5)
        else:
            self.rec_arm_tick(arm, now)

    def rec_start_now(self, kind, src=None):
        """start from the UI thread; the recorder itself sets its real start time when the file opens"""
        r = self.rec.start()
        ok, msg = r if isinstance(r, tuple) else (bool(r), "")
        if not ok:
            self.toast("REC error: " + str(msg or "cannot start"), 2.5)
            if kind == "video" and getattr(self.vid, "warm_wait", False):
                self.vid.cancel_warm()
            return False
        self.rec_wall = time.time()                  # 0.3.102: the WAV's real start
        self.vid.wav_t0 = self.rec_wall
        if kind == "video":
            src = src or self.vid_source()
            if src is None:
                self.rec_toggle()
                if getattr(self.vid, "warm_wait", False):
                    self.vid.cancel_warm()
                self.toast("No screen to record", 2.5)
                return False
            try:
                if getattr(self.vid, "warm_wait", False):
                    self.vid.retarget(self.rec.path)   # trim this pre-roll in the mux
                else:
                    self.vid.start(src[0], src[1], str(self.rec.path))
            except OSError as exc:
                self.rec_toggle()
                if getattr(self.vid, "warm_wait", False):
                    self.vid.cancel_warm()
                self.toast(f"Video error: {exc}"[:50], 3.0)
                return False
            self.toast("REC \u25cf video", 2.0)
        else:
            self.toast("REC \u25cf " + str(self.rec.path or msg or "~/djmix"), 2.0)
        return True

    def recording_any(self):
        """0.8.20: a recording running or waiting to start"""
        return self.rec_arm is not None or self.rec.active or self.vid.active

    def rec_begin_ui(self):
        """0.8.20: Start recording / Shift+R: the Record type, with the Record start wait"""
        if self.recording_any():
            self.toast("Already recording: End recording stops it", 2.0)
            return
        if self.rec_kind_i == 0:
            self.vid_toggle()
        else:
            self.rec_toggle()

    def rec_end_ui(self, say=None):
        """0.8.20: End recording / Shift+R / auto end: stop and save, or cancel a wait"""
        if self.rec_arm is not None:
            self.rec_arm_cancel()
        elif self.vid.active:
            self.vid_stop(say)
        elif self.rec.active:
            self.rec_toggle()
        else:
            self.toast("Not recording", 1.5)

    def rec_auto_end(self):
        """0.8.20: Record end = auto: a deck reaching its track end while no deck plays ends the recording"""
        new, self.rec_end_seen = self.rec_end_seen, False
        if (new and self.rec_end_i == 1 and self.rec_arm is None and (self.rec.active or self.vid.active)
                and not any(d.playing or d.preview for d in self.decks)):
            if self.vid.active:
                self.rec_end_ui("Last track ended: saving video")
            else:
                self.rec_end_ui()

    def rec_check(self, now):
        """called on every UI frame: cheap reads only; arming never blocks the audio thread"""
        if getattr(self.rec, "stopped_itself", False) and not self.vid.active and not self.vid.saving:
            ok, msg = self.rec.stop()               # ends the C tap and closes the file
            self.toast("REC stopped: " + str(msg)[:40], 5.0)
        a = self.rec_arm
        if a is None:
            self.bt_settle_left(now)                # keeps the speaker's connect time and last dropout
            return
        if a["mode"] == 1 and not self.master_audible():
            return
        if self.rec_arm_tick(a, now) > 0:
            return
        self.rec_arm = None
        self.rec_start_now(a["kind"], a.get("src"))

    def rec_arm_tick(self, a, now):
        """0.8.36: the countdown toast, once a second; returns the seconds left"""
        left, bt = self.rec_arm_left(a, now)
        if left > 0:
            sec = math.ceil(left)
            if sec != a["shown"]:
                a["shown"] = sec
                self.toast(("REC IN %d s: speaker settling" if bt else "REC IN %d s") % sec, 1.5)
        return left

    def vid_source(self):
        """(framebuffer, size) to film: HDMI when in use, else the built-in panel"""
        v = os.environ.get("CZDJ_VIDFB")             # tests: "path,w,h"
        if v:
            p, w, h = v.split(",")
            return p, (int(w), int(h))
        sc = self.screen
        s = sc if hasattr(sc, "f") else getattr(sc, "s", None)
        return (s.f.name, (s.w, s.h)) if s is not None and hasattr(s, "f") else None

    def vid_toggle(self):
        """esc > Record video: screen + master; a second press cancels an armed start"""
        if self.rec_arm is not None:
            self.rec_arm_cancel()
            return
        if self.vid.active:
            self.vid_stop()
            return
        src = self.vid_source()
        if src is None:
            self.toast("No screen to record", 2.5)
            return
        if self.vid.saving:
            self.toast("Still saving the last recording", 2.5)
            return
        if disk_free(self.rec.out_dir) < VID_MIN_FREE:
            self.toast("Card nearly full: no video", 2.5)
            return
        if not self.rec.active and self.rec_start_i and not self.master_audible():
            self.rec_arm_start("video", src)
            return
        if not self.rec.active and self.bt_settle_left(time.monotonic()) > 0:   # 0.8.36
            self.rec_arm_start("video", src, mode=0)
            return
        if not self.rec.active:
            if not self.rec_start_now("mix"):
                return
        try:
            if getattr(self.vid, "warm_wait", False):
                self.vid.retarget(self.rec.path)
            else:
                self.vid.start(src[0], src[1], str(self.rec.path))
        except OSError as exc:
            if self.rec.active:
                self.rec_toggle()
            if getattr(self.vid, "warm_wait", False):
                self.vid.cancel_warm()
            self.toast(f"Video error: {exc}"[:50], 3.0)
            return
        self.toast("REC \u25cf video", 2.0)

    def vid_stop(self, say=None):
        self.rec.pump()                              # from here the thread owns the recorder
        self.vid.said = say or "No video made: WAV kept"
        try:
            self.vid.stop(self.rec.stop)
        except (OSError, RuntimeError):
            pass
        self.toast(say or "Saving video...", 3.0)

    def vid_tick(self):
        """once a second"""
        v = self.vid
        s = self.vids
        if s is not None and s.th is None and not self.master_audible():
            s.start()                               # 0.8.19: its memory is taken while nothing plays
        if v.active and not v.warm_wait:
            if v.se is not None:                    # 0.8.19: no -progress from the session encoder: count its frames
                v.cap_s = max(v.cap_s, v.se.n / VID_FPS)
                v.bump(12, 32, v.cap_s / max(0.2, v.dur))
            if v.died():
                self.vid_stop("Video capture failed")
            elif not self.rec.active:
                self.vid_stop("Recording stopped: saving video")
            elif disk_free(self.rec.out_dir) < VID_MIN_FREE:
                self.vid_stop("Card nearly full: video stopped")
        elif v.fin is not None:
            if not v.fin.is_alive():
                v.fin = None
                if v.mux is None:
                    self.toast(v.said, 3.0)
                    self.popup = ("fail", v.said, "WAV kept")   # no MKV: nothing was joined
        elif v.mux is not None and v.mux.poll() is not None:
            rc, v.mux = v.mux.returncode, None
            ok = rc == 0 and os.path.isfile(v.out) and os.path.getsize(v.out) > 0
            if ok:
                v.done = True                       # the only place that may claim 100
                base = os.path.splitext(os.path.basename(v.out))[0]
                self.popup = ("ok", base, mmss(v.dur), os.path.dirname(v.out))
                self.toast("Saved " + os.path.basename(v.out), 4.0)
            else:
                kept = "WAV kept" + (" + %s kept" % ("H264" if v.video.endswith(".h264") else "MKV")
                                     if os.path.isfile(v.video) else "")   # 0.8.19: the session encoder leaves a .h264
                self.popup = ("fail", "Video join failed", kept)
                self.toast("Video join failed: files kept", 4.0)
            if self.rec_view or self.mode == "lib":
                self.list_dir()

    def video_play_selected(self, name):
        self.toast("Video playback is off for now", 2.5)      # 0.3.172
        return
        e = self.rec_map.get(name) or {}
        mp4 = e.get("mp4")
        if not mp4:
            self.toast("No video for this mix", 2.5)
            return
        if any(d.playing for d in self.decks):
            self.toast("Stop the decks before video", 2.5)
            return
        if self.vid.saving:
            self.toast("Still saving the last recording", 2.5)
            return
        self.play_video(mp4)

    def play_video(self, path):
        tool_s = os.environ.get(VIDEO_TOOL_ENV, "")
        tool = tool_s.split("|") if tool_s else ["ffmpeg"]
        src = self.vid_source()
        fb = os.environ.get("CZDJ_VIDEOFB") or (src[0] if src else "/dev/fb0")
        size = src[1] if src else VIDEO_FB_SIZE.get(os.path.basename(fb), (320, 170))
        null = bool(os.environ.get("CZDJ_NULL"))
        sink = getattr(self.eng, "master_sink", None) or self.aud_on or None
        self.screen_suspend()
        try:
            p = VideoPlay(path, tool, fb, size, sink, null, tool_cmd("ffprobe"))
            p.start()
        except OSError as exc:
            self.screen_resume()
            self.toast("Video player: " + str(exc)[:36], 3.0)
            return
        self.video_play = p
        self.mode = "mix"
        self.toast("Video: esc stop, space pause", 2.5)

    def video_stop(self):
        p, self.video_play = self.video_play, None
        if p is not None:
            bad = p.failed()                        # 0.3.102: a real error, not esc/quit
            p.stop()
            self.screen_resume()
            if bad:
                self.toast("Video player failed", 3.0)

    def screen_suspend(self):
        """the external player owns the framebuffer; the scroller must let go of it too"""
        pm = getattr(self.screen, "motion", None)
        if pm is not None:
            pm.stop()
            self.screen.motion = None
            self._motion_saved = True
        sc = getattr(self.screen, "scroll", None)
        if sc is not None:
            try:
                sc.stop()
            except Exception:
                pass
            self.screen.scroll = None
            self._scroll_saved = True
        out = getattr(self.screen, "out", None)
        if out is not None:
            out.sync()

    _motion_saved = False

    def screen_resume(self):
        if self._motion_saved:
            self.screen.view = None
            self.screen.start_motion()
            self._motion_saved = False
        out = getattr(self.screen, "out", None)
        if out is not None:
            out.reset()
        panel = getattr(self.screen, "panel", None)
        if panel is not None:
            panel.view = None
        if self._scroll_saved and getattr(self.screen, "f", None) is not None:
            try:
                self.screen.scroll = Scroller(self.screen.out, self.screen.f.fileno(),
                                              self.screen.fbarr.ctypes.data, self.screen.stride // 2,
                                              self.screen.ox, self.screen.oy, self.screen.cw, self.screen.ch,
                                              getattr(self.screen, "panel", None))
            except (OSError, AttributeError):
                pass
            self._scroll_saved = False

    def ask_key(self, k):
        if k in ("left", "up", "z", "f"):
            self.ask = 0
        elif k in ("right", "down", "c", "x"):
            self.ask = 1
        elif k in ("esc", "tab", "backspace", "n"):
            self.ask = None
        elif k in ("enter", "space", "y"):
            yes, self.ask = k == "y" or self.ask == 1, None
            if yes:
                (self.bt_fix if self.ask_what == "fix" else self.reset_devices)()

    def reset_devices(self):
        """power Bluetooth off and on and reconnect the speaker (all that needs no admin rights)"""
        if self.cfg.get(*RADIOS["Bluetooth while DJ"]):
            self.toast("Bluetooth is off while DJ runs", 3.0)
            return False
        if self.place_busy or self.reset_busy or self.fix_busy:
            self.toast("Busy: an adaptor change is running", 3.0)
            return False
        mac = self.cfg.get("bt_speaker", "")
        wants = self.place_wants()
        run = self.bt_run or subprocess.run
        self.reset_busy = True
        self.toast("Restarting Bluetooth...", 4.0)

        def job():
            try:
                chosen = {n: bt_macs(n, run) for n, _ in wants}
                covered = any(mac.upper() in m for m in chosen.values())    # connected on its radio below
                ok, msg = RAD.reset_bt("" if covered else mac)
                for name, want in wants if ok else ():
                    if not chosen[name] & self.bt_held:
                        done, said = bt_place(name, want, run)
                        if not done:
                            msg = said
                self.toast(msg[:50], 3.0)
            finally:
                self.reset_busy = False
                self.bt["routed"], self.aud_due = "", time.monotonic() + 0.8
        threading.Thread(target=job, daemon=True).start()
        return True

    def reset_check(self, now):
        """(the root edition waited for its service here)"""

    def bt_fix(self):
        """0.8.7: the Bluetooth audio repair, also in the Cleanup app: BlueALSA off (it grabs the
        A2DP transport and WirePlumber never makes a sink), every paired device unblocked,
        WirePlumber restarted, then the chosen output and the speaker reconnect are applied again."""
        if self.fix_busy or self.place_busy or self.reset_busy:
            self.toast("Busy: an adaptor change is running", 3.0)
            return False
        if self.cfg.get(*RADIOS["Bluetooth while DJ"]):
            self.toast("Bluetooth is off while DJ runs", 3.0)
            return False
        self.fix_busy = True
        self.toast("Fixing Bluetooth audio\u2026", 5.0)
        run = self.bt_run or subprocess.run

        def job():
            said = []
            try:
                # No password is ever handled: sudo only runs if it needs none (a terminal prompt
                # would hang the app). The rest of the repair needs no admin rights.
                r = run(["sudo", "-n", "systemctl", "stop", "bluealsa", "bluealsa-aplay"],
                        capture_output=True, text=True, timeout=60)
                out = ((getattr(r, "stderr", "") or "") + "\n" + (getattr(r, "stdout", "") or "")).strip()
                if r.returncode == 0:
                    said.append("BlueALSA off")
                elif "password" in out.lower() or "terminal is required" in out.lower():
                    said.append("BlueALSA: password")
                    if self.pw is None:          # the dialog opens over the menu
                        self.pw = {"buf": "", "msg": "", "busy": False}
                else:
                    said.append("BlueALSA: " + (out.splitlines()[-1][:24] if out else "failed"))
                n = 0
                objs, _err = BT.bluez()
                for path, ifs in objs.items():
                    p = ifs.get(BT.DEVICE_IF) or {}
                    if p.get("Paired") and p.get("Blocked") and bt_set(run, path, "Blocked", False):
                        n += 1
                said.append(f"{n} unblocked")
                r = run(["systemctl", "--user", "restart", "wireplumber"], capture_output=True, text=True,
                        timeout=30)
                said.append("WirePlumber restarted" if r.returncode == 0 else "WirePlumber failed")
                objs, _err = BT.bluez()          # a radio BlueZ left powered off is powered again
                on = sum(1 for a in BT.adapters(objs)
                         if not a["powered"] and bt_set(run, a["path"], "Powered", True, BT.ADAPTER_IF))
                if on:
                    said.append(f"{on} radio on")
                self.radio["list"], self.radio["poll"] = None, 0.0    # the menu reads them again
                names = {v[3:] for v in (self.aud["master"], self.aud["phones"]) if v.startswith("bt:")}
                if names and bt_reconnect(sorted(names), run=run):
                    said.append("speaker reconnected")
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                said.append("failed: " + str(exc)[:24])
            finally:
                self.fix_busy = False
                self.bt["routed"], self.bt["prev"] = "", ""
                self.bt_born, self.bt_next = None, 3.0       # reconnect the speaker soon
                self.aud_due = time.monotonic() + 5.0        # and put the master back on its output
                self.bt_status_start(True)
                self.toast("BT fix: " + ", ".join(said)[:60], 6.0)
        threading.Thread(target=job, daemon=True).start()
        return True

    def pw_key(self, k):
        """0.8.13: the masked sudo password for the BlueALSA stop. It goes to sudo's stdin only."""
        p = self.pw
        if p is None or p["busy"]:
            return
        if k in ("esc", "tab"):
            self.pw = None
            self.toast("BlueALSA skipped", 2.0)
        elif k == "backspace":
            p["buf"], p["msg"] = p["buf"][:-1], ""
        elif k in ("enter", "kpenter"):
            if not p["buf"]:
                p["msg"] = "password required"
                return
            pw, p["buf"], p["busy"] = p["buf"], "", True
            self.bt_fix_root(pw)
        elif k in CHARS and len(p["buf"]) < 64:
            p["buf"] += CHARS[k]["leftshift" in self.down or "rightshift" in self.down]
            p["msg"] = ""

    def bt_fix_root(self, password):
        """0.8.13: stop BlueALSA with the password just typed, then restart the sound service again"""
        def job():
            p = self.pw
            try:
                r = subprocess.run(["sudo", "-S", "-p", "", "systemctl", "stop", "bluealsa", "bluealsa-aplay"],
                                   input=password + "\n", capture_output=True, text=True, timeout=60)
                out = ((r.stderr or "") + "\n" + (r.stdout or "")).strip()
                if r.returncode != 0:
                    wrong = any(s in out.lower() for s in ("incorrect password", "sorry, try again",
                                                          "no password was provided"))
                    if p is not None:
                        p.update(buf="", busy=False,
                                 msg="wrong password" if wrong else (out.splitlines()[-1][:32] if out else "failed"))
                    return
                self.pw = None
                subprocess.run(["systemctl", "--user", "restart", "wireplumber"], capture_output=True, timeout=30)
                self.bt["routed"], self.bt["prev"] = "", ""
                self.bt_born, self.bt_next = None, 3.0
                self.aud_due = time.monotonic() + 5.0
                self.bt_status_start(True)
                self.toast("BlueALSA off: Bluetooth audio repaired", 3.0)
            except (OSError, subprocess.SubprocessError) as exc:
                if p is not None:
                    p.update(buf="", busy=False, msg=str(exc)[:32])
        threading.Thread(target=job, daemon=True).start()

    def fault_check(self, now):
        """0.3.111, once a second: act on a sound fault that does not clear by itself"""
        if os.environ.get("CZDJ_AUTOFIX") == "0":
            return
        if self.bt_on and self.bt.get("headset"):
            self.head_t = self.head_t or now
        else:
            self.head_t = 0.0
        head = bool(self.head_t) and now - self.head_t >= 15.0
        if not (head or self.drops.storm >= 3) or self.reset_t or now < self.fix_quiet:
            return
        why = "speaker in headset mode" if head else "constant underruns"
        busy = (any(d.playing or d.partial for d in self.decks) or self.rec.active or self.rec_arm is not None
                or self.vid.active or self.vid.saving or self.ask is not None or self.popup is not None
                or self.mode == "menu" or now - self.key_last < 20.0)
        if not busy and now - self.fix_last > 600.0:
            self.fix_last, self.fix_quiet = now, now + 90.0
            self.drops.storm, self.head_t = 0, 0.0
            self.drops.write(f"sound fault ({why}): resetting devices")
            if self.reset_devices():
                self.toast("Sound fault: resetting devices", 6.0)
        else:
            self.fix_quiet = now + 30.0
            self.drops.write(f"sound fault ({why}): told the user")
            self.toast("SOUND FAULT: esc > Outputs > Reset devices", 8.0)

    def rec_toggle(self):
        """esc > Record mix: start/stop the WAV; a second press cancels an armed start"""
        if self.rec_arm is not None:
            self.rec_arm_cancel()
            return
        if self.vid.active:                          # the video needs the sound: both stop together
            self.vid_stop()
            return
        if self.vid.saving:
            self.toast("Still saving the last recording", 2.5)
            return
        if self.rec.active:
            r = self.rec.toggle()                    # core returns (ok, msg) or a bool
            ok, msg = r if isinstance(r, tuple) else (bool(r), "")
            self.toast("REC error: " + str(msg or "cannot stop") if not ok else
                       "Saved " + str(self.rec.path or msg or "~/djmix"), 2.5)
            return
        if self.rec_start_i and not self.master_audible():
            self.rec_arm_start("mix")
            return
        if self.bt_settle_left(time.monotonic()) > 0:   # 0.8.36: a new speaker link settles first
            self.rec_arm_start("mix", mode=0)
            return
        self.rec_start_now("mix")

    # -- library
    @property
    def net(self):
        return self.cfg["net"]

    def net_ready(self):
        return bool(self.net.get("host") and self.net.get("share"))

    def path_of(self, name):
        """the local file of a library entry (a NAS track: its copy on the card, there or not)"""
        if self.rec_view:
            e = self.rec_map.get(name) or {}
            return e.get("wav") or e.get("mp4") or os.path.join(self.rec.out_dir, name)
        if self.net_path is None:
            return self.vmap.get(name) or os.path.join(self.dir, name)
        rp = (self.net_path + "/" + name).strip("/")
        try:
            p = N.local_path(CACHE, self.net["host"], self.net["share"], rp)
        except N.Unsafe:                               # "..": not a track
            return ""
        if self.net.get("mode") == "ram" or os.path.exists(p):
            return p                                   # RAM only, or a copy made before 0.3.36 (keeps its cues)
        # 0.3.36: copies are kept for good in the library (MUSIC/From NAS/<NAS path>), never pruned,
        # and play from there without the network
        return os.path.join(MUSIC, NAS_KEEP, *rp.split("/"))

    def safe_last_path(self, p):
        """only reload local library/NAS-cache files; never a USB/NAS mount or user-supplied path"""
        if not isinstance(p, str) or not p or not os.path.isfile(p):
            return None
        p = os.path.realpath(p)
        for root in (MUSIC, CACHE):
            root = os.path.realpath(root)
            try:
                if os.path.commonpath((root, p)) == root:
                    return p
            except ValueError:
                pass
        return None

    def restore_last_tracks(self):
        saved = self.cfg.get("last_tracks")
        if not isinstance(saved, list):
            return
        reloaded = False
        for di, p in enumerate(saved[:2]):
            safe = self.safe_last_path(p)
            if safe:
                self.load_to(di, safe, force=True)
                reloaded = True
        if reloaded:
            self.toast("Reloaded last tracks", 1.2)

    def net_open(self, path, start=False):
        """show a NAS folder: listed in a thread (the network can be slow); start: the configured first
        folder, which falls back to the share's top if it can't be listed"""
        self.net_path, self.net_list, self.net_err, self.net_busy = path, [], "", True
        self.flat_entries, self.flat_rows, self.flat_by_key = [], [], []
        self.entries, self.sel, self.top = [("..", True)], 0, 0
        self.first_item()
        host, share = self.net["host"], self.net["share"]

        def job():
            lst, err = N.listdir(host, share, path, A.EXTS)
            if self.net_path != path:
                return
            if start and path and lst is None:
                return self.net_open("")
            self.net_list, self.net_err, self.net_busy = lst or [], err, False
            self.list_dir()
        threading.Thread(target=job, daemon=True).start()

    def usb_scan(self, wait=False):
        """look for USB drives (lsblk); a Rekordbox export opens itself at Contents/"""
        self.usb_t = time.monotonic()

        def job():
            global _rb_index, _rb_root, _flat
            u = U.drives()
            if not wait:
                for dev, _, _, mp in u:
                    if not mp:
                        U.mount(dev)             # an unmounted drive can still be a Rekordbox export
                u = U.drives()
            mps = {mp for _, _, _, mp in u if mp}
            self.rb_off.intersection_update(mps)
            rb = next(((dev, mp) for dev, _, _, mp in u
                       if mp and mp not in self.rb_off and U.rekordbox(mp)), None)
            if rb:
                mp, err = U.mount(rb[0])         # mount it (read-only where the system allows)
                if not mp:
                    self.toast("USB: " + err, 2.5)
                    rb = None
            old = self.rb
            if rb and self.rb != mp:
                self.rb, self.rb_root = mp, os.path.join(mp, "Contents")
                _rb_index, _rb_root, _flat = None, self.rb_root, None
                if rbmeta:
                    def build_meta(root=mp):
                        global _rb_index
                        idx = rbmeta.scan(root)          # ~1 MB read, one pass, read-only
                        if self.rb == root:              # stick still mounted
                            _rb_index = idx
                            self.toast(f"RB library: {len(idx.tracks)} tracks", 1.5)
                            self.build_flat()
                            self.list_dir()          # refresh the visible rows now
                    threading.Thread(target=build_meta, daemon=True).start()

                def scan_cues(m=mp):                     # bounded, read-only; no UI stall
                    self.rb_cues = R.scan(m)
                threading.Thread(target=scan_cues, daemon=True).start()
                if self.net_path is None:
                    self.dir, self.sel, self.top = self.rb_root, 0, 0
                    self.mode = "lib"
                    self.first_item()
                    self.list_dir()
                    self.toast("Rekordbox USB \u25b8 Contents", 2.0)
            elif not rb and old:
                if self.in_rb():
                    self.dir, self.sel, self.top = MUSIC, 0, 0
                self.rb = self.rb_root = None
                self.rb_cues = None
                _rb_index = _rb_root = None
                self.flat_entries, self.flat_rows, self.flat_by_key = [], [], []
                self.list_dir()
            if u != self.usb:
                self.usb = u
                if not wait and self.net_path is None and self.at_top() and not self.rb:
                    cur = self.entries[self.sel][0] if self.entries else None
                    self.list_dir()
                    self.sel = next((i for i, e in enumerate(self.entries) if e[0] == cur), self.sel)
            self.usb_busy = False

        def run():
            try:
                job()
            finally:
                self.usb_busy = False       # an error in the scan must not switch the hotplug look off
        if wait:
            run()
        elif not self.usb_busy:
            self.usb_busy = True
            threading.Thread(target=run, daemon=True).start()

    def usb_open(self, dev):
        lab = next((x[1] for x in self.usb if x[0] == dev), dev)
        self.toast(f"Opening USB {lab}\u2026", 3)

        def job():
            mp, err = U.mount(dev)
            if not mp and "authori" in err.lower():
                self.popup = ("usb", dev)
                self.toast_t = 0
                return
            if not mp:
                self.toast("USB: " + err, 2.5)
                return
            self.usb_mp[mp] = (dev, lab)
            if self.net_path is None and self.at_top() and self.mode == "lib":
                self.flat_entries, self.flat_rows, self.flat_by_key = [], [], []
                self.dir, self.sel, self.top = mp, 0, 0
                self.first_item()
                self.list_dir()
                self.toast_t = 0
        threading.Thread(target=job, daemon=True).start()

    def at_top(self):
        return os.path.abspath(self.dir) == os.path.abspath(MUSIC)

    def in_rb(self, path=None):
        """is path (default: where we are browsing) inside the Rekordbox USB's Contents/?"""
        if not self.rb_root:
            return False
        root = os.path.abspath(self.rb_root)
        p = os.path.abspath(path or self.dir)
        return p == root or p.startswith(root + os.sep)

    def build_flat(self):
        """Capped mixed-source list for ARTIST/BPM/DATE/TITLE; FOLDER stays native."""
        if not rbmeta or not self.browse_mode:
            self.flat_entries, self.flat_by_key, self.flat_rows = [], {}, []
            return
        mode = MODES[self.browse_mode].lower()
        src = []
        base = self.native_entries or self.entries
        for n, isdir in base:                          # the current local/NAS listing, already known
            if isdir or isdir in ("net", "usb") or n in ("..", "NAS"):
                continue
            p = self.path_of(n)
            t = _tags.get(p) if _tags else None
            src.append(rbmeta.make_entry(
                "local:" + p, p, "LOCAL",
                t.title if t else "", t.artist if t else "",
                t.bpm if t else 0.0, t.date if t else "",
                folder=self.dir, label=n))
        if _rb_index is not None and self.in_rb():     # whole USB, from export.pdb
            for m in _rb_index.tracks:
                e = rbmeta.entry_from_meta(m)
                src.append(rbmeta.make_entry(
                    e.key, os.path.join(self.rb_root, e.path), "USB",
                    e.title, e.artist, _rb_index.bpm_for(m), e.date, e.seconds,
                    folder=e.folder))
        if self.net_path is not None:                  # current NAS folder only
            for n, isdir, sz, mt in self.net_list:
                if isdir:
                    continue
                src.append(rbmeta.make_entry(
                    f"nas:{self.net['host']}/{self.net['share']}/{self.net_path}/{n}",
                    n, "NAS", os.path.splitext(n)[0], "", 0.0, "",
                    size=sz, folder=self.net_path or ".", label=n))
        flat, rows, by = [], [], {}
        for kind, label, e in rbmeta.iter_grouped(src, mode, bpm_bucket=5, max_tracks=600):
            flat.append((label, "group" if kind == "group" else False))
            rows.append(None if kind == "group" else e)
            if e is not None:
                by.setdefault(label, e)
        self.flat_entries, self.flat_rows, self.flat_by_key = flat, rows, by

    def list_dir(self):
        self._list_dir()
        if self.dir != self.cfg.get("dir"):     # 0.3.142: the folder is saved too
            self.cfg_dirty = self.cfg_dirty or time.monotonic()
        if self._first and not (self.net_path is not None and self.net_busy):
            self._first = False
            self.sel = next((i for i, e in enumerate(self.entries) if e[0] != ".." and e[1] != "group"), 0)
            self.top = 0
            self.lib_show()

    def first_item(self):
        """the next list_dir puts the cursor on the folder's first item (past "..")"""
        self._first = True

    def _list_dir(self):
        if self.rec_view:
            self.rec_map = recording_files(self.rec.out_dir)
            fl = sorted(self.rec_map, key=lambda n: -self.rec_map[n]["mtime"])
            self.vmap = {}
            self.entries = [("..", True)] + [(n, False) for n in fl]
            self.sel = min(self.sel, max(0, len(self.entries) - 1))
            self.native_entries = list(self.entries)
            self.flat_entries = []
            return
        if self.browse_mode and self.flat_entries:
            self.entries = list(self.flat_entries)
            self.sel = min(self.sel, max(0, len(self.entries) - 1))
            self.top = min(self.top, max(0, len(self.entries) - 8))
            return
        if self.net_path is not None:
            self.net_info = {e[0]: (e[2], e[3]) for e in self.net_list}
            for n, d, sz, mt in self.net_list:
                if not d:
                    A.NET[self.path_of(n)] = (sz, mt)
            e = [("..", True)] + [(n, True) for n, d, _, _ in self.net_list if d]
            fl = [(n, False) for n, d, _, _ in self.net_list if not d]
            if self.sort_bpm:
                def bk(x):
                    m = track_meta(self.path_of(x[0]))
                    return m[2] if m else 999.0
                fl.sort(key=bk)
            self.entries = e + fl
            self.sel = min(self.sel, max(0, len(self.entries) - 1))
            self.native_entries = list(self.entries)
            if self.browse_mode:
                self.build_flat()
            return
        view = nas_view(self.dir)
        if view:
            dirs, self.vmap = nas_list(view)
            files = sorted(self.vmap, key=str.lower)
        else:
            self.vmap = {}
            try:
                names = sorted(os.listdir(self.dir), key=str.lower)
            except OSError:
                names = []
            dirs = [n for n in names if not n.startswith(".") and os.path.isdir(os.path.join(self.dir, n))]
            files = [n for n in names if not n.startswith(".") and n.lower().endswith(A.EXTS)]
        if self.in_rb():
            e = [("..", True)]                     # esc at the root leaves rekordbox mode
        else:
            e = [("..", True)] if not self.at_top() else [("NAS", "net"), (REC_LABEL, "rec")] + \
                [(u[0], "usb") for u in self.usb]
        e += [(n, True) for n in dirs]
        fl = [(n, False) for n in files]
        if self.sort_bpm:
            def bk(x):
                m = track_meta(self.path_of(x[0]))
                return m[2] if m else 999.0
            fl.sort(key=bk)
        self.entries = e + fl
        self.sel = min(self.sel, max(0, len(self.entries) - 1))
        self.native_entries = list(self.entries)
        if self.browse_mode:
            self.build_flat()

    def unload(self, di):
        """0.3.35: the old track leaves the deck as soon as another is picked (it stayed on screen, and
        playable, until the new one was ready). Pointer swaps only under the lock; the old mapping is
        dropped outside it, so the other deck never waits on the munmap."""
        d = self.decks[di]
        if d.pcm is None:
            return
        if self.auto and d in (self.auto["o"], self.auto["i"]):
            self.cancel_auto()
        if d.playing or d.preview:
            d.playing = d.preview = False
            time.sleep(0.03)                      # the engine fades it out over a block or two: no click
        old, fd, key = d.pcm, d.fd, d.key
        self._swap(di, d, None, None, 0)
        d.pcm, d.n, d.fd, d.path, d.key = None, 0, None, None, None
        d.partial, d.loop, d.jump = False, None, None
        d.end = False
        if key:
            _busy_keys.discard(key)
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        del old

    def load_to(self, di, path, force=False):
        d = self.decks[di]
        if getattr(d, "pending", None) == path and self.jobs.pending(path):
            self.toast(f"Deck {d.name}: still analysing")   # 0.3.35: a second press queued a second load,
            return                                          # which reset the deck when the analysis ended
        if d.playing and not force and not self.confirm_ok(di, path):
            self.confirm = (di, path, time.monotonic())
            self.toast(f"Deck {d.name} is playing: again to load")
            return
        self.confirm = None
        self.unload(di)
        pcm, npz = A.paths(path, CACHE)
        d.status, d.progress = "ANALYSING", 0.0
        d.pending = path
        d.autoplay = self.autoplay
        if os.path.exists(pcm) and os.path.exists(npz) and current(npz):
            info = A.load(npz)
            if int(info.get("partial", 0)):
                # a first-minute cache: play it now, and finish the rest behind the decks
                self.early_load(di, path, npz, quiet=True)
                self.jobs.add(path, lambda p, z, di=di: self.finish_load(di, p, z), front=True)
                self.toast(f"Deck {d.name}: live, analysing the rest")
            else:
                threading.Thread(target=self.finish_load, args=(di, path, npz), daemon=True).start()
                self.toast(f"Loading deck {d.name}")
        else:
            self.jobs.add(path, lambda p, z, di=di: self.finish_load(di, p, z),
                          early=lambda p, z, di=di: self.early_load(di, p, z),
                          grow=lambda p, n, di=di: self.grow_load(di, p, n), front=True)
            self.toast(f"Loading deck {d.name}")

    def confirm_ok(self, di, path):
        """0.8.29: the second press confirms only within 3 s of the first"""
        c = self.confirm
        return bool(c) and c[:2] == (di, path) and time.monotonic() - c[2] < 3.0

    def net_load(self, di, name):
        """a NAS track: load its copy on the card, or copy it first (poll_fetch loads it when it is there)"""
        d = self.decks[di]
        local = self.path_of(name)
        if d.playing and not self.confirm_ok(di, local):
            self.confirm = (di, local, time.monotonic())
            self.toast(f"Deck {d.name} is playing: again to load")
            return
        self.confirm = None
        self.net_last = self.net_path            # also when the copy is already on the card
        size, mt = self.net_info.get(name, (0, 0.0))
        try:
            if os.path.getsize(local) == size:
                os.utime(local, (time.time(), os.stat(local).st_mtime))     # recently used: kept by prune
                self.fetch[di] = None
                self.load_to(di, local, force=True)
                return
        except OSError:
            pass
        rp = (self.net_path + "/" + name).strip("/")
        if not N.safe(rp):
            self.toast("NAS: unsafe name skipped")
            return
        if self.net.get("mode") == "ram" and not name.lower().endswith(NO_STREAM):
            # through RAM: the analysis cache may have it already (then no network at all), else the analyser
            # streams it from the NAS into ffmpeg; only the decoded audio is kept
            pcm, npz = A.paths(local, CACHE)
            self.unload(di)
            d.pending, d.status, d.progress = local, "STREAMING", 0.0
            d.autoplay = self.autoplay
            self.fetch[di] = None
            if os.path.exists(pcm) and os.path.exists(npz) and current(npz):
                info = A.load(npz)
                if int(info.get("partial", 0)):
                    self.early_load(di, local, npz, quiet=True)
                    self.jobs.err.pop(local, None)
                    self.jobs.add(local, lambda p, z, di=di: self.finish_load(di, p, z), front=True,
                                  extra=["--smb", self.net["host"], self.net["share"], rp, str(size), str(mt)])
                else:
                    threading.Thread(target=self.finish_load, args=(di, local, npz), daemon=True).start()
            else:
                self.jobs.err.pop(local, None)
                self.jobs.add(local, lambda p, z, di=di: self.finish_load(di, p, z),
                              early=lambda p, z, di=di: self.early_load(di, p, z),
                              grow=lambda p, n, di=di: self.grow_load(di, p, n), front=True,
                              extra=["--smb", self.net["host"], self.net["share"], rp, str(size), str(mt)])
            self.toast(f"Loading deck {d.name} from the NAS")
            return
        self.unload(di)
        d.pending, d.status, d.progress = local, "COPYING", 0.0
        self.nfetch = {p: f for p, f in self.nfetch.items() if not f.done}
        F = self.nfetch.get(local)
        if F is None:
            F = self.nfetch[local] = N.Fetch(self.net["host"], self.net["share"], rp, size, mt, local,
                                             self.net_rate())   # 0.3.33: BT air time
        self.fetch[di] = (F, local)
        self.toast(f"Copying to deck {d.name}")

    def net_rate(self):
        """NAS bytes/s now: paced while a deck is heard (the radio is shared with Bluetooth, and Wi-Fi bursts
        also starve the audio pipeline), full speed when nothing plays"""
        busy = self.bt["routed"] or any(x.playing or x.preview for x in self.decks)
        pace = self.net.get("pace")
        return (pace * 1000 if pace in NET_PACES else NET_PACE) if busy else 0

    # -- 0.3.114: tag USB / NAS files and folders, copy them to the card
    def usb_mounts(self):
        m = {mp: lab for mp, (_, lab) in self.usb_mp.items()}
        if self.rb and self.rb not in m:
            m[self.rb] = next((x[1] for x in self.usb if x[3] == self.rb), os.path.basename(self.rb))
        return m

    def tag_item(self, i, mounts=None):
        """what ticking row i would copy, or None (a row with no check box: not on USB or the NAS)"""
        if self.rec_view or not 0 <= i < len(self.entries):
            return None
        name, isdir = self.entries[i]
        if isdir not in (True, False) or name == "..":
            return None
        e = self.flat_rows[i] if (self.browse_mode and i < len(self.flat_rows)) else None
        if self.net_path is not None:
            if e is not None and e.source != "NAS":
                return None
            n = e.path if e is not None else name
            rp = (self.net_path + "/" + n).strip("/")
            if not N.safe(rp):
                return None
            host, share = self.net["host"], self.net["share"]
            size, mt = self.net_info.get(n, (0, 0.0))
            return dict(key=("nas", host, share, rp), kind="nas", src=rp, host=host, share=share,
                        dest=os.path.join(MUSIC, NAS_KEEP, *rp.split("/")), isdir=isdir, size=size, mtime=mt)
        p = e.path if (e is not None and e.source != "NAS") else self.path_of(name)
        mounts = self.usb_mounts() if mounts is None else mounts
        mp = U.root_of(p, mounts)
        if mp is None:
            return None
        rel = os.path.relpath(p, mp)
        if rel == "." or rel.startswith(".."):
            return None
        lab = "".join("_" if c in "/\\\0" else c for c in mounts[mp]).strip(". ") or "drive"
        return dict(key=("usb", os.path.abspath(p)), kind="usb", src=os.path.abspath(p),
                    dest=os.path.join(MUSIC, USB_KEEP, lab, rel), isdir=isdir, size=0, mtime=0.0)

    def tag_state(self, key):
        """2: ticked; 1: inside a ticked folder; 0: not"""
        if key in self.tags:
            return 2
        for k, t in self.tags.items():
            if t["isdir"] and k[:-1] == key[:-1] and                     key[-1].replace(os.sep, "/").startswith(k[-1].replace(os.sep, "/").rstrip("/") + "/"):
                return 1
        return 0

    def tag_toggle(self):
        it = self.tag_item(self.sel)
        if it is None:
            self.toast("Tick files and folders on USB or the NAS", 1.6)
        else:
            st = self.tag_state(it["key"])
            if st == 2:
                del self.tags[it["key"]]
            elif st == 1:
                self.toast("Its folder is ticked", 1.2)
            else:
                self.tags[it["key"]] = it
        if self.sel < len(self.entries) - 1:
            self.sel += 1
            self.lib_show()

    def copy_key(self):
        if self.card_copy is not None:
            if time.monotonic() - self.copy_stop_t < 3.0:
                self.card_copy.cancel()
            else:
                self.copy_stop_t = time.monotonic()
                self.toast("s again: stop copying", 2.5)
        elif not self.tags:
            self.toast("space ticks files and folders first", 1.6)
        else:
            self.copy_stop_t = 0.0
            self.card_copy = CardCopy(self.tags.values(), self.copy_held, self.copy_rate,
                                      self.copy_busy, MUSIC)

    def copy_held(self):
        """why the copy waits now: nothing is written while a recording runs or is being saved"""
        if self.rec_arm is not None or self.rec.active or self.vid.active or self.vid.saving:
            return "recording"
        return ""

    def copy_rate(self, kind):
        if kind == "nas":
            return self.net_rate()
        busy = self.bt["routed"] or any(x.playing or x.preview for x in self.decks)
        return COPY_PLAY_RATE if busy else 0

    def copy_busy(self, dest):
        return any(f and f[1] == dest and not f[0].done for f in self.fetch)

    def copy_status(self):
        c = self.card_copy
        if c.waiting:
            return f"copy waits: {c.waiting}"
        if c.scanning:
            return "copy: looking for files   s stop"
        pct = int(100 * c.bytes / c.total) if c.total else 100
        return f"copy {c.n}/{c.files}  {pct}%  {c.bytes / 1e6:.0f}/{c.total / 1e6:.0f} MB   s stop"

    def poll_copy(self):
        c = self.card_copy
        if c is None or not c.done:
            return
        self.card_copy = None
        for k in c.ok_keys:
            self.tags.pop(k, None)
        if c.err:
            msg = c.err
        elif c.stop.is_set():
            msg = f"Copy stopped: {c.copied} copied"
        elif c.failed:
            msg = f"{c.copied} copied, {c.failed} failed: {c.lasterr}"[:50]
        elif c.copied:
            msg = f"Copied {c.copied} to the card" + (f", {c.skipped} there" if c.skipped else "")
        else:
            msg = "All on the card already" if c.skipped else "No music in the ticked folders"
        self.toast(msg, 4.0)
        if self.net_path is None and not self.rec_view and U.root_of(self.dir, {MUSIC: 0}):
            self.list_dir()

    def poll_fetch(self):
        for di, f in enumerate(self.fetch):
            if not f:
                continue
            F, local = f
            d = self.decks[di]
            if d.pending != local:                     # another track was loaded meanwhile
                self.fetch[di] = None
                continue
            d.progress = F.prog
            F.rate = self.net_rate()                   # 0.3.43: slow while anything plays, live
            if F.done:
                self.fetch[di] = None
                if F.err:
                    d.status = ""
                    self.toast("NAS: " + F.err, 2.5)
                else:
                    self.load_to(di, local, force=True)
                    N.prune(CACHE, keep={x.path for x in self.decks if x.path} | {local})

    def _prepare(self, npz, path=None):
        """derive a deck's data from an analysis; all the slow numpy work happens outside the engine lock"""
        info = A.load(npz)
        pcm_path = npz[:-4] + ".pcm"
        try:
            os.utime(pcm_path)                      # recently used: prune_cache keeps it
        except OSError:
            pass
        pcm = np.memmap(pcm_path, dtype=np.int16, mode="r").reshape(-1, 2)
        wave = info["wave"]
        zw = []
        for z in ZOOMS:
            k = 100 // z
            n = len(wave) // k * k
            zw.append(wave[:n].reshape(-1, k, 4).max(axis=1) if k > 1 else wave)
        ov = self.make_overview(wave)
        key = os.path.basename(npz)[:-4]
        t = self.cfg.setdefault("tracks", {}).setdefault(key, {})   # writable: an RB cue may be imported
        # a grid moved by hand, kept only while the analysis gives the same BPM
        grid0 = float(t["grid0"]) if "grid0" in t and t.get("bpm") == float(info["bpm"]) else float(info["grid0"])
        loud = np.nonzero(wave[:, 0] > 20)[0]
        rb_cue = None
        if self.rb_cues is not None and path and self.in_rb(path):
            rb_cue = self.rb_cues.cue_for(path, self.rb_mode)       # memory | hotA | both
        use_rb = rb_cue is not None and (self.rb_priority == "rb" or "cue" not in t)
        if use_rb and (t.get("cue") != rb_cue or t.get("rb_cue") != rb_cue):
            t["cue"] = rb_cue                           # keyed by the analysis key
            t["rb_cue"] = rb_cue                        # provenance: imported, not DJ-edited
            self.cfg_dirty = self.cfg_dirty or time.monotonic()
        cue0 = t.get("cue")
        cue = cue0 * SR if cue0 is not None else None
        if cue is None or cue >= len(pcm) - 2 * SR:     # 0.3.34: a cue left at the very end made the deck unplayable
            cue = loud[0] * A.HOP if len(loud) else 0.0
        return info, pcm, pcm_path, zw, ov, key, grid0, cue

    def _ring(self, di, d, fd, n, keep=False):
        if keep and hasattr(LIB, "djeng_grow"):                 # 0.3.105: same audio, only longer
            LIB.djeng_grow(di, -1 if fd is None else fd, n)
        elif hasattr(LIB, "djeng_track"):
            LIB.djeng_track(di, -1 if fd is None else fd, n)   # its reader thread fills the RAM ring

    def _swap(self, di, d, pcm, fd, n, keep=False, reset=False, grid=None):
        """0.3.107: hand the engine a deck's audio in one C call. The caller keeps the old mapping alive until
        this returns, and closes the old fd after it"""
        if reset:                                    # 0.3.135: a new track starts with no effect
            d.c.fx = d.c.fx_dir = d.c.fx_p_on = 0    # 0.3.184: the knob stays where it is
        ptr = None if pcm is None else pcm.ctypes.data
        if isinstance(self.eng.lock, _CLock) and hasattr(LIB, "djeng_swap"):
            bg = None if grid is None else (C.c_double * 2)(*grid)
            LIB.djeng_swap(C.byref(MIX), di, ptr, n, -1 if fd is None else fd, int(keep) | 2 * int(reset), bg)
            return
        with self.eng.lock:                          # PC tests: the Python mixing loop
            d.c.pcm, d.c.n = ptr, n
            if grid is not None:
                d.c.bpm, d.c.grid0 = grid
            self._ring(di, d, fd, n, keep=keep)
        if reset:
            self.eng.reset(di)

    def early_load(self, di, path, npz, quiet=False):
        """first minute decoded: play it now while the analyser finishes the rest in the background"""
        d = self.decks[di]
        if getattr(d, "pending", None) != path or not npz:
            return
        info, pcm, pcm_path, zw, ov, key, grid0, cue = self._prepare(npz, path)
        try:
            fd = os.open(pcm_path, os.O_RDONLY)
        except OSError:
            fd = None
        if self.auto and d in (self.auto["o"], self.auto["i"]):
            self.cancel_auto()
        old = d.pcm                                  # alive until the engine has let go of it
        self._swap(di, d, None, None, 0)             # detached: the engine skips an empty deck
        if d.key and d.key != key:
            _busy_keys.discard(d.key)
        if d.fd is not None:
            os.close(d.fd)
        d.fd, d.pcm_path = fd, pcm_path
        d.zw, d.ov = zw, ov    # before pcm: a "loaded" deck always has its overview (draw thread)
        d.pcm, d.n, d.info, d.path, d.key = pcm, len(pcm), info, path, key
        _busy_keys.add(key)
        d.bpm, d.grid0, d.gain = float(info["bpm"]), grid0, float(info["gain"])
        self.match_bpm(d, float(info["bpm"]))  # match the other deck's BPM, SYNC stays off
        d.title, d.artist = str(info["title"]), str(info["artist"])
        d.cue, d.pos, d.jump = float(cue), float(cue), None
        self.load_hot(d)
        d.playing = bool(getattr(d, "autoplay", False))
        d.preview = d.end = False
        d.loop, d.sync, d.trim, d.nudge = None, False, 0.0, 0.0
        d.nudge_sign, d.nudge_t0 = 0, 0.0
        d.partial = True
        d.status = ""
        self._swap(di, d, pcm, fd, len(pcm), reset=True)     # publish
        del old
        _meta.pop(key, None)
        self.prefetch(d, float(cue))
        if not quiet:
            self.toast(f"Deck {d.name}: live, analysing the rest", 2.0)

    def grow_load(self, di, path, frames):
        """more of the track has been decoded: extend the deck's PCM without touching its playhead"""
        d = self.decks[di]
        if getattr(d, "pending", None) != path or d.path != path or not d.partial or not d.pcm_path:
            return
        try:
            n = min(int(frames), os.path.getsize(d.pcm_path) // 4)
        except (OSError, ValueError):
            return
        if n <= d.n:
            return
        pcm = np.memmap(d.pcm_path, dtype=np.int16, mode="r").reshape(-1, 2)[:n]
        old = d.pcm
        self._swap(di, d, pcm, d.fd, n, keep=True)
        d.pcm, d.n = pcm, n
        del old

    def _ramp_gain(self, di, path, old, new):
        """ease the level from the first minute's estimate to the final loudness, so there is no step"""
        def run():
            for i in range(1, 21):
                time.sleep(0.025)
                d = self.decks[di]
                if d.path != path or d.partial:
                    return
                d.gain = old + (new - old) * i / 20
        threading.Thread(target=run, daemon=True).start()

    def finish_load(self, di, path, npz):
        d = self.decks[di]
        if getattr(d, "pending", None) != path:
            return
        if not npz:
            d.status = ""
            e = self.jobs.err.pop(path, "")
            self.toast("NAS: " + e if e else "Could not read that track", 2.5 if e else 1.6)
            return
        upgrade = d.partial and d.path == path and d.pcm is not None
        t0 = time.monotonic()
        with _PREP_LOCK:                             # 0.8.37: one deck's heavy preparation at a time
            if time.monotonic() - _PREP_DONE[0] < LOAD_CALM:
                load_calm(LOAD_CALM)                 # 0.8.39: only right after another deck's: let its swapping stop
            info, pcm, pcm_path, zw, ov, key, grid0, cue = self._prepare(npz, path)
            _PREP_DONE[0] = time.monotonic()
        if KEY_STATS:
            print(f"[load] deck {d.name} prepared in {_PREP_DONE[0] - t0:.2f} s", file=sys.stderr, flush=True)
        if upgrade:
            # The deck is already playing (and possibly looping/synced). Swap in the finished analysis
            # without moving the playhead, resetting the loop or clearing DSP state: no click, no gap.
            pos, bpm = float(d.pos), float(info["bpm"])
            bpm_changed = abs(bpm - float(d.bpm)) > 1e-6
            re_match = bpm_changed and d.auto_tempo is not None and \
                abs(float(d.tempo) - float(d.auto_tempo)) < 1e-6   # still our match, not a DJ edit
            if bpm_changed:
                beats = (pos / SR - float(d.grid0)) * float(d.bpm) / 60.0
                grid0 = pos / SR - beats * 60.0 / bpm   # keep the beat phase where the DJ left it
            old_gain = float(d.gain)
            gain = float(info["gain"])
            # A partial cache that was resumed was rebuilt under a new inode; the ring reader must
            # follow it. Reopening the same path is harmless when the file was extended in place.
            try:
                fd = os.open(pcm_path, os.O_RDONLY)
            except OSError:
                fd = None
            old_fd = d.fd
            try:                                    # 0.3.105: extended in place (the usual case)?
                keep = os.path.samestat(os.fstat(old_fd), os.fstat(fd))
            except (OSError, TypeError):
                keep = False
            old = (d.pcm, d.info, d.zw, d.ov)        # freed after the swap
            self._swap(di, d, pcm, fd, len(pcm), keep=keep, grid=(bpm, grid0))
            d.pcm, d.n = pcm, len(pcm)
            d.fd = fd
            d.info, d.key, d.path, d.pcm_path = info, key, path, pcm_path
            d.bpm, d.grid0 = bpm, grid0
            if re_match:
                self.match_bpm(d, bpm)         # the first minute's BPM was a little off
            d.zw, d.ov = zw, ov
            d.title, d.artist = str(info["title"]), str(info["artist"])
            d.partial = False
            d.status = ""
            del old
            if old_fd is not None and old_fd != fd:
                os.close(old_fd)
            if abs(gain - old_gain) > 0.01:
                self._ramp_gain(di, path, old_gain, gain)
            _meta.pop(key, None)
            self.prefetch(d)
            return
        try:
            fd = os.open(pcm_path, os.O_RDONLY)
        except OSError:
            fd = None
        if self.auto and d in (self.auto["o"], self.auto["i"]):
            self.cancel_auto()
        old = d.pcm                                  # alive until the engine has let go of it
        self._swap(di, d, None, None, 0)             # detached: the engine skips an empty deck
        if d.key:
            _busy_keys.discard(d.key)
        if d.fd is not None:
            os.close(d.fd)
        d.fd, d.pcm_path = fd, pcm_path
        d.zw, d.ov = zw, ov    # before pcm: a "loaded" deck always has its overview (draw thread)
        d.pcm, d.n, d.info, d.path, d.key = pcm, len(pcm), info, path, key
        _busy_keys.add(key)
        d.bpm, d.grid0, d.gain = float(info["bpm"]), grid0, float(info["gain"])
        self.match_bpm(d, float(info["bpm"]))  # match the other deck's BPM, SYNC stays off
        d.title, d.artist = str(info["title"]), str(info["artist"])
        d.cue, d.pos, d.jump = float(cue), float(cue), None
        self.load_hot(d)
        d.playing = bool(getattr(d, "autoplay", False))
        d.preview = d.end = False
        d.loop, d.sync, d.trim, d.nudge = None, False, 0.0, 0.0
        d.nudge_sign, d.nudge_t0 = 0, 0.0
        d.partial = False
        d.status = ""
        self._swap(di, d, pcm, fd, len(pcm), reset=True)     # publish
        del old
        _meta.pop(key, None)
        self.prefetch(d, float(cue))

    def prefetch(self, d, pos=None, secs=None):
        """ask the kernel to read the track ahead (from the SD card) so the audio thread never waits on it"""
        if E_NO_PREFETCH:                           # A/B switch: the fadvise itself may cause readahead pressure
            return
        fd = getattr(d, "fd", None)
        if fd is None or not hasattr(os, "posix_fadvise"):
            return
        p = d.pos if pos is None else pos
        secs = PREFETCH_S if secs is None else secs
        if secs <= 0:
            return
        try:
            os.posix_fadvise(fd, max(0, int(p) - SR) * 4, int(secs * SR) * 4, os.POSIX_FADV_WILLNEED)
        except OSError:
            pass

    def make_overview(self, wave, h=8):
        n = len(wave)
        edges = np.linspace(0, n, W + 1).astype(int)
        cols = np.zeros((W, 4), np.float32)
        for i in range(W):
            a, b = edges[i], max(edges[i] + 1, edges[i + 1])
            if a < n:
                seg = wave[a:min(b, n)]
                cols[i, 0] = seg[:, 0].max()
                cols[i, 1:] = seg[:, 1:].mean(axis=0) * 1.25
        cols[:, 1:] = np.clip(cols[:, 1:] / (np.percentile(cols[:, 1:], 98, axis=0) + 1e-6), 0, 1) * 255
        half = h / 2
        yy = np.abs(np.arange(h) - (h - 1) / 2)[:, None]
        idx = np.zeros((h, W), np.uint8)                # 0 background, 1 low, 2 mid, 3 high
        idx[yy <= cols[None, :, 1] / 255 * half + 0.3] = 1
        idx[yy <= cols[None, :, 2] / 255 * half * 0.75] = 2
        idx[yy <= cols[None, :, 3] / 255 * half * 0.5] = 3
        return self.colour_ov(idx)

    @staticmethod
    def colour_ov(idx):
        """(img, dim, idx): the overview in the current palette, its played (dim) copy, and the band map"""
        lut = np.array([WAVE_BG, LOW_C, MID_C, HIGH_C], np.uint8)
        img = lut[idx]
        dim = (img.astype(np.float32) * 0.4).astype(np.uint8)
        return img, dim, idx

    # -- deck actions
    def other(self, d):
        return self.decks[1 - d.idx]

    def set_tempo(self, d, v):
        if d.sync and d.idx != self.eng.master:
            d.sync = False
        r = RANGES[self.range_i]
        d.tempo = float(np.clip(v, -r, r))
        d.auto_tempo = None                    # the DJ took over: don't re-match when analysis finishes

    def match_bpm(self, d, bpm=None):
        """match a newly loaded deck's tempo to the other loaded deck, leaving SYNC off"""
        o = self.other(d)
        bpm = float(bpm if bpm is not None else d.bpm)
        d.auto_bpm, d.auto_tempo = None, None
        if not o.loaded or not bpm > 0:
            return
        target = o.eff_bpm()
        if not target > 0:
            return
        r = RANGES[self.range_i]
        d.tempo = float(np.clip((target / bpm - 1.0) * 100.0, -r, r))
        d.rate_now = d.base_rate()             # show the new effective BPM straight away
        d.sync, d.sync_mult = False, 1.0       # SYNC stays off; no jump if pressed later
        d.auto_bpm, d.auto_tempo = target, d.tempo

    def do_sync(self, d):
        o = self.other(d)
        if not d.loaded or not o.loaded:
            self.toast("Load both decks to sync")
            return
        if d.sync:
            d.sync = False
            return
        r = o.bpm * o.base_rate() / d.bpm
        d.sync_mult = min((0.5, 1.0, 2.0), key=lambda m: abs(math.log(r * m)))
        o.sync = False
        self.eng.master = o.idx
        d.c.snap_n = 0
        d.sync, d.snap = True, True

    def cue_down(self, d):
        if not d.loaded:
            return
        if d.playing:
            d.playing = False
            d.jump = d.cue
        elif d.pos >= d.n - SR:                     # 0.3.34: played out; CUE goes back, never sets a cue at the end
            d.end = False
            d.jump = d.cue
        elif abs(d.pos - d.cue) > 256:
            d.cue = max(0.0, d.pos)                 # 0.3.36: exactly where the user put it, never snapped to the grid
            d.jump = d.cue
            self.store_cues(d)
        else:
            d.preview = True
            if d.sync:
                d.c.snap_n = self.cue_start()
                d.snap = True

    def cue_up(self, d):
        if d.preview:
            d.preview = False
            if not d.playing:
                d.jump = d.cue

    def play(self, d):
        if not d.loaded:
            if getattr(d, "pending", None) and d.status:   # 0.8.39: pressed while loading: play when ready
                d.autoplay = not getattr(d, "autoplay", False)
                self.toast(f"Deck {d.name}: " + ("plays when loaded" if d.autoplay else "won't play when loaded"))
            return
        if d.preview:
            d.preview, d.playing = False, True
        elif d.playing:
            d.playing = False
        else:
            if d.pos >= d.n - 1:
                d.jump = d.cue
            d.end = False
            if d.sync:
                d.c.snap_n = self.cue_start()     # 0.3.54: from where it is paused, exactly
                d.snap = True                # before playing: the audio thread must not start it unsnapped
            d.playing = True

    def cue_start(self):
        """0.3.54, snap_n for a synced start: the cue stays exact. Quantize on: the deck waits (silent, at
        most one beat) for the master's beat to reach the cue's phase, or 0.3.56 starts at once if pressed up to
        grace_ms past it (from that far past the cue); off: it starts at once and keeps that
        phase (no pull to the grid)"""
        MIX.grace_ms = GRACE_BT_MS if self.bt["routed"] else GRACE_MS
        return -2 if self.quant else -1

    def phase_jump(self, d, target):
        """jump so the beat stays where it was (quantize)"""
        if self.quant and d.playing:
            bl = d.beatlen()
            ofs_now = d.pos - d.floor_beat(d.pos)
            ofs_t = target - d.floor_beat(target)
            target += (ofs_now - ofs_t + bl / 2) % bl - bl / 2
        return max(0.0, target)

    hot_hold = {}                       # 0.3.116: key -> (pressed at, deck, pad, track) of a set pad held down

    def hot_key(self, k, v):
        """Shift+pad key. An empty pad is set at once. A set pad: let go within HOT_TAP s to jump,
        keep Shift and the pad held HOT_HOLD s to clear it (hot_tick), with no jump"""
        if v == 0:
            h = self.hot_hold.pop(k, None)
            if h:
                t0, di, j, key = h
                if self.decks[di].key == key and time.monotonic() - t0 < HOT_TAP:
                    self.hot_cue(self.decks[di], j)
        if v != 1:
            return
        di, j = HOT_KEYS[k]
        d = self.decks[di]
        if d.loaded and d.hot[j] is not None:
            self.hot_hold[k] = (self.down[k], di, j, d.key)
        else:
            self.hot_hold.pop(k, None)
            self.hot_cue(d, j)

    def hot_tick(self, now):
        for k, (t0, di, j, key) in list(self.hot_hold.items()):
            d = self.decks[di]
            shift = "leftshift" in self.down or "rightshift" in self.down
            if self.down.get(k) != t0 or d.key != key or (not shift and now - t0 >= HOT_TAP):
                del self.hot_hold[k]
            elif shift and now - t0 >= HOT_HOLD:
                del self.hot_hold[k]
                self.hot_cue(d, j, True)

    def load_hot(self, d):
        v = self.cfg.get("tracks", {}).get(d.key, {}).get("hot")
        v = v if isinstance(v, list) else []
        hot = [None] * 4
        for j, x in enumerate(v[:4]):
            if isinstance(x, (int, float)) and 0.0 <= x * SR < d.n:
                hot[j] = x * SR
        d.hot = hot

    def store_hot(self, d):
        if not d.key:
            return
        t = self.track_cfg(d)
        if any(x is not None for x in d.hot):
            t["hot"] = [None if x is None else x / SR for x in d.hot]
        else:
            t.pop("hot", None)
        self.cfg_dirty = self.cfg_dirty or time.monotonic()

    def hot_cue(self, d, j, clear=False):
        """pad j of deck d: set an empty pad, jump to a set one, or clear it"""
        if not d.loaded:
            return
        name = f"{d.name} hot cue {'ABCD'[j]}"
        if clear:
            if d.hot[j] is not None:
                d.hot[j] = None
                self.store_hot(d)
                self.pop(name + " cleared", 0.8)
            return
        if d.hot[j] is None:
            d.hot[j] = max(0.0, min(d.n - 1.0, d.pos))  # exactly where it is, like CUE
            self.store_hot(d)
            self.pop(name + " set", 0.8)
            return
        live = d.playing or d.preview
        t = self.phase_jump(d, d.hot[j]) if live else d.hot[j]
        t = min(max(t, 0.0), d.n - 1.0)
        if d.loop and not (d.loop[0] <= t < d.loop[1]):
            d.loop = None
            self.pop(f"Loop {d.name} off", 0.8)       # 0.8.29: a jump out of the loop says so
        d.end = False
        d.jump = t
        if not live:
            d.c.blip = BLIP                             # paused: hear where it landed
        self.prefetch(d, t, 8)

    def loop_toggle(self, d):
        if not d.loaded:
            return
        if d.loop:
            if d.loop_beats < 1 and (d.playing or d.preview) and 0 <= d.c.spos < d.n:
                d.jump = d.c.spos            # 0.8.25: a short loop rolls: back in time with the other deck
            d.loop = None
            return
        p = d.pos
        L = d.loop_beats * d.beatlen()
        if d.loop_beats < 1 and L > 0:
            s = self.loop_grid(d, p, L)           # 0.8.25: a short loop is always on its beat grid, in time
        else:
            s = d.floor_beat(p) if self.quant else p
        d.loop = (max(0.0, s), max(0.0, s) + L)
        self.loop_last = d.idx

    @staticmethod
    def loop_grid(d, p, L):
        """0.8.25: the start of the L-long slice of the beat grid that holds p"""
        s = d.floor_beat(p)
        return s + math.floor((p - s) / L) * L

    def loop_size(self, d, sign):
        i = LOOP_SIZES.index(d.loop_beats if d.loop_beats in LOOP_SIZES else 4)
        i = int(np.clip(i + sign, 0, len(LOOP_SIZES) - 1))
        d.loop_beats = LOOP_SIZES[i]
        self.loop_last = d.idx
        self.cfg_dirty = self.cfg_dirty or time.monotonic()
        if d.loop:
            L = d.loop_beats * d.beatlen()
            sp = d.c.spos
            bl = d.beatlen()
            if d.loop_beats < 1 and L > 0 and bl > 0 and 0 <= sp < d.n:
                t = sp - round((sp - d.pos) / bl) * bl   # 0.8.25: in time with the track's shadow, whole beats
                s = self.loop_grid(d, t, L)              # back to stay on the same bit of the track
                d.loop = (s, s + L)
                if d.playing or d.preview:
                    d.jump = t
                return self.loop_size_pop(d)
            s = d.loop[0]
            e = s + L
            d.loop = (s, e)
            if d.pos >= e:
                d.jump = s + (d.pos - s) % (e - s)
        self.loop_size_pop(d)

    def loop_size_pop(self, d):
        lb = d.loop_beats
        self.pop(f"Loop {d.name} {lb:g} beats" if lb >= 1 else f"Loop {d.name} 1/{round(1 / lb)} beat", 0.8)

    def target(self, di):
        """0.3.125: the held key Del / 0 changes on deck di (loop / EQ / filter / volume), else tempo"""
        k = DECK_KEYS[di]
        for i, b in enumerate(k["bands"]):
            if b in self.down:
                return ("eq", i, b)
        for name in ("filt", "vol", "loop"):
            if k[name] in self.down:
                return (name, None, k[name])
        return ("tempo", None, None)

    def active(self, di=None):
        """0.3.62: the tapped control the up/down arrows adjust, (deck, what, band), or None"""
        a = self.act
        if a is not None and time.monotonic() - a[3] > ADJ_IDLE:
            a = self.act = None                       # 0.3.118: idle: adjust mode ends by itself
        if a is None:
            return None
        if di is not None and a[0] != di:
            return None
        return a[0], a[1], a[2]

    def mvol_text(self):
        v = MIX.mvol
        db = f"{40 * math.log10(v):+.1f} dB" if v > 0.001 else "off"
        return f"Master {round(v * 100)}%  {db}"

    def adj_text(self, di, what, i=None):
        """0.3.118: the pop up's name and value of the control being adjusted"""
        if what == "mvol":
            return self.mvol_text()
        if what == "pvol":
            return f"Phones volume {round(MIX.pvol * 100)}%"
        if what == "btv":
            v = self.btv[1]
            return "BT volume" if v is None else f"BT volume {v}%"
        d = self.decks[di]
        if what == "tempo":
            bpm = f"  {d.bpm * d.base_rate():.2f} BPM" if d.loaded and d.bpm > 0 else ""
            return f"Tempo {d.name} {d.tempo:+.2f}%{bpm}"
        if what == "gain":
            return f"Deck {d.name} gain {MIX.deck_db[di]:+.1f} dB"
        if what == "eq":
            v = "KILL" if d.kill[i] else f"{round(d.eq[i] * 100)}%"
            return f"EQ {('low', 'mid', 'high')[i]} {d.name} {v}"
        if what == "filt":
            v = "centre" if abs(d.filt) < 0.005 else f"{round(d.filt * 100):+d}%"
            return f"Filter {d.name} {v}"
        return f"Volume {d.name} {round(d.vol * 100)}%"

    def adj_pop(self, hint=True, secs=ADJ_IDLE):
        a = self.active()
        if a is not None:
            self.pop(self.adj_text(*a) + (": Del / 0" if hint else ""), secs)

    def hp_lit(self, d):
        """0.3.118: a headphone symbol: 2 (green) in phones volume mode, else cued or not"""
        a = self.active()
        return 2 if a is not None and a[1] == "pvol" else bool(d.pfl)

    def activate(self, di, what, i=None):
        self.act = [di, what, i, time.monotonic()]

    def tap_ctl(self, k, di, what, i=None):
        """0.3.65: a tap of an EQ / filter / volume key. Not active: it lights up and takes F/X.
        Active: the tap releases it. A double-tap (EQ kill, filter centre) leaves it released."""
        if self.dtap(k):
            self.act = None
            self.toast_msg = ""
            return True
        if self.active() == (di, what, i):
            self.act = None
            self.toast_msg = ""
        else:
            self.activate(di, what, i)
            self.adj_pop()
        return False

    def dtap(self, k):
        """True when this tap of k follows the last one within DTAP (the pair is used up)"""
        now = time.monotonic()
        if now - self.tap_t.get(k, -9.0) < DTAP:
            self.tap_t[k] = -9.0
            return True
        self.tap_t[k] = now
        return False

    def hold_adjust(self, sign, dt=None):
        """0.3.125: Del / 0 on a held loop / EQ / filter / volume key: both decks, the first in
        target() order for each. A held repeat never resizes a loop."""
        hit = False
        for di in range(len(DECK_KEYS)):
            what, i, key = self.target(di)
            if what == "tempo":
                continue
            if key:
                self.used.add(key)                       # its release is then not a tap
            if what == "loop":
                if dt is None:
                    self.loop_size(self.decks[di], sign)
            else:
                self.adjust(di, sign, dt, (what, i, None))
            hit = True
        return hit

    def loop_running(self, sign):
        """0.3.125: Del / 0 with nothing held or tapped: the running loop, the one last started or
        sized if both run"""
        run = [di for di, d in enumerate(self.decks) if d.loop]
        if not run:
            return False
        self.loop_size(self.decks[self.loop_last if self.loop_last in run else run[0]], sign)
        return True

    def del_step(self, sign, dt=None):
        """0.3.125: Del / 0: a held loop or control key wins over the tapped control, then (0.3.139)
        a sounding effect ("fx": the engine sweeps it), then a running loop. True when something
        moved; a held repeat (dt) never resizes a loop"""
        if self.hold_adjust(sign, dt):
            return True
        if self.active() is not None:
            self.arrow(sign, dt)
            return True
        if self.fx_target() is not None:
            return "fx" if dt is None else False
        return dt is None and self.loop_running(sign)

    def arrow(self, sign, dt=None):
        """0.3.62: up/down on the active control (a tap: dt None, or held for dt seconds)"""
        a = self.active()
        if a is None:
            if dt is None:
                self.toast("Tap an EQ, filter or volume key first", 1.2)   # (the arrows only; F / X are deck keys then)
            return
        di, what, i = a
        self.act[3] = time.monotonic()
        if what == "btv":
            self.btv_adj(sign, dt)
            return
        if what == "mvol":
            self.mvol_step(sign, dt)
            return
        if what == "pvol":
            self.pvol_step(sign, dt)
            return
        if what == "loop" and dt is not None:
            return
        self.adjust(di, sign, dt, (what, i, None))
        self.adj_pop(False, 0.8)

    def adjust(self, di, sign, dt=None, tgt=None):
        """-/+ on deck di: a tap (dt None) or held for dt seconds"""
        d = self.decks[di]
        what, i, held = tgt or self.target(di)
        if held:
            self.used.add(held)
        if what == "tempo":
            step = PITCH_STEPS[self.pstep_i] if dt is None else 1.0 * dt
            self.set_tempo(d, d.tempo + sign * step)
        elif what == "eq":
            d.kill[i] = False
            v = d.eq[i] + sign * (0.05 if dt is None else 0.25 * dt)
            if dt is None and abs(v - 0.5) < 0.03:
                v = 0.5
            d.eq[i] = float(np.clip(v, 0, 1))
        elif what == "filt":
            v = d.filt + sign * (0.05 if dt is None else 0.4 * dt)
            if (d.filt < 0 <= v) or (d.filt > 0 >= v):
                v = 0.0
            d.filt = float(np.clip(v, -1, 1))
        elif what == "vol":
            d.vol = float(np.clip(d.vol + sign * (0.05 if dt is None else 1.0 * dt), 0, 1))
        elif what == "gain":
            self.gain_step(di, sign * (0.5 if dt is None else 6.0 * dt))
        if what != "loop":
            self.pop(self.adj_text(di, what, i), 0.8)

    def fxpick_open(self, di, j):
        """0.3.188: two FX buttons held: all the effects, for FX button j + 1"""
        self.fxpick = [di, j, self.fx_buttons[j]]

    def fxpick_key(self, k, steps=1):
        p = self.fxpick
        if p is None:
            return
        n = len(FX_NAMES) - 1
        if k in ("up", "down"):
            p[2] = (p[2] - 1 + (steps if k == "down" else -steps)) % n + 1
        elif k == "enter":
            di, j, v = p
            self.fxpick = None
            self.fx_buttons[j] = v
            self.cfg["fx_btn"] = list(self.fx_buttons)
            d = self.decks[di]
            if d.loaded:                             # on, as a press of that button
                d.c.fx, d.c.fx_p_on = v, 0
                self.fx_last = di
            self.pop(f"FX button {j + 1}: {FX_NAMES[v]}", 1.2)
        elif k == "esc":
            self.fxpick = None

    def fx_cycle(self, di):
        """0.3.135: Shift+5 / 6: off, JET, ZIP, WAH"""
        d = self.decks[di]
        if not d.loaded:
            self.toast(f"Deck {d.name}: load a track first", 1.0)
            return
        d.c.fx = (d.c.fx + 1) % len(FX_NAMES)
        self.fx_last = di                        # Del / 0 sweep the deck changed last
        self.fx_dirs()
        self.pop(f"Effect {d.name}: {FX_NAMES[d.c.fx] or 'off'}", 1.0)

    def fx_sweeps(self, d):
        """Del / 0 can sweep the effect: it is on and the deck is heard"""
        return bool(d.loaded and d.c.fx and (d.playing or d.preview))

    def wind(self, d, samples):
        """0.3.139: move a playing deck, stopping a second short of the end"""
        base = d.jump if d.c.jump_req else d.pos     # a jump the audio has not taken yet
        end = max(0.0, d.n - 1.0 - SR)
        if samples > 0:
            end = max(end, base)                     # never back from inside the last second
            d.jump = min(end, base + samples)
        else:
            d.jump = max(0.0, base + samples)

    def fx_target(self):
        """0.3.139: the deck Del / 0 sweep: the effect changed last if that deck is heard"""
        live = [i for i, d in enumerate(self.decks) if self.fx_sweeps(d)]
        if not live:
            return None
        return self.fx_last if self.fx_last in live else live[0]

    def fx_dirs(self):
        self.fx_swp.intersection_update(self.down)
        t = self.fx_target() if self.mode == "mix" else None
        sign = ("backspace" in self.fx_swp) - ("0" in self.fx_swp)
        for i, d in enumerate(self.decks):
            d.c.fx_dir = sign if i == t else 0

    def nudge_pop(self, d, sign):
        what = "Nudge" if d.playing else "Search"
        self.pop(f"{what} {d.name} {'forward' if sign > 0 else 'back'}", 0.8)

    def nudge_key(self, d, sign, press):
        if not d.loaded:
            return
        if press:
            self.nudge_pop(d, sign)
        if not press:
            d.nudge, d.nudge_sign = 0.0, 0
        elif d.playing:
            d.nudge_sign, d.nudge_t0 = sign, time.monotonic()
            d.nudge = sign * NUDGE_START         # ramp in held(); direction changes restart it
        else:                                       # 0.3.36: paused tap = 1/32 beat (~15 ms), for placing a cue
            d.jump = max(0.0, min(d.n - 1.0, d.pos + sign * d.beatlen() / 32))
            d.c.blip = BLIP                         # 0.3.56: and play a moment of it (CDJ pause sound)

    def seek(self, d, beats):
        """fast forward / rewind by whole beats, so the phase (and a synced mix) stays in time"""
        if not d.loaded or not beats:
            return
        bl = d.beatlen()
        base = d.jump if d.c.jump_req else d.pos
        t = base + beats * bl
        if t > d.n - 1:
            t -= math.ceil((t - (d.n - 1)) / bl) * bl
        if t < 0:
            t += math.ceil(-t / bl) * bl
        t = min(max(t, 0.0), d.n - 1.0)
        if d.loop and not (d.loop[0] <= t < d.loop[1]):
            d.loop = None
            self.pop(f"Loop {d.name} off", 0.8)       # 0.8.29: a jump out of the loop says so
        d.end = False
        d.jump = t
        if not (d.playing or d.preview):
            d.c.blip = BLIP                         # 0.3.56: paused: hear where it landed
        self.prefetch(d, t, 8)

    def xf_move(self, sign, dt=None):
        self.cancel_auto()
        self.eng.xf = float(np.clip(self.eng.xf + sign * (0.05 if dt is None else 1.6 * dt), 0, 1))
        self.xf_pop()

    def xf_pop(self):
        v = self.eng.xf - 0.5
        t = "centre" if abs(v) < 0.005 else f"{'B' if v > 0 else 'A'} {round(abs(v) * 200)}%"
        self.pop("Crossfader " + t, 0.8)

    def auto_mix(self):
        """space: mix from the deck you hear to the other one along the active preset (fewer bars if the track ends
        first). The incoming deck starts on the next bar (from where it is cued; lined up to the bar only if
        its SYNC is on, which space never turns on); the crossfader follows the plan from where it is (never
        back); at the end the old deck stops and the new one is the master. 0.3.35: the EQ is never touched."""
        if self.auto:
            self.cancel_auto()                   # no pop-ups: the crossfader knob shows the auto mix
            return
        xf = self.eng.xf
        if xf != 0.5:
            out = 0 if xf < 0.5 else 1
        else:
            pl = [d.idx for d in self.decks if d.playing]
            out = pl[0] if len(pl) == 1 else self.eng.master
        o, i = self.decks[out], self.decks[1 - out]
        if not o.loaded or not o.playing:
            o, i = i, o
            if not (o.loaded and o.playing):
                self.toast("Play a deck to mix from")
                return
        if not i.loaded:
            self.toast("Load the other deck first")
            return
        left = int((o.n - o.pos) / o.beatlen()) // 4 * 4           # whole bars left on the outgoing track
        plan = self.am_plan()                                       # 0.3.134: this run keeps it
        beats = min(sum(b for b, _ in plan) * 4, max(16, left))
        if i.sync and self.eng.master != o.idx:  # 0.3.34: space never turns SYNC on
            r = o.bpm * o.base_rate() / i.bpm
            i.sync_mult = min((0.5, 1.0, 2.0), key=lambda m: abs(math.log(r * m)))
            o.sync = False
            self.eng.master = o.idx
            i.c.snap_n = 0
            i.sync, i.snap = True, True
        x1 = 1.0 if o.idx == 0 else 0.0
        c = min(max(abs(xf - (1 - x1)), 0.0), 1.0)             # how far across it already is
        f0 = plan_find(c, plan) if c > 0.001 else 0.0
        self.auto = dict(o=o, i=i, x0=xf, x1=x1, c=c, f0=f0, beats=beats, b0=None, bar=None, f=f0, plan=plan)
        if i.playing:                                           # already in the mix: the plan starts now
            self.auto["b0"] = o.beat(o.pos)

    def cancel_auto(self, msg=None):
        a, self.auto = self.auto, None
        if not a:
            return
        if msg:
            self.toast(msg)

    def auto_step(self):
        a = self.auto
        o, i = a["o"], a["i"]
        if not o.loaded or not i.loaded:
            self.cancel_auto()
            return
        b = o.beat(o.pos)
        if a["b0"] is None:
            bar = math.floor(b / 4)
            if a["bar"] is None:
                a["bar"] = bar
            elif bar != a["bar"] or not o.playing:
                i.c.snap_n = 4                                   # in on the bar: SYNC lines up the bars.
                i.snap = True                                    # The snap first: the audio thread may run
                i.playing, i.end = True, False                   # between these, and a late snap is a jump
                a["b0"] = bar * 4.0
            return
        f = min(max(a["f0"] + (b - a["b0"]) / a["beats"], a["f"], 0.0), 1.0)
        a["f"] = f
        xs = 1 - a["x1"]
        self.eng.xf = xs + (a["x1"] - xs) * max(a["c"], plan_at(f, a["plan"]))
        if f >= 1.0 or not o.playing:
            o.playing = False
            self.cancel_auto()
            self.eng.xf = a["x1"]
            o.sync, i.sync = False, False
            self.eng.master = i.idx

    # -- keys
    def mixing_keys(self):
        return self.mode == "mix" and self.edit is None and self.quit_ask is None and self.popup is None \
            and self.video_play is None

    def release_decks(self, k):
        """a deck key let go while a menu or the library has the keys"""
        for d, km in zip(self.decks, DECK_KEYS):
            if k == km["cue"]:
                self.cue_up(d)
            elif k in (km["nback"], km["nfwd"]):
                self.ffw.discard(k)
                d.nudge, d.nudge_sign = 0.0, 0

    def key(self, k, v):
        self.key_last = time.monotonic()
        if v == 1:                                    # 0.3.139: remapped on the mixer; repeat, release match
            to = km_load(self.cfg.get("keymap")).get(k, k) if self.mixing_keys() else k
            self.phys[k] = to
            k = to
        elif v == 0:
            k = self.phys.pop(k, k)
        else:
            k = self.phys.get(k, k)
        if v == 1:
            if self.popup is None and self.quit_ask is None and not (self.edit is not None and self.edit[0] == "MixName"):
                self.down[k] = time.monotonic()
        elif v == 0:
            t0 = self.down.pop(k, None)
            if k in ("up", "down", "f", "x"):
                self.lib_scroll_acc = 0.0
        if v == 0 and not self.mixing_keys():
            skip = k in self.syn_swallow or (self.mode == "synth" and k in self.syn_live)
            if not skip:
                self.release_decks(k)             # a lead live key must not also cue a deck
            self.syn_swallow.discard(k)
        if self.edit is not None and self.edit[0] == "MixName":
            if v:
                self.edit_key(k)
            return
        if self.fxpick is not None:                  # 0.3.188: the effect list
            if v:
                if k in ("up", "down"):
                    self.fxpick_key(k)
                elif k in ("left", "right"):
                    self.fxpick_key("up" if k == "left" else "down", 5)
                elif k in ("enter", "space"):
                    self.fxpick_key("enter")
                elif k in ("esc", "tab", "backspace"):
                    self.fxpick_key("esc")
            return
        if self.quit_ask is not None:
            if v:
                if k in ("left", "up", "z", "f"):
                    self.quit_ask = 0
                elif k in ("right", "down", "c", "x"):
                    self.quit_ask = 1
                elif k in ("esc", "tab", "backspace", "n"):
                    self.quit_ask = None
                elif k in ("enter", "space", "y"):
                    yes, self.quit_ask = self.quit_ask == 1 or k == "y", None
                    if yes:
                        self.run = False
            return
        if self.popup is not None:
            if v:
                if k == "n" and self.popup[0] == "ok":
                    self.rename_from = self.popup[1]
                    self.edit = ["MixName", self.popup[1]]
                elif k in ("enter", "esc", "space"):
                    self.popup = None
            return
        if self.video_play is not None:
            if v:
                if k in ("esc", "tab"):
                    self.video_stop()
                elif k == "space":
                    self.video_play.toggle()
            return
        if self.mode == "lib":
            if v:
                self.lib_key(k)
            return
        if self.mode == "menu":
            if v and self.edit is not None:
                self.edit_key(k)
            elif v == 1 or (v == 2 and (k in ("up", "down", "f", "x", "left", "right")
                    or self.geq_ui and k in ("backspace", "0")
                    or self.am_ui == "edit" and k in ("backspace", "0", "z", "c"))):
                self.menu_key(k)
            return
        if self.mode == "help":
            if v == 1 or (v == 2 and k in ("up", "down", "f", "x")):
                self.help_key(k)
            return
        if self.mode == "synth":
            self.synth_key(k, v)
            return
        if v == 2:
            return                                    # holds are handled per frame
        shift = "leftshift" in self.down or "rightshift" in self.down
        if k in ("backspace", "0"):                   # 0.3.125: Del up / 0 down: a held key wins, then active, loop
            if v == 0 and k in self.fx_keys:
                self.fx_keys.discard(k)
                return
            if v == 0 and k in self.fx_swp:
                self.fx_dirs()
                return
            if v == 1 and not (k == "0" and shift):
                r = self.del_step(1 if k == "backspace" else -1)
                if r == "fx":
                    self.fx_swp.add(k)
                    d = self.decks[self.fx_target()]
                    d.c.fx_k_on = 0                        # 0.3.184: the keys take over from the knob
                    self.pop(f"{FX_NAMES[d.c.fx]} {d.name} sweep {'up' if k == 'backspace' else 'down'}", 0.8)
                    self.fx_dirs()
                elif r:
                    self.fx_keys.add(k)
                return
        if FX_ON and k in FX_SEL:                    # 0.3.135: Shift+5 / 6: the effect
            if v == 1 and shift:
                self.fx_sel_held.add(k)
                self.fx_cycle(FX_SEL[k])
                return
            if v == 0 and k in self.fx_sel_held:
                self.fx_sel_held.discard(k)
                return
            self.fx_sel_held.discard(k)
        if k == "r" and v == 1 and shift:             # 0.8.20: Shift+R: start / end recording
            self.used.add(k)                          # its release must not tap the filter
            if self.recording_any():
                self.rec_end_ui()
            else:
                self.rec_begin_ui()
            return
        if k in HOT_KEYS and (shift or k in self.hot_hold):
            self.hot_key(k, v)
            return
        for di, km in enumerate(DECK_KEYS):
            d = self.decks[di]
            if k == km["cue"]:
                if v == 1:
                    self.cue_down(d)
                else:
                    self.cue_up(d)
                return
            if k == km["play"]:
                if v == 1:
                    self.play(d)
                return
            if k == km["sync"]:
                if v == 1:
                    self.do_sync(d)
                    if d.loaded and self.other(d).loaded:
                        self.pop(f"Sync {d.name} {'on' if d.sync else 'off'}", 1.0)
                return
            if k == km["loop"]:
                if v == 0 and k not in self.used:
                    self.loop_toggle(d)
                    if d.loaded:
                        self.pop(f"Loop {d.name} {f'on: {d.loop_beats:g} beats' if d.loop else 'off'}", 1.0)
                self.used.discard(k)
                return
            if k in (km["minus"], km["plus"]):
                if v == 1:                              # 0.3.125: tempo always, whatever else is held
                    self.adjust(di, -1 if k == km["minus"] else 1, None, ("tempo", None, None))
                return
            if k in km["bands"]:
                i = km["bands"].index(k)
                if v == 0:
                    if k not in self.used:
                        if self.tap_ctl(k, di, "eq", i):
                            d.kill[i] = not d.kill[i]
                            self.pop(self.adj_text(di, "eq", i), 1.0)
                    self.used.discard(k)
                return
            if k == km["filt"]:
                if v == 0:
                    if k not in self.used:
                        if self.tap_ctl(k, di, "filt"):
                            d.filt = 0.0
                            self.pop(self.adj_text(di, "filt"), 1.0)
                    self.used.discard(k)
                return
            if k == km["vol"]:
                if v == 0:
                    if k not in self.used:
                        self.tap_ctl(k, di, "vol")
                    self.used.discard(k)
                return
            if k in (km["nback"], km["nfwd"]):
                s = -1 if k == km["nback"] else 1
                if v == 1 and shift and d.loaded and (d.playing or d.preview):
                    self.ffw.add(k)                  # 0.3.139: one beat now, held: winds on
                    d.nudge, d.nudge_sign = 0.0, 0
                    self.wind(d, s * d.beatlen())
                    self.pop(f"{'Forward' if s > 0 else 'Rewind'} {d.name}", 0.8)
                    return
                if k in self.ffw:
                    self.ffw.discard(k)
                    if v == 0:
                        return
                self.nudge_key(d, s, v == 1)
                return
        if k in ("8", "9"):                          # 0.3.94: a deck's gain (tap, then Del / P)
            di = int(k == "9")
            if v == 1 and self.tap_ctl(k, di, "gain"):
                self.gain_step(di, None)                 # double-tap: GAIN_DEF
            return
        if k == "7":                                 # 0.3.120: the master level knob (tap, then Del / 0)
            if v == 1:
                self.tap_ctl(k, 2, "mvol")
            return
        if k == "4":                                 # 0.3.116: the phones volume (tap, then Del / P)
            if v == 1:
                self.tap_ctl(k, 2, "pvol")
            return
        if k in ("leftctrl", "rightctrl"):           # 0.3.120: the BT speaker volume (tap, then Del / P)
            if v == 1:
                if not self.bt_on:
                    self.toast("Bluetooth is off", 1.5)
                else:
                    self.tap_ctl(k, 2, "btv")
                    if self.active() is not None:
                        self.btv_acc = 0.0
                        self.btv_refresh()
            return
        if k in ("1", "2", "3") and v == 1:         # dedicated headphone cue buttons
            if k == "1":
                self.toggle_cue_deck(0)
            elif k == "2":
                self.toggle_cue_deck(1)
            else:
                self.toggle_cue_mst()
            return
        if k in ("minus", "equal") and v in (1, 2):           # headphone volume (held: repeats)
            self.phones_vol(1 if k == "equal" else -1)
            self.pop(f"Phones volume {round(MIX.pvol * 100)}%", 1.0)
            return
        if v != 1:
            return
        if k in ("v", "b") and shift:             # 0.3.132: all the way to deck A / B
            self.cancel_auto()
            self.eng.xf = 0.0 if k == "v" else 1.0
            self.xf_jumped[k] = self.down.get(k)  # this press never slides the fader afterwards
            self.xf_pop()
        elif k == "v":
            self.xf_move(-1)
        elif k == "b":
            self.xf_move(1)
        elif k == "c":
            self.cancel_auto()
            self.eng.xf = 0.5
            self.xf_pop()
        elif k == "space":
            self.auto_mix()
        elif k == "leftalt":
            self.zoom = (self.zoom + 1) % len(ZOOMS)
            self.cfg_dirty = time.monotonic()
            self.pop(f"Zoom {ZOOMS[self.zoom]} px/s", 0.8)
        elif k == "tab":
            self.mode = "lib"
            self.list_dir()
        elif k == "esc":
            self.mode, self.menu = "menu", MENU
            self.menu_i = max(0, min(self.menu_mem.get("main", 0), len(MENU) - 1))   # where you left
            self.btv_refresh()

    def search_tick(self, k, t0, now, dt):
        """0.3.75: a held search steps every SEARCH_STEP, not every frame (each paused step re-arms the
        CDJ blip, each playing one is a seek): the held time to apply now, 0.0 = not yet"""
        e = self.search.get(k)
        if e is None or e[0] != t0:
            e = self.search[k] = [t0, now, 0.0]
        e[2] += dt
        if now < e[1] - (0.5 / FPS if FPS else 0.0):    # half a frame early counts
            return 0.0
        e[1] = max(e[1] + SEARCH_STEP, now)
        step, e[2] = e[2], 0.0
        return step

    def mid_keys(self):
        """0.8.33: handle any key already waiting, without sleeping (see self.midkeys)"""
        if self.midkeys:
            for k, v in self.keys.poll(0.0):
                self.key(k, v)

    def held(self, dt):
        """smooth changes for keys held past HOLD"""
        now = time.monotonic()
        self.hot_tick(now)
        self.fx_dirs()                           # 0.3.135: follows play / pause / screen changes
        for d in self.decks:                    # 0.3.101: ease a held nudge from 1.2% to 2.5% in 0.8 s
            if d.nudge_sign and d.playing:
                t = min(1.0, max(0.0, (now - d.nudge_t0) / NUDGE_RAMP))
                t = t * t * (3.0 - 2.0 * t)     # smoothstep: soft at the start, no step at the end
                d.nudge = d.nudge_sign * (NUDGE_START + (NUDGE - NUDGE_START) * t)
        if self.mode == "lib":
            # Adapted from nav_patch.diff: both aliases of a direction count once and
            # opposite holds cancel. Keep this build's faster ramp (6 -> 48 rows/s in
            # 1.5 s). lib_scroll_acc is dedicated: never touch a deck's seek_acc.
            ups = [t0 for k, t0 in self.down.items() if k in ("up", "f") and now - t0 >= HOLD]
            dns = [t0 for k, t0 in self.down.items() if k in ("down", "x") and now - t0 >= HOLD]
            s = (1 if dns else 0) - (1 if ups else 0)
            if s and self.entries:
                age = max(0.0, now - min(dns if dns else ups) - HOLD)
                rate = min(48.0, 6.0 + 28.0 * age)
                self.lib_scroll_acc += s * rate * dt
                whole = int(self.lib_scroll_acc)
                if whole:
                    self.lib_scroll_acc -= whole
                    self.sel = max(0, min(len(self.entries) - 1, self.sel + whole))
                    self.lib_skip(1 if whole > 0 else -1)
            else:
                self.lib_scroll_acc = 0.0
        for k, t0 in list(self.down.items()):
            if now - t0 < HOLD:
                continue
            if self.mode == "lib" and k in ("up", "down", "f", "x"):
                continue                            # handled above, never a deck/menu action
            if self.mode in ("menu", "help"):
                continue                            # 0.3.104: x held in the menu searched deck A
            if k in self.fx_swp:                    # 0.3.139: the engine does the sweep
                continue
            if k in self.fx_keys:                   # 0.3.65 / 0.3.125: Del / 0 held on a control
                if self.mode == "mix":
                    self.del_step(1 if k == "backspace" else -1, dt)
                continue
            for di, km in enumerate(DECK_KEYS):
                if k in (km["minus"], km["plus"]):  # 0.3.125: tempo always, whatever else is held
                    self.adjust(di, -1 if k == km["minus"] else 1, dt, ("tempo", None, None))
                elif k in (km["nback"], km["nfwd"]):
                    d = self.decks[di]
                    if k in self.ffw:                # 0.3.139: 8 beats/s, 128 after 4 s
                        if d.loaded and (d.playing or d.preview):
                            rate = min(128.0, 8.0 + 30.0 * max(0.0, now - t0 - HOLD))
                            step = self.search_tick(k, t0, now, dt)
                            if step:
                                self.wind(d, (-1 if k == km["nback"] else 1) * rate * d.beatlen() * step)
                        continue
                    if d.loaded:
                        self.nudge_pop(d, -1 if k == km["nback"] else 1)
                    # 0.3.37: while playing, a held key stays a pitch bend (no search)
                    if d.loaded and not d.playing:
                        s = -1 if k == km["nback"] else 1
                        age = max(0.0, now - t0 - HOLD)
                        rate = min(256.0, 4.0 + 30.0 * age)   # 0.3.63 paused: 4 beats/s, 34 at 1 s, 64 at 2 s, 256 at 8.4 s (was 120/s)
                        step = self.search_tick(k, t0, now, dt)
                        if step:
                            base = d.jump if d.c.jump_req else d.pos   # a jump the audio has not taken yet
                            d.jump = max(0.0, min(d.n - 1.0, base + s * rate * d.beatlen() * step))
                            d.c.blip = BLIP             # 0.3.56: a search stutters like a CDJ's
            if k in ("v", "b") and self.xf_jumped.get(k) == t0:
                continue
            if k == "v":
                self.xf_move(-1, dt)
            elif k == "b":
                self.xf_move(1, dt)
        if self.auto:
            self.auto_step()
        for d in self.decks:                   # 0.3.34: a track that plays out goes back to its cue, paused
            if d.end and d.loaded and not d.playing:
                d.end = False
                d.jump = d.cue
                self.rec_end_seen = True        # 0.8.20: auto record end sees it (the flag is cleared here)

    def lib_show(self):
        """keep the selected row visible in the 8 rows x 16 px browser (nav_patch.diff)"""
        n = len(self.entries)
        if self.sel < self.top:
            self.top = self.sel
        elif self.sel >= self.top + 8:
            self.top = self.sel - 7
        self.top = max(0, min(self.top, max(0, n - 8)))

    def lib_skip(self, step):
        """0.8.29: the cursor steps over the ARTIST / BPM / DATE header rows (they open nothing)"""
        n = len(self.entries)
        for _ in range(n):
            if not (0 <= self.sel < n) or self.entries[self.sel][1] != "group":
                break
            nxt = self.sel + step
            if not 0 <= nxt < n:                 # the end of the list: turn back instead
                step = -step
                nxt = self.sel + step
                if not 0 <= nxt < n:
                    break
            self.sel = nxt
        self.lib_show()

    def lib_key(self, k):
        n = len(self.entries)
        page = 8                             # the browser shows 8 rows: a page is one window
        if k in ("up", "down", "f", "x"):
            self.lib_scroll_acc = 0.0        # a fresh press/tap starts a fresh hold
        if k in ("up", "f"):
            old = self.sel
            self.sel = (self.sel - 1) % n if n else 0
            self.lib_skip(-1)
            if n and 0 < old <= self.sel:        # only a header above the first track: wrap to the end
                self.sel = n - 1
                self.lib_skip(-1)
        elif k in ("down", "x"):
            self.sel = (self.sel + 1) % n if n else 0
            self.lib_skip(1)
        elif k in ("left", "pageup", "r"):         # 0.3.44: a page turn: the window and the cursor move together
            self.top = max(0, self.top - page)
            self.sel = 0 if self.sel < page else self.sel - page
            self.lib_skip(-1)
        elif k in ("right", "pagedown", "v"):
            if n:
                self.top = min(self.top + page, max(0, n - page))
                self.sel = min(n - 1, self.sel + page)
            self.lib_skip(1)
        elif k in ("tab",):
            self.mode = "mix"
            self.cfg_dirty = self.cfg_dirty or time.monotonic()   # 0.8.29: the row is saved
        elif k == "space" and not self.rec_view:
            if "leftshift" in self.down:
                self.tags.clear()
                self.toast("Ticks cleared", 1.0)
            elif n:
                self.tag_toggle()
        elif k == "s" and not self.rec_view:
            self.copy_key()
        elif k in ("esc", "backspace"):
            if self.rec_view or self.net_path is not None or self.rb or not self.at_top():
                self.go_up()
            else:
                self.mode = "mix"
                self.cfg_dirty = self.cfg_dirty or time.monotonic()
        elif k == "b":
            if "leftshift" in self.down:                # keep the old sort, now on shift+b
                self.sort_bpm = not self.sort_bpm
                self.cfg_dirty = time.monotonic()
                self.list_dir()
                self.toast("Sorted by BPM" if self.sort_bpm else "Sorted by name", 0.8)
            else:
                self.browse_mode = (self.browse_mode + 1) % len(MODES)
                self.cfg_dirty = time.monotonic()
                self.build_flat()
                self.list_dir()
                self.toast("View " + MODES[self.browse_mode], 0.8)
        elif k == "a" and self.net_path is not None:
            self.toast("NAS tracks are analysed when loaded")
        elif k == "a":
            c = 0
            base = self.native_entries if self.browse_mode else self.entries
            for name, isdir in base:
                if isdir or isdir in ("net", "usb"):
                    continue
                p = self.path_of(name)
                # Explicit analysis only: never analyse a file just to fill a browser row.
                # needs_analysis() still sees ver 2/3 caches as stale for playback.
                if needs_analysis(p) and not self.jobs.pending(p):
                    self.jobs.add(p)
                    c += 1
            self.toast(f"Analysing {c} tracks" if c else "All analysed")
        elif self.rec_view and n and k == "n":
            name, isdir = self.entries[self.sel]
            if not isdir:
                self.rename_from = name
                self.edit = ["MixName", name]
        elif n and k in ("enter", "z", "c"):
            name, isdir = self.entries[self.sel]
            if self.rec_view and not isdir and not (self.rec_map.get(name) or {}).get("wav"):
                self.toast("No audio to load", 2.0)           # 0.3.173: a video-only recording
                return
            p = self.path_of(name)
            if isdir == "net":
                if k == "enter":
                    if self.net_ready():                # 0.3.53: opens where a track was last loaded from,
                        last = self.net_last                # else at cfg net.start (top if either fails)
                        self.net_open(self.net.get("start", "").strip("/") if last is None else last, start=True)
                    else:
                        self.mode, self.menu, self.menu_i = "menu", NETMENU, 0
                        self.scan_start()
                return
            if isdir == "usb":
                if k == "enter":
                    self.usb_open(name)
                return
            if isdir == "rec":
                if k == "enter":
                    self.rec_view = True
                    self.sel, self.top, self._first = 0, 0, True
                    self.list_dir()
                return
            if self.rec_view and not isdir:
                if not (self.rec_map.get(name) or {}).get("wav"):
                    self.toast("No audio file for this mix", 2.5)
                    return                              # 0.3.171: Z / C / OK load the WAV (they did nothing)
            if isdir == "group":
                return                                  # header row, not a track or a folder
            if isdir:
                if k == "enter":
                    if name == "..":
                        self.go_up()
                    elif self.net_path is not None:
                        self.net_open((self.net_path + "/" + name).strip("/"))
                    else:
                        self.dir, self.sel, self.top = p, 0, 0
                        self.first_item()
                        self.list_dir()
                return
            if self.browse_mode and self.flat_entries and not self.rec_view:
                e = self.flat_rows[self.sel] if self.sel < len(self.flat_rows) else None
                if e is None:
                    e = self.flat_by_key.get(name)
                if e is None:
                    return
                if k == "enter":
                    di = 0 if not self.decks[0].loaded else 1 if not self.decks[1].loaded else \
                        (0 if not self.decks[0].playing else 1)
                else:
                    di = 0 if k == "z" else 1
                if e.source == "NAS" and self.net_path is not None:
                    self.net_load(di, e.path)           # name relative to the current net folder
                else:
                    self.load_to(di, e.path)            # local or mounted USB path
                if not self.decks[di].playing:
                    self.mode = "mix"
                return
            if k == "enter":
                di = 0 if not self.decks[0].loaded else 1 if not self.decks[1].loaded else \
                    (0 if not self.decks[0].playing else 1)
            else:
                di = 0 if k == "z" else 1
            if self.net_path is not None:
                self.net_load(di, name)
            else:
                self.load_to(di, p)
            if not self.decks[di].playing:
                self.mode = "mix"

    def go_up(self):
        global _rb_index, _rb_root
        if self.rec_view:
            self.rec_view = False
            self.dir = MUSIC
            self.sel, self.top, self._first = 0, 0, True
            self.list_dir()
            return
        if self.net_path is not None:
            if not self.net_path:                      # the share's top: back to the local library
                self.net_path = None
                self.list_dir()
                self.sel = 0
                return
            old = self.net_path.rsplit("/", 1)[-1]
            self.net_open(self.net_path.rsplit("/", 1)[0] if "/" in self.net_path else "")
            self._first = False                        # going up: back on the folder we left
            self._reselect = old
            return
        if self.rb and os.path.abspath(self.dir) == os.path.abspath(self.rb_root):
            self.rb_off.add(self.rb)                   # don't pop back in on the next scan
            self.rb = self.rb_root = None
            self.rb_cues = None
            _rb_index = _rb_root = None
            self.flat_entries, self.flat_rows, self.flat_by_key = [], [], []
            self.dir, self.sel, self.top = MUSIC, 0, 0
            self.list_dir()
            self.toast("Local library", 1.2)
            return
        old = os.path.basename(self.dir)
        if self.dir in self.usb_mp:                    # a drive's top: back to the library's top
            old, self.dir = self.usb_mp[self.dir][0], MUSIC
            self.usb_scan(True)
        else:
            self.dir = os.path.dirname(self.dir)
        self.list_dir()
        self.sel = next((i for i, e in enumerate(self.entries) if e[0] == old), 0)

    def menu_key_name(self, menu=None):
        """A stable name for a menu, to remember its row between sessions (0.8.15)."""
        menu = self.menu if menu is None else menu
        if menu is MENU:
            return "main"
        g = menu_group(menu)
        if g:
            return "group:" + g
        return next((n for n, m in (("net", NETMENU), ("bt", BTMENU), ("hdmi", HDMI_MENU),
                                   ("aud", AUDMENU)) if menu is m), "")

    def menu_remember(self, menu=None, i=None):
        """Save the row in the cfg, so the next start reopens there (0.8.15)."""
        name = self.menu_key_name(menu)
        if not name:
            return
        v = self.menu_i if i is None else i
        if self.menu_mem.get(name) != v:
            self.menu_mem[name] = v
            self.cfg["menu_pos"] = dict(self.menu_mem)
            self.cfg_dirty = time.monotonic()

    def menu_go(self, menu, i=0):
        """open a menu at its remembered row (0.8.7), keeping this one's row"""
        self.menu_remember()
        name = self.menu_key_name(menu)
        n = self.menu_mem.get(name, i) if name else i
        self.menu, self.menu_i = menu, max(0, min(n, len(menu) - 1))

    def picker_open(self, labels, label, get, set_):
        """0.8.11: every choice of one setting in a scrolling list (one list object, reused)"""
        self.pick_menu[:] = list(labels)
        self.pick = {"label": label, "get": get, "set": set_}
        try:
            cur = int(get())
        except (TypeError, ValueError):
            cur = 0
        self.menu_go(self.pick_menu, cur % len(self.pick_menu))

    def pick_item(self, m, k, labels, get, set_):
        """0.8.11: enter shows every choice; z/c steps one (the old way stays for a quick nudge)"""
        try:
            cur = int(get())
        except (TypeError, ValueError):
            cur = 0
        if k in ("enter", "space"):
            self.picker_open(labels, m, get, set_)
        else:
            set_((cur + (-1 if k in ("left", "z") else 1)) % len(labels))
            self.cfg_dirty = time.monotonic()

    def picker_key(self, k):
        """the picker: f/x scroll, enter applies once, esc cancels"""
        p = self.pick or {}
        if k in ("esc", "tab", "backspace"):
            self.menu_back(p.get("label", "Colours"))
        elif k in ("left", "right", "z", "c"):
            self.menu_i = (self.menu_i + (-1 if k in ("left", "z") else 1)) % len(self.menu)
        elif k in ("enter", "space"):
            p["set"](self.menu_i)
            self.cfg_dirty = time.monotonic()
            self.menu_back(p.get("label", "Colours"))

    def pick_spec(self, m):
        """0.8.11: (labels, get index, set index) for a list-valued row, else None.
        One table for every menu, so all of them open the same scrolling list."""
        def ci(key, n, d=0):
            try:
                return int(self.cfg.get(key, d)) % n
            except (TypeError, ValueError):
                return d

        if m == "Tempo range":
            return [f"\u00b1{x}%" for x in RANGES], lambda: self.range_i, lambda i: setattr(self, "range_i", i)
        if m == "Pitch step":
            return [f"{x:g}%" for x in PITCH_STEPS], lambda: self.pstep_i, lambda i: setattr(self, "pstep_i", i)
        if m == "RB cue source":
            return list(RB_CUE_MODES), lambda: RB_CUE_MODES.index(self.rb_mode), \
                lambda i: setattr(self, "rb_mode", RB_CUE_MODES[i])
        if m == "RB cue priority":
            return list(RB_PRIORITIES), lambda: RB_PRIORITIES.index(self.rb_priority), \
                lambda i: setattr(self, "rb_priority", RB_PRIORITIES[i])
        if m == "Split cue":
            if self.eng.master_bt:
                return None
            return list(SPLIT_LABELS), lambda: self.eng.split, lambda i: setattr(self.eng, "split", i)
        if m == "Phones cue":
            labels = [" + ".join(n for n, f in zip(("A", "B", "Master"), s) if f) or "Off"
                      for s in self.CUE_SETS]
            cur = (int(bool(self.decks[0].pfl)), int(bool(self.decks[1].pfl)), int(bool(MIX.cue_mst)))

            def set_cue(i):
                a, b, mm = self.CUE_SETS[i]
                self.decks[0].pfl, self.decks[1].pfl, MIX.cue_mst = bool(a), bool(b), mm
            return labels, lambda: self.CUE_SETS.index(cur) if cur in self.CUE_SETS else 0, set_cue
        if m == "Controller sound":
            def set_cs(i):
                v = CL_SOUND[i]
                self.cfg["ctl_sound"] = v
                self.cfg_dirty = time.monotonic()
                self.ctl.sound_set(v)
                self.toast({"auto": "Sound goes to the controller when it is plugged in",
                            "manual": "Controller outputs in Audio outputs; nothing switches",
                            "off": "Sound stays on the Cardputer"}[v], 2.5)
            cur = self.ctl.sound()
            return list(CL_SOUND), lambda: CL_SOUND.index(cur) if cur in CL_SOUND else 0, set_cs
        if m == "Controller device":            # 0.8.16: which MIDI card when several are plugged in
            cards = ctl_cards()
            cur = self.cfg.get("ctl_card") or ""

            def set_card(i, cards=cards):
                self.cfg["ctl_card"] = "" if i <= 0 or i - 1 >= len(cards) else cards[i - 1][1]
                self.ctl.close_midi()          # the next scan opens the chosen one
                self.cfg_dirty = time.monotonic()
            return (["Auto"] + [f"{c[1]} ({c[0]})" for c in cards],
                    lambda: next((n + 1 for n, c in enumerate(cards) if c[1] == cur), 0), set_card)
        if m in FXB_ITEMS:
            j = FXB_ITEMS.index(m)

            def set_fx(i, j=j):
                self.fx_buttons[j] = i + 1
                self.cfg["fx_btn"] = list(self.fx_buttons)
                self.cfg_dirty = time.monotonic()
            return list(FX_NAMES[1:]), lambda: self.fx_buttons[j] - 1, set_fx
        if m == "BT buffer":
            def set_btb(i):
                self.btbuf = i
                self.btbuf_apply()
                self.toast("BT buffer: restart the device to apply", 2.0)
            return list(BT_BUF_LABELS), lambda: self.btbuf, set_btb
        if m == "Record start":
            def set_rs(i):
                self.rec_start_i = i
                self.cfg["rec_start"] = i
                self.cfg_dirty = time.monotonic()
                self.toast("Record start: " + REC_STARTS[i], 1.8)
            return list(REC_STARTS), lambda: self.rec_start_i, set_rs
        if m in ("Record type", "Record end"):                # 0.8.20
            kind = m == "Record type"
            labels = REC_KINDS if kind else REC_ENDS
            def set_re(i, kind=kind, labels=labels):
                if kind:
                    self.rec_kind_i = i
                    self.cfg["rec_kind"] = i
                else:
                    self.rec_end_i = i
                    self.cfg["rec_end"] = i
                self.cfg_dirty = time.monotonic()
                self.toast(m + ": " + labels[i], 1.8)
            return list(labels), (lambda: self.rec_kind_i) if kind else (lambda: self.rec_end_i), set_re
        if m == "Speaker":
            names = list(SPEAKERS)

            def set_spk(i):
                self.cfg["speaker"] = names[i]
                self.speaker_apply()
                self.comp_apply()
                self.save_cfg()
            return names, lambda: names.index(self.cfg["speaker"]) if self.cfg["speaker"] in names else 0, set_spk
        if m == "Compressor":
            names = list(COMP_PRESETS) + (["Custom"] if "comp_set" in self.cfg else [])

            def set_comp(i):
                self.cfg["comp"] = names[i]
                self.comp_apply()
                self.save_cfg()
            return names, lambda: names.index(self.cfg["comp"]) if self.cfg["comp"] in names else 0, set_comp
        if m == "Safe buffer":
            names = list(BUFFERS)

            def set_sb(i):
                self.cfg["buffer"] = names[i]
                self.cfg["buffer_user"] = True
                self.cfg.pop("buffer_auto", None)
                if not self.eng.set_buffer(BUFFERS[names[i]]):
                    self.toast("Smaller buffer from the next start", 2.5)
                self.comp_apply()
                self.save_cfg()
            return names, lambda: names.index(self.cfg["buffer"]) if self.cfg["buffer"] in names else 0, set_sb
        if m == "BT codec":
            b = self.btc
            if self.btc_busy or not isinstance(b, tuple) or not b[2]:
                return None
            ch = list(b[2])
            return [c[1] for c in ch], lambda: next((n for n, c in enumerate(ch) if c[0] == b[1]), 0), \
                lambda i: (self.toast(f"Codec {ch[i][1]}: the speaker reconnects", 2.5), self.btc_refresh(ch[i][0]))
        if m in HDMI_MODES:
            def set_hm(i):
                self.hdmi_mode = HDMI_MODES[i]
                self.save_cfg()
                self.toast(f"HDMI {self.hdmi_mode} saved - next launch", 2.5)
            return list(HDMI_MODES), lambda: HDMI_MODES.index(self.hdmi_mode), set_hm
        if m in ("Master", "Phones"):
            f = m.lower()
            know = ["bt:" + bt_norm(self.cfg.get("bt_speaker_name"))] if self.cfg.get("bt_speaker_name") else []
            labels = list(dict.fromkeys(([] if f == "master" else ["off"]) + [d["key"] for d in self.aud_devs]
                                       + know))

            def set_out(i, f=f, labels=labels):
                new = labels[i]
                other = "phones" if f == "master" else "master"
                self.aud[f] = new
                if own_clash(new, self.aud[other]):
                    self.aud[other] = new
                    self.aud_msg = "Same output: no separate cue"
                self.aud_due, self.place_msg_t = time.monotonic() + 0.8, -99.0
            return labels, lambda: labels.index(self.aud[f]) if self.aud[f] in labels else 0, set_out
        if m in ("Master adaptor", "Phones adaptor"):
            f = m.split()[0].lower()
            cur = self.place_of(f)

            def set_rad(i, f=f):
                want = PLACE_CHOICES[i]
                self.cfg["bt_radio"] = dict(self.cfg.get("bt_radio", {}), **{f: want})
                self.save_cfg()
                self.aud_msg = ""
                if self.aud[f].startswith("bt:"):
                    self.place_due = dict(self.place_due or {}, **{f: (time.monotonic() + 1.0, False)})
                else:
                    self.aud_msg = "Used when " + f.title() + " is a Bluetooth output"
            return [PLACE_LABELS[x] for x in PLACE_CHOICES], \
                lambda: PLACE_CHOICES.index(cur) if cur in PLACE_CHOICES else 0, set_rad
        if m == "Colours":
            def set_sch(i):
                self.cols[self.view] = i
                self.set_colours()
                self.bg = self.make_bg()
            return [s[0] for s in SCHEMES[0]], lambda: self.cols[self.view], set_sch
        if m in COLOUR_ITEMS:
            key = COLOUR_ITEMS[m]

            def set_col(i, key=key):
                self.cfg[key] = i
                self.set_colours()
                self.bg = self.make_bg()
            return [n for n, _ in COLOUR_CHOICES], lambda: ci(key, len(COLOUR_CHOICES)), set_col
        if m == "Waveform colours":
            def set_wave(i):
                self.wpal = i
                set_wave_pal(i)
                self.set_wave_cols()
                for d in self.decks:
                    if d.ov is not None:
                        d.ov = self.colour_ov(d.ov[2])
            return [p[0] for p in WAVE_PALS], lambda: self.wpal, set_wave
        return None

    def menu_back(self, name):
        """to the menu that holds the entry `name`, with it selected"""
        self.menu_remember()
        # 0.8.18: the rows of the picker lists (Master, Phones, HDMI modes) are in these menus too
        g = next((g for g in (*GROUPS.values(), AUDMENU, HDMI_MENU, BTMENU, NETMENU) if name in g), MENU)
        self.menu, self.menu_i = g, g.index(name)
        self.menu_remember(g, self.menu_i)

    def help_key(self, k):
        """0.3.104: up/down select, left/right page, esc back to the menu; other keys do nothing"""
        n = len(HELP[self.help_i][1])
        if k in ("up", "f"):
            self.help_row = (self.help_row - 1) % n
        elif k in ("down", "x"):
            self.help_row = (self.help_row + 1) % n
        elif k in ("left", "z", "right", "c"):
            self.help_i = (self.help_i + (-1 if k in ("left", "z") else 1)) % len(HELP)
            self.help_row = self.help_top = 0
        elif k in ("esc", "tab", "backspace"):
            self.mode = "menu"                      # self.menu / menu_i still point at Keys help

    def km_key(self, k):
        """f/x pick, enter then the new key, esc back / cancel"""
        n = len(KM_ACTIONS) + 1                       # row 0: reset
        if self.km_wait:
            if k in KM_FIXED:
                return
            self.km_wait = False
            if k != "esc":
                self.cfg["keymap"] = km_assign(km_load(self.cfg.get("keymap")), KM_ACTIONS[self.km_i - 1][0], k)
                self.save_cfg()
        elif k in ("up", "f"):
            self.km_i = (self.km_i - 1) % n
        elif k in ("down", "x"):
            self.km_i = (self.km_i + 1) % n
        elif k in ("enter", "space"):
            if self.km_i:
                self.km_wait = True
            else:
                self.cfg["keymap"] = {}
                self.save_cfg()
                self.toast("Keys reset", 1.2)
        elif k in ("esc", "tab", "backspace"):
            self.km_ui = False

    def cl_open(self, ui):
        """0.3.190: Set up controller (a new map, learned one control at a time), Test controller, Edit mapping"""
        c = self.ctl
        if c.fd < 0 or not c.card:
            self.toast("Plug in a controller first (USB)", 2.0)
            return
        self.cl = {"ui": ui, "i": 0, "top": 0, "wait": ui == "setup", "t": 0.0, "log": [], "ign": set(),
                   "map": {} if ui == "setup" else {k: list(v) for k, v in (c.lprof or {}).items()}}

    def cl_save(self):
        cl, c = self.cl, self.ctl
        if not c.card:
            return
        prof = self.cfg.setdefault("ctl_prof", {})
        if cl["map"]:
            prof[c.card[1]] = {k: list(v) for k, v in cl["map"].items()}
        else:
            prof.pop(c.card[1], None)
        self.cfg_dirty = time.monotonic()
        c.load_prof()

    def cl_midi(self, st, d1, d2):
        """0.3.190: (from Ctl.handle) a message while one of the controller pages is open"""
        cl, kind = self.cl, st & 0xF0
        if kind == 0x80:
            kind, d2 = 0x90, 0
        key = cl_key(st, d1)
        if cl["ui"] == "test":
            c = self.ctl
            if kind == 0xB0 and (key[0], key[1] - 0x20) in (c.lmap or {}):
                return                              # the low half of a 14-bit control: not shown
            fid = (c.lmap or {}).get(key)
            what = CL_BY_ID[fid][1] if fid else "built-in map" if c.ddj and c.lmap is None else "-"
            line = (cl_text(st, d1, d2), what)
            if cl["log"] and cl["log"][-1][1] == what and kind != 0x90:
                cl["log"][-1] = line                # a knob turning: one line
            else:
                cl["log"] = (cl["log"] + [line])[-7:]
            return
        if not cl["wait"] or cl["i"] < (cl["ui"] == "edit"):
            return
        now = time.monotonic()
        if now < cl["t"] or (cl["ui"] == "setup" and key in cl["ign"]):
            return
        f = CL_FUNCS[cl["i"] - (cl["ui"] == "edit")]
        mode, inv = None, 0
        if f[2] == "b":
            mode = "n" if kind == 0x90 and d2 > 0 else "c" if kind == 0xB0 and d2 in (0, 127) else None
            inv = 1 if kind == 0xB0 and d2 == 0 else 0     # a button that sends 0 when pressed
        elif f[2] == "a":
            mode = "a" if kind == 0xB0 else "p" if kind == 0xE0 else None
        elif kind == 0xB0 and d2 not in (0, 64):
            mode = "r64" if 32 < d2 < 96 else "r2"
        if mode is None:
            return
        m = cl["map"]
        for k2 in [k2 for k2, v in m.items() if cl_key(v[0], v[1]) == key]:
            del m[k2]                               # one control, one job
        m[f[0]] = [cl_status(st), key[1], mode, inv]
        cl["ign"].update({key, (key[0], key[1] + 0x20)})
        cl["t"] = now + 0.5
        if cl["ui"] == "edit":
            cl["wait"] = False
            self.cl_save()
            self.toast(f"{f[1]}: {cl_text(*key)}", 1.2)
            return
        cl["i"] += 1
        if cl["i"] >= len(CL_FUNCS):
            self.cl_done()

    def cl_done(self):
        cl = self.cl
        if cl["map"]:
            self.cl_save()
            self.toast(f"Controller saved: {len(cl['map'])} of {len(CL_FUNCS)} controls. Try them here", 3.0)
            self.cl = {"ui": "test", "i": 0, "top": 0, "wait": False, "t": 0.0, "log": [], "ign": set(),
                       "map": cl["map"]}
        else:
            self.cl = None

    def cl_key(self, k):
        cl = self.cl
        ui = cl["ui"]
        back = k in ("esc", "tab", "backspace")
        if ui == "setup":
            if back:
                self.cl_done()
            elif k in ("right", "c", "enter", "space"):
                cl["i"] += 1                        # skip: the controller has none
                if cl["i"] >= len(CL_FUNCS):
                    self.cl_done()
            elif k in ("left", "z"):
                cl["i"] = max(0, cl["i"] - 1)
                cl["ign"].discard(cl_key(*cl["map"].get(CL_FUNCS[cl["i"]][0], [0, 0])[:2]))
            return
        if ui == "test":
            if back or k in ("enter", "space"):
                self.cl = None
            return
        n = len(CL_FUNCS) + 1                       # edit: row 0: the built-in map / forget
        if cl["wait"]:
            if back or k in ("enter", "space"):
                cl["wait"] = False
            return
        if k in ("up", "f"):
            cl["i"] = (cl["i"] - 1) % n
        elif k in ("down", "x"):
            cl["i"] = (cl["i"] + 1) % n
        elif back:
            self.cl = None
        elif k in ("enter", "space"):
            if cl["i"]:
                cl["wait"], cl["t"] = True, 0.0
            else:
                cl["map"] = {}
                self.cl_save()
                self.toast("DDJ-SB2: its built-in map" if self.ctl.ddj else "Controller forgotten", 1.6)
        elif cl["i"] and k in ("left", "z", "right", "c"):
            fid = CL_FUNCS[cl["i"] - 1][0]
            if fid not in cl["map"]:
                return
            if k in ("left", "z"):
                del cl["map"][fid]
            elif CL_BY_ID[fid][2] in ("a", "r"):
                cl["map"][fid][3] ^= 1
            self.cl_save()

    def draw_cl(self, dr):
        """0.3.190: the controller pages: the list of controls (setup, edit) or the messages (test)"""
        def lcd(x, y, t, col, cols):
            dm_text(dr, x, y, t[:cols], cols, col)

        cl, c = self.cl, self.ctl
        ui = cl["ui"]
        dr.rectangle((0, 0, W - 1, H - 1), fill=BG)
        dr.rectangle((0, 0, W - 1, 14), fill=PANEL)
        lcd(4, 3, {"setup": "SET UP CONTROLLER", "test": "TEST CONTROLLER", "edit": "EDIT MAPPING"}[ui], DECK_COL[0], 17)
        name = c.cname if c.fd >= 0 else "unplugged"
        lcd(W - 3 - min(len(name), 14) * 6, 3, name, DIM, 14)
        y = H - 24
        if ui == "test":
            if not cl["log"]:
                lcd(4, 30, "Press or move a control", TXT, 52)
            for r, (t, what) in enumerate(cl["log"]):
                yy = 18 + r * 17
                last = r == len(cl["log"]) - 1
                lcd(4, yy + 3, t, SEL_TXT if last else DIM, 17)
                lcd(112, yy + 3, what, CUE_COL if last and what != "-" else DIM, 34)
            dr.rectangle((0, y, W - 1, H - 1), fill=PANEL)
            lcd(4, y + 2, "Nothing acts on this page", TXT, 52)
            lcd(4, y + 13, "esc back", DIM, 52)
            return
        edit = ui == "edit"
        n, rows = len(CL_FUNCS) + edit, 8
        cur = cl["i"]
        top = max(0, min(cur - rows // 2, n - rows))
        for r in range(rows):
            i, yy = top + r, 16 + r * 16
            if i >= n:
                break
            sel = i == cur
            if sel:
                dr.rectangle((0, yy, W - 1, yy + 15), fill=SEL_BG)
            col = SEL_TXT if sel else SUB_TXT
            if edit and not i:
                lcd(4, yy + 3, "Use the built-in map" if c.ddj else "Forget this controller", col, 30)
                continue
            fid, label, fk, _ = CL_FUNCS[i - edit]
            v = cl["map"].get(fid)
            if sel and cl["wait"]:
                t, tc = {"b": "press it", "a": "move it", "r": "turn it"}[fk], CUE_COL
            elif v:
                t, tc = cl_text(v[0], v[1]) + (" inv" if v[3] else ""), SEL_TXT
            else:
                t, tc = ("built in" if c.ddj and edit and not cl["map"] else "-"), DIM
            lcd(4, yy + 3, label, col, 20)
            lcd(W - 3 - len(t[:16]) * 6, yy + 3, t, tc, 16)
        pos = f"{cur + 1 - edit}/{len(CL_FUNCS)}" if cur >= edit else ""
        dr.rectangle((0, y, W - 1, H - 1), fill=PANEL)
        if ui == "setup":
            lcd(4, y + 2, f"{pos}  press, move or turn it", TXT, 52)
            lcd(4, y + 13, "c skip  z back  esc save + stop", DIM, 52)
        elif cl["wait"]:
            lcd(4, y + 2, "Press, move or turn the control", TXT, 52)
            lcd(4, y + 13, "esc cancels", DIM, 52)
        else:
            lcd(4, y + 2, "enter learn  z clear  c invert", TXT, 52)
            lcd(4, y + 13, f"esc back  {pos}", DIM, 52)

    def draw_km(self, dr):
        def lcd(x, y, t, col, cols):
            dm_text(dr, x, y, t[:cols], cols, col)

        table = km_load(self.cfg.get("keymap"))
        n, rows = len(KM_ACTIONS) + 1, 8
        dr.rectangle((0, 0, W - 1, H - 1), fill=BG)
        dr.rectangle((0, 0, W - 1, 14), fill=PANEL)
        lcd(4, 3, "REMAP KEYS", DECK_COL[0], 10)
        lcd(70, 3, "mixer only", DIM, 10)
        pos = f"{self.km_i + 1}/{n}"
        lcd(W - 3 - len(pos) * 6, 3, pos, DIM, len(pos))
        top = max(0, min(self.km_i - rows // 2, n - rows))
        for r in range(rows):
            i, y = top + r, 16 + r * 16
            sel = i == self.km_i
            if sel:
                dr.rectangle((0, y, W - 1, y + 15), fill=SEL_BG)
            col = SEL_TXT if sel else SUB_TXT
            if not i:
                lcd(4, y + 3, "Reset all keys", col, 26)
                continue
            action, label = KM_ACTIONS[i - 1]
            key = km_key_of(table, action)
            text = "press a key" if sel and self.km_wait else KM_NAMES.get(key, key.upper())
            lcd(4, y + 3, label, col, 26)
            lcd(220, y + 3, text, SEL_TXT if key != action else CUE_COL, 15)
        y = H - 24
        dr.rectangle((0, y, W - 1, H - 1), fill=PANEL)
        lcd(4, y + 2, "Press the new key" if self.km_wait else "f/x pick  enter change", TXT, 52)
        lcd(4, y + 13, "esc cancels" if self.km_wait else "keys swap places  esc back", DIM, 52)

    # -- 0.7.0: lead synth ---------------------------------------------------------------
    def syn_load(self):
        """the saved pattern and knobs, made safe; a saved play state never auto-starts"""
        s = {k: (list(v) if isinstance(v, list) else v) for k, v in SYN_DEFAULT.items()}
        d = self.cfg.get("synth")
        if isinstance(d, dict) and not d.get("lead"):
            d = None                                  # 0.8.2: the old bass bank becomes a lead tune
        if isinstance(d, dict):
            for k in ("on", "sync"):
                if isinstance(d.get(k), bool):
                    s[k] = d[k]
            if isinstance(d.get("wave"), int) and not isinstance(d.get("wave"), bool):
                s["wave"] = 1 if d["wave"] else 0
            for k in ("bpm",):
                v = d.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    s[k] = float(max(40, min(300, v)))
            for k in ("level", "cutoff", "res", "env", "decay", "accent", "slide", "gate"):
                v = d.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    s[k] = float(max(0, min(1, v)))
            v = d.get("notes")
            if (isinstance(v, list) and 1 <= len(v) <= SYN_STEPS
                    and all(isinstance(x, int) and not isinstance(x, bool) for x in v)):
                n = len(v)
                s["notes"] = [max(24, min(84, x)) for x in v]
                for k, default in (("gates", 1), ("acc", 0), ("slides", 0)):
                    w = d.get(k)
                    if (isinstance(w, list) and len(w) == n
                            and all(isinstance(x, int) and not isinstance(x, bool) for x in w)):
                        s[k] = [1 if x else 0 for x in w]
                    else:
                        s[k] = [default] * n
        if not isinstance(d, dict) and SYN_PRESETS:
            p = SYN_PRESETS[0]
            s["notes"] = list(p["notes"])
            s["gates"] = list(p["gates"])
            s["acc"] = list(p["acc"])
            s["slides"] = list(p["slides"])
            s.update(p["sound"])
        s["lead"] = 1
        s["play"] = False
        return s

    def syn_apply(self, dirty=True):
        """push the page's settings into the shared DjMix the audio thread reads"""
        s, m = self.syn, MIX
        m.syn_on = int(bool(s["on"]))
        m.syn_play = int(bool(s["play"]))
        m.syn_sync = int(bool(s["sync"]))
        m.syn_wave = 1 if s["wave"] else 0
        m.syn_bpm = float(s["bpm"])
        m.syn_level = float(s["level"])
        m.syn_cutoff = float(s["cutoff"])
        m.syn_res = float(s["res"])
        m.syn_env = float(s["env"])
        m.syn_decay = float(s["decay"])
        m.syn_accent = float(s["accent"])
        m.syn_slide = float(s["slide"])
        m.syn_gate = float(s["gate"])
        n = len(s["notes"])
        m.syn_len = n
        for i in range(n):
            m.syn_note[i] = int(s["notes"][i])
            m.syn_gate_s[i] = int(bool(s["gates"][i]))
            m.syn_acc[i] = int(bool(s["acc"][i]))
            m.syn_slide_s[i] = int(bool(s["slides"][i]))
        if dirty:
            self.cfg_dirty = time.monotonic()         # the pattern and knobs are saved half a second later

    def syn_open(self):
        self.mode = "synth"
        self.syn_row, self.syn_step = 0, 0
        self.syn_follow = True
        self.syn_pick, self.syn_pick_top = None, 0
        self.syn_live, self.syn_live_key = {}, None
        self.syn_swallow.clear()
        MIX.syn_live_on = 0

    def syn_close(self):
        self.syn_swallow = set(self.syn_live)          # their releases must not act on the decks below
        self.syn_live, self.syn_live_key = {}, None
        MIX.syn_live_on = 0
        self.mode = "menu"                            # back to the row that opened the page

    def syn_toggle(self):
        s = self.syn
        s["play"] = not s["play"]
        if s["play"]:
            s["on"] = True
            self.syn_follow = True
        self.syn_apply()
        self.toast(("Lead playing" + ("  sync" if s["sync"] else "")) if s["play"] else "Lead stopped", 1.2)

    def syn_pick_open(self):
        """TAB: the pattern library. A live key held now must not cue a deck on release."""
        self.syn_swallow = set(self.syn_live)
        self.syn_live, self.syn_live_key = {}, None
        MIX.syn_live_on = 0
        self.syn_pick, self.syn_pick_top = 0, 0

    def syn_pick_key(self, k, v):
        if v == 0:
            return
        n = len(SYN_PRESETS)
        if k in ("esc", "tab", "backspace"):
            self.syn_pick = None
        elif k in ("up", "f", "left", "z"):
            self.syn_pick = (self.syn_pick - 1) % n
        elif k in ("down", "x", "right", "c"):
            self.syn_pick = (self.syn_pick + 1) % n
        elif k in ("enter", "space"):
            self.syn_load_preset(self.syn_pick)

    def syn_load_preset(self, i):
        p = SYN_PRESETS[i % len(SYN_PRESETS)]
        for k in ("notes", "gates", "acc", "slides"):
            self.syn[k] = list(p[k])
        self.syn.update(p["sound"])
        self.syn_step, self.syn_follow = 0, True
        self.syn_pick = None
        self.syn_apply()
        self.toast("Lead: " + p["name"], 1.4)

    def syn_adjust(self, field, delta):
        s = self.syn
        if field == "bpm":
            s["bpm"] = round(float(max(40, min(300, s["bpm"] + delta))), 1)
        else:
            s[field] = round(float(max(0, min(1, s[field] + delta))), 2)
        self.syn_apply()

    def synth_key(self, k, v):
        s = self.syn
        if self.syn_pick is not None:
            self.syn_pick_key(k, v)
            return
        if v == 0:
            self.syn_release(k)
            return
        if k == "tab" and v == 1:
            self.syn_pick_open()
            return
        if k == "esc" and v:
            self.syn_close()
            return
        if k == "space" and v == 1:
            self.syn_toggle()
            return
        if k in ("up", "down") and v in (1, 2):
            n = len(SYN_PARAMS) + 1
            self.syn_row = (self.syn_row + (-1 if k == "up" else 1)) % n
            return
        if k in ("left", "right") and v in (1, 2):
            if self.syn_row == 0:
                n = len(s["notes"])
                self.syn_step = (self.syn_step + (-1 if k == "left" else 1)) % n
                self.syn_follow = False
            else:
                field = SYN_PARAMS[self.syn_row - 1][1]
                step = 1 if field == "bpm" else 0.04
                self.syn_adjust(field, -step if k == "left" else step)
            return
        if k in ("backspace", "0") and v in (1, 2):
            d = 1 if k == "backspace" else -1
            if self.syn_row == 0:
                i = self.syn_step
                s["notes"][i] = max(24, min(84, s["notes"][i] + d))
                self.syn_apply()
            else:
                field = SYN_PARAMS[self.syn_row - 1][1]
                self.syn_adjust(field, (1 if field == "bpm" else 0.05) * d)
            return
        if k in ("z", "x") and v in (1, 2):
            i = self.syn_step
            s["notes"][i] = max(24, min(84, s["notes"][i] + (-12 if k == "z" else 12)))
            self.syn_apply()
            return
        if k in ("minus", "equal") and v in (1, 2):
            self.syn_live_oct = max(24, min(84, self.syn_live_oct + (-12 if k == "minus" else 12)))
            return
        if k in ("comma", "dot") and v in (1, 2):
            n = len(s["notes"])
            pages = max(1, (n + SYN_PAGE - 1) // SYN_PAGE)
            page = (self.syn_step // SYN_PAGE + (-1 if k == "comma" else 1)) % pages
            self.syn_step, self.syn_follow = page * SYN_PAGE, False
            return
        if v != 1:
            return
        i = self.syn_step
        if k == "enter":
            if self.syn_row == 0:
                s["gates"][i] = 0 if s["gates"][i] else 1
            else:
                field = SYN_PARAMS[self.syn_row - 1][1]
                s[field] = SYN_DEFAULT[field]
            self.syn_apply()
            return
        if k == "1":
            s["acc"][i] = 0 if s["acc"][i] else 1
            self.syn_apply()
        elif k == "2":
            s["slides"][i] = 0 if s["slides"][i] else 1
            self.syn_apply()
        elif k == "3":
            s["wave"] = 0 if s["wave"] else 1
            self.syn_apply()
            self.toast("Lead wave: " + ("square" if s["wave"] else "saw"), 0.9)
        elif k == "4":
            s["sync"] = not s["sync"]
            self.syn_apply()
            self.toast("Lead sync: " + ("master" if s["sync"] else "own tempo"), 0.9)
        elif k == "5":
            s["on"] = not s["on"]
            self.syn_apply()
            self.toast("Lead " + ("on" if s["on"] else "muted"), 0.9)
        elif k in dict(SYN_LIVE):
            off = dict(SYN_LIVE)[k]
            note = self.syn_live_oct + off
            self.syn_live[k] = note
            self.syn_live_key = k
            if not s["on"]:
                s["on"] = True
            MIX.syn_on = 1
            MIX.syn_live_note = note
            MIX.syn_live_acc = 1 if ("leftshift" in self.down or "rightshift" in self.down) else 0
            MIX.syn_live_slide = 0
            MIX.syn_live_on = 1

    def syn_release(self, k):
        """a held live key let go; the page may already have closed"""
        if k not in self.syn_live:
            return
        self.syn_live.pop(k, None)
        if k != self.syn_live_key:
            return
        if self.syn_live:
            self.syn_live_key = next(iter(self.syn_live))
            MIX.syn_live_note = self.syn_live[self.syn_live_key]
        else:
            self.syn_live_key = None
            MIX.syn_live_on = 0

    def draw_syn_presets(self, dr):
        """the tune library: 8 rows at a time, selected name and a tiny A/B preview"""
        dr.rectangle((0, 0, W - 1, H - 1), fill=BG)
        dr.rectangle((0, 0, W - 1, 14), fill=PANEL)
        dr.text((4, 2), "LEAD TUNES", font=F10B, fill=CUE_COL)
        n = len(SYN_PRESETS)
        i = self.syn_pick = min(self.syn_pick, n - 1)
        pos = f"{i + 1}/{n}"
        dr.text((W - 4 - dr.textlength(pos, font=F9B), 3), pos, font=F9B, fill=DIM)
        rows, rh, y0 = 8, 16, 16
        top = min(max(self.syn_pick_top, i - rows + 1), i, max(0, n - rows))
        self.syn_pick_top = top = max(0, top)
        for r in range(min(rows, n - top)):
            j = top + r
            p, y = SYN_PRESETS[j], y0 + r * rh
            sel = j == i
            if sel:
                dr.rectangle((0, y, W - 1, y + rh - 1), fill=SEL_BG)
            dr.text((4, y + 3), f"{j + 1:02d}", font=F7B, fill=DIM)
            dr.text((24, y + 2), fit_text(dr, p["name"], F9B, 180), font=F9B,
                    fill=SEL_TXT if sel else SUB_TXT)
            np = len(p["notes"])
            for st in range(np):
                on = p["gates"][st]
                col = CUE_COL if p["acc"][st] else SYNC_COL if p["slides"][st] else PLAY_COL if on else FAINT
                h = 2 + int(max(0, min(60, p["notes"][st] - 24)) / 60 * 8) if on else 1
                x = 232 + int(st * 76 / np)
                dr.rectangle((x, y + 12 - h, x + max(1, 76 // np - 1), y + 11), fill=col)
        if top > 0:
            dr.polygon(((W - 9, y0 + 5), (W - 5, y0 + 1), (W - 1, y0 + 5)), fill=DIM)
        if top + rows < n:
            yb = y0 + rows * rh
            dr.polygon(((W - 9, yb - 6), (W - 5, yb - 2), (W - 1, yb - 6)), fill=DIM)
        y = H - 24
        dr.rectangle((0, y, W - 1, H - 1), fill=PANEL)
        dr.text((4, y + 2), "f/x pick   enter load   esc back", font=F8, fill=TXT)
        dr.text((4, y + 13), "orange accent   blue slide   enter: tune + sound",
                font=F8, fill=DIM)

    def draw_synth(self, dr):
        if self.syn_pick is not None:
            self.draw_syn_presets(dr)
            return
        s, m = self.syn, MIX
        dr.rectangle((0, 0, W - 1, H - 1), fill=BG)
        dr.rectangle((0, 0, W - 1, 14), fill=PANEL)
        dr.text((4, 2), "LEAD", font=F10B, fill=CUE_COL)
        md = self.decks[m.master & 1]
        bpm = md.eff_bpm() if (s["sync"] and md.loaded and md.playing) else s["bpm"]
        bpm_txt = ("SYNC " if s["sync"] and md.loaded and md.playing else "") + f"{bpm:5.1f} BPM"
        dr.text((W - 4 - dr.textlength(bpm_txt, font=F9B), 3), bpm_txt, font=F9B,
                fill=SYNC_COL if s["sync"] and md.loaded and md.playing else DIM)
        st = "MUTE" if (m.syn_play and not m.syn_on) else "PLAY" if m.syn_play else "STOP"
        dr.text((W - 8 - dr.textlength(bpm_txt, font=F9B) - dr.textlength(st, font=F9B), 3), st, font=F9B,
                fill=CUE_COL if st == "MUTE" else PLAY_COL if st == "PLAY" else FAINT)
        n = len(s["notes"])
        pages = max(1, (n + SYN_PAGE - 1) // SYN_PAGE)
        cur = m.syn_cur if m.syn_play else -1
        page = cur // SYN_PAGE if (m.syn_play and self.syn_follow and cur >= 0) else self.syn_step // SYN_PAGE
        page = min(max(page, 0), pages - 1)
        pglab = "ABCD"[page] if pages <= 4 else f"{page + 1}/{pages}"
        dr.text((64, 3), pglab, font=F9B, fill=DIM)
        x0, y0, cw, ch = 0, 17, 20, 36
        for k in range(SYN_PAGE):
            i = page * SYN_PAGE + k
            if i >= n:
                break
            x = x0 + k * cw
            on = bool(s["gates"][i])
            sel = i == self.syn_step
            dr.rectangle((x, y0, x + cw - 2, y0 + ch - 1), fill=CELL_ON if on else CELL_OFF,
                         outline=CELL_SEL if sel else CELL_LINE)
            if i == cur:
                dr.rectangle((x + 1, y0 + 1, x + cw - 3, y0 + 3), fill=PLAY_COL)
            dr.text((x + 1, y0 + 2), f"{i + 1:02d}", font=F7B, fill=DIM)
            if on:
                note = s["notes"][i]
                name = SYN_NAMES[note % 12]
                dr.text((x + 1, y0 + 13), name, font=F7B, fill=TXT)
                dr.text((x + len(name) * 6, y0 + 13), str(note // 12 - 1), font=F7B, fill=CUE_COL)
            else:
                dr.text((x + 1, y0 + 13), "--", font=F7B, fill=FAINT)
            if s["acc"][i]:
                dr.ellipse((x + 3, y0 + 29, x + 7, y0 + 33), fill=CUE_COL)
            if s["slides"][i]:
                dr.text((x + 11, y0 + 27), "~", font=F9B, fill=SYNC_COL)
        y = 55
        for r, (label, field) in enumerate(SYN_PARAMS):
            yy = y + r * 10
            sel = self.syn_row == r + 1
            if sel:
                dr.rectangle((0, yy - 1, W - 1, yy + 8), fill=SEL_BG)
            dr.text((4, yy - 1), label, font=F8, fill=TXT if sel else DIM)
            val = s[field]
            frac = (val - 40) / 260 if field == "bpm" else val
            bx, bw = 70, 180
            dr.rectangle((bx, yy, bx + bw - 1, yy + 5), fill=(40, 40, 52))
            n = int(round(bw * max(0.0, min(1.0, frac))))
            if n:
                dr.rectangle((bx, yy, bx + n - 1, yy + 5), fill=SYNC_COL if field == "bpm" else CUE_COL)
            t = f"{val:3.0f} BPM" if field == "bpm" else f"{val * 100:3.0f}"
            dr.text((W - 4 - dr.textlength(t, font=F8), yy - 1), t, font=F8, fill=TXT if sel else DIM)
        ky = 127
        dr.rectangle((0, ky, W - 1, ky + 18), fill=PANEL)
        for i, (k, off) in enumerate(SYN_LIVE):
            x = i * 20
            note = self.syn_live_oct + off
            held = bool(m.syn_live_on) and m.syn_live_note == note
            dr.rectangle((x, ky, x + 18, ky + 17), fill=KEY_ON if held else KEY_OFF,
                         outline=PLAY_COL if held else LINE)
            dr.text((x + 2, ky + 1), k.upper(), font=F7B, fill=PLAY_COL if held else TXT)
            dr.text((x + 2, ky + 9), SYN_NAMES[note % 12], font=F7B, fill=DIM)
        dr.rectangle((0, 148, W - 1, H - 1), fill=PANEL)
        dr.text((4, 149), f"KEYS {syn_note_name(self.syn_live_oct)}  1 accent  2 slide  3 wave  4 sync  5 mute",
                font=F8, fill=DIM)
        dr.text((4, 159), "space play  enter note  tab tunes  ,/. page  z/x oct  del/0  esc", font=F8, fill=DIM)

    def menu_key(self, k):
        if self.cl is not None:
            self.cl_key(k)
            return
        if self.km_ui:
            self.km_key(k)
            return
        if self.am_ui:
            self.am_key(k)
            return
        if self.geq_ui:
            self.geq_key(k)
            return
        if self.ask is not None:
            self.ask_key(k)
            return
        if self.pw is not None:                 # 0.8.13: the admin password dialog owns the keys
            self.pw_key(k)
            return
        if self.scan is not None:
            self.scan_key(k)
            return
        if self.bt["ui"] == "scan":
            self.bt_scan_key(k)
            return
        if self.bt["ui"] == "devices":
            self.bt_devices_key(k)
            return
        if k in ("up", "f"):
            self.menu_i = (self.menu_i - 1) % len(self.menu)
        elif k in ("down", "x"):
            self.menu_i = (self.menu_i + 1) % len(self.menu)
        elif k in ("enter", "space", "left", "right", "z", "c") and \
                self.pick_spec(self.menu[self.menu_i]) is not None:
            m = self.menu[self.menu_i]                 # 0.8.11: every list row opens the same picker
            self.pick_item(m, k, *self.pick_spec(m))
        elif k in ("esc", "tab", "backspace") and self.menu is NETMENU:
            self.menu_back("Network")
        elif k in ("esc", "tab", "backspace") and self.menu is BTMENU:
            self.menu_back("Bluetooth audio")
        elif k in ("esc", "tab", "backspace") and self.menu is HDMI_MENU:
            self.menu_back("HDMI output")
        elif k in ("esc", "tab", "backspace") and menu_group(self.menu):
            self.menu_back(menu_group(self.menu))
        elif k in ("esc", "tab", "backspace") and self.menu is AUDMENU:
            self.menu_back("Audio outputs")
        elif self.menu is self.pick_menu and k in (
                "esc", "tab", "backspace", "left", "right", "z", "c", "enter", "space"):
            self.picker_key(k)
        elif k in ("esc", "tab"):
            self.menu_remember()                           # reopen where you left
            self.mode = "mix"
        elif self.menu is NETMENU and k in ("enter", "space", "left", "right", "z", "c"):
            self.net_menu_key(self.menu[self.menu_i], k)
        elif self.menu is BTMENU and k in ("enter", "space", "left", "right", "z", "c"):
            self.bt_menu_key(self.menu[self.menu_i], k)
        elif self.menu is HDMI_MENU and k in ("enter", "space", "left", "right", "z", "c"):
            self.hdmi_menu_key(self.menu[self.menu_i], k)
        elif self.menu is AUDMENU and k in ("enter", "space", "left", "right", "z", "c"):
            self.aud_menu_key(self.menu[self.menu_i], k)
        elif k in ("enter", "space", "left", "right", "z", "c"):
            m = self.menu[self.menu_i]
            if m in GROUPS:
                self.menu_go(GROUPS[m])
                if m == "Bluetooth":
                    self.btc = None
                    self.btc_refresh()
            elif m in GAIN_ITEMS:
                self.gain_step(GAIN_ITEMS.index(m),
                               None if k in ("enter", "space") else -0.5 if k in ("left", "z") else 0.5)
            elif m == "BT codec":
                self.btc_step(-1 if k in ("left", "z") else 1)
            elif m == "Back":
                self.menu_back(menu_group(self.menu))
            elif m == "Equaliser":
                self.geq_ui = True
            elif m == "Auto mix":
                self.am_ui, self.am_i = "list", self.cfg["automix_i"]
                self.am_del = (-1, 0.0)
            elif m in AUDIO_ITEMS:
                self.audio_menu_key(m, k)
            elif m == "Network":
                self.menu_go(NETMENU)
            elif m == "Bluetooth audio":
                self.menu_go(BTMENU)
                self.bt_status_start(True)
                if self.bt_on and not (self.bt["status"] or {}).get("sink") and not self.bt["routed"]:
                    self.bt_scan_start()        # 0.3.162: look for speakers as soon as the page opens (not beside a playing speaker)
            elif m == "HDMI output":
                self.menu_go(HDMI_MENU, HDMI_MODES.index(self.hdmi_mode))
            elif m == "Audio outputs":
                self.menu_go(AUDMENU)
                self.aud_refresh()
            elif m == "Resume":
                self.menu_remember()
                self.mode = "mix"
            elif m == "Controller sound":            # 0.3.190
                cur = self.ctl.sound()
                v = CL_SOUND[(CL_SOUND.index(cur) + (-1 if k in ("left", "z") else 1)) % len(CL_SOUND)]
                self.cfg["ctl_sound"] = v
                self.cfg_dirty = time.monotonic()
                self.ctl.sound_set(v)
                self.toast({"auto": "Sound goes to the controller when it is plugged in",
                            "manual": "Controller outputs in Audio outputs; nothing switches",
                            "off": "Sound stays on the Cardputer"}[v], 2.5)
            elif m in ("Set up controller", "Test controller", "Edit mapping"):
                self.cl_open({"Set up controller": "setup", "Test controller": "test", "Edit mapping": "edit"}[m])
            elif m in FXB_ITEMS:
                j, n = FXB_ITEMS.index(m), len(FX_NAMES) - 1
                self.fx_buttons[j] = (self.fx_buttons[j] - 1 + (-1 if k in ("left", "z") else 1)) % n + 1
                self.cfg["fx_btn"] = list(self.fx_buttons)
                self.cfg_dirty = time.monotonic()
            elif m == "Phones cue":
                self.phones_cue_step(-1 if k in ("left", "z") else 1)
            elif m == "Phones volume":
                self.phones_vol(-1 if k in ("left", "z") else 1, wrap=k in ("enter", "space"))
            elif m == "BT volume":
                self.btv_step(-1 if k in ("left", "z") else 1)
            elif m == "BT buffer":
                self.btbuf = (self.btbuf + (-1 if k in ("left", "z") else 1)) % len(BT_BUF_LABELS)
                self.btbuf_apply()
                self.toast("BT buffer: restart the device to apply", 2.0)
            elif m in ("Internal BT", "USB BT"):
                kind = "internal" if m == "Internal BT" else "usb"
                if k in ("enter", "space"):
                    self.radio_toggle(kind, prefer=True)   # 0.8.7: use it (on if needed)
                elif k in ("left", "right", "z", "c"):
                    self.radio_toggle(kind)                 # on / off
                else:
                    self.radio["msg"] = "enter: use it  z/c: on/off"
            elif m in RADIOS:
                key, dflt = RADIOS[m]
                name, kind = m.replace(" while DJ", ""), key[:-4]
                if self.radio_ok is None:
                    self.toast("Still checking", 1.5)
                elif kind not in self.radio_ok and not self.cfg.get(key, dflt):
                    self.toast(f"{name}: not allowed without admin rights", 3.0)
                else:
                    self.cfg[key] = off = not self.cfg.get(key, dflt)
                    if off and key in ("lan_off", "wifi_off"):
                        self.toast(f"{name} off while DJ: remote links over it drop", 3.0)
                    else:
                        self.toast(f"{name} {'off' if off else 'on'} while DJ runs", 2.0)
                    self.radios_apply(name, kind)
            elif m == "Real-time":
                self.toast("Sound thread priority: set by the system", 2.5)
            elif m == "File server":
                self.toast("Stopping it needs admin rights", 2.5)
            elif m in ("Pop ups", "All"):
                self.cfg["popups"] = new = not self.cfg.get("popups", False)
                for _k in POPUP_KINDS:
                    self.popup_on[_k] = new
                self.cfg["popup_on"] = dict(self.popup_on)
                self.toast_msg = ""
            elif m in POPUP_KINDS:
                self.popup_on[m] = not self.popup_on.get(m, False)
                self.cfg["popup_on"] = dict(self.popup_on)
            elif m == "Split cue":
                if self.eng.master_bt:
                    self.toast("Split cue is for headphones on the jack: off with a Bluetooth master", 3.0)
                else:
                    self.eng.split = (self.eng.split + 1) % len(SPLIT_LABELS)
            elif m == "Quantize":
                self.quant = not self.quant
            elif m == "Recording":
                self.menu_go(GROUPS["Recording"])
            elif m == "Record start":
                step = -1 if k in ("left", "z") else 1
                self.rec_start_i = (self.rec_start_i + step) % len(REC_STARTS)
                self.cfg["rec_start"] = self.rec_start_i
                self.cfg_dirty = time.monotonic()
                self.toast("Record start: " + REC_STARTS[self.rec_start_i], 1.8)
            elif m == "Start recording" and k in ("enter", "space"):
                self.rec_begin_ui()
            elif m == "End recording" and k in ("enter", "space"):
                self.rec_end_ui()
            elif m in ("Reset devices", "Fix BT audio") and k in ("enter", "space"):
                self.ask_what, self.ask = ("fix" if m == "Fix BT audio" else "reset"), 0
            elif m == "RB cue source":
                i = RB_CUE_MODES.index(self.rb_mode)
                self.rb_mode = RB_CUE_MODES[(i + 1) % len(RB_CUE_MODES)]
            elif m == "RB cue priority":
                i = RB_PRIORITIES.index(self.rb_priority)
                self.rb_priority = RB_PRIORITIES[(i + 1) % len(RB_PRIORITIES)]
            elif m == "Tempo range":
                self.range_i = (self.range_i + 1) % len(RANGES)
            elif m == "Pitch step":
                self.pstep_i = (self.pstep_i + (-1 if k in ("left", "z") else 1)) % len(PITCH_STEPS)
            elif m == "Waveform zoom":
                self.zoom = (self.zoom + 1) % len(ZOOMS)
            elif m == "Analyse all":
                if self.jobs.bulk_on:
                    self.jobs.bulk_stop()
                else:
                    self.jobs.bulk_start(MUSIC)
            elif m == "Dropouts":
                self.toast(self.drops.last or "No dropouts since start", 3.0)
            elif m == "Remap keys":
                self.km_ui, self.km_i, self.km_wait = True, 0, False
            elif m == "Keys help":
                self.mode, self.help_i = "help", 0
                self.help_row = self.help_top = 0
            elif m == "Quit":
                # 0.3.101 / 0.3.124: a quit from the menu asks first while saving or playing
                if self.vid.saving or any(d.playing for d in self.decks):
                    self.quit_ask = 0            # default = keep open
                else:
                    self.run = False
            self.save_cfg()

    # -- esc > Audio settings
    def comp_values(self):
        """(threshold, ratio, attack, release, make-up) in force; None when off"""
        p = self.cfg.get("comp", "Off")
        if p != "Custom":
            return COMP_PRESETS[p]
        v = self.cfg.get("comp_set")
        ok = isinstance(v, list) and len(v) == 5 and all(isinstance(x, (int, float)) for x in v)
        return tuple(v) if ok else COMP_PRESETS["Club"]

    def comp_apply(self):
        v = self.comp_values()
        if v is None:
            MIX.comp_ratio = 1.0
            return
        MIX.comp_thr, MIX.comp_att, MIX.comp_rel, MIX.comp_mk = v[0], v[2], v[3], v[4]
        MIX.comp_ratio = v[1]

    def speaker_apply(self):
        MIX.spk_hp, MIX.spk_lo, MIX.spk_hi = SPEAKERS[self.cfg["speaker"]]

    # -- 0.3.134 esc > Mixing > Auto mix
    def am_plan(self):
        """the active preset as plan_at's ((bars, 0..1 across), ...)"""
        return tuple((b, p / 100) for b, p in self.cfg["automix"][self.cfg["automix_i"]]["steps"])

    def am_key(self, k):
        (self.am_list_key if self.am_ui == "list" else self.am_edit_key)(k)

    def am_list_key(self, k):
        """f/x pick, enter use, e edit, n new, r rename, d twice delete, esc back"""
        ps = self.cfg["automix"]
        i = self.am_i
        if k != "d":
            self.am_del = (-1, 0.0)
        if k in ("up", "f"):
            self.am_i = (i - 1) % len(ps)
        elif k in ("down", "x"):
            self.am_i = (i + 1) % len(ps)
        elif k in ("enter", "space"):
            self.cfg["automix_i"] = i
            self.save_cfg()
        elif k == "e":
            self.am_ui, self.am_step = "edit", 0
        elif k == "n":
            if len(ps) >= AM_PRESETS:
                self.toast(f"{AM_PRESETS} presets is the most", 2.0)
                return
            base = ps[i]["name"][:AM_NAME - 5] + " copy"
            ps.append({"name": am_unique(base, [p["name"] for p in ps]),
                       "steps": [list(x) for x in ps[i]["steps"]]})
            self.am_i = len(ps) - 1
            self.save_cfg()
        elif k == "r":
            self.edit = ["Preset", ps[i]["name"]]
        elif k == "d":
            now = time.monotonic()
            if len(ps) == 1:
                self.toast("The last preset stays", 2.0)
            elif self.am_del[0] == i and now - self.am_del[1] < 2.0:
                act = self.cfg["automix_i"]
                del ps[i]
                self.cfg["automix_i"] = min(act - 1 if i < act else act, len(ps) - 1)
                self.am_i = min(i, len(ps) - 1)
                self.am_del = (-1, 0.0)
                self.toast_msg = ""
                self.save_cfg()
            else:
                self.am_del = (i, now)
                self.toast("D again: delete this preset", 2.0)
        elif k in ("esc", "tab", "backspace"):
            self.am_ui = None

    def am_edit_key(self, k):
        """f/x step, z/c bars, del/0 position (shift: 1 %), n add, d delete, esc back"""
        st = self.cfg["automix"][self.am_i]["steps"]
        j = self.am_step = min(self.am_step, len(st) - 1)
        if k in ("up", "f"):
            self.am_step = (j - 1) % len(st)
            return
        if k in ("down", "x"):
            self.am_step = (j + 1) % len(st)
            return
        if k in ("left", "z", "right", "c"):
            st[j][0] = min(AM_BARS, max(1, st[j][0] + (-1 if k in ("left", "z") else 1)))
        elif k in ("backspace", "0"):
            if j == len(st) - 1:
                self.toast("The last step ends at 100%", 2.0)
                return
            d = 1 if "leftshift" in self.down or "rightshift" in self.down else 5
            v = st[j][1] + (d if k == "backspace" else -d)
            st[j][1] = min(st[j + 1][1], max(st[j - 1][1] if j else 0, v))     # never backwards
        elif k == "n":
            if len(st) >= AM_STEPS:
                self.toast(f"{AM_STEPS} steps is the most", 2.0)
                return
            st.insert(j + 1, list(st[j]))
            self.am_step = j + 1
        elif k == "d":
            if len(st) == 1:
                self.toast("One step is the least", 2.0)
                return
            del st[j]
            st[-1][1] = 100
            self.am_step = min(j, len(st) - 1)
        elif k in ("esc", "tab"):
            self.am_ui = "list"
            self.save_cfg()
            return
        else:
            return
        self.cfg_dirty = time.monotonic()

    def draw_am(self, dr):
        ps = self.cfg["automix"]
        i = self.am_i = min(self.am_i, len(ps) - 1)
        listing = self.am_ui == "list"
        dr.rectangle((0, 0, W - 1, H - 1), fill=BG)
        dr.rectangle((0, 0, W - 1, 14), fill=PANEL)
        dm_text(dr, 4, 3, "AUTO MIX", 8, DECK_COL[0])
        st = ps[i]["steps"]
        pos = f"{i + 1}/{len(ps)}" if listing else f"{min(self.am_step, len(st) - 1) + 1}/{len(st)}"
        dm_text(dr, W - 3 - len(pos) * 6, 3, pos, len(pos), DIM)
        if listing:
            dm_text(dr, 58, 3, "presets", 7, DIM)
            self.draw_am_list(dr, ps, i)
            f1, f2 = "f/x pick  enter use  e edit  esc back", "n new copy  r rename  d twice: delete"
            if self.edit is not None:
                f1, f2 = "type a name, enter to keep, esc to cancel", ""
        else:
            name = self.mq_cut("am_head", i, ps[i]["name"], 35)
            dm_text(dr, 58, 3, name, len(name), CUE_COL)
            self.draw_am_edit(dr, st)
            f1, f2 = "f/x step  z/c bars  del/0 position  esc back", "shift+del/0: 1%  n add step  d delete step"
        y = H - 24
        dr.rectangle((0, y, W - 1, H - 1), fill=PANEL)
        dm_text(dr, 4, y + 2, f1, 52, TXT)
        dm_text(dr, 4, y + 13, f2, 52, DIM)

    def draw_am_list(self, dr, ps, i):
        rows, rh, y0, n = 8, 16, 16, len(ps)
        top = min(max(getattr(self, "am_top", 0), i - rows + 1), i, max(0, n - rows))
        self.am_top = top = max(0, top)
        for r in range(min(rows, n - top)):
            j, y = top + r, y0 + r * rh
            sel = j == i
            if sel:
                dr.rectangle((0, y, W - 1, y + rh - 1), fill=SEL_BG)
            if j == self.cfg["automix_i"]:
                dm_text(dr, 4, y + 3, "\u2713", 1, HP_ADJ)
            if sel and self.edit is not None:
                cursor = "_" if int(time.monotonic() * 2) % 2 else " "
                dr.rectangle((14, y + 1, 310, y + 14), fill=(0, 0, 0), outline=CUE_COL)
                dm_text(dr, 16, y + 3, self.edit[1][-47:] + cursor, 48, (255, 255, 255))
                continue
            name = ps[j]["name"]
            if sel:
                name = self.mq_cut("am_row", j, name, 30)
            elif len(name) > 30:
                name = name[:29] + "\u2026"
            dm_text(dr, 16, y + 3, name, 30, SEL_TXT if sel else SUB_TXT)
            st = ps[j]["steps"]
            t = f"{len(st):2d} step{' ' if len(st) == 1 else 's'} {sum(b for b, _ in st):4d} bars"
            dm_text(dr, W - 12 - len(t) * 6, y + 3, t, len(t), CUE_COL)
        if top > 0:
            dr.polygon(((W - 9, y0 + 5), (W - 5, y0 + 1), (W - 1, y0 + 5)), fill=DIM)
        if top + rows < n:
            yb = y0 + rows * rh
            dr.polygon(((W - 9, yb - 6), (W - 5, yb - 2), (W - 1, yb - 6)), fill=DIM)

    def draw_am_edit(self, dr, st):
        rows, rh, y0, n = 8, 16, 16, len(st)
        sel = self.am_step = min(self.am_step, n - 1)
        top = min(max(getattr(self, "am_step_top", 0), sel - rows + 1), sel, max(0, n - rows))
        self.am_step_top = top = max(0, top)
        for r in range(min(rows, n - top)):
            j, y = top + r, y0 + r * rh
            if j == sel:
                dr.rectangle((0, y, 106, y + rh - 1), fill=SEL_BG)
            t = f"{j + 1:2d} {st[j][0]:3d} bar{' ' if st[j][0] == 1 else 's'} {st[j][1]:3d}%"
            dm_text(dr, 4, y + 3, t, 16, SEL_TXT if j == sel else SUB_TXT)
        x0, x1, ya, yb = 138, 312, 24, 118                 # the graph: bars across, 0..100 % up
        for t, y in (("100%", ya), (" 50%", (ya + yb) // 2), ("  0%", yb)):
            dm_text(dr, 112, y - 3, t, 4, DIM)
            dr.rectangle((x0, y, x1, y), fill=GRID)
        total = sum(b for b, _ in st)
        j, t0, p0, prev = 0, 0, 0, yb
        for x in range(x0, x1 + 1):
            t = (x - x0) * total / (x1 - x0)
            while j < n - 1 and t > t0 + st[j][0]:
                t0, p0, j = t0 + st[j][0], st[j][1], j + 1
            p = p0 + (st[j][1] - p0) * min(1.0, (t - t0) / st[j][0])
            y = int(round(yb - (yb - ya) * p / 100))
            dr.rectangle((x, min(y, prev), x, max(y, prev) + 1),
                         fill=CUE_COL if j == sel else DECK_COL[0])
            prev = y
        a = sum(b for b, _ in st[:sel])                    # the selected step, under the graph
        xa, xb = (x0 + (x1 - x0) * v // total for v in (a, a + st[sel][0]))
        dr.rectangle((xa, yb + 5, max(xa + 1, xb), yb + 6), fill=CUE_COL)
        t = f"total {total} bars"
        dm_text(dr, (x0 + x1 - len(t) * 6) // 2, 133, t, len(t), SEL_TXT)

    def geq_names(self):
        """the cycle: ten presets, then Custom once a hand-edited curve exists"""
        return list(EQ_PRESETS) + ([EQ_CUSTOM] if "geq_user" in self.cfg else [])

    def geq_select(self, name):
        """apply a named preset (or the saved Custom curve), remember it, and save"""
        self.cfg["geq"] = list(EQ_PRESETS[name] if name != EQ_CUSTOM else self.cfg["geq_user"])
        self.cfg["geq_preset"] = name
        self.cfg["geq_on"] = True
        self.geq_apply()
        self.save_cfg()

    def geq_step(self, step):
        names = self.geq_names()
        name = self.cfg.get("geq_preset")
        i = names.index(name) if name in names else 0
        self.geq_select(names[(i + step) % len(names)])

    def geq_custom(self):
        """a hand edit names the current curve Custom; cycling back restores it"""
        self.cfg["geq_user"] = list(self.cfg["geq"])
        self.cfg["geq_preset"] = EQ_CUSTOM
        self.cfg["geq_on"] = True

    def geq_apply(self):
        on = self.cfg["geq_on"]
        for i, v in enumerate(self.cfg["geq"]):
            MIX.geq[i] = v if on else 0

    def geq_key(self, k):
        """0.3.129: a/d preset, z/c band, f/x or del/0 gain, enter on/off, r twice flat, esc back"""
        g = self.cfg["geq"]
        if k == "a":
            self.geq_step(-1)
            return
        if k == "d":
            self.geq_step(1)
            return
        if k in ("left", "z"):
            self.geq_i = (self.geq_i - 1) % 20
        elif k in ("right", "c"):
            self.geq_i = (self.geq_i + 1) % 20
        elif k in ("up", "f", "backspace", "down", "x", "0"):
            d = 1 if k in ("up", "f", "backspace") else -1
            g[self.geq_i] = max(-12, min(12, g[self.geq_i] + d))
            self.geq_custom()
        elif k in ("enter", "space"):
            self.cfg["geq_on"] = not self.cfg["geq_on"]
        elif k == "r":
            now = time.monotonic()
            if now - self.geq_flat_t < 2.0:
                g[:] = [0] * 20
                self.geq_flat_t = 0.0
                self.cfg["geq_preset"] = "Flat"   # a flat curve keeps the saved Custom one
            else:
                self.geq_flat_t = now
                self.toast("R again: all bands to 0", 2.0)
                return
        elif k in ("esc", "tab"):
            self.geq_ui = False
        else:
            return
        self.geq_apply()
        self.cfg_dirty = time.monotonic()

    def draw_geq(self, dr):
        on, g, i = self.cfg["geq_on"], self.cfg["geq"], self.geq_i
        dr.rectangle((0, 0, W - 1, H - 1), fill=BG)
        dr.rectangle((0, 0, W - 1, 14), fill=PANEL)
        dm_text(dr, 4, 3, "EQUALISER", 9, DECK_COL[0])
        dm_text(dr, 64, 3, "master", 6, DIM)
        name = self.cfg["geq_preset"]
        dm_text(dr, 106, 3, name, len(name), CUE_COL)
        state = "ON " if on else "OFF"
        dm_text(dr, W - 21, 3, state, 3, HP_ADJ if on else CUE_COL)
        mid, half = 76, 52                       # 0 dB line, pixels for 12 dB
        for db, y in (("+12", mid - half), ("  0", mid), ("-12", mid + half)):
            dm_text(dr, 2, y - 3, db, 3, DIM)
            dr.rectangle((24, y, W - 3, y), fill=PANEL)
        for b, v in enumerate(g):
            x = 25 + b * 14 + 4
            y = mid - v * half // 12
            sel = b == i
            dr.rectangle((x + 3, mid - half, x + 4, mid + half), fill=SEL_BG)
            col = SEL_TXT if sel else DECK_COL[0] if on else DIM
            if v:
                dr.rectangle((x + 1, min(y, mid), x + 6, max(y, mid)), fill=col if on else DIM)
            dr.rectangle((x - 1, y - 1, x + 8, y + 1), fill=col)
            if sel:
                dr.rectangle((x - 1, mid + half + 5, x + 8, mid + half + 6), fill=CUE_COL)
        t = f"{EQ_BANDS[i]} Hz  {g[i]:+d} dB".replace("k Hz", " kHz")
        dm_text(dr, (W - len(t) * 6) // 2, 137, t, len(t), CUE_COL)
        y = H - 24
        dr.rectangle((0, y, W - 1, H - 1), fill=PANEL)
        dm_text(dr, 4, y + 2, "a/d preset  z/c band  f/x or del/0  esc back", 52, TXT)
        dm_text(dr, 4, y + 13, "enter on/off  r twice: flat", 52, DIM)

    def gain_step(self, di, step):
        """0.3.86: deck di's manual gain by step dB (None: back to GAIN_DEF); kept across tracks and sessions"""
        v = GAIN_DEF if step is None else min(GAIN_MAX, max(-GAIN_MAX, MIX.deck_db[di] + step))
        MIX.deck_db[di] = round(v * 10) / 10
        self.cfg["gains"][di] = round(v * 10) / 10
        self.cfg_dirty = self.cfg_dirty or time.monotonic()
        self.toast(f"Deck {self.decks[di].name} gain {MIX.deck_db[di]:+.1f} dB", 1.0)

    # -- esc > Bluetooth > BT codec
    def btc_refresh(self, pick=None):
        """(thread) read the speaker's A2DP profiles; pick = a profile index to switch to first"""
        if self.btc_busy or not sys.platform.startswith("linux"):
            return
        self.btc_busy = True
        want = str(self.eng.master_sink or "")
        card = self.btc[0] if isinstance(self.btc, tuple) else None

        def sh(*a):
            return subprocess.run(a, capture_output=True, text=True, timeout=10, check=True).stdout

        def job():
            try:
                if pick is not None and card is not None:
                    sh("wpctl", "set-profile", str(card), str(pick))
                    time.sleep(2.0)
                cards = bt_cards(sh("pw-cli", "ls", "Device"))
                cards.sort(key=lambda c: c[1].split(".")[-1] not in want)      # the master's speaker first
                got = None
                for dev, _ in cards:
                    p = a2dp_profiles(sh("pw-dump", str(dev)), dev)
                    if p:
                        got = (dev, *p)
                        break
                self.btc = got or "no speaker"
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                self.btc = "not read"
            finally:
                self.btc_busy = False
        threading.Thread(target=job, daemon=True).start()

    def btc_step(self, step):
        if self.btc_busy:
            return
        if not isinstance(self.btc, tuple) or len(self.btc[2]) < 2:
            self.btc_refresh()
            return
        if any(d.playing for d in self.decks):
            self.toast("Stop both decks to change the codec", 2.0)
            return
        _, cur, ch = self.btc
        i = next((n for n, c in enumerate(ch) if c[0] == cur), 0)
        new = ch[(i + step) % len(ch)]
        self.toast(f"Codec {new[1]}: the speaker reconnects", 2.5)
        self.btc_refresh(new[0])

    def btc_value(self):
        if self.btc_busy or self.btc is None:
            return "\u2026"
        if isinstance(self.btc, str):
            return self.btc
        return next((c[1] for c in self.btc[2] if c[0] == self.btc[1]), "not A2DP")

    def audio_menu_key(self, m, k):
        step = -1 if k in ("left", "z") else 1
        if m == "Speaker":
            names = list(SPEAKERS)
            self.cfg["speaker"] = names[(names.index(self.cfg["speaker"]) + step) % len(names)]
            self.speaker_apply()
        elif m == "Compressor":
            names = list(COMP_PRESETS) + (["Custom"] if "comp_set" in self.cfg else [])
            self.cfg["comp"] = names[(names.index(self.cfg["comp"]) + step) % len(names)]
        elif m in COMP_ITEMS:                  # a change starts from what is in force and makes it Custom
            i = COMP_ITEMS.index(m)
            v = list(self.comp_values() or COMP_PRESETS["Club"])
            if self.cfg["comp"] != "Off":
                s = COMP_STEPS[i]
                j = min(range(len(s)), key=lambda n: abs(s[n] - v[i]))
                v[i] = s[min(len(s) - 1, max(0, j + step))]
            self.cfg["comp"], self.cfg["comp_set"] = "Custom", v
        elif m == "Safe buffer":
            names = list(BUFFERS)
            self.cfg["buffer"] = names[(names.index(self.cfg["buffer"]) + step) % len(names)]
            self.cfg["buffer_user"] = True
            self.cfg.pop("buffer_auto", None)
            if not self.eng.set_buffer(BUFFERS[self.cfg["buffer"]]):
                self.toast("Smaller buffer from the next start", 2.5)
        self.comp_apply()
        self.save_cfg()

    def audio_value(self, m):
        if m == "Speaker":
            return self.cfg["speaker"]
        if m == "Equaliser":
            return "Off" if not self.cfg["geq_on"] else self.cfg["geq_preset"]
        if m == "Compressor":
            return self.cfg["comp"]
        if m in COMP_ITEMS:
            v, i = self.comp_values(), COMP_ITEMS.index(m)
            return COMP_UNITS[i].format(v[i]) if v else "-"
        if m == "Safe buffer":
            return self.cfg["buffer"]
        return ""

    # -- esc > HDMI output: save the launcher's output mode; it takes effect on the NEXT launch
    def hdmi_menu_key(self, m, k):
        if m == "Back":
            self.menu_back("HDMI output")
        elif m in HDMI_MODES:
            self.hdmi_mode = m
            self.save_cfg()
            self.toast(f"HDMI {m} saved - next launch", 2.5)

    # -- esc > Audio outputs (0.3.62): the master and the phones on any output, each with a nickname.
    # PipeWire is only read (pw-dump) and the master moved (pactl move-sink-input); never restarted.
    def aud_dev(self, key):
        return next((d for d in self.aud_devs if d["key"] == key), None)

    def aud_name(self, key, full=False):
        if key in ("auto", "off"):
            return key.title()
        if self.aud["names"].get(key):
            return self.aud["names"][key]
        d = self.aud_dev(key)
        if d:
            return d.get("full", d["label"]) if full else d["label"]
        return (key[3:] if key.startswith("bt:") else key.split(".")[-1])[:None if full else 24]

    def aud_refresh(self, apply=False):
        """read the outputs (and apply the choices) in a thread, never in the UI loop"""
        if self.aud_busy:
            return
        self.aud_busy, self.aud_t = True, time.monotonic()

        def job():
            try:
                ds = audio_devices()
                if ds is not None:
                    self.aud_devs = ds
                if apply:
                    self.aud_apply()
            finally:
                self.aud_busy = False
        threading.Thread(target=job, daemon=True).start()

    def aud_apply(self):
        """(thread) the unit's own two outputs (split, speaker), then the phones and the master"""
        e = self.eng
        m, ph = self.aud["master"], self.aud["phones"]
        dm, dp = self.aud_dev(m), self.aud_dev(ph)
        cur = None
        if m == "auto" and dp and dp["kind"] == "builtin" and not e.test:
            cur = BT.current_sink()
        e.route, e.spk_on, same, note = own_route(m, ph, dm, dp, cur)
        e.split = e.split_want
        self.aud_move(same)
        fresh = time.monotonic() - self.place_msg_t < 20.0     # an adaptor result stays readable
        if note and not fresh and not self.aud_msg.startswith("Move failed"):
            self.aud_msg = note

    def aud_move(self, same):
        """(thread) the phones: tell the engine; the master: move the czdj-master stream only"""
        e = self.eng
        ph = self.aud["phones"]
        if same:                                 # the cue is inside the master stream
            e.phones_label, e.phones_pref = "", ""
        elif ph == "auto":
            e.phones_pref, e.phones_label = None, ""
        elif ph == "off":
            e.phones_pref = ""
        else:
            d = self.aud_dev(ph)
            if d and not e.test:
                set_sink_mute(d["node"], False)
            e.phones_label, e.phones_pref = self.aud_name(ph), (d["node"] if d else "")
        m = self.aud["master"]
        if m == "auto":
            if not self.aud_on:
                return
            self.aud_on, self.bt["routed"] = "", ""   # was chosen: back to the automatic routing
            self.aud_msg = "Master: Auto"
            if e.test:
                return
            if self.bt_on and self.bt["status"].get("sink"):
                self.bt_route_check()
                return
            usb = bool(usb_cards())
            tgt = BT.builtin_sink() if usb else (default_sink() or BT.builtin_sink())
            if tgt:
                set_sink_mute(tgt, False)
            if tgt and BT.current_sink() != tgt:
                BT.move_master(tgt)
            e.master_sink = tgt if usb else None
            return
        d = self.aud_dev(m)
        if not d:
            if (not self.place_busy and time.monotonic() - self.place_msg_t >= 20.0
                    and not self.aud_msg.startswith(("Not ", "Pairing", "Bluetooth", "Moving"))):
                self.aud_msg = self.aud_name(m) + " not found"
            return
        if e.test:                               # a test stream never moves to a real output
            self.aud_on = d["node"]
            return
        set_sink_mute(d["node"], False)          # an output chosen in the menu is never left muted
        if BT.current_sink() != d["node"]:
            ok, err = BT.move_master(d["node"])
            if not ok:
                self.aud_msg = "Move failed: " + err
                return
            if time.monotonic() - self.place_msg_t >= 20.0:
                self.aud_msg = "Master: " + self.aud_name(m)
        self.aud_on = e.master_sink = d["node"]   # Fn volume/mute follows it

    bt_next, bt_wait, bt_busy = 3.0, 15.0, False
    bt_born, bt_held = None, frozenset()
    place_busy, place_due = False, None                  # 0.3.154: (output, due time)
    bt_run = None                                        # tests put a fake runner here
    place_off, place_msg_t = frozenset(), -99.0          # 0.3.156: not enforced after a move back
    pin_lock = threading.Lock()
    scan_busy, reset_busy, fix_busy = False, False, False

    def bt_working(self):
        """a menu action, scan or reset that must not overlap an adaptor change"""
        job = self.bt["job"]
        return bool(job and not job["done"]) or self.scan_busy or self.reset_busy or self.fix_busy

    def bt_unpin(self, run=subprocess.run):
        """quit: a radio choice blocks the other adaptor only while ZeroJ runs"""
        for _ in range(30):                              # let a change under way finish first
            if not (self.place_busy or self.bt_busy):
                break
            time.sleep(0.1)
        for name in list(self.cfg.get("bt_pinned", [])):
            bt_place(name, "auto", run, connect=False)

    def place_of(self, f):
        """the radio an output was set to (0.8.7), else the preferred adaptor's, else Auto"""
        v = self.cfg.get("bt_radio", {}).get(f)
        if v in ("adaptor", "builtin"):
            return v
        key = self.cfg.get("bt_adapter") or ""
        if key.startswith("usb"):
            return "adaptor"
        if key.startswith("internal"):
            return "builtin"
        return "auto"

    def place_put(self, name, want, run, connect=True):
        """bt_place, but a missing or dead radio falls back to the other one for this try;
        the saved choice is not changed, so the preferred one is used again when it is back"""
        ok, msg = bt_place(name, want, run, connect=connect)
        if not ok and want != "auto" and (msg.endswith("adaptor not found") or "power on" in msg):
            other = "builtin" if want == "adaptor" else "adaptor"
            ok2, msg2 = bt_place(name, other, run, connect=connect)
            if ok2 or not msg2.endswith("adaptor not found"):
                return ok2, msg2 + " (" + PLACE_LABELS[want] + " unavailable)"
        return ok, msg

    def place_wants(self):
        """[(device name, radio)] to enforce; one speaker chosen twice follows Master"""
        out = {}
        for f in ("master", "phones"):
            key = self.aud[f]
            if key.startswith("bt:") and key[3:] not in out:
                out[key[3:]] = self.place_of(f)
        return [(n, w) for n, w in out.items() if w != "auto"]

    def place_start(self, f, pair):
        key, want = self.aud[f], self.place_of(f)
        if not key.startswith("bt:"):
            self.aud_msg = "Choose a Bluetooth output first"
            return
        if f == "phones" and key == self.aud["master"]:
            self.aud_msg = "Same speaker as Master: set it there"
            return
        if self.cfg.get(*RADIOS["Bluetooth while DJ"]):
            self.aud_msg = "Bluetooth is off while DJ runs"
            return
        if self.place_busy or self.radio["busy"] or self.bt_working():
            self.place_due = dict(self.place_due or {}, **{f: (time.monotonic() + 1.0, pair)})
            return
        if self.eng.test and self.bt_run is None:        # a test never touches a real radio
            return
        run = self.bt_run or subprocess.run
        if want != "auto":                              # remembered, so it can be released later
            with self.pin_lock:
                self.cfg["bt_pinned"] = sorted(set(self.cfg.get("bt_pinned", [])) | {key[3:]})
            self.cfg_dirty = time.monotonic()
        self.place_off = self.place_off - {key[3:]}
        self.place_busy = True
        self.aud_msg = "Moving to " + PLACE_LABELS[want] + "…"

        def job():
            try:
                for _ in range(300):                    # let an auto-reconnect under way finish first
                    if not self.bt_busy:
                        break
                    time.sleep(0.1)
                name = key[3:]
                mine = bt_macs(name, run)
                if pair:
                    self.bt_held = self.bt_held - mine           # only this one is wanted again
                ok, msg = self.place_put(name, want, run, connect=pair or not any(m in self.bt_held for m in mine))
                if msg == "unpaired" and pair:
                    self.aud_msg = "Pairing: put it in pairing mode now (45 s)"
                    ok, msg = bt_pair_on(name, want, run)
                    if ok:
                        ok, msg = self.place_put(name, want, run)
                if msg == "unpaired":
                    msg = "Not paired there: pairing mode, then enter"
                if msg == BT_BACK:
                    self.place_off = self.place_off | {name}
                self.aud_msg, self.place_msg_t = msg, time.monotonic()
            finally:
                self.bt["routed"] = ""
                self.aud_due = time.monotonic() + 2.0   # move the output back to it
                self.place_busy = False
        threading.Thread(target=job, daemon=True).start()

    def place_release(self, mac):
        """a device connected from the Bluetooth menu: its adaptor choice goes back to the preferred one"""
        name = bt_norm(next((d["name"] for d in self.bt["devs"] if d["mac"] == mac), ""))
        hit = [f for f in ("master", "phones") if self.aud[f] == "bt:" + name and self.place_of(f) != "auto"]
        if hit:
            rd = dict(self.cfg.get("bt_radio", {}))
            for f in hit:
                rd.pop(f, None)
            self.cfg["bt_radio"] = rd
            self.cfg_dirty = time.monotonic()
        return bool(hit)

    def bt_keep(self, now):
        """0.3.82: once a second. A chosen Bluetooth speaker that is not connected gets a connect try
        3 s after start, then every 15-60 s. Not a device disconnected in the menu, nor while switching radios"""
        names = {v[3:] for v in (self.aud["master"], self.aud["phones"]) if v.startswith("bt:")}
        if self.bt_born is None:
            self.bt_born = now
        job = self.bt["job"]
        if (not (names or self.cfg.get("bt_pinned")) or self.eng.test or self.bt_busy or self.place_busy
                or self.bt_working() or now - self.bt_born < self.bt_next
                or self.radio["busy"] or (job and not job["done"])):
            return
        self.bt_busy = True

        wants = [] if self.cfg.get(*RADIOS["Bluetooth while DJ"]) else self.place_wants()
        pins = [n for n, _ in wants]
        old = [n for n in self.cfg.get("bt_pinned", []) if n not in pins]

        def work():
            try:
                for name, want in wants:               # 0.3.154: stay on the chosen radio
                    if name not in self.place_off:
                        self.place_put(name, want, subprocess.run, connect=False)
                freed = {n for n in old if bt_place(n, "auto", connect=False)[0]}
                with self.pin_lock:                    # merged: the menu may have added one meanwhile
                    cur = set(self.cfg.get("bt_pinned", []))
                    new = sorted((cur - (freed - {n for n, _ in self.place_wants()})) | set(pins))
                    if new != self.cfg.get("bt_pinned", []):
                        self.cfg["bt_pinned"] = new
                        self.cfg_dirty = time.monotonic()
                if bt_reconnect(sorted(names), held=_Held(self),
                                stop=lambda: self.radio["busy"] or bool(self.bt["job"] and not self.bt["job"]["done"])):
                    self.bt_wait = 15.0
                    self.aud_due = time.monotonic() + 2.0      # move the output back to it
                    self.bt["routed"] = ""
                else:
                    self.bt_wait = min(60.0, self.bt_wait + 15.0)
            finally:
                self.bt_next = time.monotonic() - self.bt_born + self.bt_wait
                self.bt_busy = False
        threading.Thread(target=work, daemon=True).start()

    usb_seen = None

    def usb_note(self):
        """0.3.81: the USB watchdog leaves a line here each time it resets something; show new ones"""
        try:
            f = os.environ.get("CZDJ_USBNOTE", "/run/cz-usb-recover")
            t = os.stat(f).st_mtime_ns
            if t == self.usb_seen or (self.usb_seen is None and time.time() - t / 1e9 > 60):
                self.usb_seen = t
                return
            self.usb_seen = t
            with open(f, errors="replace") as h:     # a drive label can be in any bytes
                self.toast(h.readline().strip()[:60], 4.0)
        except (OSError, ValueError):
            self.usb_seen = 0

    def aud_migrate(self):
        """0.8.7: outputs are explicit now. An old Auto is resolved once to the output in use and saved."""
        did = False
        if self.aud["master"] == "auto":
            v = default_sink() or ""
            if "bluez" in v.lower():                # a Bluetooth sink is known by the speaker's name
                name = bt_norm(self.cfg.get("bt_speaker_name") or "")
                v = "bt:" + name if name else ""
            v = v or BT.builtin_sink()
            if v:
                self.aud["master"], did = v, True
        if self.aud["phones"] == "auto":
            self.aud["phones"] = sinks()[1] or "off"   # the USB card, else no separate cue
            did = True
        if did:
            self.cfg_dirty = time.monotonic()

    def aud_tick(self, now):
        """once a second: a change waits ~1 s (so stepping through the list doesn't hop the sound around);
        a chosen output is re-checked every 10 s (a speaker that comes back gets the master again)"""
        for f, (due, pair) in list((self.place_due or {}).items()):
            if now >= due and not self.place_busy:
                self.place_due = {k: v for k, v in self.place_due.items() if k != f} or None
                self.place_start(f, pair)
        if self.aud_due and now >= self.aud_due and not self.aud_busy:
            self.aud_due = 0.0
            self.save_cfg()
            self.aud_refresh(True)
            return
        chosen = self.aud["master"] != "auto" or self.aud["phones"] != "auto"
        age = 3 if self.mode == "menu" and self.menu is AUDMENU else 10 if chosen else 0
        if age and now - self.aud_t > age:
            self.aud_refresh(chosen)

    def aud_menu_key(self, m, k):
        step = -1 if k in ("left", "z") else 1
        if m == "Back":
            self.menu_back("Audio outputs")
        elif m in ("Master", "Phones"):
            f = m.lower()
            know = ["bt:" + bt_norm(self.cfg.get("bt_speaker_name"))] if self.cfg.get("bt_speaker_name") else []
            keys = list(dict.fromkeys(([] if f == "master" else ["off"]) + [d["key"] for d in self.aud_devs]
                                     + know))                          # 0.8.7: no Auto; a known speaker too
            cur = self.aud[f]
            if not keys:
                self.aud_msg = "No outputs found yet"
                return
            other_f = "phones" if f == "master" else "master"
            other = self.aud[other_f]
            if cur not in keys:
                keys.append(cur)
            new = keys[(keys.index(cur) + step) % len(keys)]
            self.aud[f] = new
            if own_clash(new, other):
                # 0.7.4: one sound card, two variants (Internal Speaker / Line Out). Choosing one
                # used to be filtered out and looked impossible; share the output instead.
                self.aud[other_f] = new
                self.aud_msg = "Same output: no separate cue"
            self.aud_due, self.place_msg_t = time.monotonic() + 0.8, -99.0
            if not own_clash(new, other):
                self.aud_msg = ""
        elif m in ("Master adaptor", "Phones adaptor"):
            f = m.split()[0].lower()
            if k in ("enter", "space"):
                self.place_due = {k: v for k, v in (self.place_due or {}).items() if k != f} or None
                self.place_start(f, True)
            else:
                cur = self.place_of(f)
                want = (PLACE_CHOICES[(PLACE_CHOICES.index(cur) + step) % len(PLACE_CHOICES)]
                        if cur in PLACE_CHOICES else PLACE_CHOICES[0 if step > 0 else 1])
                self.cfg["bt_radio"] = dict(self.cfg.get("bt_radio", {}), **{f: want})
                self.save_cfg()
                self.aud_msg = ""
                if self.aud[f].startswith("bt:"):
                    self.place_due = dict(self.place_due or {}, **{f: (time.monotonic() + 1.0, False)})
                else:
                    self.aud_msg = "Used when " + f.title() + " is a Bluetooth output"
        elif m == "Rename":
            devs = self.aud_devs                     # one read: the refresh thread replaces the list
            if not devs:
                self.aud_msg = "No outputs found yet"
            elif k in ("enter", "space"):
                d = devs[self.aud_ren % len(devs)]
                self.edit = ["Name", self.aud["names"].get(d["key"], "")]
                self.name_key = d["key"]
            else:
                self.aud_ren = (self.aud_ren + step) % len(self.aud_devs)
        elif m == "Refresh" and k in ("enter", "space"):
            self.aud_refresh(True)

    # -- network setup (esc > Network)
    def net_menu_key(self, m, k):
        if m == "Back":
            self.menu_back("Network")
        elif m == "Find NAS" and k in ("enter", "space", "right", "c"):
            self.scan_start()
        elif m in ("Host", "User", "Password"):
            if k in ("enter", "space"):
                cur = {"Host": self.net.get("host", ""), "User": N.read_auth()[0], "Password": ""}[m]
                self.edit = [m, cur]
        elif m == "Share":
            s = self.net_shares
            if k in ("enter", "space"):               # type the name
                self.edit = [m, self.net.get("share", "")]
            elif s:                                   # left / right: step through the shares found
                i = s.index(self.net["share"]) if self.net["share"] in s else -1
                self.net["share"] = s[(i + (-1 if k in ("left", "z") else 1)) % len(s)]
                self.net_changed()
            elif not self.net_job:
                self.net_task("shares")
        elif m == "Copy to card":
            self.net["mode"] = "copy" if self.net.get("mode") == "ram" else "ram"
            self.save_cfg()
        elif m == "Copy speed":
            cur = self.net.get("pace") if self.net.get("pace") in NET_PACES else NET_PACE // 1000
            i = NET_PACES.index(cur) if cur in NET_PACES else 2
            self.net["pace"] = NET_PACES[(i + (-1 if k in ("left", "z") else 1)) % len(NET_PACES)]
            self.save_cfg()
        elif m == "Test connection" and not self.net_job and k in ("enter", "space"):
            self.net_task("test")

    # -- esc > Bluetooth: speaker output, master-only routing (the cue stream is never touched)
    def _ind_tag_update(self):
        sink = self.bt.get("routed") or self.eng.master_sink or ""
        if not sink:
            sink = self._ind_sink or self.eng.builtin or BT.builtin_sink() or ""
        self.ind_tag = ind_classify(sink)

    def _ind_mon_busy(self):
        return any(d.playing or d.preview for d in self.decks) or self.rec.active or \
               self.vid.active or self.rec_arm is not None

    def _ind_mon_ensure(self):
        if self._ind_mon_stop.is_set() or sys.platform != "linux" or self.eng.test:
            return
        p = self._ind_mon
        if p is not None and p.poll() is None:
            return
        if p is not None:
            self._ind_mon = None
            self._ind_mon_t = time.monotonic()
        if time.monotonic() - self._ind_mon_t < 30.0 or self._ind_mon_busy():
            return
        for cmd in (["stdbuf", "-oL", "pw-metadata", "-m", "0"], ["pw-metadata", "-m", "0"]):
            try:
                p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     text=True, bufsize=1)
                break
            except FileNotFoundError:
                p = None
                continue
            except OSError:
                p = None
                break
        if p is None:
            self._ind_mon_t = time.monotonic()
            return
        self._ind_mon = p
        threading.Thread(target=self._ind_mon_loop, args=(p,), daemon=True, name="ind-mon").start()

    def _ind_mon_loop(self, p):
        try:
            for line in p.stdout:
                if self._ind_mon_stop.is_set():
                    break
                name = ind_sink_parse(line)
                if name is None:
                    continue
                self._ind_sink = name
                self._ind_mon_seen = True
                self._ind_tag_update()
        except Exception:
            pass
        finally:
            try:
                p.stdout.close()
            except Exception:
                pass
            try:
                p.terminate()
            except Exception:
                pass
            try:
                p.wait(timeout=1)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
            if self._ind_mon is p:
                self._ind_mon = None
                self._ind_mon_t = time.monotonic()

    def ind_close(self):
        self._ind_mon_stop.set()
        p = self._ind_mon
        self._ind_mon = None
        if p is not None:
            try:
                p.terminate()
            except Exception:
                pass
            try:
                p.wait(timeout=1)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def _ind_poll(self):
        if getattr(self, "_ind_hold", False):
            return
        self.ind_wifi_on = ind_wifi()
        self.ind_lan_on = ind_lan()
        if not self._ind_mon_seen and not (self.bt.get("routed") or self.eng.master_sink):
            now = time.monotonic()
            busy = self._ind_mon_busy()
            test = bool(os.environ.get("CZDJ_NULL") or getattr(self.eng, "test", False))
            if not busy and not test and now - self._ind_sink_t >= 10.0:
                self._ind_sink_t = now
                d = default_sink()
                if d:
                    self._ind_sink = d
        self._ind_tag_update()

    def _ind_loop(self):
        while not self._ind_mon_stop.is_set():
            try:
                self._ind_mon_ensure()
                self._ind_poll()
            except Exception:
                pass
            self._ind_mon_stop.wait(3.0)

    def bt_status_start(self, force=False):
        """refresh adapter / connected speaker / A2DP sink in a thread, never in the UI loop"""
        b = self.bt
        now = time.monotonic()
        age = 3 if self.menu is BTMENU else 8
        if b["busy"] or (not force and now - b["poll"] < age):
            return
        b["poll"], b["busy"] = now, True

        def job():
            if not (force or (self.mode == "menu" and self.menu is BTMENU)):
                # 0.3.31: outside the Bluetooth menu, pactl only (~0.1 s). 0.3.28-0.3.30 ran
                # BT.status() (bluetoothctl show/devices/info, ~20 s) nonstop beside the A2DP
                # stream, and the speaker skipped. An empty sink list is a pactl failure (the built-in
                # sinks always exist): keep the last status rather than unroute on it.
                ss = BT.sinks()
                if ss:
                    b["headset"] = headset_mode(ss)
                    sink, st = BT.sink_for(BT.SPEAKER, ss), dict(b["status"] or {})
                    if sink and sink != st.get("sink"):     # a new speaker: one name lookup
                        st["mac"], st["name"] = BT.sink_device(sink)
                    elif not sink:
                        st["mac"] = st["name"] = ""
                    st["sink"] = sink
                    b["status"] = st
                b["busy"] = False
                if ss and self.bt_on:
                    if b["status"]["sink"]:
                        self.bt_route_check()
                    elif b["routed"]:
                        self.bt_unroute()             # speaker went away: put the master back
                return
            if self.bt_on and not b["routed"]:
                # Fast path (pactl only, ~0.1 s): BT.status() runs bluetoothctl several times and
                # takes ~20 s on the Pi, so a speaker that is already connected gets the master now.
                fast = BT.sink_for(BT.SPEAKER)
                if fast:
                    b["status"] = dict(b["status"] or {}, sink=fast)
                    self.bt_route_check()
            st = BT.status()
            b["status"] = st
            b["busy"] = False
            if self.bt_on:
                if st.get("sink"):
                    self.bt_route_check()
                elif b["routed"]:
                    self.bt_unroute()                 # speaker went away: put the master back

        def guarded():
            try:
                job()
            finally:
                b["busy"] = False             # 0.3.165: never stuck busy after an error
        threading.Thread(target=guarded, daemon=True).start()

    def bt_devices_refresh(self, keep_msg=False):
        b = self.bt
        if b["devbusy"]:
            return
        b["devbusy"] = True
        if not keep_msg:
            b["msg"] = "Getting Bluetooth devices\u2026"

        def job():
            ds, err = BT.devices()
            old = {d["mac"]: d["name"] for d in b["devs"]}
            for d in ds:
                d["name"] = bt_named(d["name"], d["mac"]) or old.get(d["mac"], "")
            macs = [d["mac"] for d in ds]
            b["devs"] = ds
            if b["sel"] not in macs:
                b["sel"] = macs[0] if macs else ""
            b["i"] = min(b["i"], max(0, len(ds) - 1))
            if not keep_msg or not b["msg"]:
                b["msg"] = err or (f"{len(ds)} devices" if ds else "no devices: scan first")

        def guarded():
            try:
                job()
            finally:
                b["devbusy"] = False
        threading.Thread(target=guarded, daemon=True).start()

    def bt_scan_start(self):
        """bounded 8 s bluetoothctl scan on, in a daemon thread"""
        job_now = self.bt["job"]
        if self.place_busy or self.reset_busy or self.scan_busy or (job_now and not job_now["done"]):
            self.bt["msg"] = "Bluetooth busy\u2026"
            return
        self.scan_busy = True
        sc = {"found": [], "done": False, "err": "", "t0": time.monotonic(), "i": 0}
        self.bt["scan"], self.bt["ui"], self.bt["msg"] = sc, "scan", "Scanning for speakers\u2026"

        def run_job():
            sc = self.bt["scan"]
            try:
                job()
            except Exception as e:             # 0.3.170: a scan that raises must not stay "scanning"
                sc["err"] = str(e)[:60]
                self.bt["msg"] = "Scan error: " + sc["err"]
            finally:
                sc["done"] = True
                self.scan_busy = False

        def job():
            found, err = BT.scan(BT_SCAN_SEC)
            ds, derr = BT.devices()
            by_mac = {d["mac"]: d for d in ds}        # this adaptor's devices only
            for mac, name in found:
                name = bt_named(name, mac)
                d = by_mac.setdefault(mac, dict(mac=mac, name=name, paired=False, connected=False,
                                                trusted=False, new=True))
                d["name"] = d["name"] or name
            ds = sorted(by_mac.values(), key=lambda d: (not d["connected"], not d["paired"], not d["name"],
                                                        d["name"].lower(), d["mac"]))
            self.bt["devs"] = ds
            if not any(d["mac"] == self.bt["sel"] for d in ds):
                self.bt["sel"] = ds[0]["mac"] if ds else ""
            sc["found"], sc["done"] = found, True
            sc["err"] = err or derr
            self.bt["msg"] = (f"{len(found)} devices found" if found else
                              sc["err"] or "nothing found: is the speaker in pairing mode?")
        threading.Thread(target=run_job, daemon=True).start()

    def bt_scan_rows(self):
        return [("dev", d) for d in self.bt["devs"]] + [("again", None), ("back", None)]

    def bt_close_ui(self):
        self.bt["ui"] = ""
        self.bt["scan"] = None

    def bt_scan_key(self, k):
        sc = self.bt["scan"]
        rows = self.bt_scan_rows()
        sc["i"] = min(sc["i"], len(rows) - 1)
        if k in ("up", "f"):
            sc["i"] = (sc["i"] - 1) % len(rows)
        elif k in ("down", "x"):
            sc["i"] = (sc["i"] + 1) % len(rows)
        elif k in ("esc", "tab", "backspace", "left", "z") and not (
                k == "z" and rows[sc["i"]][0] == "dev"):
            self.bt_close_ui()
        elif k == "r":
            self.bt_scan_start()
        elif k in ("enter", "space", "right", "c", "z"):
            what, d = rows[sc["i"]]
            if what == "again":
                self.bt_scan_start()
            elif what == "back":
                self.bt_close_ui()
            else:
                self.bt["sel"] = d["mac"]
                if k == "z":
                    self.bt_close_ui()
                    self.bt_job("disconnect")
                elif k == "c":
                    self.bt_close_ui()
                    self.bt_job("connect")
                else:
                    self.bt_close_ui()
                    self.bt_job("disconnect" if d.get("connected") else "connect")   # 0.3.163: Enter = pair + connect

    def bt_devices_key(self, k):
        b = self.bt
        rows = b["devs"]
        b["i"] = min(b["i"], max(0, len(rows) - 1))
        if k in ("up", "f"):
            b["i"] = (b["i"] - 1) % len(rows) if rows else 0
        elif k in ("down", "x"):
            b["i"] = (b["i"] + 1) % len(rows) if rows else 0
        elif k in ("esc", "tab", "backspace", "left"):
            self.bt_close_ui()
        elif rows and k == "p":                   # 0.8.7: toggle the preferred speaker
            d = rows[b["i"]]
            b["sel"] = d["mac"]
            if (BT.SPEAKER or "").upper() == d["mac"].upper():
                self.use_speaker("", "")
                b["msg"] = "Preferred speaker cleared"
            else:
                self.use_speaker(d["mac"], d["name"])
                b["msg"] = "Preferred: " + (d["name"] or d["mac"])
            self.bt_devices_refresh(keep_msg=True)
        elif rows and k in ("enter", "space", "right", "c", "z"):
            d = rows[b["i"]]
            b["sel"] = d["mac"]
            if k == "z":
                self.bt_job("disconnect")
            elif d["connected"] and k in ("enter", "space", "right"):
                self.bt_job("disconnect")
            else:
                self.bt_job("connect")

    def bt_menu_key(self, m, k):
        b = self.bt
        if m == "Back":
            self.menu_back("Bluetooth audio")
        elif m == "On/Off":
            self.bt_on = not self.bt_on
            self.save_cfg()
            if self.bt_on:
                self.bt_status_start(True)
                b["msg"] = "Bluetooth on: Scan, pick your speaker, Connect"
            else:
                self.bt_unroute(force=True)
                b["msg"] = "Bluetooth off: master back to the built-in output"
        elif m == "Scan" and k in ("enter", "space", "right", "c"):
            self.bt_scan_start()
        elif m == "Devices" and k in ("enter", "space", "right", "c"):
            b["ui"] = "devices"
            self.bt_devices_refresh()
        elif m == "Trust/Pair":
            self.bt_job("pair")
        elif m == "Connect":
            self.bt_job("connect")
        elif m == "Disconnect":
            self.bt_job("disconnect")
        elif m == "Forget":
            self.bt_job("forget")

    def bt_job(self, what):
        b = self.bt
        if (b["job"] and not b["job"]["done"]) or self.place_busy or self.reset_busy or self.scan_busy:
            b["msg"] = "Bluetooth busy\u2026"
            return
        mac = b["sel"]
        if not mac or not BT.MAC_RE.fullmatch(mac):
            b["msg"] = "Pick a device in Devices first"
            return
        if what in ("disconnect", "forget"):
            self.bt_held = self.bt_held | {mac.upper()}     # 0.3.82: the user wants it off
        elif what in ("connect", "pair"):
            self.bt_held = self.bt_held - {mac.upper()}
        job = {"what": what, "mac": mac, "done": False, "ok": False, "err": ""}
        b["job"], b["msg"] = job, f"{what.title()} {mac}\u2026"

        def work():
            if what == "connect":
                ok, err = True, ""
                known = next((d for d in b["devs"] if d["mac"] == mac), None)
                if known is not None and not known.get("paired"):
                    b["msg"] = "Pairing…"
                    ok, err = BT.trust_pair(mac)       # 0.3.163: one step: pair, then connect
                if ok:                                  # only after a pairing that worked
                    d = next((d for d in BT.devices()[0] if d["mac"] == mac), None)
                    ok, err = BT.trust_pair(mac) if d and not d["paired"] else (True, "")
                if ok:                                  # a new speaker is paired first
                    ok, err = BT.connect(mac)
            elif what == "disconnect":
                ok, err = BT.disconnect(mac)
                if ok and b["routed"]:
                    self.bt_unroute()
            elif what == "pair":
                ok, err = BT.trust_pair(mac)
            elif what == "forget":
                if b["routed"] and mac == b["status"].get("mac"):
                    self.bt_unroute()
                ok, err = BT.forget(mac)
            else:
                ok, err = False, "unknown action"
            if ok and what in ("connect", "pair"):
                i = BT.info(mac)
                if i["audio"] and not BT.SPEAKER:        # first speaker: preferred; p toggles it later
                    self.use_speaker(mac, i["name"])
                if i["audio"] and what == "connect" and not self.bt_on:
                    self.bt_on = True
            elif ok and what == "forget" and mac == BT.SPEAKER and not BT.info(mac)["paired"]:
                self.use_speaker("", "")
            freed = ok and what in ("connect", "pair") and self.place_release(mac)
            job["ok"], job["err"], job["done"] = ok, err, True
            b["msg"] = (f"{what.title()} OK" if ok else (err or f"{what} failed"))
            if freed:
                b["msg"] += ": adaptor back to the preferred one"
            try:
                self.bt_devices_refresh(keep_msg=True)
                self.bt_status_start(True)          # a new connection may bring up an A2DP sink
            except Exception:
                pass                                # 0.3.170: the job itself succeeded

        def guarded():
            try:
                work()
            except Exception as e:             # 0.3.164: a failed job must never stay "busy"
                job["ok"], job["err"] = False, str(e)[:60]
                b["msg"] = "Bluetooth error: " + job["err"]
            finally:
                job["done"] = True
        threading.Thread(target=guarded, daemon=True).start()

    def bt_route_check(self):
        """master-only: move the ZeroJ master sink-input, never the phones/cue stream"""
        b = self.bt
        if self.aud["master"] != "auto":         # 0.3.62: esc > Audio outputs chose the master's output
            return
        if self.eng.test and not os.environ.get("CZDJ_BT_FAKE"):   # a test stream never moves to a real sink
            return
        sink = (b["status"].get("sink") or "") if self.bt_on else ""
        if not sink or b["busy_route"] or b["routed"] == sink:
            return
        b["busy_route"] = True

        def job():
            if not b["prev"]:                   # remember where to put the master back
                cur = BT.current_sink()
                b["prev"] = cur if cur and "bluez" not in cur.lower() else BT.builtin_sink()
            ok, err = BT.move_master(sink)
            if ok:
                b["routed"], b["msg"] = sink, "Master -> " + sink[:30]
                self.eng.master_sink = sink     # Fn volume/mute follows the actual routed master
            else:
                b["msg"] = "Route failed: " + err
            b["busy_route"] = False
        threading.Thread(target=job, daemon=True).start()

    def bt_unroute(self, force=False):
        b = self.bt
        if self.aud["master"] != "auto":
            return
        if self.eng.test and not os.environ.get("CZDJ_BT_FAKE"):   # a test stream never moves to a real sink
            return
        if b["busy_route"]:
            return
        if not b["routed"]:
            sink = b["status"].get("sink") or ""
            if not (force and sink):
                return
            b["routed"] = sink                  # e.g. a saved On setting at startup
        b["busy_route"] = True

        def job():
            # Never use the default sink here: on the Pi that is the USB cue card, not the speaker.
            prev = b["prev"] if b["prev"] and "bluez" not in b["prev"].lower() else ""
            target = prev or BT.builtin_sink()
            ok, err = BT.move_master(target) if target else (False, "no built-in sink")
            if ok:
                b["routed"], b["prev"] = "", ""
                b["msg"] = "Master -> " + target[:30]
                self.eng.master_sink = target   # Fn volume/mute follows the restored master
            else:
                b["msg"] = "Restore failed: " + err
            b["busy_route"] = False
        threading.Thread(target=job, daemon=True).start()

    def net_task(self, what):
        """find the shares, or test the folder listing, in a thread; the answer shows in the menu"""
        self.net_job, self.net_msg = True, "Finding shares\u2026" if what == "shares" else "Connecting\u2026"
        host, share = self.net.get("host", ""), self.net.get("share", "")

        def job():
            if what == "shares":
                s, err = N.shares(host, force=True)
                if s:
                    self.net_shares = s
                    if share not in s:
                        self.net["share"] = s[0]
                        self.save_cfg()
                    self.net_msg = f"{len(s)} shares: enter / z c to pick" if len(s) > 1 else "1 share"
                else:
                    self.net_msg = err or "no shares"
            else:
                lst, err = N.listdir(host, share, "", A.EXTS, force=True)
                if lst is None:
                    self.net_msg = err
                else:
                    nd = sum(1 for e in lst if e[1])
                    self.net_msg = f"OK: {nd} folders, {len(lst) - nd} tracks"
            self.net_job = False
        threading.Thread(target=job, daemon=True).start()

    # -- esc > Network > Find NAS: who on the Wi-Fi network shares files (SMB), in a low-priority process
    def scan_start(self):
        if self.scan and self.scan.get("proc") and self.scan["proc"].poll() is None:
            self.scan["proc"].kill()
        sc = self.scan = {"hosts": [], "prog": 0.0, "sub": "", "err": "", "i": 0, "proc": None, "done": False}
        nice = ["nice", "-n", "10"] if os.name == "posix" else []
        fake = os.environ.get("CZDJ_SCAN_FAKE")       # PC tests: a script printing the scan protocol
        cmd = [fake] if fake else [os.path.join(HERE, "djnet.py"), "--scan"]
        try:
            sc["proc"] = subprocess.Popen(nice + [sys.executable, "-B", *cmd],
                                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except OSError as e:
            sc["err"], sc["done"] = str(e), True
            return

        def read():
            for ln in sc["proc"].stdout:
                t, _, v = ln.rstrip("\n").partition(" ")
                if t == "N":
                    sc["sub"] = v
                elif t == "P":
                    try:
                        sc["prog"] = float(v)      # a cut-off line (the scan was killed) is ignored
                    except ValueError:
                        pass
                elif t == "H":
                    ip, _, name = v.partition(" ")
                    h = sc["hosts"] + [(ip, name.strip())]
                    nas = lambda x: not re.search(r"^DS\d|NAS|DISKSTATION|SYNOLOGY|QNAP|^TS-|^RS\d|UNRAID|TRUENAS",
                                                  x[1], re.I)

                    def ipkey(x):
                        try:
                            return tuple(int(n) for n in x[0].split("."))
                        except ValueError:
                            return (999,) * 4

                    h.sort(key=lambda x: (nas(x), ipkey(x)))
                    rows = [("host", x) for x in sc["hosts"]] + [("again", None), ("back", None)]
                    cur = rows[min(sc["i"], len(rows) - 1)]
                    sc["hosts"] = h
                    rows = [("host", x) for x in h] + [("again", None), ("back", None)]
                    saved = next((j for j, x in enumerate(h) if x[0] == self.net.get("host")), None)
                    if sc.get("moved") and cur in rows:
                        sc["i"] = rows.index(cur)
                    else:
                        sc["i"] = saved if saved is not None else 0
                elif t == "E":
                    sc["err"] = v
            sc["proc"].wait()
            sc["done"] = True
        threading.Thread(target=read, daemon=True).start()

    def scan_rows(self):
        return [("host", h) for h in self.scan["hosts"]] + [("again", None), ("back", None)]

    def scan_key(self, k):
        sc = self.scan
        rows = self.scan_rows()
        sc["i"] = min(sc["i"], len(rows) - 1)
        if k in ("up", "f"):
            sc["i"], sc["moved"] = (sc["i"] - 1) % len(rows), True
        elif k in ("down", "x"):
            sc["i"], sc["moved"] = (sc["i"] + 1) % len(rows), True
        elif k in ("esc", "tab", "backspace", "left", "z"):
            self.scan_close()
        elif k == "r":
            self.scan_start()
        elif k in ("enter", "space", "right", "c"):
            what, h = rows[sc["i"]]
            if what == "again":
                self.scan_start()
            elif what == "back":
                self.scan_close()
            else:
                self.scan_pick(*h)

    def scan_close(self):
        if self.scan and self.scan.get("proc") and self.scan["proc"].poll() is None:
            self.scan["proc"].kill()
        self.scan = None

    def scan_pick(self, ip, name):
        """use this host; then straight on: its shares (if a login is set), else the user name"""
        self.scan_close()
        if ip != self.net.get("host"):
            self.net["host"], self.net_shares = ip, []
        self.net_changed()
        if N.read_auth()[0]:
            self.menu_i = NETMENU.index("Share")
            self.net_task("shares")
        else:
            self.menu_i = NETMENU.index("User")
            self.net_msg = f"{name or ip}: now set its user and password"

    def draw_scan(self, dr):
        sc = self.scan
        rows = self.scan_rows()
        x0, w, vis = 40, 240, 6
        n = min(vis, len(rows))
        h = 36 + n * 15 + 28
        y0 = max(1, min(18, (H - h) // 2))

        def fit(t, font, maxw):
            while t and dr.textlength(t, font=font) > maxw:
                t = t[:-1]
            return t

        dr.rounded_rectangle((x0, y0, x0 + w, y0 + h), 5, fill=OVER_BG, outline=DECK_COL[0])
        dr.text((x0 + 10, y0 + 3), "FIND A NAS", font=F10B, fill=DECK_COL[0])
        if sc["sub"]:
            sub = self.mq_fit("scansub", 0, dr, sc["sub"], F9, 120)
            dr.text((x0 + w - 9 - dr.textlength(sub, font=F9), y0 + 4), sub, font=F9, fill=DIM)
        by = y0 + 18
        dr.rectangle((x0 + 10, by, x0 + w - 10, by + 3), fill=(40, 40, 52))
        if not sc["done"]:
            dr.rectangle((x0 + 10, by, x0 + 10 + int((w - 20) * sc["prog"]), by + 3), fill=CUE_COL)
        else:
            dr.rectangle((x0 + 10, by, x0 + w - 10, by + 3), fill=PLAY_COL if sc["hosts"] else (120, 60, 60))
        i = min(sc["i"], len(rows) - 1)
        top = min(max(0, i - vis + 1), max(0, len(rows) - vis))
        for r in range(n):
            what, hh = rows[top + r]
            yy = y0 + 28 + r * 15
            if top + r == i:
                dr.rectangle((x0 + 3, yy - 1, x0 + w - 3, yy + 12), fill=SCAN_SEL)
            if what == "host":
                ip, name = hh
                use = ip == self.net.get("host")
                iw = dr.textlength(ip, font=F10)
                lab = ("\u2713 " if use else "") + (name or "(no name)")
                f = F10B if name else F10
                if top + r == i:
                    mark = "\u2713 " if use else ""
                    mw = dr.textlength(mark, font=f) + 1 if mark else 0
                    lab = mark + self.mq_fit("scan", (i, ip), dr, name or "(no name)", f, w - 26 - iw - mw)
                else:
                    lab = fit(lab, f, w - 26 - iw)
                dr.text((x0 + 10, yy), lab, font=F10B if name else F10,
                        fill=PLAY_COL if use else TXT if name else DIM)
                dr.text((x0 + w - 9 - iw, yy), ip, font=F10, fill=CUE_COL)
            else:
                dr.text((x0 + 10, yy), "Scan again" if what == "again" else "Back", font=F10, fill=TXT)
        yy = y0 + 30 + n * 15
        nh = len(sc["hosts"])
        if not sc["done"]:
            msg, col = f"Scanning\u2026 {int(sc['prog'] * 100)}%" + (f"  {nh} found" if nh else ""), TXT
        elif sc["err"]:
            msg, col = sc["err"], BAD_C
        else:
            msg, col = (f"{nh} found: enter to use one" if nh else "None found: is the NAS on this network?"), TXT
        dr.text((x0 + 10, yy), fit(msg, F9, w - 20), font=F9, fill=col)
        dr.text((x0 + 10, yy + 12), "SMB file servers only; no logins", font=F9, fill=DIM)

    def net_changed(self):
        self.net_msg = ""
        if self.net_path is not None:
            self.net_path = None
            self.list_dir()
        self.save_cfg()

    def rename_blocked(self, files):
        """no rename during a save, a playing deck, an analysis or video playback of this mix"""
        paths = {v for v in files.values() if isinstance(v, str)}
        if self.vid.saving:
            return "Still saving: rename later"
        if self.video_play is not None and self.video_play.path in paths:
            return "Video is playing"
        for d in self.decks:
            if d.playing and d.path in paths:
                return "Deck is playing this mix"
        for p in paths:
            if self.jobs.pending(p):
                return "Analysing this mix"
        return ""

    def rename_mix(self, old, text):
        base = os.path.splitext(os.path.basename(old or ""))[0]
        new = str(text or "").strip()
        if not valid_mix_name(new):
            self.toast("Unsafe mix name", 3.0)
            return False
        if new == base:
            return False
        files = recording_files(self.rec.out_dir).get(base)
        if not files:
            self.toast("Mix not found", 3.0)
            return False
        why = self.rename_blocked(files)
        if why:
            self.toast(why, 3.0)
            return False
        srcs = [os.path.join(self.rec.out_dir, n) for n in os.listdir(self.rec.out_dir)
                if os.path.splitext(n)[0] == base]
        pairs = [(p, os.path.join(self.rec.out_dir, new + os.path.splitext(p)[1])) for p in srcs]
        if any(os.path.exists(dst) for _, dst in pairs):
            self.toast("Name already exists", 3.0)
            return False
        keyed = [(p, dst, A.key_of(p)) for p, dst in pairs]  # old paths must exist when keyed
        for src, dst in pairs:                      # WAV, MP4, MKV / .part / any other sidecar
            try:
                os.rename(src, dst)
            except OSError as exc:
                self.toast("Rename failed: " + str(exc)[:32], 3.0)
                return False
        tracks = self.cfg.setdefault("tracks", {})
        last = self.cfg.get("last_tracks")
        for src, dst, ok in keyed:
            nk = A.key_of(dst)                      # size/mtime survive os.rename: move cache and cues
            for ext in (".npz", ".pcm"):
                a, b = os.path.join(CACHE, ok + ext), os.path.join(CACHE, nk + ext)
                try:
                    if os.path.exists(a):
                        os.replace(a, b)
                except OSError:
                    pass
            if ok in tracks:
                tracks[nk] = tracks.pop(ok)
            _meta.pop(ok, None)
            _meta.pop(nk, None)
            if src in A.NET:
                A.NET[dst] = A.NET.pop(src)
            for d in self.decks:
                if d.path == src:
                    d.path, d.key = dst, nk
            if isinstance(last, list):
                self.cfg["last_tracks"] = [dst if p == src else p for p in last]
                last = self.cfg["last_tracks"]
        self.cfg_dirty = time.monotonic()
        self.save_cfg()
        if self.popup is not None and self.popup[0] == "ok" and self.popup[1] == base:
            self.popup = ("ok", new, self.popup[2], self.popup[3])
        self.list_dir()
        self.toast("Renamed to " + new, 2.5)
        return True

    def edit_key(self, k):
        f, t = self.edit
        if k == "esc":
            self.edit = None
        elif k == "enter":
            self.edit = None
            if f == "Preset":                      # 0.3.134: empty keeps the old name
                ps, t = self.cfg["automix"], t.strip()
                if t:
                    ps[self.am_i]["name"] = am_unique(t, [p["name"] for j, p in enumerate(ps) if j != self.am_i])
                    self.save_cfg()
                return
            if f == "MixName":
                self.rename_mix(self.rename_from or "", t)
                self.rename_from = None
                return
            if f == "Name":                      # esc > Audio outputs > Rename; empty = the default name
                key, self.name_key = self.name_key, None
                devs = self.aud_devs                # one read: the refresh thread replaces the list
                if key is None and devs:
                    key = devs[self.aud_ren % len(devs)]["key"]
                if key is not None:
                    t = t.strip()[:20]
                    if t:
                        self.aud["names"][key] = t
                    else:
                        self.aud["names"].pop(key, None)
                    self.aud_msg = "Name: " + self.aud_name(key)
                    self.save_cfg()
                return
            if f == "Password" and not t:
                return
            if f == "Host":
                t = t.strip().removeprefix("smb://").strip("/\\")
                t, _, share = t.partition("/")              # "nas/music" fills in both
                if t != self.net.get("host"):
                    self.net["host"], self.net_shares = t, []
                if share:
                    self.net["share"] = share.strip("/\\")
            elif f == "Share":
                self.net["share"] = t.strip().strip("/\\")
            else:
                u, pw = N.read_auth()
                if f == "User":
                    u = t.strip()
                else:
                    pw = t
                N.write_auth(u, pw)
            self.net_changed()
        elif k == "backspace":
            self.edit[1] = t[:-1]
        elif k in CHARS and len(t) < 64:
            self.edit[1] = t + CHARS[k]["leftshift" in self.down or "rightshift" in self.down]

    def cue_label(self):
        on = [n for n, f in zip(("Master", "A", "B"), (MIX.cue_mst, self.decks[0].pfl, self.decks[1].pfl)) if f]
        return " + ".join(on) if on else "Off"

    CUE_SETS = ((0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0), (0, 0, 1),
                (1, 0, 1), (0, 1, 1), (1, 1, 1))  # A, B, master

    def phones_cue_step(self, step):
        cur = (int(bool(self.decks[0].pfl)), int(bool(self.decks[1].pfl)), int(bool(MIX.cue_mst)))
        i = self.CUE_SETS.index(cur) if cur in self.CUE_SETS else 0
        a, b, m = self.CUE_SETS[(i + step) % len(self.CUE_SETS)]
        self.decks[0].pfl, self.decks[1].pfl, MIX.cue_mst = bool(a), bool(b), m

    def mvol_step(self, sign, dt=None):
        """0.3.66: the master level: a tap 5%, held 50%/s"""
        MIX.mvol = min(1.0, max(0.0, MIX.mvol + sign * (0.05 if dt is None else 0.25 * dt)))
        if dt is None:
            MIX.mvol = round(MIX.mvol * 20) / 20
        self.toast(self.mvol_text(), 0.8)
        self.cfg_dirty = self.cfg_dirty or time.monotonic()

    def btv_refresh(self):
        """0.3.66: (thread) find the Bluetooth speaker's sink and read its volume"""
        def run():
            s = self.eng.master_sink if str(self.eng.master_sink or "").startswith("bluez_output") else bt_sink()
            self.btv = (s, sink_volume(s) if s else None)
            a = self.act
            if a is not None and a[1] == "btv":          # 0.3.118: the value arrives after the key
                if self.btv[1] is None:
                    self.act = None
                    self.toast("No Bluetooth speaker", 1.5)
                else:
                    self.adj_pop()
        threading.Thread(target=run, daemon=True).start()

    def btv_adj(self, sign, dt=None):
        """0.3.118: Del / P on the BT volume: a tap 5%, held 25%/s in 5% steps"""
        if dt is not None:
            self.btv_acc += 25.0 * dt
            if self.btv_acc < 5.0:
                return
            self.btv_acc -= 5.0
        if self.btv[1] is not None:
            self.btv_step(sign)
            self.adj_pop(False, 0.8)

    def btv_step(self, step):
        """0.3.66: the Bluetooth speaker's own volume (AVRCP), 5% steps"""
        s, v = self.btv
        if not s or v is None:
            self.btv_refresh()
            return
        v = (v // 5 + 1) * 5 if step > 0 else ((v + 4) // 5 - 1) * 5
        v = max(0, min(100, v))
        self.btv = (s, v)
        threading.Thread(target=lambda: set_sink_volume(s, v), daemon=True).start()

    # 0.3.68: esc > BT buffer: a WirePlumber rule for the bluez output node. It is read when the
    # speaker reconnects: no PipeWire/WirePlumber restart and no pactl/bluetoothctl calls here.
    def btbuf_apply(self):
        """Write/remove 61-czdj-btbuf.conf in a daemon thread, never on the UI thread."""
        idx = self.btbuf
        if not sys.platform.startswith("linux"):
            return                               # PC tests: no WirePlumber config to touch
        def job():
            path = os.path.expanduser("~/.config/wireplumber/wireplumber.conf.d/61-czdj-btbuf.conf")
            try:
                if not BT_BUF_SAMPLES[idx]:
                    try:
                        os.remove(path)
                    except FileNotFoundError:
                        pass
                    return
                os.makedirs(os.path.dirname(path), exist_ok=True)
                conf = (f'monitor.bluez.rules = [ {{ matches = [ {{ node.name = "~bluez_output.*" }} ], '
                        f'actions = {{ update-props = {{ node.latency = "{BT_BUF_SAMPLES[idx]}/48000" '
                        'session.suspend-timeout-seconds = 0 } } } ]\n')
                tmp = path + ".%d.tmp" % threading.get_ident()   # two quick taps must not interleave
                with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                    f.write(conf)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, path)
            except OSError:
                pass
        threading.Thread(target=job, daemon=True).start()

    def pvol_step(self, sign, dt=None):
        """a tap 5%, held 25%/s, as the master level"""
        MIX.pvol = min(1.0, max(0.0, MIX.pvol + sign * (0.05 if dt is None else 0.25 * dt)))
        if dt is None:
            MIX.pvol = round(MIX.pvol * 20) / 20
        self.toast(f"Phones volume {round(MIX.pvol * 100)}%", 0.8)
        self.cfg_dirty = self.cfg_dirty or time.monotonic()

    def phones_vol(self, step, wrap=False):
        v = round(MIX.pvol * 20) + step
        MIX.pvol = (v % 21 if wrap else min(20, max(0, v))) / 20
        self.cfg_dirty = self.cfg_dirty or time.monotonic()

    def toggle_cue_deck(self, di):
        d = self.decks[di]
        d.pfl = not d.pfl
        self.toast("Phones: " + self.cue_label(), 1.0)

    def toggle_cue_mst(self):
        MIX.cue_mst = int(not MIX.cue_mst)
        self.toast("Phones: " + self.cue_label(), 1.0)

    def menu_value(self, m, full=False):
        """full (0.3.133): names are not shortened, for the selected row that scrolls them"""
        if self.menu is NETMENU:
            if m == "Host":
                return self.net.get("host") or "not set"
            if m == "Find NAS":
                return "scan network"
            if m == "Share":
                return self.net.get("share") or "not set"
            if m == "User":
                return N.read_auth()[0] or "guest"
            if m == "Password":
                return "\u2022" * 6 if N.read_auth()[1] else "not set"
            if m == "Copy to card":
                return NET_MODES.get(self.net.get("mode"), NET_MODES["copy"])
            if m == "Copy speed":
                pace = self.net.get("pace")
                return "%d KB/s" % (pace if pace in NET_PACES else NET_PACE // 1000)
            return ""
        if self.menu is BTMENU:
            b = self.bt
            sel = next((d for d in b["devs"] if d["mac"] == b["sel"]), None)
            short = (sel["name"] if sel else "")[:None if full else 14] or (b["sel"][:17] if b["sel"] else "pick one")
            mac = short if b["sel"] else ""
            return {"On/Off": "On" if self.bt_on else "Off",
                    "Scan": (f"{len(b['scan']['found'])} found" if b["scan"] and b["scan"]["done"] else
                             "scanning\u2026" if b["scan"] else f"{BT_SCAN_SEC} s scan"),
                    "Devices": f"{len(b['devs'])} found",
                    "Trust/Pair": short, "Connect": mac, "Disconnect": mac,
                    "Forget": mac}.get(m, "")
        if m == "Pop ups":
            return "On" if self.cfg.get("popups", False) else "Off"
        if self.menu is GROUPS["Pop up types"]:
            if m == "All":
                return "On" if self.cfg.get("popups", False) else "Off"
            return "On" if self.popup_on.get(m, False) else "Off"
        if m in AUDIO_ITEMS:
            return self.audio_value(m)
        if self.menu is HDMI_MENU:
            return "current" if m == self.hdmi_mode else ""
        if self.menu is AUDMENU:
            if m in ("Master", "Phones"):
                key = self.aud[m.lower()]
                v = self.aud_name(key, full)
                if key not in ("auto", "off") and self.aud_devs and not self.aud_dev(key):
                    v += " (gone)"
                return v
            if m in ("Master adaptor", "Phones adaptor"):
                f = m.split()[0].lower()
                v = self.place_of(f)
                if v == "auto":
                    return "-"
                return PLACE_LABELS[v] + ("" if self.cfg.get("bt_radio", {}).get(f) in PLACE_CHOICES
                                         else " (pref)")
            if m == "Rename":
                devs = self.aud_devs                # one read: the refresh thread replaces the list
                return self.aud_name(devs[self.aud_ren % len(devs)]["key"], full) if devs else "-"
            if m == "Refresh":
                return "reading\u2026" if self.aud_busy else f"{len(self.aud_devs)} outputs"
            return ""
        if m in ("Internal BT", "USB BT"):
            return self.radio_power("internal" if m == "Internal BT" else "usb")
        if m in RADIOS:
            if self.radio_ok is None:
                return "\u2026"
            if RADIOS[m][0][:-4] not in self.radio_ok:
                return "n/a"
            return "Off" if self.cfg.get(*RADIOS[m]) else "On"
        if m == "Real-time":
            return {0: "no", 1: "yes", 2: "yes (rtkit)"}.get(self.eng.rt, "-")
        if m == "File server":
            return self.smbd or "\u2026"
        if m == "Audio outputs":
            return self.aud_name(self.aud["master"], full)
        if m == "HDMI output":
            return self.hdmi_mode
        if m == "Network":
            return self.net.get("host", "") if self.net_ready() else "set up"
        if m == "Bluetooth audio":
            return ("On" if self.bt_on else "Off") + (
                " \u00b7 " + (self.bt["status"].get("name") or self.bt["status"].get("mac"))[:None if full else 12]
                if self.bt_on and self.bt["status"].get("mac") else "")
        if self.rec_arm is not None and m == "Start recording":
            a = self.rec_arm
            left = self.rec_arm_left(a, time.monotonic())[0]
            return "IN %ds" % math.ceil(left) if left > 0 or a["mode"] != 1 else "REC PAUSE"
        if m == "Record type":
            return REC_KINDS[self.rec_kind_i]
        if m == "Record end":
            return REC_ENDS[self.rec_end_i]
        if m == "End recording":
            return "cancel wait" if self.rec_arm is not None else ""
        if m == "Start recording":
            if self.vid.active:
                elapsed = self.rec.status()[1]
                return f"REC {int(elapsed) // 60:02d}:{int(elapsed) % 60:02d} VID"
            if self.vid.saving:
                return f"SAVING {self.vid.save_percent()}%"
            rec, elapsed, mib, _dropped = self.rec.status()
            return (f"REC {int(elapsed) // 60:02d}:{int(elapsed) % 60:02d} {mib:.1f}M"
                    if rec else REC_KINDS[self.rec_kind_i])
        if m == "Record start":
            return REC_STARTS[self.rec_start_i]
        if m == "Recording":
            return REC_STARTS[self.rec_start_i]
        if m == "Record mix":
            rec, elapsed, mib, _dropped = self.rec.status()
            return (f"REC {int(elapsed) // 60:02d}:{int(elapsed) % 60:02d} {mib:.1f}M"
                    if rec else "OFF")
        if m == "Record video":
            if self.vid.active:
                elapsed = self.rec.status()[1]
                return f"REC {int(elapsed) // 60:02d}:{int(elapsed) % 60:02d} VID"
            return f"SAVING {self.vid.save_percent()}%" if self.vid.saving else "OFF"
        if m == "Fix BT audio":
            return "running\u2026" if self.fix_busy else ""
        if m == "Reset devices":
            return ""
        if m == "RB cue source":
            return RB_CUE_LABELS[self.rb_mode]
        if m == "Dropouts":
            return str(self.drops.total)
        if m == "Analyse all":
            j = self.jobs
            if not j.bulk_on or j.bulk_msg:
                return j.bulk_msg
            pct = int(j.bulk_progress()[2] * 100)
            if j.bulk_cur:
                return f"All {pct}%  Track {int(j.prog * 100)}%"
            return f"All {pct}% - {j.bulk_why()}"
        if m == "RB cue priority":
            return RB_PRIORITY_LABELS[self.rb_priority]
        if m == "Split cue" and self.eng.phones is not None:
            return "USB phones"
        if m == "Split cue" and self.eng.master_bt:
            return "Off (Bluetooth)"
        if m == "Phones cue":
            return self.cue_label()
        if m in FXB_ITEMS:
            return FX_NAMES[self.fx_buttons[FXB_ITEMS.index(m)]]
        if m == "Controller sound":
            return CL_SOUND_LABELS[self.ctl.sound()]
        if m == "Controller device":
            return self.cfg.get("ctl_card") or "Auto"
        if m in ("Set up controller", "Test controller", "Edit mapping"):
            if self.ctl.fd < 0:
                return "none"
            return self.ctl.cname + (" (learned)" if self.ctl.lmap is not None else "")
        if m == "Phones volume":
            return f"{round(MIX.pvol * 100)}%"
        if m == "BT volume":
            s, v = self.btv
            return "no speaker" if not s else "\u2026" if v is None else f"{v}%"
        if m == "BT codec":
            return self.btc_value()
        if m in GAIN_ITEMS:
            return f"{MIX.deck_db[GAIN_ITEMS.index(m)]:+.1f} dB"
        if m == "BT buffer":
            return BT_BUF_LABELS[self.btbuf]
        if m == "Auto mix":
            return self.cfg["automix"][self.cfg["automix_i"]]["name"]
        if self.menu is self.pick_menu:
            try:
                cur = int((self.pick or {}).get("get", lambda: 0)())
            except (TypeError, ValueError):
                cur = 0
            return "now" if m == self.menu[cur % len(self.menu)] else ""
        if m in COLOUR_ITEMS:
            try:
                i = int(self.cfg.get(COLOUR_ITEMS[m], 0))
            except (TypeError, ValueError):
                i = 0
            return COLOUR_CHOICES[i % len(COLOUR_CHOICES)][0]
        return {"Split cue": SPLIT_LABELS[self.eng.split_eff],
                "Quantize": "On" if self.quant else "Off",
                "Tempo range": f"\u00b1{RANGES[self.range_i]}%",
                "Pitch step": f"{PITCH_STEPS[self.pstep_i]:g}%",
                "Waveform zoom": f"{ZOOMS[self.zoom]} px/s",
                "View": VIEWS[self.view],
                "Colours": SCHEMES[self.view][self.cols[self.view]][0],
                "Waveform colours": WAVE_PALS[self.wpal][0]}.get(m, "")

    # -- drawing
    WY = (12, 40)          # zoomed waveforms (0.3.80: 30 px, together above both track overviews)
    WH = 34
    OY = (67, 76)          # overviews (8 px), black above and between them
    IY = (0, 84)           # info rows (11 px)
    PY = 95                # bottom panel

    # 0.3.36 Pioneer layout of the bottom panel: two CDJ panels and a DJM mixer between them
    DX = (1, 217)                          # deck panels (102 px wide)
    KX = (131, 176)                        # EQ / filter knob columns
    KY = (109, 122, 135, 148)              # knob rows: HI MID LOW filter
    GY, MY, DMN = 96, 146, 19              # 0.3.94: gain knobs' row, master knob, deck meter segments
    FX = (114, 205)                        # channel fader centres
    MX = (125, 192)                        # LED meters
    MMX, MMY, MMN = (155, 161), 144, 15    # 0.3.77: master left / right meters: x, bottom, segments
    FY0, FY1 = 103, 154                    # channel fader cap centre range (vol 1 .. 0)
    XF0, XF1, XFY = 122, 198, 165          # crossfader slot

    # 0.3.67 Twin CDJ: two 160 px halves (mock.py twin_h, design units = low-res pixels)
    TH = 160                               # half width, divider at x = 160
    TOY, TWY = 45, 18                      # 0.3.87: two name lines, zoomed waveform (26 px), overview
    TJX, TJY = 45, 92                      # 0.3.75: jog wheels (56 px); deck B is mirrored
    TFY0, TFY1 = 91, 149                   # channel fader cap centre range (vol 1 .. 0)
    TPY0, TPY1 = 92, 148                   # tempo fader cap centre range (down = faster)
    TXF0, TXF1, TXFY = 122, 198, 160       # crossfader slot
    TPX, TFX, TKX, TMEX = 8, 114, 131, 125  # deck A: tempo, channel fader, knobs, meter
    TKY = (89, 106, 123, 140)              # knob rows: HI MID LOW filter
    TGY = 72                               # 0.3.94: the gain knobs, above HI

    # 0.8.0 Twin CDJ Wide: the same control row, with two full-width lanes above it (y 0..63)
    WHY = (0, 32)                          # lane headers: badge, title, BPM, time left
    WWY = (9, 41)                          # zoomed waveforms, full width, 14 px tall
    WOY = (23, 55)                         # overviews, 8 px tall (the Twin strips)
    WWH = 14                               # wide waveform height (the Twin lane is 26)

    def put(self, fr, x, y, p, bg=None):
        """0.3.42: a Skin patch at (x, y): RGBA patches are blended over the background once, then cached.
        0.3.67: bg selects the Classic or Twin background (the same patch can sit over either)."""
        h, w = p.shape[:2]
        base = self.bg if bg is None else bg
        k = (id(p), x, y, id(base))
        c = self.comp.get(k)
        if c is None:
            a = p[:, :, 3:4].astype(np.float32) / 255
            c = self.comp[k] = (base[y:y + h, x:x + w] * (1 - a) + p[:, :, :3] * a + 0.5).astype(np.uint8)
        fr[y:y + h, x:x + w] = c

    def put_hi(self, fr, x, y, p, bg=None):
        """0.3.61: a Skin patch with text in it: in HIRES drawn as a full-resolution overlay (draw_mix)"""
        if HIRES:
            self.hisp.append((p, (x, y)))
        else:
            self.put(fr, x, y, p, bg)

    def bg_text(self, dr, xy, s, font, fill):
        """0.3.61: a label on the background: in HIRES drawn each frame (a cached overlay), not baked blocky"""
        if HIRES:
            self.bg_labels.append((xy, s, font, fill))
        else:
            FastDraw(dr._image).text(xy, s, font=font, fill=fill)

    def mix_names(self, dr, col):
        """0.3.77 Classic: the master meters take the middle, so each knob column has its own EQ names
        (whole words on HDMI; the 320 px panel only has room for a letter)"""
        for i, lab in enumerate(("HI", "MID", "LOW")):
            s, f = lab[0], F7B
            for cx in (149.5, 170.5):
                self.bg_text(dr, (cx - dr.textlength(s, font=f) / 2, self.KY[i] + 2), s, f, col)
        s, f = "G", F7B
        for cx in (149.5, 170.5):
            self.bg_text(dr, (cx - dr.textlength(s, font=f) / 2, self.GY + 2), s, f, col)

    def set_colours(self):
        def pick(key):
            try:
                i = int(self.cfg.get(key, 0))
            except (TypeError, ValueError):
                i = 0
            return COLOUR_CHOICES[i % len(COLOUR_CHOICES)][1]
        set_look(self.look, SCHEMES[self.view][self.cols[self.view]],
                 extra={"artist": pick("artist_c"), "track": pick("track_c"), "cdj": pick("cdj_c")})

    def make_bg(self):
        b = self.make_bg_plain()
        if TINT:
            t = np.array(TINT, np.float32)
            for a in (b, self.bg_twin, self.bg_wide):
                a[:] = np.minimum(255, a * t).astype(np.uint8)
        return b

    def make_bg_plain(self):
        self.dz = None                                 # 0.3.71: everything must be redrawn
        self.WH = 26                                   # 0.3.94: Classic too, for a taller bottom section
        self.comp = {}
        self.bg_labels, self.hisp = [], []
        self.ov_half = {}                              # 0.3.67: half-width overviews for Twin CDJ
        if not hasattr(self, "jog_a"):
            self.jog_a, self.jog_t = [0.0, 0.0], time.monotonic()
        # 0.8.0: Controller 46, Twin CDJ 56, Twin CDJ Wide 52 (it sits lower, under the SYNC / LOOP row)
        Skin.set_jog(52)
        t0 = time.monotonic()                   # 0.3.49: render every jog platter step now, not while playing
        for i in range(Skin.JOG_N):             # (lazy steps cost ~10 ms each on the Pi: the first loops stuttered)
            Skin.jog_lit(i)
        Skin.jog_sparse()
        if HIRES:
            JogHi.warm()
        Skin.warm_ms = (time.monotonic() - t0) * 1000
        self.peaks = [0.0, 0.0]
        self.mpeaks = [0.0, 0.0]                       # 0.3.76: master left, right
        self.peak_t = time.monotonic()
        self.set_wave_cols()
        if CYBER:
            b = self.classic_gaps(self.make_bg_cyber())
            self.bg_twin = self.make_bg_twin(b)
            self.bg_wide = self.make_bg_wide()          # 0.8.0: the full-width Twin
            return b
        self.sep = np.array((40, 40, 52), np.uint8)
        self.pulse = None
        img = Image.new("RGB", (W, H), BG)
        dr = ImageDraw.Draw(img)           # plain draw: in HIRES the FastDraw layer would lose it
        PY = self.PY
        dr.rectangle((0, PY, W - 1, H - 1), fill=EDGE)
        n = H - PY
        for i in range(1, n):                                  # 0.3.38: lit from above, darker to the bottom
            f = 1.0 + 0.28 * (1 - i / n) ** 2
            for xa, xb, base in ((self.DX[0], self.DX[0] + 101, DECK_BG), (self.DX[1], self.DX[1] + 101, DECK_BG),
                                 (105, 214, MIX_BG)):
                c = tuple(min(255, int(v * f + (i % 2))) for v in base)   # faint brushed lines
                dr.line((xa, PY + i, xb, PY + i), fill=c)
        for x0 in self.DX:                                     # CDJ panels: bevelled edges
            dr.line((x0, PY + 1, x0 + 101, PY + 1), fill=(92, 94, 106))
            dr.line((x0, PY + 1, x0, H - 1), fill=(48, 49, 57))
            dr.line((x0 + 101, PY + 1, x0 + 101, H - 1), fill=(12, 12, 15))
            dr.rectangle((x0 + 1, PY + 3, x0 + 100, PY + 17), fill=LCD_BG, outline=LCD_EDGE)   # tempo LCD
            dr.line((x0 + 2, PY + 4, x0 + 99, PY + 4), fill=tuple(v + 10 for v in LCD_BG))  # glass sheen
        dr.line((105, PY + 1, 214, PY + 1), fill=(56, 56, 66))                                 # DJM mixer
        self.mix_names(dr, MIX_LAB)
        for c in self.FX:                                      # fader slots and their scale
            dr.rectangle((c - 1, self.FY0 - 3, c, self.FY1 + 3), fill=(0, 0, 0))
            for k in range(11):
                y = self.FY0 + round(k * (self.FY1 - self.FY0) / 10)
                w = 2 if k % 5 else 3
                dr.line((c - 4 - w, y, c - 5, y), fill=(70, 70, 80))
                dr.line((c + 4, y, c + 3 + w, y), fill=(70, 70, 80))
        dr.rectangle((self.XF0, self.XFY, self.XF1, self.XFY + 1), fill=(0, 0, 0))            # crossfader
        for k in range(9):
            x = self.XF0 + round(k * (self.XF1 - self.XF0) / 8)
            dr.line((x, self.XFY - 3, x, self.XFY - 2), fill=(70, 70, 80) if k % 4 else (120, 120, 135))
        self.bg_text(dr, (109, 159), "A", F8B, DECK_COL[0])
        self.bg_text(dr, (206, 159), "B", F8B, DECK_COL[1])
        if TRIM:                                         # 0.3.191: light looks stay flat
            self.silver_trim(img, dr)
        # 0.3.38 waveform lanes: a soft vertical glow behind, and band colours shaded brighter at the centre
        h = self.WH
        yy = np.abs(np.arange(h) - (h - 1) / 2) / ((h - 1) / 2)              # 0 centre .. 1 edge
        g = (1 - yy) ** 2
        wb = np.ascontiguousarray(np.broadcast_to(
            (np.array(WAVE_BG, np.float32) + g[:, None] * (12, 12, 20))[:, None, :],
            (h, W, 3)).astype(np.uint8))
        wb[(h - 1) // 2:(h - 1) // 2 + 1] = (30, 30, 42)            # centre line
        self.wave_bgs = [wb, wb]
        hw = self.WWH                                       # 0.8.0: the 16-row Twin CDJ Wide lane
        yw = np.abs(np.arange(hw) - (hw - 1) / 2) / ((hw - 1) / 2)
        wbw = np.ascontiguousarray(np.broadcast_to(
            (np.array(WAVE_BG, np.float32) + ((1 - yw) ** 2)[:, None] * (12, 12, 20))[:, None, :],
            (hw, W, 3)).astype(np.uint8))
        wbw[(hw - 1) // 2:(hw - 1) // 2 + 1] = (30, 30, 42)
        self.wave_bgs_wide = [wbw, wbw]
        b = self.classic_gaps(np.array(img))
        self.bg_twin = self.make_bg_twin(b)
        self.bg_wide = self.make_bg_wide()              # 0.8.0: the full-width Twin
        return b

    def classic_gaps(self, b):
        """0.8.0: the classic Controller view is gone, so there are no lane gaps to cut out."""
        return b

    def make_bg_twin(self, base):
        """0.3.75 Twin CDJ: two small decks with one mixer between them; bake the static parts once
        (design units = low-res pixels). The dynamic parts are stamped on top each frame."""
        self.twin_labels = []
        arr = np.empty_like(base)
        arr[:] = BG
        for di, x0 in enumerate((0, self.TH)):
            x1 = x0 + self.TH - 1
            arr[0:self.TWY, x0:x1 + 1] = PANEL
            arr[self.TWY:self.TWY + self.WH, x0:x1 + 1] = self.wave_bgs[di][:, :self.TH]
            arr[self.TOY:self.TOY + 8, x0:x1 + 1] = (6, 6, 10)
            arr[54:64, x0:x1 + 1] = STRIP
            arr[64:170, x0:x1 + 1] = DECK_BG
            x = tdx(di, 3)
            arr[65:86, x:x + 98] = LCD_BG
        # 0.8.2: the CDJ display carries the same ghost-dot cells as the track names
        for gx in (3, 219):
            for cy in (66, 75):
                for cx in range(gx + 2, gx + 92, 6):
                    arr[cy + 1:cy + 8, cx:cx + 5] = (14, 24, 34)
        arr[:, 159:161] = (60, 60, 74)                            # the divider
        arr[self.TWY:self.TOY + 8, self.TH - 2:self.TH + 1] = 0   # 0.3.80: black down both waveform rows
        arr[self.TWY + self.WH:self.TOY] = 0                      # and between them
        arr[64:170, 104:216] = PANEL                              # the mixer
        arr[self.TXFY:self.TXFY + 2, self.TXF0:self.TXF1 + 1] = (0, 0, 0)
        img = Image.fromarray(arr)
        dr = ImageDraw.Draw(img)

        def lab(x, y, s, f=F8, c=DIM):
            if HIRES:
                self.twin_labels.append(((x, y), s, f, c))        # drawn each frame: no doubled text
            else:
                FastDraw(img).text((x, y), s, font=f, fill=c)

        for di, x0 in enumerate((0, self.TH)):
            x1 = x0 + self.TH - 1
            edge = tuple(int(v * 0.55) for v in DECK_COL[di])
            dr.rectangle((x0, self.TWY, x1, self.TWY + self.WH - 1), outline=edge)    # zoomed wave frame
            dr.rectangle((x0 + 2, self.TOY, x1 - 2, self.TOY + 7), outline=(32, 32, 42))
            x = tdx(di, 3)
            dr.rectangle((x, 65, x + 97, 85), outline=LCD_EDGE)   # BPM / pitch, remaining time
            px = tdx(di, self.TPX)
            dr.rounded_rectangle((px - 5, 88, px + 5, 152), 2, fill=(18, 18, 24), outline=(50, 50, 62))
            dr.line((px, self.TPY0 - 1, px, self.TPY1 + 1), fill=(0, 0, 0))
            for i in range(9):                                    # tempo scale
                y = self.TPY0 + round(i * (self.TPY1 - self.TPY0) / 8)
                w = 3 if i in (0, 4, 8) else 2
                dr.line((px - 4, y, px - 4 + w, y), fill=(140, 140, 155) if i == 4 else (60, 60, 72))
            ym = (self.TPY0 + self.TPY1) // 2
            dr.rectangle((px + 2, ym - 1, px + 4, ym + 1), fill=PLAY_COL)   # the 0% LED
            fx = tx(di, self.TFX, 1)                              # channel fader slot + scale
            dr.rectangle((fx - 1, self.TFY0 - 3, fx, self.TFY1 + 3), fill=(0, 0, 0))
            for i in range(11):
                y = self.TFY0 + round(i * (self.TFY1 - self.TFY0) / 10)
                w = 2 if i % 5 else 3
                dr.line((fx - 4 - w, y, fx - 5, y), fill=(70, 70, 80))
                dr.line((fx + 4, y, fx + 3 + w, y), fill=(70, 70, 80))
        span = self.TXF1 - self.TXF0
        for k in range(9):                                        # crossfader scale
            x = self.TXF0 + round(k * span / 8)
            dr.line((x, self.TXFY - 3, x, self.TXFY - 2), fill=(70, 70, 80) if k % 4 else (120, 120, 135))
        lab(110, self.TXFY - 5, "A", F8B, DECK_COL[0])
        lab(205, self.TXFY - 5, "B", F8B, DECK_COL[1])
        # 0.3.76: the master meters take the middle, so each knob column has its own names beside it
        # (whole words on HDMI; the 320 px panel only has room for a letter)
        for row, s in enumerate(("HI", "MID", "LOW", "FILT")):
            s, f = s[0], F7B
            for cx in (149.5, 170.5):
                lab(cx - dr.textlength(s, font=f) / 2, self.TKY[row] + 2, s, f)
        s, f = "G", F7B
        for cx in (149.5, 170.5):
            lab(cx - dr.textlength(s, font=f) / 2, self.TGY + 2, s, f)
        return np.array(img)

    def make_bg_wide(self):
        """0.8.0 Twin CDJ Wide: the Twin's control row from y 64 down is kept as it is; the top gets two
        full-width lanes (header, 16 px wave, 8 px overview) instead of the two 160 px halves."""
        arr = self.bg_twin.copy()
        for di, hy in enumerate(self.WHY):
            arr[hy:hy + 9, :] = PANEL
            arr[self.WWY[di]:self.WWY[di] + self.WWH, :] = self.wave_bgs_wide[di]
            arr[self.WOY[di]:self.WOY[di] + 8, :] = (6, 6, 10)
            arr[self.WOY[di] + 8, :] = (8, 8, 12)          # 1 px gap under each lane
        img = Image.fromarray(arr)
        dr = ImageDraw.Draw(img)
        for di, hy in enumerate(self.WHY):
            edge = tuple(int(v * 0.55) for v in DECK_COL[di])
            y = self.WWY[di]
            dr.rectangle((0, y, W - 1, y + self.WWH - 1), outline=edge)      # zoomed wave frame
            oy = self.WOY[di]
            dr.rectangle((2, oy, W - 3, oy + 7), outline=(32, 32, 42))
        return np.array(img)

    def silver_trim(self, img, dr):
        """0.3.46 Pioneer: silver stage dressing baked into the background: a chrome rail over the panels,
        brushed pillars between them, polished bevels and silver LCD bezels. Lit from the top left,
        with a slow specular sheen along the length and a faint brushed grain (fixed seed: same every start)"""
        PY = self.PY
        rnd = np.random.default_rng(46)
        px = img.load()

        def silv(v):                                     # lightness 0..1 -> a cool, slightly blue silver
            v = max(0.0, min(1.0, v))
            g = 40 + 205 * v
            return (int(g * 0.95), int(g * 0.97), int(min(255, g * 1.02 + 4)))

        def sheen(x, y):                                 # broad highlight towards the upper left
            return 0.10 * math.cos((x - 70) / W * math.pi * 1.6) + 0.05 * math.cos((y - PY) / 64 * math.pi)

        for x in range(W):                               # the rail: bright top edge over a polished band
            g = rnd.normal(0, 0.025)
            px[x, PY] = silv(0.80 + sheen(x, PY) + g)
            if PY > 0:
                px[x, PY - 1] = silv(0.30 + 0.6 * sheen(x, PY) + g)
        H0 = PY + 1
        for xa, xb in ((0, 0), (103, 104), (215, 216), (W - 1, W - 1)):   # brushed pillars between the panels
            for y in range(H0, H):
                f = (y - H0) / max(1, H - 1 - H0)
                for x in range(xa, xb + 1):
                    side = 0.12 if x == xa and xb > xa else -0.05 if xb > xa else 0.0
                    px[x, y] = silv(0.62 - 0.30 * f + side + sheen(x, y) + rnd.normal(0, 0.03))
        for x0, x1 in ((self.DX[0], self.DX[0] + 101), (105, 214), (self.DX[1], self.DX[1] + 101)):
            for x in range(x0, x1 + 1):                  # polished top bevel, a darker shadow line under it
                px[x, H0] = silv(0.70 + sheen(x, H0) + rnd.normal(0, 0.02))
                c = px[x, H0 + 1]
                px[x, H0 + 1] = tuple(int(v * 0.55) for v in c)
            for y in range(H0 + 1, H):                   # thin side bevels: light left, dark right
                f = (y - H0) / max(1, H - 1 - H0)
                px[x0, y] = silv(0.42 - 0.22 * f)
                px[x1, y] = silv(0.10 - 0.06 * f)
            for x in range(x0, x1 + 1):                  # the front edge: a narrow polished lip
                px[x, H - 1] = silv(0.36 + sheen(x, H - 1) * 0.6)
        for x0 in self.DX:                               # silver bezels around the tempo LCDs
            a, b, t, u = x0 + 1, x0 + 100, PY + 3, PY + 17
            for x in range(a, b + 1):
                px[x, t] = silv(0.78 + sheen(x, t))
                px[x, u] = silv(0.30 + sheen(x, u) * 0.5)
            for y in range(t, u + 1):
                f = (y - t) / (u - t)
                px[a, y] = silv(0.70 - 0.35 * f)
                px[b, y] = silv(0.28 - 0.12 * f)
            dr.line((a + 1, t + 1, b - 1, t + 1), fill=(0, 0, 0))   # the glass sits just inside the bezel

    def make_bg_cyber(self):
        """0.3.42 Cyber look: chamfered panels with glowing neon outlines (blurred once here, free per frame)"""
        from PIL import ImageFilter
        PY = self.PY
        img = Image.new("RGB", (W, H), BG)
        dr = ImageDraw.Draw(img)
        dr.rectangle((0, PY, W - 1, H - 1), fill=(3, 2, 8))
        c, cm = 6, 5
        xa, xb = self.DX[0], self.DX[0] + 101
        pa = [(xa + c, PY + 1), (xb, PY + 1), (xb, H - 1), (xa, H - 1), (xa, PY + 1 + c)]
        xa, xb = self.DX[1], self.DX[1] + 101
        pb = [(xa + c, PY + 1), (xb, PY + 1), (xb, H - 1), (xa, H - 1), (xa, PY + 1 + c)]
        pm = [(105 + cm, PY + 1), (214 - cm, PY + 1), (214, PY + 1 + cm), (214, H - 1), (105, H - 1),
              (105, PY + 1 + cm)]
        panels = ((pa, DECK_BG, DECK_COL[0]), (pb, DECK_BG, DECK_COL[1]), (pm, MIX_BG, NEON_MIX))
        for pts, fill, _ in panels:
            dr.polygon(pts, fill=fill)
        a = np.array(img)
        yy, xx = np.mgrid[0:H, 0:W]
        dots = ((yy % 4 == 2) & (xx % 4 == 2) & (yy > PY + 2)
                & ((a == DECK_BG).all(-1) | (a == MIX_BG).all(-1)))
        a[dots] += np.array((7, 6, 14), np.uint8)                       # faint tech dot grid
        img = Image.fromarray(a)
        dr = ImageDraw.Draw(img)
        glow = Image.new("RGB", (W, H), (0, 0, 0))
        gd = ImageDraw.Draw(glow)
        lcds = []
        for di, x0 in enumerate(self.DX):                               # tempo LCDs, the outer corner cut
            l, r, t, b = x0 + 2, x0 + 99, PY + 3, PY + 17
            pts = [(l + 4, t), (r, t), (r, b), (l, b), (l, t + 4)]
            dr.polygon(pts, fill=LCD_BG)
            lcds.append((pts, DECK_COL[di]))
        for pts, _, col in panels:
            gd.line(pts + [pts[0]], fill=col, width=2)
        for pts, col in lcds:
            gd.line(pts + [pts[0]], fill=tuple(v // 2 for v in col), width=1)
        bl = np.array(glow.filter(ImageFilter.GaussianBlur(1.8)), np.float32)
        a = np.minimum(255, np.array(img, np.float32) + bl * 0.9).astype(np.uint8)
        img = Image.fromarray(a)
        dr = ImageDraw.Draw(img)
        self.pulse = []
        for i, (pts, _, col) in enumerate(panels):
            dr.line(pts + [pts[0]], fill=tuple(int(v * 0.72) for v in col), width=1)
            hi = tuple(min(255, int(v * 0.6) + 70) for v in col)            # HUD brackets either side of the cut
            p0, p1 = pts[0], pts[-1]
            dr.line((p0, (p0[0] + 8, p0[1])), fill=hi)
            dr.line((p1, (p1[0], p1[1] + 8)), fill=hi)
            if i < 2:
                m = Image.new("L", (W, H), 0)
                ImageDraw.Draw(m).line(pts + [pts[0]], fill=255, width=1)
                ys, xs = np.nonzero(np.array(m))
                self.pulse.append((ys, xs, np.array(col, np.float32) * 0.72))
        for pts, col in lcds:
            dr.line(pts + [pts[0]], fill=tuple(int(v * 0.55) for v in col))
        self.mix_names(dr, (150, 132, 200))
        for c in self.FX:                                      # fader slots and their scale
            dr.rectangle((c - 1, self.FY0 - 3, c, self.FY1 + 3), fill=(0, 0, 0))
            for k in range(11):
                y = self.FY0 + round(k * (self.FY1 - self.FY0) / 10)
                w = 2 if k % 5 else 3
                tc = (110, 90, 170) if k % 5 == 0 else (56, 50, 86)
                dr.line((c - 4 - w, y, c - 5, y), fill=tc)
                dr.line((c + 4, y, c + 3 + w, y), fill=tc)
        span = self.XF1 - self.XF0                             # crossfader: a cyan to magenta slot
        for x in range(self.XF0, self.XF1 + 1):
            f = (x - self.XF0) / span
            col = tuple(int((DECK_COL[0][j] * (1 - f) + DECK_COL[1][j] * f) * 0.55) for j in range(3))
            dr.line((x, self.XFY, x, self.XFY + 1), fill=col)
        for k in range(9):
            x = self.XF0 + round(k * span / 8)
            dr.line((x, self.XFY - 3, x, self.XFY - 2), fill=(56, 50, 86) if k % 4 else (130, 110, 190))
        self.bg_text(dr, (109, 159), "A", F8B, DECK_COL[0])
        self.bg_text(dr, (206, 159), "B", F8B, DECK_COL[1])
        # waveform lanes: scanlines, a purple glow at the centre, the deck's neon along both edges
        h = self.WH
        yy = np.abs(np.arange(h) - (h - 1) / 2) / ((h - 1) / 2)
        edge = np.minimum(np.arange(h), h - 1 - np.arange(h)).astype(np.float32)
        base = np.array(WAVE_BG, np.float32) + ((1 - yy) ** 2)[:, None] * (5, 4, 12)
        base *= np.where(np.arange(h) % 2, 0.85, 1.0)[:, None]
        self.wave_bgs = []
        for di in range(2):
            col = np.array(DECK_COL[di], np.float32)
            lane = base + np.exp(-edge / 0.8)[:, None] * col * 0.28
            lane[(h - 1) // 2] = col * 0.22                    # centre line
            self.wave_bgs.append(np.ascontiguousarray(
                np.broadcast_to(np.minimum(255, lane)[:, None, :], (h, W, 3)).astype(np.uint8)))
        hw = self.WWH                                       # 0.8.0: the same lane, 16 rows tall
        yw = np.abs(np.arange(hw) - (hw - 1) / 2) / ((hw - 1) / 2)
        ew = np.minimum(np.arange(hw), hw - 1 - np.arange(hw)).astype(np.float32)
        bw = np.array(WAVE_BG, np.float32) + ((1 - yw) ** 2)[:, None] * (5, 4, 12)
        bw *= np.where(np.arange(hw) % 2, 0.85, 1.0)[:, None]
        self.wave_bgs_wide = []
        for di in range(2):
            col = np.array(DECK_COL[di], np.float32)
            lane = bw + np.exp(-ew / 0.8)[:, None] * col * 0.28
            lane[(hw - 1) // 2] = col * 0.22
            self.wave_bgs_wide.append(np.ascontiguousarray(
                np.broadcast_to(np.minimum(255, lane)[:, None, :], (hw, W, 3)).astype(np.uint8)))
        f = np.linspace(0, 1, W)[:, None]
        self.sep = ((np.array(DECK_COL[0]) * (1 - f) + np.array(DECK_COL[1]) * f) * 0.45).astype(np.uint8)
        return np.array(img)

    def set_wave_cols(self):
        """the zoomed waveform's band colours, shaded brighter at the centre: (h, 1, 3) each"""
        self.dz = None
        h = self.WH
        yy = np.abs(np.arange(h) - (h - 1) / 2) / ((h - 1) / 2)
        sh = (0.62 + 0.38 * (1 - yy) ** 0.7)[:, None, None]
        self.wcol = [np.minimum(255, sh * np.array(c, np.float32) + 18 * (1 - yy)[:, None, None]).astype(np.uint8)
                     for c in (LOW_C, MID_C, HIGH_C)]
        hw = self.WWH                                       # 0.8.0: the 16-row Twin CDJ Wide lane
        yw = np.abs(np.arange(hw) - (hw - 1) / 2) / ((hw - 1) / 2)
        shw = (0.62 + 0.38 * (1 - yw) ** 0.7)[:, None, None]
        self.wcol_wide = [np.minimum(255, shw * np.array(c, np.float32) + 18 * (1 - yw)[:, None, None]).astype(np.uint8)
                          for c in (LOW_C, MID_C, HIGH_C)]

    def wave(self, fr, d, y0, x0=0, w=W, h=None):
        """0.3.67: x0 / w let Twin CDJ draw the same CDJ wave in each 160 px half;
        the Classic call keeps its defaults and is unchanged. 0.8.0: h gives Twin CDJ Wide its shorter lane."""
        h = self.WH if h is None else h
        if CDRAW and self._c_wave(fr, d, y0, x0, w, h):     # 0.8.20: the wide lane too (h != WH)
            return
        wb, wc = (self.wave_bgs, self.wcol) if h == self.WH else (self.wave_bgs_wide, self.wcol_wide)
        reg = fr[y0:y0 + h, x0:x0 + w]
        reg[:] = wb[d.idx][:, x0:x0 + w]
        if not d.loaded:
            return
        pps = ZOOMS[self.zoom]
        arr = d.zw[self.zoom]
        t = d.heard() / SR
        c0 = int(round(t * pps)) - w // 2
        seg = np.zeros((w, 4), np.uint8)
        a, b = max(0, c0), min(len(arr), c0 + w)
        if b > a:
            seg[a - c0:b - c0] = arr[a:b]
        half = (h - 2) / 2
        hl = seg[:, 1] * (half / 255)
        hm = seg[:, 2] * (half / 255 * 0.8)
        hh = seg[:, 3] * (half / 255 * 0.55)
        yy = np.abs(np.arange(h) - (h - 1) / 2)[:, None]
        lc, mc, hc = wc
        np.copyto(reg, lc, where=(yy <= hl[None, :] + 0.4)[..., None])
        np.copyto(reg, mc, where=(yy <= hm[None, :])[..., None])
        np.copyto(reg, hc, where=(yy <= hh[None, :])[..., None])
        cx = w // 2
        played = reg[:, :cx]                                  # 0.3.38: the part already heard is dimmed (CDJ)
        played -= played >> 2
        played -= played >> 3
        # loop
        if d.loop:
            x1 = int(d.loop[0] / SR * pps) - c0
            x2 = int(d.loop[1] / SR * pps) - c0
            x1, x2 = max(0, x1), min(w, x2)
            if x2 > x1:
                r = reg[:, x1:x2].astype(np.float32)
                reg[:, x1:x2] = (r * 0.5 + np.array(LOOP_COL) * 0.45).astype(np.uint8)
        # beat grid
        spb = 60.0 / d.bpm
        tl, tr = c0 / pps, (c0 + w) / pps
        k0 = math.ceil((tl - d.grid0) / spb)
        k1 = math.floor((tr - d.grid0) / spb)
        if k1 - k0 < 200:
            for kk in range(k0, k1 + 1):
                x = int(round((d.grid0 + kk * spb) * pps)) - c0
                if 0 <= x < w:
                    bar = kk % 4 == 0
                    c = (255, 60, 60) if bar else (210, 210, 220)
                    ln = 5 if bar else 3
                    if bar:
                        reg[:, x] = (reg[:, x] * 0.5 + 60).astype(np.uint8)
                    reg[:ln, x] = c
                    reg[h - ln:, x] = c
        if d.loop:                                       # 0.3.140: solid edges, where they are in sight
            x1 = max(0, int(d.loop[0] / SR * pps) - c0)
            x2 = min(w, int(d.loop[1] / SR * pps) - c0)
            if x2 > x1:
                if x1 > 0:
                    reg[:, x1:min(x1 + 2, x2)] = LOOP_COL
                if x2 < w:
                    reg[:, max(x2 - 2, x1):x2] = LOOP_COL
        # cues
        for p, col in [(d.cue, CUE_LIGHT)]:
            x = int(p / SR * pps) - c0
            if 0 <= x < w:
                reg[:, x] = col
                reg[0:4, max(0, x - 2):x + 3] = col
        b = d.beat(d.heard())                            # 0.3.38: the playhead glows, flaring on each beat
        k = 0.22 + (0.5 * (1 - (b - math.floor(b))) ** 3 if d.playing else 0.0)
        gl = reg[:, cx - 4:cx + 4].astype(np.uint16)
        gl = gl + ((255 - gl) * (k * np.array((0.35, 0.7, 1.0, 1.0, 1.0, 1.0, 0.7, 0.35)))[None, :, None]).astype(np.uint16)
        reg[:, cx - 4:cx + 4] = gl
        reg[:, cx - 1:cx + 1] = (255, 255, 255)
        reg[0, cx - 4:cx + 4] = (255, 255, 255)          # CDJ playhead: small triangles top and bottom
        reg[1, cx - 3:cx + 3] = (255, 255, 255)
        reg[h - 1, cx - 4:cx + 4] = (255, 255, 255)
        reg[h - 2, cx - 3:cx + 3] = (255, 255, 255)

    def _c_wave(self, fr, d, y0, x0=0, w=W, h=None):
        """0.3.75: wave() in C (cmix_wave_x); False when these arrays are not what it takes.
        h is the lane's height: WH (Classic, Twin) or WWH (Twin Wide)."""
        if h is None:
            h = self.WH
        if h == self.WH:
            bgs, cols = self.wave_bgs, self.wcol
        elif h == self.WWH:
            bgs, cols = self.wave_bgs_wide, self.wcol_wide
        else:
            return False
        if not d.loaded:
            fr[y0:y0 + h, x0:x0 + w] = bgs[d.idx][:, x0:x0 + w]
            return True
        arr = d.zw[self.zoom]
        pf, pb, pa = _ptr(fr), _ptr(bgs[d.idx]), _ptr(arr)
        if pf is None or pb is None or pa is None or arr.dtype != np.uint8 or arr.ndim != 2 or arr.shape[1] != 4:
            return False
        pps = ZOOMS[self.zoom]
        c0 = int(round(d.heard() / SR * pps)) - w // 2
        la = lb = 0
        if d.loop:
            x1 = int(d.loop[0] / SR * pps) - c0
            x2 = int(d.loop[1] / SR * pps) - c0
            x1, x2 = max(0, x1), min(w, x2)
            if x2 > x1:
                la, lb = x1, x2
        spb = 60.0 / d.bpm
        k0 = math.ceil((c0 / pps - d.grid0) / spb)
        k1 = math.floor(((c0 + w) / pps - d.grid0) / spb)
        cue_x = int(d.cue / SR * pps) - c0
        b = d.beat(d.heard())
        glow = 0.22 + (0.5 * (1 - (b - math.floor(b))) ** 3 if d.playing else 0.0)
        lc, mc, hc = cols
        CMIX.cmix_wave_x(pf, W, H, x0, w, y0, h, pb, pa, len(arr), c0, _ptr(lc), _ptr(mc), _ptr(hc),
                         la, lb, k0, k1, spb, d.grid0, pps, cue_x, glow)
        return True

    def _c_overview(self, fr, d, y0, x0, w, img, dim):
        """0.3.75: overview() of a loaded deck in C (cmix_ovx); False when these arrays are not what it takes"""
        pf, pi, pd = _ptr(fr), _ptr(img), _ptr(dim)
        if pf is None or pi is None or pd is None or img.shape != (8, w, 3) or dim.shape != (8, w, 3) \
                or img.dtype != np.uint8 or dim.dtype != np.uint8:
            return False
        x = int(d.heard() / max(1, d.n) * w)
        la = lb = 0
        if d.loop:
            la, lb = int(d.loop[0] / d.n * w), int(d.loop[1] / d.n * w) + 1
        left = (d.n - d.heard()) / SR
        flash = 1 if (d.playing and left < 30 and int(time.monotonic() * 3) % 2) else 0
        CMIX.cmix_ovx(pf, W, H, x0, w, y0, pi, pd, x, la, lb, int(d.cue / d.n * w), flash)
        return True

    def hot_marks(self, reg, d):
        w = reg.shape[1]
        for j, p in enumerate(d.hot):
            if p is not None:
                x = min(w - 2, max(0, int(p / d.n * w)))
                reg[5:8, x:x + 2] = HOT_COLS[j]

    def overview(self, fr, d, y0, x0=0, w=W):
        """0.3.67: x0 / w give Twin CDJ a half-width strip; Classic uses the full 320 px as before."""
        h = 8
        reg = fr[y0:y0 + h, x0:x0 + w]
        if not d.loaded:
            reg[:] = WAVE_BG
            return
        if w == W:
            img, dim = d.ov[0], d.ov[1]
        else:
            half = self.ov_half.get(d.idx)
            if half is None or half[0] is not d.ov[0]:     # keep the source alive: no stale address reuse
                cols = np.arange(w) * W // w       # 0.3.80: any width, the whole track in it
                half = (d.ov[0], np.ascontiguousarray(d.ov[0][:, cols]),
                        np.ascontiguousarray(d.ov[1][:, cols]))
                self.ov_half[d.idx] = half
            img, dim = half[1], half[2]
        if CDRAW and self._c_overview(fr, d, y0, x0, w, img, dim):
            self.hot_marks(reg, d)
            return
        x = int(d.heard() / max(1, d.n) * w)
        x = min(max(x, 0), w)
        reg[:, :x] = dim[:, :x]
        reg[:, x:] = img[:, x:]
        if d.loop:
            a, b = int(d.loop[0] / d.n * w), int(d.loop[1] / d.n * w) + 1
            reg[:, a:b] = ((reg[:, a:b] + np.array(LOOP_COL, np.uint16) * 3) // 4).astype(np.uint8)
        cx = int(d.cue / d.n * w)
        if 0 <= cx < w:
            reg[0:3, cx] = CUE_LIGHT
        reg[:, min(w - 1, x)] = (255, 255, 255)
        self.hot_marks(reg, d)
        left = (d.n - d.heard()) / SR
        if d.playing and left < 30 and int(time.monotonic() * 3) % 2:
            reg[0, :] = (255, 40, 40)
            reg[h - 1, :] = (255, 40, 40)

    def bar_v(self, fr, x, y, w, h, frac, col, centre=False, outline=None):
        fr[y:y + h, x:x + w] = (34, 34, 46)
        if centre:
            mid = y + h // 2
            v = int(round((frac - 0.5) * h))
            if v > 0:
                fr[mid - v:mid, x:x + w] = col
            elif v < 0:
                fr[mid:mid - v, x:x + w] = col
            fr[mid, x:x + w] = (120, 120, 140)
        else:
            v = int(round(frac * h))
            if v > 0:
                fr[y + h - v:y + h, x:x + w] = col
        if outline:
            fr[y - 1, x - 1:x + w + 1] = outline
            fr[y + h, x - 1:x + w + 1] = outline
            fr[y - 1:y + h + 1, x - 1] = outline
            fr[y - 1:y + h + 1, x + w] = outline

    def meter_state(self):
        """the LED meters (decks A, B, master L, R) as (lit rows, peak rows), the peak dots moved on to now"""
        now = time.monotonic()
        dt, self.peak_t = min(0.2, now - self.peak_t), now
        out = []
        for di, d in enumerate(self.decks):
            lv = min(1.0, d.level)
            self.peaks[di] = max(lv, self.peaks[di] - 0.5 * dt)   # 0.3.38: falling peak dot
            out.append((int(round(lv * self.DMN)) * 3, int(round(self.peaks[di] * self.DMN)) * 3))
        for i, v in enumerate((MIX.mlevel_l, MIX.mlevel_r)):      # 0.3.77: the master meters
            v = max(0.0, min(1.0, v))
            self.mpeaks[i] = max(v, self.mpeaks[i] - 0.5 * dt)
            out.append((int(round(v * self.MMN)) * 3, int(round(self.mpeaks[i] * self.MMN)) * 3))
        return out

    def meter_rect(self, i):
        """(x0, y0, x1, y1) of LED meter i: decks A and B, then the master's left and right"""
        if i < 2:
            return self.MX[i], self.FY1 + 4 - 3 * self.DMN, self.MX[i] + 3, self.FY1 + 4
        x = self.MMX[i - 2]
        return x, self.MMY - 3 * self.MMN, x + 4, self.MMY

    def meter_draw(self, fr, i, n, pk):
        lit, dim = Skin.meter(self.DMN) if i < 2 else Skin.master_meter(self.MMN)
        x0, y0, x1, y1 = self.meter_rect(i)
        fr[y0:y1, x0:x1] = dim
        if n:
            fr[y1 - n:y1, x0:x1] = lit[y1 - y0 - n:]
        if pk >= 3:
            fr[y1 - pk:y1 - pk + 2, x0:x1] = lit[y1 - y0 - pk:y1 - y0 - pk + 2]

    def mixer(self, fr, meters=None):
        """DJM-style: HI / MID / LOW / filter knobs, channel faders, LED meters, crossfader"""
        if meters is None:
            meters = self.meter_state()
        for di, d in enumerate(self.decks):
            what, wi, _ = self.target(di)
            oc = DECK_COL[di]
            ac = self.active(di)                                    # 0.3.65: the tapped control is lit
            lw, li = (ac[1], ac[2]) if ac else (None, None)
            hot = tuple(min(255, int(v * 0.45 + 255 * 0.55)) for v in oc)
            kx = self.KX[di]
            q = int(round(MIX.deck_db[di] / GAIN_MAX * 20))
            on = lw == "gain"
            self.put_hi(fr, kx, self.GY, Skin.knob(max(-20, min(20, q)), GAIN_C, hot if on else RING_OFF, False, on))
            for row, band in enumerate((2, 1, 0)):                 # d.eq / d.kill: 0 low, 1 mid, 2 high
                q = int(round((d.eq[band] - 0.5) * 40))
                col = tuple(int(v) for v in (HIGH_C, MID_C, LOW_C)[row])
                on = lw == "eq" and li == band
                ring = hot if on else oc if what == "eq" and wi == band else RING_OFF
                y = self.KY[row]
                self.put_hi(fr, kx, y, Skin.knob(max(-20, min(20, q)), col, ring, bool(d.kill[band]), on))
            q = max(-20, min(20, int(round(d.filt * 20))))
            y = self.KY[3]
            on = lw == "filt"
            self.put_hi(fr, kx, y, Skin.knob(q, FILT_NEG if q < 0 else FILT_POS,
                                             hot if on else oc if what == "filt" else RING_OFF, False, on))
            c = self.FX[di]                                         # channel fader
            if what == "vol" or lw == "vol":
                vc = hot if lw == "vol" else oc
                fr[self.FY0 - 3:self.FY1 + 4, c - 9] = vc
                fr[self.FY0 - 3:self.FY1 + 4, c + 8] = vc
            fy = int(round(self.FY1 - min(1.0, max(0.0, d.vol)) * (self.FY1 - self.FY0)))
            if HIRES:                                               # 0.3.64: the cap at full res
                self.hisp.append((Skin.cap_rgba(13, 7), (c - 6, fy - 3)))
            else:
                fr[fy - 3:fy + 4, c - 6:c + 7] = Skin.cap(13, 7)
            self.meter_draw(fr, di, *meters[di])
        for i in (2, 3):
            self.meter_draw(fr, i, *meters[i])
        ac = self.active()                                          # 0.3.66: the master level knob
        on = bool(ac and ac[1] == "mvol")
        self.put_hi(fr, 144, self.MY, Skin.knob(int(round(MIX.mvol * 40 - 20)), MVOL_C,
                                                   MVOL_LIT if on else RING_OFF, False, on, uni=True))
        # crossfader
        y = self.XFY
        span = self.XF1 - self.XF0
        kx = self.XF0 + int(round(self.eng.xf * span))
        a = self.auto
        if a and a["b0"] is not None:
            x0 = self.XF0 + int(round(a["x0"] * span))
            lo, hi = sorted((x0, kx))
            fr[y:y + 2, lo:hi + 1] = CUE_COL                        # the part of the mix done
        on = not a or a["b0"] is not None or int(time.monotonic() * 4) % 2 == 0      # blinks while waiting for the bar
        tint = (CUE_COL if on else (110, 70, 30)) if a else None
        if HIRES:
            self.hisp.append((Skin.cap_rgba(7, 10, tint), (kx - 3, y - 5)))
        else:
            fr[y - 5:y + 5, kx - 3:kx + 4] = Skin.cap(7, 10, tint)

    def button(self, dr, x, y, w, h, label, on, col, f=F9B):
        if on:
            dr.rectangle((x, y, x + w - 1, y + h - 1), fill=col)
            tc = (10, 10, 10)
        else:
            dr.rectangle((x, y, x + w - 1, y + h - 1), outline=tuple(int(c * 0.55) for c in col), fill=(30, 30, 40))
            tc = tuple(int(c * 0.8) for c in col)
        tw = dr.textlength(label, font=f)
        dr.text((x + (w - tw) / 2, y + (h - 10) / 2), label, font=f, fill=tc)

    def discs(self, fr, d):
        """the CDJ's CUE and PLAY buttons (numpy patches, before the text pass)"""
        x0 = self.DX[d.idx]
        cue, play = self.disc_state(d)
        self.put_hi(fr, x0 + 29, self.PY + 46, Skin.disc("cue", cue, 24))    # 0.3.47: 24 px beside the jog
        self.put_hi(fr, x0 + 3, self.PY + 46, Skin.disc("play", play, 24))    # 0.3.77: PLAY on the left
        # 0.3.75: the SYNC key above them (pbutton's look, as pixels so the dirty-rect path gets it too)
        # 0.8.0: the key is as wide as its label, centred where the text is
        lab, on, col = self.sync_state(d)
        kw = max(20, int(round(F8B.getlength(lab))) + 8)
        kx = x0 + 28 - kw // 2
        k = fr[self.PY + 35:self.PY + 44, kx:kx + kw]
        if on:                                      # 0.8.19: pbutton's lit window, as pixels
            body, rim, _, _ = lit_window(col)
            sh, hi = LIT_LIP
            k[:] = body
            k[1, 1:-1] = k[-2, 1:-1] = rim
            k[1:-1, 1] = k[1:-1, -2] = rim
            k[0, :] = k[:, 0] = sh
            k[-1, 1:] = k[1:, -1] = hi
        else:
            k[:] = [int(c * 0.5) for c in col] if CYBER else (12, 12, 14)
            k[1:-1, 1:-1] = (12, 10, 24) if CYBER else (40, 40, 46)
            if not CYBER:
                k[1, 1:-1] = (62, 62, 70)
        self.jog(fr, d, x0 + 55, self.PY + 22)

    def disc_state(self, d):
        """(CUE lit, PLAY lit)"""
        blink = int(time.monotonic() * 2.5) % 2 == 0
        paused_off_cue = d.loaded and not d.playing and abs(d.pos - d.cue) > 256
        cue = d.loaded and ((not d.playing and not paused_off_cue) or d.preview or (paused_off_cue and blink))
        play = d.playing or (d.loaded and not d.playing and blink)
        return bool(cue), bool(play)

    def jog_state(self, d):
        """what the jog wheel shows: (step, ring levels, ring colours, cue angle, loop label)"""
        pa = ((d.heard() / SR * 200.0 if d.loaded else 0.0) + self.jog_a[d.idx]) % 360.0
        st = int(pa / (360.0 / Skin.JOG_N)) % Skin.JOG_N
        b = d.beat(d.heard()) if d.loaded else -1.0
        cur = math.floor(b) % 4 if d.loaded else -1
        fl = 0.45 + 0.55 * (1 - (b - math.floor(b))) ** 2 if d.playing else 1.0
        base = 0.42 if d.loaded else 0.12
        lv = np.full(4, base, np.float32)
        col = np.tile(np.array(DECK_COL[d.idx], np.float32), (4, 1))
        if cur >= 0:
            lv[cur] = max(base + 0.2, fl)
            if cur == 0:
                col[0] = (255, 60, 60)
        ca = (pa + (d.cue - d.heard()) / SR * 200.0) % 360.0 if d.loaded else 0.0
        lb = d.loop_beats
        lt = ""                                       # 0.8.2: the hub shows only the headphone cue
        return st, lv, col, ca, lt

    jst = [None, None]        # 0.3.75: _low_key's jog state, for the jog() call that follows it

    def _jog_quick(self, d):
        """0.3.75: jog_state() without numpy: (step, 4 ring levels as bytes, (colours, bytes), cue angle, label)"""
        loaded = d.loaded
        pa = ((d.heard() / SR * 200.0 if loaded else 0.0) + self.jog_a[d.idx]) % 360.0
        st = int(pa / (360.0 / Skin.JOG_N)) % Skin.JOG_N
        b = d.beat(d.heard()) if loaded else -1.0
        cur = math.floor(b) % 4 if loaded else -1
        base = 0.42 if loaded else 0.12
        lv = [base, base, base, base]
        if cur >= 0:
            lv[cur] = max(base + 0.2, 0.45 + 0.55 * (1 - (b - math.floor(b))) ** 2 if d.playing else 1.0)
        ca = (pa + (d.cue - d.heard()) / SR * 200.0) % 360.0 if loaded else 0.0
        lb = d.loop_beats
        lt = ""                                       # 0.8.2: the hub shows only the headphone cue
        return st, _F4.pack(*lv), _jog_col(DECK_COL[d.idx], cur == 0), ca, lt

    jog_c, jparm = False, (None, None)       # 0.3.108: this frame's jogs are the C thread's / their places
    jog_p = False                            # 0.3.110: the same for the built-in panel
    pj_st, pj_bg = None, None
    jog_v = (0.0, 0.0)                       # the nudge keys' spin, degrees a second

    def jog_covered(self):
        """something can lie over the jogs or the titles"""
        return bool(self.popup is not None or self.quit_ask is not None or self.fxpick is not None or self.rec_arm is not None or
                    self.vid.saving or (self.edit is not None and self.edit[0] == "MixName"))

    def jog_free(self):
        """0.3.108: the C thread may draw the HDMI jogs: a mix screen with nothing that can cover them
        (0.3.110: Classic too)"""
        sc = getattr(self.screen, "scroll", None)
        return bool(HIRES and CDRAW and sc is not None and sc.jogs and JogHi.lib() and JogHi.fast and
                    Skin.JOG * SCALE <= 384 and self.mode == "mix" and not self.jog_covered())

    def clock_free(self):
        """0.8.3: the clock lane may own the HDMI LCD boxes: a mix screen with nothing that can cover
        them, the dot-matrix numbers the tiles are packed from, and a version 12 libczhdmi lane"""
        sc = getattr(self.screen, "scroll", None)
        return bool(HIRES and CDRAW and sc is not None and sc.clocks and SEG_DM and
                    self.mode == "mix" and not self.jog_covered())

    def panel_motion(self):
        """0.3.110: (the Scroller that can write the built-in panel or None, the panel is still its own)"""
        sc = getattr(self.screen, "scroll", None)
        if sc is not None:
            return sc, sc.panel is not None and sc.panel is getattr(self.screen, "panel", None)
        pm = getattr(self.screen, "motion", None)
        return pm, pm is not None

    def pjog_free(self):
        pm, ok = self.panel_motion()
        return bool(ok and pm.pjogs and CDRAW and Skin.JOG <= 96 and self.mode == "mix" and
                    not self.jog_covered())

    def jog_place(self, d, jx, jy):
        """a Classic jog the dirty-box path did not redraw: the thread still needs this frame's figures"""
        lt, loop, pfl = self._jog_quick(d)[4], d.loop is not None, self.hp_lit(d)
        self.jparm[d.idx] = (jx, jy, Skin.jog_hub(lt, loop, pfl) if HIRES else None, None, (lt, loop, pfl))

    def pjog_args(self, d, jx, jy, hub, bg, hubk):
        """0.3.110: Scroller.pjog()'s arguments: cmix_jog's inputs and the clock"""
        n = Skin.JOG
        lit0 = Skin.jog_lit(0)
        st = self.pj_st
        if st is None or st[0] is not lit0:
            lit = [np.ascontiguousarray(Skin.jog_lit(i)) for i in range(Skin.JOG_N)]
            idle = [np.ascontiguousarray(Skin.jog(i)) for i in range(Skin.JOG_N)]
            sp = Skin.jog_sparse_c()
            st = self.pj_st = (lit0, [_ptr(a) for a in lit], [_ptr(a) for a in idle], sp, (lit, idle, sp))
            self.pj_bg = {}
        base = self.bg if bg is None else bg
        c = self.pj_bg.get(d.idx)
        if c is None or c[0] is not base or c[1] != (jx, jy):
            crop = np.array(base[jy:jy + n, jx:jx + n], np.uint8, order="C")
            c = self.pj_bg[d.idx] = (base, (jx, jy), crop)
        hi, hv = Skin.jog_hub_px(*hubk)
        hic = Skin.jog_hub_px_c(*hubk)
        c0, c1 = _jog_col(DECK_COL[d.idx], False)[0], _jog_col(DECK_COL[d.idx], True)[0]
        g32, ga32, a32, c32, r32, t32 = st[3]
        loaded, run, lp = bool(d.loaded), d.playing or d.preview, d.loop
        t0 = d.vis_t if d.vis is not None else time.monotonic()
        k = d.idx
        ints = (jx, jy, n, int(loaded), int(bool(d.playing)), len(g32), len(c32), len(hi))
        dbl = (d.heard() / SR if loaded else 0.0, d.rate_now if loaded and run else 0.0, t0,
               lp[0] / SR if lp else 0.0, lp[1] / SR if lp else 0.0, d.grid0, d.bpm / 60.0,
               d.cue / SR if loaded else 0.0, self.jog_a[k], self.jog_v[k], self.jog_t)
        ptrs = [C.cast(CMIX.cmix_jog, C.c_void_p).value, _ptr(c[2])] + st[1] + st[2] + \
               [_ptr(a) for a in (g32, ga32, a32, c32, r32, t32, hic, hv, c0, c1)]
        return ints, dbl, ptrs, (jx, jy, jx + n, jy + n), (st[4], c[2], hic, hv, c0, c1)

    def scroll_jogs(self):
        """0.3.108: after a frame is drawn: give the jog thread the jogs it left out, or take them back"""
        parm, self.jparm = self.jparm, (None, None)
        sc = getattr(self.screen, "scroll", None)
        pm, ok = self.panel_motion()
        for d in self.decks:
            p = parm[d.idx]
            if sc is not None and sc.jogs:
                if p is None or not self.jog_c:
                    sc.jog(d.idx)
                else:
                    sc.jog(d.idx, *JogHi.cargs(self, d, *p[:4]))
            if pm is not None and pm.pjogs:
                if p is None or not self.jog_p or not ok:
                    pm.pjog(d.idx)
                else:
                    pm.pjog(d.idx, *self.pjog_args(d, *p))

    def panel_titles(self):
        """0.3.110: the long Twin CDJ title / artist lines on the panel, scrolled by single pixels"""
        pm, ok = self.panel_motion()
        if pm is None or not pm.ptitles:
            return
        show = False                                    # 0.8.2: Wide has no scroll strips
        marq = getattr(self, "marq", None)
        for d in self.decks:
            names, t0 = marq[d.idx] if marq else (None, 0.0)
            use = show and names and d.loaded and not d.status and \
                names == (d.title.upper(), (d.artist or "").upper())
            for j in range(2):
                k = d.idx * 2 + j
                if not use or len(names[j]) <= 23:
                    pm.ptext(k)
                    continue
                key = ("lo", names[j], ARTIST_C if j else HDR_C)
                strip = self.scroll_names.get(key)
                if strip is None:
                    if len(self.scroll_names) >= 16:
                        self.scroll_names = {}
                    strip = self.scroll_names[key] = title_strip_lo(*key[1:])
                pm.ptext(k, strip, d.idx * self.TH + 17, j * 9, 23 * 6 - 1, t0)

    def _c_jog(self, fr, d, jx, jy, bg):
        """0.3.75: jog() with CDRAW: the same two C calls, without the numpy around them"""
        n, i = Skin.JOG, d.idx
        s = self.jst[i] or self._jog_quick(d)
        self.jst[i] = None
        st, lv, (col, cf), ca, lt = s
        loaded, loop, pfl = d.loaded, d.loop is not None, self.hp_lit(d)
        hi, hv = Skin.jog_hub_px(lt, loop, pfl)
        g32, ga32, a32, c32, r32, t32 = Skin.jog_sparse_c()
        CMIX.cmix_jog(_ptr(fr), _ptr(self.bg if bg is None else bg), W, H, jx, jy, n,
                      _ptr(Skin.jog_lit(st)) if loaded else None,
                      None if loaded else _ptr(Skin.jog(st)),
                      len(g32), _ptr(g32), _ptr(ga32), _ptr(a32), _ptr(col), lv,
                      len(c32), _ptr(c32), _ptr(r32), _ptr(t32), ca, 1 if loaded else 0,
                      len(hi), _ptr(Skin.jog_hub_px_c(lt, loop, pfl)), _ptr(hv))
        if self.jog_p and not HIRES:                 # 0.3.110: scroll_jogs() hands it over
            self.jparm[i] = (jx, jy, None, bg, (lt, loop, pfl))
        if HIRES:
            hub = Skin.jog_hub(lt, loop, pfl)
            if self.jog_c or self.jog_p:
                self.jparm[i] = (jx, jy, hub, bg, (lt, loop, pfl))
            if self.jog_c:                           # 0.3.108: no overlay: scroll_jogs() hands it over
                pass
            elif JogHi.lib():
                if not JogHi.fast:
                    lv, cf = np.frombuffer(lv, np.float32), col
                self.hisp.append((JogHi.frame(self, d, jx, jy, st, lv, cf, ca if loaded else None, hub, bg),
                                  (jx, jy)))
            else:
                self.hisp.append((hub, (jx + n // 2 - Skin.hub_w() // 2, jy + n // 2 - Skin.hub_w() // 2)))

    def jog_spin(self):
        """0.3.47: the jog turns while a nudge key is held: slowly for a bend, fast for a search"""
        now = time.monotonic()
        dt = min(0.1, now - self.jog_t)
        self.jog_t = now
        v = [0.0, 0.0]
        for di, km in enumerate(DECK_KEYS):
            for k, s in ((km["nback"], -1), (km["nfwd"], 1)):
                t0 = self.down.get(k)
                if t0 is not None:
                    fast = k in self.used or (now - t0 >= HOLD and not self.decks[di].playing)
                    self.jog_a[di] = (self.jog_a[di] + s * (720.0 if fast else 240.0) * dt) % 360.0
                    v[di] += s * (720.0 if fast else 240.0)
            if (self.jog_c or self.jog_p) and not v[di] and self.jog_v[di]:   # 0.3.108: let go: keep what the thread showed
                self.jog_a[di] = (self.jog_a[di] + self.jog_v[di] * dt) % 360.0
        self.jog_v = v

    def jog(self, fr, d, jx, jy, bg=None):
        """0.3.47 jog wheel: the platter at its angle, the LED ring glowing in the deck colour (the beat
        of the bar lit and flashing on the beat, the downbeat red; it replaces the beat lights), the hub.
        0.3.50: the platter + playhead come baked per step and the glow / cue dot touch only their pixels"""
        if CDRAW:
            return self._c_jog(fr, d, jx, jy, bg)
        n = Skin.JOG
        st, lv, col, ca, lt = self.jog_state(d)
        gi, ga, arc, ci, cr, cth = Skin.jog_sparse()
        hx, hy = jx + n // 2 - Skin.hub_w() // 2, jy + n // 2 - Skin.hub_w() // 2
        hi, hv = Skin.jog_hub_px(lt, d.loop is not None, self.hp_lit(d))
        if CMIX is not None:
            lit = Skin.jog_lit(st) if d.loaded else None
            jogp = None if d.loaded else Skin.jog(st)
            g32, ga32, a32, c32, r32, t32 = Skin.jog_sparse_c()
            CMIX.cmix_jog(fr.ctypes.data, (self.bg if bg is None else bg).ctypes.data, W, H, jx, jy, n,
                          lit.ctypes.data if lit is not None else None,
                          jogp.ctypes.data if jogp is not None else None,
                          len(g32), g32.ctypes.data, ga32.ctypes.data, a32.ctypes.data,
                          col.ctypes.data, lv.ctypes.data,
                          len(c32), c32.ctypes.data, r32.ctypes.data, t32.ctypes.data,
                          ca, 1 if d.loaded else 0,
                          len(hi), Skin.jog_hub_px_c(lt, d.loop is not None, self.hp_lit(d)).ctypes.data,
                          hv.ctypes.data)
        else:
            if d.loaded:
                fr[jy:jy + n, jx:jx + n] = Skin.jog_lit(st)
            else:
                self.put(fr, jx, jy, Skin.jog(st), bg)
            reg = fr[jy:jy + n, jx:jx + n].reshape(-1, 3)
            px = reg[gi].astype(np.float32)
            a = ga * lv[arc][:, None]
            reg[gi] = (px * (1 - a) + col[arc] * a + 0.5).astype(np.uint8)
            if d.loaded:                            # the cue dot, on the band pixels only
                dd = np.abs((cth - ca + 180) % 360 - 180) * cr * (math.pi / 180)
                ac = np.clip(1.6 - np.hypot(dd, cr - 13.7), 0, 1)
                k = ac > 0
                if k.any():
                    ii, ak = ci[k], ac[k][:, None]
                    reg[ii] = (reg[ii] * (1 - ak) + np.array(CUE_LIGHT, np.float32) * ak + 0.5).astype(np.uint8)
            fr[jy:jy + n, jx:jx + n] = reg.reshape(n, n, 3)
        if HIRES:
            hub = Skin.jog_hub(lt, d.loop is not None, self.hp_lit(d))
            if JogHi.lib():                         # 0.3.64: the whole wheel composed at full res (czhdmi)
                self.hisp.append((JogHi.frame(self, d, jx, jy, st, lv, col, ca if d.loaded else None, hub, bg),
                                  (jx, jy)))
            else:                                   # 0.3.61: the hub's text at full resolution
                self.hisp.append((hub, (hx, hy)))
                return
        w = Skin.hub_w()
        r = fr[hy:hy + w, hx:hx + w].reshape(-1, 3)
        r[hi] = hv
        fr[hy:hy + w, hx:hx + w] = r.reshape(w, w, 3)

    def pbutton(self, dr, x, y, w, h, label, on, col, f=F8B):
        """a DJM rubber button: lit = pressed in with a glowing label (0.8.19 "lit window"), off = dark with a
        dim label"""
        if dr._np is not None and h >= 12:           # 0.8.19: panel canvas: blit a cached sprite of the button
            px, py = x & 1, y & 1                          # text rounds half to even: keep x / y's parity
            key = (label, on, col, w, h, id(f), CYBER, LIGHT, px, py)
            sp = PBTN_CACHE.get(key)
            if sp is None:
                tw = dr.textlength(label, font=f)
                if tw + 4 > w:
                    sp = False                       # a label that overhangs its box: always drawn in place
                else:
                    cv = np.zeros((H, W, 3), np.uint8)       # the C helpers assume a W x H canvas
                    sd = FastDraw(cv)
                    self.pbutton_draw(sd, px, py, w, h, label, on, col, f)
                    sp = np.array(sd._np if sd._np is not None else np.asarray(sd.img))[py:py + h, px:px + w].copy()
                    # 0.8.31: .copy(): a slice kept the whole 163 KB canvas alive per cached button
                if len(PBTN_CACHE) > 256:
                    PBTN_CACHE.clear()
                PBTN_CACHE[key] = sp
            if sp is not False:
                dr._np[y:y + h, x:x + w] = sp
                return
        self.pbutton_draw(dr, x, y, w, h, label, on, col, f)

    def pbutton_draw(self, dr, x, y, w, h, label, on, col, f=F8B):
        if on:
            body, rim, tc, halo = lit_window(col)
            sh, hi = LIT_LIP
            dr.rectangle((x, y, x + w - 1, y + h - 1), fill=body)
            dr.rectangle((x + 1, y + 1, x + w - 2, y + h - 2), outline=rim)
            dr.line((x, y, x + w - 1, y), fill=sh)
            dr.line((x, y, x, y + h - 1), fill=sh)
            dr.line((x, y + h - 1, x + w - 1, y + h - 1), fill=hi)
            dr.line((x + w - 1, y + 1, x + w - 1, y + h - 1), fill=hi)
            if h >= 12:
                dr.line((x + 2, y + 2, x + w - 3, y + 2), fill=sh)
            tw = dr.textlength(label, font=f)
            lit_text(dr, (x + (w - tw) / 2, y + (h - 9) / 2), label, f, tc, halo)
            return
        elif CYBER:
            dr.rectangle((x, y, x + w - 1, y + h - 1), fill=(12, 10, 24), outline=tuple(int(c * 0.5) for c in col))
            tc = tuple(int(c * 0.8) for c in col)
        else:
            dr.rectangle((x, y, x + w - 1, y + h - 1), fill=(40, 40, 46), outline=(12, 12, 14))
            dr.line((x + 1, y + 1, x + w - 2, y + 1), fill=(62, 62, 70))
            tc = tuple(min(255, int(c * 0.8 + 45)) for c in col) if LIGHT else tuple(int(c * 0.75) for c in col)
        tw = dr.textlength(label, font=f)
        dr.text((x + (w - tw) / 2, y + (h - 9) / 2), label, font=f, fill=tc)

    def loop_trace(self, dr, x, y, w, h, frac, col):
        """0.8.21: a lit LOOP button's frame (its inner rim) drawn in full colour, clockwise from the top left,
        frac of the way round: one trip round is one pass of the loop"""
        x0, y0, x1, y1 = x + 1, y + 1, x + w - 2, y + h - 2
        rw, rh = x1 - x0, y1 - y0
        left = frac * 2 * (rw + rh)
        for (ax, ay, dx, dy, n) in ((x0, y0, 1, 0, rw), (x1, y0, 0, 1, rh), (x1, y1, -1, 0, rw), (x0, y1, 0, -1, rh)):
            if left <= 0:
                break
            k = min(n, left)
            dr.line((ax, ay, round(ax + dx * k), round(ay + dy * k)), fill=col)
            left -= n

    def sync_state(self, d):
        """(label, lit, colour) of a deck's SYNC button: gold MASTER on the deck being followed"""
        if d.loaded and self.eng.master == d.idx and self.other(d).sync:
            return "MSTR", True, (255, 200, 60)
        return "SYNC", bool(d.sync), SYNC_COL

    def sync_button(self, dr, d, x, y, w, h, f=F8B):
        lab, on, col = self.sync_state(d)
        self.pbutton(dr, x, y, w, h, lab, on, col, f)

    def pad(self, dr, d, x0):
        """CDJ panel text: tempo LCD, -/+ target, SYNC, LOOP, PFL"""
        self.pad_top(dr, d, x0)
        self.pad_lab(dr, d, x0)

    def pad_top(self, dr, d, x0):
        y = self.PY + 4
        if d.loaded:                                # 0.3.36: pitch, then the BPM it gives, on the tempo LCD
            t = d.tempo
            pt = f"{t:+.2f}%" if abs(t) > 0.005 else " 0.00%"      # 0.3.43: CDJ-100 style 7-segment numbers
            xe = seg_text(dr, x0 + 4, y + 1, pt, 11)
            bs = f"{d.eff_bpm():6.2f}"
            seg_text(dr, max(xe + 3, x0 + 97 - seg_width(bs, 11)), y + 1, bs, 11)   # 0.3.44: same size as the pitch

    def pad_target(self, di):
        what, wi, _ = self.target(di)
        keys = "\u2212/+" if what == "tempo" else "Del/0"   # 0.3.125: held keys use Del / 0
        ac = self.active(di)
        if what == "tempo" and ac:                  # 0.3.62: a tapped control is on Del / 0
            what, wi, keys = ac[1], ac[2], "Del/0"
        return what, wi, keys

    def pad_lab(self, dr, d, x0):
        di = d.idx
        y = self.PY + 24
        what, wi, keys = self.pad_target(di)
        lab = {"tempo": "TEMPO", "eq": "EQ " + ("LOW", "MID", "HI")[wi or 0], "filt": "FILTER", "vol": "VOLUME",
               "loop": "LOOP SIZE", "gain": f"G {MIX.deck_db[di]:+g}"}[what]
        col = DECK_COL[di] if what != "tempo" else LAB_C
        if what == "tempo":                 # 0.3.115: eight letters fit beside the jog
            r = f"\u00b1{RANGES[self.range_i]}"
            lab = f"TEMPO {r}" if len(r) < 3 else f"TMP {r}"
        elif what == "gain":
            lab = f"GAIN{MIX.deck_db[di]:+g}"[:8]
        elif what == "loop":
            lab = "LOOP"
        if d.nudge:
            lab, col = "BEND " + ("\u25c0" if d.nudge < 0 else "\u25b6"), CUE_COL
        dr.text((x0 + 3, y), lab, font=F8, fill=col)
        lab, on, col = self.sync_state(d)                      # 0.3.75: SYNC's label; discs() draws its key
        tc = tuple(min(255, int(c * 0.85 + 45)) for c in col) if LIGHT else \
            tuple(int(c * (0.8 if CYBER else 0.75)) for c in col)
        kw = max(20, int(round(F8B.getlength(lab))) + 8)       # 0.8.0: same box width as discs()
        xy = (x0 + 28 - dr.textlength(lab, font=F8B) / 2, self.PY + 34)
        if on:                                                  # 0.8.19: lit window: the label glows
            _, _, fg, halo = lit_window(col)
            lit_text(dr, xy, lab, F8B, fg, halo)
        else:
            dr.text(xy, lab, font=F8B, fill=tc)

    def draw_indicators_classic(self, dr, y, right):
        tag = self.ind_tag
        col = BT_C if tag == "BT" else IND_C
        tw = dr.textlength(tag, font=F8B)
        tx = right - tw - 10
        dr.text((tx, y - 1), tag, font=F8B, fill=col)
        x = tx
        label, on = self.ind_net()
        x = int(x - dr.textlength(label, font=F8B) - 5)
        self.draw_ind_net(dr, x, y - 1, label, on, F8B)
        return x - 4

    def fx_badge(self, dr, di, x, y):
        name = FX_NAMES[self.decks[di].c.fx]
        dr.rectangle((x, y, x + 22, y + 8), fill=FX_COL)
        dr.text((x + 12 - dr.textlength(name, font=F8B) / 2, y - 1), name, font=F8B, fill=(10, 10, 12))

    def info(self, dr, d, y, clock=True):
        di = d.idx
        dr.rounded_rectangle((0, y, 10, y + 8), 2, fill=DECK_COL[di])
        dr.text((3, y - 2), d.name, font=F10B, fill=ACC_TXT)
        ind_r = W - 2
        if di == 1:
            rt_w = seg_width("-00:00:00", 9)
            ind_r = self.draw_indicators_classic(dr, y, W - 2 - rt_w - 2)
        if d.status:
            pg = d.progress if d.status == "COPYING" else \
                self.jobs.prog if self.jobs.cur and self.jobs.cur[0] == getattr(d, "pending", None) else 0.0
            dr.text((14, y - 1), f"{d.status} {int(pg * 100)}%", font=F9B, fill=CUE_COL)
            bar_r = min(110 + int(pg * 120), ind_r - 2) if di == 1 else 110 + int(pg * 120)
            dr.rectangle((110, y + 2, max(110, bar_r), y + 6), fill=CUE_COL)
            return
        if not d.loaded:
            dr.text((14, y - 1), "empty  \u2013  tab: library", font=F9, fill=DIM)
            return
        left = (d.n - d.heard()) / SR               # 0.3.36: the BPM moved to the tempo LCD, next to the pitch
        rt = f"-{mmssf(left)}"
        x2 = W - 2 - seg_width(rt, 9)
        if clock:                              # 0.8.7: the time left is CDJ display, not the track name
            clock_text(dr, x2, y, rt, SEG_RED if left < 30 else SEG_ON)
        # 0.3.62: the title on a 5x7 dot-matrix LCD strip, "TITLE / ARTIST"
        title = (d.title + (f" / {d.artist}" if d.artist else "")).upper()
        right = ind_r if di == 1 else x2
        if d.c.fx:                                   # 0.3.135: the effect's name
            right -= 25
            self.fx_badge(dr, di, right + 1, y)
        cols = max(1, (right - 18) // 6)
        if len(title) > cols:
            title = title[:cols - 1].rstrip() + "\u2026"
        dm_text(dr, 14, y, title, cols, HDR_C, clear=True)

    def _cmix_overview(self, cmix, fr, d, y0):
        if CDRAW:
            return self.overview(fr, d, y0)
        if not d.loaded:
            fr[y0:y0 + 8] = WAVE_BG
            return
        img, dim = d.ov[0], d.ov[1]
        x = int(d.heard() / max(1, d.n) * W)
        la = lb = 0
        if d.loop:
            la, lb = int(d.loop[0] / d.n * W), int(d.loop[1] / d.n * W) + 1
        cx = int(d.cue / d.n * W)
        left = (d.n - d.heard()) / SR
        flash = 1 if (d.playing and left < 30 and int(time.monotonic() * 3) % 2) else 0
        cmix.cmix_overview(fr.ctypes.data, W, H, y0, 8, img.ctypes.data, dim.ctypes.data,
                           x, la, lb, cx, flash)
        self.hot_marks(fr[y0:y0 + 8], d)

    def _cmix_wave(self, cmix, fr, d, y0):
        if CDRAW:
            return self.wave(fr, d, y0)
        h = self.WH
        if not d.loaded:
            cmix.cmix_copy_rows(fr.ctypes.data, self.wave_bgs[d.idx].ctypes.data, W, y0, h)
            return
        pps = ZOOMS[self.zoom]
        arr = d.zw[self.zoom]
        t = d.heard() / SR
        c0 = int(round(t * pps)) - W // 2
        seg = np.zeros((W, 4), np.uint8)
        a, b = max(0, c0), min(len(arr), c0 + W)
        if b > a:
            seg[a - c0:b - c0] = arr[a:b]
        la = lb = 0
        if d.loop:
            x1 = int(d.loop[0] / SR * pps) - c0
            x2 = int(d.loop[1] / SR * pps) - c0
            la, lb = max(0, x1), min(W, x2)
        spb = 60.0 / d.bpm
        tl, tr = c0 / pps, (c0 + W) / pps
        k0 = math.ceil((tl - d.grid0) / spb)
        k1 = math.floor((tr - d.grid0) / spb)
        cue_x = int(d.cue / SR * pps) - c0
        bph = d.beat(d.heard())
        cmix.cmix_wave(fr.ctypes.data, W, H, y0, h, self.wave_bgs[d.idx].ctypes.data, seg.ctypes.data,
                       self.wcol[0][:, 0, :].ctypes.data, self.wcol[1][:, 0, :].ctypes.data,
                       self.wcol[2][:, 0, :].ctypes.data,
                       la, lb, k0, k1, spb, d.grid0, c0, pps, cue_x, W // 2, float(bph), 1 if d.playing else 0)

    cover_last = None

    def draw_cover(self):
        """0.3.75: the menu and the help pages cover the whole screen: only they are drawn, over nothing. The
        jogs' spin and the meters' falling peaks go on as if the mix were drawn; an unchanged page is kept."""
        self.dz = None
        self.hisp = []
        self.jog_spin()
        now = time.monotonic()
        dt, self.peak_t = min(0.2, now - self.peak_t), now
        for di, d in enumerate(self.decks):                # as twin_controls
            self.peaks[di] = max(min(1.0, d.level), self.peaks[di] - 0.5 * dt)
        for i, v in enumerate((MIX.mlevel_l, MIX.mlevel_r)):
            self.mpeaks[i] = max(0.0, min(1.0, v), self.mpeaks[i] - 0.5 * dt)
        img = Image.new("RGB", (W, H))
        dr = FastDraw(img)
        self.cover_last = None
        if DIRTY and HIRES and hd_lib() is not None and self.mode != "synth":
            dr.log = []
        if self.mode == "synth":
            self.draw_synth(dr)
        elif self.mode == "menu":
            self.draw_menu(dr)
        else:
            self.draw_help(dr)
        self.draw_toast(dr)
        if dr.log is None:
            return dr.frame()
        sig, last = (self.look, self.mode, dr.log), self.cover_last
        if last is not None and last[0] == sig:
            FastDraw.cur = None
            FastDraw.dirty = DirtyFrame(last[1], last[2], last[3], [])
            return last[1]
        fr = dr.frame()
        self.cover_last = (sig, fr, dr.basearr, dr.ov)
        return fr

    def draw_mix(self):
        self.mq_begin()
        self.jog_c, self.jog_p, self.jparm = self.jog_free(), self.pjog_free(), [None, None]
        self.lib_last = None
        if CDRAW and (self.mode in ("help", "synth") or (self.mode == "menu" and not self.bt["ui"] and self.scan is None)):
            return self.draw_cover()
        self.cover_last = None
        # 0.8.2: the only mix screen is Twin CDJ Wide (full-width waveforms)
        self.dz = None
        return self.draw_twin(True)

    def rec_label(self):
        _, elapsed, _, _ = self.rec.status()
        return f"\u25cf REC {int(elapsed) // 60:02d}:{int(elapsed) % 60:02d}"

    def rec_clock(self):
        """0.8.21: "mm:ss" while a mix or a video records, else None; deck A's title row ends with it"""
        if not (self.rec.active or self.vid.active):
            return None
        e = int(self.rec.status()[1])
        return f"{e // 60:02d}:{e % 60:02d}"

    def title_cells(self, di):
        """0.8.21: the Wide title line's cells: deck A gives the last 8 to the REC clock while recording"""
        return 42 if di == 0 and self.rec_clock() is not None else 50

    def draw_rec(self, dr, lab):
        bx = W - 4 - dr.textlength(lab, font=F8B)
        dr.rectangle((bx - 3, 12, W - 3, 23), fill=(150, 20, 20))
        dr.text((bx, 13), lab, font=F8B, fill=(255, 255, 255))

    def mst_button(self, dr):
        self.pbutton(dr, 158, self.MY + 1, 18, 12, "MST", MIX.cue_mst, (255, 215, 50))   # master to the phones

    # -- 0.3.71 dirty boxes: the Classic mix screen as boxes that do not share pixels. Each has a key made of
    #    everything its pixels depend on; it is redrawn (as draw_mix draws it) only when the key changes.
    def _ov_key(self, d):
        if not d.loaded:
            return None, ()
        h = d.heard()
        la = lb = 0
        if d.loop:
            la, lb = int(d.loop[0] / d.n * W), int(d.loop[1] / d.n * W) + 1
        flash = bool(d.playing and (d.n - h) / SR < 30 and int(time.monotonic() * 3) % 2)
        return (id(d.ov[0]), id(d.ov[1]), int(h / max(1, d.n) * W), la, lb, int(d.cue / d.n * W),
                bool(d.loop), flash, tuple(d.hot)), (d.ov[0], d.ov[1])

    def _info_key(self, d):
        if d.status:
            pg = d.progress if d.status == "COPYING" else \
                self.jobs.prog if self.jobs.cur and self.jobs.cur[0] == getattr(d, "pending", None) else 0.0
            return d.status, int(pg * 100), int(pg * 120)
        if not d.loaded:
            return None
        left = (d.n - d.heard()) / SR
        return len(mmssf(left)), d.title, d.artist, d.c.fx     # 0.3.146: the digits are _clock_key's

    def _clock_key(self, d):
        if d.status or not d.loaded:
            return None
        left = (d.n - d.heard()) / SR
        return f"-{mmssf(left)}", left < 30

    def _wave_key(self, d):
        if not d.loaded:
            return None, ()
        pps = ZOOMS[self.zoom]
        arr = d.zw[self.zoom]
        h = d.heard()
        return (id(arr), len(arr), self.zoom, int(round(h / SR * pps)) - W // 2,
                tuple(d.loop) if d.loop else None, d.cue, d.bpm, d.grid0, bool(d.playing),
                float(d.beat(h)) if d.playing else None), (arr,)

    def _pad_key(self, d):
        a = None
        if d.loaded:
            t = d.tempo
            a = f"{t:+.2f}%" if abs(t) > 0.005 else "0", f"{d.eff_bpm():6.2f}"
        return a, (d.nudge < 0) if d.nudge else None, self.range_i

    def _low_key(self, d):
        if CDRAW:
            s = self.jst[d.idx] = self._jog_quick(d)
            st, lv, (_, col), ca, lt = s
        else:
            st, lv, col, ca, lt = self.jog_state(d)
            lv, col = lv.tobytes(), col.tobytes()
        return (self.jog_c, self.range_i, d.nudge, MIX.deck_db[d.idx], self.pad_target(d.idx), self.disc_state(d), bool(d.loaded), st, lv, col,
                ca, lt, d.loop is not None, self.hp_lit(d), self.sync_state(d))

    def _mix_key(self):
        k = []
        for di, d in enumerate(self.decks):
            what, wi, _ = self.target(di)
            ac = self.active(di)
            k.append((tuple(int(round((v - 0.5) * 40)) for v in d.eq), tuple(bool(v) for v in d.kill),
                      int(round(d.filt * 20)), what, wi, (ac[1], ac[2]) if ac else None, MIX.deck_db[di],
                      int(round(self.FY1 - min(1.0, max(0.0, d.vol)) * (self.FY1 - self.FY0)))))
        ac = self.active()
        span = self.XF1 - self.XF0
        a = self.auto
        x = None
        if a:
            on = a["b0"] is not None or int(time.monotonic() * 4) % 2 == 0
            x = on, int(round(a["x0"] * span)) if a["b0"] is not None else None
        k.append((int(round(MIX.mvol * 40 - 20)), bool(ac and ac[1] == "mvol"),
                  int(round(self.eng.xf * span)), x, bool(MIX.cue_mst)))
        return tuple(k)

    def draw_mix_dirty(self):
        if self.dz is None:                              # first frame, new look / palette, after another screen
            self.dz = {}
            self.dz_cv = self.bg.copy()                  # the frame without overlays
            self.dz_pv = self.bg.copy()                  # the finished frame
            self.dz_im = Image.new("RGB", (W, H))        # scratch for PIL shapes and overlay pastes
            self.dz_dr = None
            self.dz_ov = None
        dz, cv, pv, cmix = self.dz, self.dz_cv, self.dz_pv, CMIX
        rects = []
        used = set()

        def crop_in(rect):
            x0, y0, x1, y1 = rect
            self.dz_im.paste(Image.fromarray(np.ascontiguousarray(cv[y0:y1, x0:x1])), (x0, y0))

        def box(name, rect, key, base, draw=None, shapes=False, refs=()):
            used.add(name)
            z = dz.get(name)
            if z is not None and z[0] == key:
                return False
            x0, y0, x1, y1 = rect
            self.hisp = []
            base()
            ov = []
            im = self.dz_im
            if draw is not None:
                if shapes:                               # PIL shapes go into the canvas, as in the full frame
                    crop_in(rect)
                if CDRAW and self.dz_dr is not None:     # 0.3.75: one drawer for all the boxes
                    dr = self.dz_dr
                    dr.ov = []
                else:
                    dr = self.dz_dr = FastDraw(im)
                for p, xy in self.hisp:
                    if type(p) is tuple:
                        dr.live(p[:-1], p[-1], xy)
                    else:
                        dr.sprite(p, xy)
                draw(dr)
                ov = dr.ov
                if shapes:
                    cv[y0:y1, x0:x1] = np.asarray(im.crop(rect))
            rows = _box_rows(ov) if CDRAW else None
            if rows is not None:                         # 0.3.75: copy and overlay pastes in one C call
                CMIX.cmix_box(_ptr(pv), _ptr(cv), W, x0, y0, x1, y1, rows[0], rows[1])
            elif ov:
                if not shapes:
                    crop_in(rect)
                for o in ov:
                    pos, src, mk = o[7]
                    if mk is not FastDraw._NOP:
                        im.paste(src, pos, mk)
                pv[y0:y1, x0:x1] = np.asarray(im.crop(rect))
            else:
                pv[y0:y1, x0:x1] = cv[y0:y1, x0:x1]
            dz[name] = (key, ov, rect, refs)
            rects.append(rect)
            return True

        def restore(rect):
            x0, y0, x1, y1 = rect
            cv[y0:y1, x0:x1] = self.bg[y0:y1, x0:x1]

        toast = self.toast_msg if self.toast_msg and time.monotonic() < self.toast_t else None
        rec = self.rec_label() if self.rec.active else None
        # the info rows; 0.3.80: A's overview has its own box, B's shares one with B's info
        def ovw(d):
            if cmix is not None:
                self._cmix_overview(cmix, cv, d, self.OY[d.idx])
            else:
                self.overview(cv, d, self.OY[d.idx])
        da, db = self.decks
        ra, ro = (0, 0, W, self.WY[0]), (0, self.WY[1] + self.WH, W, self.OY[1])
        rb = (0, self.OY[1], W, self.PY + 1)
        def clock(d, y, drawn):
            """0.3.146: the time's own box, redrawn also when its info row just was"""
            k = self._clock_key(d)
            if k is None:
                return
            name = "clock%d" % d.idx
            if drawn:
                dz.pop(name, None)
            x = W - 2 - seg_width(k[0], 9)
            rect = (x, y, W - 2, y + 9)
            box(name, rect, k, lambda: restore(rect),
                lambda dr: clock_text(dr, x, y, k[0], SEG_RED if k[1] else SEG_ON), True)
        drawn = box("top0", ra, self._info_key(da), lambda: restore(ra),
                    lambda dr: self.info(dr, da, self.IY[0] + 1, False), True)
        clock(da, self.IY[0] + 1, drawn)
        ok, refs = self._ov_key(da)
        box("ov0", ro, ok, lambda: (restore(ro), ovw(da)), refs=refs)
        ok, refs = self._ov_key(db)
        iy = self.IY[1]
        ro1, rb = (0, self.OY[1], W, iy), (0, iy, W, self.PY + 1)
        box("ov1", ro1, ok, lambda: (restore(ro1), ovw(db)), refs=refs)
        drawn = box("top1", rb, (self._info_key(db), self.ind_tag, self.ind_wifi_on, self.ind_lan_on),
                    lambda: restore(rb), lambda dr: self.info(dr, db, iy + 1, False), True)
        clock(db, iy + 1, drawn)
        # the waveforms (with REC; one box for both while a toast lies across them)
        wk = [self._wave_key(d) for d in self.decks]

        def waves(ds):
            for d in ds:
                if cmix is not None:
                    self._cmix_wave(cmix, cv, d, self.WY[d.idx])
                else:
                    self.wave(cv, d, self.WY[d.idx])
                if d.idx == 0:
                    cv[self.WY[0] + self.WH:self.WY[1], :] = 0

        def over_waves(dr):
            if rec is not None:
                self.draw_rec(dr, rec)
            self.draw_toast(dr)
        y_mid, y_end = self.WY[1], self.WY[1] + self.WH
        if toast is None:
            for d, rect in zip(self.decks, ((0, self.WY[0], W, y_mid), (0, y_mid, W, y_end))):
                r = rec if d.idx == 0 else None
                draw = None if r is None else (lambda dr, r=r: self.draw_rec(dr, r))
                box("wave%d" % d.idx, rect, (wk[d.idx][0], r), lambda d=d: waves((d,)), draw, r is not None,
                    wk[d.idx][1])
        else:
            box("waves", (0, self.WY[0], W, y_end), (wk[0][0], wk[1][0], rec, toast),
                lambda: waves(self.decks), over_waves, True, wk[0][1] + wk[1][1])
        # the bottom panel
        self.jog_spin()
        meters = self.meter_state()
        left, right = 106, self.DX[1] - 3                   # 106 .. 214: the DJM mixer
        for d in self.decks:
            x0, x1 = (0, left) if d.idx == 0 else (right, W)
            top, low = (x0, self.PY + 1, x1, self.PY + 18), (x0, self.PY + 18, x1, H)
            pc = None                                    # Cyber: this frame's outline colour on the beat
            if self.pulse and d.playing:
                b = d.beat(d.heard())
                f = (1 - (b - math.floor(b))) ** 2
                pc = np.minimum(255, self.pulse[d.idx][2] * (1 + 0.35 * f) + 45 * f).astype(np.uint8)
            pk = None if pc is None else pc.tobytes()

            def pulse(rect, d=d, pc=pc):
                if pc is not None:
                    ys, xs, _ = self.pulse[d.idx]
                    m = (ys >= rect[1]) & (ys < rect[3])
                    cv[ys[m], xs[m]] = pc

            def base(rect=top, pulse=pulse):
                restore(rect)
                pulse(rect)
            box("pad%d" % d.idx, top, (self._pad_key(d), pk), base,
                lambda dr, d=d: self.pad_top(dr, d, self.DX[d.idx]))

            def base2(d=d, rect=low, pulse=pulse):
                restore(rect)
                self.discs(cv, d)
                pulse(rect)
            box("low%d" % d.idx, low, (self._low_key(d), pk), base2,
                lambda dr, d=d: self.pad_lab(dr, d, self.DX[d.idx]))
            if (self.jog_c or self.jog_p) and self.jparm[d.idx] is None:
                self.jog_place(d, self.DX[d.idx] + 55, self.PY + 22)
            self.jst[d.idx] = None                       # unused when the box did not change
        mix_rect = (left, self.PY + 1, right, H)

        def mix_base():
            restore(mix_rect)
            self.mixer(cv, meters)

        def mix_draw(dr):
            for xy, t, f, c in self.bg_labels:
                dr.text(xy, t, font=f, fill=c)
            self.mst_button(dr)
        mixed = box("mix", mix_rect, self._mix_key(), mix_base, mix_draw, True)
        for di in range(4):                              # the meters move on their own
            rect, name = self.meter_rect(di), "meter%d" % di
            if mixed:                                    # drawn with the mixer just now
                used.add(name)
                dz[name] = (meters[di], [], rect, ())
                continue

            def base(di=di, rect=rect):
                restore(rect)
                self.meter_draw(cv, di, *meters[di])
            box(name, rect, meters[di], base)
        for name in [n for n in dz if n not in used]:    # a box that changed shape (the toast) starts over
            del dz[name]
        if rects or self.dz_ov is None:
            self.dz_ov = [o for z in dz.values() for o in z[1]]
        FastDraw.cur = None
        FastDraw.dirty = DirtyFrame(pv, cv, self.dz_ov, rects)
        return pv

    def twin_controls(self, fr, d, wide=False):
        """0.3.75: one Twin CDJ half: tempo, EQ, faders, meter, jog, CUE/PLAY, hot cues (numpy + Skin).
        0.8.0 wide: the jog sits 4 px lower, clear of the SYNC / LOOP row."""
        di = d.idx
        dj = 9 if wide else 0             # 0.8.0 wide: the 52 px jog sits 1 px under the SYNC / LOOP row
        dd = 4 if wide else 0             # and CUE / PLAY stay centred on it
        oc = DECK_COL[di]
        hot = tuple(min(255, int(v * 0.45 + 255 * 0.55)) for v in oc)
        what, wi, _ = self.target(di)
        ac = self.active(di)
        lw, li = (ac[1], ac[2]) if ac else (None, None)

        def cap(p, x, y, w, h, tint=None):
            if HIRES:
                self.hisp.append((Skin.cap_rgba(w, h, tint), (x, y)))
            else:
                fr[y:y + h, x:x + w] = Skin.cap(w, h, tint)
        # CDJ tempo fader: down = faster, the cap against the selected tempo range
        px = tdx(di, self.TPX)
        r = RANGES[self.range_i]
        fy = int(round(self.TPY1 - (d.tempo + r) / (2 * r) * (self.TPY1 - self.TPY0)))
        fy = min(max(fy, self.TPY0), self.TPY1)     # the range was narrowed under a larger tempo
        if lw == "tempo":
            fr[self.TPY0:self.TPY1 + 1, px] = hot
        cap(None, px - 5, fy - 3, 11, 7)
        # EQ column: HI / MID / LOW / FILTER, with the same lit-ring logic as mixer()
        kx = tx(di, self.TKX, 13)
        q = int(round(MIX.deck_db[di] / GAIN_MAX * 20))
        on = lw == "gain"
        self.put_hi(fr, kx, self.TGY, Skin.knob(max(-20, min(20, q)), GAIN_C, hot if on else RING_OFF, False, on),
                    self.bg_twin)
        for row, band in enumerate((2, 1, 0)):
            q = int(round((d.eq[band] - 0.5) * 40))
            col = tuple(int(v) for v in (HIGH_C, MID_C, LOW_C)[row])
            on = lw == "eq" and li == band
            ring = hot if on else oc if what == "eq" and wi == band else RING_OFF
            self.put_hi(fr, kx, self.TKY[row],
                        Skin.knob(max(-20, min(20, q)), col, ring, bool(d.kill[band]), on), self.bg_twin)
        q = max(-20, min(20, int(round(d.filt * 20))))
        on = lw == "filt"
        self.put_hi(fr, kx, self.TKY[3], Skin.knob(q, FILT_NEG if q < 0 else FILT_POS,
                    hot if on else oc if what == "filt" else RING_OFF, False, on), self.bg_twin)
        # channel fader + LED meter
        fx = tx(di, self.TFX, 1)
        if what == "vol" or lw == "vol":
            fr[self.TFY0 - 3:self.TFY1 + 4, fx - 1] = hot if lw == "vol" else oc
        fy = int(round(self.TFY1 - min(1.0, max(0.0, d.vol)) * (self.TFY1 - self.TFY0)))
        cap(None, fx - 6, fy - 3, 13, 7)
        lit, dim = Skin.meter(22)
        mh = lit.shape[0]
        mx, my = tx(di, self.TMEX, 3), 153 - mh
        now, dt = time.monotonic(), self.peak_dt
        n = int(round(min(1.0, d.level) * 22)) * 3
        fr[my:my + mh, mx:mx + 3] = dim
        if n:
            fr[my + mh - n:my + mh, mx:mx + 3] = lit[mh - n:]
        self.peaks[di] = max(min(1.0, d.level), self.peaks[di] - 0.5 * dt)
        pk = int(round(self.peaks[di] * 22)) * 3
        if pk >= 3:
            fr[my + mh - pk:my + mh - pk + 2, mx:mx + 3] = lit[mh - pk:mh - pk + 2]
        # CUE / PLAY and the jog wheel
        blink = int(now * 2.5) % 2 == 0
        paused_off_cue = d.loaded and not d.playing and abs(d.pos - d.cue) > 256
        cue = d.loaded and ((not d.playing and not paused_off_cue) or d.preview or (paused_off_cue and blink))
        play = d.playing or (d.loaded and not d.playing and blink)
        jx = tdx(di, self.TJX)
        self.jog(fr, d, jx, self.TJY + dj, self.bg_twin)
        # 0.8.0 wide: CUE and PLAY sit symmetrically inside the jog's height (2 px in at each end)
        cy, py = (105, 133) if wide else (106, 131)
        self.put_hi(fr, tdx(di, 20), cy, Skin.disc("cue", bool(cue), 20), self.bg_twin)    # 0.3.77: CUE over PLAY
        self.put_hi(fr, tdx(di, 20), py, Skin.disc("play", bool(play), 20), self.bg_twin)
        # four hot-cue pads: drawn by pbutton in twin_text (same rubber look as SYNC / LOOP)

    def tag_letter(self, dr, x, y, ch, col):
        """0.8.2: A / B on the same dot grid as the track names: dim ghost dots behind, black lit dots"""
        dim = tuple(int(c * 0.55) for c in col)
        rows = DM_FONT[ch]
        for r in range(7):
            for c in range(5):
                on = rows[r][c] == "1"
                dr.rectangle((x + c, y + r, x + c, y + r), fill=(0, 0, 0) if on else dim)
        if HIRES and getattr(dr, "ov", None) is not None:
            S, dot = SCALE, _dm_dot()
            hi = np.zeros((7 * S, 5 * S, 4), np.uint8)
            for r in range(7):
                for c in range(5):
                    on = rows[r][c] == "1"
                    hi[r * S:(r + 1) * S, c * S:(c + 1) * S, :3] = (0, 0, 0) if on else dim
                    hi[r * S:(r + 1) * S, c * S:(c + 1) * S, 3] = dot
            dr.dm_patch(("tag", ch, tuple(col)), Image.new("RGBA", (5, 7)), hi, (x, y))

    def panel_clock(self, dr, x, y, text, col):
        """0.8.3: one clock field for the built-in panel only (the HDMI clock lane paints its own copy):
        the same dm_strip the seg_text path pastes, queued for FastDraw.frame() to paste after basearr"""
        lo = dm_strip(text, len(text), col)[0]
        dr.panel_only.append(((int(x), int(y)), lo))

    def twin_text(self, dr, wide=False):
        """0.3.75: the twin LCD strips, badge, beat counter, pad labels and SYNC"""
        if not hasattr(self, "marq"):
            self.marq = [(None, 0.0), (None, 0.0)]
        clk = self.clock_free()          # 0.8.3: the clock lane draws the LCD on HDMI: the digits go to the panel only
        for d in self.decks:
            di, x0, x1 = d.idx, d.idx * self.TH, d.idx * self.TH + self.TH - 1
            col = DECK_COL[di]
            now = time.monotonic()
            if wide:                                 # 0.8.0: one header line across the full width
                hy = self.WHY[di]
                # 0.8.2: one fixed tag for both decks, so the titles start on the same x
                dr.rectangle((1, hy + 1, 11, hy + 8), fill=col)
                dm_text(dr, 4, hy + 1, "AB"[di], 1, ACC_TXT, clear=True)
                tx0 = 17
                rc = self.rec_clock() if di == 0 else None
                if rc is not None:                   # 0.8.21: the red dot and the time end deck A's title row
                    rx = tx0 + 42 * 6 + 3
                    dm_text(dr, rx, hy + 1, "\u25cf", 1, (235, 40, 40))
                    # 0.8.31: one strip, its gaps in the header's colour (was one call per cell)
                    dm_text(dr, rx + 9, hy + 1, rc, len(rc), HDR_RED, gap=PANEL)
                cells = 42 if rc is not None else 50
                if d.status:
                    pg = (d.progress if d.status == "COPYING" else
                          (self.jobs.prog if self.jobs.cur and self.jobs.cur[0] == getattr(d, "pending", None) else 0.0))
                    dr.text((tx0, hy + 1), f"{d.status} {int(pg * 100)}%", font=F7B, fill=CUE_COL)
                    dr.rectangle((tx0, hy + 6, tx0 + int(pg * 120), hy + 7), fill=CUE_COL)
                elif not d.loaded:
                    dr.text((tx0, hy + 1), "empty  -  tab: library", font=F8, fill=DIM)
                else:
                    names = (d.title.upper(), (d.artist or "").upper())
                    if self.marq[di][0] != names:
                        self.marq[di] = (names, now)
                    art, tit = names[1], names[0]          # artist first, then the track
                    line = (art + "  -  " + tit) if art else tit
                    # 0.8.2: 50 cells fill the lane; only a longer line scrolls (then the 60 fps
                    # scroller owns it, with the artist strip in pink)
                    if len(line) <= cells or getattr(self.screen, "scroll", None) is None:
                        win, off = marquee_win(line, cells, now - self.marq[di][1])
                        loop = len(line) + len(MARQ_GAP)
                        ac = ARTIST_C if LIGHT else ART_PINK
                        i0 = 0                       # 0.8.31: one strip per run of one colour (was one per cell)
                        while i0 < len(win):
                            c = ac if (off + i0) % loop < len(art) else HDR_C
                            i1 = i0 + 1
                            while i1 < len(win) and (ac if (off + i1) % loop < len(art) else HDR_C) == c:
                                i1 += 1
                            dm_text(dr, tx0 + i0 * 6, hy + 1, win[i0:i1], i1 - i0, c, gap=PANEL)
                            i0 = i1
            else:
                dr.rectangle((x0 + 3, 1, x0 + 13, 16), fill=col)
                dr.text((x0 + 6, 3), "AB"[di], font=F10B, fill=ACC_TXT)
                if d.status:
                    pg = (d.progress if d.status == "COPYING" else
                          (self.jobs.prog if self.jobs.cur and self.jobs.cur[0] == getattr(d, "pending", None) else 0.0))
                    dr.text((x0 + 17, -1), f"{d.status} {int(pg * 100)}%", font=F9B, fill=CUE_COL)
                    dr.rectangle((x0 + 17, 11, x0 + 17 + int(pg * 100), 13), fill=CUE_COL)
                elif not d.loaded:
                    dr.text((x0 + 17, 4), "empty  -  tab: library", font=F9, fill=DIM)
                else:
                    names = (d.title.upper(), (d.artist or "").upper())
                    if self.marq[di][0] != names:
                        self.marq[di] = (names, now)
                    for y, t, c in ((0, names[0], HDR_C), (9, names[1], ARTIST_C)):
                        dm_text(dr, x0 + 17, y, marquee(t, 23, now - self.marq[di][1]), 23, c)
            # the bar / beat counter: under the Twin wave, on the Wide overview strip
            b = d.beat(d.heard()) if d.loaded else -1.0
            beat = int(b % 4) + 1 if b >= 0 else 0
            if not wide:                             # 0.8.0: the wide lane keeps the strip clean
                sx = x0 + 3
                for k in range(4):
                    xx = sx + k * 7
                    dr.rectangle((xx, 56, xx + 4, 62), fill=col if k < beat else (40, 40, 50))
            if d.loaded and d.c.fx and not wide:     # 0.3.135
                self.fx_badge(dr, di, x0 + 87, 54)
            lb = d.loop_beats
            lt = f"LOOP {lb:g}" if lb >= 1 else f"LOOP 1/{round(1 / lb)}"
            lw = dr.textlength(lt, font=F8)
            fx = tx(di, self.TFX, 1)               # 0.3.132: above the channel faders
            if di == 0:
                tag = self.ind_tag
                tw = dr.textlength(tag, font=F7B)
                dr.text((max(105, int(fx - tw / 2)), 71), tag, font=F7B,
                        fill=BT_C if tag == "BT" else IND_C)
            else:
                label, on = self.ind_net()
                self.draw_ind_net(dr, int(fx - dr.textlength(label, font=F7B) / 2), 71, label, on, F7B)
            if wide:                                  # 0.8.0: LOOP is a button opposite SYNC
                lab = lt.replace(" ", "")             # "LOOP32" / "LOOP1/8": the button fits any size
                bw = max(30, int(dr.textlength(lab, font=F7B)) + 6)
                bx = 101 + di * 216 - bw
                self.pbutton(dr, bx, 88, bw, 13, lab, bool(d.loop), LOOP_COL, F7B)
                lp = d.loop if d.loaded else None
                if lp and lp[1] > lp[0]:                # 0.8.22: the frame fills once per loop pass
                    fr = (d.heard() - lp[0]) / (lp[1] - lp[0])
                    # 0.8.24: just after LOOP the heard position is still before the loop start: empty, not a full frame
                    self.loop_trace(dr, bx, 88, bw, 13, fr % 1.0 if fr > 0 else 0.0, LOOP_COL)
            else:
                dr.text((x0 + 157 - lw, 54), lt, font=F8,
                    fill=(LOOP_TXT if LIGHT else LOOP_COL) if d.loop else DIM)
            if d.loaded:
                x = tdx(di, 3)
                # 0.3.144: top row pitch (left) and time left (right), BPM below
                pt = f"{d.tempo:+.2f}" if abs(d.tempo) > 0.005 else " 0.00"
                if abs(d.tempo) < 9.995:       # two digits: no room for the % beside a long time
                    pt += "%"
                # 0.8.2: put the pitch's decimal point exactly under the BPM's
                bpm_s = f"{d.eff_bpm():.2f}"
                px0 = x + 3 + seg_width(bpm_s.split(".")[0], 9) - seg_width(pt.split(".")[0], 9)
                left = (d.n - d.heard()) / SR
                rt = f"-{mmssf(left)}"
                el = mmssf(d.heard() / SR)             # 0.8.2: elapsed, counting up under the remaining
                if clk:
                    # 0.8.3: the C clock lane paints these boxes on HDMI at 60 fps (same strings, same
                    # places): the strips only reach the panel frame, never the overlays or basearr.
                    # The remaining time keeps clock_text's two-strip split (head + ff), so the column
                    # between them stays the baked ghost dot, exactly as the pasted overlays paint it
                    self.panel_clock(dr, px0, 66, pt, SEG_ON)
                    rx, rhead = x + 95 - seg_width(rt, 9), rt[:-2]
                    rc = SEG_RED if left < 30 else SEG_ON
                    self.panel_clock(dr, rx, 66, rhead, rc)
                    self.panel_clock(dr, rx + len(rhead) * 6, 66, rt[-2:], rc)
                    self.panel_clock(dr, x + 3, 75, bpm_s, col)
                    self.panel_clock(dr, x + 95 - seg_width(el, 9), 75, el, (70, 80, 100))
                else:
                    seg_text(dr, px0, 66, pt, 9, SEG_ON)
                    clock_text(dr, x + 95 - seg_width(rt, 9), 66, rt, SEG_RED if left < 30 else SEG_ON)
                    seg_text(dr, x + 3, 75, f"{d.eff_bpm():.2f}", 9, col)
                    seg_text(dr, x + 95 - seg_width(el, 9), 75, el, 9, (70, 80, 100))
            for j in range(4):                       # 0.8.1: the pads use pbutton's rubber look
                hx, hw = twin_pad(di, j)
                c = (CUE_COL, PLAY_COL, (255, 150, 30), (200, 80, 255))[j]
                on = d.loaded and d.hot[j] is not None
                self.pbutton(dr, hx, 155, hw, 12, "ABCD"[j], on, c, F8B)
            if wide:                                 # 0.8.0: SYNC stays clear of the tempo fader
                self.sync_button(dr, d, tdx(di, 15), 88, 30, 13, F7B)
            else:
                self.sync_button(dr, d, tdx(di, 15), 88, 30, 13, F7B)

    def ind_net(self):
        """0.3.139: one word: LAN while a cable is up, else WIFI (dim when not connected)"""
        return ("LAN", True) if self.ind_lan_on else ("WIFI", self.ind_wifi_on)

    def draw_ind_net(self, dr, x, y, label, on, font):
        """0.3.136: text like the output tag: green when connected, dim when not"""
        dr.text((x, y), label, font=font, fill=HP_ADJ if on else IND_OFF_C)

    def draw_twin(self, wide=False):
        """0.3.67: the Twin CDJ mix screen: two mirrored 160 px decks around the divider.
        0.8.0 wide: the same control row, but both waveform lanes span the whole 320 px."""
        fr = (self.bg_wide if wide else self.bg_twin).copy()
        self.hisp = []
        for d in self.decks:
            if wide:
                self.overview(fr, d, self.WOY[d.idx], 0, W)
                self.wave(fr, d, self.WWY[d.idx], 0, W, self.WWH)
            else:
                x0 = d.idx * self.TH
                ox, ow = (0, self.TH - 2) if d.idx == 0 else (self.TH + 1, self.TH - 1)    # the gap hides nothing
                self.overview(fr, d, self.TOY, ox, ow)
                self.wave(fr, d, self.TWY, x0, self.TH)
        if not wide:
            fr[self.TWY:self.TWY + self.WH, self.TH - 2:self.TH + 1] = 0    # 0.3.79: dark gap between the two
        self.jog_spin()
        now = time.monotonic()                  # 0.3.75: one dt for both meters (deck B's was ~0)
        self.peak_dt, self.peak_t = min(0.2, now - self.peak_t), now
        for d in self.decks:
            self.twin_controls(fr, d, wide)
        # crossfader (the same auto-mix path / blinking cap as the Classic mixer)
        y, span = self.TXFY, self.TXF1 - self.TXF0
        kx = self.TXF0 + int(round(self.eng.xf * span))
        a = self.auto
        if a and a["b0"] is not None:
            x0 = self.TXF0 + int(round(a["x0"] * span))
            lo, hi = sorted((x0, kx))
            fr[y:y + 2, lo:hi + 1] = CUE_COL
        on = not a or a["b0"] is not None or int(time.monotonic() * 4) % 2 == 0
        tint = (CUE_COL if on else (110, 70, 30)) if a else None
        if HIRES:
            self.hisp.append((Skin.cap_rgba(7, 10, tint), (kx - 3, y - 5)))
        else:
            fr[y - 5:y + 5, kx - 3:kx + 4] = Skin.cap(7, 10, tint)
        # 0.3.76: left and right master meters, level with the channel meters' lower 20 segments
        lit, dim = Skin.master_meter()
        mh = lit.shape[0]
        my = 153 - mh
        for i, (x, v) in enumerate(((155, MIX.mlevel_l), (161, MIX.mlevel_r))):
            v = max(0.0, min(1.0, v))
            fr[my:153, x:x + 4] = dim
            n = int(round(v * 20)) * 3
            if n:
                fr[153 - n:153, x:x + 4] = lit[mh - n:]
            self.mpeaks[i] = max(v, self.mpeaks[i] - 0.5 * self.peak_dt)
            pk = int(round(self.mpeaks[i] * 20)) * 3
            if pk >= 3:
                fr[153 - pk:155 - pk, x:x + 4] = lit[mh - pk:mh - pk + 2]
        ac = self.active()
        on = bool(ac and ac[1] == "mvol")
        self.put_hi(fr, 154, 67, Skin.knob(int(round(MIX.mvol * 40 - 20)), MVOL_C,
                                                    MVOL_LIT if on else RING_OFF, False, on, uni=True),
                    self.bg_twin)
        self.put_hi(fr, 155, 81, Skin.mst_phones(2 if ac and ac[1] == "pvol" else bool(MIX.cue_mst)), self.bg_twin)
        dr = FastDraw(fr) if NPANEL else FastDraw(Image.fromarray(fr))   # 0.7.8: the numpy canvas
        for p, xy in self.hisp:                          # 0.3.61 HIRES: CUE, PLAY, knobs, caps, the jogs
            if type(p) is tuple:
                dr.live(p[:-1], p[-1], xy)
            else:
                dr.sprite(p, xy)
        for xy, t, f, c in self.twin_labels:             # 0.3.67 HIRES: fader / EQ labels
            dr.text(xy, t, font=f, fill=c)
        self.twin_text(dr, wide)                 # 0.8.21: REC (mix or video) is shown at the end of A's title row
        if self.mode == "menu" and self.bt["ui"]:
            self.draw_bt_list(dr, self.bt["ui"] == "scan")
        elif self.mode == "menu":
            self.draw_menu(dr)
        elif self.mode == "synth":
            self.draw_synth(dr)
        elif self.mode == "help":
            self.draw_help(dr)
        self.draw_toast(dr)
        return dr.frame()

    def draw_ask(self, dr):
        """0.3.97 the confirm dialog over the menu"""
        dr.rectangle((40, 40, W - 41, 128), fill=POP_BG, outline=CUE_COL)
        fix = getattr(self, "ask_what", "reset") == "fix"
        rows = ((46, "FIX BT AUDIO?" if fix else "RESET DEVICES?", SEL_TXT),
                (63, "BlueALSA off, radios unblocked." if fix else "Bluetooth restarts: sound drops.", TXT),
                (79, "WirePlumber restarts: sound drops." if fix else "The speaker is connected again.", TXT))
        for y, t, c in rows:
            dr.text(((W - dr.textlength(t, font=F9B)) / 2, y), t, font=F9B, fill=c)
        for i, t in enumerate(("NO", "YES")):
            bx = 90 + i * 90
            on = self.ask == i
            dr.rectangle((bx, 98, bx + 50, 116), fill=(150, 20, 20) if on and i else SEL_BG if on else BG,
                         outline=SEL_TXT if on else DIM)
            dr.text((bx + 25 - dr.textlength(t, font=F10B) / 2, 101), t, font=F10B,
                    fill=SEL_TXT if on else DIM)

    def draw_pw(self, dr):
        """0.8.13: the masked sudo password dialog over the menu"""
        p = self.pw
        dr.rectangle((40, 40, W - 41, 128), fill=POP_BG, outline=CUE_COL)
        for y, t, c in ((46, "ADMIN PASSWORD", SEL_TXT),
                        (63, "For BlueALSA, the Bluetooth audio service.", TXT),
                        (79, "It goes only to sudo's input, never saved.", TXT)):
            dr.text(((W - dr.textlength(t, font=F9B)) / 2, y), t, font=F9B, fill=c)
        dr.rectangle((58, 94, W - 59, 114), fill=BG, outline=CUE_COL)
        s = "*" * len(p["buf"]) + ("_" if int(time.monotonic() * 2) % 2 else " ")
        dr.text((64, 97), s[-30:], font=F10B, fill=SEL_TXT)
        msg = p["msg"] or ("checking\u2026" if p["busy"] else "enter: stop it   esc: skip")
        dr.text(((W - dr.textlength(msg, font=F9)) / 2, 118), msg, font=F9,
                fill=BAD_C if p["msg"] else DIM)

    def draw_save_banner(self, dr):
        """0.3.101: a thin top strip: visible, but it leaves the decks and controls alone"""
        pct = self.vid.save_percent()
        dr.rectangle((0, 0, W - 1, 11), fill=(10, 14, 24), outline=(255, 180, 40))
        dr.text((4, 0), f"SAVE {pct:3d}%  DO NOT CLOSE THE APP", font=F9B, fill=(255, 220, 120))
        dr.rectangle((W - 62, 4, W - 4, 7), fill=(45, 45, 55))
        dr.rectangle((W - 62, 4, W - 62 + int(58 * pct / 100.0), 7), fill=(255, 180, 40))

    def draw_popup(self, dr):
        """0.3.113: dot matrix, like the menu"""
        dr.rectangle((40, 40, W - 41, 128), fill=POP_BG, outline=CUE_COL)

        def lcd(y, t, col):                          # centred, cut with ... at 38 cells
            if len(t) > 38:
                t = t[:37] + "…"
            if t:
                dm_text(dr, (W - len(t) * 6 + 1) // 2, y, t, len(t), col)

        if self.popup is not None and self.popup[0] == "ok":
            lcd(47, "MIX SAVED", GOOD_C)
            lcd(64, self.popup[1], TXT)
            lcd(80, "Length " + self.popup[2], DIM)
            foot = "enter / esc close   n rename"
        elif self.popup is not None and self.popup[0] == "usb":
            for y, t, f, c in ((45, "USB NOT ALLOWED", F12B, (255, 180, 40)),
                               (63, "In a terminal, as administrator:", F10, DIM),
                               (79, "sudo mount -o ro %s /mnt" % self.popup[1], F10B, (255, 255, 255)),
                               (96, "Then open the drive again.", F10, DIM)):
                t = fit_text(dr, t, f, 236)
                dr.text(((W - dr.textlength(t, font=f)) / 2, y), t, font=f, fill=c)
            foot = "enter / esc close"
        else:
            head = self.popup[1] if self.popup is not None else "SAVE FAILED"
            kept = self.popup[2] if self.popup is not None and len(self.popup) > 2 else "files kept"
            lcd(47, "SAVE FAILED", BAD_C)
            lcd(64, head, TXT)
            lcd(80, kept, DIM)
            foot = "enter / esc close"
        if self.edit is not None and self.edit[0] == "MixName":
            t = self.edit[1]
            cursor = "_" if int(time.monotonic() * 2) % 2 else " "
            dr.rectangle((43, 96, W - 44, 110), fill=(0, 0, 0), outline=CUE_COL)
            dm_text(dr, 46, 99, t[-37:] + cursor, 38, (255, 255, 255))
            foot = "type, enter to keep, esc to cancel"
        lcd(115, foot, DIM)

    def draw_fxpick(self, dr):
        """0.3.188: the effect list for an FX button, five lines, the choice in the middle"""
        di, j, v = self.fxpick
        n = len(FX_NAMES) - 1
        dr.rectangle((40, 40, W - 41, 128), fill=POP_BG, outline=CUE_COL)

        def lcd(y, t, col):
            t = t[:38]
            dm_text(dr, (W - len(t) * 6 + 1) // 2, y, t, len(t), col)

        lcd(45, f"FX BUTTON {j + 1}  DECK {self.decks[di].name}", WARN_C)
        for r in range(-2, 3):
            e = (v - 1 + r) % n + 1
            t = f"{e:2d} {FX_NAMES[e]}"
            lcd(59 + (r + 2) * 11, f"> {t} <" if r == 0 else t, TXT if r == 0 else DIM)
        lcd(116, "BROWSE turn  FX1 pick  FX2 back", DIM)

    def draw_quit_ask(self, dr):
        dr.rectangle((40, 40, W - 41, 128), fill=POP_BG, outline=CUE_COL)
        head, why = ("QUIT WHILE SAVING?", "The mix is still being written.") if self.vid.saving else             ("QUIT WHILE PLAYING?", "Music will stop.")
        for y, t, f, c in ((44, head, F12B, WARN_C),
                           (62, why, F10, TXT),
                           (79, "Enter / esc keeps the app open.", F9, DIM)):
            dr.text(((W - dr.textlength(t, font=f)) / 2, y), t, font=f, fill=c)
        for i, t in enumerate(("KEEP OPEN", "QUIT ANYWAY")):
            bx = 51 + i * 112
            on = self.quit_ask == i
            dr.rectangle((bx, 98, bx + 105, 116), fill=(150, 20, 20) if on and i else SEL_BG if on else BG,
                         outline=SEL_TXT if on else DIM)
            dr.text((bx + 53 - dr.textlength(t, font=F9B) / 2, 102), t, font=F9B,
                    fill=SEL_TXT if on else DIM)

    def draw_rec_arm(self, dr):
        """an armed recorder is NOT recording: a blinking label or a countdown on both outputs"""
        a = self.rec_arm
        if a is None:
            return
        if a["mode"] > 1:
            left = max(0, math.ceil(a["at"] - time.monotonic()))
            head = "REC IN %ds" % left
            col = (255, 200, 90)
        else:
            head = "REC PAUSE" + ("  ●" if int(time.monotonic() * 2) % 2 else "  ○")
            col = (255, 150, 90) if int(time.monotonic() * 2) % 2 else (150, 160, 175)
        dr.rectangle((0, 0, W - 1, 23), fill=(12, 14, 22), outline=col)
        dr.text((4, 0), head, font=F12B, fill=col)
        tw = dr.textlength("--:--", font=F12B)      # 0.8.23: the REC clock's place, blinking dot, no time yet
        dr.text((W - 5 - tw, 0), "--:--", font=F12B, fill=HDR_RED)
        if int(time.monotonic() * 2) % 2:
            dr.ellipse((W - 15 - tw, 4, W - 9 - tw, 10), fill=(235, 40, 40))
        dr.text((4, 12), "press Record again to cancel · starts at real start", font=F9, fill=DIM)

    def overlay_frame(self, fr):
        """one post-draw pass, so panel and HDMI see the same banner / dialog in every view"""
        prev, dd = FastDraw.cur, FastDraw.dirty
        if HIRES and prev is not None and prev.fr is fr:
            base, ov = np.array(prev.basearr, copy=True), list(prev.ov)
        elif HIRES and dd is not None and dd.fr is fr:
            base, ov = np.array(dd.base, copy=True), list(dd.ov)
        else:
            base, ov = np.array(fr, copy=True), []
        dr = FastDraw(Image.fromarray(base))            # 0.7.8: the overlays keep the PIL canvas
        dr.ov = ov if HIRES else None
        FastDraw.cur, FastDraw.dirty = dr, None
        if self.vid.saving:
            self.draw_save_banner(dr)
        if self.rec_arm is not None and self.quit_ask is None:
            self.draw_rec_arm(dr)
        if self.quit_ask is not None:
            self.draw_quit_ask(dr)
        elif self.fxpick is not None:
            self.draw_fxpick(dr)
        elif self.popup is not None or (self.edit is not None and self.edit[0] == "MixName"):
            self.draw_popup(dr)
        return dr.frame()

    def draw_video_dot(self, dr):
        """0.3.97: while filming, a small red square between the titles; the lanes keep their scroller"""
        dr.rectangle((155, 2, 158, 6), fill=(230, 30, 30))

    def draw_toast(self, dr):
        if self.toast_msg and time.monotonic() < self.toast_t:
            msg = self.toast_msg if len(self.toast_msg) <= 50 else self.toast_msg[:49] + "…"
            tw = dr.textlength(msg, font=F10B)
            x = (W - tw) / 2
            dr.rounded_rectangle((x - 8, 44, x + tw + 8, 62), 4, fill=TOAST_BG, outline=CUE_COL)
            dr.text((x, 47), msg, font=F10B, fill=TXT)

    mq_now, mq_old = {}, {}     # 0.3.133: scrolling slot -> [what it shows, since when]

    def mq_begin(self):
        """a new frame: a slot that is not asked for in it starts again from the beginning"""
        self.mq_old, self.mq_now = self.mq_now, {}

    def mq_t(self, slot, key):
        """seconds since slot began to show key (the selection and its whole text)"""
        e = self.mq_now.get(slot) or self.mq_old.get(slot)
        now = time.monotonic()
        if e is None or e[0] != key:
            e = [key, now]
        self.mq_now[slot] = e
        return now - e[1]

    def mq_cut(self, slot, sel, text, cols):
        """text for a field of cols cells: as it is when it fits, else scrolling (marquee)"""
        if len(text) <= cols:
            return text
        return marquee(text, cols, self.mq_t(slot, (sel, text)))

    def mq_fit(self, slot, sel, dr, text, font, maxw):
        """mq_cut for a field of maxw pixels"""
        if len(text) < 2 or dr.textlength(text, font=font) <= maxw:
            return text
        t = marquee(text, len(text) - 1, self.mq_t(slot, (sel, text)))
        while t and dr.textlength(t, font=font) > maxw:
            t = t[:-1]
        return t

    def draw_menu(self, dr):
        self.draw_menu_page(dr)
        if self.ask is not None:
            self.draw_ask(dr)
        if self.pw is not None:
            self.draw_pw(dr)

    def draw_menu_page(self, dr):
        if self.cl is not None:
            self.draw_cl(dr)
            return
        if self.km_ui:
            self.draw_km(dr)
            return
        if self.am_ui:
            self.draw_am(dr)
            return
        if self.geq_ui:
            self.draw_geq(dr)
            return
        """0.3.58: full screen, header bar, 16 px rows (8 shown, scrolling), footer bar; 0.3.91: dot matrix"""
        if self.scan is not None:
            self.draw_scan(dr)
            return
        net, btmenu = self.menu is NETMENU, self.menu is BTMENU
        hdmi, aud = self.menu is HDMI_MENU, self.menu is AUDMENU
        colours = self.menu is self.pick_menu
        group = menu_group(self.menu)
        sound = self.menu[self.menu_i] in AUDIO_ITEMS

        def lcd(x, y, t, col, cols=None, right=False):
            """t on a dot-matrix strip of cols cells (default: as long as t), cut with ... when longer"""
            cols = cols or len(t)
            if len(t) > cols:
                t = t[:cols - 1] + "…"
            if cols:
                dm_text(dr, x, y, t.rjust(cols) if right else t, cols, col)

        dr.rectangle((0, 0, W - 1, H - 1), fill=BG)
        dr.rectangle((0, 0, W - 1, 14), fill=PANEL)
        title = (group.upper() if group else "NETWORK" if net else "BLUETOOTH" if btmenu else "HDMI OUTPUT" if hdmi else
                 "AUDIO OUTPUTS" if aud else "CHOICES" if colours else "MENU")
        lcd(4, 3, title, DECK_COL[0])
        sub = ("" if group else "NAS, SMB" if net else "audio" if btmenu else "" if hdmi else "master, phones" if aud else
               (self.pick or {}).get("label", "Colours") if colours else f"ZeroJ {VERSION}")
        lcd(10 + len(title) * 6, 3, sub, DIM)
        pos = f"{self.menu_i + 1}/{len(self.menu)}"
        lcd(W - 3 - len(pos) * 6, 3, pos, DIM)
        rows, rh, y0, n = 8, 16, 16, len(self.menu)
        top = min(max(getattr(self, "menu_top", 0), self.menu_i - rows + 1), self.menu_i, max(0, n - rows))
        self.menu_top = top = max(0, top)
        for r in range(min(rows, n - top)):
            i = top + r
            m, y = self.menu[i], y0 + r * rh
            if i == self.menu_i:
                dr.rectangle((0, y, W - 1, y + rh - 1), fill=SEL_BG)
            sub_m = (m in GROUPS or m in ("Network", "Audio outputs", "Bluetooth audio", "HDMI output")) and not (net or btmenu or hdmi or aud)
            white = i == self.menu_i
            label = ("> " if sub_m else "") + m
            if white:
                label = self.mq_cut("label", (id(self.menu), i), label, 26)
            lcd(4, y + 3, label,
                SEL_TXT if white else FOLD_C if sub_m else SUB_TXT, 26)
            if self.edit is not None and (net and self.edit[0] == m or aud and m == "Rename"):
                t = "*" * len(self.edit[1]) if m == "Password" else self.edit[1]
                cursor = "_" if int(time.monotonic() * 2) % 2 else " "
                dr.rectangle((158, y + 1, 310, y + 14), fill=(0, 0, 0), outline=CUE_COL)
                lcd(160, y + 3, t[-24:] + cursor, (255, 255, 255), 25)
                continue
            dr.rectangle((159, y + 3, 159, y + 11), fill=DM_BG)
            value = self.menu_value(m, full=white) or ""
            if white:
                value = self.mq_cut("value", (id(self.menu), i), value, 25)
            lcd(160, y + 3, value, CUE_COL, 25, right=True)
            if m == "Analyse all" and self.jobs.bulk_on:
                self.bar(dr, 4, y + 13, 155, 3, self.jobs.bulk_progress()[2])
        if top > 0:
            dr.polygon(((W - 9, y0 + 5), (W - 5, y0 + 1), (W - 1, y0 + 5)), fill=DIM)
        if top + rows < n:
            yb = y0 + rows * rh
            dr.polygon(((W - 9, yb - 6), (W - 5, yb - 2), (W - 1, yb - 6)), fill=DIM)
        y = H - 24
        dr.rectangle((0, y, W - 1, H - 1), fill=PANEL)
        if net:
            s1 = "type, enter to keep, esc to cancel" if self.edit is not None else                 self.net_msg or ("enter: type the name   \u2190 \u2192: find shares"
                                 if self.menu[self.menu_i] == "Share" else "Find NAS, then user, password and share")
            c1 = TXT if self.net_msg and self.edit is None else DIM
            s2 = "Off: no copy kept, just audio cache" if self.net.get("mode") == "ram" else                 "Copies kept in the library: From NAS"
        elif aud:
            if self.edit is not None:
                s1, c1 = "type a nickname (empty: default)  enter / esc", DIM
            else:
                s1 = self.aud_msg or ("Outputs: " + ", ".join(self.aud_name(d["key"]) for d in self.aud_devs)
                                      if self.aud_devs else "Reading the outputs\u2026")
                c1 = TXT if self.aud_msg else DIM
            s2 = "z/c: choose  enter on Rename: type a name"
            if self.menu[self.menu_i].endswith("adaptor"):
                s2 = "z/c: Internal/USB (saved)  enter: move the speaker"
        elif colours:
            s1, c1 = "Every colour at once: f/x scrolls", TXT
            s2 = "enter applies it once  esc cancels"
        elif sound:
            i = self.menu[self.menu_i]
            if i == "Safe buffer":
                s1 = "43 / 85 / 170 ms: bigger rides out longer stalls"
                s2 = "but the keys are heard that much later"
            elif i == "Speaker":
                s1 = SPEAKER_HINTS[self.cfg["speaker"]]
                s2 = "on the master: recordings and cued master too"
            else:
                s1 = f"compressor on the master: reducing {abs(MIX.comp_gr):.1f} dB"
                s2 = "z/c change; changing a value makes it Custom"
            c1 = DIM
        elif hdmi:
            s1, c1 = f"current: {self.hdmi_mode}  -  applies on next launch", CUE_COL
            s2 = ("MIRROR  -  " if HAS_MIRROR else "") + "NATIVE 1080 sharp  -  OFF panel only"
        elif btmenu:
            b, st = self.bt, self.bt["status"]
            conn = st.get("name") or st.get("mac") or "no speaker"
            s1 = f"power {st.get('power') or '?'} | {conn[:16]}"
            if st.get("sink"):
                s1 += " | " + st["sink"][:22]
            c1 = DIM
            s2 = b["msg"] or st.get("note") or "esc back  enter act  r rescan"
        elif self.menu[self.menu_i] == "Analyse all" and self.jobs.bulk_on:
            done, total, whole, cur = self.jobs.bulk_progress()
            state = "scanning" if self.jobs.bulk_msg else self.jobs.bulk_why() if cur is None else f"{int(cur * 100)}%"
            for yy, lab, frac, txt, col in ((y + 2, "All", whole, f"{int(whole * 100)}% {done}/{total}" if total else "", PLAY_COL),
                                            (y + 13, "Track", cur or 0.0, state, CUE_COL)):
                lcd(4, yy, lab, TXT, 5)
                self.bar(dr, 38, yy + 1, 186, 7, frac, col)
                lcd(W - 3 - 15 * 6, yy, txt, TXT, 15, right=True)
            return
        else:
            s1 = None
            s2 = "f/x select  z/c change  enter  esc"
            if self.menu[self.menu_i] == "Analyse all":
                s2 = ("enter: stop" if self.jobs.bulk_on else "enter: all tracks on card") + \
                     " - waits while decks play"
            if self.menu[self.menu_i] == "Remap keys":
                s2 = "enter: choose which key does what on the mixer"
            if self.menu[self.menu_i] == "Controller sound":
                s2 = "Auto: switch when plugged in  Manual: choose"
            if self.menu[self.menu_i] == "Set up controller":
                s2 = "enter: learn each control, one by one"
            if self.menu[self.menu_i] == "Test controller":
                s2 = "enter: see what each control sends"
            if self.menu[self.menu_i] == "Edit mapping":
                s2 = "enter: learn one again, clear, invert"
            if self.menu[self.menu_i] == "Auto mix":
                s2 = "enter: the presets that space uses"
            if self.menu[self.menu_i] in ("Internal BT", "USB BT"):
                s1, c1 = self.radio_label(), TXT
                s2 = self.radio["msg"] or "enter: use it  z/c: on/off  * preferred"
            if self.menu[self.menu_i] == "Fix BT audio":
                s1, c1 = "No Bluetooth sound? One repair:", TXT
                s2 = "BlueALSA off, radios unblocked, WirePlumber restarted"
            if self.menu[self.menu_i] == "Reset devices":
                s1, c1 = "Needed to switch to BT USB while the app is running", TXT
                s2 = "enter: reset (asks first)"
        if s1 is not None:
            lcd(4, y + 2, s1, c1, 52)
        c2 = TXT if btmenu and (self.bt["msg"] or self.bt["status"].get("note")) else DIM
        lcd(4, y + (7 if s1 is None else 13), s2, c2, 52)

    def bar(self, dr, x, y, w, h, frac, col=CUE_COL):
        """a progress bar"""
        dr.rectangle((x, y, x + w - 1, y + h - 1), fill=(40, 40, 52))
        n = int(round(w * min(1.0, max(0.0, frac))))
        if n:
            dr.rectangle((x, y, x + n - 1, y + h - 1), fill=col)

    def deck_line(self, dr, y):
        """the decks' status line of the library and menu footers"""
        for d in self.decks:
            x = 4 + d.idx * 162
            dr.rectangle((x, y + 2, x + 8, y + 10), fill=DECK_COL[d.idx])
            dr.text((x + 2, y + 1), d.name, font=F9B, fill=ACC_TXT)
            t = d.status or (f"{d.eff_bpm():.2f} {d.title}" if d.loaded else "empty")
            while t and dr.textlength(t, font=F9) > 138:
                t = t[:-1]
            dr.text((x + 12, y + 1), t, font=F9, fill=TXT if d.playing else DIM)

    def draw_bt_list(self, dr, scanning):
        """NETMENU-style overlay: scan progress / discovered + paired devices (8-row browser untouched)"""
        b = self.bt
        sc = b["scan"] if scanning else None
        rows = self.bt_scan_rows() if scanning else [("dev", d) for d in b["devs"]]
        if not rows:
            rows = [("back", None)]
        vis, x0, w = 6, 25, 270
        h = 36 + vis * 15 + 28
        y0 = max(1, min(18, (H - h) // 2))
        i = sc["i"] if scanning else b["i"]
        i = min(i, len(rows) - 1)
        top = min(max(0, i - vis + 1), max(0, len(rows) - vis))

        def fit(t, font, maxw):
            while t and dr.textlength(t, font=font) > maxw:
                t = t[:-1]
            return t

        dr.rounded_rectangle((x0, y0, x0 + w, y0 + h), 5, fill=OVER_BG, outline=DECK_COL[0])
        dr.text((x0 + 10, y0 + 3), "BLUETOOTH SCAN" if scanning else "BLUETOOTH DEVICES",
                font=F10B, fill=DECK_COL[0])
        if scanning:
            frac = (1.0 if sc["done"] else min(0.99, (time.monotonic() - sc["t0"]) / BT_SCAN_SEC))
            tag = "done" if sc["done"] else f"{int(frac * 100)}%"
        else:
            frac, tag = 1.0, f"{len(b['devs'])}"
        tw = dr.textlength(tag, font=F9)
        dr.text((x0 + w - 9 - tw, y0 + 4), tag, font=F9, fill=DIM)
        by = y0 + 18
        dr.rectangle((x0 + 10, by, x0 + w - 10, by + 3), fill=(40, 40, 52))
        dr.rectangle((x0 + 10, by, x0 + 10 + int((w - 20) * frac), by + 3),
                     fill=PLAY_COL if not scanning or sc["done"] else CUE_COL)
        for r in range(min(vis, len(rows))):
            what, d = rows[top + r]
            yy = y0 + 28 + r * 15
            if top + r == i:
                dr.rectangle((x0 + 3, yy - 1, x0 + w - 3, yy + 12), fill=SCAN_SEL)
            if what == "dev":
                mark = "\u2713 " if d["connected"] else ("\u2605 " if d["paired"] else "\u00b7 ")
                f = F10B if d["connected"] else F10
                if top + r == i:
                    mw = dr.textlength(mark, font=f) + 1
                    lab = mark + self.mq_fit("bt", (i, d["mac"]), dr, d["name"] or "(no name)", f, w - 108 - mw)
                else:
                    lab = fit(mark + (d["name"] or "(no name)"), f, w - 108)
                mac = d["mac"][-14:]
                dr.text((x0 + 10, yy), lab, font=F10B if d["connected"] else F10,
                        fill=PLAY_COL if d["connected"] else TXT if d["paired"] else DIM)
                mx = x0 + w - 9 - dr.textlength(mac, font=F9)
                if (BT.SPEAKER or "").upper() == d["mac"].upper():     # 0.8.7: the preferred speaker
                    dr.text((mx - 10, yy + 1), "P", font=F9, fill=PLAY_COL)
                dr.text((mx, yy + 1), mac, font=F9, fill=CUE_COL)
            else:
                dr.text((x0 + 10, yy), "Scan again" if what == "again" else "Back", font=F10, fill=TXT)
        yy = y0 + 30 + vis * 15
        msg = b["msg"] or (sc["err"] if sc and sc["err"] else "") or \
              b["status"].get("note") or (f"{len(b['devs'])} devices: enter to use one" if scanning else
                                           "pick a speaker, then Connect")
        dr.text((x0 + 10, yy), fit(msg, F9, w - 20), font=F9, fill=TXT)
        dr.text((x0 + 10, yy + 12), "f/x pick  enter use  c/z con/disc  p prefer",
                font=F9, fill=DIM)

    def draw_help(self, dr):
        """0.3.104: the settings menu's look: header, 8 rows of 16 px with a selection, footer; dot matrix"""
        title, rows = HELP[self.help_i]

        def lcd(x, y, t, col, cols):
            dm_text(dr, x, y, t, cols, col)

        dr.rectangle((0, 0, W - 1, H - 1), fill=BG)
        dr.rectangle((0, 0, W - 1, 14), fill=PANEL)
        lcd(4, 3, title, DECK_COL[0], len(title))
        lcd(10 + len(title) * 6, 3, "Keys", DIM, 4)
        pos = f"{self.help_i + 1}/{len(HELP)}"
        lcd(W - 3 - len(pos) * 6, 3, pos, DIM, len(pos))
        shown, rh, y0, n = 8, 16, 16, len(rows)
        sel = self.help_row
        top = min(max(self.help_top, sel - shown + 1), sel, max(0, n - shown))
        self.help_top = top = max(0, top)
        for r in range(min(shown, n - top)):
            i = top + r
            k, t = rows[i]
            y = y0 + r * rh
            if i == sel:
                dr.rectangle((0, y, W - 1, y + rh - 1), fill=SEL_BG)
            if k:
                lcd(4, y + 3, k, CUE_COL, HELP_KEYS)
            lcd(4 + (HELP_KEYS + 1) * 6, y + 3, t,
                SEL_TXT if i == sel else SUB_TXT if k else DIM, HELP_TEXT)
        if top > 0:
            dr.polygon(((W - 9, y0 + 5), (W - 5, y0 + 1), (W - 1, y0 + 5)), fill=DIM)
        if top + shown < n:
            yb = y0 + shown * rh
            dr.polygon(((W - 9, yb - 6), (W - 5, yb - 2), (W - 1, yb - 6)), fill=DIM)
        y = H - 24
        dr.rectangle((0, y, W - 1, H - 1), fill=PANEL)
        lcd(4, y + 2, "F/X select  Z/C page  ESC back", TXT, 52)
        lcd(4, y + 13, "Pairs like Q / P are deck A / deck B", DIM, 52)

    def draw_lib(self):
        _meta_dl[0] = time.monotonic() + 0.004            # 0.3.51: metadata read budget for this frame
        self.mq_begin()
        img = Image.new("RGB", (W, H), BG)
        dr = FastDraw(img)
        dr.lcd = True                              # 0.3.114: LCD strips, as in the menu
        self.dz = self.cover_last = None
        if DIRTY and HIRES and hd_lib() is not None:
            dr.log = []
        rb_on = self.in_rb()
        if self.net_path is not None:
            rel = f"NAS {self.net['host']}/{self.net['share']}/{self.net_path}".rstrip("/")
        elif rb_on:
            lab = self.usb_mp.get(self.rb, (self.rb, os.path.basename(self.rb or "")))[1]
            r = os.path.relpath(self.dir, self.rb_root)
            rel = "REKORDBOX " + lab + ("" if r == "." else "/" + r.replace(os.sep, "/"))
        elif U.root_of(self.dir, self.usb_mp):
            mp = U.root_of(self.dir, self.usb_mp)
            r = os.path.relpath(self.dir, mp)
            rel = "USB " + self.usb_mp[mp][1] + ("" if r == "." else "/" + r.replace(os.sep, "/"))
        elif self.rec_view:
            rel = REC_LABEL + " (" + str(len(self.rec_map)) + ")"
        else:
            rel = os.path.relpath(self.dir, os.path.dirname(MUSIC))
        def fit(t, font, maxw):
            if dr.textlength(t, font=font) <= maxw:
                return t
            while t and dr.textlength(t + "\u2026", font=font) > maxw:
                t = t[:-1]
            return t + "\u2026"

        dr.rectangle((0, 0, W - 1, 14), fill=PANEL)
        if rb_on:
            dr.rectangle((3, 2, 22, 12), fill=GOOD_C)   # little RB badge
            dr.text((7, 2), "RB", font=F9B, fill=GOOD_TXT)
            dr.text((26, 0), "LIBRARY", font=F12B, fill=GOOD_C)
        else:
            dr.text((4, 0), "LIBRARY", font=F12B, fill=DECK_COL[0])
        relx = 74 if rb_on else 52
        rel = self.mq_fit("head", 0, dr, rel, F10, W - relx - 76)
        dr.text((relx, 1), rel, font=F10, fill=DIM)
        st = (MODES[self.browse_mode] if self.browse_mode else
              "BPM \u2191" if self.sort_bpm else "A-Z")
        dr.text((W - 4 - dr.textlength(st, font=F10), 1), st, font=F10, fill=DIM)
        rows, rh, y0 = 8, 16, 16
        n = len(self.entries)
        if self.sel < self.top:
            self.top = self.sel
        elif self.sel >= self.top + rows:
            self.top = self.sel - rows + 1
        m = self.decks[self.eng.master] if self.decks[self.eng.master].loaded else None
        if self.net_path is not None and n <= 1 and (self.net_busy or self.net_err):
            dr.text((10, 45), fit("Connecting\u2026" if self.net_busy else "NAS: " + self.net_err, F13, W - 20),
                    font=F13, fill=TXT if self.net_busy else BAD_C)
            if self.net_err:
                dr.text((10, 65), "esc > Network to check the settings", font=F11, fill=DIM)
        elif self.net_path is None and self.at_top() and not self.browse_mode and \
                n <= 5 and all(e[1] in ("net", "usb") for e in self.entries):
            y = y0 + n * rh + 6                   # under the NAS / USB rows
            dr.text((10, y), "No music on this device yet.", font=F14B, fill=TXT)
            home = os.path.expanduser("~")
            where = "~" + MUSIC[len(home):] if MUSIC.startswith(home + os.sep) else MUSIC
            for j, t in enumerate(("Copy mp3 / flac / wav / m4a files to",
                                   where, "or plug in a USB drive, or set up a NAS.",
                                   "Speaker: esc > Bluetooth > Bluetooth audio")):
                if y + 20 + j * 13 < H - 36:
                    dr.text((10, y + 19 + j * 13), fit(t, F11, W - 20), font=F11,
                            fill=TXT if t == where else DIM)
        elif not n:
            dr.text((10, 40), "No music in this folder.", font=F14B, fill=TXT)
            if self.at_top():
                dr.text((10, 60), "Copy mp3 / flac / wav / m4a files to", font=F11, fill=DIM)
                dr.text((10, 76), self.mq_fit("music", 0, dr, MUSIC, F12B, W - 20), font=F12B, fill=TXT)
            else:
                dr.text((10, 60), "esc: back to the folder above", font=F11, fill=DIM)
                dr.text((10, 76), self.mq_fit("music", 0, dr, self.dir, F12B, W - 20), font=F12B, fill=DIM)
        mounts = self.usb_mounts()
        for r in range(rows):
            i = self.top + r
            if i >= n:
                break
            name, isdir = self.entries[i]
            y = y0 + r * rh

            def name_fit(t, font, maxw, i=i, name=name):          # 0.3.133: the selected row scrolls
                if i != self.sel:
                    return fit(t, font, maxw)
                return self.mq_fit("row", (self.net_path, self.dir, i, name), dr, t, font, maxw)

            it = self.tag_item(i, mounts)
            tx0 = 4 if it is None else 17              # 0.3.114: room for the check box
            e = self.flat_rows[i] if (self.browse_mode and i < len(self.flat_rows)) else None
            p = e.path if (e is not None and e.source != "NAS") else self.path_of(name)
            if i == self.sel:
                dr.rectangle((0, y, W - 1, y + rh - 1), fill=SEL_BG)
            if isdir == "group":
                dr.rectangle((0, y, W - 1, y + rh - 1), fill=GROUP_BG)
                dr.text((4, y + 2), name_fit(name.upper(), F9B, W - 8), font=F9B, fill=GOOD_C)
                continue
            if isdir == "net":
                lab = f"\u25b8 NAS  {self.net['host']}/{self.net['share']}" if self.net_ready() else \
                    "\u25b8 NAS  (set up: esc > Network)"
                dr.text((4, y), name_fit(lab, F12B, W - 8), font=F12B, fill=LINK_C)
                continue
            if isdir == "usb":
                u = next((x for x in self.usb if x[0] == name), (name, name, "", ""))
                sw = dr.textlength(u[2], font=F10)
                lab = name_fit(f"\u25b8 USB  {u[1]}", F12B, W - 16 - sw)
                dr.text((4, y), lab, font=F12B, fill=GOOD_C)
                dr.text((W - 4 - sw, y + 1), u[2], font=F10, fill=DIM)
                continue
            if isdir == "rec":
                dr.text((4, y), name_fit("\u25b8 " + REC_LABEL, F12B, W - 8), font=F12B, fill=GOOD_C)
                continue
            if it is not None:
                st = self.tag_state(it["key"])
                dr.rectangle((4, y + 3, 12, y + 11), fill=DM_BG,
                             outline=CUE_COL if st == 2 else (110, 120, 150))
                if st:
                    dr.rectangle((6, y + 5, 10, y + 9), fill=CUE_COL if st == 2 else (110, 120, 150))
                if dr.log is not None:
                    dr.log.append(("tick", y, st))
            if isdir:
                dr.text((tx0, y), name_fit("\u25b8 " + name, F12B, W - 4 - tx0), font=F12B, fill=FOLD_C)
                continue
            if self.rec_view and not isdir:
                ri = rec_info(self.rec_map.get(name) or {})
                for d in self.decks:
                    if d.path == p:
                        dr.rectangle((W - 14 - 12 * (1 - d.idx), y + 1, W - 5 - 12 * (1 - d.idx), y + rh - 2),
                                     fill=DECK_COL[d.idx])
                dr.text((tx0, y + 1), name_fit(name, F11, W - 150 - tx0), font=F11, fill=TXT)
                dr.text((W - 146, y + 1), ri[0], font=F10, fill=PLAY_COL if ri[0] == "WAV+MP4" else CUE_COL)
                dr.text((W - 98, y + 1), mmss(ri[1]) if ri[1] else "--:--", font=F11, fill=DIM)
                dr.text((W - 52, y + 1), f"{ri[2]:.0f} MB", font=F10, fill=DIM)
                continue
            meta = (e.title, e.artist, e.bpm, e.seconds) if e and (e.title or e.bpm) else None
            if meta is None:
                meta = track_meta(p, lazy=True)
            waiting = meta is _PENDING
            if waiting:
                meta = None
            fmt = os.path.splitext(p)[1][1:].upper()[:4]
            if fmt:
                dr.text((W - 4 - dr.textlength(fmt, font=F9), y + 2), fmt, font=F9,
                        fill=GOOD_C if fmt in ("WAV", "FLAC", "AIF", "AIFF") else DIM)
            for d in self.decks:
                if d.path == p:
                    dr.rectangle((W - 14 - 12 * (1 - d.idx), y + 1, W - 5 - 12 * (1 - d.idx), y + rh - 2),
                                 fill=DECK_COL[d.idx])
            if self.jobs.cur and self.jobs.cur[0] == p:
                dr.rectangle((0, y + rh - 2, int(W * self.jobs.prog), y + rh - 1), fill=CUE_COL)
            title = meta[0] if meta and meta[0] else (e.label if e else os.path.splitext(name)[0])
            if meta and meta[1]:
                title = f"{title} \u2013 {meta[1]}"
            if meta and meta[2] > 0:
                bpm = meta[2]
                bc = DIM
                if m is not None:
                    tb = m.eff_bpm()
                    if any(abs(bpm * k / tb - 1) < 0.06 for k in (0.5, 1, 2)):
                        bc = PLAY_COL
                dr.text((W - 100, y), f"{bpm:6.2f}", font=F12B, fill=bc)
                dr.text((W - 58, y + 1), mmss(meta[3]) if meta[3] else "--:--", font=F11, fill=DIM)
            elif self.net_path is not None:
                sz = self.net_info.get(name, (0, 0))[0]
                dr.text((W - 100, y + 1), f"{sz / 1e6:5.1f} MB", font=F10, fill=DIM)
            elif waiting:
                dr.text((W - 100, y), "\u2026", font=F12B, fill=DIM)
            elif self.jobs.pending(p):
                dr.text((W - 100, y), "\u2026", font=F12B, fill=CUE_COL)
            else:
                dr.text((W - 100, y), "-", font=F12B, fill=DIM)   # no BPM known, never a false zero
            dr.text((tx0, y + 1), name_fit(title, F11, W - 104 - tx0), font=F11, fill=TXT)
        y = H - 24
        dr.rectangle((0, y, W - 1, H - 1), fill=PANEL)
        self.deck_line(dr, y)
        hcol = DIM
        if self.rec_view:
            hint = "z/c load audio  n rename  esc up"
        elif self.card_copy is not None:
            hint, hcol = self.copy_status(), CUE_COL
        elif self.tags:
            hint, hcol = f"{len(self.tags)} ticked  s copy to card  shift+space clear", CUE_COL
        elif self.net_path is not None or U.root_of(self.dir, mounts):
            hint = "space tick  r/v page  z/c load  b view  tab mix"
        else:
            hint = "z/c load r/v page ok open b view a analyse tab mix"
        c = self.card_copy
        if c is not None and c.total:
            dr.rectangle((0, y + 22, int((W - 1) * min(1.0, c.bytes / c.total)), y + 23), fill=CUE_COL)
            if dr.log is not None:
                dr.log.append(("copybar", int((W - 1) * c.bytes / c.total)))
        dr.text((4, y + 12), hint[:52], font=F9, fill=hcol)
        self.draw_toast(dr)
        if dr.log is None:
            return dr.frame()
        sig, last = (self.look, BG, dr.log), self.lib_last
        if last is not None and last[0] == sig:      # 0.3.71: the same calls as last time: the same picture
            FastDraw.cur = None
            FastDraw.dirty = DirtyFrame(last[1], last[2], last[3], [])
            return last[1]
        fr = dr.frame()
        self.lib_last = (sig, fr, dr.basearr, dr.ov)
        return fr

    lib_last = None

    scroll_key = None
    scroll_names = {}
    clock_keys = [None, None]           # 0.8.3: what the clock lane was last given per deck
    clock_assets_cache = None           # (look, scale, colour) -> (LCD background, glyph tiles), RGB565

    def scroll_titles(self, sc, show):
        """0.8.2: the Wide title line is the scroller's when it overflows its 34 cells, so it moves at
        60 fps; short titles stay with the compositor."""
        marq = getattr(self, "marq", None)
        for d in self.decks:
            names, t0 = marq[d.idx] if marq else (None, 0.0)
            ok = show and names and d.loaded and not d.status                 and names == (d.title.upper(), (d.artist or "").upper())
            k = d.idx
            art, tit = (names[1], names[0]) if names else ("", "")
            line = (art + "  -  " + tit) if art else tit
            cells = self.title_cells(d.idx)            # 0.8.21: shorter on A while recording
            if not ok or len(line) <= cells:
                sc.text(k)
                continue
            key = (art, tit)
            strip = self.scroll_names.get(key)
            if strip is None:
                if len(self.scroll_names) >= 8:
                    self.scroll_names = {}
                a = title_strip(art, ARTIST_C if LIGHT else ART_PINK)     # artist
                b = title_strip("  -  " + tit, HDR_C)              # then the track
                strip = self.scroll_names[key] = np.ascontiguousarray(np.concatenate([a, b], axis=1))
            sc.text(k, strip, 17 * SCALE, (self.WHY[d.idx] + 1) * SCALE, (cells * 6 - 1) * SCALE, t0)

    def clock_assets(self, di):
        """0.8.3: the clock lane's pixels for a deck, cached by (deck, look, scale, colour): the LCD rows
        of the baked Wide background (18 x 100 low-res, rows 66..83) nearest-upscaled by SCALE, and one
        tile per character of "0123456789+-.:% " for each of the four readout colours (SEG_ON, SEG_RED,
        the elapsed grey, the deck colour) — both contiguous uint16 RGB565 for C to stamp directly."""
        key = (di, id(self.bg_wide), SCALE, tuple(DECK_COL[di]), SEG_DM)   # per deck: the crops differ
        ca = self.clock_assets_cache
        if ca is None:
            ca = App.clock_assets_cache = {}
        e = ca.get(key)
        if e is not None:
            return e
        if len(ca) > 8:
            ca.clear()

        def pack(a):
            a = a.astype(np.uint16)
            return ((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)

        s = SCALE
        bg = np.ascontiguousarray(pack(np.repeat(np.repeat(
            self.bg_wide[66:84, tdx(di, 0):tdx(di, 100)], s, 0), s, 1)))
        chars = "0123456789+-.:% "
        t = np.empty((4 * len(chars), 9 * s, 6 * s), np.uint16)
        for ci, col in enumerate((SEG_ON, SEG_RED, (70, 80, 100), DECK_COL[di])):
            for gi, g in enumerate(chars):
                t[ci * len(chars) + gi] = pack(_dm_tile(dm_fold(g), col)[..., :3])
        e = ca[key] = (bg, np.ascontiguousarray(t))
        return e

    def scroll_clocks(self, sc, show):
        """0.8.3: a loaded deck's CDJ clock LCD goes to the clock lane (60 fps) while nothing covers it
        (the frames where twin_text queues the digits for the panel only); else hand the box back.
        fresh (hd_clock_set's v[2]) is sent when the look/colours or the track changed (a new bg/tiles
        identity) and when NativeOut is about to compose the whole frame from scratch (out.first, e.g.
        after its reset()): that pass paints over the lane's box, so C must stamp all of it again.
        Scroller.clock's first-set path calls out.sync() so no compose is in flight when the box is armed."""
        show = show and self.clock_free()
        for d in self.decks:
            di = d.idx
            if not (show and d.loaded):
                sc.clock(di)
                self.clock_keys[di] = None
                continue
            bg, tiles = self.clock_assets(di)
            key = (id(bg), id(tiles), id(d.pcm))          # look, colours and track: C stamps all over
            fresh = self.clock_keys[di] != key or bool(sc.out.first)
            self.clock_keys[di] = key
            run, lp = d.playing or d.preview, d.loop
            t0 = d.vis_t if d.vis is not None else time.monotonic()
            sc.clock(di, (tdx(di, 0), 66, int(fresh)),
                     (d.heard() / SR, d.rate_now if run else 0.0, t0,
                      lp[0] / SR if lp else 0.0, lp[1] / SR if lp else 0.0,
                      d.n / SR, d.tempo, d.eff_bpm()), bg, tiles, (bg, tiles))

    def scroll_lanes(self):
        """0.8.2: the HDMI scroller draws the two full-width waveform lanes at its own 60 fps, while the
        rest of the NATIVE screen is composed at the app's rate. Only the zoomed waves; 0.8.3 adds the
        clock lane for the two CDJ LCDs (scroll_clocks); the overview strips stay with the app."""
        sc = getattr(self.screen, "scroll", None)
        if sc is None:
            return
        show = self.mode == "mix"
        if self.popup is not None or self.quit_ask is not None or self.fxpick is not None                 or self.rec_arm is not None or self.vid.saving:
            show = False                        # a dialog or banner can cover a lane
        if self.toast_msg and time.monotonic() < self.toast_t:
            show = False                        # 0.8.2: the toast would be painted over by the 60 fps lanes
        self.scroll_titles(sc, show)
        self.scroll_clocks(sc, show)
        for d in self.decks:
            k, arr = d.idx, d.zw[self.zoom] if show and d.loaded else None
            if arr is None or arr.dtype != np.uint8 or arr.ndim != 2 or arr.shape[1] != 4                     or not arr.flags.c_contiguous:
                sc.lane(k)
                continue
            if self.scroll_key is not self.wcol_wide:
                self.scroll_key = self.wcol_wide
                self.scroll_rgb = np.ascontiguousarray(np.concatenate(
                    [np.broadcast_to(c, (self.WWH, 1, 3)) for c in self.wcol_wide]), np.uint8)
                self.scroll_cue = np.array(CUE_LIGHT, np.uint8)
            t0 = d.vis_t if d.vis is not None else time.monotonic()
            run, lp = d.playing or d.preview, d.loop
            sc.lane(k, (0, W, W // 2, self.WWY[k], self.WWH, W, len(arr), ZOOMS[self.zoom]),
                    (d.heard() / SR, d.rate_now if run else 0.0, t0, lp[0] / SR if lp else 0.0,
                     lp[1] / SR if lp else 0.0, d.grid0, 60.0 / d.bpm, d.cue / SR),
                    (arr, np.ascontiguousarray(self.wave_bgs_wide[k]), self.scroll_rgb, self.scroll_cue))

    # -- main loop
    def moving(self):
        """0.3.75: something on the screen moves: draw at FPS, else at IDLE_FPS"""
        return (self.mode == "mix" and bool(self.down or self.auto or
                                           any(d.playing or d.preview for d in self.decks))) or \
               self.rec_arm is not None

    def main(self):
        if self.aud_moved:
            self.toast("Speaker+Line Out can't both play: Split cue", 6.0)
        last = time.monotonic()
        due = start = last                           # 0.3.75: when this frame was to start
        cpu0 = time.process_time()
        prev, fast = None, False
        try:
            while self.run:
                t0 = time.monotonic()
                fd = self.fd
                if fd is not None:
                    fd.start()                       # the period column is fd's own perf_counter gap
                if prev is not None:                 # CZDJ_STATS: the frame that just ended
                    self.fps_n[fast] += 1
                    self.fps_s[fast] += t0 - prev
                prev = t0
                if t0 < due - 0.002:                 # a key woke the loop early: the grid restarts here
                    due = t0
                if not self.vid.closing:
                    self.rec.pump()                  # drain the C ring once per UI frame
                if self.rec_arm is not None:
                    self.rec_check(t0)               # UI thread only; no audio-thread work
                if self.rec_end_seen:
                    self.rec_auto_end()              # 0.8.20: a deck played out: auto record end
                if SMOOTH:
                    for d in self.decks:
                        d.vis_step(t0)
                if self.video_play is not None and not self.video_play.alive():
                    self.video_stop()                   # the player exited on its own
                if fd is not None:
                    fd.mark("pre")
                if self.video_play is None:
                    fr = self.draw_lib() if self.mode == "lib" else self.draw_mix()
                    if self.vid.saving or self.popup is not None or self.quit_ask is not None or \
                            self.fxpick is not None or \
                            self.rec_arm is not None or \
                            (self.edit is not None and self.edit[0] == "MixName"):
                        fr = self.overlay_frame(fr)
                    if fd is not None:
                        fd.mark("draw")
                    self.mid_keys()
                    t1 = time.monotonic()
                    self.scroll_lanes()
                    self.scroll_jogs()
                    self.panel_titles()
                    if fd is not None:
                        fd.mark("prep")
                    panel = getattr(self.screen, "panel", self.screen)
                    if isinstance(panel, FbScreen):
                        panel.still = self.mode != "mix"
                    self.screen.show(fr)
                    if fd is not None:
                        fd.mark("show")
                    self.mid_keys()
                else:
                    t1 = time.monotonic()
                self.frame_ms = 0.9 * self.frame_ms + 0.1 * (time.monotonic() - t0) * 1000
                self.show_ms = 0.9 * self.show_ms + 0.1 * (time.monotonic() - t1) * 1000
                fast = self.moving()
                rate = FPS if fast else IDLE_FPS
                now = time.monotonic()
                due = due + 1.0 / rate if rate else now + 0.001    # no cap: only a 1 ms yield
                if rate and due < now + 0.002:       # late: drop the slot (no catch-up), let others run
                    due = now + 0.002
                    self.fps_late += 1
                if fd is not None:
                    fd.mark("keys")                  # everything since show: bookkeeping, ~0
                    poll0 = time.perf_counter()
                keyh = 0.0
                for k, v in self.keys.poll(max(0.001, due - now)):
                    kh0 = time.perf_counter()
                    self.key(k, v)
                    if fd is not None:
                        keyh += time.perf_counter() - kh0
                if fd is not None:
                    fd.mark("keys")                  # the whole poll window (sleep included)
                    fd.add("keyh", keyh * 1000.0)
                    fd.now = time.perf_counter()     # the window above is accounted, not "tail"
                self.ctl.tick(time.monotonic())
                now = time.monotonic()
                self.held(now - last)
                last = now
                self.poll_fetch()
                self.poll_copy()
                if self.mode == "lib" and self.net_path is None and now - self.usb_t > 2.0 and self.at_top():
                    self.usb_scan()
                if self._reselect and not self.net_busy:
                    self.sel = next((i for i, e in enumerate(self.entries) if e[0] == self._reselect), 0)
                    self._reselect = None
                if self.cfg_dirty and now - self.cfg_dirty > 0.5:
                    if not SAVEIDLE or not fast or now - self.cfg_dirty > 10.0:
                        self.save_cfg()
                if self.eng.phones_msg:
                    self.toast(self.eng.phones_msg)
                    self.eng.phones_msg = ""
                if fd is not None:
                    fd.mark("tail")
                if now - self.pf_t > 1.0:
                    self.pf_t = now
                    self.drops.tick("".join(d.name for d in self.decks if d.playing) or "-", self.mode, now)
                    if fd is not None:
                        fd.mark("drops")
                    self.aud_tick(now)
                    if fd is not None:
                        fd.mark("aud")
                    if self.eng.revive():
                        self.toast("Audio restarted", 3.0)
                        self.bt["routed"] = ""              # a new stream: route it again
                        self.aud_due = now + 2.0
                    self.eng.poll_phones()
                    self.usb_note()
                    self.vid_tick()
                    self.reset_check(now)
                    self.fault_check(now)
                    self.bt_keep(now)
                    if self.bt_on or (self.mode == "menu" and self.menu is BTMENU):
                        self.bt_status_start()          # cached; the call itself never blocks
                    if fd is not None:
                        fd.mark("eng")
                    for d in self.decks:
                        if d.loaded:
                            self.prefetch(d)
                            for x in d.hot:
                                if x is not None:
                                    self.prefetch(d, x, 4)
                    if fd is not None:
                        fd.mark("prefetch")
                if fd is not None:
                    fd.end()
                if getattr(self.keys, "quit", False):
                    break
        finally:
            try:
                self.ind_close()
            except Exception:
                pass
            try:
                if self.rec_arm is not None:
                    self.rec_arm_cancel()           # armed but not started: leave no files on quit
                if self.video_play is not None:
                    self.video_stop()               # never leave a player owning the framebuffer
                if not self.vid.closing:
                    self.rec.pump()                  # last bounded drain
                if self.vid.active:
                    self.vid_stop()
                if self.vid.fin is not None:
                    self.vid.fin.join(30)
                if self.vids is not None:
                    self.vids.close()               # 0.8.19: the session encoder goes with the app
                if self.rec.active:
                    self.rec.stop()                  # flush + close WAV on quit / SIGTERM / exception
            except OSError:
                pass
            for d in self.decks:
                self.store_cues(d)
            self.save_cfg()
            self.jobs.run = False
            self.jobs.bulk_stop()
            if self.card_copy is not None:
                self.card_copy.cancel()
                self.card_copy.thread.join(3)        # the part file is removed
            self.drops.gap_max = max(self.drops.gap_max, float(self.eng.m.gap))
            self.drops.write("quit  " + self.drops.summary())
            if not self.eng.test:
                self.bt_unpin()
            if self.spk is not None:
                self.spk.close()
            self.ctl.close()
            self.eng.close()
            self.keys.close()
            self.screen.close()
            sc = getattr(self.screen, "scroll", None)
            if sc is not None and os.environ.get("CZDJ_STATS"):
                print(f"scroll {sc.stats[0]} frames, {sc.stats[1] / max(1, sc.stats[0]) / 1000:.2f} ms each", flush=True)
                print(f"jog {sc.jstats[0]} frames, {sc.jstats[1] / max(1, sc.jstats[0]) / 1000:.2f} ms each", flush=True)
                print(f"panel jog/title {sc.jstats[2]} frames, {sc.jstats[3] / max(1, sc.jstats[2]) / 1000:.3f} ms each", flush=True)
            if os.environ.get("CZDJ_STATS"):
                ages = sorted(getattr(self.keys, "ages", None) or [0.0])
                print(f"keys {len(ages)} age mean {sum(ages) / len(ages) * 1000:.1f} ms  p90 "
                      f"{ages[int(len(ages) * 0.9)] * 1000:.1f}  max {ages[-1] * 1000:.1f}", flush=True)
                print(f"frame {self.frame_ms:.1f} ms (show {self.show_ms:.1f})  audio busy {self.eng.busy * 100:.0f}% worst block {self.eng.worst * 1000:.1f} ms drops [{self.drops.summary()}] late {self.eng.m.late} rt {self.eng.rt} ring {self.eng.ringstats()}  fps busy {self.fps_n[1] / max(1e-9, self.fps_s[1]):.1f} ({self.fps_n[1]}) idle {self.fps_n[0] / max(1e-9, self.fps_s[0]):.1f} ({self.fps_n[0]}) late {self.fps_late} cpu {(time.process_time() - cpu0) / max(1e-9, time.monotonic() - start) * 100:.0f}%", flush=True)


def crash_log():
    """the launcher drops our stderr: tracebacks (main or any thread) and native faults go to <cache>/crash.log"""
    import faulthandler, traceback
    os.makedirs(CACHE, exist_ok=True)
    f = open(os.path.join(CACHE, "crash.log"), "a", buffering=1)
    f.write(time.strftime("\n== %Y-%m-%d %H:%M:%S start v") + VERSION + "\n")
    faulthandler.enable(f)

    def log(kind, t, v, tb):
        f.write(time.strftime("%H:%M:%S ") + kind + "\n" + "".join(traceback.format_exception(t, v, tb)))
    sys.excepthook = lambda t, v, tb: (log("main", t, v, tb), sys.__excepthook__(t, v, tb))
    threading.excepthook = lambda a: log("thread " + str(a.thread.name if a.thread else "?"),
                                         a.exc_type, a.exc_value, a.exc_traceback)
    return f


def mem_report():
    """0.8.32 (CZDJ_MEMDUMP=1, a test aid): entries and bytes of pixels held by each graphics cache"""
    def size(v, seen):
        if id(v) in seen:
            return 0
        seen.add(id(v))
        if isinstance(v, np.ndarray):
            return v.nbytes if v.base is None else size(v.base, seen) if isinstance(v.base, np.ndarray) else v.nbytes
        if isinstance(v, Image.Image):
            return v.size[0] * v.size[1] * len(v.getbands())
        if isinstance(v, (tuple, list)):
            return sum(size(x, seen) for x in v)
        if isinstance(v, dict):
            return sum(size(x, seen) for x in v.values())
        return 0
    seen, out = set(), []
    for name, c in (("DM_CACHE", DM_CACHE), ("DM_TILES", DM_TILES), ("PBTN_CACHE", PBTN_CACHE),
                    ("SEG_CACHE", SEG_CACHE), ("ovc", FastDraw.ovc), ("himasks", getattr(FastDraw, "himasks", {})),
                    ("_LOW", _LOW), ("Skin.hic", Skin.hic), ("Skin.cache", getattr(Skin, "cache", {})),
                    ("JogHi.pl", JogHi.pl), ("JogHi.pb", JogHi.pb), ("JogHi.st", JogHi.st)):
        try:
            out.append("%s %d/%.1fMB" % (name, len(c), size(c, seen) / 1e6))
        except Exception as exc:
            out.append("%s ?%r" % (name, exc))
    return "mem " + "  ".join(out) + "\n"


_PREP_LOCK = threading.Lock()
_PREP_DONE = [-1e9]                  # 0.8.39: when the last preparation finished (monotonic)


def _swapping():
    """0.8.37: pswpin + pswpout + pgmajfault so far (0 off Linux)"""
    try:
        with open("/proc/vmstat") as f:
            return sum(int(ln.split()[1]) for ln in f if ln.startswith(("pswpin ", "pswpout ", "pgmajfault ")))
    except (OSError, ValueError, IndexError):
        return 0


def load_calm(most):
    """0.8.37: in a load thread, never the UI or audio thread: wait (at most `most` s) until a whole
    second passes with little swapping, so two decks loading never stack their memory peaks"""
    if most <= 0 or not sys.platform.startswith("linux"):
        return 0.0
    t0 = time.monotonic()
    last, calm = _swapping(), 0.0
    while time.monotonic() - t0 < most:
        time.sleep(0.25)
        now = _swapping()
        calm = calm + 0.25 if now - last < 25 else 0.0
        last = now
        if calm >= 1.0:
            break
    return time.monotonic() - t0


def settle(app, waited=0.0, most=20.0):
    """0.8.35: stay on the splash until the board stops paging (just after a boot it swaps for a minute,
    and audio started then drops out): wait until swap-ins, swap-outs and major faults stay under about
    100 a second for 2 s, at most `most` seconds in all; a key skips. Returns the seconds waited here."""
    def count():
        try:
            n = 0
            with open("/proc/vmstat") as f:
                for line in f:
                    k, v = line.split()
                    if k in ("pswpin", "pswpout", "pgmajfault"):
                        n += int(v)
            return n
        except (OSError, ValueError):
            return None
    t0, last, calm = time.monotonic(), count(), 0.0
    if last is None:
        return 0.0
    while calm < 2.0 and time.monotonic() - t0 + waited < most:
        time.sleep(0.25)
        try:
            if not os.environ.get("CZDJ_SCRIPT") and list(app.keys.poll(0.0)):
                break
        except Exception:
            pass
        now = count()
        calm = calm + 0.25 if now is not None and now - last < 25 else 0.0
        last = now
    return time.monotonic() - t0


def main():
    sys.setswitchinterval(0.002)
    log = crash_log()
    app = App()
    log.write("jog prewarm %.0f ms\n" % getattr(Skin, "warm_ms", 0))
    app.splash(0.75)
    if HIRES:                                      # 0.3.57: the HDMI 7-segment twins (about 20 ms each on the CM0)
        t0 = time.monotonic()
        for h, cols, chars in ((11, (SEG_ON,), "0123456789+-.% "), (9, (SEG_ON, SEG_RED), "0123456789:- ")):
            for col in cols:
                for c in chars:
                    seg_glyph(c, h, col)
                    seg_glyph(c, h, col, SCALE)
        log.write("seg prewarm %.0f ms\n" % ((time.monotonic() - t0) * 1000))
    t0, nm = time.monotonic(), 0                   # 0.3.51: the saved folder's metadata, before anything plays
    for n, isdir in list(getattr(app, "entries", []))[:200]:
        if isdir is False and time.monotonic() - t0 < 3.0:
            track_meta(app.path_of(n))
            nm += 1
    log.write("meta prewarm %.0f ms (%d)\n" % ((time.monotonic() - t0) * 1000, nm))
    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *a: setattr(app, "run", False))
    app.splash(1.0)
    t0 = time.monotonic()
    if not (os.environ.get("CZDJ_SCRIPT") or os.environ.get("CZDJ_SHOT")):
        time.sleep(1.5)                            # 0.8.30: rest on this version before the mix screen
    if not os.environ.get("CZDJ_SHOT"):
        log.write("settle %.1f s\n" % (settle(app, time.monotonic() - t0)))
    app.main()
    if os.environ.get("CZDJ_MEMDUMP"):
        log.write(mem_report())
    log.write(time.strftime("%H:%M:%S quit\n"))


if __name__ == "__main__":
    main()
