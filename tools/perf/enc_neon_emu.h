/* PC stand-ins for the handful of NEON intrinsics enc_half.h uses, so tools/perf can run that kernel on x86 and
   compare it with avg2 pixel by pixel. Not for the board: the real <arm_neon.h> is used there. */
#ifndef ENC_NEON_EMU_H
#define ENC_NEON_EMU_H

#include <stdint.h>
#include <string.h>

typedef struct { uint16_t v[8]; } uint16x8_t;
typedef struct { uint16x8_t val[2]; } uint16x8x2_t;

static inline uint16x8_t vdupq_n_u16(uint16_t x)
{
    uint16x8_t r;
    for (int i = 0; i < 8; i++) r.v[i] = x;
    return r;
}

static inline uint16x8_t vandq_u16(uint16x8_t a, uint16x8_t b)
{
    uint16x8_t r;
    for (int i = 0; i < 8; i++) r.v[i] = (uint16_t)(a.v[i] & b.v[i]);
    return r;
}

static inline uint16x8_t vaddq_u16(uint16x8_t a, uint16x8_t b)
{
    uint16x8_t r;
    for (int i = 0; i < 8; i++) r.v[i] = (uint16_t)(a.v[i] + b.v[i]);
    return r;
}

static inline uint16x8_t vshrq_n_u16(uint16x8_t a, int n)
{
    uint16x8_t r;
    for (int i = 0; i < 8; i++) r.v[i] = (uint16_t)(a.v[i] >> n);
    return r;
}

/* the de-interleaving load: v.val[0] = even elements, v.val[1] = the odd ones */
static inline uint16x8x2_t vld2q_u16(const uint16_t *p)
{
    uint16_t t[16];
    uint16x8x2_t r;
    memcpy(t, p, sizeof t);
    for (int i = 0; i < 8; i++) { r.val[0].v[i] = t[2 * i]; r.val[1].v[i] = t[2 * i + 1]; }
    return r;
}

static inline void vst1q_u16(uint16_t *p, uint16x8_t a)
{
    memcpy(p, a.v, sizeof a.v);
}

#endif
