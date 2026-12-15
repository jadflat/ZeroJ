/* tools/perf/enc_half_bench.c -- one half-size grab of a 1920x1080 framebuffer (960x540 out), timed.
   Build three ways, all from this file:
     -DREF                       the loop fbenc had before (memcpy every other row, then scalar avg2)
     (nothing extra)             the new grab_half, scalar path (targets without NEON)
     -DCZ_ENC_NEON_EMU -I ...    the new grab_half, vector path (NEON calls emulated in plain C on a PC)
   usage: enc_half_bench [frames] -> "us_per_frame=<median> checksum=<hex>" */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "enc_half.h"

#define W 960
#define H 540

#ifdef REF
static void grab(const uint8_t *fb, size_t stride, int w, int h, uint16_t *pic)
{
    uint16_t *row = malloc((size_t)w * 4);
    for (int y = 0; y < h; y++) {
        memcpy(row, fb + (size_t)(2 * y) * stride, (size_t)w * 4);
        uint16_t *o = pic + (size_t)y * w;
        for (int x = 0; x < w; x++) o[x] = avg2(row[2 * x], row[2 * x + 1]);
    }
    free(row);
}
#else
static void grab(const uint8_t *fb, size_t stride, int w, int h, uint16_t *pic) { grab_half(fb, stride, w, h, pic); }
#endif

static int cmpd(const void *a, const void *b)
{
    double x = *(const double *)a, y = *(const double *)b;
    return x < y ? -1 : x > y;
}

int main(int argc, char **argv)
{
    int frames = argc > 1 ? atoi(argv[1]) : 300, reps = 15;
    size_t stride = (size_t)W * 4;                       /* fbenc: line_length of a 1920-wide RGB565 plane */
    uint8_t *fb = malloc(stride * 2 * H);
    uint16_t *pic = malloc((size_t)W * H * 2);
    unsigned long long st = 12345;
    for (size_t i = 0; i < stride * 2 * H; i++) { st = st * 6364136223846793005ULL + 1; fb[i] = (uint8_t)(st >> 33); }
    double *t = malloc(sizeof(double) * reps);
    for (int r = 0; r < reps; r++) {
        clock_t c0 = clock();
        for (int k = 0; k < frames; k++) grab(fb, stride, W, H, pic);
        t[r] = (double)(clock() - c0) / CLOCKS_PER_SEC / frames * 1e6;
    }
    qsort(t, reps, sizeof *t, cmpd);
    unsigned long long h = 1469598103934665603ULL;
    for (size_t i = 0; i < (size_t)W * H * 2; i++) { h ^= ((uint8_t *)pic)[i]; h *= 1099511628211ULL; }
    printf("us_per_frame=%.1f checksum=%016llx\n", t[reps / 2], h);
    return 0;
}
