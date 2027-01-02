/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * s2_avatar_trx_ctl.h — Clean-room Walksnail Avatar (AR9201 / AR8030) Sparrow2 TRX
 * protocol, N3 dual-RFIC antenna alignment & regulatory/thermal safety gates.
 *
 * Strictly isolated from receive-only Analog (which permanently blocks TXDFE in s2_ap_hook.c).
 * TXDFE (0x52080000..0x5209ffff) is gated open ONLY in explicit Walksnail Avatar sessions
 * on verified DJI Goggles N3 (e3t_zv300, fw 01.00.0900) with:
 *   1. Hard CE 25 mW default (fcc_opt_in == 0 -> max 25 mW, 4 CE channels 5735..5839 MHz)
 *   2. Disarmed Pit/Auto-Standby low-power hold (protects Meteor 1S Mini VTX on the bench!)
 *   3. Continuous Sparrow2 die + VTX telemetry thermal monitoring
 *   4. Deterministic N3 inverted SPI0/SPI1 4-antenna path alignment (SPI0=Ant 2,3; SPI1=Ant 0,1)
 */
#ifndef S2_AVATAR_TRX_CTL_H
#define S2_AVATAR_TRX_CTL_H

#include <stdint.h>

#define AVATAR_MAGIC               0x52545641u /* "AVTR" little-endian */
#define AVATAR_SHM_PATH            "/data/local/tmp/odji/avatar.status"
#define AVATAR_RING_SHM_PATH       "/data/local/tmp/odji/avatar-shm.bin"
#define AVATAR_CONF_PATH           "/data/dji/analog/avatar.conf"
#define AVATAR_BINDS_PATH          "/data/dji/analog/avatar_binds.conf"
#define AVATAR_TRIGGER_MODE_FILE   "/data/local/tmp/odji/avatar-on"

/* Verified Walksnail Avatar 5.8 GHz center frequencies (MHz) */
#define AVATAR_NUM_CHANNELS        8u
static const uint16_t AVATAR_CH_FREQ_MHZ[AVATAR_NUM_CHANNELS] = {
    5660u, /* CH 1 (FCC only) */
    5695u, /* CH 2 (FCC only) */
    5735u, /* CH 3 (CE + FCC) */
    5770u, /* CH 4 (CE + FCC) */
    5805u, /* CH 5 (CE + FCC — protected by LK_QUICK_DC_OFF 0x710152c8 on N3!) */
    5839u, /* CH 6 (CE + FCC — primary Walksnail bind/calling channel) */
    5878u, /* CH 7 (FCC only) */
    5914u  /* CH 8 (FCC only) */
};

static inline int avatar_channel_allowed_ce(unsigned ch_1based)
{
    return ch_1based >= 3u && ch_1based <= 6u;
}

/* Bandwidth & antenna modes (tailored for Avatar HD Mini 1S 1T-SISO & Moonlight/V2 2T-MIMO) */
enum avatar_bw_mode {
    AVATAR_BW_20MHZ_25MBPS = 0, /* 22.4 MS/s 2048-FFT on N3 30.72 MS/s RXDFE — max Whoop penetration */
    AVATAR_BW_40MHZ_50MBPS = 1, /* 44.8 MS/s 4096-FFT on N3 61.44 MS/s Wideband — max HD sharpness */
    AVATAR_BW_AUTO         = 2
};

enum avatar_tx_streams {
    AVATAR_VTX_1T_SISO     = 1, /* Avatar HD Mini 1S / Lite / Nano (1x4 SIMO MRC: +6 dB gain on N3!) */
    AVATAR_VTX_2T_ALAMOUTI = 2  /* Avatar Moonlight / V2 Dual-Antenna / GT (2x4 Space-Time MRC) */
};

/* Flight profiles chosen in design review */
enum avatar_flight_profile {
    AVATAR_PROFILE_WHOOP_INDOOR = 0, /* Fixed channel + fast Auto-Bitrate + 2.5s TDMA Obstacle Flywheel */
    AVATAR_PROFILE_SMART_AUTO   = 1, /* 140 Hz interference eval + 10-50 ms live hop + Auto-Bitrate */
    AVATAR_PROFILE_RACE_FIXED   = 2  /* Fixed channel + fixed bitrate for multi-pilot race heats */
};

/* Latency modes (matching our O4 Race Boost & Analog CRT Brechstange philosophy) */
enum avatar_latency_mode {
    AVATAR_LAT_CLEAN_HD         = 0, /* Full ARQ window (~8 ms) for artifact-free HD cruising */
    AVATAR_LAT_RACE_60HZ        = 1, /* Capped 2-retry micro-ARQ + HEVC slice repair + 60.00 Hz VSYNC lock (~26 ms) */
    AVATAR_LAT_BRECHSTANGE_67HZ = 2  /* Zero-stall 1-retry + strip repair + 66.88 Hz N3 LCD phase lock (~25 ms) */
};

/* 2D Dynamic Bitrate Corrector modes (LDPC-Headroom + CUBIC Ceiling-Memory) */
enum avatar_corrector_mode {
    AVATAR_CORR_AUTO_PROFILE = 0, /* Recommended: Dynamic 2D in Whoop/Smart, locked in Race Fixed */
    AVATAR_CORR_GENTLE       = 1, /* Conservative step-up & longer ceiling hold */
    AVATAR_CORR_FIXED_OFF    = 2  /* Dynamic corrector disabled (100% fixed target bitrate) */
};

/* Manual Image & VTX-Encoder Profiles (selectable in Settings > Walksnail Avatar, 5D-Stick & PC UI) */
enum avatar_image_profile {
    AVATAR_IMG_INDOOR_1S       = 0, /* High VTX 3DNR + 50Hz EU Anti-Flicker + Shadow-Lift + Luma-CAS 2 */
    AVATAR_IMG_OUTDOOR_DYNAMIC = 1, /* Light VTX 3DNR + Center-ROI Foliage Detail + BT.709 + Luma-CAS 2 */
    AVATAR_IMG_RACE_CRISP      = 2, /* Zero ISP lag + fast shutter bias + Luma-CAS 3 edge peaking */
    AVATAR_IMG_RAW_NEUTRAL     = 3  /* Untouched VTX ISP, 0 post-sharpening, 0 shadow lift (1:1 raw) */
};

/* Stock Walksnail Field-of-View / Aspect Ratio modes */
enum avatar_aspect_mode {
    AVATAR_ASPECT_16_9 = 0, /* Stock Walksnail 16:9 (1280x720 -> 1920x1080 exact 1.5x NEON upscale) */
    AVATAR_ASPECT_4_3  = 1  /* Full Nano V3 4:3 sensor (960x720 -> 1440x1080 centered, 240px pillars) */
};

/* Manual NEON Luma-CAS Sharpness override (0 = follow active Image Profile) */
enum avatar_sharpness_mode {
    AVATAR_SHARP_AUTO  = 0, /* Auto by profile: Indoor=2, Outdoor=2, Race=3, Raw=0 */
    AVATAR_SHARP_OFF   = 1, /* Level 0 (off) */
    AVATAR_SHARP_SOFT  = 2, /* Level 1 (gentle micro-contrast) */
    AVATAR_SHARP_CRISP = 3, /* Level 2 (recommended 720p->1080p clarity) */
    AVATAR_SHARP_MAX   = 4  /* Level 3 (maximum gate/twig edge peaking) */
};

static inline uint8_t avatar_resolve_cas_level(uint8_t img_profile, uint8_t sharp_mode)
{
    if (sharp_mode >= AVATAR_SHARP_OFF && sharp_mode <= AVATAR_SHARP_MAX) {
        return (uint8_t)(sharp_mode - 1u);
    }
    if (img_profile == AVATAR_IMG_RAW_NEUTRAL) return 0u;
    if (img_profile == AVATAR_IMG_RACE_CRISP) return 3u;
    return 2u; /* Indoor Low-Light 1S & Outdoor Dynamic default to Crisp Level 2 */
}

/* Regulatory & bench thermal limits */
#define AVATAR_CE_MAX_MW           25u
#define AVATAR_STANDBY_PIT_MW      10u
#define AVATAR_FCC_MAX_MW          1200u
#define AVATAR_S2_TEMP_WARN_C      72
#define AVATAR_S2_TEMP_CRIT_C      82
#define AVATAR_VTX_1S_WARN_C       80  /* Meteor 1S Mini VTX bench warning threshold */
#define AVATAR_VTX_1S_CRIT_C       92  /* Meteor 1S Mini VTX critical land/fan warning */
#define AVATAR_FLYWHEEL_HOLDOVER_MS 2500u /* 2.5 s obstacle TDMA uplink flywheel (beats open-avatar 1.0 s drop!) */

/* N3 (zv300) Dual-RFIC physical antenna mapping (old-Jerry/sparrow2-research platforms.yaml):
 * SPI0 controls physical antennas 2 & 3 (inverted vs Goggles 3!), SPI1 controls antennas 0 & 1. */
struct n3_quad_rfic_state {
    uint8_t path_mode[4];   /* must all equal 2 or all equal 3 before OFDM start */
    int16_t rssi_dbm[4];    /* per-antenna live RSSI */
    uint8_t active_mask;    /* 0x0F = all 4 antennas verified live */
    uint8_t align_retries;  /* sub-20ms deterministic re-align count */
};

static inline int n3_quad_antennas_healthy(const struct n3_quad_rfic_state *st)
{
    if (!st || st->active_mask != 0x0Fu) return 0;
    uint8_t m0 = st->path_mode[0];
    if (m0 != 2u && m0 != 3u) return 0;
    return (st->path_mode[1] == m0 && st->path_mode[2] == m0 && st->path_mode[3] == m0) ? 1 : 0;
}

static inline uint16_t avatar_effective_tx_mw(
    uint16_t requested_mw,
    int fcc_opt_in,
    int auto_standby,
    int fc_armed)
{
    uint16_t cap = fcc_opt_in ? AVATAR_FCC_MAX_MW : AVATAR_CE_MAX_MW;
    uint16_t mw = requested_mw > cap ? cap : (requested_mw < 10u ? 10u : requested_mw);
    if (auto_standby && !fc_armed) {
        return mw > AVATAR_CE_MAX_MW ? AVATAR_CE_MAX_MW : AVATAR_STANDBY_PIT_MW;
    }
    return mw;
}

#endif /* S2_AVATAR_TRX_CTL_H */
