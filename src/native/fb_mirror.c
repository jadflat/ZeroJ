/* Mirror the Cardputer Zero panel to HDMI, integer-scaled and centred. Read-only on the source;
   low-priority user service. Only changed panel rows are written. The framebuffers are found by
   size (their numbers can swap); CZDJ_MIRROR_SRC / CZDJ_MIRROR_DST override. */
#include <errno.h>
#include <fcntl.h>
#include <linux/fb.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t stop_flag;
static void on_signal(int s) { (void)s; stop_flag = 1; }

static void nap(long ns) {
    struct timespec t = {ns / 1000000000L, ns % 1000000000L};
    while (nanosleep(&t, &t) < 0 && errno == EINTR) { }
}

/* /dev/fbN that is (panel) or is not (HDMI) 320x170 at 16 bpp */
static const char *find_fb(int panel, char *buf, size_t n) {
    for (int i = 0; i < 8; i++) {
        struct fb_var_screeninfo v;
        snprintf(buf, n, "/dev/fb%d", i);
        int f = open(buf, O_RDONLY);
        if (f < 0) continue;
        int ok = !ioctl(f, FBIOGET_VSCREENINFO, &v) && v.bits_per_pixel == 16
                 && (v.xres == 320 && v.yres == 170) == panel
                 && v.xres >= 320 && v.yres >= 170;
        close(f);
        if (ok) return buf;
    }
    return NULL;
}

int main(void) {
    char sbuf[32], dbuf[32];
    const char *src_path, *dst_path;
    for (;;) {      /* no monitor yet: wait for one (default SIGTERM ends the wait) */
        src_path = getenv("CZDJ_MIRROR_SRC") ?: find_fb(1, sbuf, sizeof sbuf);
        dst_path = getenv("CZDJ_MIRROR_DST") ?: find_fb(0, dbuf, sizeof dbuf);
        if (src_path && dst_path) break;
        nap(999999999);
        nap(999999999);
    }
    double fps = 20.0;
    const char *env = getenv("CZDJ_MIRROR_FPS");
    if (env && atof(env) > 0.5) fps = atof(env);
    long period = (long)(1000000000.0 / fps);

    int sf = open(src_path, O_RDONLY), df = open(dst_path, O_RDWR);
    if (sf < 0 || df < 0) { perror("open framebuffer"); return 1; }
    struct fb_var_screeninfo sv, dv;
    struct fb_fix_screeninfo sf_, df_;
    if (ioctl(sf, FBIOGET_VSCREENINFO, &sv) || ioctl(df, FBIOGET_VSCREENINFO, &dv)
        || ioctl(sf, FBIOGET_FSCREENINFO, &sf_) || ioctl(df, FBIOGET_FSCREENINFO, &df_)) {
        perror("fb ioctl"); return 1;
    }
    if (sv.bits_per_pixel != 16 || dv.bits_per_pixel != 16) {
        fprintf(stderr, "both framebuffers must be 16bpp RGB565\n"); return 1;
    }
    int sw = sv.xres, sh = sv.yres, dw = dv.xres, dh = dv.yres;
    int sp = sf_.line_length / 2, dp = df_.line_length / 2;
    int scale = dw / sw;
    if (dh / sh < scale) scale = dh / sh;
    if (scale < 1) scale = 1;
    int ow = sw * scale, oh = sh * scale;
    if (ow > dw || oh > dh) { fprintf(stderr, "the HDMI screen is smaller than the panel\n"); return 1; }
    int ox = (dw - ow) / 2, oy = (dh - oh) / 2;

    uint16_t *src = mmap(NULL, sf_.line_length * sh, PROT_READ, MAP_SHARED, sf, 0);
    uint16_t *dst = mmap(NULL, df_.line_length * dh, PROT_READ | PROT_WRITE, MAP_SHARED, df, 0);
    if (src == MAP_FAILED || dst == MAP_FAILED) { perror("mmap"); return 1; }
    memset(dst, 0, df_.line_length * dh);
    uint16_t *prev = malloc((size_t)sw * sh * 2), *row = malloc((size_t)ow * 2);
    if (!prev || !row) { fprintf(stderr, "malloc failed\n"); return 1; }
    int first = 1;

    signal(SIGTERM, on_signal);
    signal(SIGINT, on_signal);
    printf("MIRROR %dx%d -> %dx%d %dx at (%d,%d) %.1ffps\n", sw, sh, dw, dh, scale, ox, oy, fps);
    fflush(stdout);
    long frames = 0, loops = 0;
    int changed_fb = 0;
    int check = (int)(fps * 2) + 1;
    struct timespec next;
    clock_gettime(CLOCK_MONOTONIC, &next);
    while (!stop_flag) {
        if (++loops % check == 0) {     /* unplug, replug or new mode: exit, systemd starts us afresh */
            char a[32], b[32];
            const char *s2 = getenv("CZDJ_MIRROR_SRC") ?: find_fb(1, a, sizeof a);
            const char *d2 = getenv("CZDJ_MIRROR_DST") ?: find_fb(0, b, sizeof b);
            struct fb_var_screeninfo dn;
            struct fb_fix_screeninfo dnf;
            if (!s2 || !d2 || strcmp(s2, src_path) || strcmp(d2, dst_path)
                || ioctl(df, FBIOGET_VSCREENINFO, &dn) || ioctl(df, FBIOGET_FSCREENINFO, &dnf)
                || dn.xres != dv.xres || dn.yres != dv.yres || dnf.line_length != df_.line_length) {
                changed_fb = 1;
                break;
            }
        }
        int changed = 0;
        for (int y = 0; y < sh; y++) {
            uint16_t *p = prev + y * sw;
            if (!first && !memcmp(src + y * sp, p, (size_t)sw * 2)) continue;
            memcpy(p, src + y * sp, (size_t)sw * 2);
            for (int x = 0; x < sw; x++) {
                uint16_t v = p[x], *q = row + x * scale;
                for (int k = 0; k < scale; k++) q[k] = v;
            }
            for (int k = 0; k < scale; k++)
                memcpy(dst + (oy + y * scale + k) * dp + ox, row, (size_t)ow * 2);
            changed = 1;
        }
        first = 0;
        frames += changed;
        struct timespec cur;
        clock_gettime(CLOCK_MONOTONIC, &cur);
        long long due = (long long)next.tv_sec * 1000000000LL + next.tv_nsec;
        long long now = (long long)cur.tv_sec * 1000000000LL + cur.tv_nsec;
        if (due < now) { next = cur; due = now; }
        long long wait = due - now;
        if (wait > 0) nap(wait);
        next.tv_nsec += period;
        while (next.tv_nsec >= 1000000000L) { next.tv_nsec -= 1000000000L; next.tv_sec++; }
    }
    printf("MIRROR stopped %ld frames\n", frames);
    fflush(stdout);
    free(prev); free(row);
    munmap(src, sf_.line_length * sh);
    munmap(dst, df_.line_length * dh);
    close(sf); close(df);
    if (changed_fb) fprintf(stderr, "screens changed: restarting\n");
    return changed_fb;
}
