/* 0.3.57 native HDMI (NATIVE 1080): ZeroJ draws its 320x170 frame as usual; the text and the 7-segment
   numbers are kept aside as full-resolution overlays. This library scales the text-free low-res base by s
   (nearest) into the RGB565 framebuffer, only in the dirty cells, then blends the overlays over it, again
   only inside dirty cells. Everything is clipped to the w*s x h*s frame (and to cw x chh) placed at (ox, oy) in fb.
   Overlays blend against the base colour under them (they never read the framebuffer back). */
#define _GNU_SOURCE                  /* 0.8.64: CPU_SET / pthread_setaffinity_np (CZDJ_PIN) from sched.h */
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <math.h>
#include <stdlib.h>
#if defined(__aarch64__) && !defined(CZ_NO_NEON)
#include <arm_neon.h>
#define SC_NEON 1
#ifdef CZ_RING_NOFMA
#define JOG_MLA(o, d, a) vaddq_f32((o), vmulq_f32((d), (a)))
#else
#define JOG_MLA(o, d, a) vfmaq_f32((o), (d), (a))
#endif
#endif
#ifdef _WIN32
#include <windows.h>
#else
#include <pthread.h>
#include <sched.h>
#include <time.h>
#include <sys/ioctl.h>
#endif

#ifdef _WIN32
#define EXPORT __declspec(dllexport)
#else
#define EXPORT __attribute__((visibility("default")))
#endif

static inline uint16_t pk(int r, int g, int b) { return (uint16_t)(((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)); }

static uint8_t loop_col[3] = {255, 190, 0};

EXPORT int hd_version(void) { return 25; }    /* 25: 0.8.82 hd_latesync; 24: r78: 23a and 23b together;
                                                 23a: r77: hd_motion_bind / hd_motion_pub (CZDJ_C_MOTION: one shared
                                                 deck-motion block instead of four hand-overs a frame);
                                                 23b: hd_pclock_set / hd_pclock_off / hd_pclock_text (0.8.73 CZDJ_C_PCLOCK:
                                                 the built-in panel's clock fields formatted and stamped by the panel thread);
                                                 22: r76: 21's and w68-4's CZDJ_SCINC (scroller pictures grow at their ends; no API change);
                                                 21: r75: 20's and w73a's hd_trace (LOOP button trace segments) and hd_dm_lo
                                                 (one LCD strip's low-res dots in a single call);
                                                 20: r69 + w72-sb: 19's and hd_drm_* / hd_drm_single (CZDJ_HDDRM=1 flip ring,
                                                 =2 one buffer on the plane, never flipped);
                                                 19: hd_pages_init / hd_pages_stat (0.8.67 CZDJ_HDPAGES: a writer of the
                                                 framebuffer stores only the bytes that differ), with 18's;
                                                 18: 0.8.67, w68-2 and w68-5 together (each alone said 17): hd_frame_r1 /
                                                 hd_frame1 (a frame composed straight to the framebuffer, one cell row at a
                                                 time: CZDJ_HD1PASS) and hd_stagger_set / hd_stagger_get (the draw threads
                                                 hold back from the sync edge: CZDJ_STAGGER);
                                                 17: 0.8.67 w68-2 or w68-5 alone;
                                                 16: hd_vsync_time (the frame starts on the display's sync, CZDJ_VLOCK);
                                                 15: hd_merge_draw / hd_merge_run2 (one draw thread for the wave,
                                                 jog and panel lanes, 8 stats);
                                                 14: 0.8.62 the scroller keeps its pictures (no API change);
                                                 13: hd_mask_set (0.8.49); 12: hd_clock_set / hd_clock_draw (LCD clock lanes); 11: hd_pjog_set / hd_ptext_set / hd_jog_run2; 10: hd_jog_set / hd_jog_run; 9: hd_scroll_draw2 / hd_scroll_run2 (panel lanes); 8: hd_scroll_*; 7: hd_frame_r / hd_copy_rects / hd_565 */

/* compare nbytes of one row, 8 bytes at a time (the frame's rows are 8-byte aligned): mark a cell for
   every byte that differs and leave prev byte-for-byte equal to base. cm maps a byte of a row to its cell. */
static inline void diff_row(const uint8_t *a, uint8_t *b, const uint8_t *cm, uint8_t *dr, int nbytes)
{
    if (!(((uintptr_t)a | (uintptr_t)b) & 7)) {
        const uint64_t *pa = (const uint64_t *)a;
        uint64_t *pb = (uint64_t *)b;
        int nq = nbytes >> 3;
        for (int i = 0; i < nq; i++) {
            uint64_t va = pa[i], d = va ^ pb[i];
            if (!d) continue;
            pb[i] = va;
            for (int k = 0; k < 8; k++)
                if ((d >> (k << 3)) & 0xff) dr[cm[(i << 3) + k]] = 1;
        }
        for (int x = nq << 3; x < nbytes; x++)
            if (a[x] != b[x]) { b[x] = a[x]; dr[cm[x]] = 1; }
    } else
        for (int x = 0; x < nbytes; x++)
            if (a[x] != b[x]) { b[x] = a[x]; dr[cm[x]] = 1; }
}

/* dirty[gh x gw] = cell of base (h x w x 3) differs from prev; prev becomes base. Returns the dirty count. */
EXPORT int hd_diff(const uint8_t *base, uint8_t *prev, int w, int h, int cell, uint8_t *dirty)
{
    int gw = (w + cell - 1) / cell, gh = (h + cell - 1) / cell, n = 0;
    uint8_t cm[4096];
    memset(dirty, 0, (size_t)gw * gh);
    if (w * 3 > (int)sizeof cm) return 0;
    for (int x = 0; x < w; x++) cm[x * 3] = cm[x * 3 + 1] = cm[x * 3 + 2] = (uint8_t)(x / cell);
    for (int y = 0; y < h; y++)
        diff_row(base + (size_t)y * w * 3, prev + (size_t)y * w * 3, cm, dirty + (y / cell) * gw, w * 3);
    for (int i = 0; i < gw * gh; i++) n += dirty[i];
    return n;
}

/* mark the cells under the low-res box [x0, x1) x [y0, y1) dirty */
EXPORT void hd_mark(uint8_t *dirty, int w, int h, int cell, int x0, int y0, int x1, int y1)
{
    int gw = (w + cell - 1) / cell, gh = (h + cell - 1) / cell;
    int c0 = x0 / cell, c1 = (x1 - 1) / cell, r0 = y0 / cell, r1 = (y1 - 1) / cell;
    if (c0 < 0) c0 = 0;
    if (r0 < 0) r0 = 0;
    if (c1 >= gw) c1 = gw - 1;
    if (r1 >= gh) r1 = gh - 1;
    for (int r = r0; r <= r1; r++)
        for (int c = c0; c <= c1; c++) dirty[r * gw + c] = 1;
}

/* base: h x w x 3; dirty: gh x gw (gw = ceil(w/cell)); fb: stride in pixels. Runs of dirty cells in a row
   go as one span: one scaled row built, then copied s times. */
EXPORT void hd_blit(const uint8_t *base, int w, int h, const uint8_t *dirty, int cell, int s,
                    uint16_t *fb, int stride, int ox, int oy, int cw, int chh)
{
    int gw = (w + cell - 1) / cell, gh = (h + cell - 1) / cell;
    uint16_t row[4096];
    for (int cy = 0; cy < gh; cy++) {
        const uint8_t *dr = dirty + cy * gw;
        int y0 = cy * cell, y1 = y0 + cell < h ? y0 + cell : h;
        for (int c0 = 0; c0 < gw; ) {
            if (!dr[c0]) { c0++; continue; }
            int c1 = c0;
            while (c1 < gw && dr[c1]) c1++;
            int x0 = c0 * cell, x1 = c1 * cell < w ? c1 * cell : w;
            if ((x1 - x0) * s > 4096) {                 /* the row buffer: split a long span at a cell */
                int k = 4096 / s / cell;
                if (k < 1) return;                      /* s > 4096 / cell: not supported */
                c1 = c0 + k;
                x1 = c1 * cell;
            }
            c0 = c1;
            if (x0 * s >= cw) continue;
            int n = (x1 - x0) * s;
            if (x0 * s + n > cw) n = cw - x0 * s;
            for (int y = y0; y < y1 && y * s < chh; y++) {
                const uint8_t *p = base + ((size_t)y * w + x0) * 3;
                int nx = x1 - x0;
                for (int x = 0; x < nx; x++, p += 3) {
                    uint32_t v = pk(p[0], p[1], p[2]);
                    uint32_t vv = v | (v << 16);         /* two scaled pixels per store */
                    uint16_t *r = row + x * s;
                    int k = 0;
                    for (; k < s - 1; k += 2) memcpy(r + k, &vv, 4);
                    if (k < s) { uint16_t v16 = (uint16_t)v; memcpy(r + k, &v16, 2); }
                }
                uint16_t *d = fb + (size_t)(oy + y * s) * stride + ox + x0 * s;
                for (int k = 0; k < s && y * s + k < chh; k++, d += stride)
                    memcpy(d, row, (size_t)n * 2);
            }
        }
    }
}

/* one overlay: an alpha mask (ch 1, colour r g b), an RGBA patch (ch 4), or an opaque RGB565 patch
   (ch 2: no base read, no pack), mw x mh, its top-left at hi-res (dx, dy) in the frame. Works cell span
   by cell span (no divide per pixel); a / 255 rounds exactly. */
static void fput(uint16_t *q, const uint16_t *s, int n);    /* CZDJ_HDPAGES (below) */

static inline __attribute__((always_inline)) void over_rows(
    const int ch, const uint8_t *m, int mw, int dx, int dy, int j0, int j1, int i0, int i1, int r, int g, int b,
    const uint8_t *base, int w, const uint8_t *dirty, int gw, int cs, int s, uint16_t *fb, int stride, int ox, int oy)
{
    int X0 = dx + i0, X1 = dx + i1;
    if (ch == 2) {                              /* already packed: one read, one write, no base blend */
        const uint16_t *p = (const uint16_t *)m;
        for (int j = j0; j < j1; j++) {
            const uint8_t *drow = dirty + ((dy + j) / cs) * gw;
            const uint16_t *row = p + (size_t)j * mw - dx;
            uint16_t *q = fb + (size_t)(oy + dy + j) * stride + ox;
            for (int c = X0 / cs; c * cs < X1; ) {
                if (!drow[c]) { c++; continue; }
                int c1 = c;
                while (c1 * cs < X1 && drow[c1]) c1++;
                int a0 = c * cs > X0 ? c * cs : X0, a1 = c1 * cs < X1 ? c1 * cs : X1;
                fput(q + a0, row + a0, a1 - a0);
                c = c1;
            }
        }
        return;
    }
    for (int j = j0; j < j1; j++) {
        int Y = dy + j;
        const uint8_t *drow = dirty + (Y / cs) * gw;
        const uint8_t *brow = base + (size_t)(Y / s) * w * 3;
        const uint8_t *mrow = m + (size_t)j * mw * ch - (size_t)dx * ch;   /* indexed by X */
        uint16_t *q = fb + (size_t)(oy + Y) * stride + ox;                  /* indexed by X */
        for (int c = X0 / cs; c * cs < X1; c++) {
            if (!drow[c]) continue;
            int a0 = c * cs > X0 ? c * cs : X0, a1 = (c + 1) * cs < X1 ? (c + 1) * cs : X1;
            int X = a0;
            while (X < a1) {
                int x = X / s, e = (x + 1) * s < a1 ? (x + 1) * s : a1;
                const uint8_t *bp = brow + x * 3;
                for (; X < e; X++) {
                    const uint8_t *mp = mrow + (size_t)X * ch;
                    int a;
                    /* transparent runs are the common case for glyph masks: test 8/2 pixels at once */
                    if (ch == 4) {
                        if (X + 1 < e) {
                            uint64_t w4;
                            memcpy(&w4, mp, 8);                 /* alpha of pixel 0 and 1: bytes 3 and 7 */
                            if (!(w4 & 0xff000000ff000000ull)) { X++; continue; }
                        }
                        a = mp[3];
                    } else {
                        if (X + 7 < e) {
                            uint64_t w1;
                            memcpy(&w1, mp, 8);
                            if (!w1) { X += 7; continue; }
                        }
                        a = mp[0];
                    }
                    if (!a) continue;
                    int cr = ch == 4 ? mp[0] : r, cg = ch == 4 ? mp[1] : g, cb = ch == 4 ? mp[2] : b;
                    if (a < 255) {
                        int na = 255 - a, t;
                        t = bp[0] * na + cr * a + 128; cr = (t + (t >> 8)) >> 8;
                        t = bp[1] * na + cg * a + 128; cg = (t + (t >> 8)) >> 8;
                        t = bp[2] * na + cb * a + 128; cb = (t + (t >> 8)) >> 8;
                    }
                    q[X] = pk(cr, cg, cb);
                }
            }
        }
    }
}

EXPORT void hd_over(const uint8_t *m, int ch, int mw, int mh, int dx, int dy, int r, int g, int b,
                    const uint8_t *base, int w, int h, const uint8_t *dirty, int cell, int s,
                    uint16_t *fb, int stride, int ox, int oy, int cw, int chh)
{
    int gw = (w + cell - 1) / cell, cs = cell * s, HW = w * s < cw ? w * s : cw, HH = h * s < chh ? h * s : chh;
    int j0 = dy < 0 ? -dy : 0, j1 = dy + mh > HH ? HH - dy : mh;
    int i0 = dx < 0 ? -dx : 0, i1 = dx + mw > HW ? HW - dx : mw;
    if (j0 >= j1 || i0 >= i1) return;
    {
        int any = 0;
        for (int rr = (dy + j0) / cs; rr <= (dy + j1 - 1) / cs && !any; rr++)
            for (int c = (dx + i0) / cs; c <= (dx + i1 - 1) / cs; c++)
                if (dirty[rr * gw + c]) { any = 1; break; }
        if (!any) return;
    }
    over_rows(ch, m, mw, dx, dy, j0, j1, i0, i1, r, g, b, base, w, dirty, gw, cs, s, fb, stride, ox, oy);
}

/* 0.3.57: a whole frame in one call, so Python can run it on a worker thread (ctypes drops the GIL).
   base (h x w x 3, ours to change) is first a copy of the frame src, then gets the pixels under each overlay put back, newest first
   (nu patches: ui = x, y, pw, ph; up = pw x ph x 3 bytes). Then the dirty cells: all when first, else
   those differing from prev (prev becomes base), plus the nm low-res boxes in mk (x0, y0, x1, y1).
   Then the base and the no overlays (oi = ch, mw, mh, dx, dy, r, g, b; op = pixels) go to fb.
   Returns the dirty cell count (nothing is drawn when 0). */
EXPORT int hd_frame(const uint8_t *src, uint8_t *base, uint8_t *prev, int w, int h, int cell, int s, uint8_t *dirty, int first,
                    int nu, const int32_t *ui, const uint8_t *const *up,
                    int nm, const int32_t *mk,
                    int no, const int32_t *oi, const uint8_t *const *op,
                    uint16_t *fb, int stride, int ox, int oy, int cw, int chh)
{
    int gw = (w + cell - 1) / cell, gh = (h + cell - 1) / cell, n;
    memcpy(base, src, (size_t)w * h * 3);
    for (int k = nu - 1; k >= 0; k--) {
        int x = ui[k * 4], y = ui[k * 4 + 1], pw = ui[k * 4 + 2], ph = ui[k * 4 + 3];
        int i0 = x < 0 ? -x : 0, i1 = x + pw > w ? w - x : pw;
        if (i0 >= i1) continue;
        for (int j = y < 0 ? -y : 0; j < ph && y + j < h; j++)
            memcpy(base + ((size_t)(y + j) * w + x + i0) * 3, up[k] + ((size_t)j * pw + i0) * 3, (size_t)(i1 - i0) * 3);
    }
    if (first) {
        memset(dirty, 1, (size_t)gw * gh);
        memcpy(prev, base, (size_t)w * h * 3);
        n = gw * gh;
    } else
        n = hd_diff(base, prev, w, h, cell, dirty);
    for (int k = 0; k < nm; k++) {
        hd_mark(dirty, w, h, cell, mk[k * 4], mk[k * 4 + 1], mk[k * 4 + 2], mk[k * 4 + 3]);
        n = 0;
    }
    if (nm)
        for (int i = 0; i < gw * gh; i++) n += dirty[i];
    if (!n) return 0;
    hd_blit(base, w, h, dirty, cell, s, fb, stride, ox, oy, cw, chh);
    for (int k = 0; k < no; k++) {
        const int32_t *o = oi + k * 8;
        hd_over(op[k], o[0], o[1], o[2], o[3], o[4], o[5], o[6], o[7], base, w, h, dirty, cell, s,
                fb, stride, ox, oy, cw, chh);
    }
    return n;
}

/* 0.3.71: boxes of an RGB frame (w px per row), rects = nr x (x0, y0, x1, y1), all inside the frame */
EXPORT void hd_copy_rects(const uint8_t *src, uint8_t *dst, int w, int nr, const int32_t *rects)
{
    for (int k = 0; k < nr; k++) {
        const int32_t *r = rects + k * 4;
        for (int y = r[1]; y < r[3]; y++) {
            size_t o = ((size_t)y * w + r[0]) * 3;
            memcpy(dst + o, src + o, (size_t)(r[2] - r[0]) * 3);
        }
    }
}

/* w73a: n axis-aligned 1 px segments (x0, y0, x1, y1 each, endpoints included) in one colour into an
   RGB frame: exactly FastDraw's _np_hline / _np_vline per segment (clipped to the frame) */
EXPORT void hd_trace(uint8_t *fr, int w, int h, int r, int g, int b, int n, const int32_t *seg)
{
    for (int k = 0; k < n; k++) {
        const int32_t *s = seg + k * 4;
        if (s[1] == s[3]) {                       /* horizontal */
            int y = s[1], x0 = s[0], x1 = s[2];
            if (y < 0 || y >= h) continue;
            if (x1 < x0) { int t = x0; x0 = x1; x1 = t; }
            if (x1 < 0 || x0 >= w) continue;
            if (x0 < 0) x0 = 0;
            if (x1 >= w) x1 = w - 1;
            uint8_t *p = fr + ((size_t)y * w + x0) * 3;
            for (int x = x0; x <= x1; x++, p += 3) { p[0] = (uint8_t)r; p[1] = (uint8_t)g; p[2] = (uint8_t)b; }
        } else if (s[0] == s[2]) {                /* vertical */
            int x = s[0], y0 = s[1], y1 = s[3];
            if (x < 0 || x >= w) continue;
            if (y1 < y0) { int t = y0; y0 = y1; y1 = t; }
            if (y1 < 0 || y0 >= h) continue;
            if (y0 < 0) y0 = 0;
            if (y1 >= h) y1 = h - 1;
            uint8_t *p = fr + ((size_t)y0 * w + x) * 3;
            for (int y = y0; y <= y1; y++, p += (size_t)w * 3) { p[0] = (uint8_t)r; p[1] = (uint8_t)g; p[2] = (uint8_t)b; }
        }
    }
}

/* w73a: one LCD strip's low-res dots: the (9, w, 4) RGBA buffer dst filled with the dark colour, then
   each cell's 5x7 dots on rows 1..7 in the ink or the ghost colour (font[glyph*35 + y*5 + x] is 0/1).
   Exactly _dm_strip's CDRAW fill (lo[:] = DM_BG + (255,), then _dm_cell per glyph). */
EXPORT void hd_dm_lo(uint8_t *dst, int w, int ncell, const uint8_t *idx, const uint8_t *font,
                     int ir, int ig, int ib, int hr, int hg, int hb, int dr, int dg, int db)
{
    uint8_t *p = dst;
    for (int i = 0; i < 9 * w; i++, p += 4) { p[0] = (uint8_t)dr; p[1] = (uint8_t)dg; p[2] = (uint8_t)db; p[3] = 255; }
    for (int c = 0; c < ncell; c++) {
        const uint8_t *gl = font + idx[c] * 35;
        for (int y = 0; y < 7; y++) {
            uint8_t *row = dst + ((size_t)(1 + y) * w + c * 6) * 4;
            for (int x = 0; x < 5; x++, row += 4, gl++) {
                if (*gl) { row[0] = (uint8_t)ir; row[1] = (uint8_t)ig; row[2] = (uint8_t)ib; }
                else { row[0] = (uint8_t)hr; row[1] = (uint8_t)hg; row[2] = (uint8_t)hb; }
            }
        }
    }
}

/* 0.3.71: the same boxes of an RGB frame packed into an RGB565 buffer (the panel) */
EXPORT void hd_565(const uint8_t *src, int w, uint16_t *dst, int stride, int nr, const int32_t *rects)
{
    uint16_t row[4096];
    for (int k = 0; k < nr; k++) {
        const int32_t *r = rects + k * 4;
        int n = r[2] - r[0];
        if (n <= 0 || n > 4096) continue;
        for (int y = r[1]; y < r[3]; y++) {
            const uint8_t *p = src + ((size_t)y * w + r[0]) * 3;
            for (int x = 0; x < n; x++, p += 3) row[x] = pk(p[0], p[1], p[2]);
            memcpy(dst + (size_t)y * stride + r[0], row, (size_t)n * 2);
        }
    }
}

/* 0.3.71: hd_frame for a base the caller changed only inside rects: just those pixels are compared with
   prev (base == prev everywhere else). Marks, blit and overlays as in hd_frame. */
EXPORT int hd_frame_r(uint8_t *base, uint8_t *prev, int w, int h, int cell, int s, uint8_t *dirty, int first,
                      int nr, const int32_t *rects,
                      int nm, const int32_t *mk,
                      int no, const int32_t *oi, const uint8_t *const *op,
                      uint16_t *fb, int stride, int ox, int oy, int cw, int chh)
{
    int gw = (w + cell - 1) / cell, gh = (h + cell - 1) / cell, n = 0;
    uint8_t cm[4096];
    memset(dirty, first ? 1 : 0, (size_t)gw * gh);
    if (first)
        memcpy(prev, base, (size_t)w * h * 3);
    else if (w * 3 <= (int)sizeof cm) {
        for (int x = 0; x < w; x++) cm[x * 3] = cm[x * 3 + 1] = cm[x * 3 + 2] = (uint8_t)(x / cell);
        for (int k = 0; k < nr; k++) {
            const int32_t *r = rects + k * 4;
            for (int y = r[1]; y < r[3]; y++) {
                const uint8_t *a = base + (size_t)y * w * 3 + r[0] * 3;
                uint8_t *b = prev + (size_t)y * w * 3 + r[0] * 3;
                diff_row(a, b, cm + r[0] * 3, dirty + (y / cell) * gw, (r[2] - r[0]) * 3);
            }
        }
    }
    for (int k = 0; k < nm; k++)
        hd_mark(dirty, w, h, cell, mk[k * 4], mk[k * 4 + 1], mk[k * 4 + 2], mk[k * 4 + 3]);
    for (int i = 0; i < gw * gh; i++) n += dirty[i];
    if (!n) return 0;
    hd_blit(base, w, h, dirty, cell, s, fb, stride, ox, oy, cw, chh);
    for (int k = 0; k < no; k++) {
        const int32_t *o = oi + k * 8;
        hd_over(op[k], o[0], o[1], o[2], o[3], o[4], o[5], o[6], o[7], base, w, h, dirty, cell, s,
                fb, stride, ox, oy, cw, chh);
    }
    return n;
}

/* 0.3.64: the jog wheel at full resolution for one frame. out (n x n RGBA, alpha 255) =
   under (n x n x 3: the panel behind it) <- plat (n x n RGBA: the platter at its rotation, no mark)
   <- the white position mark at a0 <- the playhead arc + trail at pa (head) on the band pixels bi
   (radius brr in low-res pixels, angle bth in degrees clockwise from 12 o'clock) <- the LED ring glow
   (gi, ga 0..255, garc 0..3, levels lv[4], colours col[4 x 3]) <- the cue dot at ca (cue) <- the hub
   (hw x hw RGBA at hx, hy). s: full-res pixels per low-res pixel. The formulas are Skin.jog_lit / App.jog's. */
static inline float clamp01(float v) { return v < 0.f ? 0.f : v > 1.f ? 1.f : v; }
static inline void blend3(uint8_t *o, const uint8_t *c, float a)
{
    for (int k = 0; k < 3; k++) o[k] = (uint8_t)(o[k] + (c[k] - o[k]) * a + 0.5f);
}

/* 0.3.70: split into a static base (platter + mark + playhead, per step/background) and the
   dynamic part (glow, cue dot, hub).  The two phases are byte-for-byte the same operations in
   the same order as the original single call, so the picture is unchanged; the base is cached. */
static void jog_base(uint8_t *out, const uint8_t *under, const uint8_t *plat, int n, float s, float a0,
                     int head, float pa, int nb, const int32_t *bi, const float *brr, const float *bth)
{
    static const uint8_t white[3] = {255, 255, 255}, markc[3] = {250, 250, 255};
    const float rad = 3.14159265f / 180.f;
    for (int i = 0, np = n * n; i < np; i++) {
        const uint8_t *u = under + i * 3, *p = plat + i * 4;
        uint8_t *o = out + i * 4;
        int a = p[3], na = 255 - a, t;
        t = u[0] * na + p[0] * a + 128; o[0] = (uint8_t)((t + (t >> 8)) >> 8);
        t = u[1] * na + p[1] * a + 128; o[1] = (uint8_t)((t + (t >> 8)) >> 8);
        t = u[2] * na + p[2] * a + 128; o[2] = (uint8_t)((t + (t >> 8)) >> 8);
        o[3] = 255;
    }
    {   /* the position mark: 1.6 px wide, r 12.6 .. 18.2 */
        float c = n * 0.5f, ux = sinf(a0 * rad), uy = -cosf(a0 * rad);
        float x0 = c + 12.6f * s * ux, y0 = c + 12.6f * s * uy, L = 5.6f * s, hwd = 0.8f * s;
        float x1 = x0 + L * ux, y1 = y0 + L * uy;
        int bx0 = (int)floorf(fminf(x0, x1) - hwd - 2), bx1 = (int)ceilf(fmaxf(x0, x1) + hwd + 2);
        int by0 = (int)floorf(fminf(y0, y1) - hwd - 2), by1 = (int)ceilf(fmaxf(y0, y1) + hwd + 2);
        if (bx0 < 0) bx0 = 0;
        if (by0 < 0) by0 = 0;
        if (bx1 > n) bx1 = n;
        if (by1 > n) by1 = n;
        for (int y = by0; y < by1; y++)
            for (int x = bx0; x < bx1; x++) {
                float px = x + 0.5f - x0, py = y + 0.5f - y0, t = px * ux + py * uy, d = fabsf(px * uy - py * ux);
                float a = clamp01(hwd - d + 0.5f) * clamp01(fminf(t, L - t) + 0.5f);
                if (a > 0.f) blend3(out + ((size_t)y * n + x) * 4, markc, a);
            }
    }
    if (head)
        for (int k = 0; k < nb; k++) {
            float rr = brr[k], th = bth[k];
            float band = clamp01((2.2f - fabsf(rr - 13.7f)) / 0.8f);
            if (band <= 0.f) continue;
            float beh = fmodf(pa - th + 720.f, 360.f), ah = 0.f, at = 0.f;
            if (beh <= 180.f) {
                ah = clamp01((12.f - beh) / 3.f);
                at = clamp01(1.f - beh / 100.f);
                at = at * at * 0.55f;
            }
            float ahd = clamp01(1.f - fabsf(fmodf(th - pa + 540.f, 360.f) - 180.f) / 12.f);
            float aw = band * fmaxf(fmaxf(ah, at), ahd);
            if (aw > 0.f) blend3(out + (size_t)bi[k] * 4, white, aw);
        }
}

static void jog_finish(uint8_t *out, int n, int nb, const int32_t *bi, const float *brr, const float *bth,
                       int cue, float ca, const uint8_t *cuec,
                       int ng, const int32_t *gi, const uint8_t *ga, const uint8_t *garc, const float *lv,
                       const uint8_t *col, const uint8_t *hub, int hw, int hx, int hy)
{
    const float rad = 3.14159265f / 180.f;
    for (int k = 0; k < ng; k++) {
        int j = garc[k];
        float a = ga[k] * (1.f / 255.f) * lv[j];
        if (a > 1.f) a = 1.f;
        if (a > 0.f) blend3(out + (size_t)gi[k] * 4, col + j * 3, a);
    }
    if (cue)
        for (int k = 0; k < nb; k++) {
            float rr = brr[k], dd = fabsf(fmodf(bth[k] - ca + 540.f, 360.f) - 180.f) * rr * rad;
            float ac = clamp01(1.6f - hypotf(dd, rr - 13.7f));
            if (ac > 0.f) blend3(out + (size_t)bi[k] * 4, cuec, ac);
        }
    if (hub)
        for (int j = 0; j < hw; j++) {
            int y = hy + j;
            if (y < 0 || y >= n) continue;
            for (int i = 0; i < hw; i++) {
                int x = hx + i;
                const uint8_t *h = hub + ((size_t)j * hw + i) * 4;
                if (x < 0 || x >= n || !h[3]) continue;
                blend3(out + ((size_t)y * n + x) * 4, h, h[3] * (1.f / 255.f));
            }
        }
}

EXPORT void hd_jog(uint8_t *out, const uint8_t *under, const uint8_t *plat, int n, float s, float a0,
                   int head, float pa, int nb, const int32_t *bi, const float *brr, const float *bth,
                   int cue, float ca, const uint8_t *cuec,
                   int ng, const int32_t *gi, const uint8_t *ga, const uint8_t *garc, const float *lv,
                   const uint8_t *col, const uint8_t *hub, int hw, int hx, int hy)
{
    jog_base(out, under, plat, n, s, a0, head, pa, nb, bi, brr, bth);
    jog_finish(out, n, nb, bi, brr, bth, cue, ca, cuec, ng, gi, ga, garc, lv, col, hub, hw, hx, hy);
}

/* 0.3.70: cacheable half of hd_jog (the caller keeps `out` until the step/background changes). */
EXPORT void hd_jog_static(uint8_t *out, const uint8_t *under, const uint8_t *plat, int n, float s, float a0,
                          int head, int nb, const int32_t *bi, const float *brr, const float *bth)
{
    jog_base(out, under, plat, n, s, a0, head, a0, nb, bi, brr, bth);
}

/* 0.3.70: finish a copy of a static base with this frame's glow / cue / hub. */
EXPORT void hd_jog_finish(uint8_t *out, int n, int nb, const int32_t *bi, const float *brr, const float *bth,
                          int cue, float ca, const uint8_t *cuec,
                          int ng, const int32_t *gi, const uint8_t *ga, const uint8_t *garc, const float *lv,
                          const uint8_t *col, const uint8_t *hub, int hw, int hx, int hy)
{
    jog_finish(out, n, nb, bi, brr, bth, cue, ca, cuec, ng, gi, ga, garc, lv, col, hub, hw, hx, hy);
}

/* 0.3.70 fast path.  The platter under a wheel has only nine paintings, so blend it with the panel once
   per (background, painting) instead of once per frame.  The frame then copies that preblend and applies
   the mark, playhead, glow, cue and hub to an RGB888 scratch, packing only the touched pixels to RGB565.
   hd_over writes the ready RGB565 patch straight to fb (ch == 2), so the result is byte-for-byte the
   RGBA overlay's pk() value, with much less per-frame work on both the UI and the HDMI thread. */
static inline void set565(uint16_t *out, const uint8_t *b, size_t i)
{
    out[i] = pk(b[i * 3], b[i * 3 + 1], b[i * 3 + 2]);
}

static inline void blend565(uint16_t *out, uint8_t *b, size_t i, const uint8_t *c, float a)
{
    blend3(b + i * 3, c, a);
    set565(out, b, i);
}

/* 0.8.63: the white position mark on its own, so jog_one can draw it around the glow ring's pixels (the
   ring's pixels keep their value between frames and the mark is the only thing that crosses it). The
   numbers are jog_base565's, unchanged: the same pixels get the same alpha. */
typedef struct { float ux, uy, x0, y0, L, hwd; } jmark_t;

static void jog_mark_geo(int n, float s, float a0, jmark_t *m, int box[4])
{
    const float rad = 3.14159265f / 180.f;
    float c = n * 0.5f, ux = sinf(a0 * rad), uy = -cosf(a0 * rad);
    float x0 = c + 12.6f * s * ux, y0 = c + 12.6f * s * uy, L = 5.6f * s, hwd = 0.8f * s;
    float x1 = x0 + L * ux, y1 = y0 + L * uy;
    m->ux = ux; m->uy = uy; m->x0 = x0; m->y0 = y0; m->L = L; m->hwd = hwd;
    int bx0 = (int)floorf(fminf(x0, x1) - hwd - 2), bx1 = (int)ceilf(fmaxf(x0, x1) + hwd + 2);
    int by0 = (int)floorf(fminf(y0, y1) - hwd - 2), by1 = (int)ceilf(fmaxf(y0, y1) + hwd + 2);
    if (bx0 < 0) bx0 = 0;
    if (by0 < 0) by0 = 0;
    if (bx1 > n) bx1 = n;
    if (by1 > n) by1 = n;
    box[0] = bx0; box[1] = by0; box[2] = bx1; box[3] = by1;
}

static inline float jog_mark_a(int x, int y, const jmark_t *m)
{
    float px = x + 0.5f - m->x0, py = y + 0.5f - m->y0;
    float t = px * m->ux + py * m->uy, d = fabsf(px * m->uy - py * m->ux);
    return clamp01(m->hwd - d + 0.5f) * clamp01(fminf(t, m->L - t) + 0.5f);
}

static inline void jog_mark_px(uint16_t *out, uint8_t *b, int n, int x, int y, const jmark_t *m)
{
    static const uint8_t markc[3] = {250, 250, 255};
    float a = jog_mark_a(x, y, m);
    if (a > 0.f) blend565(out, b, (size_t)y * n + x, markc, a);
}

/* the mark over the box; skip != NULL: the glow pass draws the pixels it marks (ring indices, 0xffff if not) */
static void jog_mark565(uint16_t *out, uint8_t *b, int n, const jmark_t *m, const int *box, const uint16_t *skip)
{
    for (int y = box[1]; y < box[3]; y++)
        for (int x = box[0]; x < box[2]; x++) {
            if (skip && skip[(size_t)y * n + x] != 0xffff) continue;
            jog_mark_px(out, b, n, x, y, m);
        }
}

EXPORT void hd_jog565_pre(uint16_t *pre565, uint8_t *pre8, const uint8_t *under, const uint8_t *plat, int n)
{
    for (size_t i = 0, np = (size_t)n * n; i < np; i++) {
        const uint8_t *u = under + i * 3, *p = plat + i * 4;
        uint8_t *b = pre8 + i * 3;
        int a = p[3], na = 255 - a, t;
        t = u[0] * na + p[0] * a + 128; b[0] = (uint8_t)((t + (t >> 8)) >> 8);
        t = u[1] * na + p[1] * a + 128; b[1] = (uint8_t)((t + (t >> 8)) >> 8);
        t = u[2] * na + p[2] * a + 128; b[2] = (uint8_t)((t + (t >> 8)) >> 8);
        pre565[i] = pk(b[0], b[1], b[2]);
    }
}

/* fmodf(x, 360) for the small x >= 0 used here: each subtraction is exact */
static inline float jog_wrap(float x)
{
    while (x >= 360.f) x -= 360.f;
    return x;
}

static void jog_head565(uint16_t *out, uint8_t *b, float pa, int nb, const int32_t *bi, const float *brr,
                        const float *bth)
{
    static const uint8_t white[3] = {255, 255, 255};
    for (int k = 0; k < nb; k++) {
        float rr = brr[k], th = bth[k];
        float band = clamp01((2.2f - fabsf(rr - 13.7f)) / 0.8f);
        if (band <= 0.f) continue;
        float beh = jog_wrap(pa - th + 720.f), ah = 0.f, at = 0.f;
        if (beh <= 180.f) {
            ah = clamp01((12.f - beh) / 3.f);
            at = clamp01(1.f - beh / 100.f);
            at = at * at * 0.55f;
        }
        float ahd = clamp01(1.f - fabsf(jog_wrap(th - pa + 540.f) - 180.f) / 12.f);
        float aw = band * fmaxf(fmaxf(ah, at), ahd);
        if (aw > 0.f) blend565(out, b, (size_t)bi[k], white, aw);
    }
}

static void jog_base565(uint16_t *out, uint8_t *b, int n, float s, float a0, int head, float pa,
                        int nb, const int32_t *bi, const float *brr, const float *bth)
{
    jmark_t m;
    int box[4];
    jog_mark_geo(n, s, a0, &m, box);
    jog_mark565(out, b, n, &m, box, NULL);
    if (head) jog_head565(out, b, pa, nb, bi, brr, bth);
}

static void jog_finish565(uint16_t *out, uint8_t *b, int n, int nb, const int32_t *bi, const float *brr,
                          const float *bth, int cue, float ca, const uint8_t *cuec,
                          int ng, const int32_t *gi, const uint8_t *ga, const uint8_t *garc, const float *lv,
                          const uint8_t *col, const uint8_t *hub, int hw, int hx, int hy)
{
    const float rad = 3.14159265f / 180.f;
    for (int k = 0; k < ng; k++) {
        int j = garc[k];
        float a = ga[k] * (1.f / 255.f) * lv[j];
        if (a > 1.f) a = 1.f;
        if (a > 0.f) blend565(out, b, (size_t)gi[k], col + j * 3, a);
    }
    if (cue)
        for (int k = 0; k < nb; k++) {
            float rr = brr[k];
            /* 0.8.62: hypotf() of the pair is at least |rr - 13.7|, so the dot cannot reach a pixel
               further off the band than its own 1.6 */
            if (fabsf(rr - 13.7f) >= 1.6f) continue;
            float dd = fabsf(jog_wrap(bth[k] - ca + 540.f) - 180.f) * rr * rad;
            float ac = clamp01(1.6f - hypotf(dd, rr - 13.7f));
            if (ac > 0.f) blend565(out, b, (size_t)bi[k], cuec, ac);
        }
    if (hub)
        for (int j = 0; j < hw; j++) {
            int y = hy + j;
            if (y < 0 || y >= n) continue;
            for (int i = 0; i < hw; i++) {
                int x = hx + i;
                const uint8_t *h = hub + ((size_t)j * hw + i) * 4;
                if (x < 0 || x >= n || !h[3]) continue;
                blend565(out, b, (size_t)y * n + x, h, h[3] * (1.f / 255.f));
            }
        }
}

EXPORT void hd_jog565(uint16_t *out, uint8_t *b, const uint16_t *pre565, const uint8_t *pre8,
                      int n, float s, float a0, int head, float pa,
                      int nb, const int32_t *bi, const float *brr, const float *bth,
                      int cue, float ca, const uint8_t *cuec,
                      int ng, const int32_t *gi, const uint8_t *ga, const uint8_t *garc, const float *lv,
                      const uint8_t *col, const uint8_t *hub, int hw, int hx, int hy)
{
    memcpy(out, pre565, (size_t)n * n * 2);
    memcpy(b, pre8, (size_t)n * n * 3);
    jog_base565(out, b, n, s, a0, head, pa, nb, bi, brr, bth);
    jog_finish565(out, b, n, nb, bi, brr, bth, cue, ca, cuec, ng, gi, ga, garc, lv, col, hub, hw, hx, hy);
}

/* 0.3.94: the waveform lanes the scroller owns (hi-res frame boxes x0, y0, x1, y1): hd_present leaves them out.
   0, 1: wave lanes; 2..5: marquee titles; 6, 7: the jog wheels (0.3.108); 8, 9: the deck A/B LCD clocks (0.4.4). */
#define OWN_N 10
static volatile int own[OWN_N][4];

/* 0.8.49: a dialog's box the drawing threads keep out of (hi-res frame x0, y0, x1, y1; pmsk: the panel's, low-res;
   x1 <= x0: none). hd_present copies it even over the owned boxes, so a dialog stays on top while the lanes,
   jogs and clocks go on at their own rate around it. mask_gen: a change makes each box draw all of itself again. */
static volatile int msk[4], pmsk[4], mask_gen;

EXPORT void hd_mask_set(int x0, int y0, int x1, int y1, int px0, int py0, int px1, int py1)
{
    msk[0] = x0; msk[1] = y0; msk[2] = x1; msk[3] = y1;
    pmsk[0] = px0; pmsk[1] = py0; pmsk[2] = px1; pmsk[3] = py1;
    mask_gen++;
}

/* 0.8.67: CZDJ_HDPAGES. The HDMI framebuffer is vc4's DRM fbdev emulation: the app's stores only mark the
   pages it touched, and the kernel's "events" workqueue then copies every one of those 4 KB pages into the
   buffer the display reads - 8 KB of memory traffic a page, 7.9 MB a frame over the 1920x1020 one. Most
   stores put back bytes that are already there (a dirty 8x8 cell is 48x48 pixels of which one may have
   changed; the clock redraws all its digits, a dialog's box all of its rows), so every writer of the fb
   stores through fput()/fput1(): the runs of a span that differ from pg_mir, the app's own copy of what
   the framebuffer holds, are written, the identical ones are left alone - the page stays clean and the
   kernel does not copy it. The framebuffer is never read back for that (it is uncached on the board).
   hd_pages_init() arms it, and Python calls it only for CZDJ_HDPAGES=1; unarmed (the default, and for
   every other framebuffer: the panel, the merge's) each of these is a plain memcpy, so the picture is
   byte for byte the old one. hd_pages_stat() counts what a window wrote and how many pages that dirtied. */
#define PG_PAGE 4096
#define PG_AREA 8                           /* hd_pages_stat: the numbers it returns */
static uint16_t *pg_base;                   /* the framebuffer pg_mir copies */
static uint16_t *pg_mir;                    /* what is in it (cached memory) */
static uint8_t *pg_pg;                      /* a byte a page: 1 written into, 2 whose bytes changed */
static size_t pg_px;                        /* pixels of it */
static unsigned long pg_att, pg_wr, pg_pa, pg_pw;

/* arm the copy for fb: stride x rows pixels, which must be all zero (the app clears its mapping). 0: no room */
EXPORT int hd_pages_init(void *fb, int stride, int rows)
{
    if (!fb || stride < 1 || rows < 1) return 0;
    size_t px = (size_t)stride * (size_t)rows;
    uint8_t *pg = calloc(px * 2 / PG_PAGE + 1, 1);
    uint16_t *m = calloc(px, 2);
    if (!pg || !m) {
        free(pg); free(m);
        return 0;
    }
    free(pg_mir); free(pg_pg);
    pg_base = (uint16_t *)fb; pg_px = px; pg_pg = pg; pg_mir = m;   /* the copy last: a racing writer sees it armed only whole */
    pg_att = pg_wr = pg_pa = pg_pw = 0;
    return 1;
}

/* out: bytes handed to the fb, bytes really written, pages touched, pages whose bytes changed */
EXPORT void hd_pages_stat(unsigned long *out, int reset)
{
    if (out) {
        out[0] = pg_att; out[1] = pg_wr; out[2] = pg_pa; out[3] = pg_pw;
    }
    if (reset && pg_pg) {
        memset(pg_pg, 0, pg_px * 2 / PG_PAGE + 1);
        pg_att = pg_wr = pg_pa = pg_pw = 0;
    }
}

/* the page a pixel of the fb is in */
#define PG_OF(p) ((size_t)((p) - pg_base) * 2 / PG_PAGE)

/* the pages [p0, p1] the pixels [a, a + n) of q lie in, marked with bit (1: handed to the fb, 2: written) */
static inline void pg_mark(uint16_t *q, int n, int bit, unsigned long *count)
{
    size_t p0 = PG_OF(q), p1 = PG_OF(q + n - 1);
    for (size_t p = p0; p <= p1 && p < pg_px * 2 / PG_PAGE + 1; p++)
        if (!(pg_pg[p] & bit)) {
            pg_pg[p] |= (uint8_t)bit;
            (*count)++;
        }
}

/* the run [i, j) of s to q and to the copy */
static inline void fstore(uint16_t *q, uint16_t *m, const uint16_t *s, int i, int j)
{
    memcpy(q + i, s + i, (size_t)(j - i) * 2);
    memcpy(m + i, s + i, (size_t)(j - i) * 2);
    pg_wr += (unsigned long)(j - i) * 2;
    pg_mark(q + i, j - i, 2, &pg_pw);
}

/* n pixels from s to q, the ones that are already there left alone (4 pixels a compare). Not armed, or a
   span that is not the armed framebuffer (the panel, the merge's): a plain memcpy. */
static void fput(uint16_t *q, const uint16_t *s, int n)
{
    if (n <= 0) return;
    if (!pg_mir || (uintptr_t)q < (uintptr_t)pg_base ||
            (uintptr_t)(q + n) > (uintptr_t)(pg_base + pg_px)) {
        memcpy(q, s, (size_t)n * 2);
        return;
    }
    uint16_t *m = pg_mir + (q - pg_base);
    pg_att += (unsigned long)n * 2;
    pg_mark(q, n, 1, &pg_pa);
    int i = 0;
    for (;;) {
        while (i + 4 <= n) {                      /* what is already there */
            uint64_t a, b;
            memcpy(&a, m + i, 8); memcpy(&b, s + i, 8);
            if (a != b) break;
            i += 4;
        }
        while (i < n && m[i] == s[i]) i++;
        if (i >= n) return;
        int j = i + 1;                            /* the run that differs, up to the next same word */
        while (j + 4 <= n) {
            uint64_t a, b;
            memcpy(&a, m + j, 8); memcpy(&b, s + j, 8);
            if (a == b) break;
            j += 4;
        }
        while (j < n && m[j] != s[j]) j++;
        fstore(q, m, s, i, j);
        i = j;
    }
}

/* one pixel: the same, and the value the fb holds without reading it */
static inline void fput1(uint16_t *q, uint16_t v)
{
    if (!pg_mir || (uintptr_t)q < (uintptr_t)pg_base || q >= pg_base + pg_px) {
        *q = v;
        return;
    }
    uint16_t *m = pg_mir + (q - pg_base);
    pg_att += 2;
    pg_mark(q, 1, 1, &pg_pa);
    if (*m != v) {
        *q = v; *m = v;
        pg_wr += 2;
        pg_mark(q, 1, 2, &pg_pw);
    }
}

static inline uint16_t fget1(const uint16_t *q)
{
    if (!pg_mir || (uintptr_t)q < (uintptr_t)pg_base || q >= pg_base + pg_px) return *q;
    return pg_mir[q - pg_base];
}

/* w pixels from s to q, the row at frame (x, y), less the part inside mask m */
static inline void mrow(uint16_t *q, const uint16_t *s, int x, int y, int w, const volatile int *m)
{
    int a = m[0] - x, b = m[2] - x;
    if (y < m[1] || y >= m[3] || b <= 0 || a >= w || m[2] <= m[0]) {
        fput(q, s, w);
        return;
    }
    if (a > 0) fput(q, s, a);
    if (b < w) fput(q + b, s + b, w - b);
}

static inline int mhit(int x0, int y0, int x1, int y1, const volatile int *m)
{
    return m[2] > m[0] && x0 < m[2] && m[0] < x1 && y0 < m[3] && m[1] < y1;
}

/* one row of one dirty span, minus the boxes the waveform/jog/title threads own. Flat loop in box order:
   identical to the old recursion, but no call per box and no recursion. */
static inline void present_row(const uint16_t *src, uint16_t *fb, int stride, int ox, int oy, int cw,
                               int y, int a, int b)
{
    const uint16_t *s = src + (size_t)y * cw;
    uint16_t *q = fb + (size_t)(oy + y) * stride + ox;
    int cur = a;
    for (int k = 0; k < OWN_N; k++) {
        int x0 = own[k][0], x1 = own[k][2];
        if (y < own[k][1] || y >= own[k][3] || x1 <= cur || x0 >= b) continue;
        if (x0 > cur) { fput(q + cur, s + cur, x0 - cur); cur = x0; }
        cur = x1;
        if (cur >= b) return;
    }
    if (cur < b) fput(q + cur, s + cur, b - cur);
}

/* 0.3.87: the dirty cells of a composed off-screen frame (cw x chh, RGB565) to the framebuffer at (ox, oy).
   Writing base and overlays straight into the visible buffer showed text-less cells for a moment (flicker).
   0.3.178: when no owned box crosses a whole dirty span, copy all its rows with one memcpy (the HDMI
   framebuffer's stride is normally exactly cw, so the span's rows are contiguous on both sides). */
EXPORT void hd_present(const uint16_t *src, uint16_t *fb, int stride, int ox, int oy, int cw, int chh,
                       const uint8_t *dirty, int w, int h, int cell, int s)
{
    int gw = (w + cell - 1) / cell, gh = (h + cell - 1) / cell, cs = cell * s;
    for (int cy = 0; cy < gh && cy * cs < chh; cy++) {
        const uint8_t *dr = dirty + cy * gw;
        int y0 = cy * cs, y1 = (cy + 1) * cs < chh ? (cy + 1) * cs : chh;
        for (int c0 = 0; c0 < gw; ) {
            if (!dr[c0]) { c0++; continue; }
            int c1 = c0;
            while (c1 < gw && dr[c1]) c1++;
            int a = c0 * cs, b = c1 * cs < cw ? c1 * cs : cw;
            c0 = c1;
            if (a >= b) continue;
            int whole = stride == cw && a == 0 && b == cw;   /* only a full-width span is contiguous */
            if (whole)
                for (int k = 0; k < OWN_N; k++)
                    if (y0 < own[k][3] && own[k][1] < y1 && own[k][2] > a && own[k][0] < b) { whole = 0; break; }
            if (whole)
                fput(fb + (size_t)(oy + y0) * stride + ox + a, src + (size_t)y0 * cw + a,
                     (y1 - y0) * (b - a));
            else
                for (int y = y0; y < y1; y++) {
                    present_row(src, fb, stride, ox, oy, cw, y, a, b);
                    int m0 = msk[0] > a ? msk[0] : a, m1 = msk[2] < b ? msk[2] : b;
                    if (y >= msk[1] && y < msk[3] && m0 < m1)    /* 0.8.49: a dialog over owned boxes */
                        fput(fb + (size_t)(oy + y) * stride + ox + m0, src + (size_t)y * cw + m0, m1 - m0);
                }
        }
    }
}

/* 0.8.67 (CZDJ_HD1PASS): hd_frame and hd_frame_r in one pass. The app used to scale every dirty cell into
   a whole off-screen frame (the shadow: 4 MB on HDMI) and hd_present then read it back into the framebuffer,
   so each dirty pixel went to memory twice and came back once. Here each cell row with a dirty cell is
   composed into a strip (cw x cell*s pixels, 184 KB on HDMI: it stays in the L2 cache) and copied to the
   framebuffer at once. The copy is hd_present's (0.3.178's one memcpy for a whole span, the boxes the C
   threads own, the dialog mask), so the framebuffer ends up byte for byte as it did: outside the w*s x h*s
   frame the shadow never held anything but zeros, so the strip is zeroed there. */
static uint16_t *r1_strip;                   /* the strip, grown as needed */
static int r1_cap;                           /* pixels allocated to it */
static volatile unsigned char r1_busy;       /* one composing thread at a time */

/* the strip for one frame (px pixels), locked until r1_give(); NULL when it cannot be allocated */
static uint16_t *r1_take(int px)
{
    while (__atomic_test_and_set(&r1_busy, __ATOMIC_ACQUIRE)) ;
    if (px > r1_cap) {
        uint16_t *p = (uint16_t *)realloc(r1_strip, (size_t)px * 2);
        if (!p) {
            __atomic_clear(&r1_busy, __ATOMIC_RELEASE);
            return NULL;
        }
        r1_strip = p;
        r1_cap = px;
    }
    return r1_strip;
}

static void r1_give(void) { __atomic_clear(&r1_busy, __ATOMIC_RELEASE); }

/* the dirty cells of cell row cy of base, scaled into the strip (stride cw): hd_blit's work for one cell
   row, the frame's row y * s at the strip's row y * s - cy * cell * s */
static void r1_scale(const uint8_t *base, int w, int h, const uint8_t *dr, int gw, int cell, int s,
                     uint16_t *strip, int cw, int cy, int chh)
{
    uint16_t row[4096];
    int y0 = cy * cell, y1 = y0 + cell < h ? y0 + cell : h, top = cy * cell * s;
    for (int c0 = 0; c0 < gw; ) {
        if (!dr[c0]) { c0++; continue; }
        int c1 = c0;
        while (c1 < gw && dr[c1]) c1++;
        int x0 = c0 * cell, x1 = c1 * cell < w ? c1 * cell : w;
        if ((x1 - x0) * s > 4096) {                 /* the row buffer: split a long span at a cell */
            int k = 4096 / s / cell;
            if (k < 1) return;                      /* s > 4096 / cell: not supported */
            c1 = c0 + k;
            x1 = c1 * cell;
        }
        c0 = c1;
        if (x0 * s >= cw) continue;
        int n = (x1 - x0) * s;
        if (x0 * s + n > cw) n = cw - x0 * s;
        for (int y = y0; y < y1 && y * s < chh; y++) {
            const uint8_t *p = base + ((size_t)y * w + x0) * 3;
            int nx = x1 - x0;
            for (int x = 0; x < nx; x++, p += 3) {
                uint32_t v = pk(p[0], p[1], p[2]);
                uint32_t vv = v | (v << 16);         /* two scaled pixels per store */
                uint16_t *r = row + x * s;
                int k = 0;
                for (; k < s - 1; k += 2) memcpy(r + k, &vv, 4);
                if (k < s) { uint16_t v16 = (uint16_t)v; memcpy(r + k, &v16, 2); }
            }
            uint16_t *d = strip + (size_t)(y * s - top) * cw + x0 * s;
            for (int k = 0; k < s && y * s + k < chh; k++, d += cw)
                memcpy(d, row, (size_t)n * 2);
        }
    }
}

/* one overlay over the strip of cell row cy: hd_over's clipping, then only the frame rows [cy * cs, y1)
   of it. over_rows draws into the strip as into a framebuffer whose row 0 is the frame's row cy * cs. */
static void r1_over(const uint8_t *m, int ch, int mw, int mh, int dx, int dy, int r, int g, int b,
                    const uint8_t *base, int w, int h, const uint8_t *dirty, int gw, int cell, int s,
                    uint16_t *strip, int cw, int chh, int cy, int y1)
{
    int cs = cell * s, HW = w * s < cw ? w * s : cw, HH = h * s < chh ? h * s : chh;
    int j0 = dy < 0 ? -dy : 0, j1 = dy + mh > HH ? HH - dy : mh;
    int i0 = dx < 0 ? -dx : 0, i1 = dx + mw > HW ? HW - dx : mw;
    if (j0 < cy * cs - dy) j0 = cy * cs - dy;
    if (j1 > y1 - dy) j1 = y1 - dy;
    if (j0 >= j1 || i0 >= i1) return;
    over_rows(ch, m, mw, dx, dy, j0, j1, i0, i1, r, g, b, base, w, dirty, gw, cs, s, strip, cw, 0, -cy * cs);
}

/* the dirty span [a, b) of one cell row (frame rows [y0, y1), the strip's rows 0..) to the framebuffer,
   as hd_present copies it from the shadow: 0.3.178's one memcpy for a whole span, else a row at a
   time less the boxes the C threads own, and the dialog mask over them. fw x fh is the w*s x h*s frame. */
static void r1_present(uint16_t *strip, uint16_t *fb, int stride, int ox, int oy, int cw,
                       int fw, int fh, int y0, int y1, int a, int b)
{
    if (y1 > fh || b > fw)                          /* what the shadow held outside the frame: zeros */
        for (int y = y0; y < y1; y++) {
            uint16_t *sp = strip + (size_t)(y - y0) * cw;
            if (y >= fh) memset(sp + a, 0, (size_t)(b - a) * 2);
            else if (b > fw) memset(sp + fw, 0, (size_t)(b - fw) * 2);
        }
    int whole = stride == cw && a == 0 && b == cw;  /* only a full-width span is contiguous */
    if (whole)
        for (int k = 0; k < OWN_N; k++)
            if (y0 < own[k][3] && own[k][1] < y1 && own[k][2] > a && own[k][0] < b) { whole = 0; break; }
    if (whole) {
        fput(fb + (size_t)(oy + y0) * stride + ox + a, strip + a, (y1 - y0) * (b - a));   /* CZDJ_HDPAGES-aware */
        return;
    }
    for (int y = y0; y < y1; y++) {
        const uint16_t *s = strip + (size_t)(y - y0) * cw;
        uint16_t *q = fb + (size_t)(oy + y) * stride + ox;
        int cur = a;
        for (int k = 0; k < OWN_N; k++) {
            int x0 = own[k][0], x1 = own[k][2];
            if (y < own[k][1] || y >= own[k][3] || x1 <= cur || x0 >= b) continue;
            if (x0 > cur) { fput(q + cur, s + cur, x0 - cur); cur = x0; }
            cur = x1;
            if (cur >= b) break;
        }
        if (cur < b) fput(q + cur, s + cur, b - cur);
        int m0 = msk[0] > a ? msk[0] : a, m1 = msk[2] < b ? msk[2] : b;
        if (y >= msk[1] && y < msk[3] && m0 < m1)    /* 0.8.49: a dialog over owned boxes */
            fput(q + m0, s + m0, m1 - m0);
    }
}

/* the dirty cells of a frame (dirty as hd_frame / hd_frame_r left it, n of them) composed into the
   framebuffer at (ox, oy): one cell row at a time, through the strip */
static int r1_draw(const uint8_t *base, int w, int h, int cell, int s, const uint8_t *dirty, int n,
                   int no, const int32_t *oi, const uint8_t *const *op,
                   uint16_t *fb, int stride, int ox, int oy, int cw, int chh)
{
    int gw = (w + cell - 1) / cell, gh = (h + cell - 1) / cell, cs = cell * s, fw = w * s, fh = h * s;
    uint16_t *strip = cw > 0 && cs > 0 && cw <= (1 << 20) ? r1_take(cw * cs) : NULL;
    if (!strip) {                                   /* no strip: as before, straight into the framebuffer */
        hd_blit(base, w, h, dirty, cell, s, fb, stride, ox, oy, cw, chh);
        for (int k = 0; k < no; k++) {
            const int32_t *o = oi + k * 8;
            hd_over(op[k], o[0], o[1], o[2], o[3], o[4], o[5], o[6], o[7], base, w, h, dirty, cell, s,
                    fb, stride, ox, oy, cw, chh);
        }
        return n;
    }
    for (int cy = 0; cy < gh && cy * cs < chh; cy++) {
        const uint8_t *dr = dirty + cy * gw;
        int y0 = cy * cs, y1 = (cy + 1) * cs < chh ? (cy + 1) * cs : chh, any = 0;
        for (int c = 0; c < gw && !any; c++) any = dr[c];
        if (!any) continue;
        r1_scale(base, w, h, dr, gw, cell, s, strip, cw, cy, chh);
        for (int k = 0; k < no; k++) {
            const int32_t *o = oi + k * 8;
            r1_over(op[k], o[0], o[1], o[2], o[3], o[4], o[5], o[6], o[7], base, w, h, dirty, gw, cell, s,
                    strip, cw, chh, cy, y1);
        }
        for (int c0 = 0; c0 < gw; ) {
            if (!dr[c0]) { c0++; continue; }
            int c1 = c0;
            while (c1 < gw && dr[c1]) c1++;
            int a = c0 * cs, b = c1 * cs < cw ? c1 * cs : cw;
            c0 = c1;
            if (a < b) r1_present(strip, fb, stride, ox, oy, cw, fw, fh, y0, y1, a, b);
        }
    }
    r1_give();
    return n;
}

/* 0.8.67: hd_frame_r and hd_frame with the frame composed into the framebuffer in one pass, no off-screen
   frame; the arguments are theirs. An older app keeps calling the two. Each starts as its model does, so
   base, prev and dirty change the same way; with a cw of 0 the model's blit skips every span. */
EXPORT int hd_frame_r1(uint8_t *base, uint8_t *prev, int w, int h, int cell, int s, uint8_t *dirty, int first,
                       int nr, const int32_t *rects,
                       int nm, const int32_t *mk,
                       int no, const int32_t *oi, const uint8_t *const *op,
                       uint16_t *fb, int stride, int ox, int oy, int cw, int chh)
{
    int n = hd_frame_r(base, prev, w, h, cell, s, dirty, first, nr, rects, nm, mk, 0, oi, op, fb, stride, ox, oy,
                       0, chh);
    return n ? r1_draw(base, w, h, cell, s, dirty, n, no, oi, op, fb, stride, ox, oy, cw, chh) : 0;
}

EXPORT int hd_frame1(const uint8_t *src, uint8_t *base, uint8_t *prev, int w, int h, int cell, int s, uint8_t *dirty,
                     int first, int nu, const int32_t *ui, const uint8_t *const *up,
                     int nm, const int32_t *mk,
                     int no, const int32_t *oi, const uint8_t *const *op,
                     uint16_t *fb, int stride, int ox, int oy, int cw, int chh)
{
    int n = hd_frame(src, base, prev, w, h, cell, s, dirty, first, nu, ui, up, nm, mk, 0, oi, op, fb, stride, ox, oy,
                     0, chh);
    return n ? r1_draw(base, w, h, cell, s, dirty, n, no, oi, op, fb, stride, ox, oy, cw, chh) : 0;
}

/* ---- CZDJ_HDDRM (0.8.66 prototype, default off; docs/perf-research/HDDRM.md) --------------------------
   Present the HDMI picture from two DRM dumb buffers on a plane instead of writing /dev/fb0, so vc4-drm's
   fbdev-emulation copy per frame disappears. hd_drm_open(w, h) takes the HDMI CRTC itself (drmSetMaster,
   like hvs_mirror), prefers its primary plane (the plane fbdev was scanning, so nothing extra is scanned
   under ours) and falls back to a free overlay, then creates two w x h RGB565 dumb buffers. On ANY error
   it cleans up and returns 0 having touched nothing: the caller stays on fbdev.
   Writers never change: NativeOut's present and the scroller/jog threads are pointed at hd_drm_back();
   the run loops re-fetch it every tick (hdrm_begin/end also keep hd_drm_flip() from committing while a
   tick is drawing). hd_drm_flip() commits the back buffer (atomic + page-flip event where the plane
   exposes every property, legacy SetPlane otherwise) and swaps back/front. Because only dirty cells are
   presented, the caller ORs the previous frame's dirty cells in (NativeOut.dlag: each buffer is then
   presented the union of the last two frames' cells); hdrm_gen is bumped per flip and the lanes' "already
   on screen" checks key on it, so a still box is redrawn into the new back buffer. A failed commit falls
   back inside C to single-buffer mode (same buffer kept as back and front, -1 once) rather than unmapping
   under the threads; hd_drm_close() must only be called with the draw threads stopped (czdj.py does).
   hd_drm_fake_open allocates the same pair with malloc: the PC test drives the flip/lag/gen logic with it.
   Linux needs no libdrm headers or -ldrm: the structs below are hvs_mirror's, libdrm is dlopen()ed. */
static volatile int hdrm_gen;                 /* bumped per flip: lanes redraw into the new back buffer */
static volatile int hdrm_draws;               /* draw ticks in flight (the run loops) */
static int hdrm_on, hdrm_fake, hdrm_single, hdrm_w, hdrm_h, hdrm_front, hdrm_back;
static uint16_t *hdrm_buf[2];
static size_t hdrm_pitch[2];

static void hdrm_sleep_us(int us)
{
#ifdef _WIN32
    Sleep((DWORD)(us / 1000 > 0 ? us / 1000 : 1));
#else
    struct timespec ts = {0, (long)us * 1000};
    nanosleep(&ts, NULL);
#endif
}

static inline void hdrm_begin(void) { if (hdrm_on) __atomic_add_fetch(&hdrm_draws, 1, __ATOMIC_RELAXED); }
static inline void hdrm_end(void) { if (hdrm_on) __atomic_sub_fetch(&hdrm_draws, 1, __ATOMIC_RELAXED); }

/* the run loops' target for this tick: the current back buffer when DRM is on, else the caller's fb.
   Call between hdrm_begin() and the draw, so a flip cannot slip between the fetch and the begin. */
static inline void hdrm_target(uint16_t *fb, int stride, uint16_t **ofb, int *ostride)
{
    *ofb = fb;
    *ostride = stride;
    if (hdrm_on && hdrm_buf[hdrm_back]) {
        *ofb = hdrm_buf[hdrm_back];
        *ostride = (int)(hdrm_pitch[hdrm_back] / 2);
    }
}

EXPORT void *hd_drm_back(int *stride_px)              /* the buffer to draw into, or NULL (fbdev as before) */
{
    if (!hdrm_on) return NULL;
    if (stride_px) *stride_px = (int)(hdrm_pitch[hdrm_back] / 2);
    return hdrm_buf[hdrm_back];
}

EXPORT void *hd_drm_front(int *stride_px)             /* the buffer on the glass (recorder mirror, shots) */
{
    if (!hdrm_on) return NULL;
    if (stride_px) *stride_px = (int)(hdrm_pitch[hdrm_front] / 2);
    return hdrm_buf[hdrm_front];
}

EXPORT int hd_drm_fake_open(int w, int h)             /* PC tests: the same double buffer, malloc instead */
{
    if (hdrm_on || w <= 0 || h <= 0) return 0;
    for (int i = 0; i < 2; i++) {
        hdrm_buf[i] = malloc((size_t)w * h * 2);
        if (!hdrm_buf[i]) { for (int k = 0; k < i; k++) { free(hdrm_buf[k]); hdrm_buf[k] = NULL; } return 0; }
        memset(hdrm_buf[i], 0, (size_t)w * h * 2);
        hdrm_pitch[i] = (size_t)w * 2;
    }
    hdrm_w = w; hdrm_h = h; hdrm_front = 1; hdrm_back = 0;
    hdrm_fake = 1; hdrm_single = 0; hdrm_gen = 0; hdrm_on = 1;
    return 1;
}

#ifndef _WIN32
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <sys/mman.h>
#include <unistd.h>

#define HDRM_FORMAT_RGB565 ((uint32_t)'R' | ((uint32_t)'G' << 8) | ((uint32_t)'1' << 16) | ((uint32_t)'6' << 24))
#define HDRM_PLANE_OVERLAY 0
#define HDRM_PLANE_PRIMARY 1
#define HDRM_PLANE_CURSOR  2
#define HDRM_OBJ_PLANE 0xeeeeeeeeu
#define HDRM_CAP_UNIVERSAL 2
#define HDRM_CAP_ATOMIC 3
#define HDRM_ATOMIC_NONBLOCK 0x0200
#define HDRM_FLIP_EVENT 0x01
#define HDRM_IOWR(nr, type) _IOWR('d', nr, type)

typedef struct { uint32_t clock; uint16_t hdisplay, hsync_start, hsync_end, htotal, hskew;
                 uint16_t vdisplay, vsync_start, vsync_end, vtotal, vscan; uint32_t vrefresh, flags, type;
                 char name[32]; } hdrm_mode_t;
typedef struct { int count_fbs; uint32_t *fbs; int count_crtcs; uint32_t *crtcs;
                 int count_connectors; uint32_t *connectors; int count_encoders; uint32_t *encoders;
                 uint32_t min_width, max_width, min_height, max_height; } hdrm_res_t;
typedef struct { uint32_t crtc_id, buffer_id, x, y, width, height; int mode_valid;
                 hdrm_mode_t mode; int gamma_size; } hdrm_crtc_t;
typedef struct { uint32_t encoder_id, encoder_type, crtc_id, possible_crtcs, possible_clones; } hdrm_enc_t;
typedef struct { uint32_t connector_id, encoder_id, connector_type, connector_type_id; int connection;
                 uint32_t mmWidth, mmHeight; int subpixel; int count_modes; hdrm_mode_t *modes;
                 int count_props; uint32_t *props; uint64_t *prop_values;
                 int count_encoders; uint32_t *encoders; } hdrm_conn_t;
typedef struct { uint32_t prop_id, flags; char name[32]; int count_values; uint64_t *values;
                 int count_enums; void *enums; int count_blobs; uint32_t *blob_ids; } hdrm_prop_t;
typedef struct { uint32_t count_props; uint32_t *props; uint64_t *prop_values; } hdrm_objprops_t;
typedef struct { uint32_t count_formats; uint32_t *formats; uint32_t plane_id, crtc_id, fb_id;
                 uint32_t crtc_x, crtc_y, x, y, possible_crtcs; uint32_t gamma_size; } hdrm_plane_t;
typedef struct hdrm_atomic_req hdrm_atomic_req_t;
typedef struct { int version;
                 void (*vblank_handler)(int, unsigned, unsigned, unsigned, void *);
                 void (*page_flip_handler)(int, unsigned, unsigned, unsigned, void *);
                 void (*page_flip_handler2)(int, unsigned, unsigned, unsigned, unsigned, void *);
                 void (*sequence_handler)(int, uint64_t, uint64_t, uint64_t); } hdrm_evctx_t;
struct hdrm_create_dumb { uint32_t height, width, bpp, flags, handle, pitch; uint64_t size; };
struct hdrm_map_dumb { uint32_t handle, pad; uint64_t offset; };
#define HDRM_IOCTL_CREATE_DUMB HDRM_IOWR(0xB2, struct hdrm_create_dumb)
#define HDRM_IOCTL_MAP_DUMB    HDRM_IOWR(0xB3, struct hdrm_map_dumb)

#define HDRM_FUNCS(X) \
    X(drmIoctl, int, (int, unsigned long, void *)) \
    X(drmClose, int, (int)) \
    X(drmSetMaster, int, (int)) \
    X(drmDropMaster, int, (int)) \
    X(drmSetClientCap, int, (int, uint64_t, uint64_t)) \
    X(drmHandleEvent, int, (int, hdrm_evctx_t *)) \
    X(drmModeGetResources, hdrm_res_t *, (int)) \
    X(drmModeFreeResources, void, (hdrm_res_t *)) \
    X(drmModeGetConnector, hdrm_conn_t *, (int, uint32_t)) \
    X(drmModeFreeConnector, void, (hdrm_conn_t *)) \
    X(drmModeGetEncoder, hdrm_enc_t *, (int, uint32_t)) \
    X(drmModeFreeEncoder, void, (hdrm_enc_t *)) \
    X(drmModeGetCrtc, hdrm_crtc_t *, (int, uint32_t)) \
    X(drmModeFreeCrtc, void, (hdrm_crtc_t *)) \
    X(drmModeSetCrtc, int, (int, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t *, int, hdrm_mode_t *)) \
    X(drmModeAddFB, int, (int, uint32_t, uint32_t, uint8_t, uint8_t, uint32_t, uint32_t, uint32_t *)) \
    X(drmModeRmFB, int, (int, uint32_t)) \
    X(drmModeDestroyDumbBuffer, int, (int, uint32_t)) \
    X(drmModeSetPlane, int, (int, uint32_t, uint32_t, uint32_t, uint32_t, int32_t, int32_t, \
                             uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t)) \
    X(drmModeGetPlaneResources, void *, (int)) \
    X(drmModeFreePlaneResources, void, (void *)) \
    X(drmModeGetPlane, hdrm_plane_t *, (int, uint32_t)) \
    X(drmModeFreePlane, void, (hdrm_plane_t *)) \
    X(drmModeObjectGetProperties, hdrm_objprops_t *, (int, uint32_t, uint32_t)) \
    X(drmModeFreeObjectProperties, void, (hdrm_objprops_t *)) \
    X(drmModeGetProperty, hdrm_prop_t *, (int, uint32_t)) \
    X(drmModeFreeProperty, void, (hdrm_prop_t *)) \
    X(drmModeAtomicAlloc, hdrm_atomic_req_t *, (void)) \
    X(drmModeAtomicFree, void, (hdrm_atomic_req_t *)) \
    X(drmModeAtomicAddProperty, int, (hdrm_atomic_req_t *, uint32_t, uint32_t, uint64_t)) \
    X(drmModeAtomicCommit, int, (int, hdrm_atomic_req_t *, uint32_t, void *))
#define HDRM_DECL(name, ret, args) static ret (*name) args;
HDRM_FUNCS(HDRM_DECL)
#undef HDRM_DECL

typedef struct { int ok; uint32_t fb_id, crtc_id, src_x, src_y, src_w, src_h, crtc_x, crtc_y, crtc_w, crtc_h; } hdrm_aprops_t;

static void *hdrm_dl;
static int hdrm_fd = -1, hdrm_master, hdrm_atomic_ok, hdrm_plane_taken, hdrm_flip_pending, hdrm_nbuf;
static uint32_t hdrm_conn, hdrm_crtc, hdrm_plane, hdrm_fb[2], hdrm_handle[2];
static int hdrm_dx, hdrm_dy;
static hdrm_mode_t hdrm_mode;
static hdrm_res_t *hdrm_res;
static hdrm_crtc_t *hdrm_old;
static hdrm_plane_t *hdrm_saved_plane;
static hdrm_aprops_t hdrm_ap;
static hdrm_evctx_t hdrm_evctx;
static size_t hdrm_len[2];

static void hdrm_flip_cb(int fd, unsigned seq, unsigned sec, unsigned usec, void *data)
{
    (void)fd; (void)seq; (void)sec; (void)usec; (void)data;
    hdrm_flip_pending = 0;
}

static int hdrm_load_libdrm(void)
{
    static const char *const sonames[] = {"libdrm.so.2", "libdrm.so"};
    for (size_t i = 0; i < sizeof sonames / sizeof sonames[0] && !hdrm_dl; i++)
        hdrm_dl = dlopen(sonames[i], RTLD_NOW | RTLD_LOCAL);
    if (!hdrm_dl) return 0;
    int ok = 1;
#define HDRM_RESOLVE(name, ret, args) \
    if (!(name = (ret (*) args)dlsym(hdrm_dl, #name))) ok = 0;
    HDRM_FUNCS(HDRM_RESOLVE)
#undef HDRM_RESOLVE
    return ok;
}

static void hdrm_inspect_plane(uint32_t plane_id, int *type, hdrm_aprops_t *ap)
{
    hdrm_objprops_t *props = drmModeObjectGetProperties(hdrm_fd, plane_id, HDRM_OBJ_PLANE);
    *type = -1;
    if (ap) memset(ap, 0, sizeof *ap);
    if (!props) return;
    for (uint32_t i = 0; i < props->count_props; i++) {
        hdrm_prop_t *p = drmModeGetProperty(hdrm_fd, props->props[i]);
        if (!p) continue;
        const char *name = p->name;
        if (!strcmp(name, "type")) *type = (int)props->prop_values[i];
        else if (ap) {
            if (!strcmp(name, "FB_ID")) ap->fb_id = p->prop_id;
            else if (!strcmp(name, "CRTC_ID")) ap->crtc_id = p->prop_id;
            else if (!strcmp(name, "SRC_X")) ap->src_x = p->prop_id;
            else if (!strcmp(name, "SRC_Y")) ap->src_y = p->prop_id;
            else if (!strcmp(name, "SRC_W")) ap->src_w = p->prop_id;
            else if (!strcmp(name, "SRC_H")) ap->src_h = p->prop_id;
            else if (!strcmp(name, "CRTC_X")) ap->crtc_x = p->prop_id;
            else if (!strcmp(name, "CRTC_Y")) ap->crtc_y = p->prop_id;
            else if (!strcmp(name, "CRTC_W")) ap->crtc_w = p->prop_id;
            else if (!strcmp(name, "CRTC_H")) ap->crtc_h = p->prop_id;
        }
        drmModeFreeProperty(p);
    }
    drmModeFreeObjectProperties(props);
    if (ap)
        ap->ok = ap->fb_id && ap->crtc_id && ap->src_x && ap->src_y && ap->src_w && ap->src_h
              && ap->crtc_x && ap->crtc_y && ap->crtc_w && ap->crtc_h;
}

static int hdrm_crtc_index(void)
{
    for (int i = 0; i < hdrm_res->count_crtcs; i++)
        if (hdrm_res->crtcs[i] == hdrm_crtc) return i;
    return -1;
}

static int hdrm_find_crtc(void)                     /* HDMI connector; exact fb size preferred */
{
    for (int i = 0; i < hdrm_res->count_connectors; i++) {
        hdrm_conn_t *cn = drmModeGetConnector(hdrm_fd, hdrm_res->connectors[i]);
        if (!cn) continue;
        int hdmi = cn->connector_type == 11 || cn->connector_type == 12;   /* HDMIA/HDMIB */
        if (!hdmi || cn->connection != 1 /* CONNECTED */ || !cn->count_modes) { drmModeFreeConnector(cn); continue; }
        int best = -1, exact = -1;
        for (int m = 0; m < cn->count_modes; m++) {
            hdrm_mode_t *mi = &cn->modes[m];
            if (mi->hdisplay == (uint16_t)hdrm_w && mi->vdisplay == (uint16_t)hdrm_h) exact = m;
            if (mi->hdisplay < (uint16_t)hdrm_w || mi->vdisplay < (uint16_t)hdrm_h) continue;
            if (best < 0 || mi->vrefresh > cn->modes[best].vrefresh
                || (mi->vrefresh == cn->modes[best].vrefresh
                    && (int)mi->hdisplay * mi->vdisplay > (int)cn->modes[best].hdisplay * cn->modes[best].vdisplay))
                best = m;
        }
        if (exact >= 0) best = exact;
        if (best < 0) { drmModeFreeConnector(cn); continue; }
        uint32_t crtc = 0;
        hdrm_enc_t *e = cn->encoder_id ? drmModeGetEncoder(hdrm_fd, cn->encoder_id) : NULL;
        if (e) { crtc = e->crtc_id; drmModeFreeEncoder(e); }
        if (!crtc)
            for (int k = 0; k < hdrm_res->count_encoders && !crtc; k++) {
                e = drmModeGetEncoder(hdrm_fd, hdrm_res->encoders[k]);
                if (!e) continue;
                for (int j = 0; j < cn->count_encoders; j++)
                    if (cn->encoders[j] == e->encoder_id && e->crtc_id) { crtc = e->crtc_id; break; }
                drmModeFreeEncoder(e);
            }
        if (crtc) { hdrm_conn = cn->connector_id; hdrm_crtc = crtc; hdrm_mode = cn->modes[best]; }
        drmModeFreeConnector(cn);
        if (hdrm_crtc) return 0;
    }
    return -1;
}

static int hdrm_find_plane(void)                    /* primary (fbdev's own plane) first, then overlay */
{
    struct { uint32_t count; uint32_t *planes; } *pr = drmModeGetPlaneResources(hdrm_fd);
    if (!pr) return -1;
    int ci = hdrm_crtc_index();
    hdrm_plane_t *best = NULL;
    hdrm_aprops_t best_ap = {0};
    int best_score = -1;
    for (uint32_t i = 0; i < pr->count; i++) {
        hdrm_plane_t *p = drmModeGetPlane(hdrm_fd, pr->planes[i]);
        if (!p) continue;
        int rgb = 0;
        for (uint32_t k = 0; k < p->count_formats; k++)
            if (p->formats[k] == HDRM_FORMAT_RGB565) rgb = 1;
        int type = -1;
        hdrm_aprops_t ap = {0};
        int usable = rgb && ci >= 0 && ci < 32 && (p->possible_crtcs & (1u << ci))
                  && (!p->crtc_id || p->crtc_id == hdrm_crtc);
        if (usable) {
            hdrm_inspect_plane(p->plane_id, &type, &ap);
            if (type == HDRM_PLANE_CURSOR) usable = 0;
        }
        int score = type == HDRM_PLANE_PRIMARY ? 3 : type == HDRM_PLANE_OVERLAY ? 2 : 1;
        if (usable && score > best_score) {
            if (best) drmModeFreePlane(best);
            best = p; best_ap = ap; best_score = score;
        } else
            drmModeFreePlane(p);
    }
    drmModeFreePlaneResources(pr);
    if (!best) return -1;
    hdrm_saved_plane = best;
    hdrm_plane = best->plane_id;
    hdrm_ap = best_ap;
    return 0;
}

static int hdrm_make_buffers(void)
{
    struct hdrm_create_dumb creq;
    memset(&creq, 0, sizeof creq);
    creq.width = (uint32_t)hdrm_w;
    creq.height = (uint32_t)hdrm_h;
    creq.bpp = 16;
    for (int i = 0; i < 2; i++) {
        if (drmIoctl(hdrm_fd, HDRM_IOCTL_CREATE_DUMB, &creq)) return -1;
        hdrm_nbuf = i + 1;
        hdrm_handle[i] = creq.handle;
        hdrm_pitch[i] = creq.pitch;
        if (creq.pitch < (size_t)hdrm_w * 2 || creq.size < (uint64_t)creq.pitch * creq.height) return -1;
        if (drmModeAddFB(hdrm_fd, (uint32_t)hdrm_w, (uint32_t)hdrm_h, 16, 16, creq.pitch,
                         creq.handle, &hdrm_fb[i])) return -1;
        struct hdrm_map_dumb mreq;
        memset(&mreq, 0, sizeof mreq);
        mreq.handle = creq.handle;
        if (drmIoctl(hdrm_fd, HDRM_IOCTL_MAP_DUMB, &mreq)) return -1;
        hdrm_len[i] = creq.size;
        hdrm_buf[i] = mmap(NULL, hdrm_len[i], PROT_READ | PROT_WRITE, MAP_SHARED, hdrm_fd, mreq.offset);
        if (hdrm_buf[i] == MAP_FAILED) { hdrm_buf[i] = NULL; return -1; }
        memset(hdrm_buf[i], 0, hdrm_len[i]);
    }
    return 0;
}

static hdrm_atomic_req_t *hdrm_build_req(uint32_t fb_id)
{
    hdrm_atomic_req_t *r = drmModeAtomicAlloc();
    if (!r) return NULL;
    struct { uint32_t prop; uint64_t val; } p[] = {
        {hdrm_ap.fb_id, fb_id}, {hdrm_ap.crtc_id, hdrm_crtc},
        {hdrm_ap.src_x, 0}, {hdrm_ap.src_y, 0},
        {hdrm_ap.src_w, (uint64_t)(uint32_t)hdrm_w << 16}, {hdrm_ap.src_h, (uint64_t)(uint32_t)hdrm_h << 16},
        {hdrm_ap.crtc_x, (uint64_t)(uint32_t)hdrm_dx}, {hdrm_ap.crtc_y, (uint64_t)(uint32_t)hdrm_dy},
        {hdrm_ap.crtc_w, (uint64_t)(uint32_t)hdrm_w}, {hdrm_ap.crtc_h, (uint64_t)(uint32_t)hdrm_h},
    };
    for (size_t i = 0; i < sizeof p / sizeof p[0]; i++)
        if (drmModeAtomicAddProperty(r, hdrm_plane, p[i].prop, p[i].val) < 0) {
            drmModeAtomicFree(r);
            return NULL;
        }
    return r;
}

static int hdrm_set_plane(uint32_t fb_id)
{
    return drmModeSetPlane(hdrm_fd, hdrm_plane, hdrm_crtc, fb_id, 0,
                           hdrm_dx, hdrm_dy, (uint32_t)hdrm_w, (uint32_t)hdrm_h, 0, 0,
                           (uint32_t)hdrm_w << 16, (uint32_t)hdrm_h << 16);
}

static int hdrm_drain(int timeout_ms)               /* 1 once no flip is pending */
{
    struct timespec t0;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    long long deadline = (long long)t0.tv_sec * 1000 + t0.tv_nsec / 1000000 + timeout_ms;
    while (hdrm_flip_pending) {
        struct pollfd pfd = {hdrm_fd, POLLIN, 0};
        int rc = poll(&pfd, 1, 20);
        if (rc < 0) { if (errno == EINTR) continue; break; }
        if (rc > 0 && (pfd.revents & POLLIN)) drmHandleEvent(hdrm_fd, &hdrm_evctx);
        clock_gettime(CLOCK_MONOTONIC, &t0);
        if ((long long)t0.tv_sec * 1000 + t0.tv_nsec / 1000000 > deadline) break;
    }
    return !hdrm_flip_pending;
}

static void hdrm_linux_cleanup(int restore)
{
    if (hdrm_fd >= 0) {
        hdrm_drain(250);
        if (restore && hdrm_plane_taken)
            drmModeSetPlane(hdrm_fd, hdrm_plane, hdrm_crtc, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0);
        if (restore && hdrm_old && hdrm_old->buffer_id && hdrm_conn) {
            uint32_t conns[1] = {hdrm_conn};
            drmModeSetCrtc(hdrm_fd, hdrm_crtc, hdrm_old->buffer_id, hdrm_old->x, hdrm_old->y,
                           conns, 1, &hdrm_old->mode);
        }
        for (int i = 0; i < hdrm_nbuf; i++) {
            if (hdrm_buf[i]) munmap(hdrm_buf[i], hdrm_len[i]);
            hdrm_buf[i] = NULL;
            if (hdrm_fb[i]) drmModeRmFB(hdrm_fd, hdrm_fb[i]);
            hdrm_fb[i] = 0;
            if (hdrm_handle[i]) drmModeDestroyDumbBuffer(hdrm_fd, hdrm_handle[i]);
            hdrm_handle[i] = 0;
        }
        hdrm_nbuf = 0;
    }
    if (hdrm_old) drmModeFreeCrtc(hdrm_old);
    hdrm_old = NULL;
    if (hdrm_saved_plane) drmModeFreePlane(hdrm_saved_plane);
    hdrm_saved_plane = NULL;
    if (hdrm_res) drmModeFreeResources(hdrm_res);
    hdrm_res = NULL;
    if (hdrm_master && hdrm_fd >= 0) drmDropMaster(hdrm_fd);
    hdrm_master = 0;
    if (hdrm_fd >= 0) drmClose(hdrm_fd);
    hdrm_fd = -1;
    hdrm_plane_taken = 0;
    hdrm_flip_pending = 0;
    hdrm_on = 0;
}

static int hdrm_linux_open(int w, int h)
{
    hdrm_w = w; hdrm_h = h;
    if (!hdrm_load_libdrm()) return 0;
    hdrm_fd = open("/dev/dri/card0", O_RDWR | O_CLOEXEC);
    if (hdrm_fd < 0) return 0;
    if (drmSetMaster(hdrm_fd)) { hdrm_linux_cleanup(0); return 0; }
    hdrm_master = 1;
    drmSetClientCap(hdrm_fd, HDRM_CAP_UNIVERSAL, 1);
    if (!drmSetClientCap(hdrm_fd, HDRM_CAP_ATOMIC, 1)) {
        hdrm_atomic_ok = 1;
        memset(&hdrm_evctx, 0, sizeof hdrm_evctx);
        hdrm_evctx.version = 4;
        hdrm_evctx.page_flip_handler = hdrm_flip_cb;
    }
    hdrm_res = drmModeGetResources(hdrm_fd);
    if (!hdrm_res || hdrm_find_crtc()) { hdrm_linux_cleanup(0); return 0; }
    hdrm_dx = ((int)hdrm_mode.hdisplay - w) / 2;
    hdrm_dy = ((int)hdrm_mode.vdisplay - h) / 2;
    hdrm_old = drmModeGetCrtc(hdrm_fd, hdrm_crtc);
    if (!hdrm_old || hdrm_find_plane() || hdrm_make_buffers()) { hdrm_linux_cleanup(0); return 0; }
    int done = 0;
    if (hdrm_atomic_ok && hdrm_ap.ok) {
        hdrm_atomic_req_t *r = hdrm_build_req(hdrm_fb[0]);
        int rc = r ? drmModeAtomicCommit(hdrm_fd, r, 0, NULL) : -1;
        if (r) drmModeAtomicFree(r);
        done = !rc;
    }
    if (!done) done = !hdrm_set_plane(hdrm_fb[0]);
    if (!done) { hdrm_linux_cleanup(0); return 0; }
    hdrm_plane_taken = 1;
    hdrm_front = 0; hdrm_back = 1;
    hdrm_single = 0; hdrm_gen = 0; hdrm_fake = 0; hdrm_on = 1;
    return 1;
}

static int hdrm_linux_flip(void)                    /* hdrm_on, draws drained by the caller */
{
    int nf = hdrm_back;
    if (hdrm_flip_pending && !hdrm_drain(40)) hdrm_atomic_ok = 0;
    int ok = 0;
    if (hdrm_atomic_ok && hdrm_ap.ok) {
        hdrm_atomic_req_t *r = hdrm_build_req(hdrm_fb[nf]);
        hdrm_flip_pending = 1;
        int rc = r ? drmModeAtomicCommit(hdrm_fd, r, HDRM_ATOMIC_NONBLOCK | HDRM_FLIP_EVENT, NULL) : -1;
        if (r) drmModeAtomicFree(r);
        if (!rc) ok = 1;
        else { hdrm_flip_pending = 0; hdrm_atomic_ok = 0; }
    }
    if (!ok && hdrm_set_plane(hdrm_fb[nf])) {
        hdrm_single = 1;                            /* keep rendering into the displayed buffer */
        hdrm_back = hdrm_front;
        return -1;
    }
    hdrm_front = nf;
    hdrm_back = 1 - nf;
    hdrm_gen++;
    return 1;
}
#endif /* !_WIN32 */

EXPORT int hd_drm_open(int w, int h)                /* 1: plane live; 0: stay on fbdev (untouched) */
{
#ifdef _WIN32
    (void)w; (void)h;
    return 0;
#else
    if (hdrm_on || w <= 0 || h <= 0) return 0;
    return hdrm_linux_open(w, h);
#endif
}

EXPORT int hd_drm_single(void)                     /* CZDJ_HDDRM=2: draw straight into the shown buffer, no flips */
{
    if (!hdrm_on) return 0;
    hdrm_single = 1;
    hdrm_back = hdrm_front;
    return 1;
}

EXPORT void hd_drm_close(void)                      /* draw threads must be stopped first */
{
    if (!hdrm_on && hdrm_fake) return;
#ifdef _WIN32
    if (!hdrm_fake) { hdrm_on = 0; return; }
#else
    if (!hdrm_fake) { if (hdrm_fd >= 0 || hdrm_on) hdrm_linux_cleanup(1); hdrm_on = 0; return; }
#endif
    for (int i = 0; i < 2; i++) { free(hdrm_buf[i]); hdrm_buf[i] = NULL; hdrm_pitch[i] = 0; }
    hdrm_fake = hdrm_on = hdrm_single = 0;
}

EXPORT int hd_drm_flip(void)                        /* 1: flipped; 0: nothing (off/single); -1: commit failed */
{
    if (!hdrm_on || hdrm_single) return 0;
    int t = 0;
    while (hdrm_draws > 0 && t < 5000) { hdrm_sleep_us(100); t += 100; }
    if (hdrm_fake) {
        hdrm_front = hdrm_back;
        hdrm_back = 1 - hdrm_front;
        hdrm_gen++;
        return 1;
    }
#ifdef _WIN32
    return 0;
#else
    return hdrm_linux_flip();
#endif
}

EXPORT int hd_drm_sync(void)                        /* wait out a pending flip (screenshots); 1: none pending */
{
    if (!hdrm_on) return 0;
    if (hdrm_fake) return 1;
#ifdef _WIN32
    return 0;
#else
    return hdrm_drain(250);
#endif
}

/* 0.8.74 (CZDJ_C_MOTION): the deck motion numbers, handed over once a frame instead of four times.
   The wave lanes, the clock lanes, the HDMI jog and the panel jog all run on the same few numbers -- the heard
   position, its speed, the clock it was taken at, the loop, the grid, the tempo -- which Python re-derived and
   passed separately (hd_scroll_set, hd_clock_set, hd_jog_set, hd_pjog_set). Now Python keeps one array of
   2 * stride doubles in memory, gives it to czhdmi once (hd_motion_bind), writes a deck's stride numbers and
   bumps a counter (hd_motion_pub) once a frame, and the draw paths read what they need from there under a
   seqlock. Nothing else changes: the fixed arguments (pointers, place, look, colours) still come from the last
   hd_*_set call, and with nothing bound (an older Python, or the switch off) every path uses the numbers its
   last setter call carried, byte for byte as before. */
#define MO_N 16                  /* the numbers below are the ones used; the rest of the stride is spare */
#define MO_STRIDE 24             /* doubles a deck: what Python's array holds per deck */

/* 0: pos (s), 1: speed, 2: t0, 3: loop a, 4: loop b, 5: grid0, 6: spb (60 / bpm), 7: cue (s),
   8: dur (s), 9: tempo (%), 10: bpm, 11: bps (bpm / 60), 12: spin angle (deg), 13: spin deg/s,
   14: spin time, 15: the jog mark's full-res scale */

static double *mo_blk;                   /* the block, or NULL: not bound */
static int mo_stride;
static volatile int mo_seq;              /* bumped after each write: a reader copies twice and compares */

EXPORT int hd_motion_bind(double *blk, int stride)
{
    if (!blk || stride < MO_STRIDE) { mo_blk = NULL; mo_stride = 0; return 0; }
    mo_stride = stride;
    mo_blk = blk;
    return 1;
}

EXPORT void hd_motion_pub(void) { __atomic_add_fetch(&mo_seq, 1, __ATOMIC_RELEASE); }

/* deck k's numbers into out; 0 when nothing is bound (the caller then keeps its own) */
static int mo_read(int k, double *out)
{
    double *b = mo_blk;
    int st = mo_stride;
    if (!b || st < MO_STRIDE || k < 0 || k > 1) return 0;
    for (int tries = 0; tries < 8; tries++) {
        int s1 = __atomic_load_n(&mo_seq, __ATOMIC_ACQUIRE);
        for (int i = 0; i < MO_N; i++) out[i] = b[(size_t)k * st + i];
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        if (__atomic_load_n(&mo_seq, __ATOMIC_ACQUIRE) == s1) break;
    }
    return 1;                            /* a writer that never settles: use the last copy (a frame's worth) */
}

/* 0.3.94: the Twin CDJ waveforms on HDMI, drawn here at screen rate. Python gives each lane the play position
   and speed about once per UI frame; this thread runs the position on the clock and draws App.wave()'s picture
   at full resolution, so it scrolls by single HDMI pixels instead of s at a time.
   (mk94.py appends this file to czhdmi.c.) */
#define SC_W 1920
#define SC_H 240

typedef struct {
    int on, snap;
    int xa, xb, cx, y0, h, bw;           /* low-res: columns [xa, xb), playhead column, top row, height, bg width */
    const uint8_t *arr, *bg, *cols;      /* n x 4 wave data; h x bw x 3; 3 (low, mid, high) x h x 3 */
    int n, pps;
    double pos, speed, t0;               /* heard position (s) at CLOCK_MONOTONIC t0, seconds per second */
    double la, lb, grid0, spb, cue;      /* seconds; no loop: lb <= la */
    uint8_t cue_col[3];
    double p, tl;                        /* the drawn position and its time */
    int busy;                            /* 0.8.42: the scroller is drawing a copy of it, sc_lock released */
    int pic_gen;                         /* 0.8.62: bumped when a picture parameter below changes */
} lane_t;

static lane_t lanes[2];
static volatile int sc_stop;
/* 0.8.82: a late tick (less than 6 ms to its slot) used to draw at once, unsynced, wherever the scanout was:
   a moving bar line split or doubled on HDMI (flicker, worst while recording). Now it waits for the next
   vsync instead (skips one slot). hd_latesync(0) restores the old way; hd_late_count() counts them. */
static volatile int sc_latesync = 1;
static volatile uint32_t sc_late_n;
EXPORT void hd_latesync(int on) { sc_latesync = on; }
EXPORT uint32_t hd_late_count(void) { return sc_late_n; }
static int pic_gen;                      /* 0.8.62: hd_loop_col: every drawn picture is stale */

/* the moving numbers of one lane from the shared block (CZDJ_C_MOTION); 0: not bound, keep the lane's own.
   out (may be NULL): the clock lane's dur, tempo, bpm */
static int mo_lane(int k, lane_t *l, double *out)
{
    double m[MO_N];
    if (!mo_read(k, m)) return 0;
    l->pos = m[0]; l->speed = m[1]; l->t0 = m[2]; l->la = m[3]; l->lb = m[4];
    l->grid0 = m[5]; l->spb = m[6]; l->cue = m[7];
    if (out) { out[0] = m[8]; out[1] = m[9]; out[2] = m[10]; }
    return 1;
}

#ifdef _WIN32
static SRWLOCK sc_lock = SRWLOCK_INIT;
#define LOCK() AcquireSRWLockExclusive(&sc_lock)
#define UNLOCK() ReleaseSRWLockExclusive(&sc_lock)
static CONDITION_VARIABLE sc_cv = CONDITION_VARIABLE_INIT;
#define SC_WAIT() SleepConditionVariableSRW(&sc_cv, &sc_lock, INFINITE, 0)
#define SC_WAKE() WakeAllConditionVariable(&sc_cv)
static double sc_now(void) { return GetTickCount64() * 0.001; }
#else
static pthread_mutex_t sc_lock = PTHREAD_MUTEX_INITIALIZER;
#define LOCK() pthread_mutex_lock(&sc_lock)
#define UNLOCK() pthread_mutex_unlock(&sc_lock)
static pthread_cond_t sc_cv = PTHREAD_COND_INITIALIZER;
#define SC_WAIT() pthread_cond_wait(&sc_cv, &sc_lock)
#define SC_WAKE() pthread_cond_broadcast(&sc_cv)
static double sc_now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }
#endif

/* 0.8.65: when a draw thread last came back from the display's vertical sync, on the clock Python's
   time.monotonic reads, so the main loop can start its frame just after the threads' burst
   (CZDJ_VLOCK). 64-bit nanoseconds, stored atomically: the reader is another thread. 0: none yet. */
static uint64_t sc_vsync_ns;
#ifndef _WIN32                                  /* the Windows loops are clock-paced: no sync to record */
static void sc_vsync_at(double v) { __atomic_store_n(&sc_vsync_ns, (uint64_t)(v * 1e9), __ATOMIC_RELAXED); }
#endif
EXPORT double hd_vsync_time(void) { return (double)__atomic_load_n(&sc_vsync_ns, __ATOMIC_RELAXED) * 1e-9; }

/* 0.8.67: CZDJ_STAGGER=<jog ms>,<scroll ms>: after the vertical sync wakes a draw thread, hold it back by a
   fixed phase, so the wave, jog, HDMI compose and panel threads (all woken by the same edge) stop peaking on
   DRAM together. 0, the default, sleeps nothing: the pacing below is unchanged, byte for byte. Python clamps
   to 0..12 ms and so does hd_stagger_set; hd_stagger_get reports what a thread will use. */
static int sc_stag_ms[2];                       /* 0: the jog thread, 1: the wave / merged thread */

static void sc_stag_one(int *slot, int ms)
{
    __atomic_store_n(slot, ms < 0 ? 0 : (ms > 12 ? 12 : ms), __ATOMIC_RELAXED);
}

EXPORT void hd_stagger_set(int jog_ms, int scroll_ms)
{
    sc_stag_one(&sc_stag_ms[0], jog_ms);
    sc_stag_one(&sc_stag_ms[1], scroll_ms);
}

EXPORT int hd_stagger_get(int which)
{
    return __atomic_load_n(&sc_stag_ms[which & 1], __ATOMIC_RELAXED);
}

#ifndef _WIN32
/* The hold itself: an absolute sleep from the sync's own stamp (no drift), skipped when the thread's last pass
   left no room in a 60 fps frame, so the phase never costs a frame; a vsync that did not really wait (screen
   off: the clock paces instead) never staggers. The Windows loops are clock-paced, so they get none. */
static void sc_stag_wait(int which, double vs, double t0)
{
    int ms = __atomic_load_n(&sc_stag_ms[which], __ATOMIC_RELAXED);
    struct timespec ts;
    if (ms <= 0 || vs <= 0.0) return;
    if (sc_now() - t0 + ms * 0.001 > 0.015) return;          /* work + phase must fit 16.67 ms */
    ts.tv_sec = (time_t)vs;
    ts.tv_nsec = (long)((vs - (double)ts.tv_sec) * 1e9) + (long)ms * 1000000L;
    while (ts.tv_nsec >= 1000000000L) { ts.tv_nsec -= 1000000000L; ts.tv_sec++; }
    clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL);   /* a target already past returns at once */
}
#endif                                          /* the Windows loops are clock-paced */

/* 0.3.95: the Twin CDJ title and artist lines, scrolled by single HDMI pixels: a window onto a strip of
   len pixels (the text and its gap) that goes round, still for hold seconds at the start of each pass */
typedef struct {
    int on, x, y, w, h, len;              /* HDMI pixels */
    double t0, hold, rate;                /* rate: pixels per second */
    const uint16_t *src;                  /* h x len */
    long long drawn;                      /* the offset on the screen, -1: none */
} text_t;

static text_t texts[4];

/* v: x, y (HDMI pixels), w, h, len; d: t0, hold, rate; v == NULL: off */
EXPORT void hd_text_set(int k, const int32_t *v, const double *d, const uint16_t *src)
{
    if (k < 0 || k > 3) return;
    LOCK();
    text_t *t = &texts[k];
    int *o = (int *)own[2 + k];
    if (!v || v[2] < 1 || v[3] < 1 || v[4] <= v[2]) {
        t->on = 0;
        o[0] = o[1] = o[2] = o[3] = 0;
    } else {
        if (!t->on || t->src != src || t->x != v[0] || t->y != v[1]) t->drawn = -1;
        t->x = v[0]; t->y = v[1]; t->w = v[2]; t->h = v[3]; t->len = v[4];
        t->t0 = d[0]; t->hold = d[1]; t->rate = d[2]; t->src = src;
        o[0] = t->x; o[2] = t->x + t->w; o[1] = t->y; o[3] = t->y + t->h;
        t->on = 1;
    }
    UNLOCK();
}

#define SC_W_TX 1920
static int tx_draw(double now, uint16_t *fb, int stride, int ox, int oy, int cw, int chh)
{
    int done = 0;
    for (int k = 0; k < 4; k++) {
        LOCK();
        text_t *t = &texts[k];
        if (t->on && t->x + t->w <= cw && t->y + t->h <= chh) {
            double age = now - t->t0, period = t->hold + t->len / t->rate;
            age = age > 0 ? fmod(age, period) : 0;
            long long off = age > t->hold ? llround((age - t->hold) * t->rate) % t->len : 0;
            static int tmg[4];
            static int tdg[4];            /* CZDJ_HDDRM: a flip means a new back buffer: redraw */
            if (off != t->drawn || tmg[k] != mask_gen || tdg[k] != hdrm_gen) {
                tdg[k] = hdrm_gen;
                int a = t->len - (int)off < t->w ? t->len - (int)off : t->w;
                tmg[k] = mask_gen;
                if (mhit(t->x, t->y, t->x + t->w, t->y + t->h, msk)) {
                    static uint16_t row[SC_W_TX];
                    for (int Y = 0; Y < t->h && t->w <= SC_W_TX; Y++) {
                        const uint16_t *p = t->src + (size_t)Y * t->len;
                        memcpy(row, p + off, (size_t)a * 2);
                        if (a < t->w) memcpy(row + a, p, (size_t)(t->w - a) * 2);
                        mrow(fb + (size_t)(oy + t->y + Y) * stride + ox + t->x, row, t->x, t->y + Y, t->w, msk);
                    }
                } else
                for (int Y = 0; Y < t->h; Y++) {
                    uint16_t *q = fb + (size_t)(oy + t->y + Y) * stride + ox + t->x;
                    const uint16_t *p = t->src + (size_t)Y * t->len;
                    if (a > 0) fput(q, p + off, a);
                    if (a < t->w) fput(q + a, p, t->w - a);
                }
                t->drawn = off;
            }
            done++;
        }
        UNLOCK();
    }
    return done;
}

/* v: xa, xb, cx, y0, h, bw, n, pps; d: pos, speed, t0, loop a, loop b, grid0, spb, cue; v == NULL: lane off.
   s: HDMI pixels per low-res pixel. The old pointers are not used after this returns. */
EXPORT void hd_scroll_set(int k, int s, const int32_t *v, const double *d, const uint8_t *arr, const uint8_t *bg,
                          const uint8_t *cols, const uint8_t *cue_col)
{
    double md[8];
    if (k < 0 || k > 1) return;
    if (!d && v) {                       /* CZDJ_C_MOTION: the numbers are in the shared block */
        double m[MO_N];
        if (!mo_read(k, m)) return;      /* not bound: nothing to re-apply */
        for (int i = 0; i < 8; i++) md[i] = m[i];
        d = md;
    }
    LOCK();
    lane_t *l = &lanes[k];
    int off = !v || s < 1 || v[1] <= v[0] || (v[1] - v[0]) * s > SC_W || v[4] < 8 || v[4] * s > SC_H;
    /* 0.8.42: the scroller draws from a copy without sc_lock, so a hand-over of the moving numbers no
       longer waits for a whole lane draw. It still waits when the old pointers may go (the caller frees
       them after this returns) or the box changes (the compositor takes it back). */
    while (l->busy && (off || !l->on || l->arr != arr || l->bg != bg || l->cols != cols || l->xa != v[0] ||
                       l->xb != v[1] || l->y0 != v[3] || l->h != v[4] || l->bw != v[5] || l->n != v[6] ||
                       l->pps != v[7]))
        SC_WAIT();
    if (off) {
        l->on = 0;
        own[k][0] = own[k][1] = own[k][2] = own[k][3] = 0;
    } else {
        if (!l->on || l->arr != arr || l->pps != v[7]) l->snap = 1;
        /* 0.8.62: the drawn picture is kept between ticks: it is stale when anything it shows changes */
        if (!(l->on && l->arr == arr && l->bg == bg && l->cols == cols && !memcmp(l->cue_col, cue_col, 3) &&
              l->xa == v[0] && l->xb == v[1] && l->cx == v[2] && l->y0 == v[3] && l->h == v[4] &&
              l->bw == v[5] && l->n == v[6] && l->pps == v[7] && l->la == d[3] && l->lb == d[4] &&
              l->grid0 == d[5] && l->spb == d[6] && l->cue == d[7]))
            l->pic_gen++;
        l->xa = v[0]; l->xb = v[1]; l->cx = v[2]; l->y0 = v[3]; l->h = v[4]; l->bw = v[5]; l->n = v[6]; l->pps = v[7];
        l->pos = d[0]; l->speed = d[1]; l->t0 = d[2]; l->la = d[3]; l->lb = d[4];
        l->grid0 = d[5]; l->spb = d[6]; l->cue = d[7];
        l->arr = arr; l->bg = bg; l->cols = cols;
        memcpy(l->cue_col, cue_col, 3);
        own[k][0] = l->xa * s; own[k][2] = l->xb * s; own[k][1] = l->y0 * s; own[k][3] = (l->y0 + l->h) * s;
        l->on = 1;
    }
    UNLOCK();
}

/* the position to draw at time now: runs at speed, leaning on Python's figure; jumps are not glided over */
static double sc_pos(lane_t *l, double now)
{
    double age = now - l->t0, len = l->lb - l->la;
    if (age < 0) age = 0;
    if (age > 0.25) age = 0.25;                  /* a stalled UI: do not run away */
    double tgt = l->pos + l->speed * age;
    if (len > 0 && l->speed > 0 && l->pos < l->lb && tgt >= l->lb) tgt = l->la + fmod(tgt - l->la, len);
    double dt = now - l->tl, p = l->p + l->speed * dt;
    if (len > 0 && l->speed > 0 && l->p < l->lb && p >= l->lb) p = l->la + fmod(p - l->la, len);
    if (l->snap || l->speed == 0 || dt > 0.25 || fabs(tgt - p) > 0.08)
        p = tgt;
    else
        p += (tgt - p) * (dt < 0.15 ? dt / 0.15 : 1.0);
    l->snap = 0;
    l->p = p;
    l->tl = now;
    return p;
}

/* 0.4.4: the Twin CDJ clock lanes on HDMI, drawn by the waveform thread at its rate (hd_scroll_run /
   hd_scroll_run2 call hd_clock_draw right after tx_draw, under sc_lock). One 100 x 18 low-res box per
   deck (rows [66, 84): pitch and time left on the top row, BPM and elapsed on the bottom one), owned as
   own[8 + deck] so hd_present and the marquee/jog boxes keep out of it.

   The contract with Python (App.scroll_clocks, all pointers must stay valid until the lane is turned
   off with v == NULL):
     v (int32_t[3]): x0, y0 (low-res px, normally tdx(k, 0) and 66) and fresh (1 on track load / look
       change / fb redraw: forces one full re-render even if the numbers did not move).
     d (double[8]): pos, speed, t0, loop a, loop b (lane_t, advanced by sc_pos() exactly like the wave
       lanes, so nothing drifts), dur (track length, s), tempo (d.tempo, %), bpm (d.eff_bpm()).
     bg: (CLK_H * s) x (CLK_W * s) RGB565, the pre-scaled LCD background without the digits (the baked
       ghost-dot grid and the LCD edge are part of it, and the box is restored as a whole: the strips
       the app pastes are opaque over their whole len * 6 - 1 span, so a cell's 6th column and its flat
       rows are stamped too, erasing the baked ghost dots under the strip just like the panel's paste).
     tiles: 4 * 16 glyphs of (9 * s) x (6 * s) RGB565: the colours SEG_ON, SEG_RED, (70, 80, 100) and
       DECK_COL[deck] in that order, the chars "0123456789+-.:% " in that order.
   s is the caller's scale (HDMI px per low-res px); the box lands at (ox + x0 * s, oy + y0 * s) in fb
   and hd_clock_draw must be called with the same s as hd_clock_set. The readouts re-render only when
   the 5-tuple {elapsed frames, frames left, red, round(tempo*100), round(bpm*100)} changes (the centi
   rounds are Python "%.2f"'s: one exact rounding, ties to even); when only the frame digits (ff) moved, just their four glyph tiles are stamped straight over the framebuffer
   (the box is ours alone, so its fb pixels survive between draws) instead of the whole 129.6 KB box.
   The formats mirror App.twin_controls byte for byte. CZDJ_CLOCK60=0 is Python-side only: it simply
   never calls hd_clock_set, which leaves own[8 + k] zeroed and every other path unchanged. */
#define CLK_W 100   /* low-res columns [x0, x0 + 100): covers px0 = x - 3 through the right edge x + 96 */
#define CLK_H 18    /* low-res rows [y0, y0 + 18): row 0..8 (pitch, left) + row 9..17 (bpm, elapsed) */

/* (the plan's `clock_t` name is taken by POSIX <time.h>, so the struct here is clk_t) */
typedef struct {
    int on, force, s, x0, y0;            /* x0, y0 in low-res px: (0, 66) and (216, 66) */
    lane_t clk;                          /* pos, speed, t0, la, lb advanced by sc_pos() */
    double dur, tempo, bpm;              /* track length (s), d.tempo (%), d.eff_bpm() */
    const uint16_t *bg, *tiles;
    long long key[5];                    /* drawn state: {el_f, left_f, red, tempo_q, bpm_q} */
} clk_t;

static clk_t clocks[2];

/* v: x0, y0, fresh (low-res; the box is CLK_W x CLK_H from there); d: pos, speed, t0, loop a, loop b,
   dur, tempo, bpm; v == NULL: off. The old pointers are not used after this returns. */
EXPORT void hd_clock_set(int k, int s, const int32_t *v, const double *d, const uint16_t *bg, const uint16_t *tiles)
{
    double md[8];
    if (k < 0 || k > 1) return;
    if (!d && v) {                       /* CZDJ_C_MOTION: the numbers are in the shared block */
        double m[MO_N];
        if (!mo_read(k, m)) return;
        md[0] = m[0]; md[1] = m[1]; md[2] = m[2]; md[3] = m[3]; md[4] = m[4];
        md[5] = m[8]; md[6] = m[9]; md[7] = m[10];       /* dur, tempo, bpm */
        d = md;
    }
    LOCK();
    clk_t *c = &clocks[k];
    int *o = (int *)own[8 + k];
    if (!v || s < 1 || s > 8) {
        c->on = 0;
        o[0] = o[1] = o[2] = o[3] = 0;
    } else {
        if (!c->on || v[2] || c->bg != bg || c->tiles != tiles || c->s != s) {
            c->force = 1;
            c->clk.snap = 1;
        }
        c->s = s; c->x0 = v[0]; c->y0 = v[1];
        c->clk.pos = d[0]; c->clk.speed = d[1]; c->clk.t0 = d[2]; c->clk.la = d[3]; c->clk.lb = d[4];
        c->dur = d[5]; c->tempo = d[6]; c->bpm = d[7];
        c->bg = bg; c->tiles = tiles;
        o[0] = c->x0 * s; o[2] = (c->x0 + CLK_W) * s;
        o[1] = c->y0 * s; o[3] = (c->y0 + CLK_H) * s;
        c->on = 1;
    }
    UNLOCK();
}

static int clock_glyph(char ch)
{
    return ch >= '0' && ch <= '9' ? ch - '0' : ch == '+' ? 10 : ch == '-' ? 11 : ch == '.' ? 12 :
           ch == ':' ? 13 : ch == '%' ? 14 : 15;                     /* anything else: a blank cell */
}

/* round(v * 100) the way Python's "%.2f" does: the product is exact in long double (a double has 53
   significant bits, the aarch64 quad has 113), so one rounding of the exact value remains, ties to
   even. llround(v * 100.0) would double-round and drift from Python near a half cent. */
static long long clock_centi(double v)
{
    if (!isfinite(v)) return 0;                          /* NaN / Inf: draw a zero */
    long double q = (long double)v * 100.0L;
    if (q > 100000000000.0L) q = 100000000000.0L;        /* a nonsense input cannot overflow the format */
    if (q < -100000000000.0L) q = -100000000000.0L;
    return (long long)nearbyintl(q);
}

/* stamp chars [i0, i1) of txt at low-res column xs, row r of the box into dst (the box's top-left
   pixel, stride px per row). A strip's last glyph keeps only 5 columns (seg_width), and in the time
   strings the ':' before the ff too (clock_text draws head and ff as two strips). */
static void clock_stamp(const uint16_t *tiles, int s, uint16_t *dst, int stride,
                        const char *txt, int xs, int r, int col, int i0, int i1, int colon5)
{
    int L = (int)strlen(txt), TH = 9 * s, TW = 6 * s;
    for (int i = i0; i < i1 && i < L; i++) {
        const uint16_t *t = tiles + (size_t)(col * 16 + clock_glyph(txt[i])) * TH * TW;
        int w = i + 1 < L && !(colon5 && i == L - 3) ? TW : 5 * s;
        int X = (xs + i * 6) * s;
        for (int ty = 0; ty < TH; ty++)
            fput(dst + (size_t)(r * s + ty) * stride + X, t + (size_t)ty * TW, w);
    }
}

/* the four readouts at the frame counts ef (elapsed) and lf (left) and the centi-units tq (tempo) and
   bq (bpm), byte for byte as App.twin_controls: pitch "+d.dd%" aligned under the BPM's decimal point
   (no % from 10.00 up), "-m:ss:ff" left, "d.dd" BPM and "m:ss:ff" elapsed, 75 CD frames a second. */
static void clock_fmt(long long ef, long long lf, long long tq, long long bq, double tempo,
                      char pt[24], char rt[24], char bpm[24], char el[24])
{
    long long a;
    if (fabs(tempo) > 0.005) {
        a = tq < 0 ? -tq : tq;
        if (a > 100000000000LL) a = 100000000000LL;
        snprintf(pt, 24, "%c%lld.%02lld", tq < 0 ? '-' : '+', a / 100, a % 100);
        if (fabs(tempo) < 9.995) { size_t n = strlen(pt); if (n < 23) pt[n] = '%', pt[n + 1] = 0; }
    } else
        snprintf(pt, 24, "%s", fabs(tempo) < 9.995 ? " 0.00%" : " 0.00");
    a = bq < 0 ? -bq : bq;
    if (a > 100000000000LL) a = 100000000000LL;
    snprintf(bpm, 24, "%s%lld.%02lld", bq < 0 ? "-" : "", a / 100, a % 100);
    snprintf(rt, 24, "-%lld:%02lld:%02lld", lf / 4500, lf / 75 % 60, lf % 75);
    snprintf(el, 24, "%lld:%02lld:%02lld", ef / 4500, ef / 75 % 60, ef % 75);
}

/* one deck's box at time now, unless it is there already. Called with sc_lock held. */
static int clock_one(int k, double now, uint16_t *fb, int stride, int ox, int oy, int cw, int chh)
{
    static uint16_t buf[CLK_W * 8 * CLK_H * 8];
    clk_t *c = &clocks[k];
    int s = c->s;
    if (!c->on || s < 1 || s > 8) return 0;
    int W = CLK_W * s, H = CLK_H * s;
    if ((c->x0 + CLK_W) * s > cw || (c->y0 + CLK_H) * s > chh) return 0;
    /* 0.8.74: the numbers, from the shared block when it is bound (else the last hd_clock_set's) */
    lane_t lc = c->clk;
    double dur = c->dur, tempo = c->tempo, bpmv = c->bpm, dd[3];
    if (mo_lane(k, &lc, dd)) { dur = dd[0]; tempo = dd[1]; bpmv = dd[2]; }
    if (now - lc.t0 > 0.25) lc.snap = 1;     /* a stalled UI: stand still, do not creep and snap back */
    double p = sc_pos(&lc, now);
    c->clk.p = lc.p; c->clk.tl = lc.tl; c->clk.snap = lc.snap;
    if (p < 0) p = 0;
    if (p > dur) p = dur;
    double left = dur - p;
    long long ef = (long long)(p * 75.0), lf = (long long)((left > 0 ? left : 0) * 75.0);
    long long tq = clock_centi(tempo), bq = clock_centi(bpmv);
    long long key[5] = {ef, lf, left < 30.0, tq, bq};
    static int cmg[2];
    int under = mhit(c->x0 * s, c->y0 * s, (c->x0 + CLK_W) * s, (c->y0 + CLK_H) * s, msk);
    if (cmg[k & 1] != mask_gen) {
        cmg[k & 1] = mask_gen;
        c->force = 1;
    }
    static int cdg[2];                    /* CZDJ_HDDRM: a flip means a new back buffer: redraw whole */
    if (cdg[k & 1] != hdrm_gen) {
        cdg[k & 1] = hdrm_gen;
        c->force = 1;
    }
    if (!c->force && !memcmp(key, c->key, sizeof key)) return 0;
    char pt[24], rt[24], bpm[24], el[24];
    clock_fmt(ef, lf, tq, bq, tempo, pt, rt, bpm, el);
    int Lp = (int)strlen(pt), Lr = (int)strlen(rt), Lb = (int)strlen(bpm), Le = (int)strlen(el);
    const char *dot = strchr(pt, '.'), *bdt = strchr(bpm, '.');
    int px = dot && bdt ? 6 + ((int)(bdt - bpm) - (int)(dot - pt)) * 6 : 6;
    int rx = 99 - Lr * 6, ex = 99 - Le * 6;
    if (px < 0 || px + Lp * 6 > CLK_W || rx < 0 || ex < 0 || Lb > 16) return 0;
    uint16_t *dst = fb + (size_t)(oy + c->y0 * s) * stride + ox + c->x0 * s;
    if (!c->force && !under && key[0] / 75 == c->key[0] / 75 && key[1] / 75 == c->key[1] / 75 &&
        key[2] == c->key[2] && key[3] == c->key[3] && key[4] == c->key[4]) {
        /* ff only: the seconds, the pitch and the BPM are on the screen, stamp the four ff tiles over fb */
        clock_stamp(c->tiles, s, dst, stride, rt, rx, 0, key[2] ? 1 : 0, Lr - 2, Lr, 1);
        clock_stamp(c->tiles, s, dst, stride, el, ex, 9, 2, Le - 2, Le, 0);
    } else {
        for (int Y = 0; Y < H; Y++)
            memcpy(buf + (size_t)Y * W, c->bg + (size_t)Y * W, (size_t)W * 2);
        clock_stamp(c->tiles, s, buf, W, pt, px, 0, 0, 0, Lp, 0);
        clock_stamp(c->tiles, s, buf, W, rt, rx, 0, key[2] ? 1 : 0, 0, Lr, 1);
        clock_stamp(c->tiles, s, buf, W, bpm, 6, 9, 3, 0, Lb, 0);
        clock_stamp(c->tiles, s, buf, W, el, ex, 9, 2, 0, Le, 0);
        for (int Y = 0; Y < H; Y++)
            mrow(fb + (size_t)(oy + c->y0 * s + Y) * stride + ox + c->x0 * s, buf + (size_t)Y * W,
                 c->x0 * s, c->y0 * s + Y, W, msk);
    }
    memcpy(c->key, key, sizeof key);
    c->force = 0;
    return 1;
}

/* draw the clock boxes whose numbers changed. Returns how many. One caller at a time (the scroller, or a test). */
EXPORT int hd_clock_draw(double now, int s, uint16_t *fb, int stride, int ox, int oy, int cw, int chh)
{
    int done = 0;
    for (int k = 0; k < 2; k++) {
        LOCK();
        if (clocks[k].on && s == clocks[k].s)
            done += clock_one(k, now, fb, stride, ox, oy, cw, chh);
        UNLOCK();
    }
    /* CZDJ_CLOCKLOG=1: one line a second with the accumulated stamp count, so a bench can measure the
       lane's real update rate without a debugger. Off by default (getenv once). */
    static int clk_log = -1;
    static unsigned long clk_n;
    static double clk_t;
    if (clk_log < 0) clk_log = getenv("CZDJ_CLOCKLOG") != NULL;
    clk_n += (unsigned long)done;
    if (clk_log && now - clk_t >= 1.0) {
        clk_t = now;
        fprintf(stderr, "clock %lu frames %.3f\n", clk_n, now);
        fflush(stderr);
    }
    return done;
}

EXPORT void hd_loop_col(int r, int g, int b)
{
    loop_col[0] = (uint8_t)r; loop_col[1] = (uint8_t)g; loop_col[2] = (uint8_t)b;
    pic_gen++;                            /* 0.8.62: the kept pictures hold the old loop colour */
}

static inline uint16_t sc_blend(uint16_t v, int r, int g, int b, double k)
{
    int vr = (v >> 11) << 3, vg = ((v >> 5) & 63) << 2, vb = (v & 31) << 3;
    return pk((int)(vr + (r - vr) * k), (int)(vg + (g - vg) * k), (int)(vb + (b - vb) * k));
}

/* 0.8.62: a lane's picture is drawn once and then copied at an offset while the box scrolls. Every column
   of it is a function of the absolute content position P + X0 + x only - the heights between the data
   columns and the beat grid, the loop edges and the cue line as well - so the picture at P + off is exactly
   the one drawn at P, moved left by off pixels. The scroller used to draw (xb - xa) * s * h * s pixels a
   tick to move them by 2 to 10. Two pictures are kept, plain and with the "already heard" dimming: the
   dimmed half is fixed on the screen while the content under it is not, and the copy needs no per-pixel
   work for either. A picture is drawn again when the run passes the margin, when the lane's picture
   parameters change (hd_scroll_set bumps lane_t.pic_gen) or when a loop colour does (pic_gen). With
   margin 0 (a failed malloc) every tick draws and copies, exactly as before. CZDJ_SCINC=1: the picture is a
   ring that is only extended at its ends instead (sc_box_inc). */
#define SC_MARGIN 192
#define SC_MARGIN_P 24
#define SC_BW (SC_W + 2 * SC_MARGIN)

typedef struct {
    uint16_t *buf, *dbuf;                 /* [rows][wb]: the box, margin columns wider each side */
    int w, rows, margin, wb;
    long long P;                          /* the position the picture was drawn at */
    long long off;                        /* the offset copied last */
    int has, lgen, ggen, cmask, dgen;     /* valid, lane_t.pic_gen, pic_gen, mask_gen, hdrm_gen */
    unsigned other;                       /* the other lane's paints when this box was last written */
    double glow;                          /* the beat glow the copy was finished with */
    long long L0, lo, hi;                 /* CZDJ_SCINC: the ring (sc_box_inc). slot (c - L0) mod wb holds the content's column c
                                             for c in [lo, hi), hi - lo = wb */
} sc_pic;

static sc_pic pics[4];                    /* lane k * 2 + (panel) */

/* what the scroller wrote since it was loaded (hd_sc_stats, for the benches): [0] bytes into the pictures by
    whole draws, [1] by the columns new in a ring, [2] into the framebuffers by the copies (what each row was
    asked for: under a dialog's mask it writes less), [3] whole draws, [4] column runs drawn into a ring */
static uint64_t sc_bytes[5];

/* CZDJ_SCINC benches read the counters above (5 x uint64) */
EXPORT void hd_sc_stats(uint64_t *out) { for (int i = 0; i < 5; i++) out[i] = sc_bytes[i]; }
static unsigned paints[2];                /* copies a lane made into a framebuffer: the other lane's copy
                                             can land on this box, so one is only skipped when that lane
                                             has painted nothing since */

static int pic_ready(sc_pic *p, int w, int rows, int margin)
{
    if (p->buf && p->w == w && p->rows == rows && p->margin == margin) return 1;
    free(p->buf); free(p->dbuf);
    p->buf = p->dbuf = NULL; p->has = 0;
    for (;;) {
        p->w = w; p->rows = rows; p->margin = margin; p->wb = w + 2 * margin;
        p->buf = malloc((size_t)p->wb * (size_t)rows * 2);
        p->dbuf = malloc((size_t)p->wb * (size_t)rows * 2);
        if (p->buf && p->dbuf) return 1;
        free(p->buf); free(p->dbuf);
        p->buf = p->dbuf = NULL;
        if (!margin) return 0;
        margin = 0;                       /* no room for the margin: draw and copy every tick */
    }
}

/* the whole box at position P, plus the margin columns each side, into both pictures: the slots [j0, j1) of
    the ring, the box columns [x0, x0 + j1 - j0) (the whole picture: 0, wb, -margin) */
static void sc_render(const lane_t *l, int s, long long P, sc_pic *pic, int j0, int j1, int x0)
{
    int rows = pic->rows, WB = pic->wb, h = l->h;
    int X0 = l->xa * s, CX = l->cx * s;
    static float tl[SC_BW], tm[SC_BW], th[SC_BW];
    static uint8_t lp[SC_BW], sc_mode[SC_BW];
    static uint16_t pals[SC_H][4][4];
    double half = (h - 2) / 2.0, mid = (h - 1) / 2.0;
    float kl = (float)(half / 255), km = kl * 0.8f, kh = kl * 0.55f;
    double xa = l->la * l->pps * s - P + CX, xb = l->lb * l->pps * s - P + CX;
    for (int j = j0; j < j1; j++) {                /* heights, in between the data columns */
        int x = x0 + (j - j0);                 /* the box column this picture column shows */
        double u = (double)(P + X0 + x - CX) / s + 0.5 / s - 0.5;
        long long i = (long long)floor(u);
        float f = (float)(u - i), v[3] = {0, 0, 0};
        for (int e = 0; e < 2; e++) {
            long long jj = i + e;
            float q = e ? f : 1.0f - f;
            if (jj >= 0 && jj < l->n)
                for (int c = 0; c < 3; c++) v[c] += l->arr[jj * 4 + 1 + c] * q;
        }
        tl[j] = v[0] * kl + 0.4f; tm[j] = v[1] * km; th[j] = v[2] * kh;
        lp[j] = l->lb > l->la && X0 + x >= xa && X0 + x < xb;
        /* 0.8.49: monotone thresholds, so the class is a count of three compares (same result):
           yy <= th ? 3 : yy <= tm ? 2 : yy <= tl ? 1 : 0 == (yy <= th) + (yy <= max(tm, th)) + (yy <= max(tl, tm, th)) */
        if (tm[j] < th[j]) tm[j] = th[j];
        if (tl[j] < tm[j]) tl[j] = tm[j];
        sc_mode[j] = (uint8_t)(lp[j] << 1);       /* the dim bit is the copy's (screen-fixed) */
    }
    for (int ly = 0; ly < h; ly++) {              /* [background, low, mid, high][dim | loop << 1] */
        for (int c = 0; c < 4; c++) {
            const uint8_t *src = c ? l->cols + ((size_t)(c - 1) * h + ly) * 3 : l->bg + ((size_t)ly * l->bw + l->xa) * 3;
            for (int mo = 0; mo < 4; mo++) {
                int rgb[3];
                for (int e = 0; e < 3; e++) {
                    int q = src[e];
                    if (mo & 1) { q -= q >> 2; q -= q >> 3; }
                    if (mo & 2) q = (int)(q * 0.5 + loop_col[e] * 0.45);
                    rgb[e] = q;
                }
                pals[ly][c][mo] = pk(rgb[0], rgb[1], rgb[2]);
            }
        }
    }
    for (int Y = 0; Y < rows; Y++) {
        int ly = Y / s;
        float yy = (float)fabs((Y + 0.5) / s - 0.5 - mid);
        const uint16_t (*pal)[4] = pals[ly];
        uint16_t *q = pic->buf + (size_t)Y * WB, *dq = pic->dbuf + (size_t)Y * WB;
        int x = j0;
#ifdef SC_NEON
        {                                         /* 0.8.49: 16 pixels a step; pal index = class * 4 + mode */
            uint8_t plo[16], phi[16];
            for (int c = 0; c < 4; c++)
                for (int mo = 0; mo < 4; mo++) { plo[c * 4 + mo] = (uint8_t)pal[c][mo]; phi[c * 4 + mo] = (uint8_t)(pal[c][mo] >> 8); }
            uint8x16_t tlo = vld1q_u8(plo), thi = vld1q_u8(phi);
            float32x4_t vy = vdupq_n_f32(yy);
            for (; x + 16 <= j1; x += 16) {
                uint8x16_t cnt = vdupq_n_u8(0);
                const float *ts[3] = {th + x, tm + x, tl + x};
                for (int t = 0; t < 3; t++) {
                    const float *a = ts[t];
                    uint16x8_t m0 = vcombine_u16(vmovn_u32(vcleq_f32(vy, vld1q_f32(a))), vmovn_u32(vcleq_f32(vy, vld1q_f32(a + 4))));
                    uint16x8_t m1 = vcombine_u16(vmovn_u32(vcleq_f32(vy, vld1q_f32(a + 8))), vmovn_u32(vcleq_f32(vy, vld1q_f32(a + 12))));
                    cnt = vsubq_u8(cnt, vcombine_u8(vmovn_u16(m0), vmovn_u16(m1)));   /* a mask is 0xFF = -1 */
                }
                uint8x16_t idx = vorrq_u8(vshlq_n_u8(cnt, 2), vld1q_u8(sc_mode + x));
                uint8x16x2_t o = {{vqtbl1q_u8(tlo, idx), vqtbl1q_u8(thi, idx)}};
                vst2q_u8((uint8_t *)(q + x), o);
                uint8x16_t id = vorrq_u8(idx, vdupq_n_u8(1));
                uint8x16x2_t od = {{vqtbl1q_u8(tlo, id), vqtbl1q_u8(thi, id)}};
                vst2q_u8((uint8_t *)(dq + x), od);
            }
        }
#endif
        for (; x < j1; x++) {
            int c = (yy <= th[x]) + (yy <= tm[x]) + (yy <= tl[x]);
            q[x] = pal[c][sc_mode[x]];
            dq[x] = pal[c][sc_mode[x] | 1];
        }
    }
    int lw = s > 1 ? s / 2 : 1;                   /* beat grid and cue lines */
    double spb = l->spb > 0.05 ? l->spb : 0.05;
    int lo = x0, hi = x0 + (j1 - j0);             /* the box columns this piece covers */
    long long k0 = (long long)ceil((((double)(P + X0 + lo - CX) / s - 1) / l->pps - l->grid0) / spb);
    long long k1 = (long long)floor((((double)(P + X0 + hi - CX) / s + 1) / l->pps - l->grid0) / spb);
    for (long long kk = k0; kk <= k1 && kk - k0 < 200; kk++) {
        int x = (int)(llround((l->grid0 + kk * spb) * l->pps * s) - P + CX - X0) + (s - lw) / 2;
        int bar = (kk % 4) == 0, ln = (bar ? 5 : 3) * s;
        uint16_t lnc = bar ? pk(255, 60, 60) : pk(210, 210, 220);
        int bw = bar ? 2 * lw : lw;                   /* 0.8.74: bar lines twice as wide */
        for (int i = x < lo ? lo : x; i < x + bw && i < hi; i++)
            for (int Y = 0; Y < rows; Y++) {
                uint16_t *cq = pic->buf + (size_t)Y * WB + j0 + i - lo, *cd = pic->dbuf + (size_t)Y * WB + j0 + i - lo;
                if (Y < ln || Y >= rows - ln)
                    *cq = *cd = lnc;
                else if (bar) {
                    *cq = sc_blend(*cq, 120, 120, 120, 0.5);
                    *cd = sc_blend(*cd, 120, 120, 120, 0.5);
                }
            }
    }
    uint16_t lopk = pk(loop_col[0], loop_col[1], loop_col[2]);
    for (int i = lo; i < hi; i++)                 /* the loop's solid edges */
        if (lp[j0 + i - lo] && (X0 + i < xa + 2 * s || X0 + i >= xb - 2 * s))
            for (int Y = 0; Y < rows; Y++)
                pic->buf[(size_t)Y * WB + j0 + i - lo] = pic->dbuf[(size_t)Y * WB + j0 + i - lo] = lopk;
    {
        int x = (int)(llround(l->cue * l->pps * s) - P + CX - X0);
        const uint8_t *c = l->cue_col;
        uint16_t cuepk = pk(c[0], c[1], c[2]);
        for (int Y = 0; Y < rows; Y++) {
            int a = x + (s - lw) / 2, b = a + lw;
            if (Y < 4 * s) { a = x - 2 * s; b = x + 3 * s; }
            for (int i = a < lo ? lo : a; i < b && i < hi; i++)
                pic->buf[(size_t)Y * WB + j0 + i - lo] = pic->dbuf[(size_t)Y * WB + j0 + i - lo] = cuepk;
        }
    }
}

static void sc_playhead_rows(const lane_t *l, int s, double glow, const double *kglow, uint16_t *fb, int stride,
                             int ox, int oy, int w, int rows, const volatile int *m, int Y0, int Y1);

/* the picture's box into the framebuffer: the dimmed half (fixed on the screen) from dbuf, the rest from buf */
static void sc_copy(const lane_t *l, int s, sc_pic *pic, long long off, uint16_t *fb, int stride, int ox, int oy,
                   const volatile int *mk, const double *phk, double glow)
{
    int w = pic->w, m = pic->margin, X0 = l->xa * s;
    int dim_to = l->cx * s - X0;
    int fy = l->y0 * s, by = oy + fy;
    if (dim_to < 0) dim_to = 0;
    if (dim_to > w) dim_to = w;
    for (int Y = 0; Y < pic->rows; Y++) {
        uint16_t *dst = fb + (size_t)(by + Y) * stride + ox + X0;
        const uint16_t *dn = pic->buf + (size_t)Y * pic->wb + m + off;
        const uint16_t *dd = pic->dbuf + (size_t)Y * pic->wb + m + off;
        if (dim_to > 0) mrow(dst, dd, X0, fy + Y, dim_to, mk);
        if (w > dim_to) mrow(dst + dim_to, dn + dim_to, X0 + dim_to, fy + Y, w - dim_to, mk);
        if (phk) sc_playhead_rows(l, s, glow, phk, fb, stride, ox, oy, w, pic->rows, mk, Y, Y + 1);
    }
}

/* the playhead: glow, line and the triangles top and bottom. Its column is screen-fixed (cut), so it does
   not move with the content and is drawn onto the copy, not into the picture; the glow follows the beat,
   so it is new every tick even when the picture is not. Less the dialog's box, which the copy leaves alone. */
static const double ph_wt[8] = {0.35, 0.7, 1.0, 1.0, 1.0, 1.0, 0.7, 0.35};
static void ph_kglow(int s, double glow, double *kglow)
{
    if (s <= 8)                                   /* s <= 8 on the device; wider s uses the old path */
        for (int j = -4 * s; j < 4 * s; j++) kglow[j + 4 * s] = glow * ph_wt[(j + 4 * s) / s];
}

/* 0.8.82b: rows [Y0, Y1) of the playhead. The copies call it for each row right after that row is copied, so
   the framebuffer (which is on the glass) never holds a row without its playhead for longer than one row's
   copy: drawn after the whole box, a scanout passing the lane in between showed no playhead (the HDMI
   flicker while recording, when the copy is slow). The same pixels either way. CZDJ_PHROW=0: after the box. */
static void sc_playhead_rows(const lane_t *l, int s, double glow, const double *kglow, uint16_t *fb, int stride,
                             int ox, int oy, int w, int rows, const volatile int *m, int Y0, int Y1)
{
    int X0 = l->xa * s, cut = l->cx * s - X0;
    const double *wt = ph_wt;
    int a = cut - 4 * s, b = cut + 4 * s;
    if (a < 0) a = 0;
    if (b > w) b = w;
    int fx = ox + X0, fy = oy + l->y0 * s;
    for (int Y = Y0; Y < Y1; Y++) {
        uint16_t *q = fb + (size_t)(fy + Y) * stride + fx;
        int e = Y < rows - 1 - Y ? Y : rows - 1 - Y;   /* rows from the nearer edge */
        int ma = 0, mb = 0, y = l->y0 * s + Y;
        if (y >= m[1] && y < m[3] && m[2] > m[0]) { ma = m[0] - X0; mb = m[2] - X0; }
        for (int i = a; i < b; i++) {
            if (i >= ma && i < mb) { i = mb - 1; continue; }
            int off = i - cut;
            int hw = 4 * s - (s > 1 ? e / 2 : e);     /* half width of the triangle at this row */
            if ((off >= -s && off < s) || (e < 2 * s && off >= -hw && off < hw))
                fput1(q + i, 0xFFFF);
            else
                fput1(q + i, sc_blend(fget1(q + i), 255, 255, 255,
                                      s <= 8 ? kglow[off + 4 * s] : glow * wt[(off + 4 * s) / s]));
        }
    }
}

static void sc_playhead(const lane_t *l, int s, double glow, uint16_t *fb, int stride, int ox, int oy,
                        int w, int rows, const volatile int *m)
{
    double kglow[64];
    ph_kglow(s, glow, kglow);
    sc_playhead_rows(l, s, glow, kglow, fb, stride, ox, oy, w, rows, m, 0, rows);
}

static int ph_row_on(void)
{
    static int v = -1;
    if (v < 0) { const char *e = getenv("CZDJ_PHROW"); v = e ? atoi(e) != 0 : 1; }
    return v;
}

/* CZDJ_SCINC=1: the kept picture is a ring of its wb columns: slot (c - L0) mod wb holds the content's column c
    for c in [lo, hi), hi - lo = wb. The old code drew the whole picture again, both copies, whenever the box
    scrolled past the margin (sc_box, CZDJ_SCINC=0). The ring only moves to hold the box and a margin each side
    again, and the columns that are new in it are drawn where the ring's end has passed them: about a margin's
    worth in steady play, however far the box moved (a jump wider than the box draws the picture whole). Every
    column is a function of its place in the content alone - the heights, the beat lines, the loop's edges and
    the cue are all placed by it - so the ring shows the bytes a whole draw gives. Two pictures keep the whole
    draw: a grid dense enough that the draw's cap of 200 lines (counted from its left edge) could show, and a
    loop whose edge is a rounding error off a column's line (which side of the edge that column falls on
    depends on the position the picture was drawn at). */
static void sc_new_cols(const lane_t *l, int s, long long P, sc_pic *pic, long long a, long long b)
{
    int WB = pic->wb;
    while (a < b) {                                /* the run [a, b) stops wherever it passes the ring's end */
        int j = (int)((a - pic->L0) % WB);
        if (j < 0) j += WB;
        int n = b - a < WB - j ? (int)(b - a) : WB - j;
        sc_render(l, s, P, pic, j, j + n, (int)(a - P - l->xa * s));
        sc_bytes[1] += (uint64_t)n * pic->rows * 4;
        sc_bytes[4]++;
        a += n;
    }
}

/* box columns [x0, x1) of one row into dst: the dimmed ones (fixed on the screen) from d, the rest from b;
    b and d are the slots of column x0, fx its frame column */
static inline void sc_piece(uint16_t *dst, const uint16_t *b, const uint16_t *d, int x0, int x1, int dim_to,
                            int fx, int fy, const volatile int *mk)
{
    int x = x0;
    if (x < dim_to) {
        int e = x1 < dim_to ? x1 : dim_to;
        mrow(dst, d + (x - x0), fx, fy, e - x, mk);
        x = e;
    }
    if (x < x1) mrow(dst + (x - x0), b + (x - x0), fx + (x - x0), fy, x1 - x, mk);
}

/* the ring's box into the framebuffer, as sc_copy: a row's columns up to the ring's end from the slots there,
    the rest from the ring's start */
static void sc_copy_inc(const lane_t *l, int s, sc_pic *pic, long long P, uint16_t *fb, int stride, int ox, int oy,
                        const volatile int *mk, const double *phk, double glow)
{
    int w = pic->w, WB = pic->wb, X0 = l->xa * s;
    int t = (int)((P + X0 - pic->L0) % WB);        /* the slot of the box's first column */
    if (t < 0) t += WB;
    int nw = t + w > WB ? WB - t : w;              /* box columns before the ring's end */
    int dim_to = l->cx * s - X0;
    int fy = l->y0 * s, by = oy + fy;
    if (dim_to < 0) dim_to = 0;
    if (dim_to > w) dim_to = w;
    for (int Y = 0; Y < pic->rows; Y++) {
        uint16_t *dst = fb + (size_t)(by + Y) * stride + ox + X0;
        const uint16_t *b = pic->buf + (size_t)Y * WB, *d = pic->dbuf + (size_t)Y * WB;
        sc_piece(dst, b + t, d + t, 0, nw, dim_to, X0, fy + Y, mk);
        if (nw < w) sc_piece(dst + nw, b, d, nw, w, dim_to, X0 + nw, fy + Y, mk);
        if (phk) sc_playhead_rows(l, s, glow, phk, fb, stride, ox, oy, w, pic->rows, mk, Y, Y + 1);
    }
}

/* one lane's box from the ring, the same result as the whole draws below. P: the box's position in the
    content's columns; the rest as sc_box's */
static int sc_box_inc(const lane_t *l, int slot, int s, long long P, double glow, uint16_t *fb, int stride, int ox,
                      int oy, const volatile int *m)
{
    sc_pic *pic = &pics[slot];
    int k = slot >> 1, w = pic->w, mg = pic->margin, WB = pic->wb, rows = pic->rows;
    long long bs = P + l->xa * s, be = bs + w;     /* the box, in the content's columns */
    int stale = !pic->has || pic->lgen != l->pic_gen || pic->ggen != pic_gen;
    if (!stale && (bs < pic->lo || be > pic->hi)) {          /* the box has left the ring */
        long long lo = bs - mg, d = lo - pic->lo;            /* the ring round the box again: d columns are new */
        double spb = l->spb > 0.05 ? l->spb : 0.05;
        int whole = d > w || -d > w || ((double)(w + 2 * mg) / s + 2.0) / l->pps / spb >= 198.0;
        if (!whole && l->lb > l->la) {           /* a loop edge a rounding error off a column's line */
            double fa = l->la * l->pps * s, fb2 = l->lb * l->pps * s;
            fa -= floor(fa); fb2 -= floor(fb2);
            whole = (fa > 0 && (fa < 1e-6 || fa > 1 - 1e-6)) || (fb2 > 0 && (fb2 < 1e-6 || fb2 > 1 - 1e-6));
        }
        if (whole) stale = 1;
        else {
            if (d > 0) sc_new_cols(l, s, P, pic, pic->hi, pic->hi + d);
            else sc_new_cols(l, s, P, pic, lo, pic->lo);
            pic->lo = lo; pic->hi = lo + WB;
        }
    }
    long long off = P - pic->P;
    if (!stale && pic->other == paints[1 - k] && pic->off == off && pic->cmask == mask_gen && pic->glow == glow)
        return 0;                                 /* the box already shows this, glow and all */
    if (stale) {
        sc_render(l, s, P, pic, 0, WB, -mg);      /* the picture is drawn at P; the ring starts at its margin */
        sc_bytes[0] += (uint64_t)WB * rows * 4; sc_bytes[3]++;
        pic->P = P; pic->L0 = pic->lo = P + l->xa * s - mg; pic->hi = pic->lo + WB;
        pic->lgen = l->pic_gen; pic->ggen = pic_gen;
        off = 0;
    }
    /* the copy is always needed here: it puts the picture back under the playhead's last blend */
    double phk[64];                               /* 0.8.82b: the playhead row by row with the copy */
    int phr = ph_row_on();
    if (phr) ph_kglow(s, glow, phk);
    sc_copy_inc(l, s, pic, P, fb, stride, ox, oy, m, phr ? phk : 0, glow);
    sc_bytes[2] += (uint64_t)w * rows * 2;
    pic->has = 1; pic->off = off; pic->cmask = mask_gen; pic->glow = glow;
    pic->other = paints[1 - k];
    paints[k]++;
    if (!phr) sc_playhead(l, s, glow, fb, stride, ox, oy, w, rows, m);
    return 1;
}

/* one lane's box at position p into one target. 1 when it was copied, 0 when the box was off the target
   or already showed this picture and this glow. */
static int sc_box(const lane_t *l, int slot, int s, double p, uint16_t *fb, int stride, int ox, int oy,
                  int cw, int chh, const volatile int *m)
{
    int w = (l->xb - l->xa) * s, rows = l->h * s, k = slot >> 1;
    if (w <= 0 || rows <= 0 || l->xb * s > cw || (l->y0 + l->h) * s > chh) return 0;
    sc_pic *pic = &pics[slot];
    if (!pic_ready(pic, w, rows, s > 1 ? SC_MARGIN : SC_MARGIN_P)) return 0;
    double spb = l->spb > 0.05 ? l->spb : 0.05;
    double beat = (p - l->grid0) / spb, r = 1 - (beat - floor(beat));
    double glow = 0.22 + (l->speed != 0 ? 0.5 * r * r * r : 0.0);
    long long P = llround(p * l->pps * s), off = P - pic->P;
    static int sc_inc = -1;                        /* CZDJ_SCINC=1: the ring (sc_box_inc); unset or 0: as before */
    if (sc_inc < 0) { const char *e = getenv("CZDJ_SCINC"); sc_inc = e ? atoi(e) : 0; }
    if (sc_inc) return sc_box_inc(l, slot, s, P, glow, fb, stride, ox, oy, m);
    if (!pic->has || pic->lgen != l->pic_gen || pic->ggen != pic_gen || off < -pic->margin || off > pic->margin) {
        sc_render(l, s, P, pic, 0, pic->wb, -pic->margin);   /* the picture is drawn at P */
        sc_bytes[0] += (uint64_t)pic->wb * rows * 4; sc_bytes[3]++;
        pic->P = P;
        pic->lgen = l->pic_gen;
        pic->ggen = pic_gen;
        off = 0;
    } else if (pic->other == paints[1 - k] && pic->off == off && pic->cmask == mask_gen && pic->glow == glow
               && pic->dgen == hdrm_gen)
        return 0;                                 /* the box already shows this, glow and all */
    /* the copy is always needed here: it puts the picture back under the playhead's last blend */
    double phk[64];                               /* 0.8.82b: the playhead row by row with the copy */
    int phr = ph_row_on();
    if (phr) ph_kglow(s, glow, phk);
    sc_copy(l, s, pic, off, fb, stride, ox, oy, m, phr ? phk : 0, glow);
    sc_bytes[2] += (uint64_t)w * rows * 2;
    pic->has = 1; pic->off = off; pic->cmask = mask_gen; pic->glow = glow; pic->dgen = hdrm_gen;
    pic->other = paints[1 - k];
    paints[k]++;
    if (!phr) sc_playhead(l, s, glow, fb, stride, ox, oy, w, rows, m);
    return 1;
}

/* CZDJ_C_MOTION: deck k's published numbers into the lane copy l; the loop, the grid, the spacing and the
   cue change the drawn picture, so a move there bumps pic_gen (hd_scroll_set's own rule) */
static void mo_take(int k, lane_t *l, lane_t *L)
{
    if (!mo_lane(k, l, NULL)) return;
    if (l->la != L->la || l->lb != L->lb || l->grid0 != L->grid0 || l->spb != L->spb || l->cue != L->cue) {
        L->pic_gen++;
        l->pic_gen = L->pic_gen;          /* (the copy sc_box gets was taken before the bump) */
    }
}

/* draw the active lanes into fb (the frame's top-left at ox, oy; clipped to cw x chh). Returns how many. */
EXPORT int hd_scroll_draw(double now, int s, uint16_t *fb, int stride, int ox, int oy, int cw, int chh)
{
    int done = 0;
    for (int k = 0; k < 2; k++) {
        LOCK();
        lane_t *L = &lanes[k];        /* 0.8.42: draw a copy, unlocked (hd_scroll_set) */
        if (!(L->on && L->xb * s <= cw && (L->y0 + L->h) * s <= chh)) {
            UNLOCK();
            continue;
        }
        lane_t c = *L, *l = &c;       /* 0.8.74: the numbers first, from the shared block */
        mo_take(k, l, L);
        double p = sc_pos(l, now);
        L->p = l->p; L->tl = l->tl; L->snap = l->snap;
        L->la = l->la; L->lb = l->lb; L->grid0 = l->grid0; L->spb = l->spb; L->cue = l->cue;
        L->busy = 1;
        UNLOCK();
        done += sc_box(l, k * 2, s, p, fb, stride, ox, oy, cw, chh, msk);
        LOCK();
        L->busy = 0;
        SC_WAKE();
        UNLOCK();
    }
    return done;
}

/* 0.3.106: the same lanes, at the same clock position, also into the built-in panel (s = 1). The panel framebuffer
   is low-res, so no scaling; it gets its own pictures because the high-res ones are 36 times wider. */
EXPORT int hd_scroll_draw2(double now, int s, uint16_t *fb, int stride, int ox, int oy, int cw, int chh,
                           uint16_t *pfb, int pstride, int pw, int ph)
{
    int done = 0;
    for (int k = 0; k < 2; k++) {
        LOCK();
        lane_t *L = &lanes[k];        /* 0.8.42: draw a copy, unlocked (hd_scroll_set) */
        if (L->on) {
            lane_t c = *L, *l = &c;
            mo_take(k, l, L);         /* 0.8.74: the numbers first, from the shared block */
            double p = sc_pos(l, now);
            L->p = l->p; L->tl = l->tl; L->snap = l->snap;
            L->la = l->la; L->lb = l->lb; L->grid0 = l->grid0; L->spb = l->spb; L->cue = l->cue;
            int drew = 0;
            L->busy = 1;
            UNLOCK();
            drew |= sc_box(l, k * 2, s, p, fb, stride, ox, oy, cw, chh, msk);
            if (pfb) drew |= sc_box(l, k * 2 + 1, 1, p, pfb, pstride, 0, 0, pw, ph, pmsk);
            done += drew;
            LOCK();
            L->busy = 0;
            SC_WAKE();
        }
        UNLOCK();
    }
    return done;
}

EXPORT int hd_text_draw(double now, uint16_t *fb, int stride, int ox, int oy, int cw, int chh)
{
    return tx_draw(now, fb, stride, ox, oy, cw, chh);
}

EXPORT void hd_scroll_stop(void) { sc_stop = 1; }
EXPORT void hd_scroll_start(void) { sc_stop = 0; }

/* 0.8.19: the draw threads run at real-time priority 2 (below the engine's 20 and the player's 15) where
   the limits allow it, so the busy Python thread and kswapd can no longer make them miss a frame: on HDMI
   1080 about 1 tick in 11 came 18-40 ms late, none with this. CZDJ_DRAW_RT=0 leaves them as they were. */
static void hd_draw_rt(void)
{
#ifndef _WIN32
    const char *e = getenv("CZDJ_DRAW_RT");
    int pr = e ? atoi(e) : 2;
    if (pr > 0) {
        struct sched_param sp = { .sched_priority = pr > 10 ? 10 : pr };
        pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    }
#endif
}

/* the thread's body (one long ctypes call, so it needs no GIL): paced by the display's vertical sync where the
   driver has it, else by the clock at fps. stats: frames drawn, their draw time in us. */
EXPORT void hd_scroll_run(int fd, double fps, int s, uint16_t *fb, int stride, int ox, int oy, int cw, int chh,
                          volatile uint32_t *stats)
{
    double period = 1.0 / (fps > 5 ? fps : 60), due = sc_now();
    hd_draw_rt();
    while (!sc_stop) {
        double t = sc_now();
        hdrm_begin();
        uint16_t *targ; int tstride;
        hdrm_target(fb, stride, &targ, &tstride);
        int n = hd_scroll_draw(t, s, targ, tstride, ox, oy, cw, chh);
        n += tx_draw(t, targ, tstride, ox, oy, cw, chh);
        n += hd_clock_draw(t, s, targ, tstride, ox, oy, cw, chh);
        hdrm_end();
        if (n) { stats[0]++; stats[1] += (uint32_t)((sc_now() - t) * 1e6); }
        due += period;
        double now = sc_now(), wait = due - now;
        if (wait < 0.002) { wait = 0.002; due = now + wait; }
        if (!n) wait = 0.02;
#ifdef _WIN32
        (void)fd;
        Sleep((DWORD)(wait * 1000));
#else
        uint32_t zero = 0;
        int sync = n && fd >= 0 && (wait > 0.006 || sc_latesync);  /* sleep to just short of the slot, then wait for the sync */
        if (sync) { if (wait > 0.006) wait -= 0.005; else { wait = 0; sc_late_n++; } }
        struct timespec ts = {0, (long)(wait * 1e9)};
        nanosleep(&ts, NULL);
        if (sync) {
            double t0 = sc_now();
            int err = ioctl(fd, 0x40044620 /* FBIO_WAITFORVSYNC */, &zero);
            double v = sc_now();
            if (!err && v - t0 > 0.0002) {
                due = v;                          /* a real sync: lock to it */
                sc_vsync_at(v);
                sc_stag_wait(1, v, t);            /* 0.8.67: CZDJ_STAGGER's hold */
            }
            else if (due > v) {                   /* it came back at once (screen off): the clock paces */
                struct timespec r = {0, (long)((due - v) * 1e9)};
                nanosleep(&r, NULL);
            }
        }
#endif
    }
}

/* 0.3.106: hd_scroll_run with the built-in panel too (pfb may be NULL). One thread, one clock, so the panel
   waveform moves at the HDMI rate while Python still builds the rest of the frame at its own pace. */
EXPORT void hd_scroll_run2(int fd, double fps, int s, uint16_t *fb, int stride, int ox, int oy, int cw, int chh,
                           uint16_t *pfb, int pstride, int pw, int ph, volatile uint32_t *stats)
{
    double period = 1.0 / (fps > 5 ? fps : 60), due = sc_now();
    hd_draw_rt();
    while (!sc_stop) {
        double t = sc_now();
        hdrm_begin();
        uint16_t *targ; int tstride;
        hdrm_target(fb, stride, &targ, &tstride);
        int n = hd_scroll_draw2(t, s, targ, tstride, ox, oy, cw, chh, pfb, pstride, pw, ph);
        n += tx_draw(t, targ, tstride, ox, oy, cw, chh);
        n += hd_clock_draw(t, s, targ, tstride, ox, oy, cw, chh);
        hdrm_end();
        if (n) { stats[0]++; stats[1] += (uint32_t)((sc_now() - t) * 1e6); }
        due += period;
        double now = sc_now(), wait = due - now;
        if (wait < 0.002) { wait = 0.002; due = now + wait; }
        if (!n) wait = 0.02;
#ifdef _WIN32
        (void)fd;
        Sleep((DWORD)(wait * 1000));
#else
        uint32_t zero = 0;
        int sync = n && fd >= 0 && (wait > 0.006 || sc_latesync);
        if (sync) { if (wait > 0.006) wait -= 0.005; else { wait = 0; sc_late_n++; } }
        struct timespec ts = {0, (long)(wait * 1e9)};
        nanosleep(&ts, NULL);
        if (sync) {
            double t0 = sc_now();
            int err = ioctl(fd, 0x40044620 /* FBIO_WAITFORVSYNC */, &zero);
            double v = sc_now();
            if (!err && v - t0 > 0.0002) {
                due = v;
                sc_vsync_at(v);
                sc_stag_wait(1, v, t);
            }
            else if (due > v) {
                struct timespec r = {0, (long)((due - v) * 1e9)};
                nanosleep(&r, NULL);
            }
        }
#endif
    }
}

/* 0.3.108: the Twin CDJ jog wheels on HDMI, drawn by their own thread at screen rate (the waveform thread
   already uses most of its slot). Python hands over each deck about once per UI frame: the nine preblended
   platter paintings, the pixel maps, the hub and the clock; the picture is hd_jog565's at the angle of
   the moment. The playhead and cue loops see only the band pixels near their angle (bi / brr / bth sorted by
   bth), which gives the same bytes for a fraction of the work. (mk108.py appends this.) */
#define JOG_MAX 384

typedef struct {
    int on, force;
    int x, y, n, nb, ng, hw, ho, loaded, playing;    /* x, y: HDMI pixels; n: the patch's side */
    float s;
    double bps, grid0, cue, a, av, ta;               /* beats a second; cue (s); spin angle (deg), deg/s, time */
    lane_t clk;                                      /* the heard position, run on the clock like a lane */
    const uint16_t *pre565[9];
    const uint8_t *pre8[9];
    const int32_t *bi, *gi;
    const float *brr, *bth;
    const uint8_t *ga, *garc, *hub;
    uint8_t cols[27];                                /* ring colours, the downbeat's, the cue dot */
    int key[7];                                      /* what is on the screen */
    int busy;                                        /* 0.8.42: hd_jog_draw is drawing a copy, unlocked */
} jog_t;

static jog_t jogs[2];
static volatile int jog_stop;

#ifdef _WIN32
static SRWLOCK jog_lock[2] = {SRWLOCK_INIT, SRWLOCK_INIT};
#define JLOCK(k) AcquireSRWLockExclusive(&jog_lock[k])
#define JUNLOCK(k) ReleaseSRWLockExclusive(&jog_lock[k])
static CONDITION_VARIABLE jog_cv[2] = {CONDITION_VARIABLE_INIT, CONDITION_VARIABLE_INIT};
#define JWAIT(k) SleepConditionVariableSRW(&jog_cv[k], &jog_lock[k], INFINITE, 0)
#define JWAKE(k) WakeAllConditionVariable(&jog_cv[k])
#else
static pthread_mutex_t jog_lock[2] = {PTHREAD_MUTEX_INITIALIZER, PTHREAD_MUTEX_INITIALIZER};
#define JLOCK(k) pthread_mutex_lock(&jog_lock[k])
#define JUNLOCK(k) pthread_mutex_unlock(&jog_lock[k])
static pthread_cond_t jog_cv[2] = {PTHREAD_COND_INITIALIZER, PTHREAD_COND_INITIALIZER};
#define JWAIT(k) pthread_cond_wait(&jog_cv[k], &jog_lock[k])
#define JWAKE(k) pthread_cond_broadcast(&jog_cv[k])
#endif

/* The ring glow as jog_finish565 blends it, eight neighbouring pixels at a time (vector extensions: the
   same code runs in the PC test and on the unit; the result is the scalar loop's). */
typedef float jf8 __attribute__((vector_size(32)));
typedef int32_t ji8 __attribute__((vector_size(32)));
typedef uint8_t jb8 __attribute__((vector_size(8)));
typedef uint8_t jb16 __attribute__((vector_size(16)));
typedef uint16_t jw8 __attribute__((vector_size(16)));

static inline ji8 jog_mix(jb8 o8, float c, jf8 a)
{
    jf8 o = __builtin_convertvector(o8, jf8);
    return __builtin_convertvector(o + (c - o) * a + 0.5f, ji8);
}

/* 0.8.63: the glow over k0..k1 of a group (one arc: see jtab_t). pre != NULL: each pixel comes back to
   the platter first (the base copy left the ring's own pixels alone). This is the old loop, plus that. */
static void jog_ring_run(uint16_t *out, uint8_t *b, const int32_t *gi, const uint8_t *ga, const uint8_t *garc,
                         const float *lv, const uint8_t *col, int k0, int k1, int sfix,
                         const uint16_t *pre, const uint8_t *pre8)
{
    int k = k0;
    while (k < k1) {
        int s = sfix >= 0 ? sfix : garc[k];
        int i0 = gi[k];
        uint64_t arcs = 0;
        if (k + 8 <= k1 && sfix < 0) memcpy(&arcs, garc + k, 8);
        if (k + 8 > k1 || gi[k + 7] - i0 != 7 || (sfix < 0 && arcs != 0x0101010101010101ull * (uint64_t)s)) {
            size_t i = (size_t)i0;
            if (pre) {
                memcpy(b + i * 3, pre8 + i * 3, 3);
                out[i] = pre[i];
            }
            float a = ga[k] * (1.f / 255.f) * lv[s];
            if (a > 1.f) a = 1.f;
            if (a > 0.f) blend565(out, b, i, col + s * 3, a);
            k++;
            continue;
        }
        if (pre) {                                /* the eight come back to the platter first */
            memcpy(b + (size_t)i0 * 3, pre8 + (size_t)i0 * 3, 24);
            memcpy(out + i0, pre + i0, 16);
        }
        uint8_t *p = b + (size_t)i0 * 3;
#if defined(SC_NEON) && !defined(CZ_RING_GV)
        {                                         /* 0.8.49: the same sums in NEON (vld3 splits the channels) */
            uint8x8x3_t px = vld3_u8(p);
            uint16x8_t a16 = vmovl_u8(vld1_u8(ga + k));
            float32x4_t k255 = vdupq_n_f32(1.f / 255.f), lvs = vdupq_n_f32(lv[s]), half = vdupq_n_f32(0.5f);
            float32x4_t a0 = vmulq_f32(vmulq_f32(vcvtq_f32_u32(vmovl_u16(vget_low_u16(a16))), k255), lvs);
            float32x4_t a1 = vmulq_f32(vmulq_f32(vcvtq_f32_u32(vmovl_u16(vget_high_u16(a16))), k255), lvs);
            uint16x8_t ch[3];
            for (int c = 0; c < 3; c++) {
                uint16x8_t o16 = vmovl_u8(px.val[c]);
                float32x4_t o0 = vcvtq_f32_u32(vmovl_u16(vget_low_u16(o16)));
                float32x4_t o1 = vcvtq_f32_u32(vmovl_u16(vget_high_u16(o16)));
                float32x4_t cc = vdupq_n_f32((float)col[s * 3 + c]);
                float32x4_t r0 = vaddq_f32(JOG_MLA(o0, vsubq_f32(cc, o0), a0), half);
                float32x4_t r1 = vaddq_f32(JOG_MLA(o1, vsubq_f32(cc, o1), a1), half);
                ch[c] = vcombine_u16(vmovn_u32(vcvtq_u32_f32(r0)), vmovn_u32(vcvtq_u32_f32(r1)));
                px.val[c] = vmovn_u16(ch[c]);
            }
            uint16x8_t o565 = vorrq_u16(vorrq_u16(vshlq_n_u16(vshrq_n_u16(ch[0], 3), 11),
                                                  vshlq_n_u16(vshrq_n_u16(ch[1], 2), 5)), vshrq_n_u16(ch[2], 3));
            vst1q_u16(out + i0, o565);
            vst3_u8(p, px);
            k += 8;
            continue;
        }
#endif
        jb16 lo, hi = {0};
        jb8 al;
        memcpy(&lo, p, 16);
        memcpy(&hi, p + 16, 8);
        memcpy(&al, ga + k, 8);
        jf8 a = __builtin_convertvector(al, jf8) * (1.f / 255.f) * lv[s];
        ji8 r = jog_mix(__builtin_shufflevector(lo, hi, 0, 3, 6, 9, 12, 15, 18, 21), col[s * 3], a);
        ji8 g = jog_mix(__builtin_shufflevector(lo, hi, 1, 4, 7, 10, 13, 16, 19, 22), col[s * 3 + 1], a);
        ji8 u = jog_mix(__builtin_shufflevector(lo, hi, 2, 5, 8, 11, 14, 17, 20, 23), col[s * 3 + 2], a);
        jw8 px = __builtin_convertvector(((r >> 3) << 11) | ((g >> 2) << 5) | (u >> 3), jw8);
        memcpy(out + i0, &px, 16);
        jb8 r8 = __builtin_convertvector(r, jb8), g8 = __builtin_convertvector(g, jb8);
        jb8 u8_ = __builtin_convertvector(u, jb8);
        jb16 rg = __builtin_shufflevector(r8, g8, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15);
        jb16 uu = __builtin_shufflevector(u8_, u8_, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15);
        lo = __builtin_shufflevector(rg, uu, 0, 8, 16, 1, 9, 17, 2, 10, 18, 3, 11, 19, 4, 12, 20, 5);
        hi = __builtin_shufflevector(rg, uu, 13, 21, 6, 14, 22, 7, 15, 23, 0, 0, 0, 0, 0, 0, 0, 0);
        memcpy(p, &lo, 16);
        memcpy(p + 16, &hi, 8);
        k += 8;
    }
}

/* the first entry of gi[k0..k1) at or after v (gi ascending), k1 if there is none */
static int jog_at(const int32_t *gi, int k0, int k1, long v)
{
    int lo = k0, hi = k1;
    while (lo < hi) {
        int m = (lo + hi) / 2;
        if (gi[m] < v) lo = m + 1;
        else hi = m;
    }
    return lo;
}

/* 0.8.63: a group of the glow. all: every pixel of it; else only the pixels inside ubox (the two pictures
   agree on the rest). The pixels inside the mark's box nbox are always drawn, with the mark under them. */
static void jog_ring(uint16_t *out, uint8_t *b, int n, const int32_t *gi, const uint8_t *ga, const uint8_t *garc,
                     const float *lv, const uint8_t *col, int k0, int k1, int sfix, int all,
                     const uint16_t *pre, const uint8_t *pre8, const jmark_t *mk, const int *nbox,
                     const int *ubox)
{
    int s = sfix;
    if (sfix < 0) all = 1;                        /* one arc per call unless it is the old whole-ring path */
    if (!all) {                                   /* the mark's box and the one before it: a handful */
        if (!ubox || ubox[2] <= ubox[0] || ubox[3] <= ubox[1]) return;
        for (int y = ubox[1]; y < ubox[3]; y++) {
            int k = jog_at(gi, k0, k1, (long)y * n + ubox[0]);
            int e = jog_at(gi, k0, k1, (long)y * n + ubox[2]);
            for (; k < e; k++) {
                size_t i = (size_t)gi[k];
                int x = (int)(i - (size_t)y * n);
                if (pre) {
                    memcpy(b + i * 3, pre8 + i * 3, 3);
                    out[i] = pre[i];
                }
                if (nbox && x >= nbox[0] && x < nbox[2] && y >= nbox[1] && y < nbox[3])
                    jog_mark_px(out, b, n, x, y, mk);
                float a = ga[k] * (1.f / 255.f) * lv[s];
                if (a > 1.f) a = 1.f;
                if (a > 0.f) blend565(out, b, i, col + s * 3, a);
            }
        }
        return;
    }
    if (!nbox || nbox[2] <= nbox[0] || nbox[3] <= nbox[1]) {
        jog_ring_run(out, b, gi, ga, garc, lv, col, k0, k1, sfix, pre, pre8);
        return;
    }
    int k = k0;                                   /* the box's pixels one by one, the rest in runs */
    for (int y = nbox[1]; y < nbox[3]; y++) {
        int a = jog_at(gi, k0, k1, (long)y * n + nbox[0]);
        int e = jog_at(gi, k0, k1, (long)y * n + nbox[2]);
        if (e <= k) continue;
        if (a > k) jog_ring_run(out, b, gi, ga, garc, lv, col, k, a, sfix, pre, pre8);
        for (; a < e; a++) {
            size_t i = (size_t)gi[a];
            if (pre) {
                memcpy(b + i * 3, pre8 + i * 3, 3);
                out[i] = pre[i];
            }
            jog_mark_px(out, b, n, (int)(i - (size_t)y * n), y, mk);
            float al = ga[a] * (1.f / 255.f) * lv[s];
            if (al > 1.f) al = 1.f;
            if (al > 0.f) blend565(out, b, i, col + s * 3, al);
        }
        k = e;
    }
    if (k < k1) jog_ring_run(out, b, gi, ga, garc, lv, col, k, k1, sfix, pre, pre8);
}


/* the hub never changes between hand-overs: its opaque middle run of each row is kept ready as RGB565 */
static uint16_t jog_hubpk[2][JOG_MAX * JOG_MAX];
static int jog_hubrun[2][JOG_MAX][2];

static void jog_hub_ready(int d, const uint8_t *hub, int hw)
{
    for (int y = 0; y < hw; y++) {
        const uint8_t *h = hub + (size_t)y * hw * 4;
        int x0 = 0, x1 = 0, from = 0;
        for (int x = 0; x < hw; x++) {
            jog_hubpk[d][y * hw + x] = pk(h[x * 4], h[x * 4 + 1], h[x * 4 + 2]);
            if (h[x * 4 + 3] != 255) from = x + 1;
            else if (x + 1 - from > x1 - x0) { x0 = from; x1 = x + 1; }
        }
        jog_hubrun[d][y][0] = x0;
        jog_hubrun[d][y][1] = x1;
    }
}

/* the hub, last: b under the copied run is not read again */
static void jog_hub565(int d, uint16_t *out, uint8_t *b, int n, const uint8_t *hub, int hw, int ho)
{
    for (int j = 0; j < hw; j++) {
        int y = ho + j;
        if (y < 0 || y >= n) continue;
        int x0 = jog_hubrun[d][j][0], x1 = jog_hubrun[d][j][1];
        if (x0 < -ho) x0 = -ho;
        if (x1 > n - ho) x1 = n - ho;
        if (x1 < x0) x1 = x0 = 0;
        for (int i = 0; i < hw; i++) {
            if (i == x0 && x1 > x0) {
                memcpy(out + (size_t)y * n + ho + x0, jog_hubpk[d] + (size_t)j * hw + x0, (size_t)(x1 - x0) * 2);
                i = x1 - 1;
                continue;
            }
            int x = ho + i;
            const uint8_t *h = hub + ((size_t)j * hw + i) * 4;
            if (x < 0 || x >= n || !h[3]) continue;
            blend565(out, b, (size_t)y * n + x, h, h[3] * (1.f / 255.f));
        }
    }
}

/* 0.8.63: what a turning platter cannot change. While the platter turns the cache key changes every frame,
   so jog_one used to copy the whole preblended platter (five bytes a pixel) and blend the whole glow ring
   (34k pixels at the usual size) each time. The glow only follows the beat's four levels and the ring's
   colours, and the painting under the ring is the same for all nine platters except under the finger
   ridges, so: the tables below say which pixels are ring pixels, which of them share their bytes between
   the nine paintings, and which arcs the ring's pixels belong to (an arc is a fixed quarter, and a pixel
   belongs to one arc only). jog_one then copies the base around the ring and repaints only the ring pixels
   that can differ from the picture it already has. The mark is the one layer that crosses the ring, so its
   box is handed to the ring pass, which draws the mark under the glow there. Everything else (playhead,
   cue dot, hub, the row diff) is untouched. ok == 0: the geometry offers no shortcut, jog_one draws the
   picture exactly as it used to. */
#define JOG_TILE 8                               /* the base copy's tile: 8 x 8 pixels */

typedef struct {
    int ok, n, ng;
    const int32_t *gi;
    const uint8_t *ga, *garc;
    const uint16_t *pre565[9];
    const uint8_t *pre8[9];
    uint16_t *rmap;                              /* n*n: the ring index in j->gi order, 0xffff if not ring */
    uint8_t *rsta;                               /* ng: the nine paintings are equal under this pixel */
    int32_t *rgi;                                /* ng: ring pixels grouped by (arc, rsta), ascending */
    uint8_t *rga;
    int g0[8], g1[8];                            /* group 2s: arc s, painting-independent; 2s+1: the rest */
    int32_t *spn;                                /* x pairs: the base copy's memcpy runs */
    int spn0[JOG_MAX + 1];
} jtab_t;

/* one of a deck's two pictures: what it holds, so the next compose knows what it can keep */
typedef struct {
    int ok, gen, plat, n, cur, box[4];
    float lv[4];
} jpic_t;

static jtab_t jtab[2];
static jpic_t jpic[2][2];
static int jtab_gen;

static void jog_tab_clear(jtab_t *t)
{
    free(t->rmap);
    free(t->rsta);
    free(t->rgi);
    free(t->rga);
    free(t->spn);
    memset(t, 0, sizeof *t);
}

static int jog_tab_same(const jtab_t *t, const jog_t *j)
{
    if (!t->gi || t->n != j->n || t->ng != j->ng || t->gi != j->gi || t->ga != j->ga || t->garc != j->garc)
        return 0;
    for (int i = 0; i < 9; i++)
        if (t->pre565[i] != j->pre565[i] || t->pre8[i] != j->pre8[i]) return 0;
    return 1;
}

static int jog_tab_build(jtab_t *t, const jog_t *j)
{
    jog_tab_clear(t);
    int n = j->n, ng = j->ng, nb = j->nb;
    t->n = n;                                  /* the identity, kept even when no table can be built */
    t->ng = ng;
    t->gi = j->gi;
    t->ga = j->ga;
    t->garc = j->garc;
    for (int v = 0; v < 9; v++) {
        t->pre565[v] = j->pre565[v];
        t->pre8[v] = j->pre8[v];
    }
    if (n < 8 || n > JOG_MAX || ng <= 0 || ng >= 0xffff || !j->gi || !j->ga || !j->garc || (nb > 0 && !j->bi))
        return 0;
    for (int i = 0; i < 9; i++)
        if (!j->pre565[i] || !j->pre8[i]) return 0;
    size_t np = (size_t)n * n, i;
    uint16_t *rmap = malloc(np * sizeof *rmap);
    uint8_t *rsta = malloc((size_t)ng);
    int32_t *rgi = malloc((size_t)ng * sizeof *rgi);
    uint8_t *rga = malloc((size_t)ng);
    if (!rmap || !rsta || !rgi || !rga) {
        free(rmap);
        free(rsta);
        free(rgi);
        free(rga);
        return 0;
    }
    for (i = 0; i < np; i++) rmap[i] = 0xffff;
    int ok = 1;
    for (int k = 0; k < ng; k++) {
        int p = j->gi[k];
        if (p < 0 || (size_t)p >= np || j->garc[k] > 3 || rmap[p] != 0xffff) {
            ok = 0;                                /* out of range, or two entries for one pixel */
            break;
        }
        rmap[p] = (uint16_t)k;
        int eq = 1;
        for (int v = 1; v < 9 && eq; v++) {
            size_t o = (size_t)p * 3;
            if (j->pre565[v][p] != j->pre565[0][p] || j->pre8[v][o] != j->pre8[0][o] ||
                j->pre8[v][o + 1] != j->pre8[0][o + 1] || j->pre8[v][o + 2] != j->pre8[0][o + 2])
                eq = 0;
        }
        rsta[k] = (uint8_t)eq;
    }
    for (int k = 0; k < nb && ok; k++) {           /* a playhead or cue pixel that is also a ring pixel */
        int p = j->bi[k];                          /* would need both layers in one pass: no shortcut */
        if (p >= 0 && (size_t)p < np && rmap[p] != 0xffff) ok = 0;
    }
    if (ok) {
        int cnt[8] = {0, 0, 0, 0, 0, 0, 0, 0}, pos[8];
        for (int k = 0; k < ng; k++) cnt[j->garc[k] * 2 + (rsta[k] ? 0 : 1)]++;
        int at = 0;
        for (int g = 0; g < 8; g++) {
            t->g0[g] = at;
            at += cnt[g];
            t->g1[g] = at;
            pos[g] = t->g0[g];
        }
        for (int k = 0; k < ng; k++) {
            int g = j->garc[k] * 2 + (rsta[k] ? 0 : 1), q = pos[g]++;
            rgi[q] = j->gi[k];
            rga[q] = j->ga[k];
        }
        for (int g = 0; g < 8 && ok; g++)          /* a group must ascend: jog_ring looks pixels up by index */
            for (int k = t->g0[g] + 1; k < t->g1[g]; k++)
                if (rgi[k] <= rgi[k - 1]) {
                    ok = 0;
                    break;
                }
    }
    int32_t *spn = NULL;
    if (ok) {                                      /* the runs of pixels the base copy still writes */
        int cap = n * 4, ns = 0;
        spn = malloc((size_t)cap * 2 * sizeof *spn);
        ok = spn != NULL;
        for (int y = 0; y < n && ok; y++) {
            t->spn0[y] = ns;
            const uint16_t *r = rmap + (size_t)y * n;
            int x = 0;
            while (x < n) {
                if (r[x] != 0xffff) {
                    x++;
                    continue;
                }
                int x0 = x;
                while (x < n && r[x] == 0xffff) x++;
                if (ns == cap) {
                    cap *= 2;
                    int32_t *q = realloc(spn, (size_t)cap * 2 * sizeof *spn);
                    if (!q) {
                        ok = 0;
                        break;
                    }
                    spn = q;
                }
                spn[ns * 2] = x0;
                spn[ns * 2 + 1] = x;
                ns++;
            }
        }
        if (ok) t->spn0[n] = ns;
    }
    if (!ok) {
        free(rmap);
        free(rsta);
        free(rgi);
        free(rga);
        free(spn);
        return 0;
    }
    t->rmap = rmap;
    t->rsta = rsta;
    t->rgi = rgi;
    t->rga = rga;
    t->spn = spn;
    t->ok = 1;
    return 1;
}

/* the platter under a wheel, but not under the glow ring's own pixels (those come back one by one) */
static void jog_copy_base(uint16_t *out, uint8_t *b, int n, const uint16_t *pre565, const uint8_t *pre8,
                          const jtab_t *t)
{
    for (int y = 0; y < n; y++) {
        size_t row = (size_t)y * n;
        for (int s = t->spn0[y]; s < t->spn0[y + 1]; s++) {
            int x0 = t->spn[s * 2], x1 = t->spn[s * 2 + 1];
            memcpy(out + row + x0, pre565 + row + x0, (size_t)(x1 - x0) * 2);
            memcpy(b + (row + x0) * 3, pre8 + (row + x0) * 3, (size_t)(x1 - x0) * 3);
        }
    }
}

/* 0.8.42: a hand-over that changes more than the moving numbers (see hd_jog_set) */
static int jog_moved(const jog_t *j, const int32_t *v, const uint64_t *p)
{
    if (j->x != v[0] || j->y != v[1] || j->n != v[2] || j->nb != v[3] || j->ng != v[4] || j->hw != v[5] ||
        j->ho != v[6] || j->loaded != v[7])
        return 1;
    for (int i = 0; i < 9; i++)
        if (j->pre565[i] != (const uint16_t *)(uintptr_t)p[i] || j->pre8[i] != (const uint8_t *)(uintptr_t)p[9 + i])
            return 1;
    return j->bi != (const int32_t *)(uintptr_t)p[18] || j->brr != (const float *)(uintptr_t)p[19] ||
           j->bth != (const float *)(uintptr_t)p[20] || j->gi != (const int32_t *)(uintptr_t)p[21] ||
           j->ga != (const uint8_t *)(uintptr_t)p[22] || j->garc != (const uint8_t *)(uintptr_t)p[23] ||
           j->hub != (const uint8_t *)(uintptr_t)p[24];
}

/* v: x, y, n, nb, ng, hw, ho, loaded, playing; d: pos, speed, t0, loop a, loop b, grid0, beats/s, cue, spin angle,
   spin speed, spin time, s; p: 9 pre565, 9 pre8, bi, brr, bth, gi, ga, garc, hub; v == NULL: off.
   The old pointers are not used after this returns. */
EXPORT void hd_jog_set(int k, const int32_t *v, const double *d, const uint64_t *p, const uint8_t *cols)
{
    double md[12];
    if (k < 0 || k > 1) return;
    if (!d && v) {                       /* CZDJ_C_MOTION: the numbers are in the shared block */
        double m[MO_N];
        if (!mo_read(k, m)) return;
        md[0] = m[0]; md[1] = m[1]; md[2] = m[2]; md[3] = m[3]; md[4] = m[4]; md[5] = m[5];
        md[6] = m[11]; md[7] = m[7]; md[8] = m[12]; md[9] = m[13]; md[10] = m[14]; md[11] = m[15];
        d = md;
    }
    JLOCK(k);
    jog_t *j = &jogs[k];
    int *o = (int *)own[6 + k];
    int off = !v || v[2] < 8 || v[2] > JOG_MAX || v[5] < 0 || v[5] > JOG_MAX || v[0] < 0 || v[1] < 0;
    /* 0.8.42: hd_jog_draw draws a copy without the lock: the moving numbers go over at once; wait for
       it only when the box, the hub (jog_hub_ready's tables) or any pointer the caller may free changes */
    while (j->busy && (off || !j->on || jog_moved(j, v, p)))
        JWAIT(k);
    if (off) {
        j->on = 0;
        o[0] = o[1] = o[2] = o[3] = 0;
    } else {
        int fresh = !j->on || j->loaded != v[7];
        const uint8_t *hub = (const uint8_t *)(uintptr_t)p[24];
        if (!j->on || j->hub != hub || j->hw != v[5]) jog_hub_ready(k, hub, v[5]);
        if (fresh || j->x != v[0] || j->y != v[1] || j->n != v[2] || j->hw != v[5] || j->ho != v[6] ||
            j->bi != (const int32_t *)(uintptr_t)p[18] || j->hub != (const uint8_t *)(uintptr_t)p[24] ||
            j->s != (float)d[11] || memcmp(j->cols, cols, 27))
            j->force = 1;
        for (int i = 0; i < 9; i++) {
            if (j->pre565[i] != (const uint16_t *)(uintptr_t)p[i]) j->force = 1;
            j->pre565[i] = (const uint16_t *)(uintptr_t)p[i];
            j->pre8[i] = (const uint8_t *)(uintptr_t)p[9 + i];
        }
        j->x = v[0]; j->y = v[1]; j->n = v[2]; j->nb = v[3]; j->ng = v[4]; j->hw = v[5]; j->ho = v[6];
        j->loaded = v[7]; j->playing = v[8];
        if (fresh) j->clk.snap = 1;
        j->clk.pos = d[0]; j->clk.speed = d[1]; j->clk.t0 = d[2]; j->clk.la = d[3]; j->clk.lb = d[4];
        j->grid0 = d[5]; j->bps = d[6]; j->cue = d[7]; j->a = d[8]; j->av = d[9]; j->ta = d[10]; j->s = (float)d[11];
        j->bi = (const int32_t *)(uintptr_t)p[18]; j->brr = (const float *)(uintptr_t)p[19];
        j->bth = (const float *)(uintptr_t)p[20]; j->gi = (const int32_t *)(uintptr_t)p[21];
        j->ga = (const uint8_t *)(uintptr_t)p[22]; j->garc = (const uint8_t *)(uintptr_t)p[23];
        j->hub = (const uint8_t *)(uintptr_t)p[24];
        memcpy(j->cols, cols, 27);
        o[0] = j->x; o[2] = j->x + j->n; o[1] = j->y; o[3] = j->y + j->n;
        j->on = 1;
    }
    JUNLOCK(k);
}

static int jog_lower(const float *a, int n, float v)
{
    int lo = 0, hi = n;
    while (lo < hi) {
        int m = (lo + hi) / 2;
        if (a[m] < v) lo = m + 1;
        else hi = m;
    }
    return lo;
}

/* the runs of band pixels with an angle in [lo, hi) degrees, going round (hi - lo < 360) */
static int jog_window(const float *bth, int nb, float lo, float hi, int run[3][2])
{
    int c = 0;
    for (int t = -1; t <= 1; t++) {
        int a = jog_lower(bth, nb, lo + 360.f * t), b = jog_lower(bth, nb, hi + 360.f * t);
        if (b > a) { run[c][0] = a; run[c][1] = b - a; c++; }
    }
    return c;
}

static double jog_mod(double a) { a = fmod(a, 360.0); return a < 0 ? a + 360.0 : a; }

/* one jog at time now into fb, unless it is there already. Called with its lock held. */
static int jog_one(int d, jog_t *j, double now, uint16_t *fb, int stride, int ox, int oy, int cw, int chh)
{
    /* 0.8.62: two pictures a deck, so the picture sent last does not have to be copied row by row: compose
       into the one that is not on the screen, send against the other, then swap them */
    static uint16_t pic[2][2][JOG_MAX * JOG_MAX];
    static int onpic[2];
    static uint8_t scratch[JOG_MAX * JOG_MAX * 3];
    uint16_t *out;
    int n = j->n;
    if (!j->on || j->x + n > cw || j->y + n > chh) return 0;
    /* 0.8.74: the numbers, from the shared block when it is bound (else the last hd_jog_set's) */
    {
        double m[MO_N];
        if (mo_read(d, m)) {
            j->clk.pos = m[0]; j->clk.speed = m[1]; j->clk.t0 = m[2]; j->clk.la = m[3]; j->clk.lb = m[4];
            j->grid0 = m[5]; j->cue = m[7]; j->bps = m[11];
            j->a = m[12]; j->av = m[13]; j->ta = m[14];
            j->s = (float)m[15];
        }
    }
    if (now - j->clk.t0 > 0.25) j->clk.snap = 1;     /* a stalled UI: stand still, do not creep and snap back */
    double p = j->loaded ? sc_pos(&j->clk, now) : 0.0;
    double age = now - j->ta;
    age = age < 0 ? 0 : age > 0.25 ? 0.25 : age;
    double spin = j->a + j->av * age;
    double pa = jog_mod(p * 200.0 + spin), ca = jog_mod(j->cue * 200.0 + spin);
    int plat = ((int)(pa / 4.0) % 90) % 9;
    float lv[4], base = j->loaded ? 0.42f : 0.12f;
    lv[0] = lv[1] = lv[2] = lv[3] = base;
    int cur = -1;
    if (j->loaded) {
        double beat = (p - j->grid0) * j->bps, top = 1.0;
        double whole = floor(beat);
        cur = (int)(((long long)whole % 4 + 4) % 4);
        if (j->playing) {
            double r = 1 - (beat - whole);
            top = 0.45 + 0.55 * r * r;
        }
        lv[cur] = (float)(top > 0.42 + 0.2 ? top : 0.42 + 0.2);
    }
    int key[7] = {plat, (int)(pa * 16.0), j->loaded ? (int)(ca * 4.0) : -1,
                  (int)(lv[0] * 255) | (int)(lv[1] * 255) << 16, (int)(lv[2] * 255) | (int)(lv[3] * 255) << 16,
                  cur, j->loaded};
    static int jdg[2];                    /* CZDJ_HDDRM: a flip means a new back buffer: redraw whole */
    if (jdg[d & 1] != hdrm_gen) {
        jdg[d & 1] = hdrm_gen;
        j->force = 1;
    }
    if (!j->force && !memcmp(key, j->key, sizeof key)) return 0;
    const uint8_t *col = j->cols + (cur == 0 ? 12 : 0), *cuec = j->cols + 24;
    int run[3][2], c;
    /* 0.8.63: what this picture can keep (see jtab_t / jpic_t) */
    jtab_t *t = &jtab[d & 1];
    /* force (hd_jog_set saw new colours, pointers or a new box): new tables too, as freed arrays can come
       back at the same address with other pixels */
    if (j->force || !jog_tab_same(t, j)) {           /* a new platter, glow or place: new tables */
        jog_tab_build(t, j);
        jtab_gen++;
        jpic[d & 1][0].ok = jpic[d & 1][1].ok = 0;
    }
    int bidx = onpic[d & 1] ^ 1;
    jpic_t *P = &jpic[d & 1][bidx];
    out = pic[d & 1][bidx];
    int redraw = j->force || !t->ok || !P->ok || P->gen != jtab_gen || P->n != n;
    int basechg = redraw || P->plat != plat;            /* the painting under the ring may differ */
    jmark_t mk;
    int box[4], ubox[4];
    jog_mark_geo(n, j->s, (float)pa, &mk, box);
    ubox[0] = box[0]; ubox[1] = box[1]; ubox[2] = box[2]; ubox[3] = box[3];
    if (!redraw && P->box[2] > P->box[0] && P->box[3] > P->box[1]) {   /* the mark left some ring pixels */
        if (P->box[0] < ubox[0]) ubox[0] = P->box[0];
        if (P->box[1] < ubox[1]) ubox[1] = P->box[1];
        if (P->box[2] > ubox[2]) ubox[2] = P->box[2];
        if (P->box[3] > ubox[3]) ubox[3] = P->box[3];
    }
    if (t->ok)
        jog_copy_base(out, scratch, n, j->pre565[plat], j->pre8[plat], t);
    else {
        memcpy(out, j->pre565[plat], (size_t)n * n * 2);
        memcpy(scratch, j->pre8[plat], (size_t)n * n * 3);
    }
    jog_mark565(out, scratch, n, &mk, box, t->ok ? t->rmap : NULL);                                /* the mark */
    if (j->loaded) {                                  /* the playhead: 12 degrees ahead, 100 of trail */
        c = jog_window(j->bth, j->nb, (float)pa - 101.f, (float)pa + 13.f, run);
        for (int i = 0; i < c; i++)
            jog_head565(out, scratch, (float)pa, run[i][1], j->bi + run[i][0], j->brr + run[i][0],
                        j->bth + run[i][0]);
    }
    if (t->ok) {                                      /* the glow: one arc at a time, the quiet ones skipped */
        int colchg = redraw || ((cur == 0) != (P->cur == 0));
        for (int s = 0; s < 4; s++) {
            int ac = colchg || lv[s] != P->lv[s];
            jog_ring(out, scratch, n, t->rgi, t->rga, NULL, lv, col, t->g0[2 * s], t->g1[2 * s], s,
                     ac, j->pre565[plat], j->pre8[plat], &mk, box, ubox);
            jog_ring(out, scratch, n, t->rgi, t->rga, NULL, lv, col, t->g0[2 * s + 1], t->g1[2 * s + 1], s,
                     ac || basechg, j->pre565[plat], j->pre8[plat], &mk, box, ubox);
        }
    } else
        jog_ring(out, scratch, n, j->gi, j->ga, j->garc, lv, col, 0, j->ng, -1, 1, NULL, NULL, NULL, NULL,
                 NULL);
    if (j->loaded) {                                  /* the cue dot: under 8 degrees either side */
        c = jog_window(j->bth, j->nb, (float)ca - 10.f, (float)ca + 10.f, run);
        for (int i = 0; i < c; i++)
            jog_finish565(out, scratch, n, run[i][1], j->bi + run[i][0], j->brr + run[i][0], j->bth + run[i][0],
                          1, (float)ca, cuec, 0, j->gi, j->ga, j->garc, lv, col, NULL, 0, 0, 0);
    }
    jog_hub565(d, out, scratch, n, j->hub, j->hw, j->ho);
    /* what the picture now holds, for the next compose into this buffer */
    P->ok = t->ok;
    P->gen = jtab_gen;
    P->plat = plat;
    P->n = n;
    P->cur = cur;
    memcpy(P->lv, lv, sizeof lv);
    memcpy(P->box, box, sizeof box);
    /* 0.8.49: the framebuffer is slow to write; send only the changed span of each row, against the
       last picture sent (kept in cached memory). A forced draw sends everything. */
    static int lastn[2];
    static const uint16_t *lastfb[2];
    static int jmg[2];
    uint16_t *L = pic[d & 1][onpic[d & 1]];
    const uint16_t *at = fb + (size_t)(oy + j->y) * stride + ox + j->x;
    int full = j->force || lastn[d & 1] != n || lastfb[d & 1] != at || jmg[d & 1] != mask_gen;
    jmg[d & 1] = mask_gen;
    for (int Y = 0; Y < n; Y++) {
        uint16_t *o = out + (size_t)Y * n, *l = L + (size_t)Y * n;
        int a = 0, b = n;
        if (!full) {
            uint64_t x, y;                        /* 0.8.62: four pixels at a time */
            while (a + 4 <= n) {
                memcpy(&x, o + a, 8);
                memcpy(&y, l + a, 8);
                if (x != y) break;
                a += 4;
            }
            while (a < n && o[a] == l[a]) a++;
            if (a == n) continue;
            while (b - 4 >= a) {
                memcpy(&x, o + b - 4, 8);
                memcpy(&y, l + b - 4, 8);
                if (x != y) break;
                b -= 4;
            }
            while (o[b - 1] == l[b - 1]) b--;
        }
        mrow(fb + (size_t)(oy + j->y + Y) * stride + ox + j->x + a, o + a, j->x + a, j->y + Y, b - a, msk);
    }
    onpic[d & 1] ^= 1;                                /* the picture just composed is the one on the screen */
    lastn[d & 1] = n;
    lastfb[d & 1] = at;
    memcpy(j->key, key, sizeof key);
    j->force = 0;
    return 1;
}

/* draw the jogs whose picture changed. Returns how many. Only one caller at a time (the jog thread, or a test). */
EXPORT int hd_jog_draw(double now, uint16_t *fb, int stride, int ox, int oy, int cw, int chh)
{
    int done = 0;
    for (int k = 0; k < 2; k++) {
        JLOCK(k);
        jog_t *J = &jogs[k];
        if (!J->on) {
            JUNLOCK(k);
            continue;
        }
        jog_t c = *J;                                 /* 0.8.42: draw a copy, unlocked (hd_jog_set) */
        J->force = 0;
        J->clk.snap = 0;
        J->busy = 1;
        JUNLOCK(k);
        int drew = jog_one(k, &c, now, fb, stride, ox, oy, cw, chh);
        JLOCK(k);
        J->clk.p = c.clk.p;                           /* the clock's run: what jog_one moved it to */
        J->clk.tl = c.clk.tl;
        J->clk.snap |= c.clk.snap;                    /* (or a snap hd_jog_set asked for meanwhile) */
        if (drew)
            memcpy(J->key, c.key, sizeof c.key);
        else
            J->force |= c.force;
        J->busy = 0;
        JWAKE(k);
        JUNLOCK(k);
        done += drew;
    }
    return done;
}

EXPORT void hd_jog_stop(void) { jog_stop = 1; }
EXPORT void hd_jog_start(void) { jog_stop = 0; }

/* the jog thread's body, paced as hd_scroll_run. stats: ticks that drew, their draw time in us. */
EXPORT void hd_jog_run(int fd, double fps, uint16_t *fb, int stride, int ox, int oy, int cw, int chh,
                       volatile uint32_t *stats)
{
    double period = 1.0 / (fps > 5 ? fps : 60), due = sc_now();
    hd_draw_rt();
    while (!jog_stop) {
        double t = sc_now();
        hdrm_begin();
        uint16_t *targ; int tstride;
        hdrm_target(fb, stride, &targ, &tstride);
        int n = hd_jog_draw(t, targ, tstride, ox, oy, cw, chh);
        hdrm_end();
        if (n) { stats[0]++; stats[1] += (uint32_t)((sc_now() - t) * 1e6); }
        due += period;
        double now = sc_now(), wait = due - now;
        if (wait < 0.002) { wait = 0.002; due = now + wait; }
        int idle = !jogs[0].on && !jogs[1].on;
        if (idle) wait = 0.02;
#ifdef _WIN32
        (void)fd;
        Sleep((DWORD)(wait * 1000));
#else
        uint32_t zero = 0;
        int sync = !idle && fd >= 0 && (wait > 0.006 || sc_latesync);
        if (sync) { if (wait > 0.006) wait -= 0.005; else { wait = 0; sc_late_n++; } }
        struct timespec ts = {0, (long)(wait * 1e9)};
        nanosleep(&ts, NULL);
        if (sync) {
            double t0 = sc_now();
            int err = ioctl(fd, 0x40044620 /* FBIO_WAITFORVSYNC */, &zero);
            double v = sc_now();
            if (!err && v - t0 > 0.0002) {
                due = v;
                sc_vsync_at(v);
            }
            else if (due > v) {
                struct timespec r = {0, (long)((due - v) * 1e9)};
                nanosleep(&r, NULL);
            }
        }
#endif
    }
}

/* 0.3.110: the built-in panel's jogs and title lines, drawn by the jog thread too (with HDMI, or alone).
   A jog is cmix_jog's picture (Python passes its address, so the pixels are the Python path's) of the angle
   of the moment, converted as hd_565 does. (mk110.py appends this.) */
typedef void (*cmix_jog_fn)(uint8_t *, const uint8_t *, int, int, int, int, int, const uint8_t *, const uint8_t *,
                            int, const int32_t *, const float *, const int32_t *, const float *, const float *,
                            int, const int32_t *, const float *, const float *, float, int, int, const int32_t *,
                            const uint8_t *);
#define PJ_MAX 96
#define PJ_STEPS 90

typedef struct {
    int on, force;
    int x, y, n, loaded, playing, ng, nc, nh;        /* panel pixels */
    double bps, grid0, cue, a, av, ta;
    lane_t clk;
    cmix_jog_fn fn;
    const uint8_t *bg, *lit[PJ_STEPS], *idle[PJ_STEPS], *hv;
    const int32_t *gi, *arc, *ci, *hi;
    const float *ga, *cr, *cth, *col[2];
    int key[6];
} pjog_t;

static pjog_t pjogs[2];
static text_t ptexts[4];

/* v: x, y, n, loaded, playing, ng, nc, nh; d: pos, speed, t0, loop a, loop b, grid0, beats/s, cue, spin angle,
   spin speed, spin time; p: cmix_jog, bg crop (n x n x 3), 90 lit, 90 idle, gi, ga, arc, ci, cr, cth, hub index,
   hub pixels, ring colours, the downbeat's; v == NULL: off. The old pointers are not used after this returns. */
EXPORT void hd_pjog_set(int k, const int32_t *v, const double *d, const uint64_t *p)
{
    double md[11];
    if (k < 0 || k > 1) return;
    if (!d && v) {                       /* CZDJ_C_MOTION: the numbers are in the shared block */
        double m[MO_N];
        if (!mo_read(k, m)) return;
        md[0] = m[0]; md[1] = m[1]; md[2] = m[2]; md[3] = m[3]; md[4] = m[4]; md[5] = m[5];
        md[6] = m[11]; md[7] = m[7]; md[8] = m[12]; md[9] = m[13]; md[10] = m[14];
        d = md;
    }
    JLOCK(k);
    pjog_t *j = &pjogs[k];
    if (!v || v[2] < 8 || v[2] > PJ_MAX || v[0] < 0 || v[1] < 0 || !p[0]) {
        j->on = 0;
    } else {
        int fresh = !j->on || j->loaded != v[3];
        if (fresh || j->x != v[0] || j->y != v[1] || j->n != v[2] || j->nh != v[7]) j->force = 1;
#define TAKE(field, i) do { if (j->field != (void *)(uintptr_t)p[i]) j->force = 1; \
                            j->field = (void *)(uintptr_t)p[i]; } while (0)
        for (int i = 0; i < PJ_STEPS; i++) { TAKE(lit[i], 2 + i); TAKE(idle[i], 92 + i); }
        TAKE(bg, 1); TAKE(gi, 182); TAKE(ga, 183); TAKE(arc, 184); TAKE(ci, 185); TAKE(cr, 186); TAKE(cth, 187);
        TAKE(hi, 188); TAKE(hv, 189); TAKE(col[0], 190); TAKE(col[1], 191);
#undef TAKE
        j->fn = (cmix_jog_fn)(uintptr_t)p[0];
        j->x = v[0]; j->y = v[1]; j->n = v[2]; j->loaded = v[3]; j->playing = v[4];
        j->ng = v[5]; j->nc = v[6]; j->nh = v[7];
        if (fresh) j->clk.snap = 1;
        j->clk.pos = d[0]; j->clk.speed = d[1]; j->clk.t0 = d[2]; j->clk.la = d[3]; j->clk.lb = d[4];
        j->grid0 = d[5]; j->bps = d[6]; j->cue = d[7]; j->a = d[8]; j->av = d[9]; j->ta = d[10];
        j->on = 1;
    }
    JUNLOCK(k);
}

static int pj_one(pjog_t *j, double now, uint16_t *fb, int stride, int w, int h)
{
    static uint8_t rgb[PJ_MAX * PJ_MAX * 3];
    int n = j->n;
    if (!j->on || j->x + n > w || j->y + n > h) return 0;
    /* 0.8.74: the numbers, from the shared block when it is bound (else the last hd_pjog_set's) */
    lane_t lc = j->clk;
    double grid0 = j->grid0, bps = j->bps, cue = j->cue, a = j->a, av = j->av, ta = j->ta, m[MO_N];
    if (mo_read((int)(j - pjogs), m)) {
        lc.pos = m[0]; lc.speed = m[1]; lc.t0 = m[2]; lc.la = m[3]; lc.lb = m[4];
        grid0 = m[5]; cue = m[7]; bps = m[11];
        a = m[12]; av = m[13]; ta = m[14];
    }
    if (now - lc.t0 > 0.25) lc.snap = 1;
    double p = j->loaded ? sc_pos(&lc, now) : 0.0;
    j->clk.p = lc.p; j->clk.tl = lc.tl; j->clk.snap = lc.snap;
    double age = now - ta;
    age = age < 0 ? 0 : age > 0.25 ? 0.25 : age;
    double spin = a + av * age;
    double pa = jog_mod(p * 200.0 + spin), ca = j->loaded ? jog_mod(cue * 200.0 + spin) : 0.0;
    int st = (int)(pa / (360.0 / PJ_STEPS)) % PJ_STEPS;
    float lv[4], base = j->loaded ? 0.42f : 0.12f;
    lv[0] = lv[1] = lv[2] = lv[3] = base;
    int cur = -1;
    if (j->loaded) {
        double beat = (p - grid0) * bps, top = 1.0, whole = floor(beat);
        cur = (int)(((long long)whole % 4 + 4) % 4);
        if (j->playing) {
            double r = 1 - (beat - whole);
            top = 0.45 + 0.55 * r * r;
        }
        lv[cur] = (float)(top > 0.42 + 0.2 ? top : 0.42 + 0.2);
    }
    int key[6] = {st, (int)(ca * 8.0), (int)(lv[0] * 255) | (int)(lv[1] * 255) << 16,
                  (int)(lv[2] * 255) | (int)(lv[3] * 255) << 16, cur, j->loaded};
    static int pmg[2];
    int pk_ = j == &pjogs[1];
    if (pmg[pk_] != mask_gen) {
        pmg[pk_] = mask_gen;
        j->force = 1;
    }
    if (!j->force && !memcmp(key, j->key, sizeof key)) return 0;
    j->fn(rgb, j->bg, n, n, 0, 0, n, j->loaded ? j->lit[st] : NULL, j->loaded ? NULL : j->idle[st],
          j->ng, j->gi, j->ga, j->arc, j->col[cur == 0], lv, j->nc, j->ci, j->cr, j->cth, (float)ca, j->loaded,
          j->nh, j->hi, j->hv);
    for (int Y = 0; Y < n; Y++) {
        uint16_t row[PJ_MAX];
        const uint8_t *q = rgb + (size_t)Y * n * 3;
        for (int X = 0; X < n; X++, q += 3) row[X] = pk(q[0], q[1], q[2]);
        mrow(fb + (size_t)(j->y + Y) * stride + j->x, row, j->x, j->y + Y, n, pmsk);
    }
    memcpy(j->key, key, sizeof key);
    j->force = 0;
    return 1;
}

/* as hd_text_set, in panel pixels; line k belongs to deck k / 2 and uses that deck's lock */
EXPORT void hd_ptext_set(int k, const int32_t *v, const double *d, const uint16_t *src)
{
    if (k < 0 || k > 3) return;
    JLOCK(k >> 1);
    text_t *t = &ptexts[k];
    if (!v || v[0] < 0 || v[1] < 0 || v[2] < 1 || v[3] < 1 || v[4] <= v[2]) {
        t->on = 0;
    } else {
        if (!t->on || t->src != src || t->x != v[0] || t->y != v[1]) t->drawn = -1;
        t->x = v[0]; t->y = v[1]; t->w = v[2]; t->h = v[3]; t->len = v[4];
        t->t0 = d[0]; t->hold = d[1]; t->rate = d[2]; t->src = src;
        t->on = 1;
    }
    JUNLOCK(k >> 1);
}

static int ptx_one(text_t *t, double now, uint16_t *fb, int stride, int w, int h)
{
    if (!t->on || t->x + t->w > w || t->y + t->h > h) return 0;
    double age = now - t->t0, period = t->hold + t->len / t->rate;
    age = age > 0 ? fmod(age, period) : 0;
    long long off = age > t->hold ? (long long)((age - t->hold) * t->rate) % t->len : 0;
    if (off == t->drawn) return 0;
    int a = t->len - (int)off < t->w ? t->len - (int)off : t->w;
    for (int Y = 0; Y < t->h; Y++) {
        uint16_t *q = fb + (size_t)(t->y + Y) * stride + t->x;
        const uint16_t *p = t->src + (size_t)Y * t->len;
        memcpy(q, p + off, (size_t)a * 2);
        if (a < t->w) memcpy(q + a, p, (size_t)(t->w - a) * 2);
    }
    t->drawn = off;
    return 1;
}

/* CZDJ_C_PCLOCK (hd_version 23): the built-in panel's CDJ clock fields, formatted and stamped by the panel
   draw thread at its rate -- the same four readouts hd_clock_set puts on the HDMI at scale s, which
   App.twin_text queued for the panel as low-res strips before. hd_pclock_set only stores, as hd_pjog_set
   does: the thread works out the position and the digits when it ticks. The box is the clock lane's
   CLK_W x CLK_H low-res cells at (x, y), the formatter is the lane's (clock_fmt / clock_stamp at scale 1)
   and bg / tiles are clock_assets' at scale 1, so the box is the strips' pixels exactly. */
typedef struct {
    int on, force, x, y;                 /* the box's top-left, panel pixels */
    lane_t clk;                          /* pos, speed, t0, la, lb advanced by sc_pos() */
    double dur, tempo, bpm;              /* track length (s), d.tempo (%), d.eff_bpm() */
    const uint16_t *bg, *tiles;          /* CLK_H x CLK_W and 4 * 16 (9 x 6) RGB565 */
    long long key[5];                    /* drawn state: {el_f, left_f, red, tempo_q, bpm_q} */
} pclk_t;

static pclk_t pclocks[2];

/* the four readouts at the clamped position p, exactly as App.twin_text formats them */
static void pclk_fmt(const pclk_t *c, double p, long long key[5],
                     char pt[24], char rt[24], char bpm[24], char el[24])
{
    if (p < 0) p = 0;
    if (p > c->dur) p = c->dur;
    double left = c->dur - p;
    long long ef = (long long)(p * 75.0), lf = (long long)((left > 0 ? left : 0) * 75.0);
    long long tq = clock_centi(c->tempo), bq = clock_centi(c->bpm);
    key[0] = ef; key[1] = lf; key[2] = left < 30.0; key[3] = tq; key[4] = bq;
    clock_fmt(ef, lf, tq, bq, c->tempo, pt, rt, bpm, el);
}

/* d: pos, speed, t0, loop a, loop b, dur, tempo, eff_bpm (hd_clock_set's eight); d == NULL: off.
   The old pointers are not used after this returns. */
EXPORT void hd_pclock_set(int k, int x, int y, const uint16_t *bg, const uint16_t *tiles, const double *d)
{
    if (k < 0 || k > 1) return;
    JLOCK(k);
    pclk_t *c = &pclocks[k];
    if (!d || x < 0 || y < 0 || !bg || !tiles) {
        c->on = 0;
    } else {
        if (!c->on || c->bg != bg || c->tiles != tiles || c->x != x || c->y != y) {
            c->force = 1;
            c->clk.snap = 1;
        }
        c->x = x; c->y = y;
        c->clk.pos = d[0]; c->clk.speed = d[1]; c->clk.t0 = d[2]; c->clk.la = d[3]; c->clk.lb = d[4];
        c->dur = d[5]; c->tempo = d[6]; c->bpm = d[7];
        c->bg = bg; c->tiles = tiles;
        c->on = 1;
    }
    JUNLOCK(k);
}

/* hand the box back: Python draws the strips again. The old pointers are not used after this returns. */
EXPORT void hd_pclock_off(int k)
{
    if (k < 0 || k > 1) return;
    JLOCK(k);
    pclocks[k].on = 0;
    JUNLOCK(k);
}

/* the four readouts the lane would stamp at now, as "pt|rt|bpm|el" (a formatter test hook: no pixels).
   Returns 0 when nothing is armed for deck k. */
EXPORT int hd_pclock_text(int k, double now, char *out, int n)
{
    if (k < 0 || k > 1 || !out || n < 8) return 0;
    int ok;
    JLOCK(k);
    pclk_t *c = &pclocks[k];
    ok = c->on;
    if (ok) {
        long long key[5];
        char pt[24], rt[24], bpm[24], el[24];
        pclk_fmt(c, sc_pos(&c->clk, now), key, pt, rt, bpm, el);
        snprintf(out, (size_t)n, "%s|%s|%s|%s", pt, rt, bpm, el);
    }
    JUNLOCK(k);
    return ok;
}

/* one deck's panel box at time now, unless it is there already. Called with the deck's lock held. */
static int pclk_one(int k, double now, uint16_t *fb, int stride, int w, int h)
{
    static uint16_t buf[CLK_W * CLK_H];
    static int pmg[2];
    pclk_t *c = &pclocks[k];
    if (!c->on || c->x + CLK_W > w || c->y + CLK_H > h) return 0;
    if (now - c->clk.t0 > 0.25) c->clk.snap = 1;       /* a stalled UI: stand still, do not creep */
    long long key[5];
    char pt[24], rt[24], bpm[24], el[24];
    pclk_fmt(c, sc_pos(&c->clk, now), key, pt, rt, bpm, el);
    int under = mhit(c->x, c->y, c->x + CLK_W, c->y + CLK_H, pmsk);
    if (pmg[k] != mask_gen) {
        pmg[k] = mask_gen;
        c->force = 1;
    }
    if (!c->force && !memcmp(key, c->key, sizeof key)) return 0;
    int Lp = (int)strlen(pt), Lr = (int)strlen(rt), Lb = (int)strlen(bpm), Le = (int)strlen(el);
    const char *dot = strchr(pt, '.'), *bdt = strchr(bpm, '.');
    int px = dot && bdt ? 6 + ((int)(bdt - bpm) - (int)(dot - pt)) * 6 : 6;
    int rx = 99 - Lr * 6, ex = 99 - Le * 6;
    if (px < 0 || px + Lp * 6 > CLK_W || rx < 0 || ex < 0 || Lb > 16) return 0;
    if (!c->force && !under && key[0] / 75 == c->key[0] / 75 && key[1] / 75 == c->key[1] / 75 &&
        key[2] == c->key[2] && key[3] == c->key[3] && key[4] == c->key[4]) {
        /* ff only: the seconds, the pitch and the BPM are on the panel, stamp the four ff tiles over it */
        uint16_t *dst = fb + (size_t)c->y * stride + c->x;
        clock_stamp(c->tiles, 1, dst, stride, rt, rx, 0, key[2] ? 1 : 0, Lr - 2, Lr, 1);
        clock_stamp(c->tiles, 1, dst, stride, el, ex, 9, 2, Le - 2, Le, 0);
    } else {
        for (int Y = 0; Y < CLK_H; Y++)
            memcpy(buf + (size_t)Y * CLK_W, c->bg + (size_t)Y * CLK_W, (size_t)CLK_W * 2);
        clock_stamp(c->tiles, 1, buf, CLK_W, pt, px, 0, 0, 0, Lp, 0);
        clock_stamp(c->tiles, 1, buf, CLK_W, rt, rx, 0, key[2] ? 1 : 0, 0, Lr, 1);
        clock_stamp(c->tiles, 1, buf, CLK_W, bpm, 6, 9, 3, 0, Lb, 0);
        clock_stamp(c->tiles, 1, buf, CLK_W, el, ex, 9, 2, 0, Le, 0);
        for (int Y = 0; Y < CLK_H; Y++)
            mrow(fb + (size_t)(c->y + Y) * stride + c->x, buf + (size_t)Y * CLK_W,
                 c->x, c->y + Y, CLK_W, pmsk);
    }
    memcpy(c->key, key, sizeof key);
    c->force = 0;
    return 1;
}

/* the panel jogs, lines and clocks whose picture changed, at time now. Returns how many. One caller at a time. */
EXPORT int hd_panel_draw(double now, uint16_t *fb, int stride, int w, int h)
{
    int done = 0;
    if (!fb) return 0;
    for (int k = 0; k < 2; k++) {
        JLOCK(k);
        done += pj_one(&pjogs[k], now, fb, stride, w, h);
        done += ptx_one(&ptexts[k * 2], now, fb, stride, w, h);
        done += ptx_one(&ptexts[k * 2 + 1], now, fb, stride, w, h);
        done += pclk_one(k, now, fb, stride, w, h);
        JUNLOCK(k);
    }
    return done;
}

/* hd_jog_run for both screens (either may be NULL). stats: HDMI ticks that drew, their us; the panel's. */
EXPORT void hd_jog_run2(int fd, double fps, uint16_t *fb, int stride, int ox, int oy, int cw, int chh,
                        uint16_t *pfb, int pstride, int pw, int ph, volatile uint32_t *stats)
{
    double period = 1.0 / (fps > 5 ? fps : 60), due = sc_now();
    hd_draw_rt();
    while (!jog_stop) {
        double t = sc_now();
        hdrm_begin();
        uint16_t *targ; int tstride;
        hdrm_target(fb, stride, &targ, &tstride);
        int n = fb ? hd_jog_draw(t, targ, tstride, ox, oy, cw, chh) : 0;
        hdrm_end();
        double t1 = sc_now();
        if (n) { stats[0]++; stats[1] += (uint32_t)((t1 - t) * 1e6); }
        int m = hd_panel_draw(t, pfb, pstride, pw, ph);
        if (m) { stats[2]++; stats[3] += (uint32_t)((sc_now() - t1) * 1e6); }
        due += period;
        double now = sc_now(), wait = due - now;
        if (wait < 0.002) { wait = 0.002; due = now + wait; }
        int idle = !jogs[0].on && !jogs[1].on && !pjogs[0].on && !pjogs[1].on && !pclocks[0].on &&
                   !pclocks[1].on && !ptexts[0].on && !ptexts[1].on && !ptexts[2].on && !ptexts[3].on;
        if (idle) wait = 0.02;
#ifdef _WIN32
        (void)fd;
        Sleep((DWORD)(wait * 1000));
#else
        uint32_t zero = 0;
        int sync = !idle && fd >= 0 && (wait > 0.006 || sc_latesync);
        if (sync) { if (wait > 0.006) wait -= 0.005; else { wait = 0; sc_late_n++; } }
        struct timespec ts = {0, (long)(wait * 1e9)};
        nanosleep(&ts, NULL);
        if (sync) {
            double t0 = sc_now();
            int err = ioctl(fd, 0x40044620 /* FBIO_WAITFORVSYNC */, &zero);
            double v = sc_now();
            if (!err && v - t0 > 0.0002) {
                due = v;
                sc_vsync_at(v);
                sc_stag_wait(0, v, t);
            }
            else if (due > v) {
                struct timespec r = {0, (long)((due - v) * 1e9)};
                nanosleep(&r, NULL);
            }
        }
#endif
    }
}

/* 0.8.64: the wave thread and the jog thread draw into the same frame on the same vertical sync: two
   wakeups per tick for one screen's work, and the boxes' order on the frame changed from tick to tick.
   hd_merge_draw is that tick in a fixed order (the wave, then the jogs, then the panel's jogs and titles)
   and hd_merge_run2 paces it once per vsync. czdj.py starts the two threads as before with
   CZDJ_JOG_MERGE=0, or when the library is older (hd_version < 15). A pixel test calls hd_merge_draw at
   the same times as the separate calls: the frame must be the two threads' with that order.
   stats (8): the wave's ticks that drew and their us, the jogs', the panel's (per lane), the longest pass
   in us, and how many passes took past 16.67 ms (a 60 fps frame). */

/* CZDJ_PIN=<1>: the draw thread alone on core 3 (the UI has core 0, the HDMI worker core 1), so the busy
   main thread and the audio engine's wakeups no longer pull it off its core. 0 (the default): no syscalls. */
static void hd_draw_pin(void)
{
#ifndef _WIN32
    const char *e = getenv("CZDJ_PIN");
    if (!e || atoi(e) <= 0) return;
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(3, &set);
    pthread_setaffinity_np(pthread_self(), sizeof set, &set);
#endif
}

EXPORT int hd_merge_draw(double now, int s, uint16_t *fb, int stride, int ox, int oy, int cw, int chh,
                         uint16_t *pfb, int pstride, int pw, int ph, volatile uint32_t *stats)
{
    double t0 = sc_now();
    int n = hd_scroll_draw2(now, s, fb, stride, ox, oy, cw, chh, pfb, pstride, pw, ph);
    n += tx_draw(now, fb, stride, ox, oy, cw, chh);
    n += hd_clock_draw(now, s, fb, stride, ox, oy, cw, chh);
    double t1 = sc_now();
    if (n) { stats[0]++; stats[1] += (uint32_t)((t1 - t0) * 1e6); }
    int m = fb ? hd_jog_draw(now, fb, stride, ox, oy, cw, chh) : 0;
    double t2 = sc_now();
    if (m) { stats[2]++; stats[3] += (uint32_t)((t2 - t1) * 1e6); }
    int p = hd_panel_draw(now, pfb, pstride, pw, ph);
    double t3 = sc_now();
    if (p) { stats[4]++; stats[5] += (uint32_t)((t3 - t2) * 1e6); }
    uint32_t us = (uint32_t)((t3 - t0) * 1e6);
    if (us > stats[6]) stats[6] = us;
    if (us > 16667) stats[7]++;
    return n + m + p;
}

/* the merged thread's body, paced as hd_scroll_run2 / hd_jog_run2 (it ends when either lane is stopped) */
EXPORT void hd_merge_run2(int fd, double fps, int s, uint16_t *fb, int stride, int ox, int oy, int cw, int chh,
                          uint16_t *pfb, int pstride, int pw, int ph, volatile uint32_t *stats)
{
    double period = 1.0 / (fps > 5 ? fps : 60), due = sc_now();
    hd_draw_rt();
    hd_draw_pin();
    while (!sc_stop && !jog_stop) {
        double t = sc_now();
        hdrm_begin();
        uint16_t *targ; int tstride;
        hdrm_target(fb, stride, &targ, &tstride);
        int n = hd_merge_draw(t, s, targ, tstride, ox, oy, cw, chh, pfb, pstride, pw, ph, stats);
        hdrm_end();
        due += period;
        double now = sc_now(), wait = due - now;
        if (wait < 0.002) { wait = 0.002; due = now + wait; }
        int idle = !n && !jogs[0].on && !jogs[1].on && !pjogs[0].on && !pjogs[1].on && !pclocks[0].on &&
                   !pclocks[1].on && !ptexts[0].on && !ptexts[1].on && !ptexts[2].on && !ptexts[3].on;
        if (idle) wait = 0.02;
#ifdef _WIN32
        (void)fd;
        Sleep((DWORD)(wait * 1000));
#else
        uint32_t zero = 0;
        int sync = !idle && fd >= 0 && (wait > 0.006 || sc_latesync);
        if (sync) { if (wait > 0.006) wait -= 0.005; else { wait = 0; sc_late_n++; } }
        struct timespec ts = {0, (long)(wait * 1e9)};
        nanosleep(&ts, NULL);
        if (sync) {
            double t0 = sc_now();
            int err = ioctl(fd, 0x40044620 /* FBIO_WAITFORVSYNC */, &zero);
            double v = sc_now();
            if (!err && v - t0 > 0.0002) {
                due = v;
                sc_vsync_at(v);
                sc_stag_wait(1, v, t);
            }
            else if (due > v) {
                struct timespec r = {0, (long)((due - v) * 1e9)};
                nanosleep(&r, NULL);
            }
        }
#endif
    }
}
