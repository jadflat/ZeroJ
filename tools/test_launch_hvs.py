#!/usr/bin/env python3
"""Offline test for the launcher's HVS-first MIRROR choice.

Runs czdj_launch.py with fake helpers (no board, no systemctl, no HDMI):
  A. hvs_mirror present        -> started with --mirror, fb_mirror never
  B. CZDJ_MIRROR_BIN set       -> only that binary, no HVS
  C. hvs exits 1               -> fb_mirror takes over and HVS is not retried
  D. hvs missing               -> fb_mirror
"""
import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
LAUNCH = os.path.join(os.path.dirname(HERE), "src", "app", "czdj_launch.py")

HELPER = """#!/usr/bin/env python3
import os, sys, time
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write("%s %s\\n" % (os.path.basename(sys.argv[0]), " ".join(sys.argv[1:])))
time.sleep(float(os.environ.get("FAKE_SLEEP", "30")))
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""

APP = """import time
time.sleep(float(__import__("os").environ.get("FAKE_APP_SECS", "6")))
"""

CMD = """#!/usr/bin/env python3
import sys
sys.exit(0)
"""


def write(path, text, mode=0o755):
    with open(path, "w", newline="\n") as f:
        f.write(text)
    os.chmod(path, mode)


def run_case(name, *, hvs=True, hvs_exit=0, hvs_sleep=30, override=None, expect):
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", name)
    d = tempfile.mkdtemp(prefix="launch-" + safe + "-")
    log = os.path.join(d, "helpers.log")
    app = os.path.join(d, "fake_app.py")
    cmd = os.path.join(d, "fake_cmd.py")
    fb = os.path.join(d, "fb_mirror.py")
    hv = os.path.join(d, "hvs_mirror.py")
    write(app, APP)
    write(cmd, CMD)
    write(fb, HELPER)
    if hvs_exit:                                  # only the HVS helper fails, the CPU mirror stays up
        write(hv, HELPER.replace('os.environ.get("FAKE_SLEEP", "30")', str(hvs_sleep))
                        .replace('os.environ.get("FAKE_EXIT", "0")', str(hvs_exit)))
    else:
        write(hv, HELPER)
    cfg = os.path.join(d, "czdj.json")
    with open(cfg, "w") as f:
        json.dump({"hdmi_mode": "MIRROR"}, f)
    env = dict(os.environ,
               FAKE_LOG=log, FAKE_APP_SECS="6",
               CZDJ_CFG=cfg,
               CZDJ_WRAPPER_CMD=cmd,
               CZDJ_WRAPPER_PYTHON=sys.executable,
               CZDJ_WRAPPER_APP=app,
               CZDJ_FB_BIN=fb,
               CZDJ_HVS_BIN=hv if hvs else os.path.join(d, "no-hvs"),
               CZDJ_WP_DIR=os.path.join(d, "wp"),
               CZDJ_LAUNCH_STATE=os.path.join(d, "state.json"),
               CZDJ_LAUNCH_SYS=os.path.join(d, "sys"))
    if override:
        env["CZDJ_MIRROR_BIN"] = override
    os.makedirs(env["CZDJ_WP_DIR"])
    subprocess.run([sys.executable, "-B", LAUNCH], env=env, timeout=20,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    lines = open(log).read().split() if os.path.exists(log) else []
    calls = [ln for ln in open(log).read().splitlines()] if os.path.exists(log) else []
    names = [c.split()[0] for c in calls]
    ok = expect(names, calls)
    print(("PASS " if ok else "FAIL ") + name + "  " + " | ".join(calls))
    return ok


def main():
    results = []
    results.append(run_case(
        "A hvs preferred",
        expect=lambda names, calls: "hvs_mirror.py" in names and "fb_mirror.py" not in names
        and any("--mirror" in c for c in calls if c.startswith("hvs_mirror.py"))))
    d = tempfile.mkdtemp(prefix="launch-B-")
    fake = os.path.join(d, "only_this.py")
    write(fake, HELPER)
    results.append(run_case(
        "B override wins", override=fake,
        expect=lambda names, calls: names and set(names) == {"only_this.py"}))
    results.append(run_case(
        "C hvs exit 1 -> fb", hvs_exit=1, hvs_sleep=0.2,
        expect=lambda names, calls: "hvs_mirror.py" in names and "fb_mirror.py" in names))
    results.append(run_case(
        "D no hvs -> fb", hvs=False,
        expect=lambda names, calls: names and "fb_mirror.py" in names and "hvs_mirror.py" not in names))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
