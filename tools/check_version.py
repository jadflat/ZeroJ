"""Check that the version is the same everywhere it is written.

    python -B tools/check_version.py

Reads src/app/czdj.py (VERSION), CHANGELOG.md (its top heading), control
(@VERSION@ is filled by build_deb.py) and packaging/app-builder.json (the
store manifest). Exits 1 on a mismatch.
"""
import os, re, sys

H = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(path):
    with open(os.path.join(H, path), encoding="utf-8") as f:
        return f.read()


def main():
    app = re.search(r'^VERSION = "([0-9]+(?:\.[0-9]+)*)"', read("src/app/czdj.py"), re.M)
    log = re.search(r"^## ([0-9]+(?:\.[0-9]+)*)", read("CHANGELOG.md"), re.M)
    ctl = read("control")
    ver, top = (app.group(1) if app else None), (log.group(1) if log else None)
    store = re.search(r'^\s*"version":\s*"([0-9]+(?:\.[0-9]+)*)"', read("packaging/app-builder.json"), re.M)
    bad = []
    if not ver:
        bad.append('no VERSION = "x.y.z" in src/app/czdj.py')
    if top != ver:
        bad.append(f"CHANGELOG.md starts at {top}, the app says {ver}")
    if "@VERSION@" not in ctl:
        bad.append("control has no @VERSION@ placeholder")
    if not store or store.group(1) != ver:
        bad.append(f"packaging/app-builder.json says {store.group(1) if store else 'nothing'}, the app says {ver}")
    if bad:
        print("FAIL version check")
        for b in bad:
            print("  ", b)
        return 1
    print(f"OK version {ver}: app, CHANGELOG, control and the store manifest")
    return 0


if __name__ == "__main__":
    sys.exit(main())
