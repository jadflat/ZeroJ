/* tools/perf/enc_half_test.c -- the fbenc half-size grab against the scalar loop it replaces.
   On a PC: build with -DCZ_ENC_NEON_EMU -I tools/perf -I src/native, which turns the kernel's NEON calls into
   plain C (enc_neon_emu.h) and runs the very same kernel source fbenc.c uses. For aarch64 it builds with the real
   <arm_neon.h> and no emulation (proof that the same call sites type-check against the real intrinsics).
   usage: enc_half_test [cases]   -> prints "cases=.. pixels=.. mismatch=0" */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "enc_half.h"

/* the loop fbenc.c had before: every other row copied into a row buffer, then pixel pairs averaged one by one */
static void ref_grab(const uint8_t *fb, size_t stride, int w, int h, uint16_t *pic)
{
    uint16_t *row = malloc((size_t)w * 4);
    for (int y = 0; y < h; y++) {
        memcpy(row, fb + (size_t)(2 * y) * stride, (size_t)w * 4);
        uint16_t *o = pic + (size_t)y * w;
        for (int x = 0; x < w; x++) o[x] = avg2(row[2 * x], row[2 * x + 1]);
    }
    free(row);
}

static unsigned long long st = 0x123456789abcdefULL;
static unsigned rnd(void)
{
    st ^= st >> 12; st ^= st << 25; st ^= st >> 27;                 /* xorshift64*: good low bits too */
    return (unsigned)((st * 2685821657736338717ULL) >> 32);
}

int main(int argc, char **argv)
{
    long cases = argc > 1 ? atol(argv[1]) : 3000, bad = 0, pixels = 0;
    static const int odd[] = { 1, 2, 3, 5, 7, 9, 15, 17, 31, 33, 63, 65, 127, 129, 255, 257, 479, 480, 481,
                               959, 960, 961, 1920 };
    for (long t = 0; t < cases; t++) {
        int w, h;
        if (t < (long)(sizeof odd / sizeof odd[0]) * 2) {          /* every width twice, with two heights */
            w = odd[t / 2];
            h = 1 + (int)(t % 3);
        } else {
            w = 1 + (int)(rnd() % 600);
            h = 1 + (int)(rnd() % 7);
        }
        int off = (int)(rnd() % 4) * 2;                             /* 0,2,4,6: aligned and half-aligned rows */
        size_t stride = (size_t)w * 4 + (size_t)(rnd() % 3) * 2;    /* padded rows, as the driver may give them */
        size_t n = stride * (size_t)(2 * h) + (size_t)off + 32;
        uint8_t *fb = malloc(n);
        for (size_t i = 0; i < n; i++) fb[i] = (uint8_t)rnd();
        if (t % 5 == 0) {                                           /* the bits avg2 rounds: 11, 5 and 0 */
            static const unsigned p[] = { 0xffff, 0x0800, 0x0821, 0x07ff, 0xf7de, 0x1234, 0xffef };
            unsigned v = p[(t / 5) % (sizeof p / sizeof p[0])];
            for (size_t i = 0; i + 1 < n; i += 2) { fb[i] = (uint8_t)v; fb[i + 1] = (uint8_t)(v >> 8); }
        }
        uint16_t *a = malloc((size_t)w * h * 2 + 32), *b = malloc((size_t)w * h * 2 + 32);
        memset(a, 0xaa, (size_t)w * h * 2 + 32);                    /* sentinels: nothing outside w*h may be written */
        memset(b, 0xaa, (size_t)w * h * 2 + 32);
        ref_grab(fb + off, stride, w, h, a);
        grab_half(fb + off, stride, w, h, b);
        for (long i = 0; i < (long)w * h; i++)
            if (a[i] != b[i]) {
                if (!bad) printf("first: case %ld w=%d h=%d off=%d stride=%zu at %ld: %04x != %04x\n",
                                 t, w, h, off, stride, i, a[i], b[i]);
                bad++;
            }
        if (memcmp(a + (size_t)w * h, b + (size_t)w * h, 32)) bad++;   /* the guard bytes past the picture */
        pixels += (long)w * h;
        free(fb); free(a); free(b);
    }
    printf("cases=%ld pixels=%ld mismatch=%ld\n", cases, pixels, bad);
    return bad != 0;
}
