/* Portable core of the ZeroJ panel -> HDMI mirror: geometry, changed-row detection,
   horizontal replication and the framebuffer writes. No ioctl/mmap/Linux headers here:
   the shipped fb_mirror.c and the PC benchmark fb_mirror_bench.c share this code.

   The source is a 16 bpp RGB565 panel (normally 320x170). The destination is a 16 bpp
   HDMI framebuffer (normally 1920x1080). The scaled image is integer-nearest and centred;
   untouched rows (the black bars, and every unchanged source row) are never written. */
#ifndef FB_MIRROR_CORE_H
#define FB_MIRROR_CORE_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

/* Both row-compare variants are available to the benchmark; the shipped program uses only
   one, so silence -Wunused-function for the other. */
#if defined(__GNUC__) || defined(__clang__)
#define MIRROR_UNUSED __attribute__((unused))
#else
#define MIRROR_UNUSED
#endif

typedef struct {
    int sw, sh;             /* source size in pixels */
    int sp;                 /* source stride in pixels (line_length / 2) */
    int dw, dh;             /* destination size in pixels */
    int dp;                 /* destination stride in pixels */
    int scale;              /* integer nearest scale (>= 1) */
    int ow, oh;             /* scaled image size */
    int ox, oy;             /* image origin in the destination (centre crop) */
    uint16_t *base;         /* &dst[oy * dp + ox], computed once, not per frame */
} mirror_plan;

/* Prepare the plan. sp/dp are strides in uint16_t units. Returns -1 if the geometry is
   impossible (nothing is written in that case); 0 on success. */
static int mirror_plan_init(mirror_plan *m, int sw, int sh, int sp,
                            int dw, int dh, int dp, uint16_t *dst) {
    int scale, ow, oh;
    if (sw <= 0 || sh <= 0 || dw <= 0 || dh <= 0 || sp < sw || dp <= 0) return -1;
    scale = dw / sw;
    if (dh / sh < scale) scale = dh / sh;
    if (scale < 1) scale = 1;
    ow = sw * scale;
    oh = sh * scale;
    if (ow > dw || oh > dh || dp < ow || ow <= 0) return -1;
    m->sw = sw; m->sh = sh; m->sp = sp;
    m->dw = dw; m->dh = dh; m->dp = dp;
    m->scale = scale; m->ow = ow; m->oh = oh;
    m->ox = (dw - ow) / 2;
    m->oy = (dh - oh) / 2;
    m->base = dst + (size_t)m->oy * dp + m->ox;
    return 0;
}

/* Exact row comparison. Two variants are exposed so the PC benchmark can measure them:
   libc memcmp (SIMD on most targets) and an explicit 64-bit word compare with early exit.
   memcpy() to locals avoids unaligned/strict-aliasing loads; compilers emit one load. */
static MIRROR_UNUSED int mirror_row_same_memcmp(const uint16_t *a, const uint16_t *b, int n) {
    return memcmp(a, b, (size_t)n * 2) == 0;
}

static MIRROR_UNUSED int mirror_row_same_word64(const uint16_t *a, const uint16_t *b, int n) {
    int words = n >> 2;
    for (int i = 0; i < words; i++) {
        uint64_t x, y;
        memcpy(&x, a + (size_t)i * 4, 8);
        memcpy(&y, b + (size_t)i * 4, 8);
        if (x != y) return 0;
    }
    for (int i = words * 4; i < n; i++)
        if (a[i] != b[i]) return 0;
    return 1;
}

/* Default used by the shipped program. The 64-bit compare wins the PC benchmark by
   exiting on the first differing word (static panel: ~6x faster than memcmp, all rows
   about equal), so it is the shipped choice. Change here (not in the callers) if a
   target's benchmark disagrees. */
static int mirror_row_same(const uint16_t *a, const uint16_t *b, int n) {
    return mirror_row_same_word64(a, b, n);
}

/* Replicate each of n source pixels scale times into row[] (n * scale uint16 entries).
   scale 6 (320x170 -> 1920x1080) is special-cased: one 64-bit store (four copies) plus
   one 32-bit store (two copies) per pixel, with no inner per-copy branch. The generic
   path handles any scale with the same 64/32/16-bit stores. */
static void mirror_expand(uint16_t *row, const uint16_t *src, int n, int scale) {
    unsigned char *o = (unsigned char *)row;
    if (scale == 6) {
        for (int i = 0; i < n; i++) {
            uint16_t v = src[i];
            uint64_t w = (uint64_t)v * 0x0001000100010001ULL;
            uint32_t h = (uint32_t)v * 0x00010001u;
            memcpy(o, &w, 8);
            memcpy(o + 8, &h, 4);
            o += 12;
        }
        return;
    }
    {
        int q = scale >> 2, r = scale & 3;
        for (int i = 0; i < n; i++) {
            uint16_t v = src[i];
            uint64_t w = (uint64_t)v * 0x0001000100010001ULL;
            uint32_t h = (uint32_t)v * 0x00010001u;
            for (int j = 0; j < q; j++) { memcpy(o, &w, 8); o += 8; }
            if (r >= 2) { memcpy(o, &h, 4); o += 4; }
            if (r & 1)  { memcpy(o, &v, 2); o += 2; }
        }
    }
}

typedef int (*mirror_same_fn)(const uint16_t *, const uint16_t *, int);

/* One frame. src is sw x sp, prev is sw x sw (packed), row is at least ow uint16 entries;
   the destination was bound to the plan by mirror_plan_init() (it is dh x dp).
   prev and row are caller-owned scratch (prev must keep the previous source frame).
   Returns the number of changed rows (0 when the panel did not change). `first` forces
   every row to be written. */
static int mirror_frame_ex(const mirror_plan *m, const uint16_t *src, uint16_t *prev,
                           uint16_t *row, mirror_same_fn same, int first) {
    int changed = 0;
    size_t rowbytes = (size_t)m->ow * 2;
    for (int y = 0; y < m->sh; y++) {
        const uint16_t *s = src + (size_t)y * m->sp;
        uint16_t *p = prev + (size_t)y * m->sw;
        if (!first && same(s, p, m->sw)) continue;          /* skip unchanged rows */
        memcpy(p, s, (size_t)m->sw * 2);
        mirror_expand(row, p, m->sw, m->scale);
        uint16_t *d = m->base + (size_t)y * m->scale * m->dp;
        for (int k = 0; k < m->scale; k++)
            memcpy(d + (size_t)k * m->dp, row, rowbytes);
        changed++;
    }
    return changed;
}

static int mirror_frame(const mirror_plan *m, const uint16_t *src, uint16_t *prev,
                        uint16_t *row, int first) {
    return mirror_frame_ex(m, src, prev, row, mirror_row_same, first);
}

#endif /* FB_MIRROR_CORE_H */
