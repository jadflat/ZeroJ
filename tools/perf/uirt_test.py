#!/usr/bin/env python3
"""0.8.89 store: UI real-time fail-safe unit test (PC).

Checks the version/hasattr fallback logic of czdj.uirt_guard_ready / uirt_guard_alive
with fake czmix library objects, and on Linux also checks that uirt_demote keeps
SCHED_RESET_ON_FORK. Linux-only scheduler parts are skipped on Windows with a SKIP.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


class FakeLib:
    """0.8.89 store: a fake czmix library exposing chosen version and symbols"""

    def __init__(self, version, *names):
        self.version = version
        for name in names:
            setattr(self, name, object())

    def cmix_version(self):
        return self.version


SYMS = ("cmix_rtg_start", "cmix_rtg_hb", "cmix_rtg_armed", "cmix_rtg_demotes")
ALIVE = ("cmix_rtg_alive",)


def main():
    import drawbench as B
    B.HI[0] = True
    sys.path.insert(0, os.path.join(B.STAGE, "app"))
    mod, app = B._setup("czdj")

    bad = 0

    def check(name, got, want):
        nonlocal bad
        if got != want:
            print("uirt_test: FAIL %s: got %r, want %r" % (name, got, want))
            bad += 1

    # 0.8.89 store: version/hasattr fallback logic with fake lib objects
    check("None lib", mod.uirt_guard_ready(None), False)
    check("v6 complete", mod.uirt_guard_ready(FakeLib(6, *SYMS)), False)
    check("v7 no start", mod.uirt_guard_ready(FakeLib(7, "cmix_rtg_hb", "cmix_rtg_armed", "cmix_rtg_demotes")), False)
    check("v7 missing hb", mod.uirt_guard_ready(FakeLib(7, "cmix_rtg_start", "cmix_rtg_armed", "cmix_rtg_demotes")), False)
    check("v7 complete", mod.uirt_guard_ready(FakeLib(7, *SYMS)), True)
    check("v8 complete no alive", mod.uirt_guard_ready(FakeLib(8, *SYMS)), True)
    check("v8 complete + alive", mod.uirt_guard_ready(FakeLib(8, *(SYMS + ALIVE))), True)
    check("v7 alive missing", mod.uirt_guard_alive(FakeLib(7, *SYMS)), False)
    check("v7 alive attr ignored", mod.uirt_guard_alive(FakeLib(7, *(SYMS + ALIVE))), False)
    check("v8 alive missing", mod.uirt_guard_alive(FakeLib(8, *SYMS)), False)
    check("v8 alive present", mod.uirt_guard_alive(FakeLib(8, *(SYMS + ALIVE))), True)

    class BadVersion:
        def cmix_version(self):
            raise OSError("bad library")

    check("version raises", mod.uirt_guard_ready(BadVersion()), False)
    check("alive version raises", mod.uirt_guard_alive(BadVersion()), False)

    # 0.8.89 store: env switches default off
    check("UISTALL default off", mod.UISTALL, 0)
    os.environ["CZDJ_UISTALL_TEST_JUNK"] = "junk"
    check("env ms junk", mod._env_ms("CZDJ_UISTALL_TEST_JUNK"), 0)
    os.environ["CZDJ_UISTALL_TEST_JUNK"] = "150"
    check("env ms value", mod._env_ms("CZDJ_UISTALL_TEST_JUNK"), 150)
    del os.environ["CZDJ_UISTALL_TEST_JUNK"]

    if sys.platform != "linux":
        print("uirt_test: SKIP Linux-only scheduler/demote checks on %s" % sys.platform)
    else:
        # 0.8.89 store: demote must ask for SCHED_OTHER with RESET_ON_FORK
        seen = []
        real = mod.os.sched_setscheduler

        def fake(tid, policy, param):
            seen.append((tid, policy))

        mod.os.sched_setscheduler = fake
        try:
            mod.App.uirt_demote(123)
        finally:
            mod.os.sched_setscheduler = real
        want_pol = mod.os.SCHED_OTHER | mod.os.SCHED_RESET_ON_FORK
        check("demote tid", seen[0][0] if seen else None, 123)
        check("demote policy", seen[0][1] if seen else None, want_pol)

    if bad:
        print("uirt_test: FAIL: %d checks" % bad)
        return 1
    print("uirt_test: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
