/*
 * zjmux - a tiny MP4 muxer for a raw H.264 stream plus WAV/MP3 audio.
 *
 *   zjmux <video.h264> <fps> <vskip> <audio> <askip> <total> <out.mp4>
 *
 * It exists so saving a recording does not need ffmpeg (and its 213 shared
 * libraries) on the board.  One file, C99, no build-time dependencies; the
 * WAV path loads libmp3lame with dlopen() at run time.
 *
 * The video is Annex B H.264: pictures are grouped exactly like count_pics()
 * in czdj.py (a NAL of type 1 or 5 with first_mb_in_slice == 0 starts one).
 * Samples in the MP4 are AVCC (4-byte lengths); SPS/PPS/AUD/SEI stay out of
 * the samples and SPS/PPS go into avcC.
 */
#define _FILE_OFFSET_BITS 64
#ifndef _WIN32
#define _GNU_SOURCE             /* sync_file_range(), clock_gettime(), posix_fadvise() */
#endif
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <stdarg.h>
#include <ctype.h>
#include <errno.h>

#ifdef _WIN32
#include <io.h>
#define fseeko _fseeki64
#define ftello _ftelli64
#else
#include <unistd.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <time.h>
#if defined(__linux__)
#include <sys/sendfile.h>       /* sendfile(): the copy_file_range() fallback */
#endif
#endif

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef int64_t i64;

#define V_TIMESCALE 90000
#define A_TIMESCALE 48000
#define MP3_FRAME 1152
#define MOVIE_TIMESCALE 1000

static int errf(const char *fmt, ...)
{
    va_list ap;
    fputs("zjmux: ", stderr);
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
    return -1;
}

static void *xmalloc(size_t n)
{
    void *p = malloc(n ? n : 1);
    if (!p) {
        fprintf(stderr, "zjmux: out of memory\n");
        exit(1);
    }
    return p;
}

static void *xrealloc(void *p, size_t n)
{
    void *q = realloc(p, n ? n : 1);
    if (!q) {
        fprintf(stderr, "zjmux: out of memory\n");
        exit(1);
    }
    return q;
}

static i64 rnd(double x)
{
    return (i64)(x >= 0 ? x + 0.5 : x - 0.5);
}

static int parse_num(const char *s, double *out)
{
    char *end;
    double v;
    if (!s || !*s)
        return -1;
    errno = 0;
    v = strtod(s, &end);
    if (end == s || *end || v != v || v < -1e12 || v > 1e12)
        return -1;
    *out = v;
    return 0;
}

static int has_ext(const char *p, const char *ext)
{
    size_t a = strlen(p), b = strlen(ext), i;
    if (a < b)
        return 0;
    p += a - b;
    for (i = 0; i < b; i++) {
        if (tolower((unsigned char)p[i]) != tolower((unsigned char)ext[i]))
            return 0;
    }
    return 1;
}

static int read_at(FILE *f, i64 off, void *buf, size_t n)
{
    if (fseeko(f, off, SEEK_SET) != 0)
        return -1;
    return fread(buf, 1, n, f) == n ? 0 : -1;
}

static i64 file_size(FILE *f)
{
    i64 n;
    if (fseeko(f, 0, SEEK_END) != 0)
        return -1;
    n = (i64)ftello(f);
    if (fseeko(f, 0, SEEK_SET) != 0)
        return -1;
    return n;
}

/* ------------------------------------------------------------------ */
/* i/o hints and pacing                                                */
/*
 * The save runs beside the playing app on a board with ~60 MB to spare, so a
 * burst of encoding plus page-cache growth costs frames.  Two things keep it
 * cheap: the file pages are advised away as soon as they are behind us, and
 * the encode is spread over (a little more than) the audio's own length.
 * Neither touches the bytes that come out; CZDJ_MUXPACE=0 is the old, unpaced
 * behaviour, >1 is slower than realtime.
 */
#define OUT_BURST (1024 * 1024)     /* start writeback of the output this often */
#define WAV_BURST (1024 * 1024)     /* advise the WAV input this often */
#define WAV_KEEP 32768              /* the chunk just read stays cached */

static i64 now_us(void)
{
#ifdef _WIN32
    return 0;
#else
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (i64)ts.tv_sec * 1000000 + ts.tv_nsec / 1000;
#endif
}

static double mux_pace(void)
{
    const char *s = getenv("CZDJ_MUXPACE");
    double v;
    if (!s || !*s)
        return 1.5;
    if (parse_num(s, &v) != 0 || v < 0)
        return 1.5;
    return v;
}

/* a switch in the environment: on unless it is set to 0 */
static int env_on(const char *name)
{
    const char *s = getenv(name);
    double v;
    if (!s || !*s)
        return 1;
    if (parse_num(s, &v) != 0)
        return 1;
    return v != 0;
}

/* sleep until `samples` of audio since t0 fit in wall_time * pace */
static void pace_wait(double pace, i64 samples, i64 t0)
{
#ifndef _WIN32
    i64 want, wait;
    if (pace <= 0 || samples <= 0)
        return;
    want = (i64)((double)samples * 1000000.0 / ((double)A_TIMESCALE * pace));
    wait = t0 + want - now_us();
    if (wait > 2000000)
        wait = 2000000;         /* a tiny pace must not look like a hang */
    while (wait > 0) {
        struct timespec ts;
        ts.tv_sec = (time_t)(wait / 1000000);
        ts.tv_nsec = (long)(wait % 1000000) * 1000;
        if (nanosleep(&ts, NULL) == 0)
            return;
        if (errno != EINTR)
            return;
        wait = t0 + want - now_us();
    }
#else
    (void)pace;
    (void)samples;
    (void)t0;
#endif
}

/* [off, off+len) is not needed again: let the kernel free those pages */
static void adv_drop(FILE *f, i64 off, i64 len)
{
#ifdef __linux__
    int fd = fileno(f);
    if (fd >= 0 && len > 0)
        posix_fadvise(fd, (off_t)off, (off_t)len, POSIX_FADV_DONTNEED);
#else
    (void)f;
    (void)off;
    (void)len;
#endif
}

/* this file is read front to back: let readahead run ahead */
static void adv_seq(FILE *f)
{
#ifdef __linux__
    int fd = fileno(f);
    if (fd >= 0)
        posix_fadvise(fd, 0, 0, POSIX_FADV_SEQUENTIAL);
#else
    (void)f;
#endif
}

/* start writeback of a range just written, without waiting for it */
static void out_sync(int fd, i64 off, i64 len)
{
#if defined(__linux__) && defined(SYNC_FILE_RANGE_WRITE)
    if (fd >= 0 && len > 0)
        sync_file_range(fd, (off_t)off, (off_t)len, SYNC_FILE_RANGE_WRITE);
#else
    (void)fd;
    (void)off;
    (void)len;
#endif
}

typedef struct {
    i64 synced;                 /* end of the output already handed to writeback */
    i64 dropped;                /* end of the output already advised away */
} OutHint;

/* ------------------------------------------------------------------ */
/* the output file                                                     */
/*
 * The payload is gathered in a page aligned block and the block reaches the
 * file in one write, so no sample is copied twice and the write sizes are
 * known.  With ZJMUX_DIRECT the file is also opened O_DIRECT: those writes
 * land on the device without filling the page cache of a board that is still
 * playing audio.  Only whole blocks use the O_DIRECT fd; the unaligned tail
 * at the end of the movie, and every header patched after the fact, take the
 * normal buffered handle on the same file.  ZJMUX_DIRECT=0, or a filesystem
 * without O_DIRECT (vfat, exFAT), keeps the plain fwrite.
 */
#define OUT_BLK (256 * 1024)    /* staging block, a multiple of 4096 */

typedef struct {
    FILE *f;                    /* the normal, buffered handle, always open */
    int dfd;                    /* O_DIRECT fd on the same file, -1: unused */
    u8 *blk;                    /* OUT_BLK bytes, page aligned, the tail */
    size_t n;                   /* bytes staged in blk */
    i64 at;                     /* file offset of blk[0] */
    int copy;                   /* ZJMUX_COPYRANGE: copy inside the kernel */
} Out;

#ifndef _WIN32
/* all of p at an offset, without touching the stream position */
static int put_at(int fd, const void *p, size_t n, i64 off)
{
    while (n) {
        ssize_t w = pwrite(fd, p, n, (off_t)off);
        if (w < 0 && errno == EINTR)
            continue;
        if (w <= 0)
            return -1;
        p = (const u8 *)p + w;
        n -= (size_t)w;
        off += w;
    }
    return 0;
}

/* back to plain buffered writes: the O_DIRECT fd said no */
static int out_plain(Out *o)
{
    int rc = 0;
    if (fseeko(o->f, (off_t)o->at, SEEK_SET) != 0)
        rc = -1;
    if (rc == 0 && o->n && fwrite(o->blk, 1, o->n, o->f) != o->n)
        rc = -1;
    o->n = 0;
    if (o->dfd >= 0)
        close(o->dfd);
    o->dfd = -1;
    free(o->blk);
    o->blk = NULL;
    return rc;
}

/* one whole staging block to the O_DIRECT fd */
static int out_block(Out *o)
{
    if (put_at(o->dfd, o->blk, o->n, o->at) != 0) {
        if (errno != EINVAL || out_plain(o) != 0)
            return -1;
        return 0;
    }
    o->at += (i64)o->n;
    o->n = 0;
    return 0;
}

/* everything staged is in the file now */
static int out_spill(Out *o)
{
    size_t k;
    if (o->n == 0)
        return 0;
    k = o->n & ~(size_t)4095;
    if (k && put_at(o->dfd, o->blk, k, o->at) != 0) {
        if (errno != EINVAL || out_plain(o) != 0)
            return -1;
        return 0;
    }
    if (o->n > k && put_at(fileno(o->f), o->blk + k, o->n - k, o->at + (i64)k) != 0)
        return -1;
    o->at += (i64)o->n;
    o->n = 0;
    return 0;
}
#endif

static int out_open(Out *o, const char *path)
{
    memset(o, 0, sizeof(*o));
    o->dfd = -1;
    o->copy = env_on("ZJMUX_COPYRANGE");
    o->f = fopen(path, "wb");
    if (!o->f)
        return -1;
#ifndef _WIN32
    if (env_on("ZJMUX_DIRECT")) {
        int fd = -1;
        void *p = NULL;
#ifdef O_DIRECT
        fd = open(path, O_WRONLY | O_DIRECT);
#endif
        if (fd >= 0 && posix_memalign(&p, 4096, OUT_BLK) == 0) {
            o->dfd = fd;
            o->blk = (u8 *)p;
        } else {
            if (fd >= 0)
                close(fd);
            free(p);            /* no O_DIRECT here: buffered, silently */
        }
    }
#endif
    return 0;
}

static void out_close(Out *o)
{
#ifndef _WIN32
    if (o->dfd >= 0)
        close(o->dfd);
#endif
    o->dfd = -1;
    free(o->blk);
    o->blk = NULL;
    if (o->f)
        fclose(o->f);
    o->f = NULL;
}

static int out_write(Out *o, const void *p, size_t n)
{
#ifndef _WIN32
    if (o->blk) {
        while (n) {
            size_t k = OUT_BLK - o->n;
            if (k > n)
                k = n;
            memcpy(o->blk + o->n, p, k);
            o->n += k;
            p = (const u8 *)p + k;
            n -= k;
            if (o->n == OUT_BLK && out_block(o) != 0)
                return -1;
            if (!o->blk)        /* it went plain below: no more staging */
                return fwrite(p, 1, n, o->f) == n ? 0 : -1;
        }
        return 0;
    }
#endif
    return fwrite(p, 1, n, o->f) == n ? 0 : -1;
}

static i64 out_tell(Out *o)
{
    if (o->blk)
        return o->at + (i64)o->n;
    return (i64)ftello(o->f);
}

/* a size or an offset written into a header after the fact */
static int out_patch(Out *o, i64 off, const void *p, size_t n)
{
#ifndef _WIN32
    if (o->blk) {
        if (off >= o->at) {
            /* the header is still part of the block being gathered */
            if (off + (i64)n > o->at + (i64)o->n)
                return -1;
            memcpy(o->blk + (size_t)(off - o->at), p, n);
            return 0;
        }
        return put_at(fileno(o->f), p, n, off);   /* never the O_DIRECT fd */
    }
#endif
    {
        i64 end = (i64)ftello(o->f);
        if (end < 0 || fseeko(o->f, (off_t)off, SEEK_SET) != 0 ||
            fwrite(p, 1, n, o->f) != n || fseeko(o->f, (off_t)end, SEEK_SET) != 0)
            return -1;
    }
    return 0;
}

static int out_finish(Out *o)
{
#ifndef _WIN32
    if (o->blk && out_spill(o) != 0)
        return -1;
#endif
    return fflush(o->f) == 0 ? 0 : -1;
}

static void out_hint(Out *o, i64 pos, OutHint *h)
{
    if (pos - h->synced < OUT_BURST)
        return;
    out_sync(fileno(o->f), h->synced, pos - h->synced);
    adv_drop(o->f, h->dropped, h->synced - h->dropped);   /* the range before this one */
    h->dropped = h->synced;
    h->synced = pos;
}

/* ------------------------------------------------------------------ */
/* growable byte buffer, for the moov box                               */

typedef struct {
    u8 *p;
    size_t n, cap;
} Buf;

static void b_need(Buf *b, size_t k)
{
    size_t c;
    if (b->n + k <= b->cap)
        return;
    c = b->cap ? b->cap : 256;
    while (c < b->n + k)
        c *= 2;
    b->p = xrealloc(b->p, c);
    b->cap = c;
}

static void b_u8(Buf *b, unsigned v)
{
    b_need(b, 1);
    b->p[b->n++] = (u8)(v & 255);
}

static void b_u16(Buf *b, unsigned v)
{
    b_u8(b, v >> 8);
    b_u8(b, v);
}

static void b_u24(Buf *b, unsigned v)
{
    b_u8(b, v >> 16);
    b_u8(b, v >> 8);
    b_u8(b, v);
}

static void b_u32(Buf *b, u32 v)
{
    b_u16(b, v >> 16);
    b_u16(b, v & 0xFFFF);
}

static void b_bytes(Buf *b, const void *p, size_t n)
{
    b_need(b, n);
    memcpy(b->p + b->n, p, n);
    b->n += n;
}

static void b_zeros(Buf *b, size_t n)
{
    b_need(b, n);
    memset(b->p + b->n, 0, n);
    b->n += n;
}

static void b_patch_u32(Buf *b, size_t at, u32 v)
{
    b->p[at] = (u8)(v >> 24);
    b->p[at + 1] = (u8)(v >> 16);
    b->p[at + 2] = (u8)(v >> 8);
    b->p[at + 3] = (u8)v;
}

static size_t box_begin(Buf *b, const char *type)
{
    size_t at = b->n;
    b_u32(b, 0);
    b_bytes(b, type, 4);
    return at;
}

static void box_end(Buf *b, size_t at)
{
    b_patch_u32(b, at, (u32)(b->n - at));
}

static size_t fullbox_begin(Buf *b, const char *type, unsigned ver, unsigned flags)
{
    size_t at = box_begin(b, type);
    b_u8(b, ver);
    b_u24(b, flags);
    return at;
}

static void b_matrix(Buf *b)
{
    b_u32(b, 0x00010000);
    b_u32(b, 0);
    b_u32(b, 0);
    b_u32(b, 0);
    b_u32(b, 0x00010000);
    b_u32(b, 0);
    b_u32(b, 0);
    b_u32(b, 0);
    b_u32(b, 0x40000000);
}

/* ------------------------------------------------------------------ */
/* buffered sequential reader (the H.264 scan never maps the file)      */

typedef struct {
    FILE *f;
    u8 *buf;
    size_t cap, len, pos;
    int eof, bad;
} Rd;

static int rd_getc(Rd *r)
{
    if (r->pos >= r->len) {
        if (r->eof)
            return -1;
        r->len = fread(r->buf, 1, r->cap, r->f);
        r->pos = 0;
        if (r->len == 0) {
            if (ferror(r->f))
                r->bad = 1;
            r->eof = 1;
            return -1;
        }
    }
    return r->buf[r->pos++];
}

/* ------------------------------------------------------------------ */
/* H.264 Annex B scan: NAL refs and pictures                            */

typedef struct {
    i64 off;
    u32 len;
} NalRef;

typedef struct {
    u32 first;                  /* first NAL in the global array */
    u32 count;
    int idr;
} Pic;

typedef struct {
    NalRef *nals;
    int nnals, capnals;
    Pic *pics;
    int npics, cappics;
    NalRef sps, pps;
} VScan;

static void vs_add_nal(VScan *v, i64 off, u32 len, const u8 *hdr, int hdr_n)
{
    unsigned type = hdr_n > 0 ? (hdr[0] & 31) : 0;
    int first_mb = hdr_n > 1 && (hdr[1] & 0x80);

    if (len == 0)
        return;
    if (type == 7 && v->sps.len == 0) {
        v->sps.off = off;
        v->sps.len = len;
        return;
    }
    if (type == 8 && v->pps.len == 0) {
        v->pps.off = off;
        v->pps.len = len;
        return;
    }
    if (type != 1 && type != 5)
        return;

    if (first_mb) {
        if (v->npics > 0)
            v->pics[v->npics - 1].count = (u32)(v->nnals - (int)v->pics[v->npics - 1].first);
        if (v->npics == v->cappics) {
            v->cappics = v->cappics ? v->cappics * 2 : 64;
            v->pics = xrealloc(v->pics, sizeof(Pic) * (size_t)v->cappics);
        }
        v->pics[v->npics].first = (u32)v->nnals;
        v->pics[v->npics].count = 0;
        v->pics[v->npics].idr = type == 5;
        v->npics++;
    }
    if (v->npics == 0)
        return;                 /* a continuation slice before any picture */
    if (v->nnals == v->capnals) {
        v->capnals = v->capnals ? v->capnals * 2 : 1024;
        v->nals = xrealloc(v->nals, sizeof(NalRef) * (size_t)v->capnals);
    }
    v->nals[v->nnals].off = off;
    v->nals[v->nnals].len = len;
    v->nnals++;
}

static int scan_video(const char *path, VScan *v)
{
    FILE *f;
    Rd r;
    i64 pos = 0, nal_start = -1;
    int zeros = 0, hdr_n = 0;
    u8 hdr[2];
    int c;

    memset(v, 0, sizeof(*v));
    f = fopen(path, "rb");
    if (!f)
        return errf("cannot open %s", path);
    r.f = f;
    r.cap = 1u << 20;
    r.buf = xmalloc(r.cap);
    r.len = r.pos = 0;
    r.eof = r.bad = 0;

    while ((c = rd_getc(&r)) >= 0) {
        if (c == 0) {
            zeros++;
        } else if (c == 1 && zeros >= 2) {
            if (nal_start >= 0) {
                i64 end = pos - zeros;      /* trailing zeros belong to the start code */
                if (end > nal_start)
                    vs_add_nal(v, nal_start, (u32)(end - nal_start), hdr, hdr_n);
            }
            nal_start = pos + 1;
            zeros = 0;
            hdr_n = 0;
        } else {
            zeros = 0;
            if (nal_start >= 0 && hdr_n < 2)
                hdr[hdr_n++] = (u8)c;
        }
        pos++;
    }
    if (nal_start >= 0) {
        i64 end = pos - zeros;
        if (end > nal_start)
            vs_add_nal(v, nal_start, (u32)(end - nal_start), hdr, hdr_n);
    }
    if (r.bad) {
        free(r.buf);
        fclose(f);
        return errf("read error in %s", path);
    }
    free(r.buf);
    fclose(f);
    if (v->npics > 0)
        v->pics[v->npics - 1].count = (u32)(v->nnals - (int)v->pics[v->npics - 1].first);
    return 0;
}

/* ------------------------------------------------------------------ */
/* SPS: width/height + avcC                                            */

typedef struct {
    const u8 *p;
    size_t nbits;
    size_t bit;
    int err;
} Br;

static u32 br_u(Br *b, int n)
{
    u32 v = 0;
    int i;
    for (i = 0; i < n; i++) {
        if (b->bit >= b->nbits) {
            b->err = 1;
            return 0;
        }
        v = (v << 1) | ((b->p[b->bit >> 3] >> (7 - (b->bit & 7))) & 1);
        b->bit++;
    }
    return v;
}

static u32 br_ue(Br *b)
{
    int zeros = 0;
    while (!b->err && br_u(b, 1) == 0) {
        zeros++;
        if (zeros > 31) {
            b->err = 1;
            return 0;
        }
    }
    if (zeros == 0)
        return 0;
    return ((1u << zeros) - 1) + br_u(b, zeros);
}

static int br_se(Br *b)
{
    u32 v = br_ue(b);
    if (v & 1)
        return (int)((v + 1) / 2);
    return -(int)(v / 2);
}

static void skip_scaling_list(Br *b, int size)
{
    int last = 8, next = 8, j;
    for (j = 0; j < size; j++) {
        if (next != 0) {
            int delta = br_se(b);
            next = (last + delta + 256) % 256;
        }
        if (next != 0)
            last = next;
    }
}

static int sps_dimensions(const u8 *sps, u32 len, int *w, int *h)
{
    Br b;
    int profile, chroma = 1, i, n, poc, fmo;
    int wm, hm, cl = 0, cr = 0, ct = 0, cb = 0;
    int subw, subh;

    if (len < 4)
        return -1;
    b.p = sps + 1;              /* skip the NAL header */
    b.nbits = (size_t)(len - 1) * 8;
    b.bit = 0;
    b.err = 0;

    profile = (int)br_u(&b, 8);
    br_u(&b, 8);
    br_u(&b, 8);
    br_ue(&b);                  /* seq_parameter_set_id */
    if (profile == 100 || profile == 110 || profile == 122 || profile == 244 ||
        profile == 44 || profile == 83 || profile == 86 || profile == 118 ||
        profile == 128 || profile == 138 || profile == 139 || profile == 134 ||
        profile == 135) {
        chroma = (int)br_ue(&b);
        if (chroma == 3)
            br_u(&b, 1);
        br_ue(&b);              /* bit_depth_luma_minus8 */
        br_ue(&b);              /* bit_depth_chroma_minus8 */
        br_u(&b, 1);            /* qpprime_y_zero_transform_bypass_flag */
        if (br_u(&b, 1)) {      /* seq_scaling_matrix_present_flag */
            n = chroma != 3 ? 8 : 12;
            for (i = 0; i < n; i++) {
                if (br_u(&b, 1))
                    skip_scaling_list(&b, i < 6 ? 16 : 64);
            }
        }
    }
    br_ue(&b);                  /* log2_max_frame_num_minus4 */
    poc = (int)br_ue(&b);
    if (poc == 0) {
        br_ue(&b);
    } else if (poc == 1) {
        br_u(&b, 1);
        br_se(&b);
        br_se(&b);
        n = (int)br_ue(&b);
        for (i = 0; i < n; i++)
            br_se(&b);
    }
    br_ue(&b);                  /* max_num_ref_frames */
    br_u(&b, 1);                /* gaps_in_frame_num_value_allowed_flag */
    wm = (int)br_ue(&b) + 1;
    hm = (int)br_ue(&b) + 1;
    fmo = (int)br_u(&b, 1);
    if (!fmo)
        br_u(&b, 1);            /* mb_adaptive_frame_field_flag */
    br_u(&b, 1);                /* direct_8x8_inference_flag */
    if (br_u(&b, 1)) {          /* frame_cropping_flag */
        cl = (int)br_ue(&b);
        cr = (int)br_ue(&b);
        ct = (int)br_ue(&b);
        cb = (int)br_ue(&b);
    }
    if (b.err)
        return -1;

    subw = (chroma == 1 || chroma == 2) ? 2 : 1;
    subh = chroma == 1 ? 2 : 1;
    *w = wm * 16 - (cl + cr) * subw;
    *h = (2 - fmo) * hm * 16 - (ct + cb) * subh * (2 - fmo);
    if (*w <= 0 || *h <= 0)
        return -1;
    return 0;
}

/* ------------------------------------------------------------------ */
/* MP3 frames                                                          */

typedef struct {
    int version, layer, bitrate, samplerate, padding, mode, frame_len;
} Mp3Hdr;

static const int mp3_bitrates[15] = {
    0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320
};
static const int mp3_rates[3] = { 44100, 48000, 32000 };

static int mp3_header(const u8 *h, Mp3Hdr *o)
{
    int bi, si;
    if (h[0] != 0xFF || (h[1] & 0xE0) != 0xE0)
        return -1;
    o->version = (h[1] >> 3) & 3;
    o->layer = (h[1] >> 1) & 3;
    bi = (h[2] >> 4) & 15;
    si = (h[2] >> 2) & 3;
    o->padding = (h[2] >> 1) & 1;
    o->mode = (h[3] >> 6) & 3;
    if (o->version != 3 || o->layer != 1 || bi == 0 || bi == 15 || si == 3)
        return -1;
    o->bitrate = mp3_bitrates[bi];
    o->samplerate = mp3_rates[si];
    o->frame_len = 144 * o->bitrate * 1000 / o->samplerate + o->padding;
    if (o->frame_len < 4)
        return -1;
    return 0;
}

typedef struct {
    i64 off;
    u32 size;
} FrameRef;

static int scan_mp3(const char *path, FrameRef **out, int *nout)
{
    FILE *f;
    i64 size, pos = 0;
    u8 h[4], tag[4], id3[10];
    FrameRef *fr = NULL;
    int n = 0, cap = 0;

    f = fopen(path, "rb");
    if (!f)
        return errf("cannot open %s", path);
    size = file_size(f);
    if (size < 0)
        goto bad;

    if (size >= 10 && read_at(f, 0, id3, 10) == 0 && memcmp(id3, "ID3", 3) == 0) {
        i64 skip = 10 + ((i64)(id3[6] & 0x7F) << 21) + ((i64)(id3[7] & 0x7F) << 14) +
                   ((i64)(id3[8] & 0x7F) << 7) + (id3[9] & 0x7F);
        if (id3[5] & 0x10)
            skip += 10;         /* footer */
        pos = skip;
    }
    while (pos + 4 <= size) {
        Mp3Hdr mh;
        int crc, side;
        i64 xoff;
        if (read_at(f, pos, h, 4) != 0)
            goto bad;
        if (h[0] == 'T' && h[1] == 'A' && h[2] == 'G')
            break;              /* ID3v1 */
        if (mp3_header(h, &mh) != 0) {
            pos++;              /* tolerate padding between tags and frames */
            continue;
        }
        if (pos + mh.frame_len > size)
            break;
        if (mh.samplerate != A_TIMESCALE)
            goto bad;
        crc = (h[1] & 1) ? 0 : 2;
        side = mh.mode == 3 ? 17 : 32;
        xoff = pos + 4 + crc + side;
        if (read_at(f, xoff, tag, 4) == 0 &&
            (memcmp(tag, "Xing", 4) == 0 || memcmp(tag, "Info", 4) == 0)) {
            pos += mh.frame_len;        /* encoder header frame */
            continue;
        }
        if (n == cap) {
            cap = cap ? cap * 2 : 2048;
            fr = xrealloc(fr, sizeof(FrameRef) * (size_t)cap);
        }
        fr[n].off = pos;
        fr[n].size = (u32)mh.frame_len;
        n++;
        pos += mh.frame_len;
    }
    fclose(f);
    if (n == 0) {
        free(fr);
        return errf("no MP3 frames in %s", path);
    }
    *out = fr;
    *nout = n;
    return 0;

bad:
    fclose(f);
    free(fr);
    return errf("cannot parse MP3 %s", path);
}

/* ------------------------------------------------------------------ */
/* WAV -> MP3 (libmp3lame via dlopen)                                   */

#ifndef _WIN32
typedef struct lame_global_struct lame_global_flags;
typedef lame_global_flags *(*fn_init)(void);
typedef int (*fn_int1)(lame_global_flags *, int);
typedef int (*fn_params)(lame_global_flags *);
typedef int (*fn_encode)(lame_global_flags *, short int[], int, unsigned char *, int);
typedef int (*fn_flush)(lame_global_flags *, unsigned char *, int);
typedef int (*fn_delay)(const lame_global_flags *);
typedef int (*fn_close)(lame_global_flags *);

static fn_init p_lame_init;
static fn_int1 p_lame_set_in_samplerate, p_lame_set_num_channels, p_lame_set_brate,
    p_lame_set_quality, p_lame_set_bWriteVbrTag;
static fn_params p_lame_init_params;
static fn_encode p_lame_encode_buffer_interleaved;
static fn_flush p_lame_encode_flush;
static fn_delay p_lame_get_encoder_delay;
static fn_close p_lame_close;

typedef struct {
    FILE *wav;
    i64 data_off, avail, skip, take, fed, adv;
    lame_global_flags *gfp;
    int delay;
    u8 in[32768];
    u8 out[65536];
    u8 carry[65536 + 8192];      /* lame's bytes not yet cut into whole frames */
    int carry_n;
} WavEnc;
#endif

/* ------------------------------------------------------------------ */
/* output samples                                                      */

typedef struct {
    u64 size;
    u32 dur;
    int idr;
    i64 start;                  /* relative to vskip, in 90 kHz ticks */
    i64 offset;                 /* chunk offset in the file */
} VSamp;

typedef struct {
    u32 size;
    u32 dur;
    i64 offset;
} ASamp;

typedef struct {
    Out *out;
    VSamp *v;
    int nv, cv;
    ASamp *a;
    int na, ca;
} Mux;

static void mux_add_v(Mux *m, u64 size, u32 dur, int idr, i64 start, i64 offset)
{
    if (m->nv == m->cv) {
        m->cv = m->cv ? m->cv * 2 : 64;
        m->v = xrealloc(m->v, sizeof(VSamp) * (size_t)m->cv);
    }
    m->v[m->nv].size = size;
    m->v[m->nv].dur = dur;
    m->v[m->nv].idr = idr;
    m->v[m->nv].start = start;
    m->v[m->nv].offset = offset;
    m->nv++;
}

static void mux_add_a(Mux *m, u32 size, i64 offset)
{
    if (m->na == m->ca) {
        m->ca = m->ca ? m->ca * 2 : 256;
        m->a = xrealloc(m->a, sizeof(ASamp) * (size_t)m->ca);
    }
    m->a[m->na].size = size;
    m->a[m->na].dur = MP3_FRAME;
    m->a[m->na].offset = offset;
    m->na++;
}

static int write_raw(Out *o, const void *p, size_t n)
{
    return out_write(o, p, n);
}

static void be32(u8 *b, u32 v)
{
    b[0] = (u8)(v >> 24);
    b[1] = (u8)(v >> 16);
    b[2] = (u8)(v >> 8);
    b[3] = (u8)v;
}

static int write_be32(Out *o, u32 v)
{
    u8 b[4];
    be32(b, v);
    return write_raw(o, b, 4);
}

/* move len bytes of the input to the output inside the kernel, without
   passing them through a buffer of ours; returns how many it managed, a
   short count (and 0) leaving the rest to the caller */
static u32 copy_kernel(int ofd, int ifd, i64 off, i64 dst, u32 len)
{
#if defined(__linux__)
    u32 done = 0;
    int by_cfr = 1;
    if (ofd < 0 || ifd < 0 || off < 0 || dst < 0)
        return 0;
    while (done < len) {
        off_t src = (off_t)(off + (i64)done), at = (off_t)(dst + (i64)done);
        size_t k = len - done;
        ssize_t n;
        if (k > (1u << 30))
            k = 1u << 30;
        if (by_cfr) {
            n = copy_file_range(ifd, &src, ofd, &at, k, 0);
        } else {
            /* sendfile() writes at the output fd's own position */
            if (lseek(ofd, at, SEEK_SET) < 0)
                break;
            n = sendfile(ofd, ifd, &src, k);
        }
        if (n > 0) {
            done += (u32)n;
            continue;
        }
        if (n < 0 && errno == EINTR)
            continue;
        if (n < 0 && by_cfr && (errno == ENOSYS || errno == EINVAL ||
                                errno == EXDEV || errno == EOPNOTSUPP)) {
            by_cfr = 0;         /* not this kernel, not this pair of files */
            continue;
        }
        break;                  /* a short copy or EOF: the loop takes the rest */
    }
    return done;
#else
    (void)ofd;
    (void)ifd;
    (void)off;
    (void)dst;
    (void)len;
    return 0;
#endif
}

/* payload bytes that go from an input file to the output unchanged: the NAL
   data of a picture, a copied MP3 frame.  ZJMUX_COPYRANGE lets the kernel
   move them; any doubt (an offset O_DIRECT cannot take, EXDEV, EINVAL, a
   short copy) and the rest of this range takes the old read+write loop. */
static int copy_range(Out *o, FILE *in, i64 off, u32 len)
{
    u8 buf[65536];
    u32 done = 0;
    if (o->copy && len) {
        int ofd;
        if (o->blk)             /* O_DIRECT takes whole blocks at a boundary only */
            ofd = (o->n == 0 && (o->at & 4095) == 0 && (len & 4095) == 0) ? o->dfd : -1;
        else if (fflush(o->f) == 0)
            ofd = fileno(o->f); /* the kernel must see the bytes before this */
        else
            return -1;
        if (ofd >= 0) {
            i64 dst = out_tell(o);
            done = copy_kernel(ofd, fileno(in), off, dst, len);
            if (done) {
#ifndef _WIN32
                if (o->blk) {
                    o->at += (i64)done;     /* the file grew, not the block */
                    if (o->at & 4095)       /* a short copy: O_DIRECT is over */
                        out_plain(o);
                } else
#endif
                if (fseeko(o->f, (off_t)(dst + (i64)done), SEEK_SET) != 0)
                    return -1;
                if (done == len)
                    return 0;
            }
        }
    }
    if (fseeko(in, off + (i64)done, SEEK_SET) != 0)
        return -1;
    while (done < len) {
        size_t k = len - done > sizeof(buf) ? sizeof(buf) : len - done;
        if (fread(buf, 1, k, in) != k)
            return -1;
        if (out_write(o, buf, k) != 0)
            return -1;
        done += (u32)k;
    }
    return 0;
}

static int write_video_sample(Mux *m, FILE *vin, const VScan *v, const Pic *p,
                              u32 dur, i64 start)
{
    i64 off = out_tell(m->out);
    u64 size = 0;
    u32 k;
    if (off < 0)
        return -1;
    for (k = 0; k < p->count; k++) {
        const NalRef *n = &v->nals[p->first + k];
        if (write_be32(m->out, n->len) != 0)
            return -1;
        if (copy_range(m->out, vin, n->off, n->len) != 0)
            return -1;
        size += 4 + n->len;
    }
    mux_add_v(m, size, dur, p->idr, start, off);
    return 0;
}

#ifndef _WIN32
static int write_audio_bytes(Mux *m, const u8 *p, u32 size)
{
    i64 off = out_tell(m->out);
    if (off < 0)
        return -1;
    if (write_raw(m->out, p, size) != 0)
        return -1;
    mux_add_a(m, size, off);
    return 0;
}
#endif

static int write_audio_frame_file(Mux *m, FILE *ain, const FrameRef *fr)
{
    i64 off = out_tell(m->out);
    if (off < 0)
        return -1;
    if (copy_range(m->out, ain, fr->off, fr->size) != 0)
        return -1;
    mux_add_a(m, fr->size, off);
    return 0;
}

/* ------------------------------------------------------------------ */
/* WAV encoding                                                        */

#ifndef _WIN32
static int lame_load(void)
{
    void *h = dlopen("libmp3lame.so.0", RTLD_NOW);
    if (!h)
        return errf("libmp3lame.so.0 not found");
#define LOAD(name) do { *(void **)(&p_##name) = dlsym(h, #name); \
                        if (!p_##name) return errf("libmp3lame: no %s", #name); } while (0)
    LOAD(lame_init);
    LOAD(lame_set_in_samplerate);
    LOAD(lame_set_num_channels);
    LOAD(lame_set_brate);
    LOAD(lame_set_quality);
    LOAD(lame_set_bWriteVbrTag);
    LOAD(lame_init_params);
    LOAD(lame_encode_buffer_interleaved);
    LOAD(lame_encode_flush);
    LOAD(lame_get_encoder_delay);
    LOAD(lame_close);
#undef LOAD
    return 0;
}

static int wav_open(WavEnc *w, const char *path, double askip, double total)
{
    FILE *f = fopen(path, "rb");
    i64 size;
    u8 hdr[12];
    int have_fmt = 0, have_data = 0;
    u16 channels = 0, bits = 0, fmt = 0;
    u32 rate = 0;
    i64 data_len = 0;

    memset(w, 0, sizeof(*w));
    if (!f)
        return errf("cannot open %s", path);
    size = file_size(f);
    if (size < 44 || fread(hdr, 1, 12, f) != 12 ||
        memcmp(hdr, "RIFF", 4) != 0 || memcmp(hdr + 8, "WAVE", 4) != 0) {
        fclose(f);
        return errf("%s is not a WAV file", path);
    }
    while (1) {
        u8 ch[8];
        u32 csz;
        i64 at = (i64)ftello(f);
        if (at < 0 || at + 8 > size || fread(ch, 1, 8, f) != 8)
            break;
        csz = (u32)ch[4] | ((u32)ch[5] << 8) | ((u32)ch[6] << 16) | ((u32)ch[7] << 24);
        if (memcmp(ch, "fmt ", 4) == 0 && csz >= 16) {
            u8 fm[16];
            if (fread(fm, 1, 16, f) != 16)
                break;
            fmt = (u16)(fm[0] | (fm[1] << 8));
            channels = (u16)(fm[2] | (fm[3] << 8));
            rate = (u32)fm[4] | ((u32)fm[5] << 8) | ((u32)fm[6] << 16) | ((u32)fm[7] << 24);
            bits = (u16)(fm[14] | (fm[15] << 8));
            have_fmt = 1;
        } else if (memcmp(ch, "data", 4) == 0) {
            w->data_off = at + 8;
            data_len = csz;
            have_data = 1;
            break;
        }
        if (fseeko(f, at + 8 + csz + (csz & 1), SEEK_SET) != 0)
            break;
    }
    if (!have_fmt || !have_data || fmt != 1 || channels != 2 || rate != A_TIMESCALE || bits != 16) {
        fclose(f);
        return errf("%s: need 48000 Hz s16le stereo PCM", path);
    }
    w->wav = f;
    adv_seq(f);
    w->avail = data_len / 4;
    w->skip = rnd(askip * A_TIMESCALE);
    w->take = rnd(total * A_TIMESCALE);
    if (w->skip < 0)
        w->skip = 0;
    if (w->skip > w->avail)
        w->skip = w->avail;
    w->adv = w->data_off + w->skip * 4;
    if (w->take > w->avail - w->skip)
        w->take = w->avail - w->skip;
    if (w->take <= 0) {
        fclose(f);
        w->wav = NULL;
        return errf("no audio samples to encode");
    }
    if (lame_load() != 0) {
        fclose(f);
        w->wav = NULL;
        return -1;
    }
    w->gfp = p_lame_init();
    if (!w->gfp) {
        fclose(f);
        w->wav = NULL;
        return errf("lame_init failed");
    }
    p_lame_set_in_samplerate(w->gfp, A_TIMESCALE);
    p_lame_set_num_channels(w->gfp, 2);
    p_lame_set_brate(w->gfp, 320);
    p_lame_set_quality(w->gfp, 7);
    p_lame_set_bWriteVbrTag(w->gfp, 0);
    if (p_lame_init_params(w->gfp) < 0) {
        p_lame_close(w->gfp);
        fclose(f);
        w->wav = NULL;
        return errf("lame_init_params failed");
    }
    w->delay = p_lame_get_encoder_delay(w->gfp);
    if (w->delay < 0)
        w->delay = 0;
    return 0;
}

static int wav_emit(Mux *m, WavEnc *w, const u8 *data, int len)
{
    /* lame hands out bytes, not frames: append, cut whole frames, keep the rest */
    int pos = 0;
    if (len > (int)sizeof(w->carry) - w->carry_n)
        return -1;
    memcpy(w->carry + w->carry_n, data, (size_t)len);
    w->carry_n += len;
    while (w->carry_n - pos >= 4) {
        Mp3Hdr mh;
        if (mp3_header(w->carry + pos, &mh) != 0) {
            pos++;
            continue;
        }
        if (mh.frame_len > w->carry_n - pos)
            break;
        if (write_audio_bytes(m, w->carry + pos, (u32)mh.frame_len) != 0)
            return -1;
        pos += mh.frame_len;
    }
    memmove(w->carry, w->carry + pos, (size_t)(w->carry_n - pos));
    w->carry_n -= pos;
    return 0;
}

static int wav_feed(Mux *m, WavEnc *w, i64 upto)
{
    if (upto > w->take)
        upto = w->take;
    while (w->fed < upto) {
        i64 n = upto - w->fed;
        int got, ret;
        if (n > 8192)
            n = 8192;
        if (fseeko(w->wav, w->data_off + (w->skip + w->fed) * 4, SEEK_SET) != 0)
            return -1;
        if (fread(w->in, 4, (size_t)n, w->wav) != (size_t)n)
            return -1;
        got = (int)n;
        ret = p_lame_encode_buffer_interleaved(w->gfp, (short int *)w->in, got,
                                              w->out, (int)sizeof(w->out));
        if (ret < 0)
            return -1;
        if (wav_emit(m, w, w->out, ret) != 0)
            return -1;
        w->fed += got;
        {
            i64 end = w->data_off + (w->skip + w->fed) * 4;
            if (end - w->adv >= WAV_BURST) {
                adv_drop(w->wav, w->adv, end - WAV_KEEP - w->adv);
                w->adv = end - WAV_KEEP;
            }
        }
    }
    return 0;
}

static int wav_flush(Mux *m, WavEnc *w)
{
    int ret = p_lame_encode_flush(w->gfp, w->out, (int)sizeof(w->out));
    int delay = p_lame_get_encoder_delay(w->gfp);
    if (ret < 0)
        return -1;
    if (wav_emit(m, w, w->out, ret) != 0)
        return -1;
    if (w->carry_n > 0)
        return errf("trailing partial MP3 frame");
    if (delay >= 0)
        w->delay = delay;
    p_lame_close(w->gfp);
    w->gfp = NULL;
    fclose(w->wav);
    w->wav = NULL;
    return 0;
}
#endif /* !_WIN32 */

/* ------------------------------------------------------------------ */
/* moov                                                                */

static u32 ms_from(i64 ticks, i64 scale)
{
    return (u32)rnd((double)ticks * (double)MOVIE_TIMESCALE / (double)scale);
}

static void mvhd_box(Buf *b, u32 duration_ms)
{
    size_t at = fullbox_begin(b, "mvhd", 0, 0);
    b_u32(b, 0);
    b_u32(b, 0);
    b_u32(b, MOVIE_TIMESCALE);
    b_u32(b, duration_ms);
    b_u32(b, 0x00010000);
    b_u16(b, 0x0100);
    b_u16(b, 0);
    b_u32(b, 0);
    b_u32(b, 0);
    b_matrix(b);
    b_zeros(b, 24);
    b_u32(b, 3);
    box_end(b, at);
}

static void tkhd_box(Buf *b, u32 id, u32 duration_ms, int audio, int w, int h)
{
    size_t at = fullbox_begin(b, "tkhd", 0, 3);
    b_u32(b, 0);
    b_u32(b, 0);
    b_u32(b, id);
    b_u32(b, 0);
    b_u32(b, duration_ms);
    b_u32(b, 0);
    b_u32(b, 0);
    b_u16(b, 0);
    b_u16(b, 0);
    b_u16(b, audio ? 0x0100 : 0);
    b_u16(b, 0);
    b_matrix(b);
    b_u32(b, audio ? 0 : ((u32)w << 16));
    b_u32(b, audio ? 0 : ((u32)h << 16));
    box_end(b, at);
}

static void mdhd_box(Buf *b, u32 timescale, u32 duration)
{
    size_t at = fullbox_begin(b, "mdhd", 0, 0);
    b_u32(b, 0);
    b_u32(b, 0);
    b_u32(b, timescale);
    b_u32(b, duration);
    b_u16(b, 0x55C4);           /* "und" */
    b_u16(b, 0);
    box_end(b, at);
}

static void hdlr_box(Buf *b, const char *type, const char *name)
{
    size_t at = fullbox_begin(b, "hdlr", 0, 0);
    b_u32(b, 0);
    b_bytes(b, type, 4);
    b_u32(b, 0);
    b_u32(b, 0);
    b_u32(b, 0);
    b_bytes(b, name, strlen(name) + 1);
    box_end(b, at);
}

static void dinf_box(Buf *b)
{
    size_t at = box_begin(b, "dinf");
    size_t d = fullbox_begin(b, "dref", 0, 0);
    size_t u;
    b_u32(b, 1);
    u = fullbox_begin(b, "url ", 0, 1);
    box_end(b, u);
    box_end(b, d);
    box_end(b, at);
}

static void avcC_box(Buf *b, const u8 *sps, u32 sps_len, const u8 *pps, u32 pps_len)
{
    size_t at = box_begin(b, "avcC");
    b_u8(b, 1);
    b_u8(b, sps[1]);
    b_u8(b, sps[2]);
    b_u8(b, sps[3]);
    b_u8(b, 0xFC | 3);         /* lengthSizeMinusOne = 3 */
    b_u8(b, 0xE0 | 1);
    b_u16(b, sps_len);
    b_bytes(b, sps, sps_len);
    b_u8(b, 1);
    b_u16(b, pps_len);
    b_bytes(b, pps, pps_len);
    if (sps[1] == 100 || sps[1] == 110 || sps[1] == 122 || sps[1] == 144) {
        b_u8(b, 0xFC | 1);     /* 4:2:0 */
        b_u8(b, 0xF8);         /* 8-bit luma */
        b_u8(b, 0xF8);         /* 8-bit chroma */
        b_u8(b, 0);            /* no SPS extensions */
    }
    box_end(b, at);
}

static void esds_box(Buf *b)
{
    size_t at = fullbox_begin(b, "esds", 0, 0);
    b_u8(b, 0x03);             /* ES_Descriptor */
    b_u8(b, 21);
    b_u16(b, 1);
    b_u8(b, 0);
    b_u8(b, 0x04);             /* DecoderConfigDescriptor */
    b_u8(b, 13);
    b_u8(b, 0x6B);             /* MPEG-1 audio */
    b_u8(b, 0x15);             /* streamType 5 (audio), reserved 1 */
    b_u8(b, 0);
    b_u8(b, 0);
    b_u8(b, 0);
    b_u32(b, 320000);
    b_u32(b, 320000);
    b_u8(b, 0x06);             /* SLConfigDescriptor */
    b_u8(b, 1);
    b_u8(b, 0x02);
    box_end(b, at);
}

static void stsd_video(Buf *b, int w, int h, const u8 *sps, u32 sps_len,
                       const u8 *pps, u32 pps_len)
{
    size_t at = fullbox_begin(b, "stsd", 0, 0);
    size_t e;
    b_u32(b, 1);
    e = box_begin(b, "avc1");
    b_zeros(b, 6);
    b_u16(b, 1);
    b_u16(b, 0);
    b_u16(b, 0);
    b_u32(b, 0);
    b_u32(b, 0);
    b_u32(b, 0);
    b_u16(b, (unsigned)w);
    b_u16(b, (unsigned)h);
    b_u32(b, 0x00480000);
    b_u32(b, 0x00480000);
    b_u32(b, 0);
    b_u16(b, 1);
    b_zeros(b, 32);
    b_u16(b, 0x0018);
    b_u16(b, 0xFFFF);
    avcC_box(b, sps, sps_len, pps, pps_len);
    box_end(b, e);
    box_end(b, at);
}

static void stsd_audio(Buf *b)
{
    size_t at = fullbox_begin(b, "stsd", 0, 0);
    size_t e;
    b_u32(b, 1);
    e = box_begin(b, "mp4a");
    b_zeros(b, 6);
    b_u16(b, 1);
    b_u16(b, 0);
    b_u16(b, 0);
    b_u32(b, 0);
    b_u16(b, 2);
    b_u16(b, 16);
    b_u16(b, 0);
    b_u16(b, 0);
    b_u32(b, (u32)A_TIMESCALE << 16);
    esds_box(b);
    box_end(b, e);
    box_end(b, at);
}

static void trak_video(Buf *b, int w, int h, const VSamp *v, int nv,
                       const u8 *sps, u32 sps_len, const u8 *pps, u32 pps_len,
                       i64 t0_ms)
{
    size_t at = box_begin(b, "trak");
    i64 media = 0;
    int i;
    u32 dur_ms;
    for (i = 0; i < nv; i++)
        media += v[i].dur;
    dur_ms = (u32)t0_ms + ms_from(media, V_TIMESCALE);

    tkhd_box(b, 1, dur_ms, 0, w, h);
    if (t0_ms > 0) {
        size_t ed = box_begin(b, "edts");
        size_t el = fullbox_begin(b, "elst", 0, 0);
        b_u32(b, 2);
        b_u32(b, (u32)t0_ms);
        b_u32(b, 0xFFFFFFFF);
        b_u32(b, 0x00010000);
        b_u32(b, ms_from(media, V_TIMESCALE));
        b_u32(b, 0);
        b_u32(b, 0x00010000);
        box_end(b, el);
        box_end(b, ed);
    }
    {
        size_t mdia = box_begin(b, "mdia");
        mdhd_box(b, V_TIMESCALE, (u32)media);
        hdlr_box(b, "vide", "VideoHandler");
        {
            size_t minf = box_begin(b, "minf");
            size_t vmhd = fullbox_begin(b, "vmhd", 0, 1);
            b_u16(b, 0);
            b_u16(b, 0);
            b_u16(b, 0);
            b_u16(b, 0);
            box_end(b, vmhd);
            dinf_box(b);
            {
                size_t stbl = box_begin(b, "stbl");
                stsd_video(b, w, h, sps, sps_len, pps, pps_len);
                {
                    size_t stts = fullbox_begin(b, "stts", 0, 0);
                    size_t cnt = b->n;
                    u32 nent = 0;
                    b_u32(b, 0);
                    i = 0;
                    while (i < nv) {
                        int j = i;
                        while (j < nv && v[j].dur == v[i].dur)
                            j++;
                        b_u32(b, (u32)(j - i));
                        b_u32(b, v[i].dur);
                        nent++;
                        i = j;
                    }
                    b_patch_u32(b, cnt, nent);
                    box_end(b, stts);
                }
                {
                    size_t stss = fullbox_begin(b, "stss", 0, 0);
                    size_t cnt = b->n;
                    u32 n = 0;
                    b_u32(b, 0);
                    for (i = 0; i < nv; i++) {
                        if (v[i].idr) {
                            b_u32(b, (u32)i + 1);
                            n++;
                        }
                    }
                    b_patch_u32(b, cnt, n);
                    box_end(b, stss);
                }
                {
                    size_t stsc = fullbox_begin(b, "stsc", 0, 0);
                    b_u32(b, 1);
                    b_u32(b, 1);
                    b_u32(b, 1);
                    b_u32(b, 1);
                    box_end(b, stsc);
                }
                {
                    size_t stsz = fullbox_begin(b, "stsz", 0, 0);
                    b_u32(b, 0);
                    b_u32(b, (u32)nv);
                    for (i = 0; i < nv; i++)
                        b_u32(b, (u32)v[i].size);
                    box_end(b, stsz);
                }
                {
                    size_t stco = fullbox_begin(b, "stco", 0, 0);
                    b_u32(b, (u32)nv);
                    for (i = 0; i < nv; i++)
                        b_u32(b, (u32)v[i].offset);
                    box_end(b, stco);
                }
                box_end(b, stbl);
            }
            box_end(b, minf);
        }
        box_end(b, mdia);
    }
    box_end(b, at);
}

static void trak_audio(Buf *b, const ASamp *a, int na, int delay)
{
    size_t at = box_begin(b, "trak");
    i64 media = (i64)na * MP3_FRAME;
    i64 present = media - delay;
    u32 dur_ms;
    if (present < 0)
        present = 0;
    dur_ms = ms_from(present, A_TIMESCALE);

    tkhd_box(b, 2, dur_ms, 1, 0, 0);
    if (delay > 0) {
        size_t ed = box_begin(b, "edts");
        size_t el = fullbox_begin(b, "elst", 0, 0);
        b_u32(b, 1);
        b_u32(b, dur_ms);
        b_u32(b, (u32)delay);
        b_u32(b, 0x00010000);
        box_end(b, el);
        box_end(b, ed);
    }
    {
        size_t mdia = box_begin(b, "mdia");
        mdhd_box(b, A_TIMESCALE, (u32)media);
        hdlr_box(b, "soun", "SoundHandler");
        {
            size_t minf = box_begin(b, "minf");
            size_t smhd = fullbox_begin(b, "smhd", 0, 0);
            b_u16(b, 0);
            b_u16(b, 0);
            box_end(b, smhd);
            dinf_box(b);
            {
                size_t stbl = box_begin(b, "stbl");
                int i;
                stsd_audio(b);
                {
                    size_t stts = fullbox_begin(b, "stts", 0, 0);
                    b_u32(b, 1);
                    b_u32(b, (u32)na);
                    b_u32(b, MP3_FRAME);
                    box_end(b, stts);
                }
                {
                    size_t stsc = fullbox_begin(b, "stsc", 0, 0);
                    b_u32(b, 1);
                    b_u32(b, 1);
                    b_u32(b, 1);
                    b_u32(b, 1);
                    box_end(b, stsc);
                }
                {
                    size_t stsz = fullbox_begin(b, "stsz", 0, 0);
                    b_u32(b, 0);
                    b_u32(b, (u32)na);
                    for (i = 0; i < na; i++)
                        b_u32(b, a[i].size);
                    box_end(b, stsz);
                }
                {
                    size_t stco = fullbox_begin(b, "stco", 0, 0);
                    b_u32(b, (u32)na);
                    for (i = 0; i < na; i++)
                        b_u32(b, (u32)a[i].offset);
                    box_end(b, stco);
                }
                box_end(b, stbl);
            }
            box_end(b, minf);
        }
        box_end(b, mdia);
    }
    box_end(b, at);
}

static int write_moov(Out *out, const Mux *m, int w, int h,
                      const u8 *sps, u32 sps_len, const u8 *pps, u32 pps_len,
                      i64 t0_ms, int delay)
{
    Buf b;
    size_t moov;
    i64 vmedia = 0;
    u32 vdur, adur, movie;
    int i;

    memset(&b, 0, sizeof(b));
    for (i = 0; i < m->nv; i++)
        vmedia += m->v[i].dur;
    vdur = (u32)t0_ms + ms_from(vmedia, V_TIMESCALE);
    adur = ms_from((i64)m->na * MP3_FRAME - delay, A_TIMESCALE);
    movie = vdur > adur ? vdur : adur;

    moov = box_begin(&b, "moov");
    mvhd_box(&b, movie);
    trak_video(&b, w, h, m->v, m->nv, sps, sps_len, pps, pps_len, t0_ms);
    trak_audio(&b, m->a, m->na, delay);
    box_end(&b, moov);

    if (out_write(out, b.p, b.n) != 0) {
        free(b.p);
        return -1;
    }
    free(b.p);
    return 0;
}

/* ------------------------------------------------------------------ */
/* progress                                                            */

static void progress_us(i64 us)
{
    printf("out_time_us=%lld\n", (long long)us);
    fflush(stdout);
}

/* ------------------------------------------------------------------ */

static int run(const char *vpath, double fps, double vskip,
               const char *apath, double askip, double total, const char *opath)
{
    VScan v;
    Mux m;
    Out out;
    FILE *vin = NULL, *ain = NULL;
    u8 *sps = NULL, *pps = NULL;
    u32 sps_len, pps_len;
    int w = 0, h = 0, i, rc = -1;
    i64 vskip_ticks, total_ticks, stop_ticks, total_us;
    VSamp *keep = NULL;
    int nkeep = 0;
    FrameRef *frames = NULL;
    int nframes = 0, a_start = 0, a_end = 0;
    int wav = has_ext(apath, ".wav");
    int mp3 = has_ext(apath, ".mp3");
#ifndef _WIN32
    WavEnc enc;
    int enc_open = 0;
#endif
    i64 mdat_at, mdat_end;
    int wrote_out = 0;
    const i64 SEG_V = V_TIMESCALE / 2;
    const i64 SEG_A = A_TIMESCALE / 2;
    i64 nseg, seg;

    memset(&m, 0, sizeof(m));
    memset(&v, 0, sizeof(v));
    memset(&out, 0, sizeof(out));
    out.dfd = -1;

    if (!wav && !mp3)
        return errf("audio must be .wav or .mp3");
    if (wav) {
#ifdef _WIN32
        return errf("WAV audio is not supported on Windows");
#endif
    }

    if (scan_video(vpath, &v) != 0)
        return -1;
    if (v.sps.len == 0 || v.pps.len == 0) {
        errf("no SPS/PPS in %s", vpath);
        goto done;
    }
    sps_len = v.sps.len;
    pps_len = v.pps.len;
    sps = xmalloc(sps_len);
    pps = xmalloc(pps_len);
    {
        FILE *f = fopen(vpath, "rb");
        if (!f || read_at(f, v.sps.off, sps, sps_len) != 0 ||
            read_at(f, v.pps.off, pps, pps_len) != 0) {
            if (f)
                fclose(f);
            errf("cannot read SPS/PPS");
            goto done;
        }
        fclose(f);
    }
    if (sps_dimensions(sps, sps_len, &w, &h) != 0) {
        errf("cannot parse SPS");
        goto done;
    }

    vskip_ticks = rnd(vskip * V_TIMESCALE);
    total_ticks = rnd(total * V_TIMESCALE);
    stop_ticks = vskip_ticks + total_ticks;
    total_us = rnd(total * 1000000.0);
    if (total_ticks <= 0) {
        errf("total must be positive");
        goto done;
    }
    /* The window is [vskip, vskip + total), exactly what -ss vskip ... -t total
     * means to ffmpeg.  A kept picture's time is relative to vskip; when the
     * first IDR comes later, the video track gets an empty edit so it still
     * lines up with the audio. */
    keep = xmalloc(sizeof(VSamp) * (size_t)(v.npics ? v.npics : 1));
    for (i = 0; i < v.npics; i++) {
        i64 st = rnd((double)i * V_TIMESCALE / fps);
        i64 en = rnd((double)(i + 1) * V_TIMESCALE / fps);
        const Pic *p = &v.pics[i];
        if (st < vskip_ticks)
            continue;
        if (nkeep == 0 && !p->idr)
            continue;
        if (st >= stop_ticks)
            break;
        keep[nkeep].start = st - vskip_ticks;
        keep[nkeep].dur = (u32)(en - st);
        keep[nkeep].idr = p->idr;
        keep[nkeep].offset = i;  /* picture index for now */
        nkeep++;
    }
    if (nkeep == 0) {
        errf("no video pictures in range");
        goto done;
    }

    if (mp3) {
        if (scan_mp3(apath, &frames, &nframes) != 0)
            goto done;
        {
            i64 ask = rnd(askip * A_TIMESCALE);
            i64 tot = rnd(total * A_TIMESCALE);
            i64 end = ask + tot;
            a_start = (int)(ask / MP3_FRAME);
            a_end = (int)((end + MP3_FRAME - 1) / MP3_FRAME);
            if (a_start >= nframes)
                a_start = nframes - 1;
            if (a_end > nframes)
                a_end = nframes;
            if (a_end <= a_start) {
                errf("no MP3 frames in range");
                goto done;
            }
        }
    }
#ifndef _WIN32
    else {
        if (wav_open(&enc, apath, askip, total) != 0)
            goto done;
        enc_open = 1;
    }
#endif

    vin = fopen(vpath, "rb");
    if (mp3)
        ain = fopen(apath, "rb");
    out_open(&out, opath);      /* a failure shows as !out.f below */
    if (!vin || (mp3 && !ain) || !out.f) {
        errf("cannot open input/output files");
        goto done;
    }
    wrote_out = 1;
    if (ain)
        adv_seq(ain);           /* the MP3 frames are read front to back as well */

    {
        static const u8 ftyp[] = {
            0, 0, 0, 32, 'f', 't', 'y', 'p', 'i', 's', 'o', 'm',
            0, 0, 2, 0, 'i', 's', 'o', 'm', 'i', 's', 'o', '2',
            'a', 'v', 'c', '1', 'm', 'p', '4', '1'
        };
        if (write_raw(&out, ftyp, sizeof(ftyp)) != 0)
            goto done;
    }
    mdat_at = out_tell(&out);
    if (mdat_at < 0 || write_be32(&out, 0) != 0 || write_raw(&out, "mdat", 4) != 0)
        goto done;
    m.out = &out;

    nseg = (total_ticks + SEG_V - 1) / SEG_V;
    {
        int vi = 0, ai = a_start;
        OutHint oh;
        double pace = mux_pace();
        i64 t0 = now_us();
#ifndef _WIN32
        i64 fed = 0;
#endif
        oh.synced = 0;
        oh.dropped = 0;
        for (seg = 0; seg < nseg; seg++) {
            i64 lim_v = (seg + 1) * SEG_V;
            i64 lim_a = (seg + 1) * SEG_A;
            while (vi < nkeep && keep[vi].start < lim_v) {
                Pic *p = &v.pics[keep[vi].offset];
                if (write_video_sample(&m, vin, &v, p, keep[vi].dur, keep[vi].start) != 0) {
                    errf("cannot write video");
                    goto done;
                }
                vi++;
            }
            if (mp3) {
                while (ai < a_end && (i64)(ai - a_start) * MP3_FRAME < lim_a) {
                    if (write_audio_frame_file(&m, ain, &frames[ai]) != 0) {
                        errf("cannot write audio");
                        goto done;
                    }
                    ai++;
                }
            }
#ifndef _WIN32
            else {
                if (lim_a > fed) {
                    if (wav_feed(&m, &enc, lim_a) != 0) {
                        errf("cannot encode audio");
                        goto done;
                    }
                    fed = lim_a;
                }
            }
#endif
            progress_us((seg + 1) * 500000 < total_us ? (seg + 1) * 500000 : total_us);
            {
                /* keep the page cache and the encoder from running ahead of the audio */
                i64 done = (i64)(ai - a_start) * MP3_FRAME;
                i64 pos = out_tell(&out);
#ifndef _WIN32
                if (!mp3)
                    done = fed;
#endif
                if (pos >= 0)
                    out_hint(&out, pos, &oh);
                if (!mp3)           /* a live MP3 is only copied: nothing to spread */
                    pace_wait(pace, done, t0);
            }
        }
#ifndef _WIN32
        if (!mp3) {
            if (wav_flush(&m, &enc) != 0) {
                errf("cannot finish audio");
                goto done;
            }
            enc_open = 0;
        }
#endif
    }

    mdat_end = out_tell(&out);
    if (mdat_end < 0 || mdat_end > 0xFFFFFFFFLL) {
        errf("output too large");
        goto done;
    }
    {
        /* the size of mdat goes back into the header once it is known: the
           normal fd, never the O_DIRECT one */
        u8 sz[4];
        be32(sz, (u32)(mdat_end - mdat_at));
        if (out_patch(&out, mdat_at, sz, sizeof(sz)) != 0)
            goto done;
    }

    {
        int delay = 0;
        i64 t0_ms = 0;
#ifndef _WIN32
        if (!mp3)
            delay = enc.delay + 529;   /* + the MP3 decoder delay, as ffmpeg's libmp3lame wrapper */
#endif
        if (keep[0].start > 0)
            t0_ms = ms_from(keep[0].start, V_TIMESCALE);
        if (write_moov(&out, &m, w, h, sps, sps_len, pps, pps_len, t0_ms, delay) != 0) {
            errf("cannot write moov");
            goto done;
        }
    }
    if (out_finish(&out) != 0)
        goto done;
    progress_us(total_us);
    printf("progress=end\n");
    fflush(stdout);
    rc = 0;

done:
#ifndef _WIN32
    if (enc_open) {
        if (enc.gfp)
            p_lame_close(enc.gfp);
        if (enc.wav)
            fclose(enc.wav);
    }
#endif
    out_close(&out);
    if (vin)
        fclose(vin);
    if (ain)
        fclose(ain);
    if (rc != 0 && wrote_out)
        remove(opath);
    free(keep);
    free(frames);
    free(sps);
    free(pps);
    free(v.nals);
    free(v.pics);
    free(m.v);
    free(m.a);
    return rc;
}

int main(int argc, char **argv)
{
    double fps, vskip, askip, total;
    if (argc != 8) {
        fprintf(stderr, "usage: zjmux <video.h264> <fps> <vskip> <audio> <askip> <total> <out.mp4>\n");
        return 1;
    }
    if (parse_num(argv[2], &fps) != 0 || fps <= 0) {
        fprintf(stderr, "zjmux: bad fps\n");
        return 1;
    }
    if (parse_num(argv[3], &vskip) != 0 || vskip < 0) {
        fprintf(stderr, "zjmux: bad vskip\n");
        return 1;
    }
    if (parse_num(argv[5], &askip) != 0 || askip < 0) {
        fprintf(stderr, "zjmux: bad askip\n");
        return 1;
    }
    if (parse_num(argv[6], &total) != 0 || total <= 0) {
        fprintf(stderr, "zjmux: bad total\n");
        return 1;
    }
    return run(argv[1], fps, vskip, argv[4], askip, total, argv[7]) == 0 ? 0 : 1;
}
