# R1 — RT / higher priority for the draw threads and the main thread, app-only, via rtkit

Context read: `src/app/czdj.py` (4153-4172 engine rtkit, 7428-7455 player rtkit, 6176 UI_NICE,
17747-17774 ui_boost, 6184-6186 CZDJ_PIN, 6272 hdmi worker, 6491-6527 draw threads),
`src/native/czhdmi.c` (1399-1412 hd_draw_rt, 1436-1452 the frame's sleep/vsync, 738-743 sc_lock),
`src/native/djeng.c` (2247, 2523 djeng_tid). Sources for rtkit: heftig/rtkit mirror of 0.13
(tag v0.13 == Debian bookworm 0.13-5) and gitlab pipewire/rtkit master.

## 1. rtkit's real limits (bookworm 0.13-5; master is nearly the same)

| thing | value | where |
|---|---|---|
| `max_realtime_priority` | **20** (>20 → `-EPERM`) | rtkit-daemon.c:98 `static unsigned max_realtime_priority = 20;` |
| own priority during a request | 21 (`our_realtime_priority`, so a client can never equal the daemon) | :91 |
| policy | `SCHED_RR | SCHED_RESET_ON_FORK`, **always RR, never FIFO** | :158, :751 |
| `min_nice_level` | **-15** (a request for -16..-20 → `-EPERM`) | :101 |
| rttime requirement | client process' RLIMIT_RTTIME **hard** limit must be `<= 200000` µs | :107, verify_process_rttime :592-630 |
| max users / processes per user / threads per user | 2048 / 15 / **25** | :110-116 |
| rate limit | 25 actions per 20 s per uid, then `-EBUSY` | :122, verify_burst :312-329 |
| canary | cheep every 5 s, watchdog 10 s; a miss demotes **all threads it made RT** and refuses new RT requests for 300 s | :137-146, :1625-1628 |
| demote scope | `reset_known()` (its own clients) unless `canary_demote_unknown` (default FALSE) | :1626-1629 |

Consequences for us:
* **Highest usable RT priority is 20.** Current app: engine RR 18 (`czdj.py:4168`), pw-cat RR 15
  (`PLAYER_RT = 15`, `czdj.py:7428`). Draw threads must sit **below 15**, and anywhere `>=1` already
  beats every SCHED_OTHER thread (main, HDMI worker, kswapd, ffmpeg) on the box.
* **FIFO is impossible through rtkit**; `hd_draw_rt()` (czhdmi.c:1402-1411, `SCHED_FIFO` prio 2) can
  therefore only be fixed by an rlimit the store build does not have. Leave it: it fails with EPERM
  and keeps whatever policy we set first.
* `MakeThreadHighPriorityWithPID` = `SCHED_OTHER|RESET_ON_FORK` + `setpriority` (rtkit-daemon.c
  process_set_high_priority, ~:790-840). It **resets an RT thread to SCHED_OTHER**, so never call it
  on a thread we made RT. It does **not** check RLIMIT_RTTIME (only the RT path does).
* The nice path takes `-15` on this board (UI_NICE is -10 today, `czdj.py:6176`).
* The rate limit is real but not close: the draws are created once per screen (`Scroller.__init__`,
  czdj.py:6491/6513/6520/6525). `rt_player` (czdj.py:7431) fires ~1-3 requests per track load.

## 2. Is RT safe for a thread using 65 % CPU?

* RLIMIT_RTTIME is "CPU time a RT task may use **without a blocking syscall**" (man 2 setrlimit;
  kernel counts on-CPU time only, resets when the task blocks). The draw loop blocks every frame in
  `nanosleep()` and/or `FBIO_WAITFORVSYNC` (czhdmi.c:1436-1452), so its longest unblocked run is one
  draw burst (~9-10 ms) — 20x under 200 ms. **Safe.** If it were ever exceeded the kernel sends
  SIGXCPU then SIGKILL, i.e. the app would vanish — worth a one-line log of `MakeThreadRealtime`'s
  result to catch it.
* The real danger is the **RT bandwidth throttle**: `sched_rt_runtime_us/sched_rt_period_us` =
  950000/1000000 by default ("a global limit … 0.05s for SCHED_OTHER", Documentation/scheduler/
  sched-rt-group.rst; enforced per rt_rq/CPU in current kernels). 65 % (jog) + 25 % (wave) on one CPU
  = 90 %, under 95 %; add the 73 % main thread on the same CPU and you cross it → **all RT on that
  CPU freezes for up to 50 ms**, audio included. Hence: RT on the two C threads only.
* Priority inversion exists but is small: the draw threads take `sc_lock`/`jog_lock`
  (czhdmi.c:738-743, 1534-1538) only while copying small descriptor arrays written by
  `hd_scroll_set()`/`hd_jog_set()` on the main thread — µs-sized, non-PI mutexes, so keep the RT
  priority low and those sections short (they already are).
* Starving audio: with draws at RR <= 12 and engine at 18 / player at 15, audio always wins. At RR 18
  they would *time-slice* with the engine (RR quantum 100 ms) — do not use 18.

## 3. The main thread

`nice -10` is already in place (rtkit confirms), so the only free step is -15, worth little: nice only
orders SCHED_OTHER work. RT for the main thread is **not** recommended: 73 % + 65 % RT on one CPU can
cross the 95 % RT budget, and Python page-faults/reclaim while "RT" block that CPU for everything
normal (the app already had exactly that bug: 0.8.19 mlock'd the engine). Let RT belong to the two
small, deterministic C loops.

## 4. Thread ids of the C threads

No C change needed: both C draw loops are **started from Python** (`self.jthread`/`self.thread`,
czdj.py:6491-6527 call the ctypes function), so `threading.get_native_id()` *inside* the target is the
Linux tid. `djeng_tid()` (djeng.c:2247 `syscall(SYS_gettid)`, exported :2523) is only the engine's.
Python names its threads, so `ls /proc/$(pidof czdj)/task/*/comm` shows `jog`, `wave`/`draw`, `hdmi`.

## 5. Ranked plan (all app-only, no system config, no new behaviour)

### 1. rtkit RT (SCHED_RR 10) for the two C draw threads — the actual fix for hd_draw_rt
Expected: removes "woken by vsync but not running" from the draw phase. Tail p95 21-30 ms is where
it should show; +0.5 to +2 fps play-only (**unverified**; if the 1.75x slowdown in slow frames is
frequency/memory bandwidth, RT cannot fix that, only the wake latency).
Risk: low. `sc_lock` inversion (bounded µs), RT budget fine at 90 % on one CPU, priority below
player/engine, canary cannot be starved by prio <= 20 (it runs at 99).

```python
# czdj.py, next to PIN (6184) or as a @staticmethod beside Engine.rtkit (4153)
DRAW_RTPRIO = int(os.environ.get("CZDJ_DRAW_RTPRIO") or 10)   # 0 = off; keep < PLAYER_RT 15 < 18

def rtkit_thread(tid, prio):
    """0.8.66: one thread of this process at SCHED_RR through rtkit (the engine's path). Call it
    from inside the thread, so the tid is valid. False on failure (nothing changes)."""
    if not prio or sys.platform != "linux":
        return False
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_RTTIME, (200000, 200000))   # rtkit insists on a limit
        r = subprocess.run(["busctl", "--system", "call", "org.freedesktop.RealtimeKit1",
                            "/org/freedesktop/RealtimeKit1", "org.freedesktop.RealtimeKit1",
                            "MakeThreadRealtimeWithPID", "ttu", str(os.getpid()), str(tid),
                            str(prio)], capture_output=True, timeout=5)
        return r.returncode == 0
    except (ImportError, OSError, ValueError, subprocess.SubprocessError):
        return False

def draw_rt(fn):
    """the C draw loop, with its thread made RR before it runs (one D-Bus call per thread start)"""
    def run(*a):
        rtkit_thread(threading.get_native_id(), DRAW_RTPRIO)
        return fn(*a)
    run.__name__ = getattr(fn, "__name__", "draw")
    return run
```
then at 6492 / 6513 / 6520 / 6525: `target=draw_rt(jrun)`, `target=draw_rt(mrun)`,
`target=draw_rt(run2)`, `target=draw_rt(L.hd_scroll_run)`.

### 2. Main thread and HDMI worker at nice -15 (one character + one call)
Expected: small; the main thread is SCHED_OTHER and loses to nothing except RT anyway, but -15 also
beats PipeWire's non-RT helper threads and the recorder. Risk: low, no RT budget involved.
```python
UI_NICE = int(os.environ.get("CZDJ_UINICE") or -15)      # 6176; rtkit's MinNiceLevel is -15
# in FbScreen._work (6274) and the panel-flush thread (6135), first line:
Engine.rtkit_high(threading.get_native_id(), -15)        # same body as ui_boost's job()
```
(the existing `ui_boost` fallback already proves `MakeThreadHighPriorityWithPID` works on this board.)

### 3. A/B: CZDJ_PIN=1 together with idea 1
Expected: with the draws on core 3 and the UI on core 0, the RT draws can no longer preempt the main
thread at all, and the 25-40 involuntary switches/s should drop. Risk: low, existing knob.
Measure `CZDJ_PIN=0/1 x CZDJ_DRAW_RTPRIO=0/10` (4 runs, same track, STATS lines).

### 4. Fallback if RT draws ever hurt: rtkit nice -15 on the C draw threads instead
Same wrapper, `rtkit_thread` → `MakeThreadHighPriorityWithPID` ("tti"). Softer (still loses to audio,
wins against everything else that is nice 0), no RT budget, no canary. Lower expected gain.

### 5. Do not do: RT for the main thread / for the whole process
73 % + 65 % RT on one CPU crosses the 95 % budget; the throttle then stalls the audio engine too.

## 6. How to verify on the board (read-only)
```
busctl --system get-property org.freedesktop.RealtimeKit1 /org/freedesktop/RealtimeKit1 \
        org.freedesktop.RealtimeKit1 MaxRealtimePriority      # expect 20, MinNiceLevel -15
chrt -p <tid of jog/wave>                                 # RR 10; ls /proc/$(pidof czdj)/task/*/comm
journalctl -b | grep -i "canary\|rtkit"                   # demotions, -EBUSY bursts
cat /proc/sys/kernel/sched_rt_runtime_us                  # expect 950000
```

## 7. Unverified
* Whether PipeWire's data loop really is at 88-95 on this board. rtkit clamps clients to 20
  (module-rt clamps `rt.prio` to rtkit's `MaxRealtimePriority`, module-rt.c make_realtime), and
  pipewire.service.in sets no `LimitRTPRIO`, so 88-95 can only come from a local rlimit/greater
  MaxRealtimePriority — check with `chrt -p`. It does not change the plan (draws stay <= 12).
* Per-CPU vs global accounting of `sched_rt_runtime_us` on this kernel.
* The actual fps gain (needs the 0.8.66 build on the board).
* Whether a canary false trip has ever demoted the engine on this board (`journalctl` would say).
* rtkit installed at all: Debian bookworm `pipewire-bin` only *Recommends* rtkit, but the app already
  reports "yes (rtkit)" (czdj.py:14381), so it is there; if absent, every call just returns 0 and the
  old behaviour is kept.
