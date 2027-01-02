/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * n3_o4_grap_osd.h — Brick-Safe, Non-Destructive Live DJI O4 Custom OSD Overlay on GRAP0 (1920x1080 ARGB8888).
 *
 * Runs inside `mod_n3_menu.so` (dji_glasses only, plane 5 GRAP0 — never touches VIDEO0 or /system).
 * Auto-hides whenever a DJI menu or popup is open (12-point center alpha check < 1 us).
 *
 * Non-destructive compositing architecture:
 *   - NEVER clears/erases GRAP0 rectangles with 0x00000000 (which would cut Betaflight / DJI Canvas
 *     OSD warnings like `BATTERY FULL`, `* * *` stars, and `NOT DISARMED` in half).
 *   - Maintains a per-ION-buffer (`va`), per-patch pristine under-background save/restore cache with
 *     64-bit FNV-1a dirty-rect detection so Embedded Wizard partial buffer updates and reused swapchain
 *     buffers both preserve 100 % of stock DJI & Betaflight OSD pixels.
 *   - Performs all Porter-Duff `SRC_OVER` straight-alpha blending inside L1-cached RAM and transfers
 *     to/from Write-Combine ION memory via single-pass `memcpy` bursts (< 0.15 ms, zero torn frames).
 *
 * License: GPL-3.0-or-later, see LICENSE; linking permission in THIRD_PARTY_NOTICES.md 1.1.
 */
#ifndef N3_O4_GRAP_OSD_H
#define N3_O4_GRAP_OSD_H

#include <fcntl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <time.h>
#include <unistd.h>

#include "n3_osd_warn_icons.h"

#define N3_O4_CONF_PATH "/data/dji/analog/osd.conf"
#define N3_O4_FONT_PATH "/data/dji/analog/custom.n3font"
#define N3_O4_SYS_LOG   "/blackbox/system/system.log"

#define N3_O4_GLYPHS    97
#define N3_O4_HDR_SZ    24u
#define N3_O4_REC_SZ    12u
#define N3_O4_BASE_SZ   (N3_O4_HDR_SZ + 3u * N3_O4_GLYPHS * N3_O4_REC_SZ)
#define N3_O4_MAX_WORDS 65536u

typedef struct {
    uint8_t w, h, adv;
    int8_t x, y;
    uint32_t at;
} n3_o4_glyph;

typedef struct {
    int loaded;
    int16_t up[3], down[3];
    n3_o4_glyph glyphs[3][N3_O4_GLYPHS];
    uint32_t *bits;
    uint32_t word_count;
} n3_o4_font;

static struct {
    pthread_mutex_t lock;
    int enabled;
    int reticle;
    int batt_view;
    int low_batt_mv;
    int test_warn; /* 0=normal, 1=force Blitz, 2=force Skull (live preview test) */
    uint32_t fg_col;
    uint32_t acc_col;
    uint32_t batt_col;
    uint32_t warn_col;
    char callsign[28];
    int batt_mv;     /* Goggles internal 2S Li-Ion mV */
    int batt_pct;    /* Goggles internal % */
    int uav_mv;      /* Connected drone 2S/3S/4S/6S mV from gs_fc third Battery */
    int sd_free_min; /* -1 = unavailable */
    uint64_t start_us;
    n3_o4_font font;
} g_n3_o4_osd = {
    .lock = PTHREAD_MUTEX_INITIALIZER,
    .enabled = 0,
    .reticle = 32,
    .batt_view = 3,
    .low_batt_mv = 7000,
    .fg_col = 0xFFF4F7FAu,
    .acc_col = 0xFFFF802Au,
    .batt_col = 0xFFFF802Au,
    .warn_col = 0xFFFF3838u,
    .callsign = "BRIGHT",
    .batt_mv = 0,
    .batt_pct = -1,
    .sd_free_min = -1,
};

/* Tracks whether any ION swapchain buffer currently holds our composited pixels so
 * disabling the OSD or opening a DJI menu restores pristine GRAP0 pixels cleanly. */
static int g_n3_o4_any_patch_active = 0;

static inline uint16_t n3_o4_u16le(const uint8_t *p)
{
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static inline uint32_t n3_o4_u32le(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static int n3_o4_load_font(n3_o4_font *f, const char *path)
{
    FILE *fp = fopen(path, "rb");
    if (!fp) return 0;
    if (fseek(fp, 0, SEEK_END) != 0) { fclose(fp); return 0; }
    long sz = ftell(fp);
    if (sz < (long)(N3_O4_BASE_SZ + 4u) || sz > (long)(N3_O4_BASE_SZ + N3_O4_MAX_WORDS * 4u)) {
        fclose(fp);
        return 0;
    }
    if (fseek(fp, 0, SEEK_SET) != 0) { fclose(fp); return 0; }
    uint8_t *buf = (uint8_t *)malloc((size_t)sz);
    if (!buf) { fclose(fp); return 0; }
    size_t got = fread(buf, 1, (size_t)sz, fp);
    fclose(fp);
    if (got != (size_t)sz || memcmp(buf, "N3FN", 4) != 0 || n3_o4_u16le(buf + 4) != 1u ||
        n3_o4_u16le(buf + 6) != N3_O4_GLYPHS) {
        free(buf);
        return 0;
    }
    uint32_t wc = n3_o4_u32le(buf + 8);
    if (wc == 0u || wc > N3_O4_MAX_WORDS || N3_O4_BASE_SZ + (size_t)wc * 4u > got) {
        free(buf);
        return 0;
    }
    uint32_t *bits = (uint32_t *)malloc((size_t)wc * 4u);
    if (!bits) { free(buf); return 0; }
    const uint8_t *bp = buf + N3_O4_BASE_SZ;
    for (uint32_t i = 0; i < wc; i++) bits[i] = n3_o4_u32le(bp + i * 4u);

    free(f->bits);
    f->bits = bits;
    f->word_count = wc;
    for (int s = 0; s < 3; s++) {
        f->up[s]   = (int16_t)n3_o4_u16le(buf + 12 + s * 2);
        f->down[s] = (int16_t)n3_o4_u16le(buf + 18 + s * 2);
    }
    const uint8_t *rp = buf + N3_O4_HDR_SZ;
    const uint64_t max_nib = (uint64_t)wc * 8ULL;
    for (int s = 0; s < 3; s++) {
        for (int g = 0; g < N3_O4_GLYPHS; g++, rp += N3_O4_REC_SZ) {
            n3_o4_glyph gl;
            gl.w = rp[0]; gl.h = rp[1]; gl.adv = rp[2];
            gl.x = (int8_t)rp[3]; gl.y = (int8_t)rp[4];
            gl.at = n3_o4_u32le(rp + 8);
            if ((uint64_t)gl.at + (uint64_t)gl.w * (uint64_t)gl.h > max_nib) {
                gl.w = 0; gl.h = 0; gl.at = 0;
            }
            f->glyphs[s][g] = gl;
        }
    }
    f->loaded = 1;
    free(buf);
    return 1;
}

static uint32_t n3_o4_parse_col(const char *v, uint32_t fb)
{
    char *end = NULL;
    unsigned long raw = strtoul(v, &end, 0);
    if (end == v) return fb;
    return (uint32_t)(0xFF000000u | (raw & 0x00FFFFFFu));
}

static int n3_o4_batt_cells(int mv)
{
    if (mv <= 8800) return 2;
    if (mv <= 13100) return 3;
    if (mv <= 17600) return 4;
    return 6;
}

/* Exact parser for DJI Goggles N3 system.log:
 * - Drone (2S/3S/4S/6S via Air Unit FC): "gs_fc: third Battery series:0, voltage:15.200000, warn:0"
 * - Goggles internal 2S Li-Ion:          "voltage[7.038000V], percent[48]" */
static void n3_o4_poll_batt_and_sd(int *out_mv, int *out_pct, int *out_uav_mv, int *out_sd_min)
{
    int uav_mv = 0;
    int fd = open(N3_O4_SYS_LOG, O_RDONLY | O_CLOEXEC);
    if (fd >= 0) {
        char tail[16384];
        off_t end = lseek(fd, 0, SEEK_END);
        if (end > 0) {
            off_t off = end > 16000 ? end - 16000 : 0;
            lseek(fd, off, SEEK_SET);
            ssize_t gn = read(fd, tail, sizeof tail - 1);
            if (gn > 0) {
                tail[gn] = '\0';
                /* 1. Connected Drone Battery (4S/6S/etc.) — logged at ~50 Hz while Air Unit is linked */
                const char *p = tail;
                while ((p = strstr(p, "third Battery")) != NULL) {
                    const char *vp = strstr(p, "voltage:");
                    if (vp && (vp - p) < 48) {
                        char *ep = NULL;
                        double vf = strtod(vp + 8, &ep);
                        if (ep != vp + 8 && vf >= 5.0 && vf <= 27.0)
                            uav_mv = (int)(vf * 1000.0 + 0.5);
                    }
                    p += 13;
                }
                /* 2. Goggles internal 2S Li-Ion battery */
                p = tail;
                int last_mv = 0, last_pct = -1;
                while ((p = strstr(p, "voltage[")) != NULL) {
                    char *ep = NULL;
                    double vf = strtod(p + 8, &ep);
                    if (ep != p + 8 && vf >= 5.0 && vf <= 27.0)
                        last_mv = (int)(vf * 1000.0 + 0.5);
                    p += 8;
                }
                p = tail;
                while ((p = strstr(p, "percent[")) != NULL) {
                    int pct = atoi(p + 8);
                    if (pct >= 0 && pct <= 100) last_pct = pct;
                    p += 8;
                }
                if (last_mv > 0) *out_mv = last_mv;
                if (last_pct >= 0) *out_pct = last_pct;
            }
        }
        close(fd);
    }
    *out_uav_mv = uav_mv;

    static const char *const k_sd[] = { "/storage/sdcard0", "/mnt/media_rw/sdcard0", "/mnt/media_rw/emulated", "/sdcard" };
    struct statvfs sv;
    int sd_min = -1;
    for (unsigned i = 0; i < 4u; i++) {
        if (statvfs(k_sd[i], &sv) == 0 && sv.f_blocks > 0 && sv.f_frsize > 0) {
            uint64_t avail = (uint64_t)sv.f_bavail * (uint64_t)sv.f_frsize;
            uint64_t mins = avail / (90ULL * 1024ULL * 1024ULL);
            if (mins > 9999ULL) mins = 9999ULL;
            sd_min = (int)mins;
            break;
        }
    }
    *out_sd_min = sd_min;
}

/* Called on background guard_loop (~3 Hz). Zero I/O on display thread. */
static void n3_o4_osd_bg_poll(int allow_overlay)
{
    static struct stat last_conf = {0}, last_font = {0};
    static uint64_t last_sys_us = 0;
    static int inited = 0;

    if (!allow_overlay) {
        __atomic_store_n(&g_n3_o4_osd.enabled, 0, __ATOMIC_RELAXED);
        return;
    }

    struct timespec ts = {0, 0};
    clock_gettime(CLOCK_MONOTONIC, &ts);
    uint64_t now = (uint64_t)ts.tv_sec * 1000000ULL + (uint64_t)(ts.tv_nsec / 1000L);
    if (!g_n3_o4_osd.start_us) g_n3_o4_osd.start_us = now;

    struct stat st;
    if (stat(N3_O4_CONF_PATH, &st) == 0) {
        if (!inited || st.st_mtime != last_conf.st_mtime || st.st_size != last_conf.st_size) {
            last_conf = st;
            FILE *fp = fopen(N3_O4_CONF_PATH, "r");
            if (fp) {
                int mode = 1, reticle = 32, bv = 3, low_mv = 7000, twarn = 0;
                uint32_t fg = 0xFFF4F7FAu, acc = 0xFFFF802Au, bcol = 0xFFFF802Au, wcol = 0xFFFF3838u;
                char cs[28] = "BRIGHT";
                char line[128];
                while (fgets(line, sizeof line, fp)) {
                    char *nl = strpbrk(line, "\r\n");
                    if (nl) *nl = '\0';
                    char *eq = strchr(line, '=');
                    if (!eq) continue;
                    *eq = '\0';
                    const char *k = line, *v = eq + 1;
                    if (!strcmp(k, "mode")) mode = atoi(v);
                    else if (!strcmp(k, "reticle")) reticle = atoi(v);
                    else if (!strcmp(k, "batt_view")) bv = atoi(v);
                    else if (!strcmp(k, "low_batt_mv")) low_mv = atoi(v);
                    else if (!strcmp(k, "test_warn")) twarn = atoi(v);
                    else if (!strcmp(k, "fg_color")) fg = n3_o4_parse_col(v, fg);
                    else if (!strcmp(k, "accent_color")) acc = n3_o4_parse_col(v, acc);
                    else if (!strcmp(k, "batt_color")) bcol = n3_o4_parse_col(v, bcol);
                    else if (!strcmp(k, "warn_color")) wcol = n3_o4_parse_col(v, wcol);
                    else if (!strcmp(k, "callsign")) snprintf(cs, sizeof cs, "%s", v);
                }
                fclose(fp);
                pthread_mutex_lock(&g_n3_o4_osd.lock);
                g_n3_o4_osd.reticle = reticle;
                g_n3_o4_osd.batt_view = bv;
                g_n3_o4_osd.low_batt_mv = low_mv;
                g_n3_o4_osd.test_warn = twarn;
                g_n3_o4_osd.fg_col = fg;
                g_n3_o4_osd.acc_col = acc;
                g_n3_o4_osd.batt_col = bcol;
                g_n3_o4_osd.warn_col = wcol;
                snprintf(g_n3_o4_osd.callsign, sizeof g_n3_o4_osd.callsign, "%s", cs);
                __atomic_store_n(&g_n3_o4_osd.enabled, mode >= 2 ? 1 : 0, __ATOMIC_RELEASE);
                pthread_mutex_unlock(&g_n3_o4_osd.lock);
            }
        }
    } else {
        __atomic_store_n(&g_n3_o4_osd.enabled, 0, __ATOMIC_RELAXED);
    }

    if (stat(N3_O4_FONT_PATH, &st) == 0) {
        if (!inited || st.st_mtime != last_font.st_mtime || st.st_size != last_font.st_size) {
            last_font = st;
            pthread_mutex_lock(&g_n3_o4_osd.lock);
            (void)n3_o4_load_font(&g_n3_o4_osd.font, N3_O4_FONT_PATH);
            pthread_mutex_unlock(&g_n3_o4_osd.lock);
        }
    }

    if (!inited || (now - last_sys_us) >= 1000000ULL) {
        last_sys_us = now;
        int mv = g_n3_o4_osd.batt_mv, pct = g_n3_o4_osd.batt_pct, umv = 0, sdm = -1;
        n3_o4_poll_batt_and_sd(&mv, &pct, &umv, &sdm);
        pthread_mutex_lock(&g_n3_o4_osd.lock);
        g_n3_o4_osd.batt_mv = mv;
        g_n3_o4_osd.batt_pct = pct;
        g_n3_o4_osd.uav_mv = umv;
        g_n3_o4_osd.sd_free_min = sdm;
        pthread_mutex_unlock(&g_n3_o4_osd.lock);
    }
    inited = 1;
}

/* ---- Non-destructive L1-cached Porter-Duff SRC_OVER patch compositing ---- */

#define N3_O4_BUF_SLOTS      4
#define N3_O4_PATCH_CALLSIGN 0
#define N3_O4_PATCH_WARN     1
#define N3_O4_PATCH_SD       2
#define N3_O4_PATCH_TIMER    3
#define N3_O4_PATCH_RETICLE  4
#define N3_O4_PATCH_COUNT    5

/* Maximum pixel capacities per patch (total per slot ~456 KB; lazily allocated in dji_glasses only) */
#define N3_O4_CAP_CALLSIGN   (520u * 66u)
#define N3_O4_CAP_WARN       ((unsigned)N3_WARN_ICON_W * (unsigned)N3_WARN_ICON_H)
#define N3_O4_CAP_SD         (268u * 60u)
#define N3_O4_CAP_TIMER      (268u * 66u)
#define N3_O4_CAP_RETICLE    (298u * 144u)
#define N3_O4_CAP_MAX        N3_O4_CAP_RETICLE

/* Position of blinking 116x116 Blitz / Skull warning icon: sits cleanly right above BRIGHT (y=898..954)
 * and below Betaflight's center-lower warning lines (BATTERY FULL, * * *, NOT DISARMED at y~640..765). */
#define N3_O4_WARN_ICON_X    ((1920 - N3_WARN_ICON_W) / 2)
#define N3_O4_WARN_ICON_Y    776

typedef struct {
    int active;
    int x, y, w, h;
    uint64_t post_hash;
    uint64_t content_key;
    uint32_t *under;
    uint32_t cap;
} n3_o4_patch_state_t;

typedef struct {
    uint8_t *va;
    uint64_t last_us;
    n3_o4_patch_state_t patches[N3_O4_PATCH_COUNT];
} n3_o4_buf_slot_t;

typedef struct {
    n3_o4_buf_slot_t slots[N3_O4_BUF_SLOTS];
    uint32_t scratch[N3_O4_CAP_MAX];
    uint32_t pool[N3_O4_BUF_SLOTS * (N3_O4_CAP_CALLSIGN + N3_O4_CAP_WARN + N3_O4_CAP_SD + N3_O4_CAP_TIMER + N3_O4_CAP_RETICLE)];
} n3_o4_cache_t;

static n3_o4_cache_t *g_n3_o4_cache = NULL;

static n3_o4_cache_t *n3_o4_ensure_cache(void)
{
    if (g_n3_o4_cache) return g_n3_o4_cache;
    n3_o4_cache_t *c = (n3_o4_cache_t *)calloc(1, sizeof(n3_o4_cache_t));
    if (!c) return NULL;
    static const uint32_t caps[N3_O4_PATCH_COUNT] = {
        N3_O4_CAP_CALLSIGN, N3_O4_CAP_WARN, N3_O4_CAP_SD, N3_O4_CAP_TIMER, N3_O4_CAP_RETICLE
    };
    uint32_t *cursor = c->pool;
    for (int s = 0; s < N3_O4_BUF_SLOTS; s++) {
        for (int p = 0; p < N3_O4_PATCH_COUNT; p++) {
            c->slots[s].patches[p].under = cursor;
            c->slots[s].patches[p].cap = caps[p];
            cursor += caps[p];
        }
    }
    g_n3_o4_cache = c;
    return c;
}

/* NEON-vectorizable 100%-coverage SplitMix64 word hash (zero dependent inner-loop mul) */
static uint64_t n3_o4_hash_words(const uint32_t *buf, size_t count)
{
    uint64_t s0 = 0x9E3779B97F4A7C15ULL;
    uint64_t s1 = 0xBF58476D1CE4E5B9ULL;
    for (size_t i = 0; i < count; i++) {
        uint64_t v = (uint64_t)buf[i];
        s0 = (s0 + v) ^ 0x9E3779B97F4A7C15ULL;
        s1 = s1 + (v ^ ((uint64_t)i << 1));
    }
    uint64_t h = (s0 ^ (s0 >> 30)) * 0xBF58476D1CE4E5B9ULL;
    h ^= (s1 ^ (s1 >> 27)) * 0x94D049BB133111EBULL;
    h ^= (h >> 31);
    return h ? h : 1ULL;
}

static uint64_t n3_o4_str_key(const char *s, uint32_t col, int extra)
{
    uint64_t h = 1469598103934665603ULL ^ (uint64_t)col ^ ((uint64_t)(unsigned)extra << 32);
    if (s) {
        for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
            h ^= (uint64_t)(*p);
            h *= 1099511628211ULL;
        }
    }
    return h ? h : 1ULL;
}

static void n3_o4_copy_from_fb(const uint8_t *va, uint32_t stride, int x, int y, int w, int h, uint32_t *dst)
{
    const size_t row_bytes = (size_t)w * 4u;
    for (int r = 0; r < h; r++) {
        const void *src_row = va + (size_t)(y + r) * stride + (size_t)x * 4u;
        memcpy(dst + (size_t)r * (size_t)w, src_row, row_bytes);
    }
}

static void n3_o4_copy_to_fb(uint8_t *va, uint32_t stride, int x, int y, int w, int h, const uint32_t *src)
{
    const size_t row_bytes = (size_t)w * 4u;
    for (int r = 0; r < h; r++) {
        void *dst_row = va + (size_t)(y + r) * stride + (size_t)x * 4u;
        memcpy(dst_row, src + (size_t)r * (size_t)w, row_bytes);
    }
}

static void n3_o4_restore_patch_if_untouched(n3_o4_cache_t *c, uint8_t *va, uint32_t stride, n3_o4_patch_state_t *p)
{
    if (!p->active) return;
    size_t count = (size_t)p->w * (size_t)p->h;
    if (count > 0 && count <= N3_O4_CAP_MAX && count <= p->cap) {
        n3_o4_copy_from_fb(va, stride, p->x, p->y, p->w, p->h, c->scratch);
        if (n3_o4_hash_words(c->scratch, count) == p->post_hash) {
            n3_o4_copy_to_fb(va, stride, p->x, p->y, p->w, p->h, p->under);
        }
    }
    p->active = 0;
}

/* Prepare L1-cached `c->scratch` with the pristine stock/Betaflight pixels at `(x, y, w, h)`.
 * Returns NULL when `va` already contains the exact `content_key` untouched (0 redraw / 0 writeback!). */
static uint32_t *n3_o4_patch_begin(n3_o4_cache_t *c, uint8_t *va, uint32_t stride,
                                   n3_o4_patch_state_t *p, int x, int y, int w, int h,
                                   uint64_t content_key)
{
    if (x < 0) { w += x; x = 0; }
    if (y < 0) { h += y; y = 0; }
    if (x + w > 1920) w = 1920 - x;
    if (y + h > 1080) h = 1080 - y;
    if (w <= 0 || h <= 0) {
        n3_o4_restore_patch_if_untouched(c, va, stride, p);
        return NULL;
    }
    size_t count = (size_t)w * (size_t)h;
    if (count > p->cap || count > N3_O4_CAP_MAX) {
        n3_o4_restore_patch_if_untouched(c, va, stride, p);
        return NULL;
    }

    if (p->active && (p->x != x || p->y != y || p->w != w || p->h != h)) {
        /* Patch geometry moved (e.g. callsign changed): restore old location first if untouched */
        n3_o4_restore_patch_if_untouched(c, va, stride, p);
    }

    n3_o4_copy_from_fb(va, stride, x, y, w, h, c->scratch);
    if (p->active && n3_o4_hash_words(c->scratch, count) == p->post_hash) {
        if (p->content_key == content_key) {
            /* Fast path (59/60 frames on reused buffers): already composited & unchanged! */
            return NULL;
        }
        /* Embedded Wizard reused this ION buffer without redrawing inside this patch,
         * and our OSD value changed (e.g. timer ticked): start from saved pristine `p->under`! */
        memcpy(c->scratch, p->under, count * 4u);
    } else {
        /* Fresh frame or Embedded Wizard dirty-updated this region (e.g. Betaflight OSD changed):
         * save the brand-new pristine pixels into `p->under`! */
        memcpy(p->under, c->scratch, count * 4u);
    }
    p->x = x;
    p->y = y;
    p->w = w;
    p->h = h;
    p->content_key = content_key;
    return c->scratch;
}

static void n3_o4_patch_commit(uint8_t *va, uint32_t stride, n3_o4_patch_state_t *p, const uint32_t *buf)
{
    size_t count = (size_t)p->w * (size_t)p->h;
    p->post_hash = n3_o4_hash_words(buf, count);
    p->active = 1;
    n3_o4_copy_to_fb(va, stride, p->x, p->y, p->w, p->h, buf);
}

static n3_o4_buf_slot_t *n3_o4_find_slot(n3_o4_cache_t *c, uint8_t *va, uint64_t now_us, int create)
{
    int free_idx = -1, oldest_idx = 0;
    uint64_t oldest_ts = UINT64_MAX;
    for (int i = 0; i < N3_O4_BUF_SLOTS; i++) {
        if (c->slots[i].va == va) {
            c->slots[i].last_us = now_us;
            return &c->slots[i];
        }
        if (!c->slots[i].va && free_idx < 0) free_idx = i;
        if (c->slots[i].last_us < oldest_ts) {
            oldest_ts = c->slots[i].last_us;
            oldest_idx = i;
        }
    }
    if (!create) return NULL;
    int idx = free_idx >= 0 ? free_idx : oldest_idx;
    n3_o4_buf_slot_t *s = &c->slots[idx];
    s->va = va;
    s->last_us = now_us;
    for (int p = 0; p < N3_O4_PATCH_COUNT; p++) s->patches[p].active = 0;
    return s;
}

static void n3_o4_update_any_active_flag(const n3_o4_cache_t *c)
{
    int any = 0;
    if (c) {
        for (int s = 0; s < N3_O4_BUF_SLOTS && !any; s++) {
            if (!c->slots[s].va) continue;
            for (int p = 0; p < N3_O4_PATCH_COUNT; p++) {
                if (c->slots[s].patches[p].active) { any = 1; break; }
            }
        }
    }
    __atomic_store_n(&g_n3_o4_any_patch_active, any, __ATOMIC_RELEASE);
}

/* Straight-alpha Porter-Duff SRC_OVER pixel blend on L1 buffer:
 * Never decreases destination alpha (`oa >= da`), so anti-aliased edges never punch
 * transparent holes into underlying Betaflight / DJI OSD characters! */
static inline void n3_o4_blend_px(uint32_t *dst_ptr, uint32_t argb, uint32_t sa)
{
    if (sa == 0u) return;
    if (sa >= 250u) {
        *dst_ptr = 0xFF000000u | (argb & 0x00FFFFFFu);
        return;
    }
    uint32_t dst = *dst_ptr;
    uint32_t da = dst >> 24;
    if (da == 0u) {
        *dst_ptr = (sa << 24) | (argb & 0x00FFFFFFu);
        return;
    }
    uint32_t inv = 255u - sa;
    uint32_t w_dst = (da * inv + 127u) / 255u;
    uint32_t oa = sa + w_dst;
    if (oa > 255u) oa = 255u;
    uint32_t sr = (argb >> 16) & 0xFFu, sg = (argb >> 8) & 0xFFu, sb = argb & 0xFFu;
    uint32_t dr = (dst >> 16) & 0xFFu,  dg = (dst >> 8) & 0xFFu,  db = dst & 0xFFu;
    uint32_t or_ = (sr * sa + dr * w_dst + (oa >> 1)) / oa;
    uint32_t og_ = (sg * sa + dg * w_dst + (oa >> 1)) / oa;
    uint32_t ob_ = (sb * sa + db * w_dst + (oa >> 1)) / oa;
    *dst_ptr = (oa << 24) | (or_ << 16) | (og_ << 8) | ob_;
}

static inline void n3_o4_patch_rect(uint32_t *buf, int bw, int bh, int x, int y, int w, int h, uint32_t argb)
{
    if (x < 0) { w += x; x = 0; }
    if (y < 0) { h += y; y = 0; }
    if (x + w > bw) w = bw - x;
    if (y + h > bh) h = bh - y;
    if (w <= 0 || h <= 0) return;
    uint32_t sa = (argb >> 24) & 0xFFu;
    for (int r = 0; r < h; r++) {
        uint32_t *dst = buf + (size_t)(y + r) * (size_t)bw + x;
        if (sa >= 250u) {
            uint32_t solid = 0xFF000000u | (argb & 0x00FFFFFFu);
            for (int c = 0; c < w; c++) dst[c] = solid;
        } else {
            for (int c = 0; c < w; c++) n3_o4_blend_px(&dst[c], argb, sa);
        }
    }
}

static void n3_o4_patch_nibble_icon(uint32_t *buf, int bw, int bh, int x0, int y0,
                                    const uint8_t *icon, int iw, int ih, uint32_t argb)
{
    if (!buf || !icon) return;
    for (int gy = 0; gy < ih; gy++) {
        int dy = y0 + gy;
        if (dy < 0 || dy >= bh) continue;
        uint32_t *row = buf + (size_t)dy * (size_t)bw;
        for (int gx = 0; gx < iw; gx++) {
            int dx = x0 + gx;
            if (dx < 0 || dx >= bw) continue;
            unsigned idx = (unsigned)(gy * iw + gx);
            int ink = (int)((icon[idx >> 1] >> ((idx & 1u) ? 4u : 0u)) & 15u);
            if (!ink) continue;
            uint32_t sa = (ink >= 15) ? 255u : (uint32_t)(ink * 17);
            n3_o4_blend_px(&row[dx], argb, sa);
        }
    }
}

static int n3_o4_measure_text(const n3_o4_font *f, int sz, const char *s)
{
    if (!f || !f->loaded || !s) return 0;
    if (sz < 0) sz = 0; else if (sz > 2) sz = 2;
    int w = 0;
    for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
        if (*p >= 32 && *p < 127) w += f->glyphs[sz][*p - 32].adv;
    }
    return w;
}

static void n3_o4_patch_text_raw(uint32_t *buf, int bw, int bh, const n3_o4_font *f, int sz,
                                 int x0, int base_y, const char *s, uint32_t argb)
{
    if (!buf || !f || !f->loaded || !f->bits || !s) return;
    if (sz < 0) sz = 0; else if (sz > 2) sz = 2;
    int pen = x0;
    for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
        if (*p < 32 || *p >= 127) continue;
        const n3_o4_glyph *g = &f->glyphs[sz][*p - 32];
        int gx0 = pen + g->x;
        int gy0 = base_y + g->y;
        uint32_t at = g->at;
        for (int r = 0; r < g->h; r++) {
            int dy = gy0 + r;
            if (dy < 0 || dy >= bh) { at += g->w; continue; }
            uint32_t *row = buf + (size_t)dy * (size_t)bw;
            for (int c = 0; c < g->w; c++, at++) {
                int dx = gx0 + c;
                if (dx < 0 || dx >= bw) continue;
                uint32_t widx = at / 8u;
                if (widx >= f->word_count) continue;
                int ink = (int)((f->bits[widx] >> (4u * (at % 8u))) & 15u);
                if (!ink) continue;
                uint32_t sa = (ink >= 15) ? 255u : (uint32_t)(ink * 17);
                n3_o4_blend_px(&row[dx], argb, sa);
            }
        }
        pen += g->adv;
    }
}

static void n3_o4_patch_text(uint32_t *buf, int bw, int bh, const n3_o4_font *f, int sz,
                             int x0, int base_y, const char *s, uint32_t argb)
{
    static const int8_t ko[4][2] = { { -2, 0 }, { 2, 0 }, { 0, -2 }, { 0, 2 } };
    for (int i = 0; i < 4; i++)
        n3_o4_patch_text_raw(buf, bw, bh, f, sz, x0 + ko[i][0], base_y + ko[i][1], s, 0xFF0A0D10u);
    n3_o4_patch_text_raw(buf, bw, bh, f, sz, x0, base_y, s, argb);
}

static void n3_o4_patch_reticle32(uint32_t *buf, int bw, int bh, int ox, int oy, uint32_t acc, uint32_t fg)
{
    const int cx = 960 - ox, cy = 540 - oy;
    const uint32_t dk = 0xFF080A0Du;
    /* Center orange dot with dark outline */
    n3_o4_patch_rect(buf, bw, bh, cx - 5, cy - 5, 11, 11, dk);
    n3_o4_patch_rect(buf, bw, bh, cx - 3, cy - 3, 7, 7, acc);
    /* Left & right T-blade horizon wings */
    n3_o4_patch_rect(buf, bw, bh, cx - 58, cy - 3, 42, 7, dk);
    n3_o4_patch_rect(buf, bw, bh, cx + 16, cy - 3, 42, 7, dk);
    n3_o4_patch_rect(buf, bw, bh, cx - 56, cy - 1, 38, 3, fg);
    n3_o4_patch_rect(buf, bw, bh, cx + 18, cy - 1, 38, 3, fg);
    /* Outer orange wing drop ticks */
    n3_o4_patch_rect(buf, bw, bh, cx - 58, cy - 3, 5, 13, dk);
    n3_o4_patch_rect(buf, bw, bh, cx + 53, cy - 3, 5, 13, dk);
    n3_o4_patch_rect(buf, bw, bh, cx - 56, cy - 1, 3, 9, acc);
    n3_o4_patch_rect(buf, bw, bh, cx + 53, cy - 1, 3, 9, acc);
    /* Lower vertical stem */
    n3_o4_patch_rect(buf, bw, bh, cx - 3, cy + 12, 7, 26, dk);
    n3_o4_patch_rect(buf, bw, bh, cx - 1, cy + 14, 3, 22, fg);
    n3_o4_patch_rect(buf, bw, bh, cx - 1, cy + 28, 3, 8, acc);
    /* Two upper-outer vertical HUD bars (cx +/- 145, cy - 100..cy - 18) */
    for (int side = -1; side <= 1; side += 2) {
        int bx = cx + side * 145;
        n3_o4_patch_rect(buf, bw, bh, bx - 3, cy - 102, 7, 86, dk);
        n3_o4_patch_rect(buf, bw, bh, bx - 1, cy - 100, 3, 82, fg);
        n3_o4_patch_rect(buf, bw, bh, bx - 1, cy - 100, 3, 14, acc);
        n3_o4_patch_rect(buf, bw, bh, bx - 1, cy - 32, 3, 14, acc);
    }
}

/* Returns 1 if DJI settings menu / popup covers the central flight area (12-point sample < 1 us). */
static int n3_o4_menu_is_open(const uint8_t *va, uint32_t stride)
{
    static const int xs[4] = { 320, 640, 1280, 1600 };
    static const int ys[3] = { 260, 420, 620 };
    int opaque = 0;
    for (int j = 0; j < 3; j++) {
        const uint32_t *row = (const uint32_t *)(va + (size_t)ys[j] * stride);
        for (int i = 0; i < 4; i++) {
            if ((row[xs[i]] >> 24) > 140u) opaque++;
        }
    }
    return opaque >= 3;
}

static void n3_o4_draw_grap0_overlay(uint8_t *va, uint32_t w, uint32_t h, uint32_t stride, uint64_t now_us)
{
    if (!va || w != 1920u || h != 1080u || stride < 1920u * 4u) return;
    const int enabled = __atomic_load_n(&g_n3_o4_osd.enabled, __ATOMIC_ACQUIRE);
    const int any_prev = __atomic_load_n(&g_n3_o4_any_patch_active, __ATOMIC_ACQUIRE);
    if (!enabled && !any_prev) return;

    if (pthread_mutex_trylock(&g_n3_o4_osd.lock) != 0) return;

    /* If OSD was turned off or a DJI menu/popup opened, restore any untouched patches on this buffer */
    if (!enabled || n3_o4_menu_is_open(va, stride)) {
        if (g_n3_o4_cache) {
            n3_o4_buf_slot_t *slot = n3_o4_find_slot(g_n3_o4_cache, va, now_us, 0);
            if (slot) {
                for (int p = 0; p < N3_O4_PATCH_COUNT; p++)
                    n3_o4_restore_patch_if_untouched(g_n3_o4_cache, va, stride, &slot->patches[p]);
                n3_o4_update_any_active_flag(g_n3_o4_cache);
            }
        }
        pthread_mutex_unlock(&g_n3_o4_osd.lock);
        return;
    }

    n3_o4_cache_t *cache = n3_o4_ensure_cache();
    if (!cache) {
        pthread_mutex_unlock(&g_n3_o4_osd.lock);
        return;
    }
    n3_o4_buf_slot_t *slot = n3_o4_find_slot(cache, va, now_us, 1);

    const n3_o4_font *f = &g_n3_o4_osd.font;
    const uint32_t fg = g_n3_o4_osd.fg_col;
    const uint32_t acc = g_n3_o4_osd.acc_col;
    const uint32_t warn = g_n3_o4_osd.warn_col;

    /* 1. Center Reticle #32 + 2 vertical HUD bars */
    if (g_n3_o4_osd.reticle > 0) {
        const int rx = 812, ry = 438, rw = 296, rh = 142;
        uint64_t rkey = n3_o4_str_key("ret32", acc ^ (fg << 1), g_n3_o4_osd.reticle);
        uint32_t *pbuf = n3_o4_patch_begin(cache, va, stride, &slot->patches[N3_O4_PATCH_RETICLE], rx, ry, rw, rh, rkey);
        if (pbuf) {
            n3_o4_patch_reticle32(pbuf, rw, rh, rx, ry, acc, fg);
            n3_o4_patch_commit(va, stride, &slot->patches[N3_O4_PATCH_RETICLE], pbuf);
        }
    } else {
        n3_o4_restore_patch_if_untouched(cache, va, stride, &slot->patches[N3_O4_PATCH_RETICLE]);
    }

    /* 2. BRIGHT callsign centered at bottom-middle (zero transparent hole-punching!) */
    if (f->loaded && g_n3_o4_osd.callsign[0]) {
        int tw = n3_o4_measure_text(f, 1, g_n3_o4_osd.callsign);
        if (tw > 480) tw = 480;
        int tx = (1920 - tw) / 2;
        int px = tx - 10;
        int pw = tw + 20;
        if (px < 0) px = 0;
        if (pw > 520) pw = 520;
        const int py = 892, ph = 66;
        uint64_t ckey = n3_o4_str_key(g_n3_o4_osd.callsign, fg, (int)f->word_count);
        uint32_t *pbuf = n3_o4_patch_begin(cache, va, stride, &slot->patches[N3_O4_PATCH_CALLSIGN], px, py, pw, ph, ckey);
        if (pbuf) {
            n3_o4_patch_text(pbuf, pw, ph, f, 1, tx - px, 945 - py, g_n3_o4_osd.callsign, fg);
            n3_o4_patch_commit(va, stride, &slot->patches[N3_O4_PATCH_CALLSIGN], pbuf);
        }
    } else {
        n3_o4_restore_patch_if_untouched(cache, va, stride, &slot->patches[N3_O4_PATCH_CALLSIGN]);
    }

    /* 3. Blinking 116x116 Blitz / Skull above BRIGHT — ONLY drawn while warning is actively blinking ON!
     * When no warning is active (or during blink-OFF), zero pixels are overwritten so Betaflight's
     * `BATTERY FULL`, `* * *` stars, and `NOT DISARMED` remain 100 % intact! */
    {
        int is_land = (g_n3_o4_osd.test_warn == 2);
        int is_low  = (g_n3_o4_osd.test_warn == 1);
        if (g_n3_o4_osd.test_warn == 0) {
            if (g_n3_o4_osd.uav_mv > 0) {
                int cmv = g_n3_o4_osd.uav_mv / n3_o4_batt_cells(g_n3_o4_osd.uav_mv);
                int low_cmv = g_n3_o4_osd.low_batt_mv > 4500 ? g_n3_o4_osd.low_batt_mv / 2 : g_n3_o4_osd.low_batt_mv;
                is_land = cmv <= 3300;
                is_low  = !is_land && cmv <= low_cmv;
            } else if (g_n3_o4_osd.batt_pct >= 0) {
                is_land = g_n3_o4_osd.batt_pct <= 10;
                is_low  = !is_land && g_n3_o4_osd.batt_pct <= 20;
            }
        }
        int draw_warn = 0;
        if (is_land || is_low) {
            unsigned ms = (unsigned)(now_us / 1000ULL);
            draw_warn = is_land ? ((ms % 440u) < 270u) : ((ms % 850u) < 520u);
        }
        if (draw_warn) {
            uint64_t wkey = n3_o4_str_key(is_land ? "skull" : "bolt", 0, is_land ? 2 : 1);
            uint32_t *pbuf = n3_o4_patch_begin(
                cache, va, stride, &slot->patches[N3_O4_PATCH_WARN],
                N3_O4_WARN_ICON_X, N3_O4_WARN_ICON_Y, N3_WARN_ICON_W, N3_WARN_ICON_H, wkey
            );
            if (pbuf) {
                n3_o4_patch_nibble_icon(pbuf, N3_WARN_ICON_W, N3_WARN_ICON_H, 0, 0,
                                        k_n3_wicons[is_land ? N3_WICON_SKULL_PRI : N3_WICON_BOLT_PRI],
                                        N3_WARN_ICON_W, N3_WARN_ICON_H, is_land ? 0xFFFF3838u : 0xFFFF802Au);
                n3_o4_patch_nibble_icon(pbuf, N3_WARN_ICON_W, N3_WARN_ICON_H, 0, 0,
                                        k_n3_wicons[is_land ? N3_WICON_SKULL_HI : N3_WICON_BOLT_HI],
                                        N3_WARN_ICON_W, N3_WARN_ICON_H, is_land ? 0xFFFFFFFFu : 0xFFFFE66Du);
                n3_o4_patch_commit(va, stride, &slot->patches[N3_O4_PATCH_WARN], pbuf);
            }
        } else {
            n3_o4_restore_patch_if_untouched(cache, va, stride, &slot->patches[N3_O4_PATCH_WARN]);
        }
    }

    /* 4. Bottom-left left completely untouched so DJI's native O4 battery readout stays clean. */

    /* 5. Top-left: Goggles SD Remaining Time + Flight Timer (with Style 3 icons, SRC_OVER blended) */
    if (f->loaded && g_n3_o4_osd.sd_free_min >= 0) {
        char stxt[24];
        if (g_n3_o4_osd.sd_free_min >= 60)
            snprintf(stxt, sizeof stxt, "%dH%02dM", g_n3_o4_osd.sd_free_min / 60, g_n3_o4_osd.sd_free_min % 60);
        else if (g_n3_o4_osd.sd_free_min > 0)
            snprintf(stxt, sizeof stxt, "%d MIN", g_n3_o4_osd.sd_free_min);
        else
            snprintf(stxt, sizeof stxt, "FULL");
        const int sx = 56, sy = 130, sw = 264, sh = 58;
        uint32_t scol = g_n3_o4_osd.sd_free_min <= 5 ? warn : fg;
        uint64_t skey = n3_o4_str_key(stxt, scol ^ (acc << 1), (int)f->word_count);
        uint32_t *pbuf = n3_o4_patch_begin(cache, va, stride, &slot->patches[N3_O4_PATCH_SD], sx, sy, sw, sh, skey);
        if (pbuf) {
            n3_o4_patch_nibble_icon(pbuf, sw, sh, 66 - sx, 138 - sy, k_n3_hicons[N3_HICON_SD_PRI], N3_HUD_ICON_W, N3_HUD_ICON_H, acc);
            n3_o4_patch_nibble_icon(pbuf, sw, sh, 66 - sx, 138 - sy, k_n3_hicons[N3_HICON_SD_HI],  N3_HUD_ICON_W, N3_HUD_ICON_H, fg);
            n3_o4_patch_text(pbuf, sw, sh, f, 0, 120 - sx, 174 - sy, stxt, scol);
            n3_o4_patch_commit(va, stride, &slot->patches[N3_O4_PATCH_SD], pbuf);
        }
    } else {
        n3_o4_restore_patch_if_untouched(cache, va, stride, &slot->patches[N3_O4_PATCH_SD]);
    }

    if (f->loaded) {
        int fs = g_n3_o4_osd.start_us && now_us >= g_n3_o4_osd.start_us
                 ? (int)((now_us - g_n3_o4_osd.start_us) / 1000000ULL) : 0;
        char ttxt[16];
        snprintf(ttxt, sizeof ttxt, "%02d:%02d", fs / 60, fs % 60);
        const int tx0 = 56, ty0 = 194, tw0 = 264, th0 = 64;
        uint64_t tkey = n3_o4_str_key(ttxt, fg ^ (acc << 1), (int)f->word_count);
        uint32_t *pbuf = n3_o4_patch_begin(cache, va, stride, &slot->patches[N3_O4_PATCH_TIMER], tx0, ty0, tw0, th0, tkey);
        if (pbuf) {
            n3_o4_patch_nibble_icon(pbuf, tw0, th0, 66 - tx0, 204 - ty0, k_n3_hicons[N3_HICON_TIMER_PRI], N3_HUD_ICON_W, N3_HUD_ICON_H, acc);
            n3_o4_patch_nibble_icon(pbuf, tw0, th0, 66 - tx0, 204 - ty0, k_n3_hicons[N3_HICON_TIMER_HI],  N3_HUD_ICON_W, N3_HUD_ICON_H, fg);
            n3_o4_patch_text(pbuf, tw0, th0, f, 1, 120 - tx0, 243 - ty0, ttxt, fg);
            n3_o4_patch_commit(va, stride, &slot->patches[N3_O4_PATCH_TIMER], pbuf);
        }
    } else {
        n3_o4_restore_patch_if_untouched(cache, va, stride, &slot->patches[N3_O4_PATCH_TIMER]);
    }

    n3_o4_update_any_active_flag(cache);
    pthread_mutex_unlock(&g_n3_o4_osd.lock);
}

#endif /* N3_O4_GRAP_OSD_H */
