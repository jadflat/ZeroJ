# Releasing ZeroJ

## 1. Version

One version, four places (plus the notes):

| Where | What |
|---|---|
| `src/app/czdj.py` | `VERSION = "x.y.z"` (shown in the app and the intro) |
| `control` | `@VERSION@`, filled in by `build_deb.py` |
| `CHANGELOG.md` | the top `## x.y.z` heading |
| `packaging/app-builder.json` | `"version"`: the store manifest must match the `.deb` |
| `tools/check_version.py` | checks the four agree: `python -B tools/check_version.py` |

Bump it for every change that reaches the board, then add the CHANGELOG entry.

## 2. Test

The unit tests import the real app, so they need a stage with `czdj.py` and the
PC build of the native library:

```sh
# stage (example; any folder works)
mkdir -p /tmp/zjtest/bin
cp src/app/*.py /tmp/zjtest/
cp tools/test_bt_adaptor.py /tmp/zjtest/
zig cc -target x86_64-windows-gnu -O2 -shared -s -std=gnu99 \
    -o /tmp/zjtest/bin/djeng.dll src/native/djeng.c
zig cc -target x86_64-windows-gnu -O2 -shared -s -std=gnu99 \
    -o /tmp/zjtest/bin/czmix.dll src/native/czmix.c
zig cc -target x86_64-windows-gnu -O2 -ffast-math -shared -s -std=gnu99 \
    -o /tmp/zjtest/bin/czhdmi.dll src/native/czhdmi.c
python -B /tmp/zjtest/test_bt_adaptor.py
```

On the board, also try the real thing: the opening, the menus, a Bluetooth
speaker on each radio, a track on each deck, headphone cue and recording.

## 3. Build the package

`bin/` holds the aarch64 libraries from the last release; rebuild them only when
the C code changed:

```sh
python -B build_deb.py --zig <path to zig>     # rebuilds bin/ from src/native
python -B build_deb.py                        # Python-only change: reuses bin/
```

It writes `dist/cz-dj_<ver>_arm64.deb`. Inspect it:

```sh
dpkg-deb --info dist/cz-dj_<ver>_arm64.deb
dpkg-deb --contents dist/cz-dj_<ver>_arm64.deb
```

Expect: `/usr/bin/cz-dj`, `/usr/lib/cz-dj/*.py`, `bin/*.so`, `fb_mirror`,
`hvs_mirror`, `copyright`, `README.md`, the desktop entry and icon. Nothing
outside `/usr/bin/cz-dj`, `/usr/lib/cz-dj` and `/usr/share/APPLaunch` (the
store's install-path rule). No services, no setuid, no maintainer scripts.

## 4. Install on the board

```sh
pscp -batch -pw <pw> dist/cz-dj_<ver>_arm64.deb pi@<board>:/home/pi/
plink -batch -ssh -l pi -pw <pw> <board> "sudo dpkg -i /home/pi/cz-dj_<ver>_arm64.deb"
```

To keep an older version in the launcher, it stays as its own copy with its own
desktop entry (the current board keeps 0.8.3 in `/home/pi/zeroj-083`).

## 5. Store

- The store manifest is `packaging/app-builder.json`; check it with
  `python -B tools/check_manifest.py` before submitting.
- `listing/meta.json` is the older listing text; the store manifest uses
  repo-root-relative paths to the icon (square 128..512, 256 recommended) and
  the 320x170 screenshots in `listing/screenshots/`; regenerate them when the
  UI changed.
- Share code: `ZERJ`. Check it is still free right before submitting.
- Publish through the Cardputer Zero AppBuilder flow (`czdev publish --deb`)
  or a metadata PR to the packages repo; record the `.deb` SHA-256.
- Permissions in the listing: network (NAS), external display (HDMI),
  additional hardware (USB/Bluetooth). No microphone or camera.

## 6. Git

```sh
git add -A
git commit -m "ZeroJ <ver>: ..."
git tag v<ver>
git push origin main --tags
```
