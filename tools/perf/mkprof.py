"""Make an instrumented copy of czhdmi.c (tools/perf/_b/prof.c) that times jog_one's steps.
Usage: python tools/perf/mkprof.py [src] [dst]"""
import sys
src = sys.argv[1] if len(sys.argv) > 1 else "src/native/czhdmi.c"
dst = sys.argv[2] if len(sys.argv) > 2 else "tools/perf/_b/prof.c"
t = open(src, newline="").read()

hdr = '''
/* ---- profiling ---- */
#include <windows.h>
static double jnow(void) { static LARGE_INTEGER f; LARGE_INTEGER c; if (!f.QuadPart) QueryPerformanceFrequency(&f); QueryPerformanceCounter(&c); return (double)c.QuadPart / (double)f.QuadPart; }
static double jp[16]; static double jt;
#define JT0() jt = jnow()
#define JT1(i) jp[i] += jnow() - jt
EXPORT void hd_jogprof(double *o) { for (int i = 0; i < 16; i++) o[i] = jp[i]; }
EXPORT void hd_jogprof_reset(void) { for (int i = 0; i < 16; i++) jp[i] = 0; }
'''
t = t.replace("EXPORT int hd_version(void)", hdr + "\nEXPORT int hd_version(void)", 1)

old = '''    memcpy(out, j->pre565[plat], (size_t)n * n * 2);
    memcpy(scratch, j->pre8[plat], (size_t)n * n * 3);
    jog_base565(out, scratch, n, j->s, (float)pa, 0, (float)pa, 0, j->bi, j->brr, j->bth);       /* the mark */
    if (j->loaded) {                                  /* the playhead: 12 degrees ahead, 100 of trail */
        c = jog_window(j->bth, j->nb, (float)pa - 101.f, (float)pa + 13.f, run);
        for (int i = 0; i < c; i++)
            jog_head565(out, scratch, (float)pa, run[i][1], j->bi + run[i][0], j->brr + run[i][0],
                        j->bth + run[i][0]);
    }
    jog_ring(out, scratch, j->ng, j->gi, j->ga, j->garc, lv, col);
    if (j->loaded) {                                  /* the cue dot: under 8 degrees either side */
        c = jog_window(j->bth, j->nb, (float)ca - 10.f, (float)ca + 10.f, run);
        for (int i = 0; i < c; i++)
            jog_finish565(out, scratch, n, run[i][1], j->bi + run[i][0], j->brr + run[i][0], j->bth + run[i][0],
                          1, (float)ca, cuec, 0, j->gi, j->ga, j->garc, lv, col, NULL, 0, 0, 0);
    }
    jog_hub565(d, out, scratch, n, j->hub, j->hw, j->ho);'''
new = '''    JT0(); memcpy(out, j->pre565[plat], (size_t)n * n * 2); JT1(0);
    JT0(); memcpy(scratch, j->pre8[plat], (size_t)n * n * 3); JT1(1);
    JT0(); jog_base565(out, scratch, n, j->s, (float)pa, 0, (float)pa, 0, j->bi, j->brr, j->bth);       /* the mark */
    JT1(2);
    if (j->loaded) {                                  /* the playhead: 12 degrees ahead, 100 of trail */
        JT0();
        c = jog_window(j->bth, j->nb, (float)pa - 101.f, (float)pa + 13.f, run);
        for (int i = 0; i < c; i++)
            jog_head565(out, scratch, (float)pa, run[i][1], j->bi + run[i][0], j->brr + run[i][0],
                        j->bth + run[i][0]);
        JT1(3);
    }
    JT0(); jog_ring(out, scratch, j->ng, j->gi, j->ga, j->garc, lv, col); JT1(4);
    if (j->loaded) {                                  /* the cue dot: under 8 degrees either side */
        JT0();
        c = jog_window(j->bth, j->nb, (float)ca - 10.f, (float)ca + 10.f, run);
        for (int i = 0; i < c; i++)
            jog_finish565(out, scratch, n, run[i][1], j->bi + run[i][0], j->brr + run[i][0], j->bth + run[i][0],
                          1, (float)ca, cuec, 0, j->gi, j->ga, j->garc, lv, col, NULL, 0, 0, 0);
        JT1(5);
    }
    JT0(); jog_hub565(d, out, scratch, n, j->hub, j->hw, j->ho); JT1(6);'''
assert old in t
t = t.replace(old, new, 1)

old2 = '''    for (int Y = 0; Y < n; Y++) {
        uint16_t *o = out + (size_t)Y * n, *l = L + (size_t)Y * n;'''
new2 = '''    JT0();
    for (int Y = 0; Y < n; Y++) {
        uint16_t *o = out + (size_t)Y * n, *l = L + (size_t)Y * n;'''
assert old2 in t
t = t.replace(old2, new2, 1)
old3 = '''    lastn[d & 1] = n;
    lastfb[d & 1] = at;'''
new3 = '''    JT1(7);
    lastn[d & 1] = n;
    lastfb[d & 1] = at;'''
assert old3 in t
t = t.replace(old3, new3, 1)

open(dst, "w", newline="").write(t)
print("wrote", dst)
