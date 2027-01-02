# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end verification suite for BrightDJI's clean-room N3 Walksnail Avatar stack.

Covers:
1. Clean-room CEVA-X VLIW assembler, 16-byte line reversal & 4-antenna MRC DSP execution.
2. Native C99 compilation & execution of `ar9201_link.h` + `n3_avatar_disp_policy.h`
   (Meteor 1S 1T×4R MRC, 4×384 FCH soft-combining, 2304-bit IEEE 802.16e QC-LDPC bit-error
   recovery, Race/Brechstange Strip-Repair, 0xFE 0xA5 HD MSP OSD, 2.5 s TDMA Obstacle
   Flywheel, and VSYNC micro-stepping phase-lock).
3. Prebuilt ARM64 ELF64 binary & SHA-256 bundle validation (`device/prebuilt/avatar`).
4. Cross-goggles brick-safety hardware isolation (`guard_require_goggle_family` N3 gate).
5. `mod_n3_menu.c` Embedded Wizard menu ID uniqueness & `ID_OPTIONS` (`0x010`) bit safety.
6. 10-language i18n coverage & expanded Walksnail/DSP Upstream Radar license firewall.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import struct
import subprocess

import pytest

from openn3display import i18n
from openn3display.config import StreamConfig
from openn3display.ecosystem_radar import (
    RepoUpdateReport,
    filter_walksnail_repos,
    format_walksnail_radar_summary,
    load_tracked_repos,
)
from openn3display.goggles_detect import DetectedGoggle
from openn3display.walksnail import (
    AVATAR_BUNDLE_FILES,
    WalksnailConfig,
    install_and_save_walksnail_on_n3,
    parse_walksnail_status,
    run_offline_meteor_1s_simulation,
    trigger_walksnail_action_on_n3,
    verify_bundled_avatar_assets,
)
from tools.cevax_asm import (
    CevaxSim,
    N3_AVATAR_HEARTBEAT_MAGIC,
    N3_AVATAR_SHM_HEARTBEAT,
    build_avatar_ofdm_dsp_kernel,
    lmap_byte_offset,
    pack_execution_cells_to_memory,
    unpack_memory_to_execution_cells,
)

REPO = Path(__file__).resolve().parents[1]


def test_cevax_line_reversal_and_4r_mrc_butterfly_kernel() -> None:
    for off in range(0, 128, 2):
        assert lmap_byte_offset(lmap_byte_offset(off)) == off

    sample_cells = [0x8DE2, 0x001B, 0x3CA0, 0x3CA0, 0x3CA0, 0x3CA0, 0x3CA0, 0x3CA0]
    packed = pack_execution_cells_to_memory(sample_cells)
    assert len(packed) == 16
    assert unpack_memory_to_execution_cells(packed) == sample_cells

    kernel = build_avatar_ofdm_dsp_kernel()
    assert len(kernel) % 16 == 0
    sim = CevaxSim()
    iq_in = bytearray(384)
    for j in range(16):
        struct.pack_into("<hh", iq_in, j * 4, 2400, -800)        # Y_spi1 (Ant 0/1)
        struct.pack_into("<hh", iq_in, 64 + j * 4, 16384, 0)     # H_spi1 = 0.5 Q15
        struct.pack_into("<hh", iq_in, 128 + j * 4, 2400, -800)  # Y_spi0 (N3 inverted Ant 2/3)
        struct.pack_into("<hh", iq_in, 192 + j * 4, 16384, 0)    # H_spi0 = 0.5 Q15
        struct.pack_into("<hh", iq_in, 256 + j * 4, 500, 100)    # Butterfly wing B
        struct.pack_into("<hh", iq_in, 320 + j * 4, 32767, 0)    # Twiddle W = ~1.0
    sim.write_ext_bytes(0x73280000, bytes(iq_in))
    steps = sim.run_memory_image(kernel)
    assert sim.halted and steps > 20
    assert sim.read_ext_u32(N3_AVATAR_SHM_HEARTBEAT) == N3_AVATAR_HEARTBEAT_MAGIC
    assert sim.read_ext_u32(N3_AVATAR_SHM_HEARTBEAT + 4) == 0x00040900

    sum_re, sum_im = struct.unpack("<hh", sim.read_ext_bytes(0x73281000, 4))
    diff_re, diff_im = struct.unpack("<hh", sim.read_ext_bytes(0x73281040, 4))
    # Coherent 4R sum = (2400*0.5 + 2400*0.5) = 2400; sum wing = 2400 + 500 = 2900; diff = 2400 - 500 = 1900
    assert 2895 <= sum_re <= 2905
    assert -705 <= sum_im <= -695
    assert 1895 <= diff_re <= 1905
    assert -905 <= diff_im <= -895


def _find_host_clang() -> Path | None:
    import glob
    import shutil

    for name in ("x86_64-w64-mingw32-clang.exe", "gcc.exe"):
        hit = shutil.which(name)
        if hit:
            return Path(hit)
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        matches = glob.glob(
            os.path.join(
                local_app,
                "Microsoft",
                "WinGet",
                "Packages",
                "MartinStorsjo.LLVM-MinGW.UCRT*",
                "*",
                "bin",
                "x86_64-w64-mingw32-clang.exe",
            )
        )
        if matches:
            return Path(matches[0])
    return None


def test_native_c99_ar9201_ldpc_flywheel_and_vsync_lock(tmp_path: Path) -> None:
    clang = _find_host_clang()
    if clang is None:
        pytest.skip("LLVM clang.exe not present on this runner")

    harness_c = tmp_path / "test_ar9201_harness.c"
    harness_exe = tmp_path / "test_ar9201_harness.exe"
    harness_c.write_text(
        """/* SPDX-License-Identifier: GPL-3.0-or-later */
#include <stdio.h>
#include <string.h>
#include "ar9201_link.h"
#include "n3_avatar_disp_policy.h"

int main(void) {
    /* 1. N3 Dual-RFIC 4R health & inverted SPI0/SPI1 MRC */
    struct n3_quad_rfic_state rfic = { { 3, 3, 3, 3 }, { -45, -46, -44, -47 }, 0x0Fu, 0 };
    if (!n3_quad_antennas_healthy(&rfic)) return 1;
    struct n3_quad_rfic_state bad_rfic = { { 2, 2, 3, 3 }, { -45, -46, -75, -76 }, 0x0Fu, 0 };
    if (n3_quad_antennas_healthy(&bad_rfic)) return 2; /* catches 2-of-4 antenna mismatch! */

    /* 2. AR9201 4x384 BPSK FCH soft-combining with 1 full replica wiped out */
    struct ar9201_fch_info tx = { 109u, AVATAR_BW_20MHZ_25MBPS, AVATAR_VTX_1T_SISO, 2u, 6u, 6u, 0x03u, 0xCAFE1501u };
    int8_t bpsk[AR9201_DATA_CARRIERS];
    int16_t llr[AR9201_DATA_CARRIERS];
    ar9201_encode_fch(&tx, bpsk);
    for (unsigned i = 0; i < AR9201_DATA_CARRIERS; ++i) {
        llr[i] = (i < 384u) ? (int16_t)(-bpsk[i]) : (int16_t)bpsk[i];
    }
    struct ar9201_fch_info rx;
    if (ar9201_decode_fch(llr, &rx) != 0 || rx.vtx_uid != 0xCAFE1501u || rx.frame_seq != 109u) return 3;

    /* 3. IEEE 802.16e 2304-bit QC-LDPC encode + partial Wi-Fi subband jamming + Subband-LLR weighting */
    uint8_t payload[276];
    for (unsigned i = 0; i < sizeof(payload); ++i) payload[i] = (uint8_t)((i * 37u) ^ 0x5Au);
    uint8_t rec_tx[AR9201_RECORD_BYTES];
    ar9201_pack_video_record(77u, 0u, 3u, 1u, payload, sizeof(payload), rec_tx);

    uint8_t c0[AR9201_LDPC_N], c1[AR9201_LDPC_N], d0[AR9201_LDPC_N];
    ar9201_ldpc_encode_2304(&rec_tx[0], c0);
    ar9201_ldpc_encode_2304(&rec_tx[144], c1);
    if (ar9201_ldpc_check_syndrome(c0) != 0 || ar9201_ldpc_check_syndrome(c1) != 0) return 4;

    int16_t ch0[AR9201_LDPC_N], ch1[AR9201_LDPC_N];
    for (int i = 0; i < AR9201_LDPC_N; ++i) {
        ch0[i] = c0[i] ? -60 : 60;
        ch1[i] = c1[i] ? -60 : 60;
    }
    /* Jam sub-band 2 (144 consecutive LLRs flipped hard to wrong sign by a Wi-Fi burst!)
     * Without sub-band LLR weighting those huge wrong LLRs poison LDPC; with inverse-variance
     * sub-band weighting they drop to 1/32 weight and LDPC recovers 100% error-free! */
    uint16_t sb_var[AR9201_NUM_SUBBANDS];
    for (unsigned s = 0; s < AR9201_NUM_SUBBANDS; ++s) sb_var[s] = 256u;
    sb_var[2] = 8192u; /* 32x interference power in sub-band 2 */
    for (int i = 2 * 144; i < 3 * 144; ++i) {
        ch0[i] = (int16_t)(-ch0[i] * 3);
    }
    ar9201_weight_subband_llrs(ch0, AR9201_LDPC_N, sb_var, 256u);
    for (int e = 0; e < 28; ++e) {
        ch1[(e * 83 + 11) % AR9201_LDPC_N] = (int16_t)(-ch1[(e * 83 + 11) % AR9201_LDPC_N] / 3);
    }
    uint8_t rec_rx[3][AR9201_RECORD_BYTES];
    memset(rec_rx, 0, sizeof(rec_rx));
    if (ar9201_ldpc_decode_2304(ch0, 14u, &rec_rx[0][0], d0) != 0) return 5;
    if (ar9201_ldpc_decode_2304(ch1, 14u, &rec_rx[0][144], d0) != 0) return 6;
    if (ar9201_verify_video_record(rec_rx[0]) != 0 || memcmp(rec_tx, rec_rx[0], AR9201_RECORD_BYTES) != 0) return 7;

    /* 4. Clean HD waits on missing record, whereas Race/Brechstange repairs slice without stalling */
    uint8_t valid[AR9201_RECORDS_PER_BANK] = { 1u, 0u, 0u };
    uint8_t au[1024];
    uint32_t rep = 0u;
    if (ar9201_reassemble_hevc_au(rec_rx, valid, 2u, AVATAR_LAT_CLEAN_HD, au, sizeof(au), &rep) != 0u) return 8;
    size_t got = ar9201_reassemble_hevc_au(rec_rx, valid, 2u, AVATAR_LAT_BRECHSTANGE_67HZ, au, sizeof(au), &rep);
    if (got != 276u + 6u || rep != 1u) return 9;

    /* 5. WHOOP_INDOOR 2.0 s concrete wall fade holds TDMA flywheel & blocks channel hop;
     *    SMART_AUTO hops cleanly on live Wi-Fi interference within CE channels! */
    struct ar9201_link_controller lc;
    struct avatar_vtx_telemetry t;
    memset(&t, 0, sizeof(t));
    ar9201_link_init(&lc, AVATAR_PROFILE_WHOOP_INDOOR, AVATAR_LAT_RACE_60HZ, 6u, 0u, 0x12345678u);
    lc.last_rx_ok_ms = 5000u;
    if (ar9201_link_step(&lc, 7000u, 100u, 1u, 4u, &t) != 0) return 10; /* must NOT hop behind wall! */
    if (!t.in_flywheel || !t.link_locked || lc.channel_1based != 6u) return 11;

    ar9201_link_init(&lc, AVATAR_PROFILE_SMART_AUTO, AVATAR_LAT_RACE_60HZ, 6u, 0u, 0x12345678u);
    lc.last_rx_ok_ms = 5000u;
    if (ar9201_link_step(&lc, 5010u, 25u, 1u, 1u, &t) != 0) return 12; /* CH1 is FCC-only -> blocked in CE! */
    if (ar9201_link_step(&lc, 5010u, 25u, 1u, 4u, &t) != 1 || lc.channel_1based != 4u) return 13; /* CH4 CE OK! */

    /* 6. VSYNC closed-loop phase lock converges from 12,400 us to ~1,450 us with zero drift swing */
    struct avatar_vsync_lock_state vs;
    avatar_vsync_lock_init(&vs, 0);
    int32_t slack = 12400;
    for (int f = 0; f < 600; ++f) {
        uint8_t sel = avatar_vsync_lock_step(&vs, slack, 0);
        if (sel == AVATAR_LCD_60HZ_EARLY_STEP) slack -= AVATAR_MICROSTEP_US_PER_FRAME;
        else if (sel == AVATAR_LCD_60HZ_LATE_STEP) slack += AVATAR_MICROSTEP_US_PER_FRAME;
    }
    if (!vs.phase_locked || vs.measured_slack_us < AVATAR_VSYNC_MIN_SLACK_US || vs.measured_slack_us > AVATAR_VSYNC_MAX_SLACK_US)
        return 14;

    /* 7. Auto-Standby disarmed 10 mW Pit cap protects Meteor 1S on the bench */
    if (avatar_effective_tx_mw(25u, 0, 1, 0) != 10u) return 15;
    if (avatar_effective_tx_mw(700u, 0, 0, 1) != 25u) return 16; /* CE hard cap */
    if (avatar_effective_tx_mw(700u, 1, 0, 1) != 700u) return 17; /* FCC armed */

    printf("ALL_C99_AR9201_CHECKS_OK\\n");
    return 0;
}
""",
        encoding="utf-8",
    )
    comp = subprocess.run(
        [str(clang), "-O2", "-Wall", "-Wextra", "-Werror", "-I", str(REPO / "device/avatar-ofdm"), str(harness_c), "-o", str(harness_exe)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert comp.returncode == 0, comp.stderr
    run = subprocess.run([str(harness_exe)], capture_output=True, text=True, timeout=15)
    assert run.returncode == 0, f"rc={run.returncode} out={run.stdout} err={run.stderr}"
    assert "ALL_C99_AR9201_CHECKS_OK" in run.stdout


def test_dynamic_2d_rate_corrector_zero_stick_and_zero_pump(tmp_path: Path) -> None:
    """Verify all 3 real-world RF stress scenarios from brightdji_avatar_link_improvement_plan.md:
    Scenario 1 (Wi-Fi router jamming 25% of band): ZERO sticky 7-9 Mbps lock -> climbs to 50 Mbps + clean uplink SBs.
    Scenario 2 (Range cliff with 0% loss at 25 Mbps, 8/12 LDPC iters & failed 33 Mbps ceiling): ZERO sawtooth pumping.
    Scenario 3 (Wall emergence + +4 dB RSSI jump + VSYNC-coupled ARQ): Two-step IDR relock & <50 ms fast-unlock.
    """
    clang = _find_host_clang()
    if clang is None:
        pytest.skip("LLVM clang.exe not present on this runner")

    c_file = tmp_path / "test_2d_corrector.c"
    exe_file = tmp_path / "test_2d_corrector.exe"
    c_file.write_text(
        """/* SPDX-License-Identifier: GPL-3.0-or-later */
#include <stdio.h>
#include <string.h>
#include "ar9201_link.h"
#include "n3_avatar_disp_policy.h"

int main(void) {
    struct ar9201_noise_tracker nt;
    struct ar9201_link_controller lc;
    struct avatar_vtx_telemetry t;
    memset(&t, 0, sizeof(t));
    t.rssi_dbm = -55;

    /* ---- SCENARIO 1: Persistent 5.8 GHz Wi-Fi Router jamming Sub-bands 2..5 (25% of channel) ----
     * Online EWMA notches SBs 2..5 in frame 1; post-whitening LDPC converges in 2 iters;
     * 2D Corrector climbs cleanly from 16 -> 25 -> 33 -> 50 Mbps (ZERO sticky 7-9 Mbps bug!)
     * AND mirrored uplink avoids jammed sub-bands 2..5! */
    ar9201_noise_tracker_init(&nt, 256u);
    uint16_t wifi_obs[AR9201_NUM_SUBBANDS];
    for (unsigned s = 0; s < AR9201_NUM_SUBBANDS; ++s) {
        wifi_obs[s] = (s >= 2u && s <= 5u) ? 16384u : 256u;
    }
    ar9201_noise_tracker_update(&nt, wifi_obs, NULL);
    if (nt.clean_subbands != 12u) return 10;
    if ((nt.quiet_sb[0] >= 2u && nt.quiet_sb[0] <= 5u) ||
        (nt.quiet_sb[1] >= 2u && nt.quiet_sb[1] <= 5u) ||
        nt.quiet_sb[0] == nt.quiet_sb[1]) return 11;

    ar9201_link_init(&lc, AVATAR_PROFILE_WHOOP_INDOOR, AVATAR_LAT_RACE_60HZ, 6u, 0u, 0x4252444Au);
    ar9201_link_configure_rate(&lc, AVATAR_BW_AUTO, AVATAR_CORR_AUTO_PROFILE);
    lc.target_kbps = 16000u;
    uint64_t now = 1000u;
    for (int f = 0; f < 20; ++f) {
        now += 16u;
        lc.last_rx_ok_ms = now;
        (void)ar9201_link_step_ex(&lc, now, 0u, 2u, 90u, &nt, 1u, 4u, &t);
    }
    if (lc.target_kbps != 50000u) return 12; /* climbed all the way to 50 Mbps despite 25% Wi-Fi jammer! */

    /* Also verify hard 20 MHz Mini 1S bandwidth cap never over-requests >25 Mbps */
    ar9201_link_configure_rate(&lc, AVATAR_BW_20MHZ_25MBPS, AVATAR_CORR_AUTO_PROFILE);
    lc.target_kbps = 16000u;
    for (int f = 0; f < 20; ++f) {
        now += 16u;
        lc.last_rx_ok_ms = now;
        (void)ar9201_link_step_ex(&lc, now, 0u, 1u, 110u, &nt, 0u, 4u, &t);
    }
    if (lc.target_kbps != 25000u) return 13;

    /* ---- SCENARIO 2: Range Cliff (0% loss at 25 Mbps needing 8/12 LDPC iters; 33 Mbps crashes) ----
     * Static counter would pump 25 -> 33 -> crash -> 25 every 100 ms;
     * 2D Corrector holds 25 Mbps rock-solid across 200 frames with ZERO upward glitch attempts! */
    ar9201_link_init(&lc, AVATAR_PROFILE_WHOOP_INDOOR, AVATAR_LAT_RACE_60HZ, 6u, 0u, 0x4252444Au);
    ar9201_link_configure_rate(&lc, AVATAR_BW_AUTO, AVATAR_CORR_AUTO_PROFILE);
    t.rssi_dbm = -76;
    lc.target_kbps = 33000u;
    now += 16u;
    lc.last_rx_ok_ms = now;
    /* Frame at 33 Mbps hits 11/12 LDPC iterations -> proactive step-down to 25 Mbps + ceiling=33000! */
    (void)ar9201_link_step_ex(&lc, now, 0u, 11u, 12u, &nt, 0u, 4u, &t);
    if (lc.target_kbps != 25000u || lc.failed_ceiling_kbps != 33000u) return 20;

    /* Next 200 frames (~3.3 seconds!) at 25 Mbps have 0% loss, 8/12 LDPC iterations -> MUST HOLD 25 Mbps! */
    for (int f = 0; f < 200; ++f) {
        now += 16u;
        lc.last_rx_ok_ms = now;
        (void)ar9201_link_step_ex(&lc, now, 0u, 8u, 24u, &nt, 0u, 4u, &t);
        if (lc.target_kbps != 25000u) return 21; /* sawtooth oscillation detected! */
    }

    /* ---- SCENARIO 3: Wall Blackout (1.1s Flywheel) -> Emergence + +4 dB RSSI Fast-Unlock (<50 ms) ---- */
    now += 1100u; /* 1.1 s behind thick indoor wall */
    (void)ar9201_link_step_ex(&lc, now, 100u, 12u, 0u, &nt, 0u, 4u, &t);
    if (!t.in_flywheel || lc.target_kbps != 16000u) return 30;

    /* Pilot emerges into open room: RSSI jumps -76 -> -71 dBm (+5 dB), LDPC 1/12 iter */
    t.rssi_dbm = -71;
    now += 16u;
    lc.last_rx_ok_ms = now;
    (void)ar9201_link_step_ex(&lc, now, 0u, 1u, 128u, &nt, 0u, 4u, &t);
    if (!t.idr_requested || lc.failed_ceiling_kbps != 0u) return 31; /* IDR queued & ceiling fast-unlocked! */

    /* Within 3 post-flywheel catch frames (~48 ms!), rate is already back up to 25 Mbps, then 50 Mbps! */
    for (int f = 0; f < 3; ++f) {
        now += 16u;
        lc.last_rx_ok_ms = now;
        (void)ar9201_link_step_ex(&lc, now, 0u, 1u, 128u, &nt, 0u, 4u, &t);
    }
    if (lc.target_kbps < 25000u) return 32;
    for (int f = 0; f < 8; ++f) {
        now += 16u;
        lc.last_rx_ok_ms = now;
        (void)ar9201_link_step_ex(&lc, now, 0u, 1u, 128u, &nt, 0u, 4u, &t);
    }
    if (lc.target_kbps != 50000u) return 33;

    /* Verify Pillar B VSYNC-coupled retry budget & Pillar C FCH MCS ACK confirmation */
    if (ar9201_vsync_retry_budget(AVATAR_LAT_RACE_60HZ, 3200) != 2u) return 40;
    if (ar9201_vsync_retry_budget(AVATAR_LAT_RACE_60HZ, 1500) != 0u) return 41;
    struct ar9201_fch_info ack_fch = { 10u, AVATAR_BW_40MHZ_50MBPS, 1u, 2u, 12u, 6u, 0x01u, 0x1234u };
    ar9201_uplink_on_fch_ack(&lc.uplink, &ack_fch);
    if (lc.uplink.pending_active != 0u || lc.uplink.pending_idr != 0u) return 42;

    char hud2[220];
    avatar_format_hud_line_v2(hud2, sizeof(hud2), 6u, 5839u, 50.0, 25.1, 1, -55, 0x0Fu, 2u, 12u, 58, 50, 3950u, 0, 1);
    if (!strstr(hud2, "LDPC 2/12 SB 12/16")) return 43;

    printf("DYNAMIC_2D_CORRECTOR_OK\\n");
    return 0;
}
""",
        encoding="utf-8",
    )
    comp = subprocess.run(
        [str(clang), "-O2", "-Wall", "-Wextra", "-Werror", "-I", str(REPO / "device/avatar-ofdm"), str(c_file), "-o", str(exe_file)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert comp.returncode == 0, comp.stderr
    run = subprocess.run([str(exe_file)], capture_output=True, text=True, timeout=15)
    assert run.returncode == 0, f"rc={run.returncode} out={run.stdout} err={run.stderr}"
    assert "DYNAMIC_2D_CORRECTOR_OK" in run.stdout


def test_prebuilt_arm64_avatar_bundle_and_elf64_headers() -> None:
    ok, msg = verify_bundled_avatar_assets()
    assert ok, msg
    bdir = REPO / "device" / "prebuilt" / "avatar"
    for elf_name in ("n3_avatar_daemon", "n3_avatar_disp"):
        raw = (bdir / elf_name).read_bytes()
        assert raw[:4] == b"\x7fELF", elf_name
        assert raw[4] == 2, "Expected 64-bit ELFCLASS64"
        (e_machine,) = struct.unpack_from("<H", raw, 18)
        assert e_machine == 183, f"Expected EM_AARCH64 (183), got {e_machine}"
    for sh_name in ("s2_avatar_rf_switch.sh", "n3_avatar_launcher.sh"):
        assert b"\r" not in (bdir / sh_name).read_bytes(), f"CRLF forbidden in {sh_name}"
    assert len(AVATAR_BUNDLE_FILES) == 5


def test_offline_meteor_1s_simulator_and_config_sanitization() -> None:
    # CE mode clamps FCC channels (CH1/2/7/8) -> CH6 (5839 MHz) and power > 25 mW -> 25 mW
    dirty = WalksnailConfig(
        channel=8,
        tx_power_mw=1200,
        fcc_opt_in=False,
        latency_mode=2,
        img_profile=1,
        aspect_mode=1,
        sharpness=4,
    )
    clean = dirty.sanitized()
    assert clean.channel == 6 and clean.freq_mhz == 5839 and clean.tx_power_mw == 25
    assert clean.img_profile == 1 and clean.aspect_mode == 1 and clean.resolved_cas_level == 3
    assert clean.encoder_fps == 100

    # Round-trip avatar.conf serialization
    parsed = WalksnailConfig.from_conf_text(clean.to_conf_text())
    assert parsed == clean

    rep = run_offline_meteor_1s_simulation(clean)
    assert rep.passed
    assert rep.dsp_heartbeat_magic == 0x41565452
    assert rep.estimated_latency_ms == pytest.approx(19.5)
    assert rep.vs_open_avatar_delta_ms >= 12.0
    assert rep.effective_ground_mw == 10  # Meteor 1S bench standby protection

    rep_race = run_offline_meteor_1s_simulation(WalksnailConfig(latency_mode=1))
    assert rep_race.estimated_latency_ms == pytest.approx(24.9)

    st = parse_walksnail_status(
        "avatar_running=1\nstate=LIVE\nchannel=6\nfreq_mhz=5839\nbw_mhz=20\n"
        "latency_ms=24.9\nbitrate_mbps=25.0\nencoder_mbps=23.0\nencoder_fps=60\n"
        "img_profile=0\naspect_mode=1\ncas_level=2\nhdr_cached=1\nharq_combines=3\n"
        "rssi_dbm=-46\nant_mask=0x0f\n"
        "batt_1s_mv=3940\nvtx_temp_c=61\ns2_temp_c=52\ntx_power_mw=25\nfc_armed=1\n"
    )
    assert st.running and st.active_antennas == 4 and st.batt_1s_mv == 3940 and st.fc_armed
    assert st.encoder_mbps == pytest.approx(23.0) and st.aspect_mode == 1 and st.harq_combines == 3 and st.hdr_cached


def test_avatar_v2_harq_wiener_encoder_shm_and_neon_cas(tmp_path: Path) -> None:
    """Native C99 verification of all Walksnail Avatar v2 upgrades:
    1. Soft-Chase HARQ (+3.0 dB LLR1 + LLR2 rescue where both transmissions fail alone).
    2. 3-Tap Wiener multipath smoothing + Pilot CPE phase-noise de-rotation.
    3. VTX H.265 Encoder steering (Auto 720p60/720p100, 92% shaping, Center-ROI, 3DNR + 50Hz EU).
    4. HEVC VPS/SPS/PPS Header Cache + Lock-Free SHM Early Slice Staging.
    5. Temporal NV12 Slice-Healing + 1.5x Walksnail 16:9/4:3 Luma-CAS + Dark-Chroma Anti-Confetti.
    """
    clang = _find_host_clang()
    if clang is None:
        pytest.skip("LLVM clang.exe not present on this runner")

    c_file = tmp_path / "test_avatar_v2.c"
    exe_file = tmp_path / "test_avatar_v2.exe"
    c_file.write_text(
        """/* SPDX-License-Identifier: GPL-3.0-or-later */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "ar9201_link.h"
#include "n3_avatar_disp_policy.h"

int main(void) {
    /* 1. Soft-Chase HARQ +3.0 dB Rescue:
     *    Both try1 (220 flipped bits) and try2 (220 different flipped bits) FAIL 10-iter LDPC alone,
     *    yet combining LLR_1 + LLR_2 recovers all 288 bytes with 0 bit errors & valid CRC-16! */
    uint8_t payload[260];
    for (unsigned i = 0; i < sizeof(payload); ++i) payload[i] = (uint8_t)((i * 53u) ^ 0xA7u);
    uint8_t rec_tx[AR9201_RECORD_BYTES];
    ar9201_pack_video_record(301u, 1u, 4u, 0u, payload, sizeof(payload), rec_tx);

    uint8_t cw0[AR9201_LDPC_N], cw1[AR9201_LDPC_N], tmp_bits[AR9201_LDPC_N];
    ar9201_ldpc_encode_2304(&rec_tx[0], cw0);
    ar9201_ldpc_encode_2304(&rec_tx[144], cw1);

    int16_t t1_b0[AR9201_LDPC_N], t2_b0[AR9201_LDPC_N], clean_b1[AR9201_LDPC_N];
    for (int i = 0; i < AR9201_LDPC_N; ++i) {
        int16_t v = cw0[i] ? -34 : 34;
        t1_b0[i] = v;
        t2_b0[i] = v;
        clean_b1[i] = cw1[i] ? -52 : 52;
    }
    for (int e = 0; e < 240; ++e) {
        int idx1 = (e * 9) % AR9201_LDPC_N;
        int idx2 = (e * 9 + 4) % AR9201_LDPC_N;
        t1_b0[idx1] = (int16_t)(-t1_b0[idx1]);
        t2_b0[idx2] = (int16_t)(-t2_b0[idx2]);
    }
    uint8_t solo_out[144];
    if (ar9201_ldpc_decode_2304(t1_b0, 10u, solo_out, tmp_bits) == 0) return 10; /* must fail alone */
    if (ar9201_ldpc_decode_2304(t2_b0, 10u, solo_out, tmp_bits) == 0) return 11; /* must fail alone */

    struct ar9201_harq_bank hb;
    memset(&hb, 0, sizeof(hb));
    uint8_t rec_rx[4][AR9201_RECORD_BYTES];
    memset(rec_rx, 0, sizeof(rec_rx));
    if (ar9201_harq_combine_and_decode_record(&hb, 301u, 1u, t1_b0, clean_b1, 10u, rec_rx[1], NULL, NULL) == 0)
        return 12;
    if (ar9201_harq_combine_and_decode_record(&hb, 301u, 1u, t2_b0, clean_b1, 10u, rec_rx[1], NULL, NULL) != 0)
        return 13;
    if (hb.combine_rescues != 1u || memcmp(rec_tx, rec_rx[1], AR9201_RECORD_BYTES) != 0) return 14;

    /* 2. 3-Tap Wiener Smoothing + Pilot CPE De-Rotation */
    int16_t noisy_ch[8][8], smooth_ch[8][8], eq_iq[8][2];
    for (int k = 0; k < 8; ++k) {
        for (int c = 0; c < 8; ++c) noisy_ch[k][c] = (int16_t)(2048 + ((k & 1) ? 400 : -400));
        /* True BPSK symbol (+1500, 0) rotated by ~30 deg CPE -> (1300, 750) */
        eq_iq[k][0] = 1300;
        eq_iq[k][1] = 750;
    }
    ar9201_smooth_channel_wiener3_q15(noisy_ch, 8u, smooth_ch);
    if (smooth_ch[2][0] != 2048) return 20; /* alternating +-400 ripple cancelled completely! */
    int8_t p_ref[2] = { 1, 1 };
    ar9201_derotate_cpe_q15(eq_iq, 8u, 4u, p_ref);
    if (eq_iq[3][0] < 1480 || eq_iq[3][1] > 15 || eq_iq[3][1] < -15) return 21;

    /* 3. VTX H.265 Encoder Steering (Auto 720p60/720p100, 92% Shaping, Center-ROI, 3DNR + 50Hz) */
    struct ar9201_vtx_encoder_cfg ec_in, ec_brech, ec_raw, ec_wire;
    ar9201_compute_vtx_encoder_cfg(25000u, AVATAR_LAT_RACE_60HZ, AVATAR_IMG_INDOOR_1S, AVATAR_ASPECT_16_9, &ec_in);
    if (ec_in.encoder_kbps != 23000u || ec_in.encode_fps != 60u || ec_in.encode_w != 1280u ||
        ec_in.isp_3dnr_level != 3u || ec_in.anti_flicker_hz != 50u || ec_in.roi_center_qp_delta != -3)
        return 30;

    ar9201_compute_vtx_encoder_cfg(50000u, AVATAR_LAT_BRECHSTANGE_67HZ, AVATAR_IMG_RACE_CRISP, AVATAR_ASPECT_4_3, &ec_brech);
    if (ec_brech.encoder_kbps != 46000u || ec_brech.encode_fps != 100u || ec_brech.encode_w != 960u ||
        ec_brech.shutter_fast_bias != 1u || ec_brech.isp_3dnr_level != 0u)
        return 31;

    ar9201_compute_vtx_encoder_cfg(25000u, AVATAR_LAT_CLEAN_HD, AVATAR_IMG_RAW_NEUTRAL, AVATAR_ASPECT_16_9, &ec_raw);
    if (ec_raw.roi_center_qp_delta != 0 || ec_raw.gdr_rows_per_frame != 0u) return 32;

    uint8_t pkt[32];
    size_t plen = ar9201_encode_vtx_enc_packet(&ec_brech, pkt, sizeof(pkt));
    if (ar9201_decode_vtx_enc_packet(pkt, plen, &ec_wire) != 0 ||
        ec_wire.encoder_kbps != 46000u || ec_wire.encode_fps != 100u || ec_wire.aspect_mode != AVATAR_ASPECT_4_3)
        return 33;

    /* 4. HEVC VPS/SPS/PPS Header Cache + Lock-Free SHM Early Slice Staging */
    static const uint8_t idr_au[] = {
        0x00, 0x00, 0x00, 0x01, 0x40, 0x01, 0xAA, 0xBB, /* VPS */
        0x00, 0x00, 0x00, 0x01, 0x42, 0x01, 0xCC, 0xDD, /* SPS */
        0x00, 0x00, 0x00, 0x01, 0x44, 0x01, 0xEE, 0xFF, /* PPS */
        0x00, 0x00, 0x00, 0x01, 0x26, 0x01, 0x11, 0x22  /* IDR slice */
    };
    struct ar9201_hevc_hdr_cache hc;
    memset(&hc, 0, sizeof(hc));
    ar9201_hevc_cache_headers(&hc, idr_au, sizeof(idr_au));
    if (!ar9201_hevc_cache_ready(&hc) || hc.len != 24u) return 40;

    static const uint8_t p_slice[] = { 0x00, 0x00, 0x00, 0x01, 0x02, 0x01, 0x55, 0x66 };
    ar9201_pack_video_record(302u, 0u, 3u, 0u, p_slice, sizeof(p_slice), rec_rx[0]);
    ar9201_pack_video_record(302u, 2u, 3u, 0u, p_slice, sizeof(p_slice), rec_rx[2]);
    uint8_t valid[AR9201_RECORDS_PER_BANK] = { 1u, 0u, 1u }; /* middle strip #1 missing */

    struct avatar_shm_ring *ring = (struct avatar_shm_ring *)calloc(1, sizeof(*ring));
    if (!ring) return 41;
    avatar_shm_ring_init(ring);
    uint32_t miss = 0u;
    if (ar9201_stage_hevc_au_to_shm(ring, &hc, 1, 302u, rec_rx, valid, 3u, AVATAR_LAT_RACE_60HZ, &ec_in, 2u, 9999u, &miss) != 0) {
        free(ring);
        return 42;
    }
    struct avatar_shm_au_slot *sl = &ring->slots[ring->active_slot];
    if (!(sl->flags & AVATAR_AU_FLAG_PREPENDED_HDR) || !(sl->flags & AVATAR_AU_FLAG_HAS_MISSING) ||
        sl->valid_rec_mask != 0x05u || miss != 0x02u || !ar9201_au_has_hevc_param_sets(sl->data, sl->au_len)) {
        free(ring);
        return 43;
    }
    free(ring);

    /* 5. Temporal NV12 Slice-Healing + 1.5x Luma-CAS + Dark-Chroma Anti-Confetti */
    uint8_t cur_nv[32 * 12 * 3 / 2], prv_nv[32 * 12 * 3 / 2];
    memset(cur_nv, 0x11, sizeof(cur_nv));
    memset(prv_nv, 0xCC, sizeof(prv_nv));
    if (avatar_heal_missing_nv12_strips(cur_nv, prv_nv, 32u, 12u, 32u, 3u, 0x05u) != 0x02u) return 50;
    /* Rows 0..3 & 8..11 stay 0x11; middle strip rows 4..7 + UV rows 2..3 healed to 0xCC! */
    if (cur_nv[2 * 32 + 4] != 0x11u || cur_nv[5 * 32 + 4] != 0xCCu || cur_nv[10 * 32 + 4] != 0x11u) return 51;
    if (cur_nv[32 * 12 + 2 * 32 + 4] != 0xCCu) return 52;

    size_t s720 = 1280u * 720u * 3u / 2u;
    size_t s1080 = 1920u * 1080u * 3u / 2u;
    uint8_t *in720 = (uint8_t *)malloc(s720);
    uint8_t *out_cas = (uint8_t *)malloc(s1080);
    uint8_t *out_raw = (uint8_t *)malloc(s1080);
    if (!in720 || !out_cas || !out_raw) {
        free(in720); free(out_cas); free(out_raw);
        return 53;
    }
    /* Left half = dark indoor wall Y=32 with chroma speckle; Right half = midtone edge Y=90->140 */
    for (uint32_t y = 0; y < 720u; ++y) {
        for (uint32_t x = 0; x < 1280u; ++x) {
            in720[y * 1280u + x] = (x < 640u) ? 32u : ((x < 960u) ? 90u : 140u);
        }
    }
    uint8_t *in_uv = in720 + 1280u * 720u;
    for (uint32_t cy = 0; cy < 360u; ++cy) {
        for (uint32_t x = 0; x < 1280u; x += 2u) {
            in_uv[cy * 1280u + x]      = ((x / 2u) & 1u) ? 140u : 120u; /* +-10 chroma noise */
            in_uv[cy * 1280u + x + 1u] = 128u;
        }
    }
    avatar_upscale_and_enhance_nv12(in720, 1280u, 720u, 1280u, out_cas, 1920u, AVATAR_IMG_INDOOR_1S, AVATAR_ASPECT_16_9, 2u, 0);
    avatar_upscale_and_enhance_nv12(in720, 1280u, 720u, 1280u, out_raw, 1920u, AVATAR_IMG_RAW_NEUTRAL, AVATAR_ASPECT_16_9, 0u, 0);

    /* Indoor 1S lifts dark wall Y=32 -> >36 while Raw Neutral keeps exact Y=32! */
    int lift_ok = (out_cas[200u * 1920u + 100u] > 36u && out_raw[200u * 1920u + 100u] == 32u);
    /* Dark-Chroma filter damps UV peak-to-trough ripple (bytes 124 vs 126: 140 vs 120 -> 20 in Raw, 5 in Filtered)! */
    uint8_t *cas_uv = out_cas + 1920u * 1080u;
    uint8_t *raw_uv = out_raw + 1920u * 1080u;
    int dark_ripple_cas = abs((int)cas_uv[100u * 1920u + 124u] - (int)cas_uv[100u * 1920u + 126u]);
    int dark_ripple_raw = abs((int)raw_uv[100u * 1920u + 124u] - (int)raw_uv[100u * 1920u + 126u]);

    free(in720);
    free(out_cas);
    free(out_raw);
    if (!lift_ok || !(dark_ripple_cas < dark_ripple_raw)) return 54;

    printf("AVATAR_V2_ALL_UPGRADES_OK\\n");
    return 0;
}
""",
        encoding="utf-8",
    )
    comp = subprocess.run(
        [str(clang), "-O2", "-Wall", "-Wextra", "-Werror", "-I", str(REPO / "device/avatar-ofdm"), str(c_file), "-o", str(exe_file)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert comp.returncode == 0, comp.stderr
    run = subprocess.run([str(exe_file)], capture_output=True, text=True, timeout=15)
    assert run.returncode == 0, f"rc={run.returncode} out={run.stdout} err={run.stderr}"
    assert "AVATAR_V2_ALL_UPGRADES_OK" in run.stdout


def test_brick_safety_rejects_non_n3_and_unverified_firmware(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = StreamConfig()
    ws = WalksnailConfig()

    # Reject Goggles 3, Integra, Goggles 2, Goggles V2, and disconnected/unknown headsets
    for bad_dev, fam in [
        ("", "unknown"),
        ("e3t_zv902", "goggles_3"),
        ("e3t_zv901", "integra"),
        ("e3t_zv900", "goggles_2"),
        ("wm150_gls", "goggles_v2"),
    ]:
        monkeypatch.setattr(
            "openn3display.walksnail.detect_primary_goggle",
            lambda _c, d=bad_dev, f=fam: DetectedGoggle(family=f, device_id=d, firmware="01.00.1600"),  # type: ignore[arg-type]
        )
        ok, msg = install_and_save_walksnail_on_n3(ws, cfg)
        assert not ok and "BRICK-SAFETY BLOCK" in msg
        ok2, msg2 = trigger_walksnail_action_on_n3("start", ws, cfg)
        assert not ok2 and "BRICK-SAFETY BLOCK" in msg2

    # Reject N3 on unverified firmware != 01.00.0900
    monkeypatch.setattr(
        "openn3display.walksnail.detect_primary_goggle",
        lambda _c: DetectedGoggle(family="n3", device_id="e3t_zv300", firmware="01.00.1000"),
    )
    ok3, msg3 = install_and_save_walksnail_on_n3(ws, cfg)
    assert not ok3 and "01.00.0900" in msg3

    # PR #93 Build-Number Authority: even if dji.prop.external_version still claims 01.00.09.00 on a
    # 01.00.1000 N3 (build 32056), _probe_adb_serial resolves firmware="01.00.1000" from INC=32056!
    from openn3display.goggles_detect import _probe_adb_serial

    def _fake_1000_stale_prop(_args: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            _args,
            0,
            stdout="DEV=e3t_zv300\nBLD=01.00.09.00\nINC=32056\nFW0=01.00.09.00\nN3MOD=0\n",
            stderr="",
        )

    det_stale = _probe_adb_serial("adb", "N3FAKE1000", runner=_fake_1000_stale_prop)
    assert det_stale is not None and det_stale.firmware == "01.00.1000"


def test_mod_n3_menu_ids_have_zero_collisions_and_clear_options_bit() -> None:
    src = (REPO / "device" / "analog-sdr" / "mod_n3_menu.c").read_text(encoding="utf-8")
    defs = {
        name: int(val, 0)
        for name, val in re.findall(r"^#define\s+(ID_[A-Z0-9_]+)\s+(0x[0-9a-fA-F]+|\d+)", src, re.M)
    }
    assert {"ID_AVATAR_MENU", "ID_AVATAR_BIND", "ID_AVATAR_LAT", "ID_AVATAR_IMG", "ID_AVATAR_ASPECT", "ID_AVATAR_SHARP"} <= set(defs)
    custom_ids = {k: v for k, v in defs.items() if k not in ("ID_OPTIONS", "ID_DJI_RACE_MODE")}
    # Every custom menu/row ID must have bit 0x010 == 0 so `(id | ID_OPTIONS)` never collides!
    bad_bit = {k: hex(v) for k, v in custom_ids.items() if (v & 0x010) != 0}
    assert bad_bit == {}
    assert len(set(custom_ids.values())) == len(custom_ids), "Duplicate menu enum_id detected!"


def test_walksnail_i18n_and_upstream_radar_license_firewall() -> None:
    for code in i18n.VALID_LANGUAGES:
        lbl = i18n.tr("nav.Walksnail", lang=code)
        assert lbl and lbl != "nav.Walksnail"

    all_repos = load_tracked_repos()
    ws_repos = filter_walksnail_repos(all_repos)
    by_id = {r.repo_id: r for r in ws_repos}
    assert {
        "sparrow2_research_mit",
        "open8030_mit",
        "artosyn_re_spec",
        "fpvos_gpl3",
        "pandoraos_gpl3",
        "walksnail_vrx_uart_mit",
        "open_avatar_watch",
        "openofdm_fpvos_watch",
        "openofdm_watch",
    } <= set(by_id)

    # Strict AGPL-3.0 firewall check
    for wid in ("open_avatar_watch", "openofdm_fpvos_watch", "openofdm_watch"):
        assert not by_id[wid].can_adopt_code
        assert by_id[wid].policy == "concept_watch_only_never_copy_code"

    # MIT / GPL-3.0 direct-adopt check
    for aid in ("sparrow2_research_mit", "open8030_mit", "fpvos_gpl3", "pandoraos_gpl3", "walksnail_vrx_uart_mit"):
        assert by_id[aid].can_adopt_code

    rep_txt = format_walksnail_radar_summary([RepoUpdateReport(tracked=r, status="up_to_date") for r in ws_repos])
    assert "Walksnail & DSP Radar:" in rep_txt and "AGPL Watch-Only" in rep_txt
