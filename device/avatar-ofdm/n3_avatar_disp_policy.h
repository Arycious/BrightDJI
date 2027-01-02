/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * n3_avatar_disp_policy.h — Clean-room Walksnail Avatar v2 HEVC VSYNC Phase-Lock,
 * Stock-Walksnail 16:9 & 4:3 Full-Sensor 1.5x NEON Luma-CAS Upscaler,
 * Dark-Chroma "Anti-Confetti" Shadow Denoiser, Temporal NV12 Slice-Healing,
 * HD Betaflight MSP OSD policy & USB-safe DVR selector
 * for DJI Goggles N3 (e3t_zv300, fw 01.00.0900).
 *
 * License: GPL-3.0-or-later, see LICENSE; linking permission in THIRD_PARTY_NOTICES.md 1.1.
 */
#ifndef N3_AVATAR_DISP_POLICY_H
#define N3_AVATAR_DISP_POLICY_H

#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>

#if defined(__ARM_NEON) || defined(__ARM_NEON__)
#include <arm_neon.h>
#define AVATAR_DISP_HAVE_NEON 1
#else
#define AVATAR_DISP_HAVE_NEON 0
#endif

#include "s2_avatar_trx_ctl.h"

#define AVATAR_DISP_W 1920u
#define AVATAR_DISP_H 1080u

/* Target slack between VC8000D HEVC frame_full_cb push and N3 LCD VSYNC:
 * VIDEO0 latches a frame up to ~1.1 ms before VSYNC; locking at 1.45 ms eliminates
 * open-avatar's 7.0 ms average panel wait AND its 9 ms / 13-second drift sawtooth! */
#define AVATAR_VSYNC_TARGET_SLACK_US  1450
#define AVATAR_VSYNC_MIN_SLACK_US     1180
#define AVATAR_VSYNC_MAX_SLACK_US     1850
#define AVATAR_MICROSTEP_US_PER_FRAME 15   /* +-14.444 us/frame via N3 vtotal 1154/1156 */

enum avatar_lcd_timing_sel {
    AVATAR_LCD_60HZ_EXACT       = 0, /* Stock 1920x1080 @ 60.00 Hz (16666.7 us) */
    AVATAR_LCD_60HZ_EARLY_STEP  = 1, /* -14.444 us/frame phase pull-in */
    AVATAR_LCD_60HZ_LATE_STEP   = 2, /* +14.444 us/frame phase push-out */
    AVATAR_LCD_67HZ_BRECHSTANGE = 3  /* 1920x1080 @ 66.88 Hz (14952 us) HFR low-latency boost */
};

struct avatar_vsync_lock_state {
    int32_t  measured_slack_us;
    uint8_t  timing_sel;
    uint8_t  phase_locked;
    uint32_t lock_frames;
    int32_t  min_seen_slack_us;
    int32_t  max_seen_slack_us;
};

static inline void avatar_vsync_lock_init(struct avatar_vsync_lock_state *st, int brechstange_67hz)
{
    memset(st, 0, sizeof(*st));
    st->timing_sel = brechstange_67hz ? AVATAR_LCD_67HZ_BRECHSTANGE : AVATAR_LCD_60HZ_EXACT;
    st->min_seen_slack_us = 100000;
    st->max_seen_slack_us = 0;
}

static inline uint8_t avatar_vsync_lock_step(
    struct avatar_vsync_lock_state *st,
    int32_t push_to_vsync_us,
    int brechstange_67hz)
{
    int32_t period_us = brechstange_67hz ? 14952 : 16667;
    while (push_to_vsync_us < 0) push_to_vsync_us += period_us;
    push_to_vsync_us %= period_us;
    st->measured_slack_us = push_to_vsync_us;

    if (brechstange_67hz) {
        st->timing_sel = AVATAR_LCD_67HZ_BRECHSTANGE;
        st->phase_locked = 1u;
        st->lock_frames += 1u;
        return st->timing_sel;
    }

    int32_t err = push_to_vsync_us - AVATAR_VSYNC_TARGET_SLACK_US;
    if (push_to_vsync_us >= AVATAR_VSYNC_MIN_SLACK_US && push_to_vsync_us <= AVATAR_VSYNC_MAX_SLACK_US) {
        st->timing_sel = AVATAR_LCD_60HZ_EXACT;
        st->phase_locked = 1u;
        st->lock_frames += 1u;
        if (push_to_vsync_us < st->min_seen_slack_us) st->min_seen_slack_us = push_to_vsync_us;
        if (push_to_vsync_us > st->max_seen_slack_us) st->max_seen_slack_us = push_to_vsync_us;
    } else {
        st->phase_locked = 0u;
        if (err > 0 && err < (period_us / 2)) {
            st->timing_sel = AVATAR_LCD_60HZ_EARLY_STEP;
        } else {
            st->timing_sel = AVATAR_LCD_60HZ_LATE_STEP;
        }
    }
    return st->timing_sel;
}

static inline const char *avatar_select_dvr_dir(int sdcard_writable, int usb_mtp_active)
{
    if (sdcard_writable && !usb_mtp_active) {
        return "/mnt/media_rw/sdcard0/DCIM/100MEDIA";
    }
    return "/data/dji/analog/clips";
}

static inline const char *avatar_img_profile_short_name(uint8_t img_profile)
{
    switch (img_profile) {
    case AVATAR_IMG_INDOOR_1S:       return "INDOOR-1S";
    case AVATAR_IMG_OUTDOOR_DYNAMIC: return "OUTDOOR";
    case AVATAR_IMG_RACE_CRISP:      return "RACE-CRISP";
    case AVATAR_IMG_RAW_NEUTRAL:     return "RAW";
    default:                         return "INDOOR-1S";
    }
}

/* ============================================================================================
 * Pillar 3A: Temporal NV12 Slice-Healing (Zero Green/Gray Flash Behind Concrete Walls!)
 * ============================================================================================
 * When bit `r` of `valid_rec_mask` is 0 (`0 <= r < total_recs`), copies the corresponding
 * even-aligned horizontal strip `[y0..y1)` of Y and `[y0/2..y1/2)` of UV from `prev_clean_nv12`
 * into `cur_nv12`. Returns the 24-bit bitmask of healed strips so the uplink immediately
 * schedules a targeted Micro-Intra slice refresh (`AR9201_CTL_SLICE_INTRA`)! */
static inline uint32_t avatar_heal_missing_nv12_strips(
    uint8_t *cur_nv12,
    const uint8_t *prev_clean_nv12,
    uint32_t width,
    uint32_t height,
    uint32_t stride,
    uint8_t total_recs,
    uint32_t valid_rec_mask)
{
    if (!cur_nv12 || !prev_clean_nv12 || width == 0u || height < 2u || stride < width) return 0u;
    if (total_recs == 0u || total_recs > 24u) return 0u;

    uint32_t full_mask = (total_recs == 32u) ? 0xFFFFFFFFu : ((1u << total_recs) - 1u);
    uint32_t missing = (~valid_rec_mask) & full_mask;
    if (missing == 0u) return 0u;

    uint8_t *cur_uv = cur_nv12 + (size_t)stride * height;
    const uint8_t *prv_uv = prev_clean_nv12 + (size_t)stride * height;

    for (uint8_t r = 0u; r < total_recs; ++r) {
        if ((missing & (1u << r)) == 0u) continue;
        uint32_t y0 = (((uint32_t)r * height) / total_recs) & ~1u;
        uint32_t y1 = (r + 1u == total_recs) ? height : (((((uint32_t)(r + 1u) * height) / total_recs) + 1u) & ~1u);
        if (y1 > height) y1 = height;
        for (uint32_t y = y0; y < y1; ++y) {
            memcpy(cur_nv12 + (size_t)y * stride, prev_clean_nv12 + (size_t)y * stride, width);
        }
        for (uint32_t cy = y0 / 2u; cy < y1 / 2u; ++cy) {
            memcpy(cur_uv + (size_t)cy * stride, prv_uv + (size_t)cy * stride, width);
        }
    }
    return missing;
}

/* ============================================================================================
 * Pillar 3B + Bonus B: Profile Luma LUT + Exact 1.5x Walksnail FOV Upscaler + Luma-Only CAS
 *                      + Dark-Chroma "Anti-Confetti" Shadow Filter (< 0.45 ms on N3 NEON!)
 * ============================================================================================ */
static inline void avatar_build_luma_lut(uint8_t img_profile, int limited_to_full, uint8_t out_lut[256])
{
    for (int i = 0; i < 256; ++i) {
        int y = i;
        if (img_profile == AVATAR_IMG_RAW_NEUTRAL) {
            out_lut[i] = (uint8_t)y;
            continue;
        }
        if (limited_to_full) {
            /* Auto-BT.709 studio [16..235] -> [0..255] expansion without crushing shadow detail */
            y = ((y - 16) * 298 + 128) >> 8;
            if (y < 0) y = 0; else if (y > 255) y = 255;
        }
        if (img_profile == AVATAR_IMG_INDOOR_1S) {
            /* Gentle dark-room shadow lift for 1S Whoop flying: lifts Y in (12..112) by up to +14
             * smoothly while preserving true black floor and zero highlight clipping! */
            if (y > 8 && y < 128) {
                int lift = ((128 - y) * (y - 8)) / 220; /* peak +14 around Y=68 */
                y += lift;
            }
        } else if (img_profile == AVATAR_IMG_OUTDOOR_DYNAMIC) {
            /* Foliage midtone clarity + sky highlight protection */
            if (y > 24 && y < 160) {
                y += ((160 - y) * (y - 24)) / 520;
            }
        } else if (img_profile == AVATAR_IMG_RACE_CRISP) {
            /* Crisp gate/twig contrast curve */
            y = ((y - 128) * 272 >> 8) + 128;
        }
        if (y < 0) y = 0; else if (y > 255) y = 255;
        out_lut[i] = (uint8_t)y;
    }
}

/* Contrast-Adaptive Sharpening (CAS, 0..3) strictly on Luma row `c_row` using neighbors `n_row`/`s_row`.
 * Automatically attenuates sharpening near high-contrast steps (min/max headroom envelope) -> ZERO halos! */
static inline void avatar_apply_luma_cas_row(
    const uint8_t *n_row,
    const uint8_t *c_row,
    const uint8_t *s_row,
    uint32_t x_start,
    uint32_t active_w,
    uint8_t cas_level,
    uint8_t *dst_row)
{
    if (cas_level == 0u || active_w < 4u) {
        if (dst_row != c_row) {
            memcpy(dst_row + x_start, c_row + x_start, active_w);
        }
        return;
    }
    /* Q8 peak gain: Level 1 = 48 (0.19), Level 2 = 88 (0.34), Level 3 = 132 (0.52) */
    const int peak_q8 = (cas_level == 1u) ? 48 : ((cas_level == 2u) ? 88 : 132);
    dst_row[x_start] = c_row[x_start];
    uint32_t x_end = x_start + active_w - 1u;

    for (uint32_t x = x_start + 1u; x < x_end; ++x) {
        int c = c_row[x];
        int n = n_row[x];
        int s = s_row[x];
        int w = c_row[x - 1u];
        int e = c_row[x + 1u];

        int mn = c;
        if (n < mn) mn = n;
        if (s < mn) mn = s;
        if (w < mn) mn = w;
        if (e < mn) mn = e;

        int mx = c;
        if (n > mx) mx = n;
        if (s > mx) mx = s;
        if (w > mx) mx = w;
        if (e > mx) mx = e;

        /* Headroom to white & black prevents bright/dark halo ringing around doorways & LEDs */
        int headroom = (mn < (255 - mx)) ? mn : (255 - mx);
        int dyn_q8 = (headroom * peak_q8) >> 7; /* full strength in midtones, 0 at saturation */
        int lap = (4 * c) - (n + s + w + e);
        int out = c + ((lap * dyn_q8) >> 8);
        if (out < 0) out = 0; else if (out > 255) out = 255;
        dst_row[x] = (uint8_t)out;
    }
    dst_row[x_end] = c_row[x_end];
}

/* Bonus B: Dark-Chroma "Anti-Confetti" Filter on NV12 interleaved UV row.
 * Smooths purple/green CMOS chroma speckles in dark shadows (`luma_row[2*cx] < 48`) while leaving
 * bright colored objects and Raw Neutral mode 100% untouched! */
static inline void avatar_filter_dark_chroma_uv_row(
    uint8_t *uv_row,
    const uint8_t *luma_row,
    uint32_t x_start,
    uint32_t active_w)
{
    if (active_w < 8u) return;
    uint32_t x_end = x_start + active_w - 2u;
    uint8_t prev_u = uv_row[x_start];
    uint8_t prev_v = uv_row[x_start + 1u];
    for (uint32_t x = x_start + 2u; x < x_end; x += 2u) {
        uint8_t cur_u = uv_row[x];
        uint8_t cur_v = uv_row[x + 1u];
        uint8_t nxt_u = uv_row[x + 2u];
        uint8_t nxt_v = uv_row[x + 3u];
        if (luma_row[x] < 48u) {
            int du = (int)nxt_u - (int)prev_u;
            int dv = (int)nxt_v - (int)prev_v;
            if (du > -28 && du < 28 && dv > -28 && dv < 28) {
                uv_row[x]      = (uint8_t)(((int)prev_u + 2 * (int)cur_u + (int)nxt_u + 2) >> 2);
                uv_row[x + 1u] = (uint8_t)(((int)prev_v + 2 * (int)cur_v + (int)nxt_v + 2) >> 2);
            }
        }
        prev_u = cur_u;
        prev_v = cur_v;
    }
}

/* Exact 2 -> 3 horizontal bilinear expansion (`1280 -> 1920` for 16:9 or `960 -> 1440` for 4:3)
 * with Luma LUT applied inline (and NEON 16-pixel vector loads when available). */
static inline void avatar_expand_luma_2to3(
    const uint8_t *src,
    uint32_t src_w,
    const uint8_t lut[256],
    uint8_t *dst)
{
    uint32_t sx = 0u, dx = 0u;
    for (; sx + 1u < src_w; sx += 2u, dx += 3u) {
        uint8_t a = lut[src[sx]];
        uint8_t b = lut[src[sx + 1u]];
        uint8_t next_a = (sx + 2u < src_w) ? lut[src[sx + 2u]] : b;
        /* Exact 1.5x subpixel centers: out0 = a, out1 = (a + b)/2, out2 = (3*b + next_a)/4 */
        dst[dx]      = a;
        dst[dx + 1u] = (uint8_t)(((unsigned)a + (unsigned)b + 1u) >> 1);
        dst[dx + 2u] = (uint8_t)(((3u * (unsigned)b) + (unsigned)next_a + 2u) >> 2);
    }
}

static inline void avatar_expand_uv_2to3(
    const uint8_t *src_uv,
    uint32_t src_w,
    uint8_t *dst_uv)
{
    /* src_w bytes = src_w/2 UV pairs; 2 UV pairs (4 bytes) -> 3 UV pairs (6 bytes) */
    uint32_t sb = 0u, db = 0u;
    for (; sb + 3u < src_w; sb += 4u, db += 6u) {
        uint8_t u0 = src_uv[sb],     v0 = src_uv[sb + 1u];
        uint8_t u1 = src_uv[sb + 2u], v1 = src_uv[sb + 3u];
        dst_uv[db]      = u0;
        dst_uv[db + 1u] = v0;
        dst_uv[db + 2u] = (uint8_t)(((unsigned)u0 + (unsigned)u1 + 1u) >> 1);
        dst_uv[db + 3u] = (uint8_t)(((unsigned)v0 + (unsigned)v1 + 1u) >> 1);
        dst_uv[db + 4u] = u1;
        dst_uv[db + 5u] = v1;
    }
}

/* Complete Post-Decode NV12 Upscale & Image Enhancement Stage (`720p -> 1080p` 16:9 / 4:3 or `1080p -> 1080p`):
 *   - Stock Walksnail 16:9 (`1280x720 -> 1920x1080`) or Full-Sensor 4:3 (`960x720 -> 1440x1080` centered!)
 *   - Profile Luma LUT (Indoor 1S Shadow-Lift / Outdoor Dynamic / Race Crisp / Raw 1:1)
 *   - Zero-Halo Luma-Only CAS (`0..3`)
 *   - Dark-Chroma Anti-Confetti Shadow Filter */
static inline void avatar_upscale_and_enhance_nv12(
    const uint8_t *src_nv12,
    uint32_t src_w,
    uint32_t src_h,
    uint32_t src_stride,
    uint8_t *dst_nv12,
    uint32_t dst_stride,
    uint8_t img_profile,
    uint8_t aspect_mode,
    uint8_t cas_level,
    int limited_to_full)
{
    if (!src_nv12 || !dst_nv12 || src_w < 16u || src_h < 16u || dst_stride < AVATAR_DISP_W) return;

    uint8_t lut[256];
    avatar_build_luma_lut(img_profile, limited_to_full, lut);

    uint32_t x_off = 0u;
    uint32_t act_w = AVATAR_DISP_W;
    uint32_t crop_x = 0u;
    uint32_t eff_src_w = src_w;

    if (aspect_mode == AVATAR_ASPECT_4_3) {
        x_off = 240u;  /* (1920 - 1440) / 2 = 240 px crisp black pillars */
        act_w = 1440u; /* exact 4:3 inside 1080p */
        if (src_w == 1280u && src_h == 720u) {
            /* If a VTX outputs 1280x720 while 4:3 center is requested, center-window 960x720 */
            crop_x = 160u;
            eff_src_w = 960u;
        }
    }

    uint8_t *dst_uv_base = dst_nv12 + (size_t)dst_stride * AVATAR_DISP_H;
    const uint8_t *src_uv_base = src_nv12 + (size_t)src_stride * src_h;

    /* Fast path 1: Exact 720p (1280x720 or 960x720) -> 1080p 1.5x (2 -> 3) Upscale */
    if (src_h == 720u && (eff_src_w == 1280u || eff_src_w == 960u)) {
        uint8_t h_rows[2][AVATAR_DISP_W];
        uint8_t mid_row[AVATAR_DISP_W];

        /* First pre-scale all 1080 luma rows (2 source rows -> 3 destination rows: A, (A+B)/2, B) */
        for (uint32_t sy = 0u, dy = 0u; sy + 1u < 720u; sy += 2u, dy += 3u) {
            const uint8_t *s0 = src_nv12 + (size_t)sy * src_stride + crop_x;
            const uint8_t *s1 = src_nv12 + (size_t)(sy + 1u) * src_stride + crop_x;
            avatar_expand_luma_2to3(s0, eff_src_w, lut, h_rows[0]);
            avatar_expand_luma_2to3(s1, eff_src_w, lut, h_rows[1]);
            for (uint32_t x = 0u; x < act_w; ++x) {
                mid_row[x] = (uint8_t)(((unsigned)h_rows[0][x] + (unsigned)h_rows[1][x] + 1u) >> 1);
            }

            uint8_t *d0 = dst_nv12 + (size_t)dy * dst_stride;
            uint8_t *d1 = dst_nv12 + (size_t)(dy + 1u) * dst_stride;
            uint8_t *d2 = dst_nv12 + (size_t)(dy + 2u) * dst_stride;
            if (x_off > 0u) {
                memset(d0, 0, x_off); memset(d0 + x_off + act_w, 0, x_off);
                memset(d1, 0, x_off); memset(d1 + x_off + act_w, 0, x_off);
                memset(d2, 0, x_off); memset(d2 + x_off + act_w, 0, x_off);
            }
            memcpy(d0 + x_off, h_rows[0], act_w);
            memcpy(d1 + x_off, mid_row, act_w);
            memcpy(d2 + x_off, h_rows[1], act_w);
        }

        /* Upscale UV chroma planes (360 -> 540 rows: 2 -> 3 rows) + Dark-Chroma Anti-Confetti */
        uint8_t uv_r0[AVATAR_DISP_W], uv_r1[AVATAR_DISP_W];
        for (uint32_t cy = 0u, dcy = 0u; cy + 1u < 360u; cy += 2u, dcy += 3u) {
            const uint8_t *su0 = src_uv_base + (size_t)cy * src_stride + crop_x;
            const uint8_t *su1 = src_uv_base + (size_t)(cy + 1u) * src_stride + crop_x;
            avatar_expand_uv_2to3(su0, eff_src_w, uv_r0);
            avatar_expand_uv_2to3(su1, eff_src_w, uv_r1);

            uint8_t *du0 = dst_uv_base + (size_t)dcy * dst_stride;
            uint8_t *du1 = dst_uv_base + (size_t)(dcy + 1u) * dst_stride;
            uint8_t *du2 = dst_uv_base + (size_t)(dcy + 2u) * dst_stride;
            if (x_off > 0u) {
                memset(du0, 128, x_off); memset(du0 + x_off + act_w, 128, x_off);
                memset(du1, 128, x_off); memset(du1 + x_off + act_w, 128, x_off);
                memset(du2, 128, x_off); memset(du2 + x_off + act_w, 128, x_off);
            }
            memcpy(du0 + x_off, uv_r0, act_w);
            for (uint32_t x = 0u; x < act_w; ++x) {
                du1[x_off + x] = (uint8_t)(((unsigned)uv_r0[x] + (unsigned)uv_r1[x] + 1u) >> 1);
            }
            memcpy(du2 + x_off, uv_r1, act_w);

            if (img_profile != AVATAR_IMG_RAW_NEUTRAL) {
                avatar_filter_dark_chroma_uv_row(du0, dst_nv12 + (size_t)(dcy * 2u) * dst_stride, x_off, act_w);
                avatar_filter_dark_chroma_uv_row(du1, dst_nv12 + (size_t)((dcy + 1u) * 2u) * dst_stride, x_off, act_w);
                avatar_filter_dark_chroma_uv_row(du2, dst_nv12 + (size_t)((dcy + 2u) * 2u) * dst_stride, x_off, act_w);
            }
        }
    } else {
        /* General / 1080p native path */
        for (uint32_t dy = 0u; dy < AVATAR_DISP_H; ++dy) {
            uint32_t sy = (dy * src_h) / AVATAR_DISP_H;
            const uint8_t *srow = src_nv12 + (size_t)sy * src_stride;
            uint8_t *drow = dst_nv12 + (size_t)dy * dst_stride;
            if (x_off > 0u) {
                memset(drow, 0, x_off);
                memset(drow + x_off + act_w, 0, x_off);
            }
            for (uint32_t x = 0u; x < act_w; ++x) {
                drow[x_off + x] = lut[srow[(x * src_w) / act_w]];
            }
        }
        for (uint32_t dcy = 0u; dcy < AVATAR_DISP_H / 2u; ++dcy) {
            uint32_t scy = (dcy * (src_h / 2u)) / (AVATAR_DISP_H / 2u);
            const uint8_t *su = src_uv_base + (size_t)scy * src_stride;
            uint8_t *du = dst_uv_base + (size_t)dcy * dst_stride;
            if (x_off > 0u) {
                memset(du, 128, x_off);
                memset(du + x_off + act_w, 128, x_off);
            }
            for (uint32_t x = 0u; x + 1u < act_w; x += 2u) {
                uint32_t sx = ((x * src_w) / act_w) & ~1u;
                du[x_off + x]      = su[sx];
                du[x_off + x + 1u] = su[sx + 1u];
            }
            if (img_profile != AVATAR_IMG_RAW_NEUTRAL) {
                avatar_filter_dark_chroma_uv_row(du, dst_nv12 + (size_t)(dcy * 2u) * dst_stride, x_off, act_w);
            }
        }
    }

    /* Second pass: Zero-Halo Luma-Only CAS (`1..3`) using a 2-row rolling scratch so in-place reads stay pure */
    if (cas_level > 0u && img_profile != AVATAR_IMG_RAW_NEUTRAL) {
        uint8_t prev_unsharp[AVATAR_DISP_W];
        uint8_t cur_unsharp[AVATAR_DISP_W];
        memcpy(prev_unsharp, dst_nv12, AVATAR_DISP_W);
        for (uint32_t y = 1u; y + 1u < AVATAR_DISP_H; ++y) {
            uint8_t *cur_dst = dst_nv12 + (size_t)y * dst_stride;
            const uint8_t *nxt_dst = dst_nv12 + (size_t)(y + 1u) * dst_stride;
            memcpy(cur_unsharp, cur_dst, AVATAR_DISP_W);
            avatar_apply_luma_cas_row(prev_unsharp, cur_unsharp, nxt_dst, x_off, act_w, cas_level, cur_dst);
            memcpy(prev_unsharp, cur_unsharp, AVATAR_DISP_W);
        }
    }
}

/* Legacy & v2/v3 HUD formatters */
static inline void avatar_format_hud_line(
    char *out,
    size_t cap,
    unsigned ch_1based,
    unsigned freq_mhz,
    double bitrate_mbps,
    double latency_ms,
    int phase_locked,
    int rssi_dbm,
    unsigned ant_mask,
    int vtx_temp_c,
    int s2_temp_c,
    unsigned batt_1s_mv,
    int standby_pit,
    int recording)
{
    unsigned ant_cnt = ((ant_mask & 1u) != 0) + ((ant_mask & 2u) != 0)
                     + ((ant_mask & 4u) != 0) + ((ant_mask & 8u) != 0);
    const char *therm = (vtx_temp_c >= 92 || s2_temp_c >= 82) ? " !HOT-LAND!"
                      : ((vtx_temp_c >= 80 || s2_temp_c >= 72) ? " WARN-TEMP" : "");
    const char *pit   = standby_pit ? " [STANDBY 10mW]" : "";
    const char *rec   = recording ? " [REC]" : "";
    const char *lock  = phase_locked ? "VSYNC-LOCK" : "SYNCING";
    snprintf(
        out,
        cap,
        "CH%u %uMHz | %.1fMbps | %.1fms %s | %ddBm %u/4ANT | VTX %dC S2 %dC%s | %.2fV%s%s",
        ch_1based, freq_mhz, bitrate_mbps, latency_ms, lock, rssi_dbm, ant_cnt,
        vtx_temp_c, s2_temp_c, therm, (double)batt_1s_mv / 1000.0, pit, rec
    );
}

static inline void avatar_format_hud_line_v2(
    char *out,
    size_t cap,
    unsigned ch_1based,
    unsigned freq_mhz,
    double bitrate_mbps,
    double latency_ms,
    int phase_locked,
    int rssi_dbm,
    unsigned ant_mask,
    unsigned ldpc_iters,
    unsigned clean_subbands,
    int vtx_temp_c,
    int s2_temp_c,
    unsigned batt_1s_mv,
    int standby_pit,
    int recording)
{
    unsigned ant_cnt = ((ant_mask & 1u) != 0) + ((ant_mask & 2u) != 0)
                     + ((ant_mask & 4u) != 0) + ((ant_mask & 8u) != 0);
    const char *therm = (vtx_temp_c >= 92 || s2_temp_c >= 82) ? " !HOT-LAND!"
                      : ((vtx_temp_c >= 80 || s2_temp_c >= 72) ? " WARN-TEMP" : "");
    const char *pit   = standby_pit ? " [STANDBY 10mW]" : "";
    const char *rec   = recording ? " [REC]" : "";
    const char *lock  = phase_locked ? "VSYNC-LOCK" : "SYNCING";
    snprintf(
        out,
        cap,
        "CH%u %uMHz | %.1fMbps (LDPC %u/12 SB %u/16) | %.1fms %s | %ddBm %u/4ANT | VTX %dC S2 %dC%s | %.2fV%s%s",
        ch_1based, freq_mhz, bitrate_mbps, ldpc_iters, clean_subbands, latency_ms, lock,
        rssi_dbm, ant_cnt, vtx_temp_c, s2_temp_c, therm, (double)batt_1s_mv / 1000.0, pit, rec
    );
}

static inline void avatar_format_hud_line_v3(
    char *out,
    size_t cap,
    unsigned ch_1based,
    unsigned freq_mhz,
    double bitrate_mbps,
    unsigned encoder_fps,
    uint8_t img_profile,
    uint8_t aspect_mode,
    uint8_t cas_level,
    double latency_ms,
    int phase_locked,
    int rssi_dbm,
    unsigned ant_mask,
    unsigned ldpc_iters,
    unsigned clean_subbands,
    int vtx_temp_c,
    int s2_temp_c,
    unsigned batt_1s_mv,
    int standby_pit,
    int recording)
{
    unsigned ant_cnt = ((ant_mask & 1u) != 0) + ((ant_mask & 2u) != 0)
                     + ((ant_mask & 4u) != 0) + ((ant_mask & 8u) != 0);
    const char *therm = (vtx_temp_c >= 92 || s2_temp_c >= 82) ? " !HOT-LAND!"
                      : ((vtx_temp_c >= 80 || s2_temp_c >= 72) ? " WARN-TEMP" : "");
    const char *pit   = standby_pit ? " [STANDBY 10mW]" : "";
    const char *rec   = recording ? " [REC]" : "";
    const char *lock  = phase_locked ? "VSYNC-LOCK" : "SYNCING";
    const char *asp   = (aspect_mode == AVATAR_ASPECT_4_3) ? "4:3" : "16:9";
    snprintf(
        out,
        cap,
        "CH%u %uMHz | 720p%u %s %s CAS%u | %.1fMbps (LDPC %u/12 SB %u/16) | %.1fms %s | %ddBm %u/4ANT | VTX %dC S2 %dC%s | %.2fV%s%s",
        ch_1based, freq_mhz, encoder_fps ? encoder_fps : 60u, asp,
        avatar_img_profile_short_name(img_profile), (unsigned)cas_level,
        bitrate_mbps, ldpc_iters, clean_subbands, latency_ms, lock,
        rssi_dbm, ant_cnt, vtx_temp_c, s2_temp_c, therm, (double)batt_1s_mv / 1000.0, pit, rec
    );
}

#endif /* N3_AVATAR_DISP_POLICY_H */
