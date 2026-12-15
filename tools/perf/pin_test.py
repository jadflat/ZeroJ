#!/usr/bin/env python3
"""PC proof for 0.8.67's CZDJ_PIN=2 (automatic quiet-core pinning): the /proc/interrupts choosing code on
fixture tables (4 CPUs, 2 CPUs, a malformed one), the role -> core routing it produces (panel-flush never on
the UI's core), the PIN=1 fallback, and that CZDJ_PIN=0 still makes no affinity call at all.

  python tools/perf/pin_test.py

Pixel identity is drawbench's job: python tools/perf/drawbench.py --all and --all --panel, both run with
CZDJ_PIN=2, must say 0 mismatches.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)

BAD = []


def check(name, ok, detail=""):
    print("%-46s %s%s" % (name, "ok" if ok else "FAIL", "" if ok else "  " + str(detail)))
    if not ok:
        BAD.append(name)


def module():
    """the app, imported with CZDJ_PIN=2 (the tables are pure functions, no App needed)"""
    import drawbench as B
    if not os.path.exists(os.path.join(B.STAGE, "app", "czdj.py")):
        B.stage()
    os.environ["CZDJ_PIN"] = "2"
    sys.path.insert(0, os.path.join(B.STAGE, "app"))
    return __import__("czdj")


# a real /proc/interrupts shape: the heading, one count per CPU, then the controller and the device
def table(rows, ncpu=4):
    out = ["%10s" % ("CPU%d" % i) for i in range(ncpu)]
    out = ["           " + "  ".join(out), ""]
    for n, (name, *counts) in enumerate(rows):
        out.append("%3d: " % (n + 1) + "  ".join("%10d" % c for c in counts) +
                   "  GICv2  %d Level  %s" % (30 + n, name))
    out.append("IPI0: " + "  ".join("%10d" % 0 for _ in range(ncpu)) + "  Rescheduling interrupts")
    out.append("ERR: " + "  ".join("%10d" % 0 for _ in range(ncpu)))
    return "\n".join(out) + "\n"


# CPU2 the quietest, CPU0 the noisiest (a UART and the SD card there), CPU3 in between
A = table([("uart-pl011", 9000, 800, 200, 3000), ("mmc0", 7000, 900, 300, 2000),
           ("arch_timer", 100, 100, 100, 100)])
B = table([("uart-pl011", 9090, 802, 202, 3060), ("mmc0", 7070, 910, 302, 2040),
           ("arch_timer", 130, 130, 130, 130)])


def run(mod):
    check("PIN reads 2", mod.PIN == 2, mod.PIN)
    tot = mod.irq_totals(A)
    check("irq_totals: one column per CPU", tot == [16100, 1800, 600, 5100], tot)
    order = mod.quiet_cores(B, A, 4)
    check("quiet_cores: quietest first", order == [2, 1, 3, 0], order)
    check("quiet_cores: a tie keeps the index order", mod.quiet_cores(B, B, 4) == [0, 1, 2, 3],
          mod.quiet_cores(B, B, 4))

    def reader(a, b):
        it = iter([a, b])
        return lambda: next(it)

    plan = mod.pin_choose(reader(A, B), 4, 0.2, lambda s: None)
    check("4 CPUs: UI on the quietest core", plan["ui"] == 2, plan)
    check("4 CPUs: panel-flush off the UI's core", plan["panel"] is not None and plan["panel"] != plan["ui"],
          plan)
    check("4 CPUs: the draw threads off the UI's core",
          plan["jog"] != plan["ui"] and plan["wave"] != plan["ui"], plan)
    check("4 CPUs: every role on a real core",
          all(0 <= plan[r] < 4 for r in ("ui", "hdmi", "jog", "wave", "panel", "job")), plan)

    # two CPUs: the UI one, everything else the other
    a2, b2 = table([("uart-pl011", 500, 40), ("mmc0", 400, 30)], 2), \
        table([("uart-pl011", 560, 41), ("mmc0", 460, 31)], 2)
    p2 = mod.pin_choose(reader(a2, b2), 2, 0.2, lambda s: None)
    check("2 CPUs: UI on the quietest core", p2["ui"] == 1, p2)
    check("2 CPUs: panel-flush the other core", p2["panel"] == 0 and p2["panel"] != p2["ui"], p2)

    # not a table: no headings, no counts, nothing at all, or the read itself failing
    for name, text in (("no heading", "1: 10 20 30 40  GICv2\n"),
                       ("counts not numbers", "  CPU0 CPU1\n  1: a b GICv2\n"),
                       ("empty", ""),
                       ("short columns", "  CPU0 CPU1 CPU2 CPU3\n  1: 1 2 GICv2\n")):
        got = mod.pin_choose(reader(text, text), 4, 0.2, lambda s: None)
        check("%s: the PIN=1 layout" % name, got == mod.PIN_FALLBACK, got)

    def boom():
        raise OSError("no /proc here")
    check("unreadable /proc: the PIN=1 layout",
          mod.pin_choose(boom, 4, 0.2, lambda s: None) == mod.PIN_FALLBACK)
    check("PIN=1 layout is where PIN=1 put them",
          mod.PIN_FALLBACK == {"ui": 0, "hdmi": 1, "jog": 3, "wave": 3, "panel": None, "job": None},
          mod.PIN_FALLBACK)
    check("one CPU: no worker gets another core",
          mod.pin_plan([0])["panel"] is None and mod.pin_plan([0])["ui"] == 0, mod.pin_plan([0]))

    # what each thread would actually be pinned to (the affinity call recorded, not made)
    calls = []
    real = getattr(mod.os, "sched_setaffinity", None)
    mod.os.sched_setaffinity = lambda tid, s: calls.append(sorted(s))
    try:
        for tag, table4 in (("chosen", plan), ("fallback", dict(mod.PIN_FALLBACK))):
            mod._PIN_PLAN[0] = table4
            calls.clear()
            for role, fixed in (("ui", 0), ("hdmi", 1), ("jog", 3), ("wave", 3), ("panel", None),
                                ("job", None)):
                mod.pin_thread_for(role, fixed)
            want = [[table4[r]] for r in ("ui", "hdmi", "jog", "wave", "panel", "job")
                    if table4[r] is not None]
            check("%s: each thread on its role's core" % tag, calls == want, (calls, want))
            if tag == "chosen":
                ui, pf = calls[0][0], calls[4][0]      # the UI's call, then panel-flush's
                check("chosen: panel-flush never on the UI's core", pf != ui, (ui, pf))
        mod.PIN_PLAN = mod._PIN_PLAN[0]
        # PIN=1 keeps its fixed cores whatever the table says
        mod.PIN = 1
        calls.clear()
        for role, fixed in (("ui", 0), ("hdmi", 1), ("jog", 3), ("wave", 3), ("panel", None), ("job", None)):
            mod.pin_thread_for(role, fixed)
        check("PIN=1: the fixed cores, as before", calls == [[0], [1], [3], [3]], calls)
        mod.PIN = 2
        mod._PIN_PLAN[0] = None
    finally:
        if real is not None:
            mod.os.sched_setaffinity = real
        else:
            del mod.os.sched_setaffinity

    # the audio engine's unpin still runs under PIN=2 (a pinned UI's mask is inherited)
    calls.clear()
    mod.os.sched_setaffinity = lambda tid, s: calls.append(sorted(s))
    try:
        mod.unpin_thread(12345)
        mod.unpin_thread(0)                      # "this thread": never that one
        check("unpin_thread: the engine on every core, tid 0 untouched",
              calls == [list(range(os.cpu_count() or 1))], calls)
    finally:
        del mod.os.sched_setaffinity

    # CZDJ_PIN=0: no affinity call anywhere (the default stays a no-op)
    mod.PIN = 0
    calls.clear()
    mod.os.sched_setaffinity = lambda tid, s: calls.append(sorted(s))
    try:
        for role, fixed in (("ui", 0), ("hdmi", 1), ("jog", 3), ("wave", 3), ("panel", None), ("job", None)):
            mod.pin_thread_for(role, fixed)
        mod.unpin_thread()
        check("PIN=0: no affinity syscall at all", calls == [], calls)
    finally:
        del mod.os.sched_setaffinity


def main():
    mod = module()
    run(mod)
    print("\n%d failure(s)" % len(BAD) if BAD else "\nall ok")
    return 1 if BAD else 0


if __name__ == "__main__":
    sys.exit(main())
