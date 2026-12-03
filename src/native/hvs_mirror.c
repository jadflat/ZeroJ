/* HVS/DRM mirror bridge for Cardputer Zero (VC4).
 *
 *   hvs_mirror --mirror                           /dev/fb1 (panel 320x170) -> 1920x1020, 6x
 *   hvs_mirror --native3[=SCALE]                  app frame on /dev/fb0 -> 1920x1020
 *                                                 SCALE 3: 960x510 at (480,285), 2x
 *                                                 SCALE 2: 640x340 at (640,370), 3x
 *                                                 SCALE 4: 1280x680 at (320,170), 1.5x
 *
 * Reads one source frame per 60 Hz tick into one of two RGB565 dumb buffers and presents it with an
 * HDMI plane. No writes to fbdev. On any DRM error it exits non-zero *without* touching fbdev, so
 * the launcher can use the CPU fb_mirror instead. Restores the previous CRTC/plane on SIGINT,
 * SIGTERM, normal exit and error exit.
 *
 * Needs no libdrm headers and no -ldrm: the few structs/constants used are declared locally
 * (copied from libdrm's public MIT headers, layouts ABI-identical to the device's older libdrm)
 * and libdrm itself is dlopen()ed at startup. Build on the device:
 *   gcc -O2 -std=gnu99 -Wall -Wextra -o hvs_mirror hvs_mirror.c -ldl
 * The cross build (build_deb.py, zig cc) needs neither libdrm headers nor -ldrm.
 *
 * Exit codes: 0 clean stop / restored, 1 DRM or presentation failure (use fb_mirror), 2 usage.
 */
#ifndef __linux__
#error "hvs_mirror is a Linux/DRM-only program"
#endif

#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include <linux/fb.h>

/* -------------------------------------------------- local libdrm declarations
 * No libdrm headers here (the cross sysroot has none): the types below are copied from
 * libdrm's public MIT headers (xf86drm.h / xf86drmMode.h) and the kernel UAPI
 * (drm.h / drm_mode.h / drm_fourcc.h). They must stay ABI-identical to the libdrm on the
 * device, which is older than current upstream: drmModePlane has no src_x/src_y/src_w/src_h,
 * there is no DRM_MODE_CONNECTOR_HDMIC/HDMID, and only the old drmEventContext is used
 * (version, vblank_handler, page_flip_handler; handler2/sequence are declared only to keep the
 * struct layout and are never set). Only fields that exist in that old layout are read below,
 * exactly as before. libdrm is loaded at runtime; see load_libdrm(). */

#define DRM_DISPLAY_MODE_LEN 32
#define DRM_PROP_NAME_LEN    32

#define fourcc_code(a, b, c, d) ((uint32_t)(a) | ((uint32_t)(b) << 8) | \
                                 ((uint32_t)(c) << 16) | ((uint32_t)(d) << 24))
#define DRM_FORMAT_RGB565 fourcc_code('R', 'G', '1', '6')

#define DRM_MODE_CONNECTOR_HDMIA  11
#define DRM_MODE_CONNECTOR_HDMIB  12
#define DRM_PLANE_TYPE_OVERLAY     0
#define DRM_PLANE_TYPE_PRIMARY     1
#define DRM_PLANE_TYPE_CURSOR      2
#define DRM_MODE_OBJECT_PLANE      0xeeeeeeee
#define DRM_CLIENT_CAP_UNIVERSAL_PLANES 2
#define DRM_CLIENT_CAP_ATOMIC          3
#define DRM_MODE_ATOMIC_NONBLOCK  0x0200
#define DRM_MODE_PAGE_FLIP_EVENT  0x01
#define DRM_EVENT_CONTEXT_VERSION 4

typedef enum {
    DRM_MODE_CONNECTED         = 1,
    DRM_MODE_DISCONNECTED      = 2,
    DRM_MODE_UNKNOWNCONNECTION = 3
} drmModeConnection;
typedef enum { DRM_MODE_SUBPIXEL_UNKNOWN = 1 } drmModeSubPixel;

typedef struct _drmModeModeInfo {
    uint32_t clock;
    uint16_t hdisplay, hsync_start, hsync_end, htotal, hskew;
    uint16_t vdisplay, vsync_start, vsync_end, vtotal, vscan;
    uint32_t vrefresh;
    uint32_t flags;
    uint32_t type;
    char name[DRM_DISPLAY_MODE_LEN];
} drmModeModeInfo, *drmModeModeInfoPtr;

typedef struct _drmModeRes {
    int count_fbs;
    uint32_t *fbs;
    int count_crtcs;
    uint32_t *crtcs;
    int count_connectors;
    uint32_t *connectors;
    int count_encoders;
    uint32_t *encoders;
    uint32_t min_width, max_width;
    uint32_t min_height, max_height;
} drmModeRes, *drmModeResPtr;

typedef struct _drmModeCrtc {
    uint32_t crtc_id;
    uint32_t buffer_id;
    uint32_t x, y;
    uint32_t width, height;
    int mode_valid;
    drmModeModeInfo mode;
    int gamma_size;
} drmModeCrtc, *drmModeCrtcPtr;

typedef struct _drmModeEncoder {
    uint32_t encoder_id;
    uint32_t encoder_type;
    uint32_t crtc_id;
    uint32_t possible_crtcs;
    uint32_t possible_clones;
} drmModeEncoder, *drmModeEncoderPtr;

typedef struct _drmModeConnector {
    uint32_t connector_id;
    uint32_t encoder_id;
    uint32_t connector_type;
    uint32_t connector_type_id;
    drmModeConnection connection;
    uint32_t mmWidth, mmHeight;
    drmModeSubPixel subpixel;
    int count_modes;
    drmModeModeInfoPtr modes;
    int count_props;
    uint32_t *props;
    uint64_t *prop_values;
    int count_encoders;
    uint32_t *encoders;
} drmModeConnector, *drmModeConnectorPtr;

struct drm_mode_property_enum;   /* kernel drm_mode.h; only used as a pointer here */

typedef struct _drmModeProperty {
    uint32_t prop_id;
    uint32_t flags;
    char name[DRM_PROP_NAME_LEN];
    int count_values;
    uint64_t *values;
    int count_enums;
    struct drm_mode_property_enum *enums;
    int count_blobs;
    uint32_t *blob_ids;
} drmModePropertyRes, *drmModePropertyPtr;

typedef struct _drmModeObjectProperties {
    uint32_t count_props;
    uint32_t *props;
    uint64_t *prop_values;
} drmModeObjectProperties, *drmModeObjectPropertiesPtr;

typedef struct _drmModePlane {
    uint32_t count_formats;
    uint32_t *formats;
    uint32_t plane_id;
    uint32_t crtc_id;
    uint32_t fb_id;
    uint32_t crtc_x, crtc_y;
    uint32_t x, y;
    uint32_t possible_crtcs;
    uint32_t gamma_size;
} drmModePlane, *drmModePlanePtr;

typedef struct _drmModePlaneRes {
    uint32_t count_planes;
    uint32_t *planes;
} drmModePlaneRes, *drmModePlaneResPtr;

typedef struct _drmModeAtomicReq drmModeAtomicReq, *drmModeAtomicReqPtr;

typedef struct _drmEventContext {
    int version;
    void (*vblank_handler)(int fd, unsigned int sequence, unsigned int tv_sec,
                           unsigned int tv_usec, void *user_data);
    void (*page_flip_handler)(int fd, unsigned int sequence, unsigned int tv_sec,
                              unsigned int tv_usec, void *user_data);
    void (*page_flip_handler2)(int fd, unsigned int sequence, unsigned int tv_sec,
                               unsigned int tv_usec, unsigned int crtc_id, void *user_data);
    void (*sequence_handler)(int fd, uint64_t sequence, uint64_t ns, uint64_t user_data);
} drmEventContext, *drmEventContextPtr;

/* kernel drm.h / drm_mode.h subset: dumb-buffer ioctls (ioctl numbers encode the struct size) */
#define DRM_IOCTL_BASE 'd'
#define DRM_IOWR(nr, type) _IOWR(DRM_IOCTL_BASE, nr, type)

struct drm_mode_create_dumb {
    uint32_t height;
    uint32_t width;
    uint32_t bpp;
    uint32_t flags;
    uint32_t handle;
    uint32_t pitch;
    uint64_t size;
};
struct drm_mode_map_dumb {
    uint32_t handle;
    uint32_t pad;
    uint64_t offset;
};
#define DRM_IOCTL_MODE_CREATE_DUMB DRM_IOWR(0xB2, struct drm_mode_create_dumb)
#define DRM_IOCTL_MODE_MAP_DUMB    DRM_IOWR(0xB3, struct drm_mode_map_dumb)

/* Every libdrm entry point used by this file, bound at startup with dlsym(). */
#define DRM_FUNCS(X) \
    X(drmIoctl, int, (int, unsigned long, void *)) \
    X(drmClose, int, (int)) \
    X(drmSetMaster, int, (int)) \
    X(drmDropMaster, int, (int)) \
    X(drmSetClientCap, int, (int, uint64_t, uint64_t)) \
    X(drmHandleEvent, int, (int, drmEventContextPtr)) \
    X(drmModeGetResources, drmModeResPtr, (int)) \
    X(drmModeFreeResources, void, (drmModeResPtr)) \
    X(drmModeGetConnector, drmModeConnectorPtr, (int, uint32_t)) \
    X(drmModeFreeConnector, void, (drmModeConnectorPtr)) \
    X(drmModeGetEncoder, drmModeEncoderPtr, (int, uint32_t)) \
    X(drmModeFreeEncoder, void, (drmModeEncoderPtr)) \
    X(drmModeGetCrtc, drmModeCrtcPtr, (int, uint32_t)) \
    X(drmModeFreeCrtc, void, (drmModeCrtcPtr)) \
    X(drmModeSetCrtc, int, (int, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t *, \
                            int, drmModeModeInfoPtr)) \
    X(drmModeAddFB, int, (int, uint32_t, uint32_t, uint8_t, uint8_t, uint32_t, uint32_t, \
                          uint32_t *)) \
    X(drmModeRmFB, int, (int, uint32_t)) \
    X(drmModeDestroyDumbBuffer, int, (int, uint32_t)) \
    X(drmModeSetPlane, int, (int, uint32_t, uint32_t, uint32_t, uint32_t, int32_t, int32_t, \
                             uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t)) \
    X(drmModeGetPlaneResources, drmModePlaneResPtr, (int)) \
    X(drmModeFreePlaneResources, void, (drmModePlaneResPtr)) \
    X(drmModeGetPlane, drmModePlanePtr, (int, uint32_t)) \
    X(drmModeFreePlane, void, (drmModePlanePtr)) \
    X(drmModeObjectGetProperties, drmModeObjectPropertiesPtr, (int, uint32_t, uint32_t)) \
    X(drmModeFreeObjectProperties, void, (drmModeObjectPropertiesPtr)) \
    X(drmModeGetProperty, drmModePropertyPtr, (int, uint32_t)) \
    X(drmModeFreeProperty, void, (drmModePropertyPtr)) \
    X(drmModeAtomicAlloc, drmModeAtomicReqPtr, (void)) \
    X(drmModeAtomicFree, void, (drmModeAtomicReqPtr)) \
    X(drmModeAtomicAddProperty, int, (drmModeAtomicReqPtr, uint32_t, uint32_t, uint64_t)) \
    X(drmModeAtomicCommit, int, (int, drmModeAtomicReqPtr, uint32_t, void *))

#define DRM_DECL(name, ret, args) static ret (*name) args;
DRM_FUNCS(DRM_DECL)
#undef DRM_DECL

static void *drm_handle;

#define PANEL_W 320
#define PANEL_H 170
#define OUT_W 1920
#define OUT_H 1020
#define CARD "/dev/dri/card0"
#define NSEC 1000000000LL

enum hmode { MIRROR_MODE, NATIVE_MODE };
enum flip { FLIP_LEGACY, FLIP_ATOMIC };

struct aprops {
    int ok;
    uint32_t fb_id, crtc_id;
    uint32_t src_x, src_y, src_w, src_h;
    uint32_t crtc_x, crtc_y, crtc_w, crtc_h;
};

struct ctx {
    int fd, sfd, master;
    enum hmode mode;
    enum flip flip;
    int scale, fps, period_ns;

    char src_path[32];
    int src_fd;
    uint8_t *src;
    size_t src_len;
    struct fb_var_screeninfo v;
    struct fb_fix_screeninfo f;
    int xoff, yoff;
    int sx, sy, sw, sh;             /* source rect in the fbdev, pixels */
    int dx, dy, dw, dh;             /* plane rect on the CRTC, pixels */

    uint32_t conn_id, crtc_id, plane_id;
    int crtc_index, plane_type;
    drmModeModeInfo mode_info;
    drmModeRes *res;
    drmModeCrtc *old;
    drmModePlane *saved_plane;       /* state before we took the plane */
    struct aprops ap;
    int atomic_capable, plane_taken, flip_pending;

    uint32_t fb_id[2], handle[2];
    size_t pitch[2], map_len[2];
    uint8_t *buf[2];
    int nbuf;

    int cleaned;
};

static struct ctx c;
static volatile sig_atomic_t stop_flag;
static drmEventContext evctx;

static void on_signal(int sig) { (void)sig; stop_flag = 1; }

static void info(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vfprintf(stdout, fmt, ap);
    va_end(ap);
    fflush(stdout);
}

static void errf(const char *fmt, ...) {
    va_list ap;
    fputs("hvs_mirror: ", stderr);
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
}

/* ---------------------------------------------------------------- libdrm load
 * Replaces the old -ldrm link dependency: dlopen the runtime library and bind every symbol
 * used. Anything missing is fatal (exit 1, nothing touched) so the launcher falls back to
 * fb_mirror. */
static int load_libdrm(void) {
    static const char *const sonames[] = {"libdrm.so.2", "libdrm.so"};
    const char *why = NULL;
    for (size_t i = 0; i < sizeof sonames / sizeof sonames[0] && !drm_handle; i++) {
        drm_handle = dlopen(sonames[i], RTLD_NOW | RTLD_LOCAL);
        if (!drm_handle) why = dlerror();
    }
    if (!drm_handle) {
        errf("cannot load libdrm.so.2 (or libdrm.so): %s", why ? why : "unknown error");
        return -1;
    }
    const char *missing = NULL;
    int nmiss = 0;
#define DRM_RESOLVE(name, ret, args) \
    if (!(name = (ret (*) args)dlsym(drm_handle, #name))) { \
        if (!missing) missing = #name; \
        nmiss++; \
    }
    DRM_FUNCS(DRM_RESOLVE)
#undef DRM_RESOLVE
    if (nmiss) {
        errf("libdrm is missing %d symbol(s), first: %s (libdrm too old?)", nmiss, missing);
        return -1;
    }
    return 0;
}

static long long now_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (long long)t.tv_sec * NSEC + t.tv_nsec;
}

static const char *usage(const char *argv0) {
    static char buf[256];
    snprintf(buf, sizeof buf,
             "usage: %s --mirror | --native3[=2|3|4] [--fps N]\n"
             "  --mirror    panel fb 320x170 -> 1920x1020 (6x)\n"
             "  --native3   app frame on HDMI fb -> 1920x1020 (default SCALE 3)\n", argv0);
    return buf;
}

/* ------------------------------------------------------------------ fbdev */

/* fb numbers can swap after a replug; go by geometry, as fb_mirror does. */
static const char *find_fb(int panel, int min_w, int min_h, char *buf, size_t n) {
    for (int i = 0; i < 8; i++) {
        struct fb_var_screeninfo v;
        snprintf(buf, n, "/dev/fb%d", i);
        int f = open(buf, O_RDONLY | O_CLOEXEC);
        if (f < 0) continue;
        int ok = !ioctl(f, FBIOGET_VSCREENINFO, &v) && v.bits_per_pixel == 16
                 && (panel ? (v.xres == PANEL_W && v.yres == PANEL_H)
                           : (v.xres >= (unsigned)min_w && v.yres >= (unsigned)min_h));
        close(f);
        if (ok) return buf;
    }
    return NULL;
}

static int open_source(int scale) {
    const char *env = c.mode == MIRROR_MODE ? "CZDJ_MIRROR_SRC" : "CZDJ_HDMI_FB";
    const char *path = getenv(env);
    if (path && !*path) path = NULL;
    if (!path) {
        if (c.mode == MIRROR_MODE)
            path = find_fb(1, 0, 0, c.src_path, sizeof c.src_path);
        else
            path = find_fb(0, PANEL_W * scale, PANEL_H * scale, c.src_path, sizeof c.src_path);
    }
    if (!path) {
        errf("no suitable framebuffer found (set %s); DRM left untouched", env);
        return -1;
    }
    c.sfd = open(path, O_RDONLY | O_CLOEXEC);
    if (c.sfd < 0) {
        errf("open %s: %s", path, strerror(errno));
        return -1;
    }
    if (ioctl(c.sfd, FBIOGET_VSCREENINFO, &c.v) || ioctl(c.sfd, FBIOGET_FSCREENINFO, &c.f)) {
        errf("fbdev ioctl on %s: %s", path, strerror(errno));
        return -1;
    }
    if (c.v.bits_per_pixel != 16 || c.v.red.offset != 11 || c.v.red.length != 5
        || c.v.green.offset != 5 || c.v.green.length != 6
        || c.v.blue.offset != 0 || c.v.blue.length != 5) {
        errf("%s is not RGB565 (16bpp 5/6/5); HVS needs RGB565", path);
        return -1;
    }
    unsigned vw = c.v.xres_virtual ? c.v.xres_virtual : c.v.xres;
    unsigned vh = c.v.yres_virtual ? c.v.yres_virtual : c.v.yres;
    size_t len = (size_t)c.f.line_length * vh;
    if (c.f.line_length <= 0) {
        errf("%s: invalid framebuffer stride", path);
        return -1;
    }
    if (c.f.smem_len && len > c.f.smem_len) len = c.f.smem_len;
    if (len < (size_t)vh * c.f.line_length) {
        errf("%s: smem_len too small for the virtual screen", path);
        return -1;
    }
    c.src = mmap(NULL, len, PROT_READ, MAP_SHARED, c.sfd, 0);
    if (c.src == MAP_FAILED) {
        c.src = NULL;
        errf("mmap %s: %s", path, strerror(errno));
        return -1;
    }
    c.src_len = len;
    c.xoff = (int)c.v.xoffset;
    c.yoff = (int)c.v.yoffset;

    if (c.mode == MIRROR_MODE) {
        c.sw = PANEL_W;
        c.sh = PANEL_H;
        c.sx = c.xoff;
        c.sy = c.yoff;
    } else {
        /* HdmiScreen centres W*SCALE x H*SCALE in the visible fb; copy exactly that rect. */
        c.sw = PANEL_W * scale;
        c.sh = PANEL_H * scale;
        if (c.v.xres < (unsigned)c.sw || c.v.yres < (unsigned)c.sh) {
            errf("%s is %ux%u, too small for SCALE %d (%dx%d)", path, c.v.xres, c.v.yres,
                 scale, c.sw, c.sh);
            return -1;
        }
        c.sx = ((int)c.v.xres - c.sw) / 2 + c.xoff;
        c.sy = ((int)c.v.yres - c.sh) / 2 + c.yoff;
    }
    if (c.f.line_length == 0
        || (size_t)c.f.line_length < (size_t)(c.sx + c.sw) * 2
        || (size_t)(c.sy + c.sh) * c.f.line_length > len
        || (unsigned)(c.sx + c.sw) > vw || (unsigned)(c.sy + c.sh) > vh) {
        errf("%s: source rect %d,%d %dx%d is outside the mapped framebuffer", path,
             c.sx, c.sy, c.sw, c.sh);
        return -1;
    }
    info("hvs_mirror: source %s %ux%u, rect %d,%d %dx%d\n",
         path, c.v.xres, c.v.yres, c.sx, c.sy, c.sw, c.sh);
    return 0;
}

static void copy_frame(int idx) {
    const uint8_t *row = c.src + (size_t)c.sy * c.f.line_length + (size_t)c.sx * 2;
    size_t bytes = (size_t)c.sw * 2;
    for (int y = 0; y < c.sh; y++)
        memcpy(c.buf[idx] + (size_t)y * c.pitch[idx], row + (size_t)y * c.f.line_length, bytes);
}

/* -------------------------------------------------------------------- DRM */

/* Fill the plane's "type" and the atomic property ids in one pass. */
static void inspect_plane(uint32_t plane_id, int *type, struct aprops *ap) {
    drmModeObjectProperties *props = drmModeObjectGetProperties(c.fd, plane_id, DRM_MODE_OBJECT_PLANE);
    *type = -1;
    if (ap) memset(ap, 0, sizeof *ap);
    if (!props) return;
    for (uint32_t i = 0; i < props->count_props; i++) {
        drmModePropertyRes *p = drmModeGetProperty(c.fd, props->props[i]);
        if (!p) continue;
        const char *name = p->name;
        if (!strcmp(name, "type")) {
            *type = (int)props->prop_values[i];
        } else if (ap) {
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

static int crtc_index(void) {
    for (int i = 0; i < c.res->count_crtcs; i++)
        if (c.res->crtcs[i] == c.crtc_id) return i;
    return -1;
}

/* HDMI only: the panel connector may be the first connected one. */
static int find_hdmi_crtc(void) {
    for (int i = 0; i < c.res->count_connectors; i++) {
        drmModeConnector *cn = drmModeGetConnector(c.fd, c.res->connectors[i]);
        if (!cn) continue;
        int hdmi = cn->connector_type == DRM_MODE_CONNECTOR_HDMIA
                   || cn->connector_type == DRM_MODE_CONNECTOR_HDMIB;
        if (!hdmi || cn->connection != DRM_MODE_CONNECTED || !cn->count_modes) {
            drmModeFreeConnector(cn);
            continue;
        }
        int best = -1;
        for (int m = 0; m < cn->count_modes; m++) {
            drmModeModeInfo *mi = &cn->modes[m];
            if (mi->hdisplay < OUT_W || mi->vdisplay < OUT_H) continue;
            if (best < 0 || mi->vrefresh > cn->modes[best].vrefresh
                || (mi->vrefresh == cn->modes[best].vrefresh
                    && mi->hdisplay * mi->vdisplay > cn->modes[best].hdisplay * cn->modes[best].vdisplay))
                best = m;
        }
        if (best < 0) {
            errf("HDMI connector %u has no mode that fits %dx%d", cn->connector_id, OUT_W, OUT_H);
            drmModeFreeConnector(cn);
            continue;
        }
        uint32_t crtc = 0;
        drmModeEncoder *e = cn->encoder_id ? drmModeGetEncoder(c.fd, cn->encoder_id) : NULL;
        if (e) {
            crtc = e->crtc_id;
            drmModeFreeEncoder(e);
        }
        if (!crtc) {
            for (int k = 0; k < c.res->count_encoders && !crtc; k++) {
                e = drmModeGetEncoder(c.fd, c.res->encoders[k]);
                if (!e) continue;
                for (int j = 0; j < cn->count_encoders; j++)
                    if (cn->encoders[j] == e->encoder_id && e->crtc_id) { crtc = e->crtc_id; break; }
                drmModeFreeEncoder(e);
            }
        }
        if (crtc) {
            c.conn_id = cn->connector_id;
            c.crtc_id = crtc;
            c.mode_info = cn->modes[best];
        }
        drmModeFreeConnector(cn);
        if (c.crtc_id) return 0;
    }
    errf("no connected HDMI connector with a usable CRTC on " CARD);
    return -1;
}

/* Overlay first, primary next; never steal a plane that drives another output. */
static int find_plane(void) {
    drmModePlaneRes *pr = drmModeGetPlaneResources(c.fd);
    if (!pr) {
        errf("drmModeGetPlaneResources: %s", strerror(errno));
        return -1;
    }
    drmModePlane *best = NULL;
    struct aprops best_ap = {0};
    int best_type = -1, best_score = -1;
    for (uint32_t i = 0; i < pr->count_planes; i++) {
        drmModePlane *p = drmModeGetPlane(c.fd, pr->planes[i]);
        if (!p) continue;
        int rgb = 0;
        for (uint32_t k = 0; k < p->count_formats; k++)
            if (p->formats[k] == DRM_FORMAT_RGB565) rgb = 1;
        int usable = rgb && c.crtc_index >= 0 && c.crtc_index < 32
                     && (p->possible_crtcs & (1u << c.crtc_index))
                     && (!p->crtc_id || p->crtc_id == c.crtc_id);
        int type = -1;
        struct aprops ap = {0};
        if (usable) {
            inspect_plane(p->plane_id, &type, &ap);
            if (type == DRM_PLANE_TYPE_CURSOR) usable = 0;
        }
        int score = type == DRM_PLANE_TYPE_OVERLAY ? 2 : type == DRM_PLANE_TYPE_PRIMARY ? 1 : 0;
        if (usable && score > best_score) {
            if (best) drmModeFreePlane(best);
            best = p;
            best_ap = ap;
            best_type = type;
            best_score = score;
        } else {
            drmModeFreePlane(p);
        }
    }
    drmModeFreePlaneResources(pr);
    if (!best) {
        errf("no unused RGB565 plane can drive HDMI CRTC %u", c.crtc_id);
        return -1;
    }
    c.saved_plane = best;           /* keep the pre-HVS state for restore */
    c.plane_id = best->plane_id;
    c.plane_type = best_type;
    c.ap = best_ap;
    return 0;
}

static int create_buffers(void) {
    struct drm_mode_create_dumb creq;
    memset(&creq, 0, sizeof creq);
    creq.width = (uint32_t)c.sw;
    creq.height = (uint32_t)c.sh;
    creq.bpp = 16;
    for (int i = 0; i < 2; i++) {
        if (drmIoctl(c.fd, DRM_IOCTL_MODE_CREATE_DUMB, &creq)) {
            errf("create dumb buffer %d: %s", i, strerror(errno));
            return -1;
        }
        c.nbuf = i + 1;             /* own it even if AddFB/map fails below */
        c.handle[i] = creq.handle;
        c.pitch[i] = creq.pitch;
        if (creq.pitch < (size_t)c.sw * 2 || creq.size < creq.pitch * creq.height) {
            errf("dumb buffer %d has bad geometry (pitch %u, size %llu)", i,
                 creq.pitch, (unsigned long long)creq.size);
            return -1;
        }
        if (drmModeAddFB(c.fd, (uint32_t)c.sw, (uint32_t)c.sh, 16, 16, creq.pitch,
                         creq.handle, &c.fb_id[i])) {
            errf("drmModeAddFB %d: %s", i, strerror(errno));
            return -1;
        }
        struct drm_mode_map_dumb mreq;
        memset(&mreq, 0, sizeof mreq);
        mreq.handle = creq.handle;
        if (drmIoctl(c.fd, DRM_IOCTL_MODE_MAP_DUMB, &mreq)) {
            errf("map dumb buffer %d: %s", i, strerror(errno));
            return -1;
        }
        c.map_len[i] = creq.size;   /* NOT sw*sh*2: pitch is aligned by the kernel */
        c.buf[i] = mmap(NULL, c.map_len[i], PROT_READ | PROT_WRITE, MAP_SHARED, c.fd, mreq.offset);
        if (c.buf[i] == MAP_FAILED) {
            c.buf[i] = NULL;
            errf("mmap dumb buffer %d: %s", i, strerror(errno));
            return -1;
        }
        memset(c.buf[i], 0, c.map_len[i]);
    }
    return 0;
}

static drmModeAtomicReqPtr build_request(uint32_t fb_id) {
    drmModeAtomicReq *r = drmModeAtomicAlloc();
    if (!r) return NULL;
    struct { uint32_t prop; uint64_t val; } p[] = {
        {c.ap.fb_id, fb_id}, {c.ap.crtc_id, c.crtc_id},
        {c.ap.src_x, 0}, {c.ap.src_y, 0},
        {c.ap.src_w, (uint64_t)c.sw << 16}, {c.ap.src_h, (uint64_t)c.sh << 16},
        {c.ap.crtc_x, (uint64_t)c.dx}, {c.ap.crtc_y, (uint64_t)c.dy},
        {c.ap.crtc_w, (uint64_t)c.dw}, {c.ap.crtc_h, (uint64_t)c.dh},
    };
    for (size_t i = 0; i < sizeof p / sizeof p[0]; i++)
        if (drmModeAtomicAddProperty(r, c.plane_id, p[i].prop, p[i].val) < 0) {
            drmModeAtomicFree(r);
            return NULL;
        }
    return r;
}

static int set_plane_legacy(uint32_t fb_id) {
    return drmModeSetPlane(c.fd, c.plane_id, c.crtc_id, fb_id, 0,
                           c.dx, c.dy, c.dw, c.dh, 0, 0,
                           (uint32_t)c.sw << 16, (uint32_t)c.sh << 16);
}

/* drmModeSetPlane() is a legacy immediate update: no completion event, so VC4 may apply it
 * mid-scanout. Atomic commits with PAGE_FLIP_EVENT are used when the plane exposes all props;
 * legacy mode is kept as a fallback and is reported as possibly tearing. */
static void page_flip(int fd, unsigned frame, unsigned sec, unsigned usec, void *data) {
    (void)fd; (void)frame; (void)sec; (void)usec; (void)data;
    c.flip_pending = 0;
}
static void page_flip2(int fd, unsigned frame, unsigned int sec, unsigned int usec, void *data) {
    (void)fd; (void)frame; (void)sec; (void)usec; (void)data;
    c.flip_pending = 0;
}

static void drain_events(int timeout_ms) {
    struct pollfd pfd = {c.fd, POLLIN, 0};
    long long deadline = now_ns() + (long long)timeout_ms * 1000000LL;
    while (c.flip_pending && now_ns() < deadline) {
        int rc = poll(&pfd, 1, 20);
        if (rc < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (rc > 0 && (pfd.revents & POLLIN)) drmHandleEvent(c.fd, &evctx);
    }
}

static void wait_flip(void) {
    long long deadline = now_ns() + 1000000000LL;
    while (c.flip_pending && !stop_flag && now_ns() < deadline) drain_events(40);
    if (c.flip_pending && !stop_flag) {
        errf("no page-flip event within 1 s: switching to legacy drmModeSetPlane");
        c.flip = FLIP_LEGACY;
        c.flip_pending = 0;
    }
}

static int setup_drm(void) {
    c.fd = open(CARD, O_RDWR | O_CLOEXEC);
    if (c.fd < 0) {
        errf("cannot open %s: %s (DRM unavailable)", CARD, strerror(errno));
        return -1;
    }
    if (drmSetMaster(c.fd)) {
        errf("drmSetMaster on %s failed: %s (another master/compositor owns DRM?)",
             CARD, strerror(errno));
        return -1;
    }
    c.master = 1;
    if (drmSetClientCap(c.fd, DRM_CLIENT_CAP_UNIVERSAL_PLANES, 1))
        errf("warning: cannot enable universal planes: %s", strerror(errno));
    if (!drmSetClientCap(c.fd, DRM_CLIENT_CAP_ATOMIC, 1)) {
        c.atomic_capable = 1;
        memset(&evctx, 0, sizeof evctx);
        evctx.version = DRM_EVENT_CONTEXT_VERSION;
        evctx.page_flip_handler = page_flip2;
    } else {
        errf("warning: atomic DRM not available: %s", strerror(errno));
    }
    c.res = drmModeGetResources(c.fd);
    if (!c.res) {
        errf("drmModeGetResources: %s", strerror(errno));
        return -1;
    }
    if (find_hdmi_crtc()) return -1;
    c.crtc_index = crtc_index();
    c.old = drmModeGetCrtc(c.fd, c.crtc_id);
    if (!c.old) {
        errf("drmModeGetCrtc(%u): %s", c.crtc_id, strerror(errno));
        return -1;
    }
    if (c.mode_info.hdisplay < OUT_W || c.mode_info.vdisplay < OUT_H) {
        errf("HDMI mode %dx%d is smaller than %dx%d", c.mode_info.hdisplay,
             c.mode_info.vdisplay, OUT_W, OUT_H);
        return -1;
    }
    c.dw = OUT_W;
    c.dh = OUT_H;
    c.dx = (c.mode_info.hdisplay - c.dw) / 2;
    c.dy = (c.mode_info.vdisplay - c.dh) / 2;  /* fb_mirror also centres vertically */
    if (find_plane()) return -1;
    if (create_buffers()) return -1;

    copy_frame(0);                  /* validate with a real frame, never with black */
    if (c.atomic_capable && c.ap.ok) {
        drmModeAtomicReq *r = build_request(c.fb_id[0]);
        int rc = r ? drmModeAtomicCommit(c.fd, r, 0, NULL) : -EINVAL;
        if (r) drmModeAtomicFree(r);
        if (!rc) {
            c.flip = FLIP_ATOMIC;
        } else {
            errf("atomic plane commit rejected (%s); trying legacy drmModeSetPlane",
                 strerror(-rc));
        }
    }
    if (c.flip == FLIP_LEGACY && set_plane_legacy(c.fb_id[0])) {
        errf("plane %u rejected RGB565 frame %u: %s (caller should use fb_mirror)",
             c.plane_id, c.fb_id[0], strerror(errno));
        return -1;
    }
    c.plane_taken = 1;
    info("hvs_mirror: %s %dx%d@%d, plane %u (%s), %dx%d -> %d,%d %dx%d, %s, %d fps\n",
         c.mode_info.name, c.mode_info.hdisplay, c.mode_info.vdisplay, c.mode_info.vrefresh,
         c.plane_id, c.plane_type == DRM_PLANE_TYPE_OVERLAY ? "overlay"
                     : c.plane_type == DRM_PLANE_TYPE_PRIMARY ? "primary" : "unknown",
         c.sw, c.sh, c.dx, c.dy, c.dw, c.dh,
         c.flip == FLIP_ATOMIC ? "atomic page flips" : "legacy SetPlane (may tear)", c.fps);
    return 0;
}

/* ------------------------------------------------------------- main loop */

static void pace(struct timespec *next) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    long long due = (long long)next->tv_sec * NSEC + next->tv_nsec;
    long long cur = (long long)now.tv_sec * NSEC + now.tv_nsec;
    if (cur > due + 2LL * c.period_ns) *next = now;   /* never burst to catch up */
    next->tv_nsec += c.period_ns;
    while (next->tv_nsec >= NSEC) { next->tv_nsec -= NSEC; next->tv_sec++; }
    struct timespec target = *next;
    while (!stop_flag && clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &target, NULL) == -1
           && errno == EINTR) { }
}

static int run_loop(void) {
    int rc = 0, front = 0;
    struct timespec next;
    clock_gettime(CLOCK_MONOTONIC, &next);
    long long t0 = now_ns(), frames = 0;
    while (!stop_flag) {
        wait_flip();
        if (stop_flag) break;
        int back = 1 - front;
        copy_frame(back);
        int flip_ok = 0;
        if (c.flip == FLIP_ATOMIC) {
            drmModeAtomicReq *r = build_request(c.fb_id[back]);
            c.flip_pending = 1;     /* set before commit: the event can arrive immediately */
            int ret = r ? drmModeAtomicCommit(c.fd, r,
                        DRM_MODE_ATOMIC_NONBLOCK | DRM_MODE_PAGE_FLIP_EVENT, NULL) : -EINVAL;
            if (r) drmModeAtomicFree(r);
            if (!ret) {
                flip_ok = 1;
            } else {
                c.flip_pending = 0;
                errf("atomic flip failed: %s; falling back to legacy SetPlane", strerror(-ret));
                c.flip = FLIP_LEGACY;
            }
        }
        if (!flip_ok) {
            if (set_plane_legacy(c.fb_id[back])) {
                errf("drmModeSetPlane failed: %s", strerror(errno));
                rc = 1;
                break;
            }
        }
        front = back;
        frames++;
        pace(&next);
        long long elapsed = now_ns() - t0;
        if (elapsed >= 2LL * NSEC) {
            printf("%.1f fps\n", frames * (double)NSEC / elapsed);
            fflush(stdout);
            frames = 0;
            t0 = now_ns();
        }
    }
    return rc;
}

/* ---------------------------------------------------------------- cleanup */

/* Idempotent: called explicitly and from atexit, on every exit path. */
static void cleanup(void) {
    if (c.cleaned) return;
    c.cleaned = 1;
    if (c.fd >= 0) {
        drain_events(250);          /* let the last flip retire before touching the plane */
        if (c.plane_taken && drmModeSetPlane(c.fd, c.plane_id, c.crtc_id, 0, 0,
                                             0, 0, 0, 0, 0, 0, 0, 0))
            errf("warning: cannot disable HVS plane %u: %s", c.plane_id, strerror(errno));
        if (c.old && c.old->buffer_id && c.conn_id) {
            uint32_t conns[1] = {c.conn_id};
            if (drmModeSetCrtc(c.fd, c.crtc_id, c.old->buffer_id, c.old->x, c.old->y,
                               conns, 1, &c.old->mode))
                errf("warning: cannot restore console CRTC: %s", strerror(errno));
        } else {
            errf("warning: no previous console framebuffer to restore");
        }
        for (int i = 0; i < c.nbuf; i++) {
            if (c.buf[i]) munmap(c.buf[i], c.map_len[i]);
            if (c.fb_id[i]) drmModeRmFB(c.fd, c.fb_id[i]);
            if (c.handle[i]) drmModeDestroyDumbBuffer(c.fd, c.handle[i]);
        }
    }
    if (c.src) munmap(c.src, c.src_len);
    if (c.sfd >= 0) close(c.sfd);
    if (c.old) drmModeFreeCrtc(c.old);
    if (c.saved_plane) drmModeFreePlane(c.saved_plane);
    if (c.res) drmModeFreeResources(c.res);
    if (c.master) drmDropMaster(c.fd);
    if (c.fd >= 0) drmClose(c.fd);
    if (c.master) info("hvs_mirror: stopped, console restored\n");
}

int main(int argc, char **argv) {
    c.fd = c.sfd = -1;
    c.mode = NATIVE_MODE;
    c.scale = 3;
    c.fps = 60;
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (!strcmp(a, "--help")) { info("%s", usage(argv[0])); return 0; }
        if (!strcmp(a, "--mirror")) { c.mode = MIRROR_MODE; continue; }
        if (!strncmp(a, "--native3", 9) && (a[9] == 0 || a[9] == '=')) {
            c.mode = NATIVE_MODE;
            if (a[9] == '=') {
                char *end = NULL;
                long v = strtol(a + 10, &end, 10);
                if (*end || (v != 2 && v != 3 && v != 4)) {
                    errf("SCALE must be 2, 3 or 4");
                    return 2;
                }
                c.scale = (int)v;
            } else if (i + 1 < argc && argv[i + 1][0] >= '2' && argv[i + 1][0] <= '4'
                       && !argv[i + 1][1]) {
                c.scale = argv[++i][0] - '0';
            }
            continue;
        }
        if (!strcmp(a, "--fps") && i + 1 < argc) {
            char *end = NULL;
            long v = strtol(argv[++i], &end, 10);
            if (*end || v < 1 || v > 240) { errf("bad --fps value"); return 2; }
            c.fps = (int)v;
            continue;
        }
        errf("unknown argument: %s\n%s", a, usage(argv[0]));
        return 2;
    }
    if (load_libdrm()) return 1;
    c.period_ns = NSEC / c.fps;

    if (atexit(cleanup)) {
        errf("atexit failed");
        return 1;
    }
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_signal;
    sigemptyset(&sa.sa_mask);
    if (sigaction(SIGINT, &sa, NULL) || sigaction(SIGTERM, &sa, NULL)) {
        errf("sigaction: %s", strerror(errno));
        return 1;
    }
    if (open_source(c.scale)) return 1;
    if (stop_flag) return 0;
    if (setup_drm()) return 1;
    int rc = run_loop();
    if (rc) errf("presentation failed; caller should fall back to fb_mirror");
    return rc;
}
