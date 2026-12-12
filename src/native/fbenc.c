/* 0.8.19 fbenc: the HDMI framebuffer (RGB565) at half size, encoded to H.264 by the hardware encoder
   (bcm2835-codec-encode, V4L2 M2M) and written as a raw Annex-B stream.
   usage: fbenc /dev/fbN fps out.h264 [bits_per_second]
   Why not ffmpeg: under the memory pressure of a playing set, ffmpeg spends ~22 s paging in its libraries
   before the first frame (D state, folio_wait_bit_common), so every recording lost its first ~25 s. This
   binary is small and has no libraries to load.
   Why half size: every other framebuffer row is read and pixel pairs averaged (the framebuffer is uncached:
   ~30 ms to read a whole 1920x1080 frame, ~15 ms for half the rows), and at 960x540 the encoder takes ~5 MB
   of CMA instead of ~18 MB (that grab stalled PipeWire when a recording started mid-play).
   Frames are paced on CLOCK_MONOTONIC at exactly fps; when late, the last picture is sent again, so frame n
   is at t0 + n / fps. stdout: "t0=<epoch s>" once the first frame is taken, then ffmpeg-style
   "out_time_us=<epoch us>" lines (the app's -progress reader), and at the end "frames=<n> secs=<s>": when the
   encoder drops pictures (25 fps under a playing set kept ~21.9), the mux uses encoded pictures / s so it keeps
   time. Ends on SIGINT/SIGTERM: drains the encoder. */
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/fb.h>
#include <linux/videodev2.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#define NOUT 2
#define NCAP 4

static volatile sig_atomic_t stop;
static void on_sig(int s) { (void)s; stop = 1; }

static double mono(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }
static double wall(void) { struct timespec t; clock_gettime(CLOCK_REALTIME, &t); return t.tv_sec + t.tv_nsec * 1e-9; }

static int xioctl(int fd, unsigned long req, void *arg)
{
    int r;
    do r = ioctl(fd, req, arg); while (r < 0 && errno == EINTR);
    return r;
}

static inline uint16_t avg2(uint16_t a, uint16_t b)
{
    return (uint16_t)(((a & 0xf7de) >> 1) + ((b & 0xf7de) >> 1) + (a & b & 0x0821));
}

/* the bcm2835 H.264 encoder's node: found by its card name, /dev/video11 on stock images */
static int open_encoder(void)
{
    DIR *d = opendir("/dev");
    struct dirent *e;
    int found = -1;
    while (d && (e = readdir(d))) {
        if (strncmp(e->d_name, "video", 5)) continue;
        char path[64];
        snprintf(path, sizeof path, "/dev/%s", e->d_name);
        int fd = open(path, O_RDWR | O_NONBLOCK);
        if (fd < 0) continue;
        struct v4l2_capability cap;
        if (!xioctl(fd, VIDIOC_QUERYCAP, &cap) && !strcmp((char *)cap.card, "bcm2835-codec-encode")) { found = fd; break; }
        close(fd);
    }
    if (d) closedir(d);
    return found;
}

static void set_ctrl(int fd, uint32_t id, int32_t v)
{
    struct v4l2_control c = { .id = id, .value = v };
    if (xioctl(fd, VIDIOC_S_CTRL, &c)) fprintf(stderr, "fbenc: control %#x: %s\n", id, strerror(errno));
}

typedef struct { void *p; size_t n; } map_t;
static map_t omap[NOUT], cmap[NCAP];
static FILE *out;
static int enc;

static int queue_cap(int i)
{
    struct v4l2_plane pl = {0};
    struct v4l2_buffer b = { .type = V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE, .memory = V4L2_MEMORY_MMAP, .index = (uint32_t)i,
                             .m.planes = &pl, .length = 1 };
    return xioctl(enc, VIDIOC_QBUF, &b);
}

/* writes every finished H.264 buffer; returns 1 once the encoder marks its last one, -1 on an error */
static int drain_cap(void)
{
    for (;;) {
        struct v4l2_plane pl = {0};
        struct v4l2_buffer b = { .type = V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE, .memory = V4L2_MEMORY_MMAP, .m.planes = &pl, .length = 1 };
        if (xioctl(enc, VIDIOC_DQBUF, &b)) return errno == EAGAIN ? 0 : (errno == EPIPE ? 1 : -1);
        if (pl.bytesused > pl.data_offset)
            fwrite((uint8_t *)cmap[b.index].p + pl.data_offset, 1, pl.bytesused - pl.data_offset, out);
        if (b.flags & V4L2_BUF_FLAG_LAST) return 1;
        if (queue_cap((int)b.index)) return -1;
    }
}

int main(int argc, char **argv)
{
    if (argc < 4) { fprintf(stderr, "usage: fbenc /dev/fbN fps out.h264 [bps]\n"); return 2; }
    double fps = atof(argv[2]);
    int bps = argc > 4 ? atoi(argv[4]) : 2000000, ifps = (int)(fps + 0.5);
    int fbfd = open(argv[1], O_RDONLY);
    struct fb_var_screeninfo vi; struct fb_fix_screeninfo fi;
    if (fbfd < 0 || xioctl(fbfd, FBIOGET_VSCREENINFO, &vi) || xioctl(fbfd, FBIOGET_FSCREENINFO, &fi) ||
        vi.bits_per_pixel != 16 || fps <= 0) {
        fprintf(stderr, "fbenc: %s: not a 16-bit framebuffer\n", argv[1]); return 1;
    }
    int w = (int)vi.xres / 2 & ~1, h = (int)vi.yres / 2 & ~1, stride = (int)fi.line_length;
    const uint8_t *fb = mmap(NULL, (size_t)stride * vi.yres_virtual, PROT_READ, MAP_SHARED, fbfd, 0);
    if (fb == MAP_FAILED) { perror("fbenc: mmap fb"); return 1; }
    fb += (size_t)vi.yoffset * stride + (size_t)vi.xoffset * 2;

    if ((enc = open_encoder()) < 0) { fprintf(stderr, "fbenc: no bcm2835-codec-encode\n"); return 1; }
    struct v4l2_format f = { .type = V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE };
    f.fmt.pix_mp.width = (uint32_t)w; f.fmt.pix_mp.height = (uint32_t)h;
    f.fmt.pix_mp.pixelformat = V4L2_PIX_FMT_RGB565; f.fmt.pix_mp.field = V4L2_FIELD_NONE;
    f.fmt.pix_mp.num_planes = 1; f.fmt.pix_mp.plane_fmt[0].bytesperline = (uint32_t)w * 2;
    if (xioctl(enc, VIDIOC_S_FMT, &f)) { perror("fbenc: input format"); return 1; }
    int ibpl = (int)f.fmt.pix_mp.plane_fmt[0].bytesperline;     /* the driver may pad rows */
    struct v4l2_format g = { .type = V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE };
    g.fmt.pix_mp.width = (uint32_t)w; g.fmt.pix_mp.height = (uint32_t)h;
    g.fmt.pix_mp.pixelformat = V4L2_PIX_FMT_H264; g.fmt.pix_mp.field = V4L2_FIELD_NONE; g.fmt.pix_mp.num_planes = 1;
    if (xioctl(enc, VIDIOC_S_FMT, &g)) { perror("fbenc: output format"); return 1; }
    struct v4l2_streamparm sp = { .type = V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE };
    sp.parm.output.timeperframe.numerator = 1; sp.parm.output.timeperframe.denominator = (uint32_t)ifps;
    xioctl(enc, VIDIOC_S_PARM, &sp);
    set_ctrl(enc, V4L2_CID_MPEG_VIDEO_BITRATE, bps);
    set_ctrl(enc, V4L2_CID_MPEG_VIDEO_H264_I_PERIOD, ifps * 2);
    set_ctrl(enc, V4L2_CID_MPEG_VIDEO_REPEAT_SEQ_HEADER, 1);    /* SPS/PPS before every IDR: a cut file decodes */
    set_ctrl(enc, V4L2_CID_MPEG_VIDEO_H264_PROFILE, V4L2_MPEG_VIDEO_H264_PROFILE_HIGH);

    struct v4l2_requestbuffers ro = { .count = NOUT, .type = V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE, .memory = V4L2_MEMORY_MMAP };
    struct v4l2_requestbuffers rc = { .count = NCAP, .type = V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE, .memory = V4L2_MEMORY_MMAP };
    if (xioctl(enc, VIDIOC_REQBUFS, &ro) || xioctl(enc, VIDIOC_REQBUFS, &rc) || ro.count < 1 || rc.count < 1) {
        perror("fbenc: buffers"); return 1;
    }
    for (uint32_t i = 0; i < ro.count + rc.count; i++) {
        int o = i < ro.count;
        struct v4l2_plane pl = {0};
        struct v4l2_buffer b = { .type = o ? V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE : V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE,
                                 .memory = V4L2_MEMORY_MMAP, .index = o ? i : i - ro.count, .m.planes = &pl, .length = 1 };
        if (xioctl(enc, VIDIOC_QUERYBUF, &b)) { perror("fbenc: querybuf"); return 1; }
        map_t *m = o ? &omap[i] : &cmap[i - ro.count];
        m->n = pl.length;
        m->p = mmap(NULL, pl.length, PROT_READ | PROT_WRITE, MAP_SHARED, enc, pl.m.mem_offset);
        if (m->p == MAP_FAILED) { perror("fbenc: mmap buffer"); return 1; }
    }
    if (!(out = fopen(argv[3], "wb"))) { perror(argv[3]); return 1; }
    for (uint32_t i = 0; i < rc.count; i++)
        if (queue_cap((int)i)) { perror("fbenc: queue"); return 1; }
    int t1 = V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE, t2 = V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE;
    if (xioctl(enc, VIDIOC_STREAMON, &t1) || xioctl(enc, VIDIOC_STREAMON, &t2)) { perror("fbenc: streamon"); return 1; }

    uint16_t *pic = malloc((size_t)w * h * 2), *row = malloc((size_t)w * 4);
    if (!pic || !row) return 1;
    signal(SIGINT, on_sig); signal(SIGTERM, on_sig); signal(SIGPIPE, SIG_IGN);
    int fresh[NOUT], nfree = (int)ro.count;
    for (int i = 0; i < nfree; i++) fresh[i] = i;
    double t0 = mono(), last = -1e9, w0 = 0, said = -1;
    long n;
    for (n = 0; !stop; n++) {
        double due = t0 + n / fps;
        while (!stop) {                                  /* wait for the frame's time, writing finished output */
            double d = due - mono();
            if (d <= 0) break;
            struct pollfd p = { enc, POLLIN, 0 };
            poll(&p, 1, (int)(d * 1000) + 1);
            if (drain_cap() < 0) { perror("fbenc: dequeue"); stop = 1; }
        }
        if (stop) break;
        if (due > last + 0.5 / fps) {                    /* on time: a fresh picture; late: the last one again */
            for (int y = 0; y < h; y++) {
                memcpy(row, fb + (size_t)(2 * y) * stride, (size_t)w * 4);
                uint16_t *o = pic + (size_t)y * w;
                for (int x = 0; x < w; x++) o[x] = avg2(row[2 * x], row[2 * x + 1]);
            }
            last = due;
            if (n == 0) { w0 = wall(); printf("t0=%.6f\n", w0); fflush(stdout); }
        }
        while (!nfree && !stop) {                        /* both input buffers are with the encoder */
            struct v4l2_plane pl = {0};
            struct v4l2_buffer b = { .type = V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE, .memory = V4L2_MEMORY_MMAP, .m.planes = &pl, .length = 1 };
            if (!xioctl(enc, VIDIOC_DQBUF, &b)) { fresh[nfree++] = (int)b.index; break; }
            if (errno != EAGAIN) { perror("fbenc: input dequeue"); stop = 1; break; }
            struct pollfd p = { enc, POLLIN | POLLOUT, 0 };
            poll(&p, 1, 50);
            if (drain_cap() < 0) stop = 1;
        }
        if (stop) break;
        int i = fresh[--nfree];
        uint8_t *dst = omap[i].p;
        for (int y = 0; y < h; y++) memcpy(dst + (size_t)y * ibpl, pic + (size_t)y * w, (size_t)w * 2);
        struct v4l2_plane pl = { .bytesused = (uint32_t)(ibpl * h), .length = (uint32_t)omap[i].n };
        struct v4l2_buffer b = { .type = V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE, .memory = V4L2_MEMORY_MMAP, .index = (uint32_t)i,
                                 .m.planes = &pl, .length = 1 };
        double ts = n / fps;
        b.timestamp.tv_sec = (time_t)ts; b.timestamp.tv_usec = (long)((ts - (time_t)ts) * 1e6);
        if (xioctl(enc, VIDIOC_QBUF, &b)) { perror("fbenc: input queue"); break; }
        if (drain_cap() < 0) break;
        if ((int)ts != (int)said) { said = ts; printf("out_time_us=%lld\n", (long long)((w0 + ts) * 1e6)); fflush(stdout); }
    }
    double secs = mono() - t0;
    /* the end: ask the encoder for its last pictures, up to 2 s */
    struct v4l2_encoder_cmd cmd = { .cmd = V4L2_ENC_CMD_STOP };
    if (!xioctl(enc, VIDIOC_ENCODER_CMD, &cmd)) {
        double end = mono() + 2.0;
        while (mono() < end) {
            struct pollfd p = { enc, POLLIN, 0 };
            poll(&p, 1, 100);
            int r = drain_cap();
            if (r) break;
        }
    }
    xioctl(enc, VIDIOC_STREAMOFF, &t1); xioctl(enc, VIDIOC_STREAMOFF, &t2);
    fclose(out);
    printf("frames=%ld secs=%.3f\n", n, secs);
    return 0;
}
