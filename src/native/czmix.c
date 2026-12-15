/* czmix.c - C pixel renderer for ZeroJ draw_mix hot paths.
 * Plain C99, no deps. Draws into numpy RGB uint8 buffer (H*W*3) in place.
 * 0.3.70: constants and formulas match the current Python draw_mix exactly
 * (LOOP_COL 255,180,0; CUE_LIGHT 30,125,255; float glow colours).
 * Built as bin/czmix.dll (Windows) or bin/libczmix.so (Linux/aarch64). */
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <math.h>

#ifdef _WIN32
#define EXPORT __declspec(dllexport)
#else
#define EXPORT __attribute__((visibility("default")))
#endif

EXPORT int cmix_version(void) { return 9; }   /* 9: cmix_rtg_xcpu_install (0.8.89 store); 8: cmix_rtg_alive (0.8.89 store); 7: cmix_rtg_* real-time guard for the UI thread (0.8.88); 6: cmix_wave_x2 playhead column (0.8.84); 5: cmix_bake_sel (w73c); 4: cmix_rgba / cmix_mask, the panel's numpy canvas (0.7.8) */

static inline int iclamp(int v, int lo, int hi) { return v < lo ? lo : (v > hi ? hi : v); }

/* PIL's paste blend: (m * c + (255 - m) * d) / 255, rounded (the same as (x + 127) / 255). */
static inline uint8_t mix255(int d, int c, int a) {
    int t = d * (255 - a) + c * a + 128;
    return (uint8_t)((t + (t >> 8)) >> 8);
}

static uint8_t loop_col[3] = {255, 190, 0};
EXPORT void cmix_loop_col(int r, int g, int b) { loop_col[0] = (uint8_t)r; loop_col[1] = (uint8_t)g; loop_col[2] = (uint8_t)b; }

EXPORT void cmix_copy(uint8_t *dst, const uint8_t *src, int n) {
    memcpy(dst, src, (size_t)n);
}

/* Fill a h*w*3 RGB region with a solid color. */
EXPORT void cmix_fill(uint8_t *dst, int W, int x0, int y0, int rw, int rh, uint8_t r, uint8_t g, uint8_t b) {
    for (int y = y0; y < y0 + rh; y++) {
        uint8_t *p = dst + ((size_t)y * W + x0) * 3;
        for (int x = 0; x < rw; x++, p += 3) { p[0] = r; p[1] = g; p[2] = b; }
    }
}

/* Copy a full-width h-row RGB background into frame at y0. bg is h*W*3. */
EXPORT void cmix_copy_rows(uint8_t *dst, const uint8_t *bg, int W, int y0, int h) {
    memcpy(dst + (size_t)y0 * W * 3, bg, (size_t)h * W * 3);
}

/* Overview: 8px high, full width. img/dim are h*W*3 RGB. */
EXPORT void cmix_overview(uint8_t *fr, int W, int H, int y0, int oh,
                          const uint8_t *img, const uint8_t *dim,
                          int pos_x, int loop_a, int loop_b, int cue_x,
                          int flash) {
    static const uint8_t cue_col[3] = {30, 125, 255};
    if (y0 < 0 || y0 + oh > H) return;
    for (int y = 0; y < oh; y++) {
        uint8_t *d = fr + ((size_t)(y0 + y) * W) * 3;
        const uint8_t *di = dim + (size_t)y * W * 3;
        const uint8_t *im = img + (size_t)y * W * 3;
        int cut = iclamp(pos_x, 0, W);
        if (cut > 0) memcpy(d, di, (size_t)cut * 3);
        if (cut < W) memcpy(d + cut * 3, im + cut * 3, (size_t)(W - cut) * 3);
        /* reg[:,a:b] * 0.5 + LOOP_COL * 0.5, truncated by numpy's astype */
        int la = iclamp(loop_a, 0, W), lb = iclamp(loop_b, 0, W);
        if (lb > la) {
            uint8_t *p = d + la * 3;
            for (int x = la; x < lb; x++, p += 3)
                for (int k = 0; k < 3; k++) p[k] = (uint8_t)((p[k] + loop_col[k] * 3) / 4);
        }
        if (cue_x >= 0 && cue_x < W && y < 3) {
            uint8_t *p = d + cue_x * 3;
            p[0] = cue_col[0]; p[1] = cue_col[1]; p[2] = cue_col[2];
        }
        int px = iclamp(pos_x, 0, W - 1);
        uint8_t *pp = d + px * 3;
        pp[0] = 255; pp[1] = 255; pp[2] = 255;
        if (flash && (y == 0 || y == oh - 1)) {
            uint8_t *p = d;
            for (int x = 0; x < W; x++, p += 3) { p[0] = 255; p[1] = 40; p[2] = 40; }
        }
    }
}

/* Waveform: draws into fr at y0, height wh. seg is W*4 uint8 (low,hl,hm,hh).
 * wcol_l/m/h are wh*3 RGB (shaded by y). */
EXPORT void cmix_wave(uint8_t *fr, int W, int H, int y0, int wh,
                      const uint8_t *bg, /* wh*W*3 */
                      const uint8_t *seg, /* W*4 */
                      const uint8_t *wcol_l, const uint8_t *wcol_m, const uint8_t *wcol_h, /* wh*3 */
                      int loop_a, int loop_b,
                      int beat_k0, int beat_k1, double beat_spb, double beat_grid0, int beat_c0, int beat_pps,
                      int cue_x, int play_cx,
                      double beat_phase, int playing) {
    static const uint8_t cue_col[3] = {30, 125, 255};
    if (y0 < 0 || y0 + wh > H) return;
    memcpy(fr + (size_t)y0 * W * 3, bg, (size_t)wh * W * 3);
    double half = (wh - 2) / 2.0;
    double h2 = (wh - 1) / 2.0;   /* Python uses (h-1)/2, not integer division */
    for (int x = 0; x < W; x++) {
        const uint8_t *s = seg + x * 4;
        double hl = s[1] * (half / 255.0);
        double hm = s[2] * (half / 255.0 * 0.8);
        double hh = s[3] * (half / 255.0 * 0.55);
        for (int y = 0; y < wh; y++) {
            double yy = fabs((double)y - h2);
            const uint8_t *col = NULL;
            if (yy <= hl + 0.4) col = wcol_l + y * 3;
            if (yy <= hm) col = wcol_m + y * 3;
            if (yy <= hh) col = wcol_h + y * 3;
            if (col) {
                uint8_t *d = fr + ((size_t)(y0 + y) * W + x) * 3;
                d[0] = col[0]; d[1] = col[1]; d[2] = col[2];
            }
        }
    }
    /* the heard part is dimmed */
    int cx = iclamp(play_cx, 0, W);
    for (int y = 0; y < wh; y++) {
        uint8_t *row = fr + ((size_t)(y0 + y) * W) * 3;
        for (int x = 0; x < cx; x++, row += 3) {
            for (int k = 0; k < 3; k++) row[k] -= row[k] >> 2;   /* numpy does these in place, one pass each */
            for (int k = 0; k < 3; k++) row[k] -= row[k] >> 3;
        }
    }
    int la = iclamp(loop_a, 0, W), lb = iclamp(loop_b, 0, W);
    if (lb > la) {
        for (int y = 0; y < wh; y++) {
            uint8_t *p = fr + ((size_t)(y0 + y) * W + la) * 3;
            for (int x = la; x < lb; x++, p += 3)
                for (int k = 0; k < 3; k++) p[k] = (uint8_t)(p[k] * 0.5f + loop_col[k] * 0.45f);
        }
    }
    if (beat_k1 - beat_k0 < 200) {
        for (int kk = beat_k0; kk <= beat_k1; kk++) {
            int x = (int)floor((beat_grid0 + kk * beat_spb) * beat_pps + 0.5) - beat_c0;
            if (x < 0 || x >= W) continue;
            int bar = (kk % 4 == 0);
            uint8_t cr = bar ? 255 : 210, cg = bar ? 60 : 210, cb = bar ? 60 : 220;
            int ln = bar ? 5 : 3;
            for (int xx = x; xx < (bar ? x + 2 : x + 1) && xx < W; xx++) {   /* 0.8.74: bar lines 2 px */
            if (bar)
                for (int y = 0; y < wh; y++) {
                    uint8_t *p = fr + ((size_t)(y0 + y) * W + xx) * 3;
                    p[0] = (uint8_t)(p[0] * 0.5f + 60); p[1] = (uint8_t)(p[1] * 0.5f + 60); p[2] = (uint8_t)(p[2] * 0.5f + 60);
                }
            for (int y = 0; y < ln && y < wh; y++) { uint8_t *p = fr + ((size_t)(y0+y)*W+xx)*3; p[0]=cr;p[1]=cg;p[2]=cb; }
            for (int y = wh-ln; y < wh; y++) { uint8_t *p = fr + ((size_t)(y0+y)*W+xx)*3; p[0]=cr;p[1]=cg;p[2]=cb; }
            }
        }
    }
    if (lb > la)                                  /* the loop's solid edges */
        for (int x = la; x < lb; x++)
            if ((x < la + 2 && la > 0) || (x >= lb - 2 && lb < W))
                for (int y = 0; y < wh; y++) memcpy(fr + ((size_t)(y0 + y) * W + x) * 3, loop_col, 3);
    if (cue_x >= 0 && cue_x < W) {
        for (int y = 0; y < wh; y++) {
            uint8_t *p = fr + ((size_t)(y0+y)*W+cue_x)*3;
            p[0]=cue_col[0]; p[1]=cue_col[1]; p[2]=cue_col[2];
        }
        for (int y = 0; y < 4 && y < wh; y++)
            for (int dx = -2; dx <= 2; dx++) {
                int xx = cue_x+dx; if (xx<0 || xx>=W) continue;
                uint8_t *p = fr+((size_t)(y0+y)*W+xx)*3;
                p[0]=cue_col[0]; p[1]=cue_col[1]; p[2]=cue_col[2];
            }
    }
    double bph = beat_phase - floor(beat_phase);
    double kglow = 0.22 + (playing ? 0.5 * pow(1.0 - bph, 3.0) : 0.0);
    double wts[8] = {0.35, 0.7, 1.0, 1.0, 1.0, 1.0, 0.7, 0.35};
    for (int i = 0; i < 8; i++) {
        int x = cx - 4 + i;
        if (x < 0 || x >= W) continue;
        double a = kglow * wts[i];
        for (int y = 0; y < wh; y++) {
            uint8_t *p = fr + ((size_t)(y0+y)*W+x)*3;
            for (int k = 0; k < 3; k++) p[k] = (uint8_t)iclamp((int)(p[k] + (255-p[k])*a), 0, 255);
        }
    }
    for (int dx = -1; dx <= 0; dx++) {
        int x=cx+dx; if(x<0||x>=W) continue;
        for(int y=0;y<wh;y++){ uint8_t *p=fr+((size_t)(y0+y)*W+x)*3; p[0]=p[1]=p[2]=255; }
    }
    for (int dx=-4;dx<=3;dx++) {
        int x=cx+dx; if(x<0||x>=W) continue;
        uint8_t *p=fr+((size_t)y0*W+x)*3; p[0]=p[1]=p[2]=255;
        p=fr+((size_t)(y0+wh-1)*W+x)*3; p[0]=p[1]=p[2]=255;
    }
    for (int dx=-3;dx<=2;dx++) {
        int x=cx+dx; if(x<0||x>=W) continue;
        uint8_t *p=fr+((size_t)(y0+1)*W+x)*3; p[0]=p[1]=p[2]=255;
        p=fr+((size_t)(y0+wh-2)*W+x)*3; p[0]=p[1]=p[2]=255;
    }
}

/* Blit RGB patch into frame at (x0,y0). */
EXPORT void cmix_blit_rgb(uint8_t *fr, int W, int H, int x0, int y0,
                          const uint8_t *src, int sw, int sh) {
    for (int y = 0; y < sh; y++) {
        int dy = y0 + y;
        if (dy < 0 || dy >= H) continue;
        int sx0 = 0, dx0 = x0, cw = sw;
        if (dx0 < 0) { sx0 -= dx0; cw += dx0; dx0 = 0; }
        if (dx0 + cw > W) cw = W - dx0;
        if (cw <= 0) continue;
        memcpy(fr + ((size_t)dy * W + dx0) * 3, src + ((size_t)y * sw + sx0) * 3, (size_t)cw * 3);
    }
}

/* Blend RGBA patch over bg into frame at (x0,y0). Like App.put. */
EXPORT void cmix_put_rgba(uint8_t *fr, const uint8_t *bg, int W, int H, int x0, int y0,
                          const uint8_t *src, int sw, int sh) {
    for (int y = 0; y < sh; y++) {
        int dy = y0 + y;
        if (dy < 0 || dy >= H) continue;
        for (int x = 0; x < sw; x++) {
            int dx = x0 + x;
            if (dx < 0 || dx >= W) continue;
            const uint8_t *s = src + ((size_t)y * sw + x) * 4;
            int a = s[3];
            uint8_t *d = fr + ((size_t)dy * W + dx) * 3;
            const uint8_t *b = bg + ((size_t)dy * W + dx) * 3;
            if (a == 255) { d[0]=s[0]; d[1]=s[1]; d[2]=s[2]; }
            else if (a > 0) {
                double al = a / 255.0;
                for (int k = 0; k < 3; k++) d[k] = (uint8_t)(b[k]*(1.0-al) + s[k]*al + 0.5);
            } else
                for (int k = 0; k < 3; k++) d[k] = b[k];
        }
    }
}

/* The low-res jog wheel: platter (or RGBA over bg), glow, cue band and hub.
 * Called with the same cached sparse arrays and colours App.jog uses; the full-res
 * JogHi overlay is still appended by Python. */
EXPORT void cmix_jog(uint8_t *fr, const uint8_t *bg, int W, int H, int jx, int jy, int n,
                     const uint8_t *lit_rgb, /* n*n*3 or NULL */
                     const uint8_t *jog_rgba, /* n*n*4, when lit_rgb NULL */
                     int ng, const int32_t *gi, const float *ga, const int32_t *arc,
                     const float *glow_col, /* 4*3 */
                     const float *glow_lv, /* 4 */
                     int nc, const int32_t *ci, const float *cr_arr, const float *cth,
                     float cue_angle, int has_cue,
                     int nh, const int32_t *hub_i, const uint8_t *hub_v /* nh*3 */) {
    static const float cue_col[3] = {30.f, 125.f, 255.f};
    for (int y = 0; y < n; y++) {
        int dy = jy + y; if (dy < 0 || dy >= H) continue;
        for (int x = 0; x < n; x++) {
            int dx = jx + x; if (dx < 0 || dx >= W) continue;
            uint8_t *d = fr + ((size_t)dy * W + dx) * 3;
            if (lit_rgb) {
                const uint8_t *s = lit_rgb + ((size_t)y*n+x)*3;
                d[0]=s[0]; d[1]=s[1]; d[2]=s[2];
            } else if (jog_rgba) {
                const uint8_t *s = jog_rgba + ((size_t)y*n+x)*4;
                const uint8_t *b = bg + ((size_t)dy * W + dx) * 3;
                int a = s[3];
                if (a == 255) { d[0]=s[0]; d[1]=s[1]; d[2]=s[2]; }
                else if (a > 0) {
                    double al = a / 255.0;
                    for (int k = 0; k < 3; k++) d[k] = (uint8_t)(b[k]*(1.0-al) + s[k]*al + 0.5);
                } else
                    for (int k = 0; k < 3; k++) d[k] = b[k];
            }
        }
    }
    for (int i = 0; i < ng; i++) {
        int idx = gi[i]; int ay = idx / n, ax = idx % n;
        int dy = jy+ay, dx = jx+ax; if (dy<0||dy>=H||dx<0||dx>=W) continue;
        int ai = arc[i]; if (ai < 0 || ai > 3) continue;
        float a = ga[i] * glow_lv[ai];
        if (a <= 0.f) continue;
        if (a > 1.f) a = 1.f;
        uint8_t *d = fr + ((size_t)dy*W+dx)*3;
        const float *gc = glow_col + ai*3;
        for (int k = 0; k < 3; k++) d[k] = (uint8_t)(d[k]*(1-a) + gc[k]*a + 0.5f);
    }
    if (has_cue)
        for (int i = 0; i < nc; i++) {
            float dd = fmodf(cth[i] - cue_angle + 540.f, 360.f) - 180.f; if (dd < 0.f) dd = -dd;
            dd = dd * cr_arr[i] * (float)(3.141592653589793 / 180.0);
            float ac = 1.6f - sqrtf(dd*dd + (cr_arr[i]-13.7f)*(cr_arr[i]-13.7f));
            if (ac <= 0.f) continue;
            if (ac > 1.f) ac = 1.f;
            int idx = ci[i]; int ay=idx/n, ax=idx%n;
            int dy=jy+ay, dx=jx+ax; if(dy<0||dy>=H||dx<0||dx>=W) continue;
            uint8_t *d = fr + ((size_t)dy*W+dx)*3;
            for (int k = 0; k < 3; k++) d[k] = (uint8_t)(d[k]*(1-ac) + cue_col[k]*ac + 0.5f);
        }
    int hw = (24*n/46 + 1) & ~1;
    int hx = jx + n/2 - hw/2, hy = jy + n/2 - hw/2;
    for (int i = 0; i < nh; i++) {
        int idx = hub_i[i]; int ay=idx/hw, ax=idx%hw;
        int dy=hy+ay, dx=hx+ax; if(dy<0||dy>=H||dx<0||dx>=W) continue;
        const uint8_t *v = hub_v + i*3;
        uint8_t *d = fr + ((size_t)dy*W+dx)*3;
        d[0]=v[0]; d[1]=v[1]; d[2]=v[2];
    }
}

/* ---- v3 (0.3.75): the same pixels as App.wave / App.overview / the PIL box composite ---- */

#pragma STDC FP_CONTRACT OFF      /* no fused multiply-add on the Pi: it must round as Python does */

#define PX(x, y) (fr + ((size_t)(y0 + (y)) * W + x0 + (x)) * 3)

static inline void rgb3(uint8_t *p, int r, int g, int b) { p[0] = (uint8_t)r; p[1] = (uint8_t)g; p[2] = (uint8_t)b; }

/* App.wave for the strip [x0, x0 + w) of a W-wide frame. bg: wh rows of W px. arr: n x 4 (the zoom's
   columns); c0: the column at the strip's left edge. wl, wm, wt: wh x 3. glow: the playhead's strength. */
/* 0.8.84: cmix_wave_x2 takes the playhead column cx (Display > Playhead); cmix_wave_x is the middle */
EXPORT void cmix_wave_x2(uint8_t *fr, int W, int H, int x0, int w, int y0, int wh,
                        const uint8_t *bg, const uint8_t *arr, int n, int c0,
                        const uint8_t *wl, const uint8_t *wm, const uint8_t *wt,
                        int la, int lb, int k0, int k1, double spb, double grid0, int pps,
                        int cue_x, double glow, int cx) {
    static const uint8_t cue_col[3] = {30, 125, 255};
    static const double wts[8] = {0.35, 0.7, 1.0, 1.0, 1.0, 1.0, 0.7, 0.35};
    double tl[1024], tm[1024], th[1024];
    if (x0 < 0 || w < 8 || w > 1024 || x0 + w > W || y0 < 0 || wh < 8 || y0 + wh > H) return;
    double half = (wh - 2) / 2.0, mid = (wh - 1) / 2.0;
    double kl = half / 255, km = half / 255 * 0.8, kh = half / 255 * 0.55;
    for (int x = 0; x < w; x++) {
        int i = c0 + x, in = i >= 0 && i < n;
        tl[x] = (in ? arr[(size_t)i * 4 + 1] * kl : 0.0) + 0.4;
        tm[x] = in ? arr[(size_t)i * 4 + 2] * km : 0.0;
        th[x] = in ? arr[(size_t)i * 4 + 3] * kh : 0.0;
    }
    if (cx < 4 || cx > w - 5) cx = w / 2;
    for (int y = 0; y < wh; y++) {
        uint8_t *row = PX(0, y);
        const uint8_t *cl = wl + y * 3, *cm = wm + y * 3, *ct = wt + y * 3;
        double yy = fabs((double)y - mid);
        memcpy(row, bg + ((size_t)y * W + x0) * 3, (size_t)w * 3);
        for (int x = 0; x < w; x++) {
            const uint8_t *c = yy <= th[x] ? ct : yy <= tm[x] ? cm : yy <= tl[x] ? cl : NULL;
            if (c) { row[x * 3] = c[0]; row[x * 3 + 1] = c[1]; row[x * 3 + 2] = c[2]; }
        }
        for (int k = 0; k < cx * 3; k++) {            /* the heard part is dimmed */
            uint8_t v = row[k];
            v = (uint8_t)(v - (v >> 2));
            row[k] = (uint8_t)(v - (v >> 3));
        }
    }
    if (la < 0) la = 0;
    if (lb > w) lb = w;
    if (lb > la) {
        const double add[3] = {loop_col[0] * 0.45, loop_col[1] * 0.45, loop_col[2] * 0.45};
        for (int y = 0; y < wh; y++) {
            uint8_t *p = PX(la, y);
            for (int x = la; x < lb; x++, p += 3)
                for (int k = 0; k < 3; k++) p[k] = (uint8_t)((double)(float)(p[k] * 0.5f) + add[k]);
        }
    }
    if ((long long)k1 - k0 < 200)
        for (int kk = k0; kk <= k1; kk++) {
            int x = (int)rint((grid0 + kk * spb) * pps) - c0;   /* Python's round() */
            if (x < 0 || x >= w) continue;
            int bar = (kk % 4) == 0, ln = bar ? 5 : 3;
            int cr = bar ? 255 : 210, cg = bar ? 60 : 210, cb = bar ? 60 : 220;
            for (int xx = x; xx < (bar ? x + 2 : x + 1) && xx < w; xx++) {   /* 0.8.74: bar lines 2 px */
            if (bar)
                for (int y = 0; y < wh; y++) {
                    uint8_t *p = PX(xx, y);
                    for (int k = 0; k < 3; k++) p[k] = (uint8_t)(p[k] * 0.5 + 60);
                }
            for (int y = 0; y < ln; y++) rgb3(PX(xx, y), cr, cg, cb);
            for (int y = wh - ln; y < wh; y++) rgb3(PX(xx, y), cr, cg, cb);
            }
        }
    if (lb > la)                                  /* the loop's solid edges */
        for (int x = la; x < lb; x++)
            if ((x < la + 2 && la > 0) || (x >= lb - 2 && lb < w))
                for (int y = 0; y < wh; y++) memcpy(PX(x, y), loop_col, 3);
    if (cue_x >= 0 && cue_x < w) {
        for (int y = 0; y < wh; y++) memcpy(PX(cue_x, y), cue_col, 3);
        for (int y = 0; y < 4; y++)
            for (int x = cue_x > 2 ? cue_x - 2 : 0; x < cue_x + 3 && x < w; x++) memcpy(PX(x, y), cue_col, 3);
    }
    for (int i = 0; i < 8; i++) {
        double a = glow * wts[i];
        for (int y = 0; y < wh; y++) {
            uint8_t *p = PX(cx - 4 + i, y);
            for (int k = 0; k < 3; k++) p[k] = (uint8_t)(p[k] + (int)((255 - p[k]) * a));
        }
    }
    for (int y = 0; y < wh; y++) memset(PX(cx - 1, y), 255, 6);
    memset(PX(cx - 4, 0), 255, 24);
    memset(PX(cx - 3, 1), 255, 18);
    memset(PX(cx - 4, wh - 1), 255, 24);
    memset(PX(cx - 3, wh - 2), 255, 18);
}

EXPORT void cmix_wave_x(uint8_t *fr, int W, int H, int x0, int w, int y0, int wh,
                        const uint8_t *bg, const uint8_t *arr, int n, int c0,
                        const uint8_t *wl, const uint8_t *wm, const uint8_t *wt,
                        int la, int lb, int k0, int k1, double spb, double grid0, int pps,
                        int cue_x, double glow) {
    cmix_wave_x2(fr, W, H, x0, w, y0, wh, bg, arr, n, c0, wl, wm, wt, la, lb, k0, k1, spb, grid0, pps,
                 cue_x, glow, w / 2);
}
#undef PX

/* App.overview for the strip [x0, x0 + w); img, dim: 8 x w x 3. pos: 0..w; [la, lb): the loop. */
EXPORT void cmix_ovx(uint8_t *fr, int W, int H, int x0, int w, int y0, const uint8_t *img, const uint8_t *dim,
                     int pos, int la, int lb, int cue_x, int flash) {
    static const uint8_t cue_col[3] = {30, 125, 255};
    if (x0 < 0 || w <= 0 || x0 + w > W || y0 < 0 || y0 + 8 > H) return;
    int x = iclamp(pos, 0, w), a = iclamp(la, 0, w), b = iclamp(lb, 0, w);
    for (int y = 0; y < 8; y++) {
        uint8_t *d = fr + ((size_t)(y0 + y) * W + x0) * 3;
        size_t o = (size_t)y * w * 3;
        memcpy(d, dim + o, (size_t)x * 3);
        memcpy(d + x * 3, img + o + x * 3, (size_t)(w - x) * 3);
        for (int i = a; i < b; i++)
            for (int k = 0; k < 3; k++) d[i * 3 + k] = (uint8_t)((d[i * 3 + k] + loop_col[k] * 3) / 4);
        if (y < 3 && cue_x >= 0 && cue_x < w) memcpy(d + cue_x * 3, cue_col, 3);
        memset(d + (x < w - 1 ? x : w - 1) * 3, 255, 3);
        if (flash && (y == 0 || y == 7))
            for (int i = 0; i < w; i++) rgb3(d + i * 3, 255, 40, 40);
    }
}

/* 0.8.48: _bake's scan: the first of n boxes (x0, y0, x1, y1 int32, end exclusive) that meets
   (bx0, by0)-(bx1, by1), or -1 (a Python loop over ~100 boxes cost ~70 us a shape on the board) */
EXPORT int cmix_hit(const int32_t *b, int n, int bx0, int by0, int bx1, int by1) {
    for (int i = 0; i < n; i++, b += 4)
        if (b[1] < by1 && by0 < b[3] && b[0] < bx1 && bx0 < b[2]) return i;
    return -1;
}

/* w73c (CZDJ_C_BAKESEL): _bake's full selection, the scan after cmix_hit said yes: newest first, an
   overlay is taken when it meets (bx0, by0)-(bx1, by1) or, once one is taken, meets a taken box.
   out (capacity n) receives the indices in that order; returns how many. */
EXPORT int cmix_bake_sel(const int32_t *b, int n, int bx0, int by0, int bx1, int by1, int32_t *out) {
    int cnt = 0;
    for (int i = n - 1; i >= 0; i--) {
        const int32_t *q = b + 4 * i;
        if (q[1] < by1 && by0 < q[3] && q[0] < bx1 && bx0 < q[2]) {
            out[cnt++] = i;
        } else if (cnt) {
            for (int k = 0; k < cnt; k++) {
                const int32_t *h = b + 4 * out[k];
                if (q[1] < h[3] && h[1] < q[3] && q[0] < h[2] && h[0] < q[2]) { out[cnt++] = i; break; }
            }
        }
    }
    return cnt;
}

/* One dirty box of the finished frame: dst[box] = src[box] (both W px wide), then the n low-res overlays
   clipped to the box, blended as PIL's paste does ((x * (255 - a) + c * a) / 255, rounded).
   kind 1: p = w x h mask with the colour r g b; kind 4: p = w x h RGBA, its own mask. */
typedef struct { int32_t kind, x, y, w, h, r, g, b; uint64_t p; } cmix_ov;

EXPORT void cmix_box(uint8_t *dst, const uint8_t *src, int W, int x0, int y0, int x1, int y1,
                     const uint8_t *rows, int n) {
    int bw = x1 - x0, bh = y1 - y0;
    if (bw > 0 && bh > 0) {
        if (x0 == 0 && bw == W) {   /* full-width box: one contiguous copy */
            memcpy(dst + (size_t)y0 * W * 3, src + (size_t)y0 * W * 3, (size_t)bh * bw * 3);
        } else {
            size_t row = (size_t)bw * 3, stride = (size_t)W * 3;
            uint8_t *d = dst + ((size_t)y0 * W + x0) * 3;
            const uint8_t *s = src + ((size_t)y0 * W + x0) * 3;
            for (int y = 0; y < bh; y++) { memcpy(d, s, row); d += stride; s += stride; }
        }
    }
    for (int k = 0; k < n; k++) {
        cmix_ov v;
        memcpy(&v, rows + (size_t)k * sizeof v, sizeof v);
        int i0 = v.x < x0 ? x0 - v.x : 0, i1 = v.x + v.w > x1 ? x1 - v.x : v.w;
        int j0 = v.y < y0 ? y0 - v.y : 0, j1 = v.y + v.h > y1 ? y1 - v.y : v.h;
        if (i0 >= i1 || j0 >= j1) continue;
        const uint8_t *m = (const uint8_t *)(uintptr_t)v.p;
        int cnt = i1 - i0;
        size_t dstride = (size_t)W * 3;
        uint8_t *drow = dst + ((size_t)(v.y + j0) * W + v.x + i0) * 3;
        if (v.kind == 1) {
            /* mix255(d, c, 255) == c (all byte c, any d), so opaque pixels are a plain
               store of the colour pre-mixed once (exact for any int colour too). */
            uint8_t cr = mix255(0, v.r, 255), cg = mix255(0, v.g, 255), cb = mix255(0, v.b, 255);
            const uint8_t *srow = m + (size_t)j0 * v.w + i0;
            size_t sstride = (size_t)v.w;
            for (int j = j0; j < j1; j++, drow += dstride, srow += sstride) {
                const uint8_t *s = srow; uint8_t *d = drow;
                const uint8_t *se = s + cnt;
                for (; s < se; s++, d += 3) {
                    int a = *s;
                    if (!a) continue;
                    if (a == 255) { d[0] = cr; d[1] = cg; d[2] = cb; }
                    else { d[0] = mix255(d[0], v.r, a); d[1] = mix255(d[1], v.g, a); d[2] = mix255(d[2], v.b, a); }
                }
            }
        } else {
            const uint8_t *srow = m + ((size_t)j0 * v.w + i0) * 4;
            size_t sstride = (size_t)v.w * 4;
            for (int j = j0; j < j1; j++, drow += dstride, srow += sstride) {
                const uint8_t *s = srow; uint8_t *d = drow;
                const uint8_t *se = s + (size_t)cnt * 4;
                for (; s < se; s += 4, d += 3) {
                    int a = s[3];
                    if (!a) continue;
                    if (a == 255) { d[0] = s[0]; d[1] = s[1]; d[2] = s[2]; }
                    else { d[0] = mix255(d[0], s[0], a); d[1] = mix255(d[1], s[1], a); d[2] = mix255(d[2], s[2], a); }
                }
            }
        }
    }
}

/* ---- v4: the panel's own canvas (0.7.8): the frame is a numpy array, so the text and the LCD
   strips are pasted into it without a PIL image in between ---- */

/* Blit an RGBA patch (sw x sh, 4 bytes a pixel) over the frame at (x0, y0), clipped to the frame.
   blend 0: the patch's colour replaces the frame (PIL's paste of an RGBA image without a mask).
   blend 1: the patch's alpha blends it over the frame, as PIL's masked paste does. */
EXPORT void cmix_rgba(uint8_t *fr, int W, int H, int x0, int y0,
                      const uint8_t *src, int sw, int sh, int blend) {
    if (sw <= 0 || sh <= 0) return;
    for (int y = 0; y < sh; y++) {
        int dy = y0 + y;
        if (dy < 0 || dy >= H) continue;
        const uint8_t *s = src + (size_t)y * sw * 4;
        uint8_t *d = fr + ((size_t)dy * W) * 3;
        for (int x = 0; x < sw; x++) {
            int dx = x0 + x;
            if (dx < 0 || dx >= W) continue;
            const uint8_t *p = s + (size_t)x * 4;
            uint8_t *q = d + (size_t)dx * 3;
            if (!blend) {
                q[0] = p[0]; q[1] = p[1]; q[2] = p[2];
            } else {
                int a = p[3];
                if (a == 255) { q[0] = p[0]; q[1] = p[1]; q[2] = p[2]; }
                else if (a) {
                    q[0] = mix255(q[0], p[0], a);
                    q[1] = mix255(q[1], p[1], a);
                    q[2] = mix255(q[2], p[2], a);
                }
            }
        }
    }
}

/* PIL's rectangle: the box filled, then a 1 px outline on the box's own edges (a box one pixel high
   also gets the edge pixels one row lower, as PIL does). */
EXPORT void cmix_rect(uint8_t *fr, int W, int H, int x0, int y0, int x1, int y1,
                      int has_fill, int r, int g, int b,
                      int has_out, int orr, int og, int ob) {
    int fx0 = x0 < 0 ? 0 : x0, fx1 = x1 >= W ? W - 1 : x1;
    int fy0 = y0 < 0 ? 0 : y0, fy1 = y1 >= H ? H - 1 : y1;
    if (has_fill && fx0 <= fx1 && fy0 <= fy1) {
        for (int y = fy0; y <= fy1; y++) {
            uint8_t *p = fr + ((size_t)y * W + fx0) * 3;
            for (int x = fx0; x <= fx1; x++, p += 3) { p[0] = (uint8_t)r; p[1] = (uint8_t)g; p[2] = (uint8_t)b; }
        }
    }
    if (!has_out) return;
    int ey1 = (y1 > y0) ? y1 : y1 + 1;
    if (ey1 > H - 1) ey1 = H - 1;
    if (y0 >= 0 && y0 < H && fx0 <= fx1) {
        uint8_t *p = fr + ((size_t)y0 * W + fx0) * 3;
        for (int x = fx0; x <= fx1; x++, p += 3) { p[0] = (uint8_t)orr; p[1] = (uint8_t)og; p[2] = (uint8_t)ob; }
    }
    if (y1 >= 0 && y1 < H && fx0 <= fx1) {
        uint8_t *p = fr + ((size_t)y1 * W + fx0) * 3;
        for (int x = fx0; x <= fx1; x++, p += 3) { p[0] = (uint8_t)orr; p[1] = (uint8_t)og; p[2] = (uint8_t)ob; }
    }
    if (x0 >= 0 && x0 < W && fy0 <= fy1) {
        for (int y = fy0; y <= ey1; y++) {
            uint8_t *p = fr + ((size_t)y * W + x0) * 3;
            p[0] = (uint8_t)orr; p[1] = (uint8_t)og; p[2] = (uint8_t)ob;
        }
    }
    if (x1 >= 0 && x1 < W && fy0 <= fy1) {
        for (int y = fy0; y <= ey1; y++) {
            uint8_t *p = fr + ((size_t)y * W + x1) * 3;
            p[0] = (uint8_t)orr; p[1] = (uint8_t)og; p[2] = (uint8_t)ob;
        }
    }
}

/* Blit a text mask (mw x mh, one byte a pixel) over the frame at (x0, y0) in one colour, clipped. */
EXPORT void cmix_mask(uint8_t *fr, int W, int H, int x0, int y0,
                      const uint8_t *m, int mw, int mh, int r, int g, int b) {
    if (mw <= 0 || mh <= 0) return;
    for (int y = 0; y < mh; y++) {
        int dy = y0 + y;
        if (dy < 0 || dy >= H) continue;
        const uint8_t *s = m + (size_t)y * mw;
        uint8_t *d = fr + ((size_t)dy * W) * 3;
        for (int x = 0; x < mw; x++) {
            int dx = x0 + x;
            if (dx < 0 || dx >= W) continue;
            int a = s[x];
            if (!a) continue;
            uint8_t *q = d + (size_t)dx * 3;
            q[0] = mix255(q[0], r, a);
            q[1] = mix255(q[1], g, a);
            q[2] = mix255(q[2], b, a);
        }
    }
}

/* 0.8.88 real-time guard. The drawing thread runs SCHED_RR through rtkit; rtkit sets RLIMIT_RTTIME (200 ms
 * without a blocking call kills the app). This watchdog thread, at normal priority on another core, reads the
 * drawing thread's on-CPU time every 10 ms; when the thread has used more than lim_ms of CPU since its last
 * frame (cmix_rtg_hb changed), it is put back to SCHED_OTHER (its nice value is kept) long before the limit.
 * The app re-arms it later. Linux only; elsewhere every call is a no-op. */
EXPORT volatile uint32_t cmix_rtg_hb;          /* the app bumps it once a frame */
EXPORT volatile int32_t cmix_rtg_armed;        /* 1: the thread is (meant to be) real-time */
EXPORT volatile int32_t cmix_rtg_demotes;      /* how many times the guard stepped in */
EXPORT volatile uint32_t cmix_rtg_alive;       /* 0.8.89 store: bumped every guard poll */
EXPORT volatile int32_t cmix_rtg_xcpu;         /* 0.8.89 store: SIGXCPU catches (the soft RLIMIT_RTTIME) */
EXPORT volatile int32_t cmix_rtg_xcpu_tid;     /* the thread the last one caught */
#if defined(__linux__)
#include <pthread.h>
#include <sched.h>
#include <fcntl.h>
#include <unistd.h>
#include <stdlib.h>
#include <time.h>
#ifndef SCHED_RESET_ON_FORK
#define RTG_RESET_ON_FORK 0x40000000
#else
#define RTG_RESET_ON_FORK SCHED_RESET_ON_FORK
#endif
static int rtg_tid, rtg_fd = -1, rtg_lim_us = 80000, rtg_run;
static uint64_t rtg_cpu(void) {
    char b[96];
    ssize_t n = pread(rtg_fd, b, sizeof b - 1, 0);
    if (n <= 0) return 0;
    b[n] = 0;
    return strtoull(b, NULL, 10);          /* schedstat: on-CPU ns first */
}
static void *rtg_loop(void *a) {
    (void)a;
    uint32_t hb = cmix_rtg_hb;
    uint64_t c0 = rtg_cpu();
    int was = 0;
    struct timespec ts = {0, 10 * 1000 * 1000};
    while (rtg_run) {
        nanosleep(&ts, NULL);
        cmix_rtg_alive++;                        /* 0.8.89 store: the app checks this once a second */
        uint32_t h = cmix_rtg_hb;
        uint64_t c = rtg_cpu();
        int a = cmix_rtg_armed;
        if (h != hb || (a && !was)) { hb = h; c0 = c; was = a; continue; }   /* count only from a frame or the arming */
        was = a;
        if (a && c > c0 && (c - c0) / 1000 > (uint64_t)rtg_lim_us) {
            struct sched_param sp = {0};
            /* rtkit sets SCHED_RESET_ON_FORK, which an unprivileged thread may not clear: keep it */
            if (sched_setscheduler(rtg_tid, SCHED_OTHER | RTG_RESET_ON_FORK, &sp) == 0) {
                cmix_rtg_armed = 0;
                __atomic_fetch_add(&cmix_rtg_demotes, 1, __ATOMIC_RELAXED);
                was = 0; c0 = c;
            }
        }
    }
    return NULL;
}
/* 0.8.89 store: last line of defence. With a soft RLIMIT_RTTIME below the hard one, the kernel sends SIGXCPU
 * once at the soft limit, from the tick of the real-time thread that ran too long without blocking (it is the
 * one that takes the signal). The handler drops that thread to normal priority, so the hard limit's SIGKILL
 * never comes. Only async-signal-safe calls. Returns 1 when installed. */
#include <signal.h>
#include <errno.h>
#include <sys/syscall.h>
static void rtg_xcpu(int sig) {
    (void)sig;
    int e = errno;                               /* 0.8.91: the interrupted code's errno survives */
    struct sched_param sp = {0};
    int tid = (int)syscall(SYS_gettid);
    if (sched_setscheduler(tid, SCHED_OTHER | RTG_RESET_ON_FORK, &sp) == 0 && tid == rtg_tid) {
        cmix_rtg_armed = 0;
        __atomic_fetch_add(&cmix_rtg_demotes, 1, __ATOMIC_RELAXED);   /* 0.8.91: counts as a demote, so the UI backs off re-promoting */
    }
    cmix_rtg_xcpu_tid = tid;
    __atomic_fetch_add(&cmix_rtg_xcpu, 1, __ATOMIC_RELAXED);
    errno = e;
}
EXPORT int cmix_rtg_xcpu_install(void) {
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = rtg_xcpu;
    sigemptyset(&sa.sa_mask);
    sa.sa_flags = SA_RESTART;
    return sigaction(SIGXCPU, &sa, NULL) == 0;
}
EXPORT int cmix_rtg_start(int tid, int lim_us) {
    if (rtg_run) return 1;
    char p[64];
    snprintf(p, sizeof p, "/proc/self/task/%d/schedstat", tid);
    rtg_fd = open(p, O_RDONLY);
    if (rtg_fd < 0) return 0;
    rtg_tid = tid;
    if (lim_us > 10000 && lim_us < 180000) rtg_lim_us = lim_us;
    rtg_run = 1;
    pthread_t t;
    pthread_attr_t at;
    pthread_attr_init(&at);
    pthread_attr_setinheritsched(&at, PTHREAD_EXPLICIT_SCHED);   /* never real-time itself */
    pthread_attr_setschedpolicy(&at, SCHED_OTHER);
    if (pthread_create(&t, &at, rtg_loop, NULL)) { rtg_run = 0; close(rtg_fd); rtg_fd = -1; return 0; }
    pthread_detach(t);
    return 1;
}
#else
EXPORT int cmix_rtg_start(int tid, int lim_us) { (void)tid; (void)lim_us; return 0; }
EXPORT int cmix_rtg_xcpu_install(void) { return 0; }
#endif
