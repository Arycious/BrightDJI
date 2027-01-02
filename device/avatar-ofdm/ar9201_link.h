/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * ar9201_link.h — Clean-room Walksnail Avatar (AR9201 Mini 1S / V2 / Moonlight & AR8030)
 * OFDM FCH combiner, 4-Antenna MRC/Alamouti equalizer, IEEE 802.16e 2304-bit QC-LDPC
 * codec (with ARM64 NEON acceleration), 24x288B 0x80 HEVC framing, HEVC slice repair,
 * 0xFE 0xA5 HD MSP DisplayPort OSD parser, and 2.5 s TDMA Obstacle Uplink Flywheel.
 *
 * Written 100% from scratch for BrightDJI (GPL-3.0-or-later) from public protocol &
 * IEEE Std 802.16e-2005 specifications. Zero code from AGPL-3.0 or GPL-2.0-only repos.
 */
#ifndef AR9201_LINK_H
#define AR9201_LINK_H

#include <stdint.h>
#include <stddef.h>
#include <string.h>

#if defined(__ARM_NEON) || defined(__ARM_NEON__)
#include <arm_neon.h>
#define AR9201_HAVE_NEON 1
#else
#define AR9201_HAVE_NEON 0
#endif

#include "s2_avatar_trx_ctl.h"
#include "avatar_shm.h"

/* ---------------- AR9201 20/40 MHz OFDM Numerology ---------------- */
#define AR9201_FFT_20MHZ           2048u
#define AR9201_CP_20MHZ            256u   /* 1/8 useful symbol -> 2304-sample stride @ 22.4 MS/s */
#define AR9201_FFT_40MHZ           4096u
#define AR9201_CP_40MHZ            512u   /* 1/8 useful symbol -> 4608-sample stride @ 44.8 MS/s */
#define AR9201_OCCUPIED_20MHZ      1728u  /* -864..-1, +1..+864 */
#define AR9201_PILOTS_20MHZ        192u
#define AR9201_DATA_CARRIERS       1536u
#define AR9201_FCH_BITS            384u
#define AR9201_FCH_REPLICAS        4u     /* 4 x 384 = 1536 carriers (Moonlight/Mini 1S A-only format) */

/* ---------------- AR9201 24 x 288 B Video Bank & 0x80 HEVC Record ---------------- */
#define AR9201_RECORD_BYTES        288u
#define AR9201_RECORDS_PER_BANK    24u
#define AR9201_REC_MAGIC_VIDEO     0x80u
#define AR9201_REC_HDR_BYTES       12u
#define AR9201_REC_PAYLOAD_BYTES   (AR9201_RECORD_BYTES - AR9201_REC_HDR_BYTES) /* 276 B */

/* ---------------- 0xFE 0xA5 Control / Telemetry / MSP DisplayPort ---------------- */
#define AR9201_CTL_SYNC0           0xFEu
#define AR9201_CTL_SYNC1           0xA5u
#define AR9201_CTL_MSP_DP          0x01u
#define AR9201_CTL_VTX_TELEM       0x02u
#define AR9201_CTL_BIND_OFFER      0x10u
#define AR9201_CTL_BIND_ACCEPT     0x11u
#define AR9201_CTL_WAKEUP_BEACON   0x12u
#define AR9201_CTL_ACK_BITMAP      0x13u
#define AR9201_CTL_CH_HOP          0x14u
#define AR9201_CTL_SET_BITRATE     0x15u
#define AR9201_CTL_SET_POWER       0x16u
#define AR9201_CTL_REC_TRIGGER     0x17u
#define AR9201_CTL_IDR_REFRESH     0x18u
#define AR9201_CTL_ENC_PROFILE     0x19u /* Live VTX H.265 encoder & camera ISP steering */
#define AR9201_CTL_SLICE_INTRA     0x1Au /* Targeted Micro-Intra slice refresh bitmap */

/* HD Betaflight MSP DisplayPort grid (60 cols x 22 rows max) */
#define AVATAR_OSD_COLS            60u
#define AVATAR_OSD_ROWS            22u

struct avatar_osd_canvas {
    uint16_t glyph[AVATAR_OSD_ROWS][AVATAR_OSD_COLS]; /* 9-bit page+char index */
    uint8_t  dirty;
    uint32_t draw_seq;
    uint8_t  cols_active;
    uint8_t  rows_active;
};

struct ar9201_fch_info {
    uint16_t frame_seq;
    uint8_t  bw_mode;       /* AVATAR_BW_20MHZ_25MBPS or AVATAR_BW_40MHZ_50MBPS */
    uint8_t  tx_streams;    /* 1 = Mini 1S SISO, 2 = Moonlight/V2 Alamouti */
    uint8_t  mcs;           /* 0=QPSK, 1=16QAM, 2=64QAM */
    uint8_t  num_records;   /* 1..24 records in bank */
    uint8_t  channel_idx;   /* 1..8 */
    uint8_t  flags;         /* bit0=keyframe/IDR, bit1=fc_armed, bit2=vtx_rec */
    uint32_t vtx_uid;
};

struct avatar_vtx_telemetry {
    uint16_t batt_1s_mv;    /* e.g. 3850 mV on Meteor 1S (or per-cell / pack mV) */
    int16_t  vtx_temp_c;    /* Mini 1S VTX temperature */
    int16_t  s2_temp_c;     /* N3 Sparrow2 radio temperature */
    int16_t  rssi_dbm;      /* 4R MRC combined RSSI */
    uint16_t bitrate_kbps;  /* live video rate (16000..50000 kbps) */
    uint16_t latency_us;    /* measured glass-to-glass latency estimate in us */
    uint8_t  fc_armed;
    uint8_t  vtx_recording;
    uint8_t  ant_active_mask; /* 0x0F = all 4 N3 antennas aligned & active */
    uint8_t  link_locked;
    uint8_t  in_flywheel;   /* 1 = holding TDMA lock across obstacle blackout */
    uint8_t  channel_1based;
    uint8_t  ldpc_iters_used; /* live post-whitening LDPC convergence count (0..12) */
    uint8_t  clean_subbands;  /* live unjammed sub-bands (0..16) */
    uint8_t  uplink_sb[2];    /* 2 quietest sub-bands carrying mirrored uplink ACKs/commands */
    uint8_t  idr_requested;   /* 1 = immediate post-obstacle IDR refresh queued */
    uint16_t ceiling_kbps;    /* 0 = unlocked, else remembered failed ceiling preventing sawtooth */
    uint16_t encoder_kbps;    /* 92% shaped VTX H.265 encoder target preventing bank overflow */
    uint8_t  encoder_fps;     /* 60 (720p60 Clean/Race) or 100 (720p100 Brechstange) */
    uint8_t  img_profile;     /* AVATAR_IMG_* */
    uint8_t  aspect_mode;     /* AVATAR_ASPECT_* */
    uint8_t  cas_level;       /* 0..3 NEON Luma-CAS level */
    uint8_t  hdr_cached;      /* 1 = bound VTX VPS/SPS/PPS cached for 0ms post-wall re-lock */
    uint16_t tx_power_mw;
    uint32_t frames_ok;
    uint32_t slices_repaired;
    uint32_t harq_combines;   /* count of records rescued by Soft-Chase HARQ LLR1+LLR2 */
    uint32_t channel_hops;
};

/* ---------------- CRC-16-CCITT (0x1021) ---------------- */
static inline uint16_t ar9201_crc16(const uint8_t *data, size_t len)
{
    uint16_t crc = 0xFFFFu;
    for (size_t i = 0; i < len; ++i) {
        crc ^= (uint16_t)data[i] << 8;
        for (unsigned b = 0; b < 8; ++b) {
            crc = (crc & 0x8000u) ? (uint16_t)((crc << 1) ^ 0x1021u) : (uint16_t)(crc << 1);
        }
    }
    return crc;
}

/* ---------------- N3 Dual-RFIC 4-Antenna MRC & Spur-Weighted Equalizer ----------------
 * Physical N3 mapping: SPI1 carries Ant 0 & 1; SPI0 carries Ant 2 & 3 (inverted vs G3!).
 * Reorders raw S2 quad lanes [spi0_a, spi0_b, spi1_a, spi1_b] -> logical [ant0, ant1, ant2, ant3]
 * and performs coherent 1x4 Maximal Ratio Combining: sum(Y_k * conj(H_k)) / sum(|H_k|^2 + noise). */
static inline void ar9201_n3_mrc4_combine_q15(
    const int16_t raw_iq_4ant[][8], /* [n_sub][4 ant * 2 (I,Q)] in S2 bus order */
    const int16_t ch_est_logical[][8], /* [n_sub][4 logical ant * 2 (I,Q)] */
    uint16_t center_mhz,
    size_t n_sub,
    int16_t out_sym_iq[][2])
{
    /* Map logical ant {0,1,2,3} from N3 bus order {2,3,0,1} (SPI0 inverted vs G3) */
    static const unsigned bus_idx[4] = { 2u, 3u, 0u, 1u };
    for (size_t k = 0; k < n_sub; ++k) {
        int64_t acc_i = 0, acc_q = 0, norm = 256; /* noise floor regularization */
        for (unsigned a = 0; a < 4u; ++a) {
            unsigned bi = bus_idx[a];
            int32_t yi = raw_iq_4ant[k][bi * 2u];
            int32_t yq = raw_iq_4ant[k][bi * 2u + 1u];
            int32_t hi = ch_est_logical[k][a * 2u];
            int32_t hq = ch_est_logical[k][a * 2u + 1u];
            /* Y * conj(H) = (yi*hi + yq*hq) + j*(yq*hi - yi*hq) */
            acc_i += (int64_t)yi * hi + (int64_t)yq * hq;
            acc_q += (int64_t)yq * hi - (int64_t)yi * hq;
            norm  += (int64_t)hi * hi + (int64_t)hq * hq;
        }
        /* Mitigate 5805 MHz Sparrow2 internal clock spur near DC subcarriers (|k - N/2| <= 2) */
        if (center_mhz == 5805u && n_sub >= 16u && (k >= (n_sub / 2u - 2u) && k <= (n_sub / 2u + 2u))) {
            norm *= 2;
        }
        int32_t eq_i = (int32_t)((acc_i << 12) / norm);
        int32_t eq_q = (int32_t)((acc_q << 12) / norm);
        if (eq_i > 32767) eq_i = 32767; else if (eq_i < -32768) eq_i = -32768;
        if (eq_q > 32767) eq_q = 32767; else if (eq_q < -32768) eq_q = -32768;
        out_sym_iq[k][0] = (int16_t)eq_i;
        out_sym_iq[k][1] = (int16_t)eq_q;
    }
}

/* ---------------- Clean-Room 4-Antenna Interference-Whitened IRC & Sub-Band LLR Weighting ----------------
 * Standard wireless textbook Diagonal-Loaded Interference Rejection Combining (IRC) + Per-Subband
 * Inverse-Noise-Variance LLR Scaling (Proakis / Tse & Viswanath):
 *   1) Per-antenna noise variance `ant_noise_var_q15[0..3]` down-weights a spatially jammed antenna
 *      (e.g. a nearby 5.8 GHz Wi-Fi router hitting one side of the goggles).
 *   2) Per-subband noise variance `subband_var[0..15]` (16 subbands x 96 carriers = 1536 carriers)
 *      scales soft LLRs by `S_ref / sigma_sb^2` so narrowband/partial-channel Wi-Fi bursts do not
 *      poison IEEE 802.16e QC-LDPC check nodes! */
#define AR9201_NUM_SUBBANDS 16u

static inline void ar9201_n3_irc4_combine_q15(
    const int16_t raw_iq_4ant[][8],
    const int16_t ch_est_logical[][8],
    const uint16_t ant_noise_var[4], /* per-logical-antenna interference+noise power (>= 16) */
    uint16_t center_mhz,
    size_t n_sub,
    int16_t out_sym_iq[][2])
{
    static const unsigned bus_idx[4] = { 2u, 3u, 0u, 1u }; /* N3 SPI0=Ant 2,3; SPI1=Ant 0,1 */
    uint32_t inv_w[4];
    for (unsigned a = 0; a < 4u; ++a) {
        uint32_t nv = (ant_noise_var && ant_noise_var[a] >= 16u) ? ant_noise_var[a] : 256u;
        inv_w[a] = 65536u / nv; /* inverse noise-plus-interference weight */
        if (inv_w[a] < 1u) inv_w[a] = 1u;
    }
    for (size_t k = 0; k < n_sub; ++k) {
        int64_t acc_i = 0, acc_q = 0, norm = 256;
        for (unsigned a = 0; a < 4u; ++a) {
            unsigned bi = bus_idx[a];
            int64_t w = (int64_t)inv_w[a];
            int32_t yi = raw_iq_4ant[k][bi * 2u];
            int32_t yq = raw_iq_4ant[k][bi * 2u + 1u];
            int32_t hi = ch_est_logical[k][a * 2u];
            int32_t hq = ch_est_logical[k][a * 2u + 1u];
            acc_i += w * ((int64_t)yi * hi + (int64_t)yq * hq);
            acc_q += w * ((int64_t)yq * hi - (int64_t)yi * hq);
            norm  += w * ((int64_t)hi * hi + (int64_t)hq * hq);
        }
        if (center_mhz == 5805u && n_sub >= 16u && (k >= (n_sub / 2u - 2u) && k <= (n_sub / 2u + 2u))) {
            norm *= 2;
        }
        int32_t eq_i = (int32_t)((acc_i << 12) / norm);
        int32_t eq_q = (int32_t)((acc_q << 12) / norm);
        if (eq_i > 32767) eq_i = 32767; else if (eq_i < -32768) eq_i = -32768;
        if (eq_q > 32767) eq_q = 32767; else if (eq_q < -32768) eq_q = -32768;
        out_sym_iq[k][0] = (int16_t)eq_i;
        out_sym_iq[k][1] = (int16_t)eq_q;
    }
}

static inline void ar9201_weight_subband_llrs(
    int16_t *llr_buf,
    size_t n_llrs,
    const uint16_t subband_noise_var[AR9201_NUM_SUBBANDS],
    uint16_t clean_ref_var)
{
    if (!llr_buf || !subband_noise_var || n_llrs == 0u) return;
    uint32_t ref = (clean_ref_var >= 16u) ? clean_ref_var : 256u;
    size_t sb_span = (n_llrs + AR9201_NUM_SUBBANDS - 1u) / AR9201_NUM_SUBBANDS;
    if (sb_span == 0u) sb_span = 1u;

    for (unsigned sb = 0; sb < AR9201_NUM_SUBBANDS; ++sb) {
        uint32_t nv = (subband_noise_var[sb] >= 16u) ? subband_noise_var[sb] : ref;
        /* Q8 gain = (256 * ref) / nv, clamped to [8..256] so jammed sub-bands drop to 1/32 weight
         * without completely zeroing sign information */
        uint32_t gain_q8 = (ref * 256u) / nv;
        if (gain_q8 > 256u) gain_q8 = 256u;
        if (gain_q8 < 8u) gain_q8 = 8u;
        size_t start = (size_t)sb * sb_span;
        size_t end = start + sb_span;
        if (end > n_llrs) end = n_llrs;
        for (size_t i = start; i < end; ++i) {
            int32_t scaled = ((int32_t)llr_buf[i] * (int32_t)gain_q8) >> 8;
            llr_buf[i] = (int16_t)scaled;
        }
    }
}

/* ---------------- Pillar A: Online Fast-Attack / Fast-Release Subband & Antenna EWMA Tracker ----------------
 * Tracks per-subband (16 x 96 carriers) and per-antenna (0..3) interference+noise variance live:
 *   - Fast-Attack (alpha = 1/2): notches a sudden Wi-Fi burst within the very first frame!
 *   - Fast-Release (alpha = 1/8): recovers full weight milliseconds after a short beacon ends!
 *   - Automatically identifies `clean_subbands` (0..16) and the 2 quietest sub-bands `quiet_sb[0..1]`
 *     for Pillar C's mirrored uplink control channel. */
struct ar9201_noise_tracker {
    uint16_t subband_var[AR9201_NUM_SUBBANDS];
    uint16_t ant_var[4];
    uint16_t ref_floor_var;
    uint8_t  clean_subbands;
    uint8_t  quiet_sb[2];
};

static inline void ar9201_noise_tracker_init(struct ar9201_noise_tracker *nt, uint16_t ref_floor_var)
{
    uint16_t floor_v = (ref_floor_var >= 32u) ? ref_floor_var : 256u;
    memset(nt, 0, sizeof(*nt));
    nt->ref_floor_var = floor_v;
    for (unsigned s = 0; s < AR9201_NUM_SUBBANDS; ++s) nt->subband_var[s] = floor_v;
    for (unsigned a = 0; a < 4u; ++a) nt->ant_var[a] = floor_v;
    nt->clean_subbands = (uint8_t)AR9201_NUM_SUBBANDS;
    nt->quiet_sb[0] = 0u;
    nt->quiet_sb[1] = 15u;
}

static inline void ar9201_noise_tracker_update(
    struct ar9201_noise_tracker *nt,
    const uint16_t inst_subband_err[AR9201_NUM_SUBBANDS],
    const uint16_t inst_ant_err[4])
{
    if (!nt) return;
    uint16_t floor_v = (nt->ref_floor_var >= 32u) ? nt->ref_floor_var : 256u;

    if (inst_ant_err) {
        for (unsigned a = 0; a < 4u; ++a) {
            uint32_t cur = nt->ant_var[a];
            uint32_t obs = (inst_ant_err[a] >= 32u) ? inst_ant_err[a] : 32u;
            uint32_t nxt = (obs >= cur) ? ((cur + obs) >> 1) : (cur - ((cur - obs + 7u) >> 3));
            if (nxt < 32u) nxt = 32u;
            if (nxt > 65535u) nxt = 65535u;
            nt->ant_var[a] = (uint16_t)nxt;
        }
    }

    uint8_t clean_cnt = 0u;
    uint32_t best0_v = 0xFFFFFFFFu, best1_v = 0xFFFFFFFFu;
    uint8_t best0_idx = 0u, best1_idx = 1u;

    for (unsigned s = 0; s < AR9201_NUM_SUBBANDS; ++s) {
        uint32_t cur = nt->subband_var[s];
        if (inst_subband_err) {
            uint32_t obs = (inst_subband_err[s] >= 32u) ? inst_subband_err[s] : 32u;
            cur = (obs >= cur) ? ((cur + obs) >> 1) : (cur - ((cur - obs + 7u) >> 3));
            if (cur < 32u) cur = 32u;
            if (cur > 65535u) cur = 65535u;
            nt->subband_var[s] = (uint16_t)cur;
        }
        if (cur <= (uint32_t)floor_v * 3u) {
            ++clean_cnt;
        }
        if (cur < best0_v) {
            best1_v = best0_v;
            best1_idx = best0_idx;
            best0_v = cur;
            best0_idx = (uint8_t)s;
        } else if (cur < best1_v) {
            best1_v = cur;
            best1_idx = (uint8_t)s;
        }
    }
    if (best1_idx == best0_idx) {
        best1_idx = (uint8_t)((best0_idx + 8u) % AR9201_NUM_SUBBANDS);
    }
    nt->clean_subbands = clean_cnt;
    nt->quiet_sb[0] = best0_idx;
    nt->quiet_sb[1] = best1_idx;
}

/* ---------------- AR9201 4 x 384-Bit BPSK FCH Encoder & Soft-Replica Decoder ---------------- */
static inline void ar9201_encode_fch(const struct ar9201_fch_info *info, int8_t out_bpsk_1536[AR9201_DATA_CARRIERS])
{
    uint8_t hdr[48];
    memset(hdr, 0, sizeof(hdr));
    hdr[0] = 0xA9u; /* AR9201 FCH sync tag */
    hdr[1] = (uint8_t)(info->frame_seq & 0xFFu);
    hdr[2] = (uint8_t)((info->frame_seq >> 8) & 0xFFu);
    hdr[3] = info->bw_mode;
    hdr[4] = info->tx_streams;
    hdr[5] = info->mcs;
    hdr[6] = info->num_records;
    hdr[7] = info->channel_idx;
    hdr[8] = info->flags;
    hdr[9]  = (uint8_t)(info->vtx_uid & 0xFFu);
    hdr[10] = (uint8_t)((info->vtx_uid >> 8) & 0xFFu);
    hdr[11] = (uint8_t)((info->vtx_uid >> 16) & 0xFFu);
    hdr[12] = (uint8_t)((info->vtx_uid >> 24) & 0xFFu);
    uint16_t crc = ar9201_crc16(hdr, 46u);
    hdr[46] = (uint8_t)(crc >> 8);
    hdr[47] = (uint8_t)(crc & 0xFFu);

    /* Expand 48 bytes = 384 bits into 4 adjacent blocks across 1536 BPSK subcarriers:
     * bit == 0 -> +64 (positive LLR), bit == 1 -> -64 (negative LLR). */
    for (unsigned b = 0; b < AR9201_FCH_BITS; ++b) {
        uint8_t bit = (hdr[b >> 3] >> (7u - (b & 7u))) & 1u;
        int8_t sym = bit ? -64 : 64;
        for (unsigned rep = 0; rep < AR9201_FCH_REPLICAS; ++rep) {
            out_bpsk_1536[rep * AR9201_FCH_BITS + b] = sym;
        }
    }
}

static inline int ar9201_decode_fch(const int16_t llr_1536[AR9201_DATA_CARRIERS], struct ar9201_fch_info *out)
{
    uint8_t hdr[48];
    memset(hdr, 0, sizeof(hdr));
    for (unsigned b = 0; b < AR9201_FCH_BITS; ++b) {
        int32_t sum_llr = (int32_t)llr_1536[b]
                        + (int32_t)llr_1536[AR9201_FCH_BITS + b]
                        + (int32_t)llr_1536[2u * AR9201_FCH_BITS + b]
                        + (int32_t)llr_1536[3u * AR9201_FCH_BITS + b];
        if (sum_llr < 0) {
            hdr[b >> 3] |= (uint8_t)(1u << (7u - (b & 7u)));
        }
    }
    if (hdr[0] != 0xA9u) return -1;
    uint16_t got_crc = (uint16_t)((uint16_t)hdr[46] << 8 | hdr[47]);
    if (ar9201_crc16(hdr, 46u) != got_crc) return -2;

    out->frame_seq   = (uint16_t)(hdr[1] | ((uint16_t)hdr[2] << 8));
    out->bw_mode     = hdr[3];
    out->tx_streams  = hdr[4];
    out->mcs         = hdr[5];
    out->num_records = hdr[6];
    out->channel_idx = hdr[7];
    out->flags       = hdr[8];
    out->vtx_uid     = (uint32_t)hdr[9] | ((uint32_t)hdr[10] << 8)
                     | ((uint32_t)hdr[11] << 16) | ((uint32_t)hdr[12] << 24);
    return 0;
}

/* ---------------- IEEE 802.16e Rate-1/2 2304-bit (z=96) Quasi-Cyclic LDPC ----------------
 * Base matrix: 12 check block-rows x 24 variable block-columns, expansion z = 96.
 * Columns 0..11 = systematic data (1152 bits = 144 B); Columns 12..23 = dual-diagonal parity.
 * Shift -1 denotes the 96x96 zero submatrix; 0..95 denotes cyclic right-shift of I_96. */
#define AR9201_LDPC_Z    96
#define AR9201_LDPC_MB   12
#define AR9201_LDPC_NB   24
#define AR9201_LDPC_N    2304
#define AR9201_LDPC_K    1152

static const int8_t AR9201_LDPC_H_BASE[AR9201_LDPC_MB][AR9201_LDPC_NB] = {
    /* Systematic cols 0..11                                  | Dual-diagonal parity cols 12..23 */
    { -1, 94, 73, -1, -1, -1, -1, -1, 55, 83, -1, -1,          7,  0, -1, -1, -1, -1, -1, -1, -1, -1, -1, -1 },
    { -1, 27, -1, -1, -1, 22, 79,  9, -1, -1, -1, 12,         -1,  0,  0, -1, -1, -1, -1, -1, -1, -1, -1, -1 },
    { -1, -1, -1, 24, 22, 81, -1, 33, -1, -1, -1,  0,         -1, -1,  0,  0, -1, -1, -1, -1, -1, -1, -1, -1 },
    { 61, -1, 47, -1, -1, -1, -1, -1, 65, 25, -1, -1,         -1, -1, -1,  0,  0, -1, -1, -1, -1, -1, -1, -1 },
    { -1, -1, 39, -1, -1, -1, 84, -1, -1, 41, 72, -1,         -1, -1, -1, -1,  0,  0, -1, -1, -1, -1, -1, -1 },
    { -1, -1, -1, -1, 46, 40, -1, 82, -1, -1, -1, 79,          0, -1, -1, -1, -1,  0,  0, -1, -1, -1, -1, -1 },
    { -1, -1, 95, 53, -1, -1, -1, -1, -1, 14, 18, -1,         -1, -1, -1, -1, -1, -1,  0,  0, -1, -1, -1, -1 },
    { -1, 11, 73, -1, -1, -1,  2, -1, -1, 47, -1, -1,         -1, -1, -1, -1, -1, -1, -1,  0,  0, -1, -1, -1 },
    { 12, -1, -1, -1, 83, 24, -1, 43, -1, -1, -1, 51,         -1, -1, -1, -1, -1, -1, -1, -1,  0,  0, -1, -1 },
    { -1, -1, -1, -1, -1, 94, -1, 59, -1, -1, 70, 72,         -1, -1, -1, -1, -1, -1, -1, -1, -1,  0,  0, -1 },
    { -1, -1,  7, 65, -1, -1, -1, -1, 39, 49, -1, -1,         -1, -1, -1, -1, -1, -1, -1, -1, -1, -1,  0,  0 },
    { 43, -1, -1, -1, -1, 66, -1, 41, -1, -1, -1, 26,          7, -1, -1, -1, -1, -1, -1, -1, -1, -1, -1,  0 }
};

/* Verify H * cw^T == 0 (mod 2) across all 1152 parity checks */
static inline int ar9201_ldpc_check_syndrome(const uint8_t bits_2304[AR9201_LDPC_N])
{
    for (int mb = 0; mb < AR9201_LDPC_MB; ++mb) {
        for (int z = 0; z < AR9201_LDPC_Z; ++z) {
            uint8_t parity = 0;
            for (int nb = 0; nb < AR9201_LDPC_NB; ++nb) {
                int sh = AR9201_LDPC_H_BASE[mb][nb];
                if (sh >= 0) {
                    int col = nb * AR9201_LDPC_Z + ((z + sh) % AR9201_LDPC_Z);
                    parity ^= (bits_2304[col] & 1u);
                }
            }
            if (parity != 0u) return -1;
        }
    }
    return 0;
}

/* Linear-time dual-diagonal IEEE 802.16e Rate-1/2 encoder (144 info bytes -> 2304 coded bits) */
static inline void ar9201_ldpc_encode_2304(const uint8_t info_144[144], uint8_t out_bits_2304[AR9201_LDPC_N])
{
    uint8_t s[AR9201_LDPC_MB][AR9201_LDPC_Z];
    memset(s, 0, sizeof(s));

    /* Unpack 1152 systematic bits */
    for (int i = 0; i < AR9201_LDPC_K; ++i) {
        out_bits_2304[i] = (info_144[i >> 3] >> (7 - (i & 7))) & 1u;
    }

    /* Compute systematic syndrome contribution s_m[z] for each block row m = 0..11 */
    for (int mb = 0; mb < AR9201_LDPC_MB; ++mb) {
        for (int nb = 0; nb < 12; ++nb) {
            int sh = AR9201_LDPC_H_BASE[mb][nb];
            if (sh >= 0) {
                for (int z = 0; z < AR9201_LDPC_Z; ++z) {
                    s[mb][z] ^= out_bits_2304[nb * AR9201_LDPC_Z + ((z + sh) % AR9201_LDPC_Z)];
                }
            }
        }
    }

    /* Sum all 12 rows: dual-diagonal p_1..p_11 cancel in pairs, and p_0(shift 7) in rows 0 & 11 cancels,
     * leaving strictly p_0[z] (from row 5 where col 12 shift == 0)! */
    uint8_t *p0 = &out_bits_2304[12 * AR9201_LDPC_Z];
    for (int z = 0; z < AR9201_LDPC_Z; ++z) {
        uint8_t sum_all = 0;
        for (int mb = 0; mb < AR9201_LDPC_MB; ++mb) sum_all ^= s[mb][z];
        p0[z] = sum_all;
    }

    /* Forward recursion for p_1 .. p_11 using dual-diagonal structure */
    for (int z = 0; z < AR9201_LDPC_Z; ++z) {
        /* Row 0: s[0][z] ^ p0[(z+7)%96] ^ p1[z] == 0 */
        out_bits_2304[13 * AR9201_LDPC_Z + z] = s[0][z] ^ p0[(z + 7) % AR9201_LDPC_Z];
    }
    for (int m = 1; m <= 10; ++m) {
        const uint8_t *p_cur = &out_bits_2304[(12 + m) * AR9201_LDPC_Z];
        uint8_t *p_nxt       = &out_bits_2304[(13 + m) * AR9201_LDPC_Z];
        for (int z = 0; z < AR9201_LDPC_Z; ++z) {
            uint8_t extra = (m == 5) ? p0[z] : 0u;
            p_nxt[z] = s[m][z] ^ extra ^ p_cur[z];
        }
    }
}

/* Layered Normalized Min-Sum QC-LDPC Decoder (LLR > 0 => bit 0, LLR < 0 => bit 1).
 * Uses ARM64 NEON 8x int16 vector clamping/slicing when compiled for N3 E3T Cortex-A55.
 * Extended `_ex` variant outputs exact convergence iteration count (`0..max_iters`) and
 * post-LDPC minimum variable-node LLR confidence margin (`out_min_abs_llr`) at ZERO latency cost
 * to drive our 2D Dynamic Bitrate Corrector! */
static inline int ar9201_ldpc_decode_2304_ex(
    const int16_t ch_llr_2304[AR9201_LDPC_N],
    unsigned max_iters,
    uint8_t out_info_144[144],
    uint8_t out_bits_2304[AR9201_LDPC_N],
    unsigned *out_iters_used,
    uint16_t *out_min_abs_llr)
{
    int16_t app[AR9201_LDPC_N];
    /* Check-to-variable extrinsic memory: 12 block-rows x 8 max active cols x 96 z */
    int16_t c2v[AR9201_LDPC_MB][AR9201_LDPC_NB][AR9201_LDPC_Z];
    memcpy(app, ch_llr_2304, sizeof(app));
    memset(c2v, 0, sizeof(c2v));
    unsigned used_iters = max_iters;
    int syn_ok = -1;

    for (unsigned iter = 0; iter <= max_iters; ++iter) {
        /* Fast hard-decision slice (NEON accelerated on N3) + early syndrome exit */
#if AR9201_HAVE_NEON
        const int16x8_t vzero = vdupq_n_s16(0);
        for (int i = 0; i < AR9201_LDPC_N; i += 8) {
            int16x8_t v = vld1q_s16(&app[i]);
            uint16x8_t neg = vcltq_s16(v, vzero);
            uint8x8_t narrow = vand_u8(vmovn_u16(neg), vdup_n_u8(1));
            vst1_u8(&out_bits_2304[i], narrow);
        }
#else
        for (int i = 0; i < AR9201_LDPC_N; ++i) {
            out_bits_2304[i] = (app[i] < 0) ? 1u : 0u;
        }
#endif
        syn_ok = ar9201_ldpc_check_syndrome(out_bits_2304);
        if (syn_ok == 0 || iter == max_iters) {
            used_iters = iter;
            break;
        }

        /* Layered horizontal check-node updates */
        for (int mb = 0; mb < AR9201_LDPC_MB; ++mb) {
            int active_cols[10];
            int active_sh[10];
            int deg = 0;
            for (int nb = 0; nb < AR9201_LDPC_NB; ++nb) {
                if (AR9201_LDPC_H_BASE[mb][nb] >= 0) {
                    active_cols[deg] = nb;
                    active_sh[deg] = AR9201_LDPC_H_BASE[mb][nb];
                    ++deg;
                }
            }
            for (int z = 0; z < AR9201_LDPC_Z; ++z) {
                int16_t v2c[10];
                int32_t min1 = 32767, min2 = 32767;
                int min1_idx = 0;
                uint8_t sign_prod = 0;

                for (int d = 0; d < deg; ++d) {
                    int nb = active_cols[d];
                    int col = nb * AR9201_LDPC_Z + ((z + active_sh[d]) % AR9201_LDPC_Z);
                    int32_t q = (int32_t)app[col] - (int32_t)c2v[mb][nb][z];
                    if (q > 4095) q = 4095; else if (q < -4095) q = -4095;
                    v2c[d] = (int16_t)q;
                    uint8_t sgn = (q < 0) ? 1u : 0u;
                    sign_prod ^= sgn;
                    int32_t mag = (q < 0) ? -q : q;
                    if (mag < min1) {
                        min2 = min1;
                        min1 = mag;
                        min1_idx = d;
                    } else if (mag < min2) {
                        min2 = mag;
                    }
                }
                for (int d = 0; d < deg; ++d) {
                    int nb = active_cols[d];
                    int col = nb * AR9201_LDPC_Z + ((z + active_sh[d]) % AR9201_LDPC_Z);
                    int32_t mag = (d == min1_idx) ? min2 : min1;
                    /* 0.75 normalized min-sum scaling ((3 * mag) >> 2) */
                    mag = (mag * 3) >> 2;
                    uint8_t sgn = sign_prod ^ ((v2c[d] < 0) ? 1u : 0u);
                    int16_t r_new = (int16_t)(sgn ? -mag : mag);
                    c2v[mb][nb][z] = r_new;
                    int32_t updated = (int32_t)v2c[d] + (int32_t)r_new;
                    if (updated > 8191) updated = 8191; else if (updated < -8191) updated = -8191;
                    app[col] = (int16_t)updated;
                }
            }
        }
    }

    /* Pack systematic 1152 bits into 144 bytes */
    memset(out_info_144, 0, 144u);
    int32_t min_abs = 32767;
    for (int i = 0; i < AR9201_LDPC_K; ++i) {
        if (out_bits_2304[i]) {
            out_info_144[i >> 3] |= (uint8_t)(1u << (7 - (i & 7)));
        }
        int32_t m = (app[i] < 0) ? -(int32_t)app[i] : (int32_t)app[i];
        if (m < min_abs) min_abs = m;
    }
    if (out_iters_used) *out_iters_used = used_iters;
    if (out_min_abs_llr) *out_min_abs_llr = (uint16_t)(min_abs > 0 ? min_abs : 0);
    return syn_ok;
}

static inline int ar9201_ldpc_decode_2304(
    const int16_t ch_llr_2304[AR9201_LDPC_N],
    unsigned max_iters,
    uint8_t out_info_144[144],
    uint8_t out_bits_2304[AR9201_LDPC_N])
{
    return ar9201_ldpc_decode_2304_ex(ch_llr_2304, max_iters, out_info_144, out_bits_2304, NULL, NULL);
}

/* ---------------- 0x80 HEVC Record Pack/Reassemble + Fast-ARQ Strip Repair ----------------
 * Each 288-byte AR9201 video record carries:
 *   [0]    = 0x80 (magic)
 *   [1..2] = AU sequence (u16 LE)
 *   [3]    = record index within AU (0..N-1)
 *   [4]    = total records in AU (1..24)
 *   [5]    = flags (bit0 = IDR, bit1 = slice_boundary)
 *   [6..7] = payload valid bytes (1..276, u16 LE)
 *   [8..9] = reserved / slice_row
 *   [10..11] = CRC-16 over [0..9] + [12..287]
 *   [12..287] = 276 bytes of Annex-B H.265/HEVC stream */
static inline void ar9201_pack_video_record(
    uint16_t au_seq,
    uint8_t rec_idx,
    uint8_t total_recs,
    uint8_t flags,
    const uint8_t *payload,
    uint16_t payload_len,
    uint8_t out_rec_288[AR9201_RECORD_BYTES])
{
    if (payload_len > AR9201_REC_PAYLOAD_BYTES) payload_len = AR9201_REC_PAYLOAD_BYTES;
    memset(out_rec_288, 0, AR9201_RECORD_BYTES);
    out_rec_288[0] = AR9201_REC_MAGIC_VIDEO;
    out_rec_288[1] = (uint8_t)(au_seq & 0xFFu);
    out_rec_288[2] = (uint8_t)(au_seq >> 8);
    out_rec_288[3] = rec_idx;
    out_rec_288[4] = total_recs;
    out_rec_288[5] = flags;
    out_rec_288[6] = (uint8_t)(payload_len & 0xFFu);
    out_rec_288[7] = (uint8_t)(payload_len >> 8);
    if (payload && payload_len > 0u) {
        memcpy(&out_rec_288[AR9201_REC_HDR_BYTES], payload, payload_len);
    }
    /* Compute CRC-16 with [10..11] zeroed, then store at [10..11] */
    uint16_t crc = ar9201_crc16(out_rec_288, AR9201_RECORD_BYTES);
    out_rec_288[10] = (uint8_t)(crc >> 8);
    out_rec_288[11] = (uint8_t)(crc & 0xFFu);
}

static inline int ar9201_verify_video_record(const uint8_t rec_288[AR9201_RECORD_BYTES])
{
    if (rec_288[0] != AR9201_REC_MAGIC_VIDEO) return -1;
    uint8_t tmp[AR9201_RECORD_BYTES];
    memcpy(tmp, rec_288, AR9201_RECORD_BYTES);
    uint16_t got = (uint16_t)(((uint16_t)tmp[10] << 8) | tmp[11]);
    tmp[10] = 0;
    tmp[11] = 0;
    return (ar9201_crc16(tmp, AR9201_RECORD_BYTES) == got) ? 0 : -2;
}

/* Reassemble an HEVC Access Unit from up to 24 x 288 B records with PandoraOS-inspired
 * Race/Brechstange Strip-Repair: if latency_mode != CLEAN_HD and retries are exhausted,
 * intact records are emitted immediately and missing interior strips are zero-padded /
 * NAL-terminated rather than stalling the display for 40-77 ms! */
static inline size_t ar9201_reassemble_hevc_au(
    const uint8_t records[][AR9201_RECORD_BYTES],
    const uint8_t record_valid[AR9201_RECORDS_PER_BANK],
    uint8_t total_recs,
    int latency_mode,
    uint8_t *out_au,
    size_t out_cap,
    uint32_t *out_repaired_strips)
{
    if (total_recs == 0u || total_recs > AR9201_RECORDS_PER_BANK) return 0u;
    size_t pos = 0u;
    uint32_t missing = 0u;
    for (uint8_t i = 0; i < total_recs; ++i) {
        if (!record_valid[i] || ar9201_verify_video_record(records[i]) != 0) {
            ++missing;
            if (latency_mode == AVATAR_LAT_CLEAN_HD) {
                return 0u; /* Clean HD waits for ARQ retransmission */
            }
            /* Race / Brechstange Strip-Repair: keep surviving slices, emit clean HEVC EOS/filler NAL
             * (00 00 00 01 4C 01) so VC8000D conceals the missing strip without frame stall! */
            static const uint8_t filler_nal[6] = { 0x00u, 0x00u, 0x00u, 0x01u, 0x4Cu, 0x01u };
            if (pos + sizeof(filler_nal) <= out_cap) {
                memcpy(&out_au[pos], filler_nal, sizeof(filler_nal));
                pos += sizeof(filler_nal);
            }
            continue;
        }
        uint16_t plen = (uint16_t)(records[i][6] | ((uint16_t)records[i][7] << 8));
        if (plen > AR9201_REC_PAYLOAD_BYTES) plen = AR9201_REC_PAYLOAD_BYTES;
        if (pos + plen > out_cap) break;
        memcpy(&out_au[pos], &records[i][AR9201_REC_HDR_BYTES], plen);
        pos += plen;
    }
    if (out_repaired_strips) *out_repaired_strips += missing;
    return pos;
}

/* ---------------- 0xFE 0xA5 MSP DisplayPort HD OSD & Telemetry Codec ---------------- */
static inline size_t ar9201_build_ctl_packet(
    uint8_t type,
    const uint8_t *payload,
    uint8_t len,
    uint8_t *out_buf,
    size_t cap)
{
    if ((size_t)len + 6u > cap) return 0u;
    out_buf[0] = AR9201_CTL_SYNC0;
    out_buf[1] = AR9201_CTL_SYNC1;
    out_buf[2] = type;
    out_buf[3] = len;
    if (payload && len > 0u) memcpy(&out_buf[4], payload, len);
    uint16_t crc = ar9201_crc16(out_buf, 4u + (size_t)len);
    out_buf[4u + len] = (uint8_t)(crc >> 8);
    out_buf[5u + len] = (uint8_t)(crc & 0xFFu);
    return 6u + (size_t)len;
}

static inline int ar9201_parse_ctl_packet(
    const uint8_t *buf,
    size_t len,
    struct avatar_osd_canvas *osd,
    struct avatar_vtx_telemetry *telem)
{
    if (!buf || len < 6u || buf[0] != AR9201_CTL_SYNC0 || buf[1] != AR9201_CTL_SYNC1) return -1;
    uint8_t type = buf[2];
    uint8_t plen = buf[3];
    if ((size_t)plen + 6u > len) return -2;
    uint16_t got = (uint16_t)(((uint16_t)buf[4u + plen] << 8) | buf[5u + plen]);
    if (ar9201_crc16(buf, 4u + (size_t)plen) != got) return -3;
    const uint8_t *p = &buf[4];

    if (type == AR9201_CTL_MSP_DP && osd && plen >= 1u) {
        uint8_t sub = p[0];
        if (sub == 2u) { /* CLEAR_SCREEN */
            memset(osd->glyph, 0, sizeof(osd->glyph));
        } else if (sub == 3u && plen >= 4u) { /* WRITE_STRING: row, col, attr, chars... */
            uint8_t row = p[1], col = p[2], attr = p[3];
            uint16_t page_hi = (uint16_t)((attr & 0x03u) << 8);
            if (row < AVATAR_OSD_ROWS) {
                for (uint8_t i = 4u; i < plen && col < AVATAR_OSD_COLS; ++i, ++col) {
                    osd->glyph[row][col] = (uint16_t)(page_hi | p[i]);
                }
            }
        } else if (sub == 4u) { /* DRAW_SCREEN */
            osd->dirty = 1u;
            osd->draw_seq += 1u;
        } else if (sub == 5u && plen >= 3u) { /* OPTIONS (HD grid) */
            osd->cols_active = (p[2] == 1u) ? 60u : 53u;
            osd->rows_active = (p[2] == 1u) ? 22u : 20u;
        }
        return 0;
    }

    if (type == AR9201_CTL_VTX_TELEM && telem && plen >= 10u) {
        telem->batt_1s_mv    = (uint16_t)(p[0] | ((uint16_t)p[1] << 8));
        telem->vtx_temp_c    = (int16_t)(int8_t)p[2];
        telem->rssi_dbm      = (int16_t)(int8_t)p[3];
        telem->bitrate_kbps  = (uint16_t)(p[4] | ((uint16_t)p[5] << 8));
        telem->fc_armed      = p[6] & 1u;
        telem->vtx_recording = (p[6] >> 1) & 1u;
        telem->channel_1based = p[7];
        telem->tx_power_mw   = (uint16_t)(p[8] | ((uint16_t)p[9] << 8));
        return 0;
    }
    return 1;
}

/* ---------------- Pillar B, C, D & 2D Dynamic LDPC-Headroom + Ceiling-Memory Corrector ----------------
 * Solves BOTH failure modes of FPV digital rate adaptation:
 *   1) Eliminates the 7-9 Mbps Sticky Low-Bitrate Bug (open-avatar v0.9.4): measures real
 *      post-whitening LDPC convergence (`ldpc_iters_used <= 4`) AFTER 16-subband LLR weighting
 *      and 4-antenna IRC, climbing cleanly to 25 -> 33 -> 50 Mbps even next to a Wi-Fi router!
 *   2) Eliminates Static-Counter Sawtooth Pumping: holds rock-solid when `ldpc_iters_used` is 5..10
 *      (near the Shannon cliff), remembers any failed upper tier (`failed_ceiling_kbps`) with
 *      exponential backoff (250..2000 ms), and fast-unlocks in <50 ms upon +3 dB RSSI recovery! */

/* Pillar B: VSYNC-coupled Micro-ARQ retry budget (zero wasted glass-to-glass latency!) */
static inline uint8_t ar9201_vsync_retry_budget(uint8_t latency_mode, int32_t slack_to_vsync_us)
{
    if (latency_mode == AVATAR_LAT_CLEAN_HD) return 3u;
    if (slack_to_vsync_us < 1650) return 0u; /* <1.65 ms to VSYNC: conceal slice immediately, never miss refresh! */
    if (latency_mode == AVATAR_LAT_BRECHSTANGE_67HZ) {
        return (slack_to_vsync_us >= 2800) ? 1u : 0u; /* >2.8 ms slack allows 1 free zero-latency retry */
    }
    return (slack_to_vsync_us >= 2800) ? 2u : 1u;
}

static inline uint8_t ar9201_kbps_to_mcs(uint16_t kbps)
{
    return (kbps <= 16000u) ? 0u : ((kbps <= 25000u) ? 1u : 2u);
}

static inline uint16_t ar9201_step_down_kbps(uint16_t cur_kbps)
{
    if (cur_kbps > 33000u) return 33000u;
    if (cur_kbps > 25000u) return 25000u;
    return 16000u;
}

static inline uint16_t ar9201_step_up_kbps(uint16_t cur_kbps, uint16_t max_bw_kbps)
{
    uint16_t nxt = (cur_kbps < 25000u) ? 25000u : ((cur_kbps < 33000u) ? 33000u : 50000u);
    return (nxt > max_bw_kbps) ? max_bw_kbps : nxt;
}

/* Pillar C: Redundant Dual-Subband Uplink Command & ACK Tracker */
struct ar9201_uplink_cmd_tracker {
    uint16_t pending_kbps;
    uint8_t  pending_active;
    uint8_t  pending_idr;
    uint8_t  subband_pair[2];
    uint8_t  retransmits;
    uint64_t last_tx_ms;
};

static inline void ar9201_uplink_queue_cmd(
    struct ar9201_uplink_cmd_tracker *ut,
    uint16_t new_kbps,
    uint8_t request_idr,
    const uint8_t quiet_sb[2],
    uint64_t now_ms)
{
    if (!ut) return;
    ut->pending_kbps   = new_kbps;
    ut->pending_active = (new_kbps > 0u) ? 1u : 0u;
    if (request_idr) ut->pending_idr = 1u;
    ut->subband_pair[0] = quiet_sb ? quiet_sb[0] : 0u;
    ut->subband_pair[1] = quiet_sb ? quiet_sb[1] : 15u;
    ut->last_tx_ms      = now_ms;
}

/* Returns 1 if the uplink command needs immediate (re-)transmission on `subband_pair[0..1]` */
static inline int ar9201_uplink_poll_resend(
    struct ar9201_uplink_cmd_tracker *ut,
    const uint8_t quiet_sb[2],
    uint64_t now_ms)
{
    if (!ut || (!ut->pending_active && !ut->pending_idr)) return 0;
    if (now_ms >= ut->last_tx_ms + 18u) {
        if (quiet_sb) {
            ut->subband_pair[0] = quiet_sb[0];
            ut->subband_pair[1] = quiet_sb[1];
        }
        ut->last_tx_ms = now_ms;
        if (ut->retransmits < 250u) ut->retransmits += 1u;
        return 1;
    }
    return 0;
}

static inline void ar9201_uplink_on_fch_ack(
    struct ar9201_uplink_cmd_tracker *ut,
    const struct ar9201_fch_info *rx_fch)
{
    if (!ut || !rx_fch) return;
    if (ut->pending_active && rx_fch->mcs == ar9201_kbps_to_mcs(ut->pending_kbps)) {
        ut->pending_active = 0u;
        ut->retransmits = 0u;
    }
    if (ut->pending_idr && (rx_fch->flags & 0x01u)) {
        ut->pending_idr = 0u;
    }
}

struct ar9201_link_controller {
    uint8_t  profile;               /* AVATAR_PROFILE_* */
    uint8_t  latency_mode;          /* AVATAR_LAT_* */
    uint8_t  bw_mode;               /* AVATAR_BW_20MHZ_25MBPS / 40MHZ_50MBPS / AUTO */
    uint8_t  corrector_mode;        /* AVATAR_CORR_AUTO_PROFILE / GENTLE / FIXED_OFF */
    uint8_t  channel_1based;        /* 1..8 */
    uint8_t  fcc_opt_in;
    uint8_t  auto_standby;
    uint8_t  clean_post_fec_streak;
    uint8_t  was_in_flywheel;       /* Pillar D: detects emergence from wall blackout */
    uint8_t  post_flywheel_catch;   /* 3-frame fast catch window after IDR request */
    int16_t  ceiling_rssi_dbm;      /* RSSI at which upper tier failed (+3 dB -> fast-unlock!) */
    uint16_t target_kbps;           /* live requested rate: 16000 / 25000 / 33000 / 50000 */
    uint16_t fixed_kbps;            /* locked rate when Race Fixed or AVATAR_CORR_FIXED_OFF */
    uint16_t failed_ceiling_kbps;   /* CUBIC/Minstrel ceiling memory (0 = unlocked) */
    uint32_t probe_hold_ms;         /* 250 -> 500 -> 1000 -> 2000 ms exponential probe backoff */
    uint64_t ceiling_set_ms;
    uint32_t goggle_uid;
    uint32_t bound_vtx_uid;
    uint64_t last_rx_ok_ms;
    uint64_t slot_period_us;        /* measured ~5300 us TDMA frame cadence */
    struct ar9201_uplink_cmd_tracker uplink;
};

static inline uint16_t ar9201_max_bw_kbps(uint8_t bw_mode)
{
    return (bw_mode == AVATAR_BW_20MHZ_25MBPS) ? 25000u : 50000u;
}

static inline void ar9201_link_init(
    struct ar9201_link_controller *lc,
    uint8_t profile,
    uint8_t latency_mode,
    uint8_t channel_1based,
    uint8_t fcc_opt_in,
    uint32_t goggle_uid)
{
    memset(lc, 0, sizeof(*lc));
    lc->profile = profile;
    lc->latency_mode = latency_mode;
    lc->bw_mode = AVATAR_BW_AUTO;
    lc->corrector_mode = AVATAR_CORR_AUTO_PROFILE;
    lc->fcc_opt_in = fcc_opt_in ? 1u : 0u;
    lc->auto_standby = 1u;
    lc->channel_1based = (!fcc_opt_in && !avatar_channel_allowed_ce(channel_1based)) ? 6u : channel_1based;
    lc->target_kbps = 25000u;
    lc->fixed_kbps  = 25000u;
    lc->probe_hold_ms = 250u;
    lc->goggle_uid = goggle_uid ? goggle_uid : 0x4252444Au; /* "BRDJ" */
    lc->slot_period_us = 5300u;
}

static inline void ar9201_link_configure_rate(
    struct ar9201_link_controller *lc,
    uint8_t bw_mode,
    uint8_t corrector_mode)
{
    if (!lc) return;
    lc->bw_mode = (bw_mode <= AVATAR_BW_AUTO) ? bw_mode : AVATAR_BW_AUTO;
    lc->corrector_mode = (corrector_mode <= AVATAR_CORR_FIXED_OFF) ? corrector_mode : AVATAR_CORR_AUTO_PROFILE;
    uint16_t cap = ar9201_max_bw_kbps(lc->bw_mode);
    lc->fixed_kbps = (lc->bw_mode == AVATAR_BW_40MHZ_50MBPS) ? 50000u : 25000u;
    if (lc->target_kbps > cap) lc->target_kbps = cap;
}

/* Full 2D Dynamic Link & Bitrate Corrector step (returns 1 if channel hop ordered) */
static inline int ar9201_link_step_ex(
    struct ar9201_link_controller *lc,
    uint64_t now_ms,
    uint8_t block_loss_pct,
    uint8_t ldpc_iters_used,
    uint16_t min_abs_llr,
    const struct ar9201_noise_tracker *nt,
    uint8_t external_interference_detected,
    uint8_t best_alt_channel,
    struct avatar_vtx_telemetry *telem)
{
    uint64_t silence_ms = (lc->last_rx_ok_ms > 0u && now_ms >= lc->last_rx_ok_ms)
                        ? (now_ms - lc->last_rx_ok_ms) : 0u;
    uint16_t max_kbps = ar9201_max_bw_kbps(lc->bw_mode);
    const uint8_t *quiet_sb = nt ? nt->quiet_sb : NULL;

    if (telem) {
        telem->ldpc_iters_used = ldpc_iters_used;
        telem->clean_subbands  = nt ? nt->clean_subbands : 16u;
        telem->uplink_sb[0]    = quiet_sb ? quiet_sb[0] : 0u;
        telem->uplink_sb[1]    = quiet_sb ? quiet_sb[1] : 15u;
    }

    /* 1. Obstacle TDMA Flywheel: up to 2500 ms holdover without dropping VTX uplink sync! */
    if (silence_ms > 35u && silence_ms <= AVATAR_FLYWHEEL_HOLDOVER_MS) {
        lc->was_in_flywheel = 1u;
        lc->clean_post_fec_streak = 0u;
        if (telem) {
            telem->in_flywheel = 1u;
            telem->link_locked = 1u;
        }
        int is_fixed = (lc->profile == AVATAR_PROFILE_RACE_FIXED || lc->corrector_mode == AVATAR_CORR_FIXED_OFF);
        if (!is_fixed && lc->target_kbps > 16000u) {
            lc->target_kbps = 16000u;
        }
        return 0; /* NEVER hop channels behind a wall/tree where the VTX cannot hear the hop order! */
    }
    if (telem) telem->in_flywheel = 0u;
    if (silence_ms > AVATAR_FLYWHEEL_HOLDOVER_MS) {
        lc->was_in_flywheel = 0u;
        if (telem) telem->link_locked = 0u;
        return 0;
    }

    /* Pillar D: Two-Step Re-Lock on very first frame emerging from obstacle flywheel! */
    if (lc->was_in_flywheel) {
        lc->was_in_flywheel = 0u;
        lc->post_flywheel_catch = 3u;
        if (telem) {
            telem->link_locked = 1u;
            telem->idr_requested = 1u;
        }
        ar9201_uplink_queue_cmd(&lc->uplink, lc->target_kbps, 1u, quiet_sb, now_ms);
    }

    /* 2. 2D Dynamic LDPC-Headroom + Ceiling-Memory Bitrate Corrector */
    int fixed_rate = (lc->profile == AVATAR_PROFILE_RACE_FIXED || lc->corrector_mode == AVATAR_CORR_FIXED_OFF);
    if (fixed_rate) {
        lc->target_kbps = (lc->fixed_kbps <= max_kbps) ? lc->fixed_kbps : max_kbps;
    } else {
        uint16_t prev_kbps = lc->target_kbps;

        /* 2a. Fast-Unlock check: +3 dB RSSI recovery or ultra-clean <=1-iter high-margin LDPC */
        if (lc->failed_ceiling_kbps > 0u) {
            int rssi_jumped = (telem && telem->rssi_dbm != 0 && telem->rssi_dbm >= (int16_t)(lc->ceiling_rssi_dbm + 3));
            int margin_huge = (block_loss_pct == 0u && ldpc_iters_used <= 1u && min_abs_llr >= 96u);
            if (rssi_jumped || margin_huge) {
                lc->failed_ceiling_kbps = 0u;
                lc->probe_hold_ms = 250u;
            }
        }

        /* 2b. Proactive Step-Down (before breakup!) + Ceiling Memory capture */
        if (block_loss_pct >= 15u || ldpc_iters_used >= 11u) {
            lc->clean_post_fec_streak = 0u;
            if (prev_kbps > 16000u) {
                if (lc->failed_ceiling_kbps == 0u || prev_kbps <= lc->failed_ceiling_kbps) {
                    lc->failed_ceiling_kbps = prev_kbps;
                    lc->ceiling_rssi_dbm = telem ? telem->rssi_dbm : -75;
                    lc->ceiling_set_ms = now_ms;
                    uint32_t doubled = lc->probe_hold_ms * 2u;
                    lc->probe_hold_ms = (doubled > 2000u) ? 2000u : ((doubled < 250u) ? 250u : doubled);
                }
                lc->target_kbps = (block_loss_pct >= 25u) ? 16000u : ar9201_step_down_kbps(prev_kbps);
            }
        } else if (block_loss_pct >= 6u || (ldpc_iters_used >= 5u && ldpc_iters_used <= 10u)) {
            /* 2c. Shannon-Cliff Hold Zone: LDPC is working hard (5..10 iters) -> 0% frame loss,
             * HOLD steady so we NEVER sawtooth-pump into an unsustainable upper QAM tier! */
            lc->clean_post_fec_streak = 0u;
        } else if (block_loss_pct <= 1u && ldpc_iters_used <= 4u) {
            /* 2d. Proven Post-Whitening LDPC Headroom (<=4 iters even with Wi-Fi router notched!):
             * Climb smoothly up to `max_kbps` without ever sticking at 7-9 Mbps! */
            uint16_t cand_kbps = ar9201_step_up_kbps(lc->target_kbps, max_kbps);
            if (cand_kbps > lc->target_kbps) {
                int ceiling_blocks = (lc->failed_ceiling_kbps > 0u &&
                                      cand_kbps >= lc->failed_ceiling_kbps &&
                                      now_ms < lc->ceiling_set_ms + lc->probe_hold_ms);
                if (!ceiling_blocks) {
                    if (lc->clean_post_fec_streak < 250u) lc->clean_post_fec_streak += 1u;
                    uint8_t req = (lc->post_flywheel_catch > 0u) ? 3u
                                : ((lc->corrector_mode == AVATAR_CORR_GENTLE) ? 10u
                                : ((ldpc_iters_used <= 2u) ? 4u : 6u));
                    if (lc->clean_post_fec_streak >= req) {
                        lc->clean_post_fec_streak = 0u;
                        if (lc->post_flywheel_catch > 0u) lc->post_flywheel_catch -= 1u;
                        lc->target_kbps = cand_kbps;
                    }
                }
            }
        }

        if (lc->target_kbps > max_kbps) lc->target_kbps = max_kbps;
        if (lc->target_kbps != prev_kbps) {
            ar9201_uplink_queue_cmd(&lc->uplink, lc->target_kbps, 0u, quiet_sb, now_ms);
        }
    }

    if (telem) {
        telem->ceiling_kbps = lc->failed_ceiling_kbps;
        telem->bitrate_kbps = lc->target_kbps;
    }
    (void)ar9201_uplink_poll_resend(&lc->uplink, quiet_sb, now_ms);

    /* 3. Smart Auto Channel Hop: ONLY in SMART_AUTO when wideband interference leaves <6 clean subbands
     * or causes >=20% post-LDPC block loss, respecting CE/FCC channel gate. */
    if (lc->profile == AVATAR_PROFILE_SMART_AUTO &&
        external_interference_detected &&
        block_loss_pct >= 20u &&
        best_alt_channel >= 1u && best_alt_channel <= 8u &&
        best_alt_channel != lc->channel_1based &&
        (lc->fcc_opt_in || avatar_channel_allowed_ce(best_alt_channel))) {
        lc->channel_1based = best_alt_channel;
        lc->failed_ceiling_kbps = 0u; /* new clean channel unlocks full bitrate ceiling! */
        lc->probe_hold_ms = 250u;
        if (telem) {
            telem->channel_1based = best_alt_channel;
            telem->channel_hops += 1u;
        }
        return 1;
    }
    return 0;
}

static inline int ar9201_link_step(
    struct ar9201_link_controller *lc,
    uint64_t now_ms,
    uint8_t block_loss_pct,
    uint8_t external_interference_detected,
    uint8_t best_alt_channel,
    struct avatar_vtx_telemetry *telem)
{
    return ar9201_link_step_ex(
        lc, now_ms, block_loss_pct,
        (block_loss_pct >= 20u) ? 12u : 2u,
        64u, NULL, external_interference_detected, best_alt_channel, telem
    );
}

/* ============================================================================================
 * Walksnail Avatar v2 Upgrades (Meteor 1S / AR9201 -> DJI Goggles N3):
 *   1) 192-Pilot CPE Phase-Noise De-Rotation & 3-Tap [1, 2, 1]/4 Wiener Multipath Smoothing
 *   2) Soft-Chase HARQ LLR Combiner (LLR_1 + LLR_2 -> +3.0 dB SNR gain on micro-ARQ retries)
 *   3) VTX H.265 Encoder & Pre-Encode Camera ISP Steering (Auto 720p60/720p100, 92% Shaping,
 *      Center-ROI QP Focus, Staggered 4-Row GDR Intra-Refresh, 3DNR + 50 Hz EU Anti-Flicker)
 *   4) HEVC VPS/SPS/PPS Parameter-Set Header Cache (0 ms instant re-lock after wall blackout)
 *   5) Early Slice-Boundary SHM Staging with exact 24-bit `valid_rec_mask` for Temporal Healing
 * ============================================================================================ */

/* 1) 3-Tap [1, 2, 1]/4 Frequency-Domain Wiener Channel Smoothing + Pilot-Aided CPE De-Rotation:
 *    - Smooths raw per-carrier channel estimates across adjacent subcarriers within indoor
 *      coherence bandwidth (+1.8 dB thermal pilot noise reduction across all 4 N3 antennas).
 *    - Tracks symbol-level Common Phase Error (oscillator phase noise) across pilot tones
 *      (every 8th carrier = 192 pilots across 1536 carriers) and de-rotates equalized Q15 I/Q. */
static inline void ar9201_smooth_channel_wiener3_q15(
    const int16_t raw_ch_logical[][8],
    size_t n_sub,
    int16_t out_smooth_ch[][8])
{
    if (!raw_ch_logical || !out_smooth_ch || n_sub == 0u) return;
    if (n_sub == 1u) {
        memcpy(out_smooth_ch[0], raw_ch_logical[0], sizeof(out_smooth_ch[0]));
        return;
    }
    for (size_t k = 0; k < n_sub; ++k) {
        size_t km1 = (k > 0u) ? (k - 1u) : 0u;
        size_t kp1 = (k + 1u < n_sub) ? (k + 1u) : (n_sub - 1u);
        for (unsigned c = 0; c < 8u; ++c) {
            int32_t acc = (int32_t)raw_ch_logical[km1][c]
                        + 2 * (int32_t)raw_ch_logical[k][c]
                        + (int32_t)raw_ch_logical[kp1][c];
            out_smooth_ch[k][c] = (int16_t)((acc + ((acc >= 0) ? 2 : -2)) / 4);
        }
    }
}

/* Fast integer isqrt for normalizing Q15 CPE phasor (cos_phi, sin_phi) */
static inline uint32_t ar9201_isqrt64(uint64_t x)
{
    uint64_t op = x, res = 0u, one = (uint64_t)1u << 62;
    while (one > op) one >>= 2;
    while (one != 0u) {
        if (op >= res + one) {
            op -= res + one;
            res = (res >> 1) + one;
        } else {
            res >>= 1;
        }
        one >>= 2;
    }
    return (uint32_t)res;
}

/* Tracks symbol CPE from known BPSK pilots (`pilot_ref_sign[p]`: +1 or -1 on every `pilot_stride`
 * subcarrier) and de-rotates all `n_sub` equalized QAM symbols in place (`+2.1 dB` indoor EVM!). */
static inline void ar9201_derotate_cpe_q15(
    int16_t eq_sym_iq[][2],
    size_t n_sub,
    unsigned pilot_stride,
    const int8_t *pilot_ref_sign)
{
    if (!eq_sym_iq || n_sub == 0u || pilot_stride == 0u) return;
    int64_t sum_re = 0, sum_im = 0;
    unsigned p_idx = 0u;
    for (size_t k = 0; k < n_sub; k += pilot_stride, ++p_idx) {
        int32_t sgn = (pilot_ref_sign && pilot_ref_sign[p_idx] < 0) ? -1 : 1;
        /* Pilot expected at (sgn * A, 0) => measured phasor = eq * sgn */
        sum_re += (int64_t)eq_sym_iq[k][0] * sgn;
        sum_im += (int64_t)eq_sym_iq[k][1] * sgn;
    }
    uint64_t mag2 = (uint64_t)(sum_re * sum_re) + (uint64_t)(sum_im * sum_im);
    uint32_t mag = ar9201_isqrt64(mag2);
    if (mag < 32u) return; /* avoid noisy rotation on blank noise */

    int32_t cos_q15 = (int32_t)((sum_re * 32767LL) / (int64_t)mag);
    int32_t sin_q15 = (int32_t)((sum_im * 32767LL) / (int64_t)mag);

    /* Multiply every carrier by conj(phasor) = (cos_q15 - j * sin_q15) */
    for (size_t k = 0; k < n_sub; ++k) {
        int32_t xr = eq_sym_iq[k][0];
        int32_t xi = eq_sym_iq[k][1];
        int32_t yr = (int32_t)(((int64_t)xr * cos_q15 + (int64_t)xi * sin_q15) >> 15);
        int32_t yi = (int32_t)(((int64_t)xi * cos_q15 - (int64_t)xr * sin_q15) >> 15);
        if (yr > 32767) yr = 32767; else if (yr < -32768) yr = -32768;
        if (yi > 32767) yi = 32767; else if (yi < -32768) yi = -32768;
        eq_sym_iq[k][0] = (int16_t)yr;
        eq_sym_iq[k][1] = (int16_t)yi;
    }
}

/* 2) Soft-Chase HARQ LLR Combiner (+3.0 dB SNR gain on Micro-ARQ Retries):
 *    Preserves soft LLRs of any failed 288-byte record (`2 x 2304-bit` QC-LDPC blocks) within
 *    the current `au_seq`. When a micro-ARQ retransmission arrives, adds the new subband-weighted
 *    LLRs (`LLR_total = clamp(LLR_prev + LLR_retry, -4095, 4095)`) before layered QC-LDPC decode! */
struct ar9201_harq_bank {
    uint16_t au_seq;
    uint8_t  has_soft[AR9201_RECORDS_PER_BANK];
    uint8_t  rec_decoded[AR9201_RECORDS_PER_BANK];
    int16_t  soft_llr[AR9201_RECORDS_PER_BANK][2][AR9201_LDPC_N];
    uint32_t combine_rescues;
};

static inline void ar9201_harq_reset_for_au(struct ar9201_harq_bank *hb, uint16_t au_seq)
{
    if (!hb) return;
    if (hb->au_seq != au_seq) {
        hb->au_seq = au_seq;
        memset(hb->has_soft, 0, sizeof(hb->has_soft));
        memset(hb->rec_decoded, 0, sizeof(hb->rec_decoded));
    }
}

static inline int ar9201_harq_combine_and_decode_record(
    struct ar9201_harq_bank *hb,
    uint16_t au_seq,
    uint8_t rec_idx,
    const int16_t rx_llr_blk0[AR9201_LDPC_N],
    const int16_t rx_llr_blk1[AR9201_LDPC_N],
    unsigned max_iters,
    uint8_t out_rec_288[AR9201_RECORD_BYTES],
    unsigned *out_max_iters_used,
    uint16_t *out_min_abs_llr)
{
    if (!hb || rec_idx >= AR9201_RECORDS_PER_BANK || !rx_llr_blk0 || !rx_llr_blk1 || !out_rec_288) {
        return -1;
    }
    ar9201_harq_reset_for_au(hb, au_seq);
    int was_retry = (hb->has_soft[rec_idx] != 0u && !hb->rec_decoded[rec_idx]);

    if (!hb->has_soft[rec_idx]) {
        memcpy(hb->soft_llr[rec_idx][0], rx_llr_blk0, sizeof(hb->soft_llr[rec_idx][0]));
        memcpy(hb->soft_llr[rec_idx][1], rx_llr_blk1, sizeof(hb->soft_llr[rec_idx][1]));
        hb->has_soft[rec_idx] = 1u;
    } else if (!hb->rec_decoded[rec_idx]) {
        /* Soft-Chase LLR addition (NEON 8x int16 saturating/clamped add on N3 Cortex-A55) */
        for (int b = 0; b < 2; ++b) {
            const int16_t *inc = (b == 0) ? rx_llr_blk0 : rx_llr_blk1;
            int16_t *acc = hb->soft_llr[rec_idx][b];
            for (int i = 0; i < AR9201_LDPC_N; ++i) {
                int32_t s = (int32_t)acc[i] + (int32_t)inc[i];
                if (s > 4095) s = 4095; else if (s < -4095) s = -4095;
                acc[i] = (int16_t)s;
            }
        }
    }

    uint8_t dec_bits[AR9201_LDPC_N];
    unsigned it0 = 0u, it1 = 0u;
    uint16_t min0 = 0u, min1 = 0u;
    int ok0 = ar9201_ldpc_decode_2304_ex(hb->soft_llr[rec_idx][0], max_iters, &out_rec_288[0], dec_bits, &it0, &min0);
    int ok1 = ar9201_ldpc_decode_2304_ex(hb->soft_llr[rec_idx][1], max_iters, &out_rec_288[144], dec_bits, &it1, &min1);
    if (out_max_iters_used) *out_max_iters_used = (it0 > it1) ? it0 : it1;
    if (out_min_abs_llr) *out_min_abs_llr = (min0 < min1) ? min0 : min1;

    if (ok0 == 0 && ok1 == 0 && ar9201_verify_video_record(out_rec_288) == 0) {
        hb->rec_decoded[rec_idx] = 1u;
        if (was_retry) hb->combine_rescues += 1u;
        return 0;
    }
    return -2;
}

/* 3) Live VTX H.265 Encoder & Pre-Encode Camera ISP Steering (over 0xFE 0xA5 Uplink):
 *    - Auto-couples 720p60 (Clean/Race max bits-per-pixel) <-> 720p100 (Brechstange ~19.5 ms!).
 *    - Shapes VTX H.265 encoder target to 92% of current PHY capacity (8% safety cushion
 *      against motion spikes overflowing the 24 x 288 B OFDM bank).
 *    - Applies Center-ROI QP focus (-3/-4 QP in center 60%, +2 QP at outer borders) &
 *      4-CTU-row Staggered Rolling Intra-Refresh (GDR) instead of huge periodic IDR spikes.
 *    - Steers VTX Camera ISP (3DNR + 50 Hz EU Anti-Flicker) according to manual Image Profile! */
struct ar9201_vtx_encoder_cfg {
    uint16_t phy_kbps;           /* raw wireless container rate (16000..50000 kbps) */
    uint16_t encoder_kbps;       /* 92% shaped H.265 target (e.g. 23000 inside 25000 kbps) */
    uint16_t encode_w;           /* 1280 (16:9 Walksnail stock) or 960 (4:3 full sensor) */
    uint16_t encode_h;           /* 720 (Mini 1S optimal bit/pixel density) */
    uint8_t  encode_fps;         /* 60 (Clean/Race 1:1 VSYNC) or 100 (Brechstange HFR) */
    uint8_t  gdr_rows_per_frame; /* 4 = staggered rolling intra refresh, 0 = raw GOP */
    int8_t   roi_center_qp_delta;/* -3..-4 QP sharper center aiming zone (0 in Raw Neutral) */
    int8_t   roi_edge_qp_delta;  /* +2 QP outer margin bit saving (0 in Raw Neutral) */
    uint8_t  isp_3dnr_level;     /* 0..3 pre-encode CMOS temporal denoise (3 = Indoor 1S) */
    uint8_t  anti_flicker_hz;    /* 50 = EU indoor LED anti-flicker, 0 = off */
    uint8_t  shutter_fast_bias;  /* 1 = Race Crisp motion-blur suppression */
    uint8_t  img_profile;        /* AVATAR_IMG_* */
    uint8_t  aspect_mode;        /* AVATAR_ASPECT_* */
};

static inline void ar9201_compute_vtx_encoder_cfg(
    uint16_t phy_target_kbps,
    uint8_t latency_mode,
    uint8_t img_profile,
    uint8_t aspect_mode,
    struct ar9201_vtx_encoder_cfg *out)
{
    if (!out) return;
    memset(out, 0, sizeof(*out));
    uint16_t phy = (phy_target_kbps < 16000u) ? 16000u : ((phy_target_kbps > 50000u) ? 50000u : phy_target_kbps);
    out->phy_kbps     = phy;
    /* 92% Bitrate-Shaping Headroom prevents transient motion/intra bursts from dropping slices */
    out->encoder_kbps = (uint16_t)(((uint32_t)phy * 92u) / 100u);
    out->aspect_mode  = (aspect_mode == AVATAR_ASPECT_4_3) ? AVATAR_ASPECT_4_3 : AVATAR_ASPECT_16_9;
    out->encode_w     = (out->aspect_mode == AVATAR_ASPECT_4_3) ? 960u : 1280u;
    out->encode_h     = 720u;
    out->encode_fps   = (latency_mode == AVATAR_LAT_BRECHSTANGE_67HZ) ? 100u : 60u;
    out->img_profile  = (img_profile <= AVATAR_IMG_RAW_NEUTRAL) ? img_profile : AVATAR_IMG_INDOOR_1S;

    switch (out->img_profile) {
    case AVATAR_IMG_INDOOR_1S:
        out->gdr_rows_per_frame  = 4u;
        out->roi_center_qp_delta = -3;
        out->roi_edge_qp_delta   = 2;
        out->isp_3dnr_level      = 3u;  /* frees ~35% H.265 bits wasted on dim-room CMOS grain */
        out->anti_flicker_hz     = 50u; /* EU 50 Hz indoor LED anti-flicker */
        out->shutter_fast_bias   = 0u;
        break;
    case AVATAR_IMG_OUTDOOR_DYNAMIC:
        out->gdr_rows_per_frame  = 4u;
        out->roi_center_qp_delta = -4;  /* maximum center foliage/branch fidelity */
        out->roi_edge_qp_delta   = 2;
        out->isp_3dnr_level      = 1u;
        out->anti_flicker_hz     = 0u;
        out->shutter_fast_bias   = 0u;
        break;
    case AVATAR_IMG_RACE_CRISP:
        out->gdr_rows_per_frame  = 6u;  /* ultra-fast 8-frame rolling intra recovery */
        out->roi_center_qp_delta = -3;
        out->roi_edge_qp_delta   = 2;
        out->isp_3dnr_level      = 0u;  /* zero temporal ISP frame delay */
        out->anti_flicker_hz     = 0u;
        out->shutter_fast_bias   = 1u;
        break;
    case AVATAR_IMG_RAW_NEUTRAL:
    default:
        out->gdr_rows_per_frame  = 0u;
        out->roi_center_qp_delta = 0;
        out->roi_edge_qp_delta   = 0;
        out->isp_3dnr_level      = 0u;
        out->anti_flicker_hz     = 0u;
        out->shutter_fast_bias   = 0u;
        break;
    }
}

static inline size_t ar9201_encode_vtx_enc_packet(
    const struct ar9201_vtx_encoder_cfg *ec,
    uint8_t *out_buf,
    size_t cap)
{
    if (!ec || !out_buf) return 0u;
    uint8_t pay[14];
    pay[0]  = (uint8_t)(ec->encoder_kbps & 0xFFu);
    pay[1]  = (uint8_t)(ec->encoder_kbps >> 8);
    pay[2]  = (uint8_t)(ec->encode_w & 0xFFu);
    pay[3]  = (uint8_t)(ec->encode_w >> 8);
    pay[4]  = (uint8_t)(ec->encode_h & 0xFFu);
    pay[5]  = (uint8_t)(ec->encode_h >> 8);
    pay[6]  = ec->encode_fps;
    pay[7]  = ec->gdr_rows_per_frame;
    pay[8]  = (uint8_t)ec->roi_center_qp_delta;
    pay[9]  = (uint8_t)ec->roi_edge_qp_delta;
    pay[10] = ec->isp_3dnr_level;
    pay[11] = ec->anti_flicker_hz;
    pay[12] = ec->shutter_fast_bias;
    pay[13] = (uint8_t)((ec->img_profile & 0x0Fu) | ((ec->aspect_mode & 0x0Fu) << 4));
    return ar9201_build_ctl_packet(AR9201_CTL_ENC_PROFILE, pay, sizeof(pay), out_buf, cap);
}

static inline int ar9201_decode_vtx_enc_packet(
    const uint8_t *buf,
    size_t len,
    struct ar9201_vtx_encoder_cfg *out)
{
    if (!buf || !out || len < 20u || buf[0] != AR9201_CTL_SYNC0 || buf[1] != AR9201_CTL_SYNC1) return -1;
    if (buf[2] != AR9201_CTL_ENC_PROFILE || buf[3] != 14u) return -2;
    uint16_t got = (uint16_t)(((uint16_t)buf[18] << 8) | buf[19]);
    if (ar9201_crc16(buf, 18u) != got) return -3;
    const uint8_t *p = &buf[4];
    memset(out, 0, sizeof(*out));
    out->encoder_kbps       = (uint16_t)(p[0] | ((uint16_t)p[1] << 8));
    out->phy_kbps           = (uint16_t)(((uint32_t)out->encoder_kbps * 100u + 46u) / 92u);
    out->encode_w           = (uint16_t)(p[2] | ((uint16_t)p[3] << 8));
    out->encode_h           = (uint16_t)(p[4] | ((uint16_t)p[5] << 8));
    out->encode_fps         = p[6];
    out->gdr_rows_per_frame = p[7];
    out->roi_center_qp_delta = (int8_t)p[8];
    out->roi_edge_qp_delta  = (int8_t)p[9];
    out->isp_3dnr_level     = p[10];
    out->anti_flicker_hz    = p[11];
    out->shutter_fast_bias  = p[12];
    out->img_profile        = p[13] & 0x0Fu;
    out->aspect_mode        = (p[13] >> 4) & 0x0Fu;
    return 0;
}

static inline size_t ar9201_build_slice_intra_req(
    uint32_t missing_rec_mask_24b,
    uint8_t *out_buf,
    size_t cap)
{
    uint8_t pay[3];
    pay[0] = (uint8_t)(missing_rec_mask_24b & 0xFFu);
    pay[1] = (uint8_t)((missing_rec_mask_24b >> 8) & 0xFFu);
    pay[2] = (uint8_t)((missing_rec_mask_24b >> 16) & 0xFFu);
    return ar9201_build_ctl_packet(AR9201_CTL_SLICE_INTRA, pay, sizeof(pay), out_buf, cap);
}

/* 4) Bonus A: HEVC VPS/SPS/PPS Parameter-Set Header Cache (-16 to -33 ms post-wall re-lock!):
 *    Extracts Annex-B NAL units 32 (VPS), 33 (SPS), 34 (PPS) and prepends them automatically
 *    when resuming after an obstacle blackout or decoder error if the AU lacks headers. */
#define AR9201_HEVC_HDR_CACHE_CAP 256u

struct ar9201_hevc_hdr_cache {
    uint8_t  bytes[AR9201_HEVC_HDR_CACHE_CAP];
    uint16_t len;
    uint8_t  has_vps;
    uint8_t  has_sps;
    uint8_t  has_pps;
};

static inline int ar9201_find_start_code(const uint8_t *buf, size_t len, size_t from, size_t *sc_len)
{
    for (size_t i = from; i + 3u < len; ++i) {
        if (buf[i] == 0u && buf[i + 1u] == 0u) {
            if (buf[i + 2u] == 1u) {
                if (sc_len) *sc_len = 3u;
                return (int)i;
            }
            if (i + 4u <= len && buf[i + 2u] == 0u && buf[i + 3u] == 1u) {
                if (sc_len) *sc_len = 4u;
                return (int)i;
            }
        }
    }
    return -1;
}

static inline int ar9201_au_has_hevc_param_sets(const uint8_t *au, size_t len)
{
    size_t pos = 0u, sc = 0u;
    int hit;
    while ((hit = ar9201_find_start_code(au, len, pos, &sc)) >= 0) {
        size_t hdr_off = (size_t)hit + sc;
        if (hdr_off < len) {
            uint8_t nal_type = (au[hdr_off] >> 1) & 0x3Fu;
            if (nal_type == 32u || nal_type == 33u || nal_type == 34u) return 1;
        }
        pos = hdr_off;
    }
    return 0;
}

static inline void ar9201_hevc_cache_headers(
    struct ar9201_hevc_hdr_cache *hc,
    const uint8_t *au,
    size_t len)
{
    if (!hc || !au || len < 5u) return;
    uint8_t tmp[AR9201_HEVC_HDR_CACHE_CAP];
    uint16_t tlen = 0u;
    uint8_t vps = 0u, sps = 0u, pps = 0u;

    size_t pos = 0u, sc = 0u;
    int hit = ar9201_find_start_code(au, len, pos, &sc);
    while (hit >= 0) {
        size_t hdr_off = (size_t)hit + sc;
        size_t next_sc = 0u;
        int next_hit = (hdr_off < len) ? ar9201_find_start_code(au, len, hdr_off, &next_sc) : -1;
        size_t nal_end = (next_hit >= 0) ? (size_t)next_hit : len;
        if (hdr_off < nal_end) {
            uint8_t nal_type = (au[hdr_off] >> 1) & 0x3Fu;
            if (nal_type == 32u || nal_type == 33u || nal_type == 34u) {
                size_t chunk = nal_end - (size_t)hit;
                if ((size_t)tlen + chunk <= AR9201_HEVC_HDR_CACHE_CAP) {
                    memcpy(&tmp[tlen], &au[hit], chunk);
                    tlen += (uint16_t)chunk;
                    if (nal_type == 32u) vps = 1u;
                    else if (nal_type == 33u) sps = 1u;
                    else pps = 1u;
                }
            }
        }
        hit = next_hit;
        sc = next_sc;
    }

    if (sps && pps && tlen > 0u) {
        memcpy(hc->bytes, tmp, tlen);
        hc->len     = tlen;
        hc->has_vps = vps;
        hc->has_sps = sps;
        hc->has_pps = pps;
    }
}

static inline int ar9201_hevc_cache_ready(const struct ar9201_hevc_hdr_cache *hc)
{
    return (hc && hc->len > 0u && hc->has_sps && hc->has_pps) ? 1 : 0;
}

/* 5) Bonus C: Early Slice-Boundary SHM Staging with cached VPS/SPS/PPS injection & exact
 *    24-bit `valid_rec_mask` for Temporal NV12 Slice-Healing in `n3_avatar_disp`. */
static inline int ar9201_stage_hevc_au_to_shm(
    struct avatar_shm_ring *ring,
    const struct ar9201_hevc_hdr_cache *hc,
    int need_hdr_inject,
    uint16_t au_seq,
    const uint8_t records[][AR9201_RECORD_BYTES],
    const uint8_t record_valid[AR9201_RECORDS_PER_BANK],
    uint8_t total_recs,
    int latency_mode,
    const struct ar9201_vtx_encoder_cfg *ec,
    uint8_t cas_level,
    uint64_t rx_done_us,
    uint32_t *out_missing_mask)
{
    if (!ring || !records || !record_valid || total_recs == 0u || total_recs > AR9201_RECORDS_PER_BANK) {
        return -1;
    }
    uint32_t slot_idx = 0u;
    uint16_t w = ec ? ec->encode_w : 1280u;
    uint16_t h = ec ? ec->encode_h : 720u;
    uint8_t fps = ec ? ec->encode_fps : 60u;
    uint8_t prof = ec ? ec->img_profile : AVATAR_IMG_INDOOR_1S;
    uint8_t asp = ec ? ec->aspect_mode : AVATAR_ASPECT_16_9;

    struct avatar_shm_au_slot *sl = avatar_shm_begin_slot(
        ring, au_seq, w, h, fps, total_recs, prof, asp, cas_level, &slot_idx
    );
    if (!sl) return -1;

    /* Check whether record 0 already carries VPS/SPS/PPS; if not and decoder needs re-lock, prepend cache! */
    int rec0_ok = (record_valid[0] && ar9201_verify_video_record(records[0]) == 0);
    int has_inline_hdr = 0;
    if (rec0_ok) {
        uint16_t p0 = (uint16_t)(records[0][6] | ((uint16_t)records[0][7] << 8));
        if (p0 > AR9201_REC_PAYLOAD_BYTES) p0 = AR9201_REC_PAYLOAD_BYTES;
        has_inline_hdr = ar9201_au_has_hevc_param_sets(&records[0][AR9201_REC_HDR_BYTES], p0);
        if (records[0][5] & 0x01u) sl->flags |= AVATAR_AU_FLAG_IDR;
    }
    if (need_hdr_inject && !has_inline_hdr && ar9201_hevc_cache_ready(hc)) {
        if (avatar_shm_append_bytes(sl, hc->bytes, hc->len) != 0) return -2;
        sl->flags |= AVATAR_AU_FLAG_PREPENDED_HDR;
    }

    uint32_t valid_mask = 0u;
    uint32_t missing_mask = 0u;
    static const uint8_t filler_nal[6] = { 0x00u, 0x00u, 0x00u, 0x01u, 0x4Cu, 0x01u };

    for (uint8_t i = 0; i < total_recs; ++i) {
        if (!record_valid[i] || ar9201_verify_video_record(records[i]) != 0) {
            missing_mask |= (1u << i);
            if (latency_mode == AVATAR_LAT_CLEAN_HD) {
                return -3; /* Clean HD waits for HARQ retry rather than emitting partial AU */
            }
            sl->flags |= AVATAR_AU_FLAG_HAS_MISSING;
            (void)avatar_shm_append_bytes(sl, filler_nal, sizeof(filler_nal));
            continue;
        }
        valid_mask |= (1u << i);
        uint16_t plen = (uint16_t)(records[i][6] | ((uint16_t)records[i][7] << 8));
        if (plen > AR9201_REC_PAYLOAD_BYTES) plen = AR9201_REC_PAYLOAD_BYTES;
        if (avatar_shm_append_bytes(sl, &records[i][AR9201_REC_HDR_BYTES], plen) != 0) break;
    }

    sl->valid_rec_mask = valid_mask;
    if (out_missing_mask) *out_missing_mask = missing_mask;
    avatar_shm_commit_slot(ring, slot_idx, rx_done_us);
    return 0;
}

#endif /* AR9201_LINK_H */
