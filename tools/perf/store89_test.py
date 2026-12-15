#!/usr/bin/env python3
"""# 0.8.89 store: store-policy checks: remove sound settings item, no password dialog."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
STAGE = os.path.join(ROOT, "stage")
sys.path.insert(0, os.path.join(STAGE, "app"))
sys.path.insert(0, HERE)
import drawbench as db                                  # noqa: E402

mod, _app = db._setup("czdj")
import czdj_launch                                      # noqa: E402

assert "Remove sound settings" in mod.GROUPS["Outputs"]
assert "Remove sound settings" in mod.GROUPS["Bluetooth"]
assert "Remove sound settings" in mod.MENU_HELP
assert "60-cz-dj.conf" in czdj_launch.WP_FILES
assert "61-czdj-btbuf.conf" in czdj_launch.WP_FILES
src = open(os.path.join(ROOT, "src", "app", "czdj.py"), encoding="utf-8").read()
assert "sudo -S" not in src
print("store89_test: OK")
