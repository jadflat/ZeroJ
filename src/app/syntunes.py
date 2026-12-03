"""ZeroJ 303 lead tunes: 64-step A/B/C/D phrases (16 steps per page).

Kept separate from the UI so the bank can be auditioned and edited on its own.
Accent and slide indexes are 0-based inside each 16-step phrase.
"""
BASE = dict(cutoff=.62, res=.66, env=.68, decay=.32, accent=.60, slide=.30, gate=.85, wave=0)
MASKS = ("xxxxxxxxxxxxxxxx", "x-xxx-xxx-xxx-xx", "xxxxxxx-xxxxxxx-",
         "x--x--x-x--x--x-", "x-xx-xx-x-xx-xx-", "xxxx-xxx-xxxx-xx",
         "x-xxxx-xx-xxxx-x")


TWEAK = {
    "Solar Flare": {"A": {4: 5, 9: 4, 13: 8}, "B": {4: 14, 9: 11, 13: 1}},
    "Neon Prayer": {"A": {2: 2, 4: 6, 9: 2, 12: 8}, "B": {4: 14, 9: 11, 13: 2}},
    "Acid Sky": {"A": {4: 6, 9: 2, 13: 8}, "B": {4: 14, 9: 10, 13: 1}},
    "Goa Sunrise": {"A": {4: 5, 9: 5, 13: 9}, "B": {4: 15, 9: 11, 13: 5}},
    "Silver Thread": {"A": {2: 4, 6: 10, 9: 2, 13: 8}, "B": {4: 14, 9: 10, 13: 2}},
    "Hyperspace": {"A": {4: 8, 6: 2, 13: 8}, "B": {4: 14, 9: 11, 13: 2}},
    "Electric Rain": {"A": {2: 2, 6: 10, 9: 4, 13: 8}, "B": {4: 14, 9: 9, 13: 1}},
}

MODES = {
    "Solar Flare": (0, 1, 3, 5, 7, 8, 10),      # Phrygian
    "Glass Wire": (0, 1, 3, 5, 6, 8, 10),       # dark / b5
    "Neon Prayer": (0, 1, 3, 5, 7, 8, 10),      # Phrygian
    "Acid Sky": (0, 2, 3, 5, 7, 8, 10),         # minor b6
    "Goa Sunrise": (0, 2, 3, 5, 7, 9, 10),      # Dorian
    "Silver Thread": (0, 2, 3, 5, 7, 9, 10),
    "Electric Rain": (0, 1, 3, 5, 6, 8, 10),    # dark / b5
    "Hyperspace": (0, 2, 3, 5, 7, 9, 10),       # Dorian
    "Razor Line": (0, 1, 3, 5, 7, 8, 11),       # harmonic minor
    "Finale Lead": (0, 2, 3, 5, 7, 8, 10),
    "Liquid Light": (0, 2, 3, 5, 7, 9, 10),
    "Orbit": (0, 2, 3, 5, 7, 9, 10),
    "Night Signal": (0, 1, 3, 5, 7, 8, 10),
}


def _fit(notes, root, mode):
    out = []
    for n in notes:
        rel = n - root
        octv = rel // 12
        pc = rel - octv * 12
        best = min(mode, key=lambda d: (abs(d - pc), d))
        out.append(max(24, min(84, root + octv * 12 + best)))
    return out


def _t(name, a, b, acc_a=(), acc_b=(), slides_a=(), slides_b=(), **sound):
    """A 64-step lead tune: A and B are written phrases; C is a role-specific breakdown,
    D is a different return, so four tunes never share the same four-bar shape."""
    snd = dict(BASE); snd.update(sound)
    snd["decay"] = min(float(snd.get("decay", .32)), .38)   # 140 BPM: do not smear past two steps
    seed = sum((i + 1) * ord(c) for i, c in enumerate(name))
    a, b = list(a), list(b)
    mode = MODES.get(name)
    if mode:
        a = _fit(a, a[0], mode)
        b = _fit(b, a[0], mode)
    tw = TWEAK.get(name, {})
    root_a = a[0]
    for key, arr in (("A", a), ("B", b)):
        for st, deg in tw.get(key, {}).items():
            arr[st] = max(24, min(84, root_a + deg))

    def vary(acc, sd):
        if tuple(acc) == (0, 4, 8, 12):
            return ((0, 3, 7, 11), (0, 5, 9, 13), (0, 2, 7, 12), (0, 6, 9, 14))[sd % 4]
        return tuple(acc)

    aa, ab = vary(acc_a, seed), vary(acc_b, seed + 7)
    if ab == aa:
        ab = tuple(sorted(set(list(aa) + [(aa[-1] + 5) % 16])))
    ma, mb = MASKS[seed % len(MASKS)], MASKS[(seed + 2) % len(MASKS)]
    ga = [1 if ch == "x" else 0 for ch in ma]
    gb = [1 if ch == "x" else 0 for ch in mb]
    clamp = lambda x: max(24, min(84, x))
    role = seed % 5

    # C: breakdown/reduce/transpose/turn/poly -- one role per tune
    if role == 0:
        c = [clamp(x - 5) for x in a]
        cg = [1] * 16
        for i in (3, 7, 11, 15): cg[i] = 0
        ca = [0] * 16; ca[0] = ca[6] = 1
        cs = [0] * 16; cs[7] = cs[15] = 1
    elif role == 1:
        c = [clamp(x + 5) for x in a]
        cg = [1] * 16
        for i in (7, 15): cg[i] = 0
        ca = [0] * 16; ca[0] = ca[8] = 1
        cs = [0] * 16; cs[3] = cs[11] = 1
    elif role == 2:
        c = [clamp(x - 12) for x in a]
        cg = [1, 1, 0, 1, 1, 1, 0, 1, 1, 1, 0, 1, 1, 1, 0, 1]
        ca = [0] * 16; ca[0] = ca[8] = 1
        cs = [0] * 16; cs[5] = cs[13] = 1
    elif role == 3:
        c = a[4:] + a[:4]
        cg = [1] * 16
        for i in (5, 13): cg[i] = 0
        ca = [0] * 16; ca[0] = ca[8] = 1
        cs = [0] * 16; cs[3] = cs[11] = 1
    else:
        c = list(a)
        c[6] = clamp(c[6] + 1)
        c[10] = clamp(c[10] - 1)
        cg = [1] * 16
        ca = [0] * 16; ca[0] = ca[6] = ca[12] = 1
        cs = [0] * 16; cs[7] = 1

    # D: return, answer, lift, reduce or chromatic turnaround
    if role == 0:
        d = list(a); dg = [1] * 16; da = [0] * 16; ds = [0] * 16
        da[0] = da[8] = 1; ds[3] = 1
    elif role == 1:
        d = list(b); dg = [1] * 16; da = [0] * 16; ds = [0] * 16
        da[0] = da[8] = 1; ds[7] = ds[15] = 1
    elif role == 2:
        d = [clamp(x + 5) for x in a]; dg = [1] * 16; da = [0] * 16; ds = [0] * 16
        da[0] = da[8] = 1; ds[5] = ds[13] = 1
    elif role == 3:
        d = list(b); dg = [1] * 16
        for i in (3, 7, 11, 15): dg[i] = 0
        da = [0] * 16; da[0] = da[8] = 1; ds = [0] * 16; ds[5] = 1
    else:
        d = list(a); dg = [1] * 16; da = [0] * 16; ds = [0] * 16
        da[0] = da[8] = 1; ds[3] = ds[11] = 1

    # one cadence per role, never the same root+12/+7/+3/root every tune
    root = d[0]
    if role == 0:
        d[-4:] = [clamp(root), clamp(root + 3), clamp(root + 5), clamp(root + 7)]
    elif role == 1:
        d[-4:] = [clamp(root + 7), clamp(root + 5), clamp(root + 3), clamp(root)]
    elif role == 2:
        d[-4:] = [clamp(root + 12), clamp(root + 7), clamp(root + 3), clamp(root)]
    elif role == 3:
        d[-4:] = [clamp(root), clamp(root + 1), clamp(root + 3), clamp(root + 6)]
    # role 4 keeps the written ending

    gates = ga + gb + cg + dg
    acc = ([int(i in aa) for i in range(16)] + [int(i in ab) for i in range(16)]
           + ca + da)
    sls = ([int(i in slides_a) for i in range(16)] + [int(i in slides_b) for i in range(16)]
           + cs + ds)
    for i in range(64):                       # never waste articulation on a rest
        if not gates[i]:
            acc[i] = 0
            sls[i] = 0
    return {"name": name, "notes": a + b + c + d, "gates": gates, "acc": acc,
            "slides": sls, "sound": snd}
TUNES = (
    _t("Crimson Lead",
       [48, 48, 51, 48, 55, 48, 58, 55, 51, 48, 51, 55, 58, 55, 51, 48],
       [48, 51, 55, 58, 60, 55, 51, 48, 60, 58, 55, 51, 48, 51, 55, 48],
       acc_a=(0, 4, 8, 12), acc_b=(0, 4, 8, 12), slides_a=(3, 11), slides_b=(3, 11)),
    _t("Solar Flare",
       [57, 57, 60, 57, 64, 60, 69, 64, 60, 57, 60, 64, 69, 67, 64, 60],
       [57, 60, 64, 69, 72, 69, 64, 60, 72, 69, 64, 60, 57, 60, 64, 69],
       acc_a=(0, 4, 8, 12), acc_b=(0, 4, 8, 12), slides_a=(3, 7, 11), slides_b=(3, 7, 11),
       cutoff=.70, res=.72, env=.75, decay=.35, accent=.62),
    _t("Glass Wire",
       [50, 50, 53, 50, 57, 53, 62, 57, 53, 50, 53, 57, 62, 60, 57, 53],
       [50, 53, 57, 62, 65, 62, 57, 53, 65, 62, 57, 53, 50, 53, 57, 62],
       acc_a=(0, 6, 8, 14), acc_b=(0, 6, 8, 14), slides_a=(3, 11), slides_b=(3, 11),
       cutoff=.58, res=.60, env=.62, decay=.55, slide=.35),
    _t("Neon Prayer",
       [52, 52, 55, 52, 59, 55, 64, 59, 55, 52, 55, 59, 64, 62, 59, 55],
       [52, 55, 59, 64, 67, 64, 59, 55, 67, 64, 59, 55, 52, 55, 59, 64],
       acc_a=(0, 4, 8, 12), acc_b=(0, 4, 8, 12), slides_a=(3, 7, 11), slides_b=(3, 7, 11),
       cutoff=.68, res=.70, env=.72, decay=.40, accent=.65),
    _t("Acid Sky",
       [60, 60, 63, 60, 67, 63, 72, 67, 63, 60, 63, 67, 72, 70, 67, 63],
       [60, 63, 67, 72, 75, 72, 67, 63, 75, 72, 67, 63, 60, 63, 67, 72],
       acc_a=(0, 4, 8, 12), acc_b=(0, 4, 8, 12), slides_a=(2, 6, 10, 14), slides_b=(2, 6, 10, 14),
       cutoff=.72, res=.82, env=.80, decay=.25, accent=.78, gate=.80),
    _t("Goa Sunrise",
       [69, 69, 72, 69, 76, 72, 81, 76, 72, 69, 72, 76, 81, 79, 76, 72],
       [69, 72, 76, 81, 79, 76, 72, 69, 81, 79, 76, 72, 69, 72, 76, 81],
       acc_a=(0, 4, 8, 12), acc_b=(0, 4, 8, 12), slides_a=(2, 6, 10, 14), slides_b=(2, 6, 10, 14),
       cutoff=.74, res=.66, env=.76, decay=.30, accent=.70, gate=.90),
    _t("Silver Thread",
       [62, 62, 65, 62, 69, 65, 74, 69, 65, 62, 65, 69, 74, 72, 69, 65],
       [62, 65, 69, 74, 77, 74, 69, 65, 77, 74, 69, 65, 62, 65, 69, 74],
       acc_a=(0, 6, 8, 14), acc_b=(0, 6, 8, 14), slides_a=(3, 11), slides_b=(3, 11),
       cutoff=.60, res=.70, env=.70, decay=.50, slide=.40),
    _t("Electric Rain",
       [53, 53, 56, 53, 60, 56, 65, 60, 56, 53, 56, 60, 65, 63, 60, 56],
       [53, 56, 60, 65, 68, 65, 60, 56, 68, 65, 60, 56, 53, 56, 60, 65],
       acc_a=(0, 4, 8, 12), acc_b=(0, 4, 8, 12), slides_a=(2, 10), slides_b=(2, 10),
       cutoff=.55, res=.75, env=.70, decay=.40, wave=1),
    _t("Hyperspace",
       [55, 55, 58, 55, 62, 58, 67, 62, 58, 55, 58, 62, 67, 65, 62, 58],
       [55, 58, 62, 67, 70, 67, 62, 58, 70, 67, 62, 58, 55, 58, 62, 67],
       acc_a=(0, 4, 8, 12), acc_b=(0, 4, 8, 12), slides_a=(3, 7, 11), slides_b=(3, 7, 11),
       cutoff=.65, res=.80, env=.70, decay=.35, accent=.70),
    _t("Mono Voice",
       [48, 51, 55, 58, 60, 58, 55, 51, 48, 51, 55, 58, 60, 63, 67, 72],
       [48, 51, 55, 60, 63, 60, 55, 51, 48, 51, 55, 60, 63, 67, 72, 75],
       acc_a=(0, 4, 8, 12), acc_b=(0, 4, 8, 12), slides_a=(1, 5, 9, 13), slides_b=(1, 5, 9, 13),
       cutoff=.50, res=.55, env=.60, decay=.60, accent=.55, gate=.95),
    _t("Razor Line",
       [64, 64, 67, 64, 71, 67, 76, 71, 67, 64, 67, 71, 76, 74, 71, 67],
       [64, 67, 71, 76, 79, 76, 71, 67, 79, 76, 71, 67, 64, 67, 71, 76],
       acc_a=(0, 1, 8, 9), acc_b=(0, 1, 8, 9), slides_a=(2, 10), slides_b=(2, 10),
       cutoff=.68, res=.80, env=.75, decay=.20, accent=.85, gate=.75, wave=1),
    _t("Liquid Light",
       [57, 60, 64, 67, 69, 67, 64, 60, 57, 60, 64, 67, 72, 69, 67, 64],
       [57, 60, 64, 69, 72, 69, 64, 60, 57, 60, 64, 69, 72, 76, 79, 76],
       acc_a=(0, 8), acc_b=(0, 8), slides_a=(1, 2, 3, 11), slides_b=(1, 2, 3, 11),
       cutoff=.64, res=.60, env=.55, decay=.60, accent=.50, slide=.50, gate=.95),
    _t("Orbit",
       [50, 57, 50, 62, 50, 65, 50, 62, 53, 57, 53, 62, 53, 65, 53, 62],
       [50, 57, 50, 65, 50, 69, 50, 65, 53, 57, 53, 65, 53, 69, 53, 65],
       acc_a=(0, 4, 8, 12), acc_b=(0, 4, 8, 12), slides_a=(3, 7, 11, 15), slides_b=(3, 7, 11, 15),
       cutoff=.58, res=.70, env=.65, decay=.40, accent=.60),
    _t("Night Signal",
       [48, 55, 48, 58, 48, 60, 58, 55, 51, 55, 51, 58, 51, 60, 58, 55],
       [48, 55, 48, 63, 48, 67, 63, 58, 51, 55, 51, 63, 51, 67, 63, 58],
       acc_a=(0, 8), acc_b=(0, 8), slides_a=(2, 6, 10, 14), slides_b=(2, 6, 10, 14),
       cutoff=.52, res=.60, env=.60, decay=.55, accent=.55, gate=.85),
    _t("Transistor Lead",
       [55, 62, 55, 67, 55, 70, 67, 62, 58, 62, 58, 67, 58, 70, 67, 62],
       [55, 62, 55, 70, 55, 74, 70, 67, 58, 62, 58, 70, 58, 74, 70, 67],
       acc_a=(0, 4, 8, 12), acc_b=(0, 4, 8, 12), slides_a=(3, 7, 11, 15), slides_b=(3, 7, 11, 15),
       cutoff=.66, res=.75, env=.70, decay=.35, accent=.65),
    _t("Finale Lead",
       [60, 63, 67, 72, 70, 67, 63, 60, 60, 63, 67, 72, 75, 72, 67, 63],
       [60, 63, 67, 75, 79, 75, 72, 67, 60, 63, 67, 75, 79, 82, 79, 75],
       acc_a=(0, 4, 8, 12), acc_b=(0, 4, 8, 12), slides_a=(3, 7, 11), slides_b=(3, 7, 11),
       cutoff=.70, res=.70, env=.70, decay=.30, accent=.75, gate=.80),
)
