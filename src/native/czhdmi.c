/* 0.3.57 native HDMI (NATIVE 1080): ZeroJ draws its 320x170 frame as usual; the text and the 7-segment
   numbers are kept aside as full-resolution overlays. This library scales the text-free low-res base by s
   (nearest) into the RGB565 framebuffer, only in the dirty cells, then blends the overlays over it, again
   only inside dirty cells. Everything is clipped to the w*s x h*s frame (and to cw x chh) placed at (ox, oy) in fb.
   Overlays blend against the base colour under them (they never read the framebuffer back). */
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <math.h>
#include <stdlib.h>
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

EXPORT int hd_version(void) { return 12; }    /* 12: hd_clock_set / hd_clock_draw (LCD clock lanes); 11: hd_pjog_set / hd_ptext_set / hd_jog_run2; 10: hd_jog_set / hd_jog_run; 9: hd_scroll_draw2 / hd_scroll_run2 (panel lanes); 8: hd_scroll_*; 7: hd_frame_r / hd_copy_rects / hd_565 */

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
                memcpy(q + a0, row + a0, (size_t)(a1 - a0) * 2);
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
    static const uint8_t markc[3] = {250, 250, 255};
    const float rad = 3.14159265f / 180.f;
    {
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
                if (a > 0.f) blend565(out, b, (size_t)y * n + x, markc, a);
            }
    }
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
            float rr = brr[k], dd = fabsf(fmodf(bth[k] - ca + 540.f, 360.f) - 180.f) * rr * rad;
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
        if (x0 > cur) { memcpy(q + cur, s + cur, (size_t)(x0 - cur) * 2); cur = x0; }
        cur = x1;
        if (cur >= b) return;
    }
    if (cur < b) memcpy(q + cur, s + cur, (size_t)(b - cur) * 2);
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
                memcpy(fb + (size_t)(oy + y0) * stride + ox + a, src + (size_t)y0 * cw + a,
                       (size_t)(y1 - y0) * (size_t)(b - a) * 2);
            else
                for (int y = y0; y < y1; y++)
                    present_row(src, fb, stride, ox, oy, cw, y, a, b);
        }
    }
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
} lane_t;

static lane_t lanes[2];
static volatile int sc_stop;

#ifdef _WIN32
static SRWLOCK sc_lock = SRWLOCK_INIT;
#define LOCK() AcquireSRWLockExclusive(&sc_lock)
#define UNLOCK() ReleaseSRWLockExclusive(&sc_lock)
static double sc_now(void) { return GetTickCount64() * 0.001; }
#else
static pthread_mutex_t sc_lock = PTHREAD_MUTEX_INITIALIZER;
#define LOCK() pthread_mutex_lock(&sc_lock)
#define UNLOCK() pthread_mutex_unlock(&sc_lock)
static double sc_now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }
#endif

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
            if (off != t->drawn) {
                int a = t->len - (int)off < t->w ? t->len - (int)off : t->w;
                for (int Y = 0; Y < t->h; Y++) {
                    uint16_t *q = fb + (size_t)(oy + t->y + Y) * stride + ox + t->x;
                    const uint16_t *p = t->src + (size_t)Y * t->len;
                    memcpy(q, p + off, (size_t)a * 2);
                    if (a < t->w) memcpy(q + a, p, (size_t)(t->w - a) * 2);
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
    if (k < 0 || k > 1) return;
    LOCK();
    lane_t *l = &lanes[k];
    if (!v || s < 1 || v[1] <= v[0] || (v[1] - v[0]) * s > SC_W || v[4] < 8 || v[4] * s > SC_H) {
        l->on = 0;
        own[k][0] = own[k][1] = own[k][2] = own[k][3] = 0;
    } else {
        if (!l->on || l->arr != arr || l->pps != v[7]) l->snap = 1;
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
    if (k < 0 || k > 1) return;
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
            memcpy(dst + (size_t)(r * s + ty) * stride + X, t + (size_t)ty * TW, (size_t)w * 2);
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
    if (now - c->clk.t0 > 0.25) c->clk.snap = 1;   /* a stalled UI: stand still, do not creep and snap back */
    double p = sc_pos(&c->clk, now);
    if (p < 0) p = 0;
    if (p > c->dur) p = c->dur;
    double left = c->dur - p;
    long long ef = (long long)(p * 75.0), lf = (long long)((left > 0 ? left : 0) * 75.0);
    long long tq = clock_centi(c->tempo), bq = clock_centi(c->bpm);
    long long key[5] = {ef, lf, left < 30.0, tq, bq};
    if (!c->force && !memcmp(key, c->key, sizeof key)) return 0;
    char pt[24], rt[24], bpm[24], el[24];
    clock_fmt(ef, lf, tq, bq, c->tempo, pt, rt, bpm, el);
    int Lp = (int)strlen(pt), Lr = (int)strlen(rt), Lb = (int)strlen(bpm), Le = (int)strlen(el);
    const char *dot = strchr(pt, '.'), *bdt = strchr(bpm, '.');
    int px = dot && bdt ? 6 + ((int)(bdt - bpm) - (int)(dot - pt)) * 6 : 6;
    int rx = 99 - Lr * 6, ex = 99 - Le * 6;
    if (px < 0 || px + Lp * 6 > CLK_W || rx < 0 || ex < 0 || Lb > 16) return 0;
    uint16_t *dst = fb + (size_t)(oy + c->y0 * s) * stride + ox + c->x0 * s;
    if (!c->force && key[0] / 75 == c->key[0] / 75 && key[1] / 75 == c->key[1] / 75 &&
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
            memcpy(fb + (size_t)(oy + c->y0 * s + Y) * stride + ox + c->x0 * s, buf + (size_t)Y * W,
                   (size_t)W * 2);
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

EXPORT void hd_loop_col(int r, int g, int b) { loop_col[0] = (uint8_t)r; loop_col[1] = (uint8_t)g; loop_col[2] = (uint8_t)b; }

static inline uint16_t sc_blend(uint16_t v, int r, int g, int b, double k)
{
    int vr = (v >> 11) << 3, vg = ((v >> 5) & 63) << 2, vb = (v & 31) << 3;
    return pk((int)(vr + (r - vr) * k), (int)(vg + (g - vg) * k), (int)(vb + (b - vb) * k));
}

/* one lane at position p into out: (xb - xa) * s pixels per row, h * s rows */
static void sc_draw(const lane_t *l, int s, double p, uint16_t *out)
{
    int w = (l->xb - l->xa) * s, h = l->h, H = h * s;
    int X0 = l->xa * s, CX = l->cx * s;
    long long P = llround(p * l->pps * s);
    static float tl[SC_W], tm[SC_W], th[SC_W];
    static uint8_t lp[SC_W], sc_mode[SC_W];
    double half = (h - 2) / 2.0, mid = (h - 1) / 2.0;
    float kl = (float)(half / 255), km = kl * 0.8f, kh = kl * 0.55f;
    double xa = l->la * l->pps * s - P + CX, xb = l->lb * l->pps * s - P + CX;
    for (int x = 0; x < w; x++) {                 /* heights, in between the data columns */
        double u = (double)(P + X0 + x - CX) / s + 0.5 / s - 0.5;
        long long i = (long long)floor(u);
        float f = (float)(u - i), v[3] = {0, 0, 0};
        for (int e = 0; e < 2; e++) {
            long long j = i + e;
            float q = e ? f : 1.0f - f;
            if (j >= 0 && j < l->n)
                for (int c = 0; c < 3; c++) v[c] += l->arr[j * 4 + 1 + c] * q;
        }
        tl[x] = v[0] * kl + 0.4f; tm[x] = v[1] * km; th[x] = v[2] * kh;
        lp[x] = l->lb > l->la && X0 + x >= xa && X0 + x < xb;
    }
    int cut = CX - X0;                            /* the heard part, left of the playhead, is dimmed */
    int dim_to = cut < 0 ? 0 : cut > w ? w : cut;
    for (int x = 0; x < w; x++)                   /* dim / in the loop never changes within a draw */
        sc_mode[x] = (uint8_t)((x < dim_to) | (lp[x] << 1));
    for (int Y = 0; Y < H; Y++) {
        int ly = Y / s;
        float yy = (float)fabs((Y + 0.5) / s - 0.5 - mid);
        uint16_t pal[4][4];                       /* [background, low, mid, high][dim | loop << 1] */
        for (int c = 0; c < 4; c++) {
            const uint8_t *src = c ? l->cols + ((size_t)(c - 1) * h + ly) * 3 : l->bg + ((size_t)ly * l->bw + l->xa) * 3;
            for (int m = 0; m < 4; m++) {
                int rgb[3];
                for (int j = 0; j < 3; j++) {
                    int q = src[j];
                    if (m & 1) { q -= q >> 2; q -= q >> 3; }
                    if (m & 2) q = (int)(q * 0.5 + loop_col[j] * 0.45);
                    rgb[j] = q;
                }
                pal[c][m] = pk(rgb[0], rgb[1], rgb[2]);
            }
        }
        uint16_t *q = out + (size_t)Y * w;
        for (int x = 0; x < w; x++) {
            int c = yy <= th[x] ? 3 : yy <= tm[x] ? 2 : yy <= tl[x] ? 1 : 0;
            q[x] = pal[c][sc_mode[x]];
        }
    }
    int lw = s > 1 ? s / 2 : 1;                   /* beat grid and cue lines */
    double spb = l->spb > 0.05 ? l->spb : 0.05;
    long long k0 = (long long)ceil((((double)(P + X0 - CX) / s - 1) / l->pps - l->grid0) / spb);
    long long k1 = (long long)floor((((double)(P + X0 - CX + w) / s + 1) / l->pps - l->grid0) / spb);
    for (long long kk = k0; kk <= k1 && kk - k0 < 200; kk++) {
        int x = (int)(llround((l->grid0 + kk * spb) * l->pps * s) - P + CX - X0) + (s - lw) / 2;
        int bar = (kk % 4) == 0, ln = (bar ? 5 : 3) * s;
        for (int i = x < 0 ? 0 : x; i < x + lw && i < w; i++)
            for (int Y = 0; Y < H; Y++) {
                uint16_t *q = out + (size_t)Y * w + i;
                if (Y < ln || Y >= H - ln)
                    *q = bar ? pk(255, 60, 60) : pk(210, 210, 220);
                else if (bar)
                    *q = sc_blend(*q, 120, 120, 120, 0.5);
            }
    }
    for (int i = 0; i < w; i++)                   /* the loop's solid edges */
        if (lp[i] && (X0 + i < xa + 2 * s || X0 + i >= xb - 2 * s))
            for (int Y = 0; Y < H; Y++) out[(size_t)Y * w + i] = pk(loop_col[0], loop_col[1], loop_col[2]);
    {
        int x = (int)(llround(l->cue * l->pps * s) - P + CX - X0);
        const uint8_t *c = l->cue_col;
        for (int Y = 0; Y < H; Y++) {
            int a = x + (s - lw) / 2, b = a + lw;
            if (Y < 4 * s) { a = x - 2 * s; b = x + 3 * s; }
            for (int i = a < 0 ? 0 : a; i < b && i < w; i++) out[(size_t)Y * w + i] = pk(c[0], c[1], c[2]);
        }
    }
    double beat = (p - l->grid0) / spb, r = 1 - (beat - floor(beat));
    double glow = 0.22 + (l->speed != 0 ? 0.5 * r * r * r : 0.0);
    static const double wt[8] = {0.35, 0.7, 1.0, 1.0, 1.0, 1.0, 0.7, 0.35};
    double kglow[64];                             /* s <= 8 on the device; wider s uses the old path */
    if (s <= 8)
        for (int j = -4 * s; j < 4 * s; j++) kglow[j + 4 * s] = glow * wt[(j + 4 * s) / s];
    for (int Y = 0; Y < H; Y++) {                 /* the playhead: glow, line, triangles top and bottom */
        uint16_t *q = out + (size_t)Y * w;
        int e = Y < H - 1 - Y ? Y : H - 1 - Y;    /* rows from the nearer edge */
        for (int i = cut - 4 * s; i < cut + 4 * s; i++) {
            if (i < 0 || i >= w) continue;
            int off = i - cut;
            int hw = 4 * s - (s > 1 ? e / 2 : e);   /* half width of the triangle at this row */
            if ((off >= -s && off < s) || (e < 2 * s && off >= -hw && off < hw))
                q[i] = 0xFFFF;
            else
                q[i] = sc_blend(q[i], 255, 255, 255, s <= 8 ? kglow[off + 4 * s] : glow * wt[(off + 4 * s) / s]);
        }
    }
}

/* draw the active lanes into fb (the frame's top-left at ox, oy; clipped to cw x chh). Returns how many. */
EXPORT int hd_scroll_draw(double now, int s, uint16_t *fb, int stride, int ox, int oy, int cw, int chh)
{
    static uint16_t buf[SC_W * SC_H];
    int done = 0;
    for (int k = 0; k < 2; k++) {
        LOCK();
        lane_t *l = &lanes[k];
        if (l->on && l->xb * s <= cw && (l->y0 + l->h) * s <= chh) {
            double p = sc_pos(l, now);
            int w = (l->xb - l->xa) * s;
            sc_draw(l, s, p, buf);
            for (int Y = 0; Y < l->h * s; Y++)
                memcpy(fb + (size_t)(oy + l->y0 * s + Y) * stride + ox + l->xa * s, buf + (size_t)Y * w, (size_t)w * 2);
            done++;
        }
        UNLOCK();
    }
    return done;
}

/* 0.3.106: the same lanes, at the same clock position, also into the built-in panel (s = 1). The panel framebuffer
   is low-res, so no scaling; it gets its own buffer because the high-res one is 36 times wider. */
EXPORT int hd_scroll_draw2(double now, int s, uint16_t *fb, int stride, int ox, int oy, int cw, int chh,
                           uint16_t *pfb, int pstride, int pw, int ph)
{
    static uint16_t buf[SC_W * SC_H], pbuf[SC_W * SC_H];
    int done = 0;
    for (int k = 0; k < 2; k++) {
        LOCK();
        lane_t *l = &lanes[k];
        if (l->on) {
            double p = sc_pos(l, now);
            int drew = 0;
            if (l->xb * s <= cw && (l->y0 + l->h) * s <= chh) {
                int w = (l->xb - l->xa) * s;
                sc_draw(l, s, p, buf);
                for (int Y = 0; Y < l->h * s; Y++)
                    memcpy(fb + (size_t)(oy + l->y0 * s + Y) * stride + ox + l->xa * s, buf + (size_t)Y * w,
                           (size_t)w * 2);
                drew = 1;
            }
            if (pfb && l->xb <= pw && l->y0 + l->h <= ph) {
                int w = l->xb - l->xa;
                sc_draw(l, 1, p, pbuf);
                for (int Y = 0; Y < l->h; Y++)
                    memcpy(pfb + (size_t)(l->y0 + Y) * pstride + l->xa, pbuf + (size_t)Y * w, (size_t)w * 2);
                drew = 1;
            }
            done += drew;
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
        int n = hd_scroll_draw(t, s, fb, stride, ox, oy, cw, chh);
        n += tx_draw(t, fb, stride, ox, oy, cw, chh);
        n += hd_clock_draw(t, s, fb, stride, ox, oy, cw, chh);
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
        int sync = n && fd >= 0 && wait > 0.006;  /* sleep to just short of the slot, then wait for the sync */
        if (sync) wait -= 0.005;
        struct timespec ts = {0, (long)(wait * 1e9)};
        nanosleep(&ts, NULL);
        if (sync) {
            double t0 = sc_now();
            int err = ioctl(fd, 0x40044620 /* FBIO_WAITFORVSYNC */, &zero);
            double v = sc_now();
            if (!err && v - t0 > 0.0002)
                due = v;                          /* a real sync: lock to it */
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
        int n = hd_scroll_draw2(t, s, fb, stride, ox, oy, cw, chh, pfb, pstride, pw, ph);
        n += tx_draw(t, fb, stride, ox, oy, cw, chh);
        n += hd_clock_draw(t, s, fb, stride, ox, oy, cw, chh);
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
        int sync = n && fd >= 0 && wait > 0.006;
        if (sync) wait -= 0.005;
        struct timespec ts = {0, (long)(wait * 1e9)};
        nanosleep(&ts, NULL);
        if (sync) {
            double t0 = sc_now();
            int err = ioctl(fd, 0x40044620 /* FBIO_WAITFORVSYNC */, &zero);
            double v = sc_now();
            if (!err && v - t0 > 0.0002)
                due = v;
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
} jog_t;

static jog_t jogs[2];
static volatile int jog_stop;

#ifdef _WIN32
static SRWLOCK jog_lock[2] = {SRWLOCK_INIT, SRWLOCK_INIT};
#define JLOCK(k) AcquireSRWLockExclusive(&jog_lock[k])
#define JUNLOCK(k) ReleaseSRWLockExclusive(&jog_lock[k])
#else
static pthread_mutex_t jog_lock[2] = {PTHREAD_MUTEX_INITIALIZER, PTHREAD_MUTEX_INITIALIZER};
#define JLOCK(k) pthread_mutex_lock(&jog_lock[k])
#define JUNLOCK(k) pthread_mutex_unlock(&jog_lock[k])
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

static void jog_ring(uint16_t *out, uint8_t *b, int ng, const int32_t *gi, const uint8_t *ga,
                     const uint8_t *garc, const float *lv, const uint8_t *col)
{
    int k = 0;
    while (k < ng) {
        int s = garc[k];
        uint64_t arcs = 0;
        if (k + 8 <= ng) memcpy(&arcs, garc + k, 8);
        if (k + 8 > ng || gi[k + 7] - gi[k] != 7 || arcs != 0x0101010101010101ull * (uint64_t)s) {
            float a = ga[k] * (1.f / 255.f) * lv[s];
            if (a > 1.f) a = 1.f;
            if (a > 0.f) blend565(out, b, (size_t)gi[k], col + s * 3, a);
            k++;
            continue;
        }
        uint8_t *p = b + (size_t)gi[k] * 3;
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
        memcpy(out + gi[k], &px, 16);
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

/* v: x, y, n, nb, ng, hw, ho, loaded, playing; d: pos, speed, t0, loop a, loop b, grid0, beats/s, cue, spin angle,
   spin speed, spin time, s; p: 9 pre565, 9 pre8, bi, brr, bth, gi, ga, garc, hub; v == NULL: off.
   The old pointers are not used after this returns. */
EXPORT void hd_jog_set(int k, const int32_t *v, const double *d, const uint64_t *p, const uint8_t *cols)
{
    if (k < 0 || k > 1) return;
    JLOCK(k);
    jog_t *j = &jogs[k];
    int *o = (int *)own[6 + k];
    if (!v || v[2] < 8 || v[2] > JOG_MAX || v[5] < 0 || v[5] > JOG_MAX || v[0] < 0 || v[1] < 0) {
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
static int jog_one(jog_t *j, double now, uint16_t *fb, int stride, int ox, int oy, int cw, int chh)
{
    static uint16_t out[JOG_MAX * JOG_MAX];
    static uint8_t scratch[JOG_MAX * JOG_MAX * 3];
    int n = j->n;
    if (!j->on || j->x + n > cw || j->y + n > chh) return 0;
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
    if (!j->force && !memcmp(key, j->key, sizeof key)) return 0;
    const uint8_t *col = j->cols + (cur == 0 ? 12 : 0), *cuec = j->cols + 24;
    int run[3][2], c;
    memcpy(out, j->pre565[plat], (size_t)n * n * 2);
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
    jog_hub565((int)(j - jogs), out, scratch, n, j->hub, j->hw, j->ho);
    for (int Y = 0; Y < n; Y++)
        memcpy(fb + (size_t)(oy + j->y + Y) * stride + ox + j->x, out + (size_t)Y * n, (size_t)n * 2);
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
        done += jog_one(&jogs[k], now, fb, stride, ox, oy, cw, chh);
        JUNLOCK(k);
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
        int n = hd_jog_draw(t, fb, stride, ox, oy, cw, chh);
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
        int sync = !idle && fd >= 0 && wait > 0.006;
        if (sync) wait -= 0.005;
        struct timespec ts = {0, (long)(wait * 1e9)};
        nanosleep(&ts, NULL);
        if (sync) {
            double t0 = sc_now();
            int err = ioctl(fd, 0x40044620 /* FBIO_WAITFORVSYNC */, &zero);
            double v = sc_now();
            if (!err && v - t0 > 0.0002)
                due = v;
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
    if (k < 0 || k > 1) return;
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
    if (now - j->clk.t0 > 0.25) j->clk.snap = 1;
    double p = j->loaded ? sc_pos(&j->clk, now) : 0.0;
    double age = now - j->ta;
    age = age < 0 ? 0 : age > 0.25 ? 0.25 : age;
    double spin = j->a + j->av * age;
    double pa = jog_mod(p * 200.0 + spin), ca = j->loaded ? jog_mod(j->cue * 200.0 + spin) : 0.0;
    int st = (int)(pa / (360.0 / PJ_STEPS)) % PJ_STEPS;
    float lv[4], base = j->loaded ? 0.42f : 0.12f;
    lv[0] = lv[1] = lv[2] = lv[3] = base;
    int cur = -1;
    if (j->loaded) {
        double beat = (p - j->grid0) * j->bps, top = 1.0, whole = floor(beat);
        cur = (int)(((long long)whole % 4 + 4) % 4);
        if (j->playing) {
            double r = 1 - (beat - whole);
            top = 0.45 + 0.55 * r * r;
        }
        lv[cur] = (float)(top > 0.42 + 0.2 ? top : 0.42 + 0.2);
    }
    int key[6] = {st, (int)(ca * 8.0), (int)(lv[0] * 255) | (int)(lv[1] * 255) << 16,
                  (int)(lv[2] * 255) | (int)(lv[3] * 255) << 16, cur, j->loaded};
    if (!j->force && !memcmp(key, j->key, sizeof key)) return 0;
    j->fn(rgb, j->bg, n, n, 0, 0, n, j->loaded ? j->lit[st] : NULL, j->loaded ? NULL : j->idle[st],
          j->ng, j->gi, j->ga, j->arc, j->col[cur == 0], lv, j->nc, j->ci, j->cr, j->cth, (float)ca, j->loaded,
          j->nh, j->hi, j->hv);
    for (int Y = 0; Y < n; Y++) {
        uint16_t row[PJ_MAX];
        const uint8_t *q = rgb + (size_t)Y * n * 3;
        for (int X = 0; X < n; X++, q += 3) row[X] = pk(q[0], q[1], q[2]);
        memcpy(fb + (size_t)(j->y + Y) * stride + j->x, row, (size_t)n * 2);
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

/* the panel jogs and lines whose picture changed, at time now. Returns how many. One caller at a time. */
EXPORT int hd_panel_draw(double now, uint16_t *fb, int stride, int w, int h)
{
    int done = 0;
    if (!fb) return 0;
    for (int k = 0; k < 2; k++) {
        JLOCK(k);
        done += pj_one(&pjogs[k], now, fb, stride, w, h);
        done += ptx_one(&ptexts[k * 2], now, fb, stride, w, h);
        done += ptx_one(&ptexts[k * 2 + 1], now, fb, stride, w, h);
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
        int n = fb ? hd_jog_draw(t, fb, stride, ox, oy, cw, chh) : 0;
        double t1 = sc_now();
        if (n) { stats[0]++; stats[1] += (uint32_t)((t1 - t) * 1e6); }
        int m = hd_panel_draw(t, pfb, pstride, pw, ph);
        if (m) { stats[2]++; stats[3] += (uint32_t)((sc_now() - t1) * 1e6); }
        due += period;
        double now = sc_now(), wait = due - now;
        if (wait < 0.002) { wait = 0.002; due = now + wait; }
        int idle = !jogs[0].on && !jogs[1].on && !pjogs[0].on && !pjogs[1].on && !ptexts[0].on &&
                   !ptexts[1].on && !ptexts[2].on && !ptexts[3].on;
        if (idle) wait = 0.02;
#ifdef _WIN32
        (void)fd;
        Sleep((DWORD)(wait * 1000));
#else
        uint32_t zero = 0;
        int sync = !idle && fd >= 0 && wait > 0.006;
        if (sync) wait -= 0.005;
        struct timespec ts = {0, (long)(wait * 1e9)};
        nanosleep(&ts, NULL);
        if (sync) {
            double t0 = sc_now();
            int err = ioctl(fd, 0x40044620 /* FBIO_WAITFORVSYNC */, &zero);
            double v = sc_now();
            if (!err && v - t0 > 0.0002)
                due = v;
            else if (due > v) {
                struct timespec r = {0, (long)((due - v) * 1e9)};
                nanosleep(&r, NULL);
            }
        }
#endif
    }
}
