#!/usr/bin/env python3
"""Check packaging/app-builder.json against the CardputerZero store rules we can
check locally: names, version, summary, categories, screenshots, icon, licence,
author, share code and the seven permission booleans.  Run before publishing."""
import json
import os
import re
import sys

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

CATEGORIES = {
    "System Tools", "Development", "Hardware & IoT", "Security", "Radio & Comms",
    "AI", "Creative & Office", "Media", "Games", "Emulators", "Education",
    "Lifestyle", "Other",
}
PERMISSIONS = {"camera", "microphone", "imu", "network", "additional_hardware",
               "background_service", "external_display"}


def fail(msg):
    print("FAIL:", msg)
    return 1


def resolve_store_path(p):
    """Resolve a store asset path relative to the repository root."""
    return os.path.join(ROOT, p)


def main():
    path = os.path.join(ROOT, "packaging", "app-builder.json")
    if not os.path.exists(path):
        print("FAIL: packaging/app-builder.json not found")
        return 1
    d = json.load(open(path, encoding="utf-8"))
    s = d.get("store") or {}
    bad = 0

    if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]+", d.get("package_name", "")):
        bad += fail("package_name is not a Debian name")
    if not re.fullmatch(r"[0-9][0-9A-Za-z.~+-]*", d.get("version", "")):
        bad += fail("version is not a sane upstream version")
    if not d.get("app_name"):
        bad += fail("app_name missing")
    if len(s.get("summary", "")) > 80 or not s.get("summary"):
        bad += fail("summary must be 1..80 characters")

    cats = s.get("categories") or []
    if not (1 <= len(cats) <= 2) or any(c not in CATEGORIES for c in cats):
        bad += fail("categories: one or two of " + ", ".join(sorted(CATEGORIES)))

    shots = s.get("screenshots") or []
    if not (1 <= len(shots) <= 6):
        bad += fail("need 1..6 screenshots")
    for p in shots:
        f = resolve_store_path(p)
        if not os.path.exists(f):
            bad += fail("missing screenshot " + p)
        else:
            try:
                w, h = Image.open(f).size
                if (w, h) != (320, 170):
                    bad += fail("screenshot not 320x170 (got %dx%d): %s" % (w, h, p))
            except Exception as e:
                bad += fail("cannot read screenshot %s: %s" % (p, e))

    icon_rel = s.get("icon", "")
    icon_path = resolve_store_path(icon_rel)
    if not os.path.exists(icon_path):
        bad += fail("missing icon " + str(icon_rel))
    else:
        try:
            w, h = Image.open(icon_path).size
            if w != h or not (128 <= w <= 512):
                bad += fail("icon must be square 128..512 (got %dx%d)" % (w, h))
        except Exception as e:
            bad += fail("cannot read icon %s: %s" % (icon_rel, e))

    lid = r"[A-Za-z0-9.+-]+"                      # an SPDX id, or an expression: "MIT AND GPL-2.0-or-later"
    if not re.fullmatch(rf"{lid}( (AND|OR) {lid})*", s.get("license", "")):
        bad += fail("license must be an SPDX identifier or expression")
    author = s.get("author") or {}
    if not author.get("display_name") or not author.get("github"):
        bad += fail("author.display_name and author.github are required")
    if not re.fullmatch(r"[A-Za-z0-9]{4}", s.get("share_code", "")):
        bad += fail("share_code must be four letters/digits")

    perms = s.get("permissions") or {}
    if set(perms) != PERMISSIONS:
        bad += fail("permissions must be exactly: " + ", ".join(sorted(PERMISSIONS)))
    elif any(not isinstance(v, bool) for v in perms.values()):
        bad += fail("permission values must be booleans")

    if bad:
        print("%d problem(s)" % bad)
        return 1
    # OK summary
    icon_w = Image.open(icon_path).size[0]
    print("manifest OK: %s %s, %d screenshots, %dx%d icon, share %s" % (
        d["package_name"], d["version"], len(shots),
        icon_w, icon_w, s["share_code"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())