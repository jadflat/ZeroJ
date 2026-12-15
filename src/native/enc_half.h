/* the framebuffer half-size grab, in its own header so tools/perf can compile the very same kernel on a PC
   (with CZ_ENC_NEON_EMU the NEON calls below become plain C, which lets the test compare them with avg2) */
#ifndef ENC_HALF_H
#define ENC_HALF_H

#include <stddef.h>
#include <stdint.h>

#if defined(CZ_ENC_NEON_EMU)
#include "enc_neon_emu.h"
#elif defined(__aarch64__)
#include <arm_neon.h>
#endif

static inline uint16_t avg2(uint16_t a, uint16_t b)
{
    return (uint16_t)(((a & 0xf7de) >> 1) + ((b & 0xf7de) >> 1) + (a & b & 0x0821));
}

/* every other framebuffer row (fb, stride bytes apart), pixel pairs averaged into w*h RGB565:
   pic[y*w + x] = avg2(s[2x], s[2x+1]). Reads the framebuffer once, straight into the vector registers; the
   result is the same byte for byte as the scalar loop, eight pixels at a time on aarch64. The row's first
   pictures are done one by one until the wide load sits on a 16-byte boundary (0-3 of them), and a row whose
   pixel pairs are not 4-byte aligned is done wholly by the scalar loop: the wide loads never read across a
   pair. */
/* 0.8.71: the framebuffer is write-combined (uncached): NEON structure loads straight from it ran at ~34 ms a
   frame on the board, plain 32-byte ldp q pairs copying the row into cached memory first at ~9.7 ms
   (tools/perf/fbrd.c). The halving then reads the cached copy: the same pixels, so the same picture byte for
   byte. Only on real aarch64, for 16-byte aligned rows that fit the buffer; anything else reads as before. */
#if defined(__aarch64__) && !defined(CZ_ENC_NEON_EMU)
#define ENC_ROWBUF 4096                                  /* bytes: a 1920-pixel framebuffer row is 3840 */
static uint8_t enc_rowbuf[ENC_ROWBUF] __attribute__((aligned(64)));

static inline const uint16_t *enc_row_copy(const uint8_t *src, size_t n)
{
    size_t i = 0;
    for (; i + 64 <= n; i += 64)
        __asm__ volatile("ldp q0, q1, [%0]\n\tldp q2, q3, [%0, #32]\n\t"
                         "stp q0, q1, [%1]\n\tstp q2, q3, [%1, #32]"
                         :: "r"(src + i), "r"(enc_rowbuf + i) : "v0", "v1", "v2", "v3", "memory");
    for (; i < n; i++) enc_rowbuf[i] = src[i];
    return (const uint16_t *)enc_rowbuf;
}
#endif

static inline void grab_half(const uint8_t *fb, size_t stride, int w, int h, uint16_t *pic)
{
    for (int y = 0; y < h; y++, fb += 2 * stride) {
        const uint16_t *s = (const uint16_t *)fb;
#if defined(__aarch64__) && !defined(CZ_ENC_NEON_EMU)
        if (!((uintptr_t)fb & 15) && (size_t)w * 4 <= ENC_ROWBUF)
            s = enc_row_copy(fb, (size_t)w * 4);
#endif
        uint16_t *o = pic + (size_t)y * w;
        int x = 0;
#if defined(__aarch64__) || defined(CZ_ENC_NEON_EMU)
        if (!((uintptr_t)s & 3)) {                       /* pairs on a 4-byte boundary */
            const uint16x8_t m = vdupq_n_u16(0xf7de), low = vdupq_n_u16(0x0821);
            int head = (int)((16 - ((uintptr_t)s & 15)) & 15) / 4;
            if (head > w) head = w;
            for (; x < head; x++) o[x] = avg2(s[2 * x], s[2 * x + 1]);
            for (; x + 8 <= w; x += 8) {                 /* 32 bytes in (16-byte aligned), 16 bytes out */
                uint16x8x2_t v = vld2q_u16(s + 2 * x);
                uint16x8_t a = v.val[0], b = v.val[1];
                vst1q_u16(o + x, vaddq_u16(vaddq_u16(vshrq_n_u16(vandq_u16(a, m), 1),
                                                      vshrq_n_u16(vandq_u16(b, m), 1)),
                                           vandq_u16(vandq_u16(a, b), low)));
            }
        }
#endif
        for (; x < w; x++) o[x] = avg2(s[2 * x], s[2 * x + 1]);
    }
}

#endif
