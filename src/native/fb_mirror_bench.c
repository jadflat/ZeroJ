/* Portable PC benchmark / correctness proof for the ZeroJ mirror hot loop.
   No Linux, no framebuffer, no dependencies. Build with the same -O2 as the shipped program:

     zig cc -target x86_64-windows-gnu -O2 -std=gnu99 -Wall -o fb_mirror_bench.exe \
            src/native/fb_mirror_bench.c
     (or: cc -O2 -std=gnu99 -Wall -o fb_mirror_bench src/native/fb_mirror_bench.c)

   It checks the optimized loop against the original per-pixel algorithm (used here as the
   reference) on four synthetic cases, then times 600 frames at three change rates. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "fb_mirror_core.h"

#define SW 320
#define SH 170
#define SP 320
#define DW 1920
#define DH 1080
#define DP 1920
#define FRAMES 600

typedef int (*frame_fn)(const mirror_plan *m, const uint16_t *src, uint16_t *prev,
                        uint16_t *row, uint16_t *dst, int first);

/* The original 0.7.6 algorithm, kept verbatim as the output reference and the "old" timing. */
static int frame_old(const mirror_plan *m, const uint16_t *src, uint16_t *prev,
                     uint16_t *row, uint16_t *dst, int first) {
    int changed = 0;
    for (int y = 0; y < m->sh; y++) {
        uint16_t *p = prev + y * m->sw;
        if (!first && !memcmp(src + y * m->sp, p, (size_t)m->sw * 2)) continue;
        memcpy(p, src + y * m->sp, (size_t)m->sw * 2);
        for (int x = 0; x < m->sw; x++) {
            uint16_t v = p[x], *q = row + x * m->scale;
            for (int k = 0; k < m->scale; k++) q[k] = v;
        }
        for (int k = 0; k < m->scale; k++)
            memcpy(dst + (m->oy + y * m->scale + k) * m->dp + m->ox, row, (size_t)m->ow * 2);
        changed++;
    }
    return changed;
}

static int frame_new_memcmp(const mirror_plan *m, const uint16_t *src, uint16_t *prev,
                            uint16_t *row, uint16_t *dst, int first) {
    (void)dst;
    return mirror_frame_ex(m, src, prev, row, mirror_row_same_memcmp, first);
}

static int frame_new_word64(const mirror_plan *m, const uint16_t *src, uint16_t *prev,
                            uint16_t *row, uint16_t *dst, int first) {
    (void)dst;
    return mirror_frame_ex(m, src, prev, row, mirror_row_same_word64, first);
}

static uint64_t fnv(const uint16_t *buf, size_t pixels) {
    const unsigned char *p = (const unsigned char *)buf;
    uint64_t h = 1469598103934665603ULL;
    for (size_t i = 0; i < pixels * 2; i++) { h ^= p[i]; h *= 1099511628211ULL; }
    return h;
}

static double now_s(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec + (double)t.tv_nsec / 1e9;
}

static double cpu_s(void) {
    return (double)clock() / CLOCKS_PER_SEC;
}

static void pattern(uint16_t *src, int variant) {
    for (int y = 0; y < SH; y++)
        for (int x = 0; x < SW; x++) {
            uint16_t v = variant == 2 ? (uint16_t)((x * 7 + y * 13 + 0xabcd) & 0xffff)
                       : variant == 1 ? (uint16_t)(~((x * 31 + y * 17 + 0x1234) & 0xffff))
                                      : (uint16_t)((x * 31 + y * 17 + 0x1234) & 0xffff);
            src[y * SP + x] = v;
        }
}

static void bars_ok(const uint16_t *dst, const mirror_plan *m) {
    for (int y = 0; y < m->oy; y++)
        for (int x = 0; x < DW; x++)
            if (dst[y * DP + x]) { printf("BAR ERROR top %d,%d\n", x, y); return; }
    for (int y = m->oy + m->oh; y < DH; y++)
        for (int x = 0; x < DW; x++)
            if (dst[y * DP + x]) { printf("BAR ERROR bottom %d,%d\n", x, y); return; }
}

static void verify(const mirror_plan *m, uint16_t *src, uint16_t *prev_a, uint16_t *prev_b,
                   uint16_t *row, uint16_t *dst_a, uint16_t *dst_b, const char *name, int first) {
    int a = mirror_frame(m, src, prev_a, row, first);
    int b = frame_old(m, src, prev_b, row, dst_b, first);
    uint64_t sa = fnv(dst_a, (size_t)DW * DH), sb = fnv(dst_b, (size_t)DW * DH);
    int same = (a == b) && (sa == sb) && !memcmp(dst_a, dst_b, (size_t)DW * DH * 2);
    printf("%-11s changed %3d/%3d  sum %016llx  ref %016llx  %s\n",
           name, a, b, (unsigned long long)sa, (unsigned long long)sb, same ? "PASS" : "FAIL");
    if (!same) exit(2);
}

/* One benchmark run: best wall time of 3 repeats, 600 frames each. */
static void bench(const char *variant, frame_fn fn, const mirror_plan *m, uint16_t *src,
                  uint16_t *prev, uint16_t *row, uint16_t *dst, int duty) {
    double best = 1e30, cpu = 0, cpu_wall = 0;
    long long bytes = 0;
    if (duty < 0) duty = 0;
    if (duty > SH) duty = SH;
    for (int rep = 0; rep < 3; rep++) {
        memset(dst, 0, (size_t)DW * DH * 2);
        memset(prev, 0, (size_t)SW * SH * 2);
        pattern(src, 0);
        fn(m, src, prev, row, dst, 1);              /* prime prev; not timed */
        double t0 = now_s(), c0 = cpu_s();
        for (int f = 0; f < FRAMES; f++) {
            if (duty) {                             /* exactly `duty` rows differ each frame */
                int y0 = (f * duty) % SH;
                for (int k = 0; k < duty; k++) {
                    int y = (y0 + k) % SH;
                    for (int x = 0; x < SW; x++) src[y * SP + x] ^= (uint16_t)(0x5a5a + f);
                }
            }
            fn(m, src, prev, row, dst, 0);
        }
        double wall = now_s() - t0, c = cpu_s() - c0;
        if (wall < best) { best = wall; cpu = c; cpu_wall = wall; bytes = (long long)duty * FRAMES * m->ow * m->scale * 2; }
    }
    double ms = best * 1000.0 / FRAMES;
    double mbps = bytes / best / 1e6;
    double us_cpu = cpu * 1e6 / FRAMES;
    printf("%-15s %-8s %8.4f  %8.2f  %9.2f  %6.2f\n",
           variant, duty == 0 ? "static" : duty == SH ? "all rows" : "8 rows",
           ms, mbps, us_cpu, cpu / cpu_wall);
}

int main(void) {
    uint16_t *src = malloc((size_t)SP * SH * 2);
    uint16_t *prev_a = calloc((size_t)SW * SH, 2), *prev_b = calloc((size_t)SW * SH, 2);
    uint16_t *row = malloc((size_t)DW * 2);
    uint16_t *dst_a = calloc((size_t)DW * DH, 2), *dst_b = calloc((size_t)DW * DH, 2);
    mirror_plan plan;
    if (!src || !prev_a || !prev_b || !row || !dst_a || !dst_b) return 1;
    if (mirror_plan_init(&plan, SW, SH, SP, DW, DH, DP, dst_a) < 0) return 1;

    printf("MIRROR BENCH %dx%d -> %dx%d, scale %d, crop (%d,%d), %d frames\n",
           SW, SH, DW, DH, plan.scale, plan.ox, plan.oy, FRAMES);
    printf("checksum: FNV-1a-64 over all %d x %d RGB565 pixels\n\n", DW, DH);

    printf("VERIFY (optimized loop vs original per-pixel algorithm)\n");
    pattern(src, 0);
    verify(&plan, src, prev_a, prev_b, row, dst_a, dst_b, "first frame", 1);
    verify(&plan, src, prev_a, prev_b, row, dst_a, dst_b, "unchanged", 0);
    for (int x = 0; x < SW; x++) src[77 * SP + x] ^= 0xffff;
    verify(&plan, src, prev_a, prev_b, row, dst_a, dst_b, "one row", 0);
    pattern(src, 2);
    verify(&plan, src, prev_a, prev_b, row, dst_a, dst_b, "full change", 0);
    bars_ok(dst_a, &plan);
    bars_ok(dst_b, &plan);
    puts("");

    printf("BENCH (best of 3; wall clock_gettime, CPU via clock())\n");
    printf("%-15s %-8s %8s  %8s  %9s  %6s\n", "variant", "scenario", "ms/frame", "MB/s", "us CPU/fr", "CPU/wall");
    struct { const char *name; frame_fn fn; } v[] = {
        {"old(memcmp)", frame_old}, {"new(memcmp)", frame_new_memcmp}, {"new(word64)", frame_new_word64}
    };
    int duties[] = {0, 8, SH};
    for (size_t d = 0; d < sizeof duties / sizeof duties[0]; d++)
        for (size_t i = 0; i < sizeof v / sizeof v[0]; i++)
            bench(v[i].name, v[i].fn, &plan, src, prev_a, row, dst_a, duties[d]);

    printf("\nfull-frame writes: %.3f MB/frame -> %.1f MB/s at 60 fps\n",
           (double)SH * plan.ow * plan.scale * 2 / 1e6,
           (double)SH * plan.ow * plan.scale * 2 * 60 / 1e6);
    free(src); free(prev_a); free(prev_b); free(row); free(dst_a); free(dst_b);
    return 0;
}
