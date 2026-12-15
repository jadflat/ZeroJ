"""0.8.73: DM_LITC strips are byte-identical to the old bare-dot loop. Run from stage/app:
   python ../../tools/perf/dmlit_test.py ."""
import sys, time, random
sys.path.insert(0, sys.argv[1])
import numpy as np
import czdj as Z
random.seed(1)
chars = sorted(Z.DM_FONT)
texts = ["SAVE %3d%%  DO NOT CLOSE THE APP" % p for p in range(101)]
texts += ["".join(random.choice(chars) for _ in range(random.randint(1, 40))) for _ in range(300)]
bad = 0
for S in (6, 1, 4):
    Z.SCALE = S
    for want_hi in (True, False):
        for col in ((255, 220, 120), (40, 170, 255)):
            for t in texts:
                cols = len(t) + (len(t) % 3)
                Z.DM_LITC = False; Z.DM_TILES.clear()
                a = Z._dm_strip(t, cols, col, True, None, want_hi)
                Z.DM_LITC = True
                b = Z._dm_strip(t, cols, col, True, None, want_hi)
                if not np.array_equal(a[2], b[2]) or (a[1] is None) != (b[1] is None) or \
                        (a[1] is not None and not (np.array_equal(a[1], b[1]) and a[1].dtype == b[1].dtype)) or \
                        a[2].dtype != b[2].dtype:
                    bad += 1
print("mismatches", bad, "of", 3 * 2 * 2 * len(texts))
Z.SCALE = 6
for litc in (False, True):
    Z.DM_LITC = litc
    Z._dm_strip(texts[0], 31, (255, 220, 120), True, None, True)
    t0 = time.perf_counter()
    for p in range(1, 101):
        Z._dm_strip(texts[p], 31, (255, 220, 120), True, None, True)
    print("DM_LITC", litc, "ms per strip %.2f" % ((time.perf_counter() - t0) * 10))
