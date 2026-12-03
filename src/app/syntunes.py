"""ZeroJ 303 lead tunes: written 32-step A/B phrases (A = 16 steps, B = 16 steps).

Kept separate from the UI so the bank can be auditioned and edited on its own.
Accent and slide indexes are 0-based inside each 16-step phrase.
"""
BASE = dict(cutoff=.62, res=.66, env=.68, decay=.45, accent=.60, slide=.30, gate=.85, wave=0)
MASKS = ("xxxxxxxxxxxxxxxx", "x-xxx-xxx-xxx-xx", "xxxxxxx-xxxxxxx-",
         "x--x--x-x--x--x-", "x-xx-xx-x-xx-xx-", "xxxx-xxx-xxxx-xx",
         "x-xxxx-xx-xxxx-x")


def _t(name, a, b, acc_a=(), acc_b=(), slides_a=(), slides_b=(), **sound):
    """A 64-step lead tune: A and B are written phrases; C is the breakdown, D the return/fill."""
    snd = dict(BASE); snd.update(sound)
    seed = sum((i + 1) * ord(c) for i, c in enumerate(name))
    # 0.8.0 round 1: never leave the same four-downbeat accent map on every tune.
    def vary(acc):
        if tuple(acc) == (0, 4, 8, 12):
            return ((0, 3, 7, 11), (0, 5, 9, 13), (0, 2, 7, 12), (0, 6, 9, 14))[seed % 4]
        return tuple(acc)
    aa, ab = vary(acc_a), vary(acc_b)
    ma, mb = MASKS[seed % len(MASKS)], MASKS[(seed + 2) % len(MASKS)]
    ga = [1 if ch == "x" else 0 for ch in ma]
    gb = [1 if ch == "x" else 0 for ch in mb]
    c = [max(24, x - 5) for x in a]
    cg = [1] * 16
    for i in (3, 7, 11, 15):
        cg[i] = 0
    ca = [0] * 16; ca[0] = ca[6] = 1
    cs = [0] * 16; cs[7] = cs[15] = 1
    d = list(b)
    root = b[0]
    d[-4:] = [max(24, min(84, x)) for x in (root + 12, root + 7, root + 3, root)]
    da = [0] * 16
    for i in (0, 4, 8, 12):
        da[i] = 1
    ds = [0] * 16; ds[3] = ds[11] = 1
    return {
        "name": name,
        "notes": list(a) + list(b) + c + d,
        "gates": ga + gb + cg + [1] * 16,
        "acc": [int(i in aa) for i in range(16)] + [int(i in ab) for i in range(16)]
                + ca + da,
        "slides": [int(i in slides_a) for i in range(16)] + [int(i in slides_b) for i in range(16)]
                   + cs + ds,
        "sound": snd,
    }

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
