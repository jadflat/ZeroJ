/* ZeroJ audio engine: two decks (windowed-sinc resampling, loops, jumps), 3-band isolator EQ, resonant
   filter, faders, crossfader, headphone cue, beat sync and a lookahead peak limiter. Tracks are 44.1 kHz;
   the output is 48 kHz (PipeWire's clock), so the one resampling step is ours and PipeWire passes it through.
   On Linux djeng_start() runs the audio in its own thread (mix + write to pw-cat's pipe, no Python
   and no GIL); on the PC tests czdj.py calls djeng_mix() itself. The UI reads and writes the
   DjDeck/DjMix fields directly and holds djeng_lock() while it swaps a deck's track. Build: build.sh (zig, aarch64 .so + PC dll). */
#ifndef _WIN32
#define _GNU_SOURCE
#endif
#include <math.h>
#include <stdint.h>
#include <string.h>
#ifndef _WIN32
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <link.h>
#include <pthread.h>
#include <stdlib.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <sched.h>
#include <time.h>
#include <unistd.h>
#endif

#ifdef _WIN32
#define API __declspec(dllexport)
#else
#define API __attribute__((visibility("default")))
#endif

#define SR 44100.0                              /* the tracks (.pcm) */
#define OSR 48000.0                             /* the output */
#define MAXN 4096
#define TAPS 24                                 /* resampler: 24-tap Kaiser windowed sinc, flat to 15 kHz, */
#define HALF (TAPS / 2)                         /* -0.7 dB at 18 kHz, images and aliases below -85 dB */
#define PH 128                                  /* kernel phases (linearly interpolated between) */
#ifndef LIM_REL
#define LIM_REL 0.25f                           /* limiter release (s) */
#endif
#ifndef LA
#define LA 480                                  /* limiter lookahead: 10 ms (1 ms pumped the bass) */
#endif

typedef struct {
    /* set by the UI */
    const int16_t *pcm;
    int64_t n;
    double bpm, grid0, gain, tempo, nudge, sync_mult, loop_s, loop_e, jump;
    int32_t playing, preview, sync, snap, loop_on, jump_req, pfl, ended;
    float eq[3], filt, vol;
    int32_t kill[3];
    /* written by the engine */
    double pos, rate_now, trim, ofs;            /* ofs: phase offset (beats) a nudge left behind */
    float level, amp, g;
    int32_t snap_n;                             /* set by the UI with snap: line up to this many beats (4: the bar);
                                                   0.3.54: -2 = start on the cue when the master reaches its phase
                                                   (silent until then), -1 = start now and keep this phase */
    int32_t blip;                               /* 0.3.56, set by the UI: paused, play this many output frames from
                                                   pos (the CDJ's pause sound); pos itself stays put */
    int32_t fx, fx_dir;                         /* 0.3.135, set by the UI: effect 0 off, 1 JET, 2 ZIP, 3 WAH;
                                                   sweep key held: -1 / 0 / +1 */
    float fx_pos;                               /* written by the engine: the effect's control, -1..1 */
    int32_t fx_k_on;                            /* 0.3.182, set by the UI: a controller knob holds the control */
    float fx_k;                                 /*   at fx_k (0.3.185: the effect's volume, 0..1) */
    int32_t fx_p_on;                            /* 0.3.185, set by the UI: SHIFT + the knob set the effect's control */
    float fx_p;                                 /*   to fx_p (0..1); else each effect's default */
    double spos;                                /* 0.8.24, written by the engine: where the track would be without
                                                   the loop (a short loop's release goes back there, in time) */
} DjDeck;

typedef struct {
    DjDeck d[2];
    int32_t master, split;
    float xf, lim, mlevel, busy;
    float worst, gap;                           /* slowest mix (s), longest gap between writes (s) */
    int32_t late;                               /* writes more than 45 ms apart: audible hitches */
    int32_t cue_mst;                            /* the master goes to the headphones too (with the PFL decks) */
    float pvol;                                 /* headphone volume 0..1 (USB phones and split cue's left) */
    int32_t grace_ms;                           /* 0.3.56: a synced start pressed this late after the cue's
                                                   phase plays at once (from just past the cue), in phase */
    float mvol;                                 /* 0.3.66: master level knob 0..1 (gain mvol^2, after the
                                                   limiter; the phones' master cue is not affected) */
    float mlevel_l, mlevel_r;                   /* 0.3.76: written by the engine: the master's left and right
                                                   peaks after mvol (before split cue puts the phones on the left) */
    float comp_thr, comp_ratio, comp_att, comp_rel, comp_mk;    /* 0.3.85: dB, n:1, ms, ms, dB; ratio <= 1: off */
    float comp_gr;                              /* written by the engine: the compressor's reduction, dB */
    float spk_hp, spk_lo, spk_hi;              /* 0.3.86: low cut at 90 Hz (0 / 1), 120 Hz and 5 kHz shelves, dB */
    float deck_db[2];                           /* 0.3.86: each deck's manual gain, dB (-12..12) */
    float geq[20];                              /* 0.3.122: the master's graphic EQ, dB per band (-12..12) */
    /* 0.7.0: TB-303-style monophonic bass synth with a 16-step sequencer */
    int32_t syn_on, syn_play, syn_sync, syn_wave;
    float syn_bpm, syn_level, syn_cutoff, syn_res, syn_env, syn_decay, syn_accent, syn_slide, syn_gate;
    int32_t syn_len;                            /* 0.7.8: pattern length, 1..64 steps */
    int32_t syn_note[64], syn_gate_s[64], syn_acc[64], syn_slide_s[64];
    float syn_peak;                             /* written by the engine: the synth's peak this block */
    int32_t syn_cur;                            /* written by the engine: the step heard (0..len-1) */
    int32_t syn_live_on, syn_live_note, syn_live_acc, syn_live_slide;
} DjMix;

typedef struct { float b0, b1, b2, a1, a2; } Coef;
typedef struct { float z1, z2; } St;

/* 0.3.135: one deck's effect (CDJ-100S JET / ZIP / WAH) */
#define FX_JET 1
#define FX_ZIP 2
#define FX_WAH 3
#define FX_ECHO 4                               /* 0.3.183 */
#define FX_CRUSH 5
#define FX_TRANS 6
#define FX_PHASER 7
#define FX_ROLL 8
#define FX_ALIEN 9                              /* 0.3.184 */
#define FX_FILTER 10                            /* 0.3.185 */
#define FX_DELAY 11
#define FX_DUB 12
#define FX_SPIRAL 13
#define FX_REVERB 14
#define FX_FLANGER 15
#define FX_NOISE 16
#define FX_PITCH 17
#define FX_ROBOT 18
/* 0.3.187 */
#define FX_BRAKE 19
#define FX_BACKSPIN 20
#define FX_REVROLL 21
#define FX_HPECHO 22
#define FX_LPECHO 23
#define FX_CRECHO 24
#define FX_PING 25
#define FX_TAPE 26
#define FX_UPECHO 27
#define FX_DNECHO 28
#define FX_REVDLY 29
#define FX_TREM 30
#define FX_PAN 31
#define FX_FLFO 32
#define FX_NLFO 33
#define FX_CHORUS 34
#define FX_DIST 35
#define FX_GATECOMP 36
#define FX_SPACE 37
#define FX_SWEEP 38
#define FX_RVUP 39
#define FX_RVDN 40
#define FX_SPUP 41
#define FX_SPDN 42
#define FX_MOBS 43
#define FX_MOBT 44
#define FX_ENIGMA 45
#define FX_MT 46
#define FX_SLICER 47
#define FX_RGRAIN 48
#define FX_FORMANT 49
#define FX_RISER 50
#define FX_LAST 50
/* the control's default (0..1) when SHIFT + the knob haven't set it */
static const float fx_def[FX_LAST + 1] = { 0, 0.4f, 0, 0.25f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f,
                                           0.25f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.75f, 0.5f,
                                           0.5f, 0.5f, 0.5f, 0.4f, 0.5f, 0.5f, 0.4f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.75f, 0.5f, 0.75f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.4f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f };
#define FX_XF 1200.0f                           /* on / off crossfade, output frames (25 ms) */
#define JBUF 512                                /* flanger delay line (3 ms = 144 frames) */
#define ZMAX 44100.0                            /* ZIP: the read head strays at most 1 s from pos */
#define ZXF 2048                                /* ZIP: crossfade back to pos, frames */
#define ZWOB 250.0f                             /* ZIP: untouched, the head wanders this far (frames) */
typedef struct {
    int32_t type, age, jw, zx;
    float m, m0;                                /* wet mix at the end and the start of this block */
    float pos, aut, idle, ph;                   /* swept control, self-movement depth, s untouched, LFO phase */
    float jd, jbuf[JBUF][2];
    float wc, ww[2], wz[2][2][2];               /* WAH: smoothed control, weights, [lp/hp][channel] states */
    double zo;                                  /* ZIP: read offset from pos, track frames */
    float sp, wob;                              /* ZIP: smoothed speed ratio, last wander offset */
    int32_t lr, lw, rp, hc;                     /* 0.3.183 ECHO / ROLL: buffer ready, write, ROLL read; CRUSH hold */
    float el, ee, tl;                           /* ECHO: smoothed delay, last block's peak, ring-out time */
    float hv[2], tg, pz[2][4], pfb[2];          /* CRUSH held value; TRANS gate; PHASER all-pass states, feedback */
    double tb;                                  /* TRANS: beat count without a grid */
    float amt, a0, rph;                         /* 0.3.184 the knob's depth (0..1), last block's; ALIEN carrier */
    float par, lp[2], nz[2][2];                 /* 0.3.185 the control (0..1); DUB ECHO low-pass; NOISE filter */
    uint32_t seed;                              /* NOISE */
    int32_t kn;                                 /* the knob holds the effect */
    float tt, pe, sh[2], hp[2], env, ge, cph[3], fz[2][3][2];  /* 0.3.187: time on; shifter; shimmer; high-pass; GATE; CHORUS; FORMANT */
    int32_t pw, ps;                             /* shifter write; REV DELAY place in the piece */
} Fx;

typedef struct {
    St lp[2][2], hp[2][2], mlp[2][2], mhp[2][2], ap[2], ft[2][2];  /* [stage][channel] */
    Coef ft_c[2];
    float ft_key;
    int ft_on;
    float g[3];                                 /* EQ band gains of the last block: changes ramp over a block */
    int g_ok;
    double bpos;                                /* 0.3.56: the pause sound's own read head, frames left, length */
    int32_t bleft, btot;
    Fx x;
} Dsp;

static Coef LP220, HP220, LP2600, HP2600, AP2600;
static float kern[PH + 1][TAPS];                /* kern[p][j]: weight of frame k - HALF + 1 + j at fraction p / PH */
/* lookahead limiter: the signal is delayed LA - 1 frames; the gain is the minimum needed over the last LA
   frames (so it is down before a peak comes out), released over ~0.25 s, then averaged over LA frames
   (so it moves smoothly: no clicks, no steps at block edges) */
typedef struct {
    float dl[LA][2], e[LA], sum, env;
    float qv[LA]; int qi[LA], qh, qn, t;       /* running minimum of the needed gain: a monotonic deque */
    int w;
} Lim;
static Lim lim_m, lim_p;
static uint32_t rng = 0x9e3779b9u;
static Dsp dsp[2];
static float bufA[MAXN * 2], bufB[MAXN * 2], mst[MAXN * 2], cue[MAXN], cuew[MAXN];
static int inited;
/* headphones on a second output (a USB sound card): the PFL decks in stereo, plus the master when cue_mst */
static float ph[MAXN * 2], plim = 1.0f, pv0 = 1.0f, mv0 = 1.0f;
/* the USB card runs on its own clock (the built-in one was measured 0.7% slow): a PI loop keeps its
   pipe near PTARGET frames by playing the phones mix up to 3% faster or slower. The stretch is the same
   windowed sinc as the decks, with its phase carried from block to block (no seams at block edges) */
#define PTARGET0 1536
static volatile int ptarget = PTARGET0;         /* grows with the master pipe, so cue and master stay in step */
#define PTARGET ((double)ptarget)
static int16_t pstr[(MAXN * 21 / 20 + 4) * 2];
static float prh[(TAPS + MAXN) * 2];            /* TAPS frames of the last block, then this block */
static double ppos;                             /* the next output frame's position in this block */
static volatile int pnew = 1;
static volatile double pfill = -1;
static double prate_i, prate = 1;
static int64_t padj;
static volatile int phon;

static float glide(float v, float to, float step);

static Coef biquad(int hp, double fc, double q) {
    double w = 2 * M_PI * fc / OSR, c = cos(w), s = sin(w), al = s / (2 * q), a0 = 1 + al;
    Coef k;
    if (hp) {
        k.b0 = (float)((1 + c) / 2 / a0); k.b1 = (float)(-(1 + c) / a0); k.b2 = k.b0;
    } else {
        k.b0 = (float)((1 - c) / 2 / a0); k.b1 = (float)((1 - c) / a0); k.b2 = k.b0;
    }
    k.a1 = (float)(-2 * c / a0); k.a2 = (float)((1 - al) / a0);
    return k;
}

static inline float run(const Coef *k, St *s, float x) {
    float y = k->b0 * x + s->z1;
    s->z1 = k->b1 * x - k->a1 * y + s->z2;
    s->z2 = k->b2 * x - k->a2 * y;
    return y;
}

static double i0(double x) {                    /* modified Bessel function of the first kind, order 0 */
    double s = 1, t = 1;
    for (int k = 1; k < 30; k++) { t *= (x / (2 * k)) * (x / (2 * k)); s += t; }
    return s;
}

static void lim_reset(Lim *s) {
    memset(s, 0, sizeof *s);
    for (int i = 0; i < LA; i++) s->e[i] = 1;
    s->sum = LA; s->env = 1;
}

/* limit x (n stereo frames) in place to peaks of c; returns the lowest gain used */
static float limit(Lim *s, float *x, int n, float c) {
    const float rel = 1.0f / (LIM_REL * (float)OSR);
    float gmin = 1, sum = 0;
    for (int j = 0; j < LA; j++) sum += s->e[j];    /* a fresh sum each block: no float drift */
    s->sum = sum;
    for (int i = 0; i < n; i++) {
        float l = x[i * 2], r = x[i * 2 + 1];
        float a = fabsf(l) > fabsf(r) ? fabsf(l) : fabsf(r);
        int w = s->w;
        float v = a > c ? c / a : 1.0f;
        int t = s->t++;
        if (s->qn && t - s->qi[s->qh] >= LA) { s->qh = s->qh + 1 == LA ? 0 : s->qh + 1; s->qn--; }
        while (s->qn && s->qv[(s->qh + s->qn - 1) % LA] >= v) s->qn--;
        int b = (s->qh + s->qn) % LA;
        s->qv[b] = v; s->qi[b] = t; s->qn++;
        float h = s->qv[s->qh];
        if (s->t > 1 << 30) { s->t -= 1 << 29; for (int j = 0; j < LA; j++) s->qi[j] -= 1 << 29; }
        float e = s->env;
        e = h < e ? h : e + (h - e) * rel;
        s->env = e;
        s->sum += e - s->e[w];
        s->e[w] = e;
        float g = s->sum * (1.0f / LA);
        if (g > 1) g = 1;
        if (g < gmin) gmin = g;
        s->dl[w][0] = l; s->dl[w][1] = r;
        int o = w + 1 == LA ? 0 : w + 1;            /* the frame from LA - 1 frames ago */
        x[i * 2] = s->dl[o][0] * g; x[i * 2 + 1] = s->dl[o][1] * g;
        s->w = o;
    }
    return gmin;
}

/* float to s16 with TPDF dither (+-1 LSB), none on digital silence */
static inline int16_t s16(float y, int dither) {
    float v = (y > 1 ? 1 : y < -1 ? -1 : y) * 32767;
    if (dither) {
        rng ^= rng << 13; rng ^= rng >> 17; rng ^= rng << 5;
        v += ((float)(rng >> 16) - (float)(rng & 0xffff)) * (1.0f / 65536);
    }
    long q = lrintf(v);
    return (int16_t)(q > 32767 ? 32767 : q < -32768 ? -32768 : q);
}

static void init(void) {
    /* Linkwitz-Riley 3-way: low = LR4 LP 220, mid/high = LR4 split of the rest at 2600; the low band goes
       through the 2600 Hz allpass so the three always add back up to a flat (allpass) signal */
    LP220 = biquad(0, 220, M_SQRT1_2);
    HP220 = biquad(1, 220, M_SQRT1_2);
    LP2600 = biquad(0, 2600, M_SQRT1_2);
    HP2600 = biquad(1, 2600, M_SQRT1_2);
    double w = 2 * M_PI * 2600 / OSR, c = cos(w), al = sin(w) / (2 * M_SQRT1_2), a0 = 1 + al;
    AP2600.b0 = (float)((1 - al) / a0); AP2600.b1 = (float)(-2 * c / a0); AP2600.b2 = (float)((1 + al) / a0);
    AP2600.a1 = AP2600.b1; AP2600.a2 = AP2600.b0;
    /* the resampler's kernel: sinc cut at 0.92 of the tracks' Nyquist, Kaiser window (beta 8), each phase
       normalised to a gain of exactly 1 */
    for (int p = 0; p <= PH; p++) {
        double fr = (double)p / PH, sum = 0, k[TAPS];
        for (int j = 0; j < TAPS; j++) {
            double t = j - HALF + 1 - fr, u = 2 * t / TAPS, x = M_PI * 0.92 * t;
            k[j] = (fabs(t) < 1e-9 ? 1.0 : sin(x) / x) * (fabs(u) < 1 ? i0(8 * sqrt(1 - u * u)) / i0(8) : 0);
            sum += k[j];
        }
        for (int j = 0; j < TAPS; j++) kern[p][j] = (float)(k[j] / sum);
    }
    memset(dsp, 0, sizeof dsp);
    lim_reset(&lim_m); lim_reset(&lim_p);
    inited = 1;
}

static float eq_gain(float k) {
    if (k >= 0.5f) return 1.0f + (k - 0.5f) * 2 * (1.9953f - 1);   /* up to +6 dB */
    return (2 * k) * (2 * k);
}

/* Each deck plays from a RAM ring that a reader thread fills from the track file (pread) about
   9 s ahead of the play position, so the audio thread never page-faults on the SD card. Frames
   outside the ring (just after a jump) come from the memory map. */
#ifndef _WIN32
#define RING (1 << 19)                          /* frames per deck: 11.9 s, 2 MB */
#define BEHIND 88200                            /* keep 2 s behind the play position */
#define CHUNK 16384
typedef struct {
    int16_t *buf;
    int64_t lo, hi, n;                          /* frames [lo, hi) are at buf[(f & (RING-1)) * 2] */
    int fd;
    unsigned gen;
    pthread_mutex_t mu;
    int64_t hits, misses;
    int64_t pf;                                 /* loop start whose page cache was last warmed */
} Ring;
static Ring rg[2] = { { .fd = -1, .mu = PTHREAD_MUTEX_INITIALIZER }, { .fd = -1, .mu = PTHREAD_MUTEX_INITIALIZER } };
#else
#define RING 1
#endif

typedef struct { const int16_t *pcm, *rb; int64_t n, lo, hi; } Src;

static inline float smp(const Src *s, int64_t i, int ch) {
    if (i >= s->lo && i < s->hi) return s->rb[(i & (RING - 1)) * 2 + ch] * (1.0f / 32768);
    return (i >= 0 && i < s->n) ? s->pcm[i * 2 + ch] * (1.0f / 32768) : 0.0f;
}

/* TAPS frames from s0 on as one contiguous run, or 0 (then smp() fetches them one by one) */
static inline const int16_t *span(const Src *S, int64_t s0) {
    if (s0 >= S->lo && s0 + TAPS <= S->hi && (s0 & (RING - 1)) + TAPS <= RING) return S->rb + (s0 & (RING - 1)) * 2;
    if (s0 >= 0 && s0 + TAPS <= S->n && !(s0 + TAPS > S->lo && s0 < S->hi)) return S->pcm + s0 * 2;
    return 0;
}

/* n frames from position p at rate r (track frames per output frame) into out (interleaved); returns the new position */
static double voice(const DjDeck *d, const Src *S, double p, double r, int n, float *out) {
    int inloop = d->loop_on && p >= d->loop_s - 1 && p < d->loop_e;
    double L = d->loop_e - d->loop_s;
    for (int i = 0; i < n; i++) {
        if (inloop && p >= d->loop_e) p -= L;
        int64_t k = (int64_t)floor(p);
        float fp = (float)(p - k) * PH;
        int pi = (int)fp;
        if (pi >= PH) pi = PH - 1;
        float t = fp - pi, w[TAPS], l = 0, rr = 0;
        const float *k0 = kern[pi], *k1 = kern[pi + 1];
        for (int j = 0; j < TAPS; j++) w[j] = k0[j] + (k1[j] - k0[j]) * t;
        int64_t s0 = k - HALF + 1;
        const int16_t *q = span(S, s0);
        if (q)
            for (int j = 0; j < TAPS; j++) { l += w[j] * q[j * 2]; rr += w[j] * q[j * 2 + 1]; }
        else
            for (int j = 0; j < TAPS; j++) { l += w[j] * smp(S, s0 + j, 0); rr += w[j] * smp(S, s0 + j, 1); }
        float sc = q ? 1.0f / 32768 : 1.0f;       /* smp() is already scaled */
        out[i * 2] = l * sc; out[i * 2 + 1] = rr * sc;
        p += r;
    }
    if (inloop && p >= d->loop_e) p -= L;
    return p;
}

static double beat(const DjDeck *d, double pos) { return (pos / SR - d->grid0) * d->bpm / 60.0; }

static int waiting(const DjDeck *d) { return d->snap && d->snap_n == -2 && (d->playing || d->preview); }

#define SYN_STEPS 64                        /* 0.7.8: up to four A/B-style pages; presets use 32 */

/* 0.7.0: the 303-style synth. One mono voice: polyBLEP saw/square through a saturating 4-pole
   ladder, a decay-only amp/filter envelope, accent and slide, driven by a 16..64-step sequencer.
   Sync follows the master deck's tempo and starts on its next beat. All state is static: the audio
   thread never allocates or locks. */
typedef struct {
    double step_phase;                    /* 0..1 inside the current step */
    double step_frames;                   /* output frames in a step */
    double step_inc;                      /* steps per output frame */
    float phase, dt;                      /* oscillator phase, increment */
    float freq, target;                   /* Hz, glided together for a slide */
    float env, fenv, acc;                 /* amp envelope, filter envelope, accent */
    float acc_mem;                        /* accent capacitor memory: repeated accents climb */
    float env_k, fenv_k, acc_k, accmem_k, glide_k;  /* per-sample decay/glide coefficients */
    float flt[4], G;                      /* the ladder's four integrators */
    float gate_left;
    int gate, step, running, wait, was_play, live_note, beat_ok;
    double beatf;
    float peak;
} Syn;
static Syn syn;

static inline float syn_sat(float x) {
    if (x <= -1.0f) return -1.0f;
    if (x >= 1.0f) return 1.0f;
    return 1.5f * x - 0.5f * x * x * x;    /* soft clip, unity slope at 0, flat at ±1 */
}

static inline float syn_blep(float t, float dt) {
    if (t < dt) { t /= dt; return t + t - t * t - 1.0f; }
    if (t > 1.0f - dt) { t = (t - 1.0f) / dt; return t * t + t + t + 1.0f; }
    return 0.0f;
}

static float syn_hz(int note) {
    if (note < 12) note = 12;
    if (note > 108) note = 108;
    return 440.0f * powf(2.0f, (note - 69) / 12.0f);
}

static void syn_note(DjMix *m, Syn *s, int note, int accent, int slide) {
    float hz = syn_hz(note);
    s->target = hz;
    if (!slide || !s->gate) {
        s->env = 1.0f;                      /* the oscillator runs free: no phase reset, no click */
        s->fenv = 1.0f;
        s->freq = hz;
        s->gate = 1;
        s->gate_left = (float)s->step_frames * (m->syn_gate < 0.05f ? 0.05f : m->syn_gate);
    } else {
        s->gate = 1;                       /* slide: the envelope carries over, only the pitch glides */
        s->gate_left = (float)s->step_frames;
    }
    if (accent) {
        s->acc_mem = s->acc_mem + 0.35f > 1.6f ? 1.6f : s->acc_mem + 0.35f;
        s->acc = 1.0f + 0.25f * s->acc_mem;
    }
}

static void syn_step(DjMix *m, Syn *s, int i) {
    int len = m->syn_len;
    if (len < 1) len = 16;
    if (len > SYN_STEPS) len = SYN_STEPS;
    s->step = i % len;
    m->syn_cur = s->step;
    if (!m->syn_gate_s[s->step]) { s->gate = 0; return; }
    syn_note(m, s, m->syn_note[s->step], m->syn_acc[s->step] != 0, m->syn_slide_s[s->step] != 0);
    /* the next step slides: hold this note past the boundary so it has something to glide from */
    int next = (s->step + 1) % len;
    if (s->gate && m->syn_gate_s[next] && m->syn_slide_s[next])
        s->gate_left = (float)s->step_frames + 2.0f;
}

static void synth(DjMix *m, float *x, int n) {
    if (!m->syn_on || n <= 0) { m->syn_peak *= 0.8f; return; }
    Syn *s = &syn;
    /* tempo: the master deck's heard tempo while it plays, else the synth's own */
    DjDeck *md = &m->d[m->master & 1];
    int sync_ok = m->syn_sync && md->pcm && md->n > 0 && (md->playing || md->preview) && md->bpm > 0;
    double bpm = m->syn_bpm;
    if (sync_ok) {
        double rate = (1 + md->tempo / 100) * (1 + md->nudge + md->trim);   /* bend and phase trim too */
        bpm = md->bpm * rate;
    }
    if (!(bpm >= 20)) bpm = 120;
    if (bpm < 40) bpm = 40;
    if (bpm > 300) bpm = 300;
    s->step_frames = OSR * 60.0 / (bpm * 4.0);
    s->step_inc = 1.0 / s->step_frames;
    float dec = m->syn_decay < 0 ? 0 : m->syn_decay > 1 ? 1 : m->syn_decay;
    s->env_k = 1.0f - expf(-1.0f / (0.55f * OSR));             /* fixed VCA decay */
    float tau_f = 0.012f + 1.6f * powf(dec, 2.0f);
    s->fenv_k = 1.0f - expf(-1.0f / (tau_f * OSR));            /* Decay controls the filter */
    float tau_a = 0.02f + 0.18f * dec;
    s->acc_k = 1.0f - expf(-1.0f / (tau_a * OSR));
    s->accmem_k = 1.0f - expf(-1.0f / (0.35f * OSR));
    float sl = m->syn_slide < 0 ? 0 : m->syn_slide > 1 ? 1 : m->syn_slide;
    float tau_s = 0.022f + 0.10f * sl * sl;                    /* source-like 22 ms glide */
    s->glide_k = 1.0f - expf(-1.0f / (tau_s * OSR));

    /* transport: a new play starts on the next beat when synced to a playing master */
    int play = m->syn_play != 0;
    if (play && !s->was_play) {
        s->step = 0;
        s->step_phase = 0.0;
        s->gate = 0;
        s->env = 0;
        s->fenv = 0;
        s->acc = 0;
        s->acc_mem = 0;
        s->wait = sync_ok;
        s->running = 0;
        s->beat_ok = 0;
        m->syn_cur = -1;                       /* waiting for the master's beat: no step is sounding */
        if (!sync_ok) {
            s->running = 1;
            syn_step(m, s, 0);
        } else {
            double b = beat(md, md->pos), f = b - floor(b);
            s->beatf = f;
            s->beat_ok = 1;
            if (f < 0.02) {                    /* pressed on the beat: start now, not a beat later */
                s->wait = 0;
                s->running = 1;
                syn_step(m, s, 0);
            }
        }
    } else if (!play && s->was_play) {
        s->running = s->wait = 0;
        s->gate = 0;
        s->env = 0;
        s->fenv = 0;
        s->acc = 0;
        s->acc_mem = 0;
    }
    s->was_play = play;
    if (s->wait) {
        if (!sync_ok) {                      /* the master stopped: start at once */
            s->wait = 0;
            s->running = 1;
            s->step = 0;
            s->step_phase = 0.0;
            syn_step(m, s, 0);
        } else {
            double b = beat(md, md->pos), f = b - floor(b);
            if (s->beat_ok && f < s->beatf) {     /* the beat just wrapped */
                s->wait = 0;
                s->running = 1;
                s->step = 0;
                s->step_phase = 0.0;
                syn_step(m, s, 0);
            }
            s->beatf = f;
            s->beat_ok = 1;
        }
    }

    /* live keys take over the one voice while a key is held; a second key is legato */
    if (m->syn_live_on) {
        if (m->syn_live_note != s->live_note) {
            int legato = s->live_note >= 0;
            s->live_note = m->syn_live_note;
            syn_note(m, s, m->syn_live_note, m->syn_live_acc != 0, legato || m->syn_live_slide != 0);
            s->gate_left = 1e9f;               /* a lead sustains while the key is down */
        } else if (s->gate) {
            s->gate_left = 1e9f;
        }
    } else if (s->live_note >= 0) {
        s->live_note = -1;
        s->gate = 0;
    }

    float level = m->syn_level < 0 ? 0 : m->syn_level > 1 ? 1 : m->syn_level;
    float amp = 1.8f * level * level;          /* the 303 sits beside mastered tracks, not under them */
    if (amp <= 0) { m->syn_peak *= 0.8f; return; }
    float cutoff = m->syn_cutoff < 0 ? 0 : m->syn_cutoff > 1 ? 1 : m->syn_cutoff;
    float reso = m->syn_res < 0 ? 0 : m->syn_res > 1 ? 1 : m->syn_res;
    float envmod = m->syn_env < 0 ? 0 : m->syn_env > 1 ? 1 : m->syn_env;
    float accent = m->syn_accent < 0 ? 0 : m->syn_accent > 1 ? 1 : m->syn_accent;
    float k = 3.7f * reso;
    float peak = 0;
    for (int i = 0; i < n; i++) {
        if (s->running && !m->syn_live_on) {
            s->step_phase += s->step_inc;
            if (s->step_phase >= 1.0) {
                s->step_phase -= 1.0;
                syn_step(m, s, s->step + 1);
            }
        }
        if (s->gate && --s->gate_left <= 0) s->gate = 0;
        s->env -= s->env * s->env_k;
        s->fenv -= s->fenv * s->fenv_k;
        s->acc -= s->acc * s->acc_k;
        s->acc_mem -= s->acc_mem * s->accmem_k;
        /* cutoff: base + filter envelope + accent, exponential (the acid sweep) */
        if ((i & 7) == 0) {
            float oct = cutoff * 6.4f + s->fenv * envmod * 4.2f + s->acc * accent * 2.4f;
            float fc = 38.0f * exp2f(oct);
            if (fc > 12000.0f) fc = 12000.0f;
            if (fc < 20.0f) fc = 20.0f;
            float g = tanf((float)M_PI * fc / OSR);
            s->G = g / (1.0f + g);
        }
        s->freq += (s->target - s->freq) * s->glide_k;
        if (s->freq < 20.0f) s->freq = 20.0f;
        if (s->freq > 12000.0f) s->freq = 12000.0f;
        s->dt = s->freq / OSR;
        s->phase += s->dt;
        if (s->phase >= 1.0f) s->phase -= 1.0f;
        float osc;
        if (m->syn_wave) {
            osc = (s->phase < 0.5f ? 1.0f : -1.0f) + syn_blep(s->phase, s->dt) -
                  syn_blep(s->phase < 0.5f ? s->phase + 0.5f : s->phase - 0.5f, s->dt);
        } else {
            osc = 2.0f * s->phase - 1.0f - syn_blep(s->phase, s->dt);
        }
        float in = syn_sat(osc * 0.7f - k * s->flt[3]);
        for (int p = 0; p < 4; p++) {
            float v = (in - s->flt[p]) * s->G;
            float y = v + s->flt[p];
            s->flt[p] = y + v;
            in = y;
        }
        float y = syn_sat(in) * s->env * (1.0f + 0.35f * s->acc) * amp;
        y = syn_sat(y);                       /* a loud 303 soft-clips like the real one, never spikes the bus */
        x[i * 2] += y;
        x[i * 2 + 1] += y;
        if (y > peak) peak = y;
        if (-y > peak) peak = -y;
    }
    s->peak = peak;
    m->syn_peak = m->syn_peak * 0.8f > peak ? m->syn_peak * 0.8f : peak;
}

static void rates(DjMix *m, int n) {
    DjDeck *ms = &m->d[m->master];
    for (int i = 0; i < 2; i++) {
        DjDeck *d = &m->d[i];
        if (d->sync && i != m->master && ms->pcm && d->pcm) {
            double base = ms->bpm * (1 + ms->tempo / 100) * d->sync_mult / d->bpm;
            d->tempo = (base - 1) * 100;
            d->rate_now = base;
            if ((d->playing || d->preview) && ms->playing) {
                double bl = SR * 60 / d->bpm;
                double p = d->jump_req ? d->jump : d->pos;     /* a pending jump (to the cue) is where it plays from */
                double e = beat(d, p) - beat(ms, ms->pos) * d->sync_mult + 0.5;
                e = e - floor(e) - 0.5;
                if (d->snap && d->snap_n == -2) {
                    /* 0.3.54: the cue stays exact: wait (silent) until the master's beat reaches the cue's
                       phase, then start up to one block before it, in phase (or at once if just past: grace_ms) */
                    double rm = ms->rate_now * (1 + ms->nudge + ms->trim) * (SR / OSR);
                    double db = n * rm * ms->bpm / (SR * 60) * d->sync_mult;
                    /* 0.3.56: pressed up to grace_ms late (the speaker's lag: the beat was heard late), so
                       play now from that far past the cue, in phase, instead of waiting a beat */
                    double g = m->grace_ms * 0.001 * ms->rate_now * (1 + ms->nudge + ms->trim) * ms->bpm / 60 * d->sync_mult;
                    if ((e >= 0 && e < db) || (e < 0 && e >= -g)) {
                        d->jump = p - e * bl; d->jump_req = 1;
                        d->snap = 0; d->snap_n = 0; d->trim = 0; d->ofs = 0;
                    }
                } else if (d->snap && d->snap_n == -1) {
                    d->ofs = e; d->trim = 0;          /* 0.3.54: Quantize off: play from the cue, keep its phase */
                    d->snap = 0; d->snap_n = 0;
                } else if (d->snap) {
                    if (d->snap_n > 1) {
                        double q = d->snap_n, x = beat(d, p) - beat(ms, ms->pos) * d->sync_mult;
                        e = x - floor(x / q + 0.5) * q;
                    }
                    d->jump = p - e * bl; d->jump_req = 1;
                    d->snap = 0; d->snap_n = 0; d->trim = 0; d->ofs = 0;
                } else if (d->nudge != 0) {
                    d->trim = 0; d->ofs = e;            /* the user is moving the phase: keep it */
                } else {
                    if (d->loop_on && !d->jump_req) {
                        /* 0.8.59: in a loop the position jumps back every pass (part of a beat in a short loop),
                           so its phase is not the track's: lock the shadow, where the track would be, instead.
                           Before, a 1/2 .. 1/8 loop read as a phase error and trim pulled the deck off the beat */
                        double es = beat(d, d->spos) - beat(ms, ms->pos) * d->sync_mult + 0.5;
                        e = es - floor(es) - 0.5;
                    }
                    double err = e - d->ofs + 0.5;
                    err = err - floor(err) - 0.5;
                    double te = err * 60 / (d->bpm * base), t = -te / 0.6;
                    if (t > 0.01) t = 0.01;
                    if (t < -0.01) t = -0.01;
                    d->trim = 0.7 * d->trim + 0.3 * t;
                }
            } else {
                d->trim = 0;
                if (d->snap_n < 0) { d->snap = 0; d->snap_n = 0; }  /* no master playing: start at once */
            }
        } else {
            d->rate_now = 1 + d->tempo / 100;
            d->trim = 0;
            d->snap = 0; d->snap_n = 0;
            d->ofs = 0;
        }
    }
}

static void filter_coefs(Dsp *s, float filt) {
    if (filt == s->ft_key) return;
    s->ft_key = filt;
    float x = fabsf(filt);
    if (x <= 0.02f) { s->ft_on = 0; return; }
    x = (x - 0.02f) / 0.98f;
    int hp = filt > 0;
    double fc = hp ? 25 * pow(9000.0 / 25, x) : 18000 * pow(70.0 / 18000, x);
    if (!s->ft_on) memset(s->ft, 0, sizeof s->ft);
    s->ft_on = 1;
    s->ft_c[0] = biquad(hp, fc, 0.541);
    s->ft_c[1] = biquad(hp, fc, 1.307 + 2.2 * x);       /* resonance grows with the sweep */
}

/* 0.3.135: per-deck effects. Everything is fixed size; off and faded out means not run at all */
static float zoff[MAXN], zback[MAXN], zgain[MAXN], zmix[MAXN], bufZ[MAXN * 2];

static void fx_reset(Fx *f, int type) {
    memset(f, 0, sizeof *f);
    f->type = type; f->idle = 0.8f; f->sp = 1;
    f->par = type >= 0 && type <= FX_LAST ? fx_def[type] : 0.5f; f->seed = 22222;
}

static int fx_tail(int t) {                     /* 0.3.185: rings out when switched off */
    return t == FX_ECHO || t == FX_DELAY || t == FX_DUB || t == FX_SPIRAL || t == FX_REVERB ||
           (t >= FX_HPECHO && t <= FX_REVDLY) || t == FX_SPACE || (t >= FX_RVUP && t <= FX_SPDN) || t == FX_MT;
}

/* the controls, once per block of a sounding deck: switching, sweep, return, self-movement */
static void fx_ctl(DjDeck *d, Fx *f, int n) {
    int want = d->fx >= FX_JET && d->fx <= FX_LAST ? d->fx : 0;
    if (want != f->type && f->m <= 0) {
        if (fx_tail(f->type) && !want && f->ee > 1e-4f && f->tl < 4) f->tl += n / (float)OSR;  /* rings out */
        else fx_reset(f, want);
    }
    float to = f->type && want == f->type ? 1.0f : 0.0f;
    if ((f->type == FX_JET || f->type == FX_ENIGMA) && f->age < JBUF / 2) to = 0;     /* fill the delay line first */
    if (f->age < JBUF) f->age += n;
    f->m0 = f->m;
    f->m = glide(f->m, to, n / FX_XF);
    float dt = n / (float)OSR;
    int dir = want != f->type ? 0 : d->fx_dir > 0 ? 1 : d->fx_dir < 0 ? -1 : 0;
    f->a0 = f->amt;
    if (d->fx_k_on) {               /* 0.3.185: a controller knob: its volume from the bottom; SHIFT: its control */
        float u = d->fx_k < 0 ? 0 : d->fx_k > 1 ? 1 : d->fx_k;
        float p = !d->fx_p_on ? (f->type <= FX_LAST ? fx_def[f->type] : 0.5f) : d->fx_p < 0 ? 0 : d->fx_p > 1 ? 1 : d->fx_p;
        int sw = f->type == FX_JET || f->type == FX_PHASER || f->type == FX_ENIGMA;     /* these sweep by themselves */
        f->amt = glide(f->amt, u, dt * 8);
        f->par = glide(f->par, p, dt * 4);
        f->pos = f->type == FX_ZIP ? f->amt * (2 * f->par - 1) : sw ? 0 : 2 * f->par - 1;
        f->aut = glide(f->aut, sw ? 1 : 0, dt * 8);
        f->kn = 1;
        f->idle = 0;
    } else if (dir) {
        f->pos = glide(f->pos, (float)dir, dt * 1.4f);      /* full sweep in 0.7 s */
        f->aut = glide(f->aut, 0, dt * 8);
        f->idle = 0;
    } else {
        f->pos *= expf(-dt / 0.35f);                        /* let go: eases back, as on the CDJ-100S */
        f->idle += dt;
        if (f->idle > 1) f->aut = glide(f->aut, 1, dt / 1.5f);
    }
    if (!d->fx_k_on) { f->amt = glide(f->amt, 1, dt * 8); f->kn = 0; }    /* the keys: full depth */
    float hz = f->type == FX_ZIP ? 0.5f : d->bpm > 0 ? (float)(d->bpm * (1 + d->tempo / 100) / 480) : 0.25f;
    f->ph += dt * hz;                                       /* JET / WAH: one cycle in 2 bars */
    f->ph -= floorf(f->ph);
    d->fx_pos = f->pos;
}

/* ZIP: this block's read offsets and levels. The deck's pos runs on as always; only the head that is heard
   moves away from it (speed 1 + pos: 0 = a stopped record, 2 = an octave up) and comes back */
static void zip_plan(Fx *f, int dir, double r, int n) {
    float to = 1 + f->pos;
    if (!f->zx && !dir && fabsf(f->pos) < 0.05f && fabsf(f->sp - 1) < 0.08f && fabs(f->zo) > 600) f->zx = 1;
    float w0 = f->wob, w1 = ZWOB * f->aut * sinf(f->ph * (float)(2 * M_PI));
    f->wob = w1;
    for (int i = 0; i < n; i++) {
        f->sp += (to - f->sp) * 0.002f;
        float w = w0 + (w1 - w0) * i / n;
        zmix[i] = 0; zback[i] = w;
        if (f->zx) {                                        /* a long way off: crossfade back, no chirp */
            zmix[i] = (float)f->zx / ZXF;
            if (++f->zx > ZXF) { f->zx = 0; f->zo = 0; zmix[i] = 0; }
        } else {
            double dz = (f->sp - 1) * r;
            if ((dz < 0 && f->zo < 0) || (dz > 0 && f->zo > 0)) {
                double k = (ZMAX - fabs(f->zo)) / (0.2 * ZMAX);
                dz *= k > 1 ? 1 : k < 0 ? 0 : k;
            }
            f->zo += dz;
            if (!dir && fabsf(f->pos) < 0.05f) {            /* the last few ms: bled off inaudibly */
                double b = 0.006 * r;
                f->zo = f->zo > b ? f->zo - b : f->zo < -b ? f->zo + b : 0;
            }
        }
        zoff[i] = (float)f->zo + w;
        float g = f->sp / 0.15f;
        zgain[i] = g > 1 ? 1 : g < 0 ? 0 : g;               /* a nearly stopped record is silent */
    }
}

static double zvoice(const DjDeck *d, const Src *S, double p, double r, int n, float *out, const float *off) {
    int inloop = d->loop_on && p >= d->loop_s - 1 && p < d->loop_e;
    double L = d->loop_e - d->loop_s;
    for (int i = 0; i < n; i++) {
        if (inloop && p >= d->loop_e) p -= L;
        double q = p + off[i];
        if (inloop && L > 1 && (q >= d->loop_e || q < d->loop_s - 1)) {
            q = fmod(q - d->loop_s, L);
            q += d->loop_s + (q < 0 ? L : 0);
        }
        voice(d, S, q, r, 1, out + i * 2);
        out[i * 2] *= zgain[i]; out[i * 2 + 1] *= zgain[i];
        p += r;
    }
    if (inloop && p >= d->loop_e) p -= L;
    return p;
}

/* voice(), or ZIP's moved read head */
static double deck_voice(const DjDeck *d, const Src *S, const Fx *f, double p, double r, int n, float *out) {
    int tp = f->type == FX_BRAKE || f->type == FX_BACKSPIN;     /* 0.3.187: the knob's volume too */
    if (f->type != FX_ZIP && !tp) return voice(d, S, p, r, n, out);
    float a0 = tp ? f->a0 : 1, a1 = tp ? f->amt : 1;
    double p1 = zvoice(d, S, p, r, n, out, zoff);
    int back = 0;
    for (int i = 0; i < n; i++) back |= zmix[i] > 0;
    if (back) {
        zvoice(d, S, p, r, n, bufZ, zback);
        for (int i = 0; i < n * 2; i++) out[i] += (bufZ[i] - out[i]) * zmix[i / 2];
    }
    if (f->m0 * a0 < 1 || f->m * a1 < 1) {                  /* switching on or off */
        voice(d, S, p, r, n, bufZ);
        for (int i = 0; i < n * 2; i++) {
            float m = (f->m0 + (f->m - f->m0) * (i / 2) / n) * (a0 + (a1 - a0) * (i / 2) / n);
            out[i] = bufZ[i] + (out[i] - bufZ[i]) * m;
        }
    }
    return p1;
}

/* JET: a 0.1..3 ms delay mixed back in, with some feedback (forward: longer) */
static void jet(DjDeck *d, Fx *f, float *x, int n) {
    float c = f->pos + (f->kn ? 1.0f : 0.5f) * f->aut * sinf(f->ph * (float)(2 * M_PI));
    float fb = f->kn ? 0.15f + 0.45f * f->par : 0.45f;
    c = c > 1 ? 1 : c < -1 ? -1 : c;
    d->fx_pos = c;
    float d1 = (c >= 0 ? 1.0f + 2.0f * c : 1.0f + 0.9f * c) * (float)(OSR / 1000);
    float d0 = f->jd > 0 ? f->jd : d1;
    f->jd = d1;
    int w = f->jw;
    for (int i = 0; i < n; i++) {
        float at = w + JBUF - (d0 + (d1 - d0) * i / n), m = f->m0 + (f->m - f->m0) * i / n;
        int k = (int)at;
        float t = at - k;
        for (int ch = 0; ch < 2; ch++) {
            float a = f->jbuf[k & (JBUF - 1)][ch], b = f->jbuf[(k + 1) & (JBUF - 1)][ch];
            float dd = a + (b - a) * t, v = x[i * 2 + ch];
            f->jbuf[w][ch] = v + fb * dd + 1e-20f;
            x[i * 2 + ch] = v + (0.3f * dd - 0.25f * v) * m;
        }
        w = (w + 1) & (JBUF - 1);
    }
    f->jw = w;
}

/* WAH: resonant (Q 2.5) state-variable filters: back = low-pass down to 150 Hz, forward = high-pass up to 4 kHz */
static void wah(DjDeck *d, Fx *f, float *x, int n, float damp, float og) {
    float c = f->pos + 0.45f * f->aut * sinf(f->ph * (float)(2 * M_PI));
    c = c > 1 ? 1 : c < -1 ? -1 : c;
    d->fx_pos = c;
    for (int i = 0; i < n; i += 32) {
        int len = n - i < 32 ? n - i : 32;
        f->wc += (c - f->wc) * (1 - expf(-len / (0.006f * (float)OSR)));
        float a1[2], a2[2], a3[2], w0[2], dw[2];
        for (int s = 0; s < 2; s++) {
            float u = s ? f->wc : -f->wc;
            if (u < 0) u = 0;
            float fc = s ? 20.0f * powf(200.0f, u) : 18000.0f * powf(150.0f / 18000, u);
            float g = tanf((float)(M_PI / OSR) * fc);
            a1[s] = 1 / (1 + g * (g + damp)); a2[s] = g * a1[s]; a3[s] = g * a2[s];
            float to = u / 0.15f > 1 ? 1 : u / 0.15f;
            w0[s] = f->ww[s]; dw[s] = (to - w0[s]) / len; f->ww[s] = to;
        }
        for (int j = 0; j < len; j++) {
            float m = f->m0 + (f->m - f->m0) * (i + j) / n;
            for (int ch = 0; ch < 2; ch++) {
                float v = x[(i + j) * 2 + ch], y = v;
                for (int s = 0; s < 2; s++) {
                    float *z = f->wz[s][ch], in = y + 1e-20f;
                    float v3 = in - z[1], v1 = a1[s] * z[0] + a2[s] * v3, v2 = z[1] + a2[s] * z[0] + a3[s] * v3;
                    z[0] = 2 * v1 - z[0]; z[1] = 2 * v2 - z[1];
                    float o = s ? in - damp * v1 - v2 : v2;
                    y += (og * o - y) * (w0[s] + dw[s] * j);
                }
                x[(i + j) * 2 + ch] = v + (y - v) * m;
            }
        }
    }
}

/* 0.3.183: five more effects (the controller's FX buttons). ECHO and ROLL share one buffer a deck */
#define LBUF 65536                              /* 1.36 s */
static float lbuf[2][LBUF][2];

static float beat_fr(const DjDeck *d) {         /* one beat, output frames */
    double b = d->bpm > 0 ? d->bpm * (1 + d->tempo / 100) : 120;
    return (float)(OSR * 60 / (b > 30 ? b : 30));
}

static float lfo(const Fx *f, float c, float depth) {
    c += depth * f->aut * sinf(f->ph * (float)(2 * M_PI));
    return c > 1 ? 1 : c < -1 ? -1 : c;
}

/* ECHO: 3/4 beat; the knob sets the feedback (back: a repeat or two, forward: a long tail). Off: it rings out */
static void echo(DjDeck *d, Fx *f, int k, float *x, int n) {
    float (*b)[2] = lbuf[k & 1];
    if (!f->lr) { memset(b, 0, sizeof lbuf[0]); f->lr = 1; f->lw = 0; f->el = 0; }
    float want = beat_fr(d) * 0.75f, c = f->pos, fb = 0.45f + 0.3f * c, pk = 0;
    if (want > LBUF - 2) want = LBUF - 2;
    if (f->el <= 0) f->el = want;
    d->fx_pos = c;
    int w = f->lw;
    for (int i = 0; i < n; i++) {
        f->el += (want - f->el) * 0.0005f;
        float at = w + LBUF - f->el, m = f->m0 + (f->m - f->m0) * i / n;
        int j = (int)at;
        float t = at - j;
        for (int ch = 0; ch < 2; ch++) {
            float a = b[j & (LBUF - 1)][ch], e = a + (b[(j + 1) & (LBUF - 1)][ch] - a) * t, v = x[i * 2 + ch];
            b[w][ch] = 0.6f * v * m + fb * e + 1e-20f;
            x[i * 2 + ch] = v + 0.6f * e;
            if (fabsf(e) > pk) pk = fabsf(e);
        }
        w = (w + 1) & (LBUF - 1);
    }
    f->lw = w;
    f->ee = pk;
}

/* CRUSH: fewer bits and a lower sample rate; back: light, forward: 3 bits held 24 frames */
static void crush(DjDeck *d, Fx *f, float *x, int n) {
    float c = lfo(f, f->pos, 0.4f), u = (c + 1) / 2;
    d->fx_pos = c;
    float q = powf(2, 10 - 7 * u);
    int hold = 2 + (int)(u * u * 22);
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n;
        if (f->hc <= 0) {
            f->hc = hold;
            for (int ch = 0; ch < 2; ch++) f->hv[ch] = roundf(x[i * 2 + ch] * q) / q;
        }
        f->hc--;
        for (int ch = 0; ch < 2; ch++) {
            float v = x[i * 2 + ch];
            x[i * 2 + ch] = v + (f->hv[ch] - v) * m;
        }
    }
}

/* TRANS: cuts the sound on the beat grid; back: 1/2 beat, then 1/4, 1/8, forward: 1/16 */
static void trans(DjDeck *d, Fx *f, float *x, int n) {
    static const float per[4] = { 2, 4, 8, 16 };
    float c = f->pos;
    d->fx_pos = c;
    float g = per[(int)((c + 1) / 2 * 3.999f)];
    double db = 1.0 / beat_fr(d), b = d->bpm > 0 ? beat(d, d->pos) : f->tb;
    for (int i = 0; i < n; i++) {
        double ph = (b + i * db) * g;
        float to = ph - floor(ph) < 0.5 ? 1.0f : 0.05f, m = f->m0 + (f->m - f->m0) * i / n;
        f->tg += (to - f->tg) * 0.01f;                  /* ~2 ms edges */
        for (int ch = 0; ch < 2; ch++) {
            float v = x[i * 2 + ch];
            x[i * 2 + ch] = v + (v * f->tg - v) * m;
        }
    }
    f->tb = b + n * db;
}

/* PHASER: four all-pass stages swept 200 Hz..2 kHz, some feedback */
static void phaser(DjDeck *d, Fx *f, float *x, int n) {
    float c = lfo(f, f->pos, 0.6f);
    d->fx_pos = c;
    for (int i = 0; i < n; i += 32) {
        int len = n - i < 32 ? n - i : 32;
        f->wc += (c - f->wc) * (1 - expf(-len / (0.006f * (float)OSR)));
        float t = tanf((float)(M_PI / OSR) * 200.0f * powf(10, (f->wc + 1) / 2)), a = (t - 1) / (t + 1);
        for (int j = 0; j < len; j++) {
            float m = f->m0 + (f->m - f->m0) * (i + j) / n;
            for (int ch = 0; ch < 2; ch++) {
                float v = x[(i + j) * 2 + ch], in = v + (f->kn ? 0.1f + 0.7f * f->par : 0.5f) * f->pfb[ch];
                for (int s = 0; s < 4; s++) {
                    float o = a * in + f->pz[ch][s];
                    f->pz[ch][s] = in - a * o + 1e-20f;
                    in = o;
                }
                f->pfb[ch] = in;
                x[(i + j) * 2 + ch] = v + (0.5f * (v + in) - v) * m;
            }
        }
    }
}

/* ALIEN: ring modulation, a sci-fi voice; the carrier (60 Hz..1.9 kHz) warbles a little around the knob */
static void alien(DjDeck *d, Fx *f, float *x, int n) {
    float c = f->pos + 0.15f * sinf(f->ph * (float)(4 * M_PI));
    c = c > 1 ? 1 : c < -1 ? -1 : c;
    d->fx_pos = f->pos;
    float w = (float)(2 * M_PI) * 60.0f * powf(32, (c + 1) / 2) / (float)OSR;
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n, cr = sinf(f->rph);
        f->rph += w;
        if (f->rph > (float)(2 * M_PI)) f->rph -= (float)(2 * M_PI);
        for (int ch = 0; ch < 2; ch++) {
            float v = x[i * 2 + ch];
            x[i * 2 + ch] = v + (v * cr - v) * m;
        }
    }
}

/* 0.3.185 DELAY: 1/4, 1/2, 3/4, 1 or 2 beats, a few repeats. DUB ECHO: 3/4 beat, darker each time; the
   control sets the feedback. SPIRAL: 1/16..1/2 beat, a long build-up. Off: they ring out */
static void delay(DjDeck *d, Fx *f, int k, float *x, int n) {
    static const float dl[5] = { 0.25f, 0.5f, 0.75f, 1, 2 }, sp[4] = { 1.0f / 16, 1.0f / 8, 0.25f, 0.5f };
    float (*b)[2] = lbuf[k & 1];
    if (!f->lr) { memset(b, 0, sizeof lbuf[0]); f->lr = 1; f->lw = 0; f->el = 0; }
    float c = f->pos, u = (c + 1) / 2, want, fb, lc = 0, og = 0.6f;
    d->fx_pos = c;
    if (f->type == FX_DELAY) { want = beat_fr(d) * dl[(int)(u * 4.999f)]; fb = 0.35f; }
    else if (f->type == FX_DUB) { want = beat_fr(d) * 0.75f; fb = 0.5f + 0.42f * u; lc = 0.25f; }
    else { want = beat_fr(d) * sp[(int)(u * 3.999f)]; fb = 0.72f; og = 0.4f; }
    if (want > LBUF - 2) want = LBUF - 2;
    if (f->el <= 0) f->el = want;
    float pk = 0;
    int w = f->lw;
    for (int i = 0; i < n; i++) {
        f->el += (want - f->el) * 0.0005f;
        float at = w + LBUF - f->el, m = f->m0 + (f->m - f->m0) * i / n;
        int j = (int)at;
        float t = at - j;
        for (int ch = 0; ch < 2; ch++) {
            float a = b[j & (LBUF - 1)][ch], e = a + (b[(j + 1) & (LBUF - 1)][ch] - a) * t, v = x[i * 2 + ch];
            float r = fb * e;
            if (lc > 0) { f->lp[ch] += (r - f->lp[ch]) * lc; r = tanhf(f->lp[ch]); }
            b[w][ch] = 0.6f * v * m + r + 1e-20f;
            x[i * 2 + ch] = v + og * e;
            if (fabsf(e) > pk) pk = fabsf(e);
        }
        w = (w + 1) & (LBUF - 1);
    }
    f->lw = w;
    f->ee = pk;
}

/* REVERB: four combs and two all-passes a channel (Freeverb's); the control sets the room size */
static const int rv_cl[4] = { 1116, 1188, 1277, 1356 }, rv_al[2] = { 556, 441 };
static float rv_c[2][2][4][1400], rv_a[2][2][2][600], rv_s[2][2][4];
static int rv_ci[2][2][4], rv_ai[2][2][2];
static void reverb(Fx *f, int k, float *x, int n) {
    k &= 1;
    if (!f->lr) {
        memset(rv_c[k], 0, sizeof rv_c[k]); memset(rv_a[k], 0, sizeof rv_a[k]); memset(rv_s[k], 0, sizeof rv_s[k]);
        memset(rv_ci[k], 0, sizeof rv_ci[k]); memset(rv_ai[k], 0, sizeof rv_ai[k]); f->lr = 1;
    }
    float u = (f->pos + 1) / 2, fb = 0.7f + 0.26f * u, damp = 0.3f, pk = 0;
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n;
        for (int ch = 0; ch < 2; ch++) {
            float v = x[i * 2 + ch], in = v * m * 0.03f, o = 0;
            for (int j = 0; j < 4; j++) {
                int len = rv_cl[j] + 23 * ch, *p = &rv_ci[k][ch][j];
                float y = rv_c[k][ch][j][*p];
                rv_s[k][ch][j] = y * (1 - damp) + rv_s[k][ch][j] * damp;
                rv_c[k][ch][j][*p] = in + rv_s[k][ch][j] * fb + 1e-20f;
                if (++*p >= len) *p = 0;
                o += y;
            }
            for (int j = 0; j < 2; j++) {
                int len = rv_al[j] + 23 * ch, *p = &rv_ai[k][ch][j];
                float bo = rv_a[k][ch][j][*p];
                rv_a[k][ch][j][*p] = o + bo * 0.5f + 1e-20f;
                if (++*p >= len) *p = 0;
                o = bo - o;
            }
            x[i * 2 + ch] = v + 2.5f * o;
            if (fabsf(o) > pk) pk = fabsf(o);
        }
    }
    f->ee = pk;
}

/* FLANGER: 0.5..5 ms swept on the beat, feedback 0.6; the control sets the cycle: 1, 2, 4, 8 or 16 beats */
static void flanger(DjDeck *d, Fx *f, float *x, int n) {
    static const float cyc[5] = { 1, 2, 4, 8, 16 };
    float c = f->pos, u = (c + 1) / 2;
    d->fx_pos = c;
    f->rph += n / (beat_fr(d) * cyc[(int)(u * 4.999f)]);
    f->rph -= floorf(f->rph);
    float l = 0.5f - 0.5f * cosf(f->rph * (float)(2 * M_PI));
    float d1 = (0.5f + 4.5f * l) * (float)(OSR / 1000), d0 = f->jd > 0 ? f->jd : d1;
    f->jd = d1;
    int w = f->jw;
    for (int i = 0; i < n; i++) {
        float at = w + JBUF - (d0 + (d1 - d0) * i / n), m = f->m0 + (f->m - f->m0) * i / n;
        int j = (int)at;
        float t = at - j;
        for (int ch = 0; ch < 2; ch++) {
            float a = f->jbuf[j & (JBUF - 1)][ch], dd = a + (f->jbuf[(j + 1) & (JBUF - 1)][ch] - a) * t, v = x[i * 2 + ch];
            f->jbuf[w][ch] = v + 0.6f * dd + 1e-20f;
            x[i * 2 + ch] = v + (0.5f * dd - 0.4f * v) * m;
        }
        w = (w + 1) & (JBUF - 1);
    }
    f->jw = w;
}

/* NOISE: white noise through a band-pass (200 Hz..10 kHz, the control) added to the sound */
static void noise(Fx *f, float *x, int n) {
    float u = (f->pos + 1) / 2, g = tanf((float)(M_PI / OSR) * 200.0f * powf(50, u)), q = 0.7f;
    float a1 = 1 / (1 + g * (g + q)), a2 = g * a1, a3 = g * a2;
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n;
        for (int ch = 0; ch < 2; ch++) {
            f->seed = f->seed * 1664525u + 1013904223u;
            float in = ((int32_t)f->seed) * (1.0f / 2147483648.0f), *z = f->nz[ch];
            float v3 = in - z[1], v1 = a1 * z[0] + a2 * v3, v2 = z[1] + a2 * z[0] + a3 * v3;
            z[0] = 2 * v1 - z[0]; z[1] = 2 * v2 - z[1];
            x[i * 2 + ch] += 0.6f * v1 * m;
        }
    }
}

/* PITCH: two read heads crossfading over 2048 frames; the control: -1..+1 octave (default +6 semitones) */
static void pitch(Fx *f, int k, float *x, int n) {
    const float W = 2048;
    float (*b)[2] = lbuf[k & 1];
    if (!f->lr) { memset(b, 0, sizeof lbuf[0]); f->lr = 1; f->lw = 0; f->el = 0; }
    float r = powf(2, f->pos);
    int w = f->lw;
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n;
        f->el += 1 - r;
        if (f->el < 0) f->el += W; else if (f->el >= W) f->el -= W;
        float p2 = f->el + W / 2 >= W ? f->el - W / 2 : f->el + W / 2;
        float g1 = 1 - fabsf(2 * f->el / W - 1), g2 = 1 - g1;
        for (int ch = 0; ch < 2; ch++) b[w][ch] = x[i * 2 + ch];
        for (int ch = 0; ch < 2; ch++) {
            float y = 0;
            for (int h = 0; h < 2; h++) {
                float at = w + LBUF - 4 - (h ? p2 : f->el);
                int j = (int)at;
                float t = at - j, a = b[j & (LBUF - 1)][ch];
                y += (a + (b[(j + 1) & (LBUF - 1)][ch] - a) * t) * (h ? g2 : g1);
            }
            float v = x[i * 2 + ch];
            x[i * 2 + ch] = v + (y - v) * m;
        }
        w = (w + 1) & (LBUF - 1);
    }
    f->lw = w;
}

/* ROBOT: a ringing comb tuned to 100..800 Hz (the control), a metal voice */
static void robot(Fx *f, float *x, int n) {
    float D = (float)OSR / (100.0f * powf(8, (f->pos + 1) / 2));
    int w = f->jw;
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n, at = w + JBUF - D;
        int j = (int)at;
        float t = at - j;
        for (int ch = 0; ch < 2; ch++) {
            float a = f->jbuf[j & (JBUF - 1)][ch], dd = a + (f->jbuf[(j + 1) & (JBUF - 1)][ch] - a) * t, v = x[i * 2 + ch];
            float z = v + 0.85f * dd;
            f->jbuf[w][ch] = z + 1e-20f;
            x[i * 2 + ch] = v + (0.4f * z - v) * m;
        }
        w = (w + 1) & (JBUF - 1);
    }
    f->jw = w;
}

/* ROLL: repeats the bit from the moment it went on; back: 1/16 beat, 1/8, 1/4, 1/2, forward: 1 beat */
static void roll(DjDeck *d, Fx *f, int k, float *x, int n) {
    static const float part[5] = { 1.0f / 16, 1.0f / 8, 0.25f, 0.5f, 1 };
    float (*b)[2] = lbuf[k & 1];
    int rev = f->type == FX_REVROLL;                        /* 0.3.187 */
    if (f->kn && f->amt < 0.01f) f->lr = 0;                 /* the knob down: from the top again */
    if (!f->lr) { f->lr = 1; f->lw = 0; f->rp = 0; f->hc = 0; }
    float c = f->pos;
    d->fx_pos = c;
    int L = (int)(beat_fr(d) * part[(int)((c + 1) / 2 * 4.999f)]);
    if (L > LBUF - 1) L = LBUF - 1;
    if (L < 256) L = 256;
    if (f->rp >= L) f->rp = 0;
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n;
        if (f->lw < LBUF) { b[f->lw][0] = x[i * 2]; b[f->lw][1] = x[i * 2 + 1]; f->lw++; }
        int r = f->rp, rr = rev && f->hc ? L - 1 - r : r;
        float a = r < 96 ? r / 96.0f : L - r < 96 ? (L - r) / 96.0f : 1;
        for (int ch = 0; ch < 2; ch++) {
            float v = x[i * 2 + ch];
            x[i * 2 + ch] = v + (b[rr][ch] * a - v) * m;
        }
        if (r + 1 >= L) { f->rp = 0; f->hc = 1; } else f->rp = r + 1;
    }
}

/* ---- 0.3.187: 32 more effects ---- */

static float lget(float (*b)[2], float at, int ch) {    /* lbuf, read between frames */
    int j = (int)at;
    float t = at - j, a = b[j & (LBUF - 1)][ch];
    return a + (b[(j + 1) & (LBUF - 1)][ch] - a) * t;
}

/* a pitch shifter, a deck: two heads crossfading over W frames (W <= PBUF - 8); io is one stereo frame */
#define PBUF 4096
static float pbuf[2][PBUF][2];
static void shift1(Fx *f, int k, float r, float W, float *io) {
    float (*b)[2] = pbuf[k & 1];
    int w = f->pw;
    b[w][0] = io[0]; b[w][1] = io[1];
    f->pe += 1 - r;
    if (f->pe < 0) f->pe += W; else if (f->pe >= W) f->pe -= W;
    float p2 = f->pe + W / 2 >= W ? f->pe - W / 2 : f->pe + W / 2;
    float g1 = 1 - fabsf(2 * f->pe / W - 1), g2 = 1 - g1;
    for (int ch = 0; ch < 2; ch++) {
        float y = 0;
        for (int h = 0; h < 2; h++) {
            float at = w + PBUF - 4 - (h ? p2 : f->pe);
            int j = (int)at;
            float t = at - j, a = b[j & (PBUF - 1)][ch];
            y += (a + (b[(j + 1) & (PBUF - 1)][ch] - a) * t) * (h ? g2 : g1);
        }
        io[ch] = y;
    }
    f->pw = (w + 1) & (PBUF - 1);
}

static int fx_once(int t) {                     /* start again from the top each time (and on the knob going up) */
    return t == FX_ZIP || t == FX_ROLL || t == FX_BRAKE || t == FX_BACKSPIN || t == FX_REVROLL ||
           t == FX_SLICER || t == FX_RISER;
}

/* BRAKE: the record slows to a stop (0.3..3 s, the control). BACKSPIN: it is thrown back and runs down
   (the control: how long). Both move only the head that is heard, as ZIP: the deck plays on underneath */
static void tape_plan(Fx *f, double r, int n) {
    if (f->kn && f->amt < 0.01f) { f->tt = 0; f->zo = 0; f->sp = 1; }     /* the knob down: ready again */
    float u = (f->pos + 1) / 2, dt = 1.0f / (float)OSR;
    float T = 0.3f * powf(10, u), tau = 0.05f + 0.15f * u;
    for (int i = 0; i < n; i++) {
        float t = f->tt += dt;
        if (f->type == FX_BRAKE) f->sp = t < T ? 1 - t / T : 0;
        else f->sp = t < 0.06f ? 1 - 4 * t / 0.06f : -3 * expf(-(t - 0.06f) / tau);
        f->zo += (f->sp - 1) * r;
        if (f->zo < -1.7 * SR) f->zo = -1.7 * SR;          /* the ring keeps 2 s behind pos */
        zoff[i] = (float)f->zo; zmix[i] = 0;
        float g = fabsf(f->sp) / 0.15f;
        zgain[i] = g > 1 ? 1 : g;
    }
}

/* the echo family: one loop a deck in lbuf; what each repeat goes through makes the effect.
   HPF / LPF ECHO: a filter in the loop (the control: cutoff). CRUSH ECHO: fewer bits each time. PING PONG:
   left, right, left (1/4..1 beat). TAPE ECHO: wow, darker, saturating (feedback). UP / DOWN ECHO: each repeat
   1..12 semitones higher / lower. MT DELAY: taps at 1/4, 1/2, 3/4 and 1 beat (feedback). SPIRAL UP / DOWN:
   SPIRAL with each repeat 2 semitones higher / lower. Off: they ring out */
static void echo2(DjDeck *d, Fx *f, int k, float *x, int n) {
    static const float pt[4] = { 0.25f, 0.5f, 0.75f, 1 }, sp[4] = { 1.0f / 16, 1.0f / 8, 0.25f, 0.5f };
    float (*b)[2] = lbuf[k & 1];
    int t = f->type;
    if (!f->lr) {
        memset(b, 0, sizeof lbuf[0]); memset(pbuf[k & 1], 0, sizeof pbuf[0]);
        f->lr = 1; f->lw = 0; f->el = 0; f->pw = 0; f->pe = 0;
    }
    float c = f->pos, u = (c + 1) / 2, bf = beat_fr(d), want = bf * 0.75f, fb = 0.6f, og = 0.6f;
    float hc = 0, lc = 0, q = 0, sr = 1, W = 2048;
    int pp = 0, mt = 0, tape = 0, hold = 0;
    d->fx_pos = c;
    if (t == FX_HPECHO) hc = 1 - expf(-2 * (float)M_PI * 100 * powf(40, u) / (float)OSR);
    else if (t == FX_LPECHO) lc = 1 - expf(-2 * (float)M_PI * 8000 * powf(300.0f / 8000, u) / (float)OSR);
    else if (t == FX_CRECHO) { q = powf(2, 10 - 7 * u); hold = 1 + (int)(u * 8); }
    else if (t == FX_PING) { want = bf * pt[(int)(u * 3.999f)]; fb = 0.55f; pp = 1; }
    else if (t == FX_TAPE) { fb = 0.4f + 0.5f * u; lc = 0.35f; tape = 1; }
    else if (t == FX_UPECHO || t == FX_DNECHO) {
        want = bf * 0.5f; fb = 0.55f; sr = powf(2, (t == FX_UPECHO ? 1 : -1) * (1 + 11 * u) / 12);
    } else if (t == FX_MT) { want = bf; fb = 0.6f * u; og = 0.3f; mt = 1; }
    else { want = bf * sp[(int)(u * 3.999f)]; fb = 0.7f; og = 0.4f; W = 1024; sr = t == FX_SPUP ? 1.12246f : 0.89090f; }
    if (want > LBUF - 2) want = LBUF - 2;
    if (f->el <= 0) f->el = want;
    float pk = 0, wi = 2 * (float)M_PI * 0.6f / (float)OSR;
    int w = f->lw;
    for (int i = 0; i < n; i++) {
        f->el += (want - f->el) * 0.0005f;
        float dl = f->el;
        if (tape) {
            f->rph += wi;
            if (f->rph > (float)(2 * M_PI)) f->rph -= (float)(2 * M_PI);
            dl *= 1 + 0.003f * sinf(f->rph);
        }
        float at = w + LBUF - dl, m = f->m0 + (f->m - f->m0) * i / n, e[2], r[2];
        e[0] = lget(b, at, 0); e[1] = lget(b, at, 1);
        r[0] = fb * e[pp]; r[1] = fb * e[!pp];
        for (int ch = 0; ch < 2; ch++) {
            if (hc > 0) { f->hp[ch] += (r[ch] - f->hp[ch]) * hc; r[ch] -= f->hp[ch]; }
            if (lc > 0) { f->lp[ch] += (r[ch] - f->lp[ch]) * lc; r[ch] = f->lp[ch]; }
            if (tape) r[ch] = tanhf(r[ch]);
        }
        if (hold) {
            if (f->hc <= 0) { f->hc = hold; f->hv[0] = roundf(r[0] * q) / q; f->hv[1] = roundf(r[1] * q) / q; }
            f->hc--;
            r[0] = f->hv[0]; r[1] = f->hv[1];
        }
        if (sr != 1) shift1(f, k, sr, W, r);
        float v0 = x[i * 2], v1 = x[i * 2 + 1];
        if (pp) { b[w][0] = 0.3f * (v0 + v1) * m + r[0] + 1e-20f; b[w][1] = r[1] + 1e-20f; }
        else { b[w][0] = 0.6f * v0 * m + r[0] + 1e-20f; b[w][1] = 0.6f * v1 * m + r[1] + 1e-20f; }
        for (int ch = 0; ch < 2; ch++) {
            float y = e[ch];
            if (mt)
                y += 0.8f * b[(w + LBUF - (int)(dl * 0.25f)) & (LBUF - 1)][ch]
                   + 0.6f * b[(w + LBUF - (int)(dl * 0.5f)) & (LBUF - 1)][ch]
                   + 0.4f * b[(w + LBUF - (int)(dl * 0.75f)) & (LBUF - 1)][ch];
            x[i * 2 + ch] += og * y;
            if (fabsf(y) > pk) pk = fabsf(y);
        }
        w = (w + 1) & (LBUF - 1);
    }
    f->lw = w;
    f->ee = pk;
}

/* REV DELAY: each 1/2, 1 or 2 beats comes back reversed, some feedback; rings out. REVERSE GRAIN: the
   sound itself reversed in 1/8..1 beat pieces */
static void revfx(DjDeck *d, Fx *f, int k, float *x, int n) {
    static const float dl[3] = { 0.5f, 1, 2 }, gl[4] = { 0.125f, 0.25f, 0.5f, 1 };
    float (*b)[2] = lbuf[k & 1];
    if (!f->lr) { memset(b, 0, sizeof lbuf[0]); f->lr = 1; f->lw = 0; f->ps = 0; }
    float u = (f->pos + 1) / 2, pk = 0;
    int g = f->type == FX_RGRAIN;
    int L = (int)(beat_fr(d) * (g ? gl[(int)(u * 3.999f)] : dl[(int)(u * 2.999f)]));
    if (L > 32000) L = 32000;
    if (L < 512) L = 512;
    d->fx_pos = f->pos;
    int w = f->lw;
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n;
        if (f->ps >= L) f->ps = 0;
        int q = f->ps, j = (w + LBUF - 1 - 2 * q) & (LBUF - 1);
        float a = (q < L - q ? q : L - q) / 256.0f;
        if (a > 1) a = 1;
        for (int ch = 0; ch < 2; ch++) {
            float v = x[i * 2 + ch], e = b[j][ch] * a;
            if (g) { b[w][ch] = v; x[i * 2 + ch] = v + (e - v) * m; }
            else {
                b[w][ch] = 0.6f * v * m + 0.4f * e + 1e-20f;
                x[i * 2 + ch] = v + 0.7f * e;
                if (fabsf(e) > pk) pk = fabsf(e);
            }
        }
        w = (w + 1) & (LBUF - 1);
        f->ps++;
    }
    f->lw = w;
    f->ee = pk;
}

/* a beat LFO's step: one cycle in 4, 2, 1, 1/2 or 1/4 beats (the control) */
static float lfo_inc(DjDeck *d, const Fx *f) {
    static const float cyc[5] = { 4, 2, 1, 0.5f, 0.25f };
    return 1 / (beat_fr(d) * cyc[(int)((f->pos + 1) / 2 * 4.999f)]);
}

/* TREMOLO: the level, AUTOPAN: left and right, FILTER LFO: a low-pass, NOISE LFO: NOISE's band, on a beat LFO */
static void lfofx(DjDeck *d, Fx *f, float *x, int n) {
    float c = f->pos, inc = lfo_inc(d, f);
    int t = f->type;
    if (t == FX_FLFO || t == FX_NLFO) {
        float s = sinf(f->rph * (float)(2 * M_PI)), a = f->aut;
        f->rph += n * inc;
        f->rph -= floorf(f->rph);
        f->aut = 0;
        if (t == FX_FLFO) { f->pos = -0.45f - 0.45f * s; wah(d, f, x, n, 1.41f, 1.0f); }
        else { f->pos = 0.8f * s; noise(f, x, n); }
        f->pos = c; f->aut = a; d->fx_pos = c;
        return;
    }
    d->fx_pos = c;
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n, l = sinf(f->rph * (float)(2 * M_PI));
        f->rph += inc;
        if (f->rph >= 1) f->rph -= 1;
        float g0, g1;
        if (t == FX_TREM) g0 = g1 = 1 - 0.9f * (0.5f + 0.5f * l);
        else { g0 = l > 0 ? 1 - l : 1; g1 = l < 0 ? 1 + l : 1; }
        x[i * 2] += (x[i * 2] * g0 - x[i * 2]) * m;
        x[i * 2 + 1] += (x[i * 2 + 1] * g1 - x[i * 2 + 1]) * m;
    }
}

/* CHORUS: three slowly moving 12..28 ms copies; the control: how far they move */
static void chorus(DjDeck *d, Fx *f, int k, float *x, int n) {
    static const float base[3] = { 12, 17, 23 }, rate[3] = { 0.31f, 0.43f, 0.57f };
    float (*b)[2] = lbuf[k & 1];
    if (!f->lr) { memset(b, 0, sizeof lbuf[0]); f->lr = 1; f->lw = 0; }
    float u = (f->pos + 1) / 2, ms = (float)OSR / 1000, dep = (0.5f + 4.5f * u) * ms;
    d->fx_pos = f->pos;
    int w = f->lw;
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n;
        b[w][0] = x[i * 2]; b[w][1] = x[i * 2 + 1];
        for (int j = 0; j < 3; j++) {
            f->cph[j] += rate[j] / (float)OSR;
            if (f->cph[j] >= 1) f->cph[j] -= 1;
        }
        for (int ch = 0; ch < 2; ch++) {
            float y = 0, v = x[i * 2 + ch];
            for (int j = 0; j < 3; j++) {
                float D = base[j] * ms + dep * (0.5f + 0.5f * sinf((f->cph[j] + 0.25f * ch) * (float)(2 * M_PI)));
                y += lget(b, w + LBUF - D, ch);
            }
            x[i * 2 + ch] = v + (0.55f * v + 0.3f * y - v) * m;
        }
        w = (w + 1) & (LBUF - 1);
    }
    f->lw = w;
}

/* DISTORTION: overdrive 1..20 times (the control), the fizz taken off, the level kept */
static void distort(DjDeck *d, Fx *f, float *x, int n) {
    float u = (f->pos + 1) / 2, dr = 1 + 19 * u * u, og = 1.0f / (0.6f + 0.4f * sqrtf(dr));
    d->fx_pos = f->pos;
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n;
        for (int ch = 0; ch < 2; ch++) {
            float v = x[i * 2 + ch], y = tanhf(dr * v) * og;
            f->lp[ch] += (y - f->lp[ch]) * 0.5f;          /* about 7 kHz */
            x[i * 2 + ch] = v + (f->lp[ch] - v) * m;
        }
    }
}

/* GATE COMP: control below the middle: a gate (quiet parts cut, more as it goes down); above: a compressor
   (louder, flatter). SWEEP: below the middle the same gate; above: a band-pass, 150 Hz..6 kHz, narrowing */
static void gatecomp(DjDeck *d, Fx *f, float *x, int n) {
    float c = f->pos, ga = c < 0 ? -c : 0, ca = 0, bp = 0;
    if (f->type == FX_SWEEP) bp = c > 0 ? c : 0; else ca = c > 0 ? c : 0;
    d->fx_pos = c;
    float thg = 0.02f + 0.35f * ga, thc = 0.3f - 0.2f * ca, ratio = 1 + 9 * ca, mk = 1 + 1.2f * ca;
    float at = 1 - expf(-1 / (0.001f * (float)OSR)), rl = 1 - expf(-1 / (0.12f * (float)OSR));
    float go = 1 - expf(-1 / (0.002f * (float)OSR)), gc = 1 - expf(-1 / (0.04f * (float)OSR));
    float damp = 0.7f - 0.5f * bp, g = tanf((float)(M_PI / OSR) * 150.0f * powf(40, bp));
    float a1 = 1 / (1 + g * (g + damp)), a2 = g * a1, a3 = g * a2, wb = bp / 0.15f > 1 ? 1 : bp / 0.15f;
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n;
        float a = fabsf(x[i * 2]) > fabsf(x[i * 2 + 1]) ? fabsf(x[i * 2]) : fabsf(x[i * 2 + 1]);
        f->env += (a - f->env) * (a > f->env ? at : rl);
        float gn = 1;
        if (ca > 0) gn = (f->env > thc ? (thc + (f->env - thc) / ratio) / f->env : 1) * mk;
        float gt = ga > 0 && f->env < thg ? 0.0f : 1.0f;
        f->ge += (gt - f->ge) * (gt > f->ge ? go : gc);
        gn *= f->ge;
        for (int ch = 0; ch < 2; ch++) {
            float v = x[i * 2 + ch], y = v;
            if (bp > 0) {
                float *z = f->nz[ch], v3 = v + 1e-20f - z[1], q1 = a1 * z[0] + a2 * v3, q2 = z[1] + a2 * z[0] + a3 * v3;
                z[0] = 2 * q1 - z[0]; z[1] = 2 * q2 - z[1];
                y += (1.6f * damp * q1 - y) * wb;
            }
            y *= gn;
            if (ca > 0) y = tanhf(y);
            x[i * 2 + ch] = v + (y - v) * m;
        }
    }
}

/* REVERB's comb and all-pass network, one frame of one channel */
static float rv_tick(int k, int ch, float in, float fb, float damp) {
    float o = 0;
    for (int j = 0; j < 4; j++) {
        int len = rv_cl[j] + 23 * ch, *p = &rv_ci[k][ch][j];
        float y = rv_c[k][ch][j][*p];
        rv_s[k][ch][j] = y * (1 - damp) + rv_s[k][ch][j] * damp;
        rv_c[k][ch][j][*p] = in + rv_s[k][ch][j] * fb + 1e-20f;
        if (++*p >= len) *p = 0;
        o += y;
    }
    for (int j = 0; j < 2; j++) {
        int len = rv_al[j] + 23 * ch, *p = &rv_ai[k][ch][j];
        float bo = rv_a[k][ch][j][*p];
        rv_a[k][ch][j][*p] = o + bo * 0.5f + 1e-20f;
        if (++*p >= len) *p = 0;
        o = bo - o;
    }
    return o;
}

/* SPACE: a big room; the control below the middle darkens it, above thins it. REVERB UP / DOWN: the room
   fed back an octave up / down (a shimmer); the control: how much. Off: they ring out */
static void reverb2(Fx *f, int k, float *x, int n) {
    k &= 1;
    if (!f->lr) {
        memset(rv_c[k], 0, sizeof rv_c[k]); memset(rv_a[k], 0, sizeof rv_a[k]); memset(rv_s[k], 0, sizeof rv_s[k]);
        memset(rv_ci[k], 0, sizeof rv_ci[k]); memset(rv_ai[k], 0, sizeof rv_ai[k]); memset(pbuf[k], 0, sizeof pbuf[0]);
        f->lr = 1; f->pw = 0; f->pe = 0; f->sh[0] = f->sh[1] = 0;
    }
    float c = f->pos, u = (c + 1) / 2, pk = 0, fb = 0.86f, hc = 0, lc = 0, gs = 0, sr = 1;
    if (f->type == FX_SPACE) {
        fb = 0.9f;
        if (c < 0) lc = 1 - expf(-2 * (float)M_PI * 8000 * powf(300.0f / 8000, -c) / (float)OSR);
        else if (c > 0) hc = 1 - expf(-2 * (float)M_PI * 100 * powf(30, c) / (float)OSR);
    } else { gs = 0.3f + 0.5f * u; sr = f->type == FX_RVUP ? 2.0f : 0.5f; }
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n, o[2];
        for (int ch = 0; ch < 2; ch++) o[ch] = rv_tick(k, ch, x[i * 2 + ch] * m * 0.03f + 0.03f * gs * f->sh[ch], fb, 0.3f);
        if (gs > 0) {
            float s[2] = { o[0], o[1] };
            shift1(f, k, sr, 2048, s);
            f->sh[0] = tanhf(s[0]); f->sh[1] = tanhf(s[1]);
        }
        for (int ch = 0; ch < 2; ch++) {
            float y = o[ch];
            if (lc > 0) { f->lp[ch] += (y - f->lp[ch]) * lc; y = f->lp[ch]; }
            else if (hc > 0) { f->hp[ch] += (y - f->hp[ch]) * hc; y -= f->hp[ch]; }
            x[i * 2 + ch] += 2.5f * y;
            if (fabsf(o[ch]) > pk) pk = fabsf(o[ch]);
        }
    }
    f->ee = pk;
}

/* MOBIUS SAW: a flanger that rises for ever (three staggered sweeps, a Shepard tone); TRI: up, then down.
   The control: one sweep in 16, 8, 4, 2 or 1 beats */
static void mobius(DjDeck *d, Fx *f, float *x, int n) {
    static const float cyc[5] = { 16, 8, 4, 2, 1 };
    float u = (f->pos + 1) / 2, inc = 1 / (beat_fr(d) * cyc[(int)(u * 4.999f)]), ms = (float)OSR / 1000;
    int tri = f->type == FX_MOBT, w = f->jw;
    d->fx_pos = f->pos;
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n;
        f->rph += tri ? inc / 3 : inc;
        f->rph -= floorf(f->rph);
        float ph = tri ? 3 * (f->rph < 0.5f ? 2 * f->rph : 2 - 2 * f->rph) : f->rph, D[3], A[3];
        for (int j = 0; j < 3; j++) {
            float p = ph + j / 3.0f, s;
            p -= floorf(p);
            D[j] = (0.5f + 7.5f * (1 - p)) * ms;
            s = sinf((float)M_PI * p);
            A[j] = s * s / 1.5f;
        }
        for (int ch = 0; ch < 2; ch++) {
            float v = x[i * 2 + ch], y = 0;
            f->jbuf[w][ch] = v + 0.45f * f->pfb[ch] + 1e-20f;
            for (int j = 0; j < 3; j++) {
                float at = w + JBUF - D[j];
                int q = (int)at;
                float t = at - q, a = f->jbuf[q & (JBUF - 1)][ch];
                y += (a + (f->jbuf[(q + 1) & (JBUF - 1)][ch] - a) * t) * A[j];
            }
            f->pfb[ch] = y;
            x[i * 2 + ch] = v + (0.6f * (v + y) - v) * m;
        }
        w = (w + 1) & (JBUF - 1);
    }
    f->jw = w;
}

/* ENIGMA JET: JET with a copy an octave up */
static void enigma(Fx *f, int k, float *x, int n) {
    if (!f->lr) { memset(pbuf[k & 1], 0, sizeof pbuf[0]); f->lr = 1; f->pw = 0; f->pe = 0; }
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n, s[2] = { x[i * 2], x[i * 2 + 1] };
        shift1(f, k, 2.0f, 2048, s);
        x[i * 2] += 0.45f * s[0] * m; x[i * 2 + 1] += 0.45f * s[1] * m;
    }
}

/* SLICER: the 2 beats from the moment it went on, cut in 8 and played in another order (the control: one
   of 5 patterns), over and over */
static void slicer(DjDeck *d, Fx *f, int k, float *x, int n) {
    static const unsigned char pat[5][8] = { { 0, 1, 2, 3, 0, 1, 2, 3 }, { 0, 0, 2, 2, 4, 4, 6, 6 },
        { 0, 1, 0, 1, 4, 5, 4, 5 }, { 0, 0, 0, 0, 4, 4, 4, 4 }, { 0, 1, 2, 3, 3, 2, 1, 0 } };
    float (*b)[2] = lbuf[k & 1];
    if (f->kn && f->amt < 0.01f) f->lr = 0;
    if (!f->lr) { f->lr = 1; f->lw = 0; f->rp = 0; }
    const unsigned char *P = pat[(int)((f->pos + 1) / 2 * 4.999f)];
    d->fx_pos = f->pos;
    int S = (int)(beat_fr(d) * 2) / 8;
    if (S > (LBUF - 8) / 8) S = (LBUF - 8) / 8;
    if (S < 256) S = 256;
    int L = S * 8;
    if (f->rp >= L) f->rp = 0;
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n;
        if (f->lw < LBUF) { b[f->lw][0] = x[i * 2]; b[f->lw][1] = x[i * 2 + 1]; f->lw++; }
        int r = f->rp, s = r / S, q = r - s * S, j = P[s] * S + q;
        int ci = s > 0 && P[s - 1] + 1 == P[s], co = s < 7 && P[s + 1] == P[s] + 1;   /* in order: no dip */
        float a = !ci && q < 64 ? q / 64.0f : !co && S - q < 64 ? (S - q) / 64.0f : 1;
        for (int ch = 0; ch < 2; ch++) {
            float v = x[i * 2 + ch];
            x[i * 2 + ch] = v + (b[j][ch] * a - v) * m;
        }
        f->rp = r + 1 >= L ? 0 : r + 1;
    }
}

/* FORMANT: three resonances between the vowels A E I O U (the control), moving a little on the beat */
static void formant(DjDeck *d, Fx *f, float *x, int n) {
    static const float F[5][3] = { { 800, 1150, 2900 }, { 350, 2000, 2800 }, { 270, 2140, 2950 },
                                   { 450, 800, 2830 }, { 325, 700, 2530 } }, G[3] = { 1, 0.6f, 0.3f };
    float c = f->pos + 0.2f * sinf(f->ph * (float)(4 * M_PI)), damp = 0.15f;
    c = c > 1 ? 1 : c < -1 ? -1 : c;
    d->fx_pos = f->pos;
    float vw = (c + 1) / 2 * 3.999f, fr = vw - (int)vw, a1[3], a2[3], a3[3];
    int v0 = (int)vw;
    for (int j = 0; j < 3; j++) {
        float fc = F[v0][j] + (F[v0 + 1][j] - F[v0][j]) * fr, g = tanf((float)(M_PI / OSR) * fc);
        a1[j] = 1 / (1 + g * (g + damp)); a2[j] = g * a1[j]; a3[j] = g * a2[j];
    }
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n;
        for (int ch = 0; ch < 2; ch++) {
            float v = x[i * 2 + ch], y = 0;
            for (int j = 0; j < 3; j++) {
                float *z = f->fz[ch][j], v3 = v + 1e-20f - z[1], q1 = a1[j] * z[0] + a2[j] * v3, q2 = z[1] + a2[j] * z[0] + a3[j] * v3;
                z[0] = 2 * q1 - z[0]; z[1] = 2 * q2 - z[1];
                y += G[j] * damp * q1;
            }
            x[i * 2 + ch] = v + (2.2f * y - v) * m;
        }
    }
}

/* RISER: from the moment it goes on, the bass thins out and a noise sweeps up, over 1, 2, 4 or 8 bars */
static void riser(DjDeck *d, Fx *f, float *x, int n) {
    static const float bars[4] = { 1, 2, 4, 8 };
    if (f->kn && f->amt < 0.01f) f->tt = 0;
    float len = beat_fr(d) * 4 * bars[(int)((f->pos + 1) / 2 * 3.999f)], pr = f->tt / len;
    if (pr > 1) pr = 1;
    if (f->tt < 1e7f) f->tt += n;
    d->fx_pos = f->pos;
    float A1[2], A2[2], A3[2], dm = 1.2f, nl = 0.3f * pr * pr;
    for (int j = 0; j < 2; j++) {
        float g = tanf((float)(M_PI / OSR) * (j ? 1000.0f * powf(10, pr) : 20.0f * powf(100, pr)));
        A1[j] = 1 / (1 + g * (g + dm)); A2[j] = g * A1[j]; A3[j] = g * A2[j];
    }
    for (int i = 0; i < n; i++) {
        float m = f->m0 + (f->m - f->m0) * i / n;
        for (int ch = 0; ch < 2; ch++) {
            f->seed = f->seed * 1664525u + 1013904223u;
            float v = x[i * 2 + ch], y = 0, in[2] = { v, ((int32_t)f->seed) * (1.0f / 2147483648.0f) };
            for (int j = 0; j < 2; j++) {
                float *z = f->fz[ch][j], s = in[j] + 1e-20f, v3 = s - z[1], q1 = A1[j] * z[0] + A2[j] * v3, q2 = z[1] + A2[j] * z[0] + A3[j] * v3;
                z[0] = 2 * q1 - z[0]; z[1] = 2 * q2 - z[1];
                y += (s - dm * q1 - q2) * (j ? nl : 1);
            }
            x[i * 2 + ch] = v + (y - v) * m;
        }
    }
}

/* one deck: voice + EQ + filter, scaled by its auto gain; returns 0 if silent */
static int render(DjDeck *d, Dsp *s, int k, int n, float *out) {
    if (!d->pcm) { d->amp = 0; return 0; }
    Src S = { d->pcm, 0, d->n, 0, 0 };
#ifndef _WIN32
    Ring *R = &rg[k];
    pthread_mutex_lock(&R->mu);                 /* the reader waits while we read the ring */
    if (R->buf && R->n == d->n) { S.rb = R->buf; S.lo = R->lo; S.hi = R->hi; }
#else
    (void)k;
#endif
    float target = (d->playing || d->preview) && !waiting(d) ? 1.0f : 0.0f;
    double r = d->rate_now * (1 + d->nudge + d->trim) * (SR / OSR);
    double jp = -1;
    if (d->jump_req == 2 && d->bpm > 0) {
        /* 0.8.58: a short loop's roll: land where the shadow is now, less the whole beats Python chose. It read
           the shadow a block or more earlier, so jumping to its number put the loop that much late each time */
        double bl = SR * 60.0 / d->bpm;
        jp = d->spos - floor((d->spos - d->jump) / bl + 0.5) * bl;
        double L = d->loop_e - d->loop_s;
        if (d->loop_on && L > 1 && (jp < d->loop_s || jp >= d->loop_e))
            jp = d->loop_s + fmod(fmod(jp - d->loop_s, L) + L, L);  /* the shadow moved past the loop's end */
        if (jp < 0) jp = 0;
        d->jump_req = 0;
    } else if (d->jump_req) { jp = d->jump < 0 ? 0 : d->jump; d->jump_req = 0; }
    float a0 = d->amp;
    if (target > 0 || a0 > 0) { s->bleft = 0; d->blip = 0; }
    int fx = 0;
    if (a0 == 0 && target == 0) {
        if (d->fx || s->x.type) {                   /* silent: a new choice takes effect at once */
            int want = d->fx >= FX_JET && d->fx <= FX_LAST ? d->fx : 0;
            if (want != s->x.type) {
                fx_reset(&s->x, want);
                if (want) { s->x.m = 1; s->x.age = JBUF; }
                d->fx_pos = 0;
            } else if (fx_once(want)) {
                fx_reset(&s->x, want);              /* the head is back on pos for the next start */
                s->x.m = 1; s->x.age = JBUF;
                d->fx_pos = 0;
            }
            s->x.m0 = s->x.m;
            if (!fx_once(s->x.type) && s->x.type != FX_TRANS) fx = s->x.type;    /* JET / WAH run on: their tail ends without a step */
        }
        if (jp >= 0) d->pos = jp;
        d->spos = d->pos;
        if (d->blip > 0) { s->bpos = d->pos; s->bleft = s->btot = d->blip; d->blip = 0; }
        int ready = 1;
#ifndef _WIN32
        /* only from the ring: the track's mmap may fault to the SD card and stall the other deck */
        ready = S.rb && (s->bpos > 2 * TAPS ? s->bpos - 2 * TAPS : 0) >= S.lo && s->bpos + (n + 1) * r + 2 * TAPS < S.hi;
#endif
        if (s->bleft > 0 && ready) {            /* 0.3.56: the pause sound: ~0.1 s from pos, 2 ms in, 10 ms out
                                                   (it waits, silent, for the reader to fill the ring there) */
            int t0 = s->btot - s->bleft;
            s->bpos = voice(d, &S, s->bpos, r, n, out);
            for (int i = 0; i < n; i++) {
                float t = (float)(t0 + i), a = t / 96, b = (s->btot - t) / 480;
                if (b < a) a = b;
                if (a > 1) a = 1;
                if (a < 0) a = 0;
                out[i * 2] *= a; out[i * 2 + 1] *= a;
            }
            s->bleft = s->bleft > n ? s->bleft - n : 0;
            a0 = 1e-6f;                         /* not silent: run the EQ below */
        } else memset(out, 0, sizeof(float) * 2 * n);
    } else {
        if (a0 == 0 && jp >= 0) { d->pos = jp; jp = -1; }
        if (d->fx || s->x.type) {
            fx_ctl(d, &s->x, n);
            fx = s->x.type;
            if (fx == FX_ZIP) zip_plan(&s->x, d->fx == fx ? d->fx_dir : 0, r, n);
            else if (fx == FX_BRAKE || fx == FX_BACKSPIN) tape_plan(&s->x, r, n);
        }
        double p1 = deck_voice(d, &S, &s->x, d->pos, r, n, out);
        if (jp >= 0) {
            if (target > 0) {
                p1 = deck_voice(d, &S, &s->x, jp, r, n, bufB);
                for (int i = 0; i < n; i++) {
                    float fi = (float)i / n;
                    out[i * 2] = out[i * 2] * (1 - fi) + bufB[i * 2] * fi;
                    out[i * 2 + 1] = out[i * 2 + 1] * (1 - fi) + bufB[i * 2 + 1] * fi;
                }
            } else p1 = jp;
        }
        if (a0 != 1 || target != 1)
            for (int i = 0; i < n; i++) {
                float a = a0 + (target - a0) * i / n;
                out[i * 2] *= a; out[i * 2 + 1] *= a;
            }
        d->pos = p1;
        if (d->loop_on) d->spos += r * n;           /* 0.8.25: the loop's shadow runs on, through its jumps */
        else d->spos = d->pos;
        if (d->pos >= d->n && !d->loop_on) {
            d->pos = (double)d->n;
            d->playing = d->preview = 0;
            d->ended = 1;
            target = 0;
        }
    }
#ifndef _WIN32
    if (target > 0 || a0 > 0) {
        int64_t p = (int64_t)d->pos;
        if (p >= S.lo && p + 2 < S.hi) R->hits++; else R->misses++;
    }
    pthread_mutex_unlock(&R->mu);
#endif
    d->amp = target;
    float g[3];
    for (int i = 0; i < 3; i++) g[i] = d->kill[i] ? 0.0f : eq_gain(d->eq[i]);
    if (!s->g_ok) { memcpy(s->g, g, sizeof g); s->g_ok = 1; }
    float g0[3], dg[3];                         /* a kill or EQ jump without a ramp clicks */
    for (int i = 0; i < 3; i++) { g0[i] = s->g[i]; dg[i] = (g[i] - g0[i]) / n; s->g[i] = g[i]; }
    filter_coefs(s, d->filt);
    float gain = (float)d->gain, pk = 0;
    for (int i = 0; i < n; i++) {
        g[0] = g0[0] + dg[0] * i; g[1] = g0[1] + dg[1] * i; g[2] = g0[2] + dg[2] * i;
        for (int ch = 0; ch < 2; ch++) {
            float x = out[i * 2 + ch] + 1e-20f;
            float lo = run(&AP2600, &s->ap[ch], run(&LP220, &s->lp[1][ch], run(&LP220, &s->lp[0][ch], x)));
            float rest = run(&HP220, &s->hp[1][ch], run(&HP220, &s->hp[0][ch], x));
            float mid = run(&LP2600, &s->mlp[1][ch], run(&LP2600, &s->mlp[0][ch], rest));
            float hi = run(&HP2600, &s->mhp[1][ch], run(&HP2600, &s->mhp[0][ch], rest));
            float y = g[0] * lo + g[1] * mid + g[2] * hi;
            if (s->ft_on) y = run(&s->ft_c[1], &s->ft[1][ch], run(&s->ft_c[0], &s->ft[0][ch], y));
            y *= gain;
            out[i * 2 + ch] = y;
            float a = fabsf(y);
            if (a > pk) pk = a;
        }
    }
    float sm0 = s->x.m0, sm = s->x.m;              /* 0.3.184: the knob's depth scales the mix */
    s->x.m0 *= s->x.a0; s->x.m *= s->x.amt;
    if (fx == FX_JET) jet(d, &s->x, out, n);       /* after the EQ, before gain and fader */
    else if (fx == FX_WAH) wah(d, &s->x, out, n, 0.4f, 0.75f);
    else if (fx == FX_ECHO) echo(d, &s->x, k, out, n);
    else if (fx == FX_CRUSH) crush(d, &s->x, out, n);
    else if (fx == FX_TRANS) trans(d, &s->x, out, n);
    else if (fx == FX_PHASER) phaser(d, &s->x, out, n);
    else if (fx == FX_ROLL) roll(d, &s->x, k, out, n);
    else if (fx == FX_ALIEN) alien(d, &s->x, out, n);
    else if (fx == FX_FILTER) wah(d, &s->x, out, n, 1.41f, 1.0f);
    else if (fx == FX_DELAY) delay(d, &s->x, k, out, n);
    else if (fx == FX_DUB) delay(d, &s->x, k, out, n);
    else if (fx == FX_SPIRAL) delay(d, &s->x, k, out, n);
    else if (fx == FX_REVERB) reverb(&s->x, k, out, n);
    else if (fx == FX_FLANGER) flanger(d, &s->x, out, n);
    else if (fx == FX_NOISE) noise(&s->x, out, n);
    else if (fx == FX_PITCH) pitch(&s->x, k, out, n);
    else if (fx == FX_ROBOT) robot(&s->x, out, n);
    else if (fx == FX_REVROLL) roll(d, &s->x, k, out, n);                   /* 0.3.187 */
    else if ((fx >= FX_HPECHO && fx <= FX_DNECHO) || fx == FX_SPUP || fx == FX_SPDN || fx == FX_MT) echo2(d, &s->x, k, out, n);
    else if (fx == FX_REVDLY || fx == FX_RGRAIN) revfx(d, &s->x, k, out, n);
    else if (fx >= FX_TREM && fx <= FX_NLFO) lfofx(d, &s->x, out, n);
    else if (fx == FX_CHORUS) chorus(d, &s->x, k, out, n);
    else if (fx == FX_DIST) distort(d, &s->x, out, n);
    else if (fx == FX_GATECOMP || fx == FX_SWEEP) gatecomp(d, &s->x, out, n);
    else if (fx == FX_SPACE || fx == FX_RVUP || fx == FX_RVDN) reverb2(&s->x, k, out, n);
    else if (fx == FX_MOBS || fx == FX_MOBT) mobius(d, &s->x, out, n);
    else if (fx == FX_ENIGMA) { jet(d, &s->x, out, n); enigma(&s->x, k, out, n); }
    else if (fx == FX_SLICER) slicer(d, &s->x, k, out, n);
    else if (fx == FX_FORMANT) formant(d, &s->x, out, n);
    else if (fx == FX_RISER) riser(d, &s->x, out, n);
    s->x.m0 = sm0; s->x.m = sm;
    return pk > 1e-6f || a0 > 0;
}

/* stereo-linked peak compressor on the master, before the limiter; the gain is worked out every 16 frames
   and ramped between */
static float cp_env, cp_gain = 1, cp_mk = 1;

static void compress(DjMix *m, float *x, int n) {
    int on = m->comp_ratio > 1.0f;
    m->comp_gr = 0;
    if (!on && fabsf(cp_gain - 1) < 1e-3f) { cp_env = 0; cp_gain = cp_mk = 1; return; }
    float att = 1 - expf(-1 / (0.001f * (m->comp_att > 0.1f ? m->comp_att : 0.1f) * (float)OSR));
    float rel = 1 - expf(-1 / (0.001f * (m->comp_rel > 1 ? m->comp_rel : 1) * (float)OSR));
    float thr = powf(10, m->comp_thr / 20), slope = on ? 1 / m->comp_ratio - 1 : 0;
    float mk = on ? powf(10, m->comp_mk / 20) : 1, low = 1;
    for (int i = 0; i < n; i += 16) {
        int k = n - i < 16 ? n - i : 16;
        for (int j = i; j < i + k; j++) {
            float a = fabsf(x[j * 2]), b = fabsf(x[j * 2 + 1]);
            if (b > a) a = b;
            cp_env += (a - cp_env) * (a > cp_env ? att : rel);
        }
        float red = on && cp_env > thr ? powf(cp_env / thr, slope) : 1;
        if (red < low) low = red;
        cp_mk += (mk - cp_mk) * 0.05f;                  /* a preset change glides in */
        float target = on ? red * cp_mk : cp_gain + (1 - cp_gain) * 0.05f;
        float g = cp_gain, dg = (target - g) / k;
        for (int j = i; j < i + k; j++) { g += dg; x[j * 2] *= g; x[j * 2 + 1] *= g; }
        cp_gain = target;
    }
    m->comp_gr = -20 * log10f(low);
}

/* 0.3.86: speaker preset, after the compressor and before the limiter. Changes glide over about 0.1 s */
static float sp_mix, sp_lo, sp_hi, mg[2] = {1, 1};
static St sp_st[3][2];

static Coef shelf(int high, double fc, double db) {
    double A = pow(10, db / 40), w = 2 * M_PI * fc / OSR, c = cos(w), k = sqrt(A) * sin(w) * M_SQRT2;
    double g = high ? -1 : 1;                       /* the high shelf mirrors the low one's signs */
    double a0 = (A + 1) + g * (A - 1) * c + k;
    Coef f;
    f.b0 = (float)(A * ((A + 1) - g * (A - 1) * c + k) / a0);
    f.b1 = (float)(g * 2 * A * ((A - 1) - g * (A + 1) * c) / a0);
    f.b2 = (float)(A * ((A + 1) - g * (A - 1) * c - k) / a0);
    f.a1 = (float)(g * -2 * ((A - 1) + g * (A + 1) * c) / a0);
    f.a2 = (float)(((A + 1) + g * (A - 1) * c - k) / a0);
    return f;
}

static float glide(float v, float to, float step) { return to > v + step ? v + step : to < v - step ? v - step : to; }

static float clamp12(float v) { return v > 12 ? 12 : v < -12 ? -12 : v; }

static void speaker(DjMix *m, float *x, int n) {
    float hp = m->spk_hp > 0.5f, lo = clamp12(m->spk_lo), hi = clamp12(m->spk_hi);
    if (hp == 0 && lo == 0 && hi == 0 && sp_mix == 0 && sp_lo == 0 && sp_hi == 0) {
        memset(sp_st, 0, sizeof sp_st);
        return;
    }
    float m0 = sp_mix, pre0 = sp_lo > sp_hi ? sp_lo : sp_hi;
    float step = n / (float)OSR;                    /* seconds in this block */
    sp_mix = glide(sp_mix, hp, step * 10);
    sp_lo = glide(sp_lo, lo, step * 50);
    sp_hi = glide(sp_hi, hi, step * 50);
    float pre1 = sp_lo > sp_hi ? sp_lo : sp_hi;
    /* half the biggest boost comes off the level, so the limiter is not driven the whole time */
    float p0 = powf(10, -(pre0 > 0 ? pre0 : 0) / 40), p1 = powf(10, -(pre1 > 0 ? pre1 : 0) / 40);
    Coef h = biquad(1, 90, M_SQRT1_2), l = shelf(0, 120, sp_lo), t = shelf(1, 5000, sp_hi);
    for (int i = 0; i < n; i++) {
        float mix = m0 + (sp_mix - m0) * i / n, p = p0 + (p1 - p0) * i / n;
        for (int c = 0; c < 2; c++) {
            float v = x[i * 2 + c], y = run(&h, &sp_st[0][c], v);
            v += (y - v) * mix;
            v = run(&l, &sp_st[1][c], v);
            v = run(&t, &sp_st[2][c], v);
            x[i * 2 + c] = v * p;
        }
    }
}

/* 0.3.122: 20-band graphic EQ (peaking filters) after the speaker preset, before the limiter. A flat band
   is not run; gains glide at 50 dB/s and coefficients are only worked out when one moves */
#define NEQ 20
static const float EQF[NEQ] = {31.5f, 44, 63, 88, 125, 175, 250, 350, 500, 700,
                               1000, 1400, 2000, 2800, 4000, 5600, 8000, 10000, 12500, 16000};
static float eq_db[NEQ], eq_pre = 1;
static Coef eq_c[NEQ];
static St eq_st[NEQ][2];

static Coef peak(double fc, double q, double db) {
    double A = pow(10, db / 40), w = 2 * M_PI * fc / OSR, c = cos(w), al = sin(w) / (2 * q), a0 = 1 + al / A;
    Coef f;
    f.b0 = (float)((1 + al * A) / a0); f.b1 = (float)(-2 * c / a0); f.b2 = (float)((1 - al * A) / a0);
    f.a1 = f.b1; f.a2 = (float)((1 - al / A) / a0);
    return f;
}

static void graphic(DjMix *m, float *x, int n) {
    float step = 50 * n / (float)OSR, top = 0;
    int act[NEQ], na = 0;
    for (int b = 0; b < NEQ; b++) {
        float to = clamp12(m->geq[b]), v = glide(eq_db[b], to, step);
        if (v != eq_db[b]) {
            eq_db[b] = v;
            if (v != 0) eq_c[b] = peak(EQF[b], 2.2, v);
        }
        if (v != 0) { act[na++] = b; if (v > top) top = v; }
        else memset(eq_st[b], 0, sizeof eq_st[b]);
    }
    /* half the biggest boost comes off the level, as the speaker presets do */
    float p0 = eq_pre, p1 = powf(10, -top / 40);
    eq_pre = p1;
    if (!na && p0 == 1) return;
    for (int k = 0; k < na; k++) {
        int b = act[k];
        for (int c = 0; c < 2; c++) {
            St st = eq_st[b][c];                    /* a local copy: kept in registers */
            Coef f = eq_c[b];
            for (int i = 0; i < n; i++) x[i * 2 + c] = run(&f, &st, x[i * 2 + c]);
            eq_st[b][c] = st;
        }
    }
    for (int i = 0; i < n; i++) {
        float p = p0 + (p1 - p0) * i / n;
        x[i * 2] *= p; x[i * 2 + 1] *= p;
    }
}

API int djeng_sizeof(void) { return (int)sizeof(DjMix); }

API void djeng_reset(DjMix *m, int i) {
    if (!inited) init();
    memset(&dsp[i], 0, sizeof(Dsp));
    m->d[i].amp = 0; m->d[i].g = 0; m->d[i].level = 0;
}

/* mix n frames into out (s16 stereo interleaved) */
API void djeng_mix(DjMix *m, int n, int16_t *out) {
    if (!inited) init();
    if (n > MAXN) n = MAXN;
    rates(m, n);
    memset(mst, 0, sizeof(float) * 2 * n);
    memset(cue, 0, sizeof(float) * n);
    memset(cuew, 0, sizeof(float) * n);
    int phones = phon;
    float pv1 = m->pvol < 0 ? 0 : m->pvol > 1 ? 1 : m->pvol, pva = pv0;
    pv0 = pv1;                                      /* ramped over the block: no zipper noise */
    float mv1 = m->mvol < 0 ? 0 : m->mvol > 1 ? 1 : m->mvol, mva = mv0;
    mv1 *= mv1;
    mv0 = mv1;
    if (phones) memset(ph, 0, sizeof(float) * 2 * n);
    const float hr = 0.8f;                          /* headroom for two decks */
    for (int k = 0; k < 2; k++) {
        DjDeck *d = &m->d[k];
        float gt = powf(10, clamp12(m->deck_db[k]) / 20), gp = mg[k];
        mg[k] = gt;
        if (!render(d, &dsp[k], k, n, bufA)) {
            d->level *= 0.8f;
            d->g = 0;
            continue;
        }
        float xf = m->xf, gx;
        if (k == 0) gx = xf <= 0.5f ? 1.0f : cosf((xf - 0.5f) * (float)M_PI);
        else gx = xf >= 0.5f ? 1.0f : cosf((0.5f - xf) * (float)M_PI);
        if (gt != 1 || gp != 1)                     /* before the fader, so the cue and the meter follow it */
            for (int i = 0; i < n; i++) {
                float g = gp + (gt - gp) * i / n;
                bufA[i * 2] *= g; bufA[i * 2 + 1] *= g;
            }
        float g1 = gx * d->vol * d->vol, g0 = d->g, pk = 0;
        d->g = g1;
        for (int i = 0; i < n; i++) {
            float g = (g0 + (g1 - g0) * i / n) * hr;
            float l = bufA[i * 2], r = bufA[i * 2 + 1];
            mst[i * 2] += l * g;
            mst[i * 2 + 1] += r * g;
            if (d->pfl) {
                float cv = 0.5f * (l + r);
                cue[i] += cv;
                cuew[i] += fabsf(cv);
                if (phones) { ph[i * 2] += l * hr; ph[i * 2 + 1] += r * hr; }
            }
            float a = fabsf(l) > fabsf(r) ? fabsf(l) : fabsf(r);
            if (a > pk) pk = a;
        }
        if (!d->pfl) pk *= g1;                      /* 0.8.110: cued: the level before the faders, to set the gain by */
        d->level = d->level * 0.85f > pk ? d->level * 0.85f : pk;
    }
    synth(m, mst, n);
    compress(m, mst, n);
    speaker(m, mst, n);
    graphic(m, mst, n);
    m->lim = limit(&lim_m, mst, n, 0.97f);
    float mpk = 0, mpl = 0, mpr = 0;
    for (int i = 0; i < n; i++) {
        float l = mst[i * 2], r = mst[i * 2 + 1];
        if (m->cue_mst) {
            if (phones) { ph[i * 2] += l; ph[i * 2 + 1] += r; }
            float cv = 0.5f * (l + r);
            cue[i] += cv;
            cuew[i] += fabsf(cv);
        }
        float gm = mva + (mv1 - mva) * i / n;           /* 0.3.66: the master level */
        l *= gm; r *= gm;
        if (fabsf(l) > mpl) mpl = fabsf(l);
        if (fabsf(r) > mpr) mpr = fabsf(r);
        if (m->split) {
            float mono = 0.5f * (l + r);
            float cg = cuew[i] > 0.97f ? 0.97f / cuew[i] : 1.0f;  /* several cues: keep the sum below full scale */
            l = cue[i] * cg * (pva + (pv1 - pva) * i / n);
            r = mono;
            if (m->split == 2) { r = l; l = mono; }     /* 0.3.149: the speaker takes the left side */
        }
        float a = fabsf(l) > fabsf(r) ? fabsf(l) : fabsf(r);
        if (a > mpk) mpk = a;
        mst[i * 2] = l; mst[i * 2 + 1] = r;
    }
    int dth = mpk > 1e-6f;
    for (int i = 0; i < 2 * n; i++) out[i] = s16(mst[i], dth);
    m->mlevel = m->mlevel * 0.85f > mpk ? m->mlevel * 0.85f : mpk;
    m->mlevel_l = m->mlevel_l * 0.85f > mpl ? m->mlevel_l * 0.85f : mpl;
    m->mlevel_r = m->mlevel_r * 0.85f > mpr ? m->mlevel_r * 0.85f : mpr;
    if (phones) {
        plim = limit(&lim_p, ph, n, 0.97f);
        for (int i = 0; i < n; i++) {
            float g = pva + (pv1 - pva) * i / n;
            ph[i * 2] *= g; ph[i * 2 + 1] *= g;
        }
    }
}
/* ---- mix recorder: a lock-free single-producer / single-consumer tap on the master ----
   The audio thread only copies into a preallocated ring (at most two memcpys plus a few atomics):
   no malloc, no locks, no file I/O and no printf on that path. The UI thread drains it from
   mixrec.py's writer thread via djeng_rec_take(). 1<<17 stereo frames = 512 KiB (2.73 s at 48 kHz). */
#define RECCAP (1 << 17)                        /* power of two, so the fast path uses a mask */

static int16_t rec_ring[RECCAP * 2];            /* static: allocated once, never freed */
static volatile int64_t rec_head, rec_tail;     /* absolute frame indices, never wrapped */
static volatile int64_t rec_cap, rec_drop, rec_used, rec_seq;
static volatile int64_t rec_base_cap, rec_base_drop, rec_base_used, rec_base_seq;
static volatile int rec_on, rec_busy;
static int rec_faulted;

#if defined(__GNUC__) || defined(__clang__)
#define RLOAD(p)    __atomic_load_n((p), __ATOMIC_ACQUIRE)
#define RSTORE(p,v) __atomic_store_n((p), (v), __ATOMIC_RELEASE)
#define RADD(p,v)   __atomic_fetch_add((p), (v), __ATOMIC_RELAXED)
#else
/* fallback (e.g. MSVC): volatile accesses; the SPSC discipline still protects the ring */
#define RLOAD(p)    (*(p))
#define RSTORE(p,v) (*(p) = (v))
#define RADD(p,v)   (*(p) += (v))
#endif

/* called from audio_loop() right after djeng_mix(): read-only tap, audible output untouched.
   If the writer cannot keep up the whole block is dropped and counted, never partially copied. */
static void rec_push(const int16_t *buf, int n) {
    int64_t h, t;
    int i, first;
    if (!RLOAD(&rec_on) || !buf || n <= 0) return;
    RADD(&rec_busy, 1);
    if (RLOAD(&rec_on)) {
        RADD(&rec_seq, 1);
        h = RLOAD(&rec_head);
        t = RLOAD(&rec_tail);
        if (h - t + n > RECCAP) {
            RADD(&rec_drop, n);                 /* full: drop this block cleanly */
        } else {
            i = (int)(h & (RECCAP - 1));
            first = RECCAP - i;
            if (first > n) first = n;
            memcpy(rec_ring + i * 2, buf, (size_t)first * 4);
            if (first < n) memcpy(rec_ring, buf + first * 2, (size_t)(n - first) * 4);
            RSTORE(&rec_head, h + n);            /* publish only after the copy */
            RADD(&rec_cap, n);
        }
    }
    RADD(&rec_busy, -1);                        /* begin() waits for this before resetting */
}

/* start a take: 1 when a new recording began, 0 if one was already running */
API int djeng_rec_begin(void) {
    int spins = 0;
    if (RLOAD(&rec_on)) return 0;
    while (RLOAD(&rec_busy) && spins++ < 100000) { }   /* an in-flight push belongs to the old run */
    if (!rec_faulted) {
        memset(rec_ring, 0, sizeof rec_ring);    /* touch every page off the RT thread */
#ifndef _WIN32
        mlock(rec_ring, sizeof rec_ring);        /* best effort: no page faults while recording */
#endif
        rec_faulted = 1;
    }
    /* discard anything left in the ring; counters are monotonic and subtracted at read time,
       so an in-flight block cannot leak into this run's statistics */
    RSTORE(&rec_tail, RLOAD(&rec_head));
    RSTORE(&rec_base_cap, RLOAD(&rec_cap));
    RSTORE(&rec_base_drop, RLOAD(&rec_drop));
    RSTORE(&rec_base_used, RLOAD(&rec_used));
    RSTORE(&rec_base_seq, RLOAD(&rec_seq));
    RSTORE(&rec_on, 1);
    return 1;
}

/* stop the tap; the writer may keep draining until the ring is empty */
API void djeng_rec_end(void) { RSTORE(&rec_on, 0); }

/* copy up to max_frames frames (s16 stereo interleaved) out of the ring; 0 when empty.
   Safe to call with the patched library on PC tests too; no-op when nothing was recorded. */
API int djeng_rec_take(int16_t *out, int max_frames) {
    int64_t h, t;
    int n, i, first;
    if (!out || max_frames <= 0) return 0;
    h = RLOAD(&rec_head);
    t = RLOAD(&rec_tail);
    n = (int)(h - t);
    if (n <= 0) return 0;
    if (n > max_frames) n = max_frames;
    i = (int)(t & (RECCAP - 1));
    first = RECCAP - i;
    if (first > n) first = n;
    memcpy(out, rec_ring + i * 2, (size_t)first * 4);
    if (first < n) memcpy(out + first * 2, rec_ring, (size_t)(n - first) * 4);
    RSTORE(&rec_tail, t + n);                    /* publish only after the copy */
    RADD(&rec_used, n);
    return n;
}

/* out[0] frames captured, [1] frames dropped, [2] frames consumed, [3] blocks offered */
API void djeng_rec_stats(int64_t out[4]) {
    if (!out) return;
    out[0] = RLOAD(&rec_cap) - RLOAD(&rec_base_cap);
    out[1] = RLOAD(&rec_drop) - RLOAD(&rec_base_drop);
    out[2] = RLOAD(&rec_used) - RLOAD(&rec_base_used);
    out[3] = RLOAD(&rec_seq) - RLOAD(&rec_base_seq);
}


/* the phones block (ph, n frames) played at rate r into pstr; returns the frames made (about n * r) */
static int stretch(int n, double r) {
    if (pnew) { memset(prh, 0, sizeof prh); ppos = -HALF; pnew = 0; }
    memmove(prh, prh + n * 2, sizeof(float) * TAPS * 2);
    memcpy(prh + TAPS * 2, ph, sizeof(float) * n * 2);
    const float *x0 = prh + TAPS * 2;               /* frame 0 of this block */
    double st = 1.0 / r, x = ppos;
    float pk = 0;
    for (int i = 0; i < 2 * n; i++) { float a = fabsf(ph[i]); if (a > pk) pk = a; }
    int m = 0;
    while (x < n - HALF) {
        int k = (int)floor(x);
        float fp = (float)(x - k) * PH;
        int pi = (int)fp;
        if (pi >= PH) pi = PH - 1;
        float t = fp - pi, l = 0, rr = 0;
        const float *a = kern[pi], *b = kern[pi + 1], *s = x0 + (k - HALF + 1) * 2;
        for (int j = 0; j < TAPS; j++) {
            float w = a[j] + (b[j] - a[j]) * t;
            l += s[j * 2] * w; rr += s[j * 2 + 1] * w;
        }
        pstr[m * 2] = s16(l, pk > 1e-6f); pstr[m * 2 + 1] = s16(rr, pk > 1e-6f);
        m++;
        x += st;
    }
    ppos = x - n;
    return m;
}

#ifndef _WIN32
/* the audio thread: mix a block, write it to fd (pw-cat), repeat */
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_t th;
static volatile int running;
static int ofd, oblock;
static volatile int pfd = -1;
static int64_t pdrop;
static DjMix *om;

static double now_s(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec * 1e-9;
}

static volatile long atid;


/* 0.3.85: major page faults the audio thread took; and since the last djeng_diag(): the longest wait for
   mu, the longest mix (s) and the CPU time and major faults of that block (us) */
static int64_t dg_flt, dg_wait, dg_mix, dg_cpu, dg_mixflt, dg_mixmin;   /* 0.8.19: + minor faults */

static int64_t thread_cpu_us(void) {
    struct timespec t;
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t);
    return (int64_t)t.tv_sec * 1000000 + t.tv_nsec / 1000;
}

static int64_t thread_majflt(void) {
    struct rusage u;
    return getrusage(RUSAGE_THREAD, &u) ? 0 : u.ru_majflt;
}

static int64_t thread_minflt(void) {
    struct rusage u;
    return getrusage(RUSAGE_THREAD, &u) ? 0 : u.ru_minflt;
}

API void djeng_diag(int64_t *out) {
    out[0] = dg_flt; out[1] = dg_wait; out[2] = dg_mix; out[3] = dg_cpu; out[4] = dg_mixflt; out[5] = dg_mixmin;
    dg_wait = dg_mix = dg_cpu = dg_mixflt = dg_mixmin = 0;
}

static void *audio_loop(void *arg) {
    static int16_t buf[MAXN * 2];
    (void)arg;
    atid = syscall(SYS_gettid);
    double last = now_s();
    int warm = 20;                              /* the pipe fills at start: ignore the first gaps */
    while (running) {
        double t0 = now_s();
        int64_t c0 = thread_cpu_us(), f0 = thread_majflt(), m0 = thread_minflt();
        pthread_mutex_lock(&mu);
        int64_t waited = (int64_t)((now_s() - t0) * 1e6);
        if (waited > dg_wait) dg_wait = waited;
        djeng_mix(om, oblock, buf);
        const int16_t *rb = buf;
        if (om->split) {              /* 0.3.149: record the master side only, never the cue */
            static int16_t tap[MAXN * 2];
            int ch = om->split == 2 ? 0 : 1;
            for (int i = 0; i < oblock; i++) tap[i * 2] = tap[i * 2 + 1] = buf[i * 2 + ch];
            rb = tap;
        }
        rec_push(rb, oblock);         /* read-only tap; the write to ofd below is unchanged */
        pthread_mutex_unlock(&mu);
        double dt = now_s() - t0;
        int64_t flt = thread_majflt() - f0;
        dg_flt += flt;
        if ((int64_t)(dt * 1e6) > dg_mix) { dg_mix = (int64_t)(dt * 1e6); dg_cpu = thread_cpu_us() - c0; dg_mixflt = flt; dg_mixmin = thread_minflt() - m0; }
        om->busy = 0.9f * om->busy + 0.1f * (float)(dt / (oblock / OSR));
        if (dt > om->worst) om->worst = (float)dt;
        const char *p = (const char *)buf;
        size_t left = (size_t)oblock * 4;
        while (left) {
            ssize_t k = write(ofd, p, left);
            if (k < 0) {
                if (errno == EINTR) continue;
                running = 0;
                return 0;
            }
            p += k; left -= (size_t)k;
        }
        int pf = pfd;
        if (pf >= 0 && phon) {
            int q = 0, m = oblock;
            if (ioctl(pf, FIONREAD, &q) == 0) {
                double f = q / 4.0, pf0 = pfill;
                if (pf0 < 0) { pf0 = f; prate_i = 0; }
                pfill = pf0 + (f - pf0) * 0.002;                  /* ~6 s average: pw-cat reads in bursts */
                double e = (PTARGET - pfill) / PTARGET;           /* > 0: running dry, play more frames */
                prate_i += 1e-6 * e;                              /* slow and smooth: settles in ~20 s */
                if (prate_i > 0.03) prate_i = 0.03;
                if (prate_i < -0.03) prate_i = -0.03;
                double r = 1 + prate_i + 0.003 * e;
                if (r > 1.03) r = 1.03;
                if (r < 0.97) r = 0.97;
                prate = r;
            }
            m = stretch(oblock, prate);
            padj += m - oblock;
            if (q / 4 > 2 * PTARGET + 512) m = 0;               /* a backlog (pw-cat starting): skip, don't add latency */
            /* non-blocking (a block is under PIPE_BUF, so all or nothing): the headphones never hold up the master */
            ssize_t k = m > 0 ? write(pf, pstr, (size_t)m * 4) : 0;
            if (k < 0) {
                if (errno == EAGAIN || errno == EINTR) pdrop++;
                else { phon = 0; pfd = -1; }
            }
        }
        double t1 = now_s(), gap = t1 - last;
        last = t1;
        if (warm) { warm--; continue; }
        if (gap > om->gap) om->gap = (float)gap;
        if (gap > 0.045 && gap > fcntl(ofd, 1032 /* F_GETPIPE_SZ */) / 4 / OSR + 0.003) om->late++;
    }
    return 0;
}

/* the reader thread: keep each deck's ring filled from BEHIND before the play position to RING after */
static pthread_t rth;
static volatile int rrunning;

static int fill(int k) {
    Ring *r = &rg[k];
    DjDeck *d = &om->d[k];
    pthread_mutex_lock(&r->mu);
    int fd = r->fd;
    unsigned gen = r->gen;
    int64_t n = r->n;
    double p = d->jump_req ? d->jump : d->pos;
    double L = d->loop_e - d->loop_s;
    int inloop = d->loop_on && p >= d->loop_s - 1 && p < d->loop_e;
    int64_t want, pf = -1;
    if (inloop && L < RING - 4 * TAPS) {        /* 0.3.43: a loop that fits stays in the ring as it wraps */
        p = d->loop_s;
        want = (int64_t)p - 2 * TAPS;
    } else want = (int64_t)p - BEHIND;
    if (inloop && L >= RING - 4 * TAPS) {       /* too long for the ring: warm the cache at its start before each wrap */
        if (d->pos <= d->loop_e - 2 * SR) r->pf = -1;
        else if (r->pf != (int64_t)d->loop_s) pf = r->pf = (int64_t)d->loop_s;
    }
    if (want < 0) want = 0;
    int64_t pp = (int64_t)p - 2 * TAPS;         /* the oldest frame the play position still reads */
    if (pp < 0) pp = 0;
    if (fd < 0 || !r->buf || pp >= n) { pthread_mutex_unlock(&r->mu); return 0; }
    if (pp < r->lo || pp > r->hi) r->lo = r->hi = pp;   /* the play position left the ring: start again there */
    if (want < r->lo) want = r->lo;             /* 0.3.43: was a full reset, so a loop start or a short jump back flushed the ring */
    if (pf >= 0) {
        pthread_mutex_unlock(&r->mu);
        int64_t a0 = pf > 2 * TAPS ? pf - 2 * TAPS : 0;
        posix_fadvise(fd, (off_t)a0 * 4, (off_t)(2 * SR) * 4, POSIX_FADV_WILLNEED);
        return 1;
    }
    int64_t hi = r->hi;
    int64_t limit = want + RING;
    if (limit > n) limit = n;
    if (hi >= limit) { pthread_mutex_unlock(&r->mu); return 0; }
    int64_t c = CHUNK, off = hi & (RING - 1);
    if (hi + c > limit) c = limit - hi;
    if (off + c > RING) c = RING - off;
    if (r->lo < hi + c - RING) r->lo = hi + c - RING;          /* free the space we overwrite */
    pthread_mutex_unlock(&r->mu);
    ssize_t got = pread(fd, r->buf + off * 2, (size_t)c * 4, hi * 4);
    if (got < 4) return 0;
    pthread_mutex_lock(&r->mu);
    if (r->gen == gen && r->hi == hi) r->hi = hi + got / 4;
    pthread_mutex_unlock(&r->mu);
    return 1;
}

static void *reader_loop(void *arg) {
    (void)arg;
    while (rrunning) {
        int busy = 0;
        for (int k = 0; k < 2; k++) busy |= fill(k);
        if (!busy) { struct timespec ts = { 0, 10000000 }; nanosleep(&ts, 0); }
    }
    return 0;
}

static int locked;

static int lock_obj(struct dl_phdr_info *info, size_t size, void *data) {
    (void)size;
    if ((void *)info->dlpi_addr != data) return 0;
    for (int i = 0; i < info->dlpi_phnum; i++) {
        const ElfW(Phdr) *ph = &info->dlpi_phdr[i];
        if (ph->p_type == PT_LOAD && mlock((void *)(info->dlpi_addr + ph->p_vaddr), ph->p_memsz) == 0) locked++;
    }
    return 1;
}

/* 0.8.19: libm too (the EQ, filter and synth maths and their tables, 0.6 MB): on the card, with a video and a WAV
   being written, one fault there held a block for 128 ms */
static int lock_libm(struct dl_phdr_info *info, size_t size, void *data) {
    (void)size; (void)data;
    if (!info->dlpi_name || !strstr(info->dlpi_name, "/libm.so")) return 0;
    for (int i = 0; i < info->dlpi_phnum; i++) {
        const ElfW(Phdr) *ph = &info->dlpi_phdr[i];
        if (ph->p_type == PT_LOAD && mlock((void *)(info->dlpi_addr + ph->p_vaddr), ph->p_memsz) == 0) locked++;
    }
    return 1;
}

/* 0.8.19: and the pages of the libc calls the audio thread makes (not all of libc: the lock limit is 8 MB) */
static void lock_libc(void) {
    static const char *const fn[] = { "memcpy", "memset", "pthread_mutex_lock", "pthread_mutex_unlock", "write",
                                      "clock_gettime", "syscall", "getrusage", "ioctl", "__errno_location", "fmod",
                                      "nanosleep" };
    for (size_t i = 0; i < sizeof fn / sizeof *fn; i++) {
        void *a = dlsym(RTLD_DEFAULT, fn[i]);
        if (a && mlock((void *)((uintptr_t)a & ~(uintptr_t)4095), 8192) == 0) locked++;
    }
}

/* 0.8.19: the audio thread runs on its own locked stack, so a swapped-out stack page cannot stall it either */
#define ASTACK (256 << 10)
static void *astack;

/* pin what the audio thread touches (our code and buffers, the rings, the shared struct) so it is never swapped */
static void pin(DjMix *m) {
    Dl_info di;
    if (dladdr((void *)djeng_mix, &di)) dl_iterate_phdr(lock_obj, di.dli_fbase);
    dl_iterate_phdr(lock_libm, 0);
    lock_libc();
    if (!astack && posix_memalign(&astack, 4096, ASTACK)) astack = 0;
    if (astack) { memset(astack, 0, ASTACK); if (mlock(astack, ASTACK) == 0) locked++; }
    if (mlock(m, sizeof *m) == 0) locked++;
    for (int k = 0; k < 2; k++) {
        if (!rg[k].buf) {
            if (posix_memalign((void **)&rg[k].buf, 4096, (size_t)RING * 4)) rg[k].buf = 0;
            else memset(rg[k].buf, 0, (size_t)RING * 4);
        }
        if (rg[k].buf) {
            if (mlock(rg[k].buf, (size_t)RING * 4) == 0) locked++;
        }
    }
}

/* 0.3.105: the same .pcm only got longer (call with djeng_lock held): keep what the ring already holds, so a
   playing deck never falls back to the card. gen++ drops a read still in flight on a replaced fd. */
API void djeng_grow(int k, int fd, int64_t n) {
    Ring *r = &rg[k & 1];
    pthread_mutex_lock(&r->mu);
    if (fd < 0 || r->fd < 0 || n < r->n) { r->lo = r->hi = 0; r->pf = -1; }
    r->fd = fd; r->n = n; r->gen++;
    pthread_mutex_unlock(&r->mu);
}

/* a deck's track changed (call with djeng_lock held): fd of its .pcm (or -1) and its length in frames */
API void djeng_track(int k, int fd, int64_t n) {
    Ring *r = &rg[k & 1];
    pthread_mutex_lock(&r->mu);
    r->fd = fd; r->n = n; r->lo = r->hi = 0; r->pf = -1; r->gen++;
    pthread_mutex_unlock(&r->mu);
}

/* 0.3.107: all the mixer must see change at once, under the mutex, without the caller ever holding it.
   flags: 1 = the same .pcm only longer, 2 = reset the deck's DSP. bg: NULL or { bpm, grid0 } */
API void djeng_swap(DjMix *m, int k, const int16_t *pcm, int64_t n, int fd, int flags, const double *bg) {
    pthread_mutex_lock(&mu);
    DjDeck *d = &m->d[k & 1];
    d->pcm = pcm; d->n = n;
    if (bg) { d->bpm = bg[0]; d->grid0 = bg[1]; }
    if (flags & 1) djeng_grow(k, fd, n);
    else djeng_track(k, fd, n);
    if (flags & 2) djeng_reset(m, k & 1);
    pthread_mutex_unlock(&mu);
}

/* stats: hits A, misses A, hits B, misses B (blocks played from the ring / not), pinned regions,
   headphone blocks dropped, headphone fd (-1 after the device went away), frames added (-dropped)
   to follow the headphone card's clock */
API void djeng_ringstats(int64_t *out) {
    for (int k = 0; k < 2; k++) { out[k * 2] = rg[k].hits; out[k * 2 + 1] = rg[k].misses; }
    out[4] = locked;
    out[5] = pdrop;
    out[6] = pfd;
    out[7] = padj;
    out[8] = (int64_t)pfill;
    out[9] = (int64_t)((prate - 1) * 1e6);
}

/* headphones to a second output: fd of its (non-blocking) pipe, or -1 for off */
API void djeng_ptarget(int extra) { ptarget = PTARGET0 + (extra < 0 ? 0 : extra > 8192 ? 8192 : extra); }

API void djeng_phones(int fd) { pfill = -1; pnew = 1; pfd = fd; phon = fd >= 0; }

static int made;                    /* th was created and not yet joined */

API int djeng_start(DjMix *m, int fd, int block) {
    if (!inited) init();
    if (running) return 0;
    memset(&syn, 0, sizeof syn);                /* 0.7.0: a fresh engine starts with a silent 303 */
    syn.live_note = -1;
    if (made) { pthread_join(th, 0); made = 0; }
    if (rrunning) { rrunning = 0; pthread_join(rth, 0); }
    om = m; ofd = fd; oblock = block > MAXN ? MAXN : block;
    pin(m);
    rrunning = 1;
    if (pthread_create(&rth, 0, reader_loop, 0)) rrunning = 0;
    running = 1;
    pthread_attr_t at, *pa = 0;
    if (astack && pthread_attr_init(&at) == 0) {
        if (pthread_attr_setstack(&at, astack, ASTACK) == 0) pa = &at;
        else pthread_attr_destroy(&at);
    }
    int bad = pthread_create(&th, pa, audio_loop, 0);
    if (pa) pthread_attr_destroy(pa);
    if (bad) { running = 0; return -1; }
    made = 1;
    struct sched_param sp = { .sched_priority = 20 };
    if (pthread_setschedparam(th, SCHED_FIFO, &sp) == 0) return 1;   /* real-time if allowed */
    return 0;
}

API void djeng_stop(void) {
    if (rrunning) { rrunning = 0; pthread_join(rth, 0); }
    running = 0;
    if (made) { pthread_join(th, 0); made = 0; }
}

/* the audio thread's id (0 until it runs), so the app can ask rtkit to make it real-time */
API long djeng_tid(void) { return atid; }

API void djeng_lock(void) { pthread_mutex_lock(&mu); }
API void djeng_unlock(void) { pthread_mutex_unlock(&mu); }
#endif
