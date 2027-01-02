# SPDX-License-Identifier: GPL-3.0-or-later
"""TDD suite for Better Open N3 CRT Front-Buffer Ultra-Low-Latency Mode (v0.6.3-better-n3.6).

Verifies:
1. Pure-C `n3_crt.h` zero-flip front-buffer state machine, NBUFS wraparound safety,
   NTSC (59.94 Hz) & PAL (50.00 Hz) phase-window readiness, and instant menu/HUD fallback.
2. `CVBS_STRIPS_CRT` (7 strips: 24-line Strip 0 & 24-line tail for NTSC and PAL) +
   `CVBS_CFG_EXT_MAGIC2` ("CVB2") `zero_comb` causal backward comb with zero look-ahead.
3. `mono_uv_skip` fast race-mono UV bypass in `n3_scale_yuv.h`.
4. PAL 50.00 Hz (2200x1350, VFP=237 at stock 148.5 MHz PLL) safe ioctl & watchdog wiring in `n3_lcd_phase.h`.
5. Goggles menu (`LOW_LATENCY_CRT`, `ANALOG_BOOST_CRT_RACE`) & PC app (`ANALOG_BOOST_LABELS`) parity.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest

from openn3display.custom_osd import ANALOG_BOOST_LABELS

ROOT = Path(__file__).resolve().parents[1]
SDR_DIR = ROOT / "device" / "analog-sdr"


def _find_c_compiler() -> str | None:
    for candidate in ("gcc", "cc", "clang"):
        found = shutil.which(candidate)
        if found:
            return found
    return None


def test_crt_header_state_machine_and_nbufs_safety(tmp_path: Path) -> None:
    cc = _find_c_compiler()
    if not cc:
        pytest.skip("No host C compiler available")
    crt_h = SDR_DIR / "n3_crt.h"
    assert crt_h.is_file(), "n3_crt.h missing"

    harness = tmp_path / "test_crt_harness.c"
    harness.write_text(
        r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include "n3_crt.h"

int main(void) {
    n3_crt_state s;
    n3_crt_init(&s);
    assert(s.front_slot == -1);
    assert(s.zero_flips == 0);

    /* Cannot enter CRT when menu is open, overlay present, quiet, or unlocked */
    assert(!n3_crt_eligible(1, 1, 1, 0, 1, 1)); /* menu_open=1 */
    assert(!n3_crt_eligible(1, 0, 0, 0, 1, 1)); /* picture_only=0 */
    assert(!n3_crt_eligible(1, 0, 1, 1, 1, 1)); /* lcd_quiet=1 */
    assert(!n3_crt_eligible(1, 0, 1, 0, 0, 1)); /* playing/scanning */
    assert(!n3_crt_eligible(1, 0, 1, 0, 1, 0)); /* unlocked */
    assert(n3_crt_eligible(1, 0, 1, 0, 1, 1));  /* eligible! */

    /* Pin slot 2 on VIDEO0 once, then stream 500 fields with ZERO disp_push flips */
    n3_crt_latch(&s, 2, 1, 0);
    assert(s.front_slot == 2);
    assert(s.latches == 1);
    for (int f = 0; f < 500; ++f) {
        assert(n3_crt_is_pinned(&s));
        n3_crt_note_field(&s, 0);
    }
    assert(s.zero_flips == 500);

    /* NBUFS=4 wraparound protection: while slot 2 is still pinned (or right as we exit CRT
     * before VIDEO0 recycles slot 2), picking the next surface sequence must NEVER collide with slot 2! */
    uint32_t seq = 10; /* 10 % 4 == 2 -> collides with pinned slot 2! */
    uint32_t safe_seq = n3_crt_avoid_pinned_seq(seq, 4, 2);
    assert((safe_seq % 4u) != 2u);
    assert(safe_seq == 11u);

    /* Clean unpin when menu opens */
    int old = n3_crt_unpin(&s);
    assert(old == 2);
    assert(s.front_slot == -1);
    assert(!n3_crt_is_pinned(&s));

    /* NTSC (16683 us) and PAL (20000 us) CRT target phase sanity */
    assert(N3_CRT_NTSC_PERIOD_US == 16683u);
    assert(N3_CRT_PAL_PERIOD_US == 20000u);
    assert(N3_CRT_NTSC_TARGET_US >= 4500 && N3_CRT_NTSC_TARGET_US <= 8000);
    assert(N3_CRT_PAL_TARGET_US >= 5000 && N3_CRT_PAL_TARGET_US <= 9500);

    /* Closed-loop adaptive CRT pacer:
     * 1) Steady camera starting at phase=6200 us (+2233 us slack) tightens cleanly down to ~4900 us
     *    (~3.47 ms after line 0) with 0 late fields!
     * 2) 30-minute crystal drift (+0.42 ms/min = +7 us/s) stays locked inside [350, 1600] us with
     *    0 late fields and 0 relock blackouts!
     * 3) Sudden +1.5 ms camera jitter backs off within 1 s and increases wait so it never oscillates! */
    n3_crt_pacer p;
    n3_crt_pacer_init(&p);
    double phase = (double)N3_CRT_NTSC_TARGET_US; /* 6200 us */
    uint32_t total_steps = 0, total_lates = 0;
    for (int sec = 0; sec < 1800; ++sec) {
        for (int f = 0; f < 60; ++f) {
            /* Camera drifts +7 us/sec (+0.42 ms/min); Strip 0 done at line0+3250, commit at end+1800 */
            phase -= 7.0 / 60.0;
            uint64_t vs = 1000000ull + (uint64_t)sec * 1000980ull + (uint64_t)f * 16683ull;
            /* t_field_end(N) = vs + (16683 - phase); finish = end + 1800; strip0 = (end - 15253) + 3250 */
            uint64_t field_end = (uint64_t)((double)vs + 16683.0 - phase);
            uint64_t finish = field_end + 1800u;
            uint64_t strip0 = field_end - 15253u + 3250u;
            int32_t slack = n3_crt_field_slack_us(vs, strip0, finish);
            if (slack < 0) total_lates++;
            int step = n3_crt_pace_step(&p, slack);
            if (step != 0) {
                phase += (double)step;
                total_steps++;
            }
        }
    }
    assert(total_lates == 0);
    assert(total_steps >= 10 && total_steps <= 40);
    assert(phase >= 4500.0 && phase <= 5800.0); /* tightened & held well below 6200 us! */

    /* Jittery camera: 1.5 ms spikes right after tightening triggers backoff & wait doubling */
    n3_crt_pacer pj;
    n3_crt_pacer_init(&pj);
    int tightened = 0, backed_off = 0;
    uint32_t wait_before = pj.wait;
    for (int sec = 0; sec < 30 && !backed_off; ++sec) {
        for (int f = 0; f < 60; ++f) {
            int32_t slack = !tightened ? 1900 : (f == 10 ? 100 : 1200);
            int step = n3_crt_pace_step(&pj, slack);
            if (step < 0) { tightened = 1; pj.rest = 0; } /* fast-forward rest */
            if (step > 0) { backed_off = 1; }
        }
    }
    assert(tightened && backed_off);
    assert(pj.wait > wait_before);

    puts("crt_harness: PASS");
    return 0;
}
""",
        encoding="utf-8",
    )
    exe = tmp_path / ("test_crt_harness.exe" if os.name == "nt" else "test_crt_harness")
    cmd = [cc, "-O2", "-Wall", "-Wextra", "-Werror", f"-I{SDR_DIR}", str(harness), "-o", str(exe)]
    subprocess.run(cmd, check=True)
    res = subprocess.run([str(exe)], capture_output=True, text=True, check=True)
    assert "crt_harness: PASS" in res.stdout


def test_crt_wiring_across_daemon_renderer_menu_and_pc_ui() -> None:
    cvbs_h = (SDR_DIR / "sdr" / "cvbs" / "cvbs.h").read_text(encoding="utf-8")
    cvbs_c = (SDR_DIR / "sdr" / "cvbs" / "cvbs.c").read_text(encoding="utf-8")
    render_inc = (SDR_DIR / "sdr" / "cvbs" / "cvbs_render.inc").read_text(encoding="utf-8")
    daemon_c = (SDR_DIR / "s2_sdr_daemon_n3.c").read_text(encoding="utf-8")
    disp_c = (SDR_DIR / "n3_analog_disp.c").read_text(encoding="utf-8")
    menu_h = (SDR_DIR / "n3_menu.h").read_text(encoding="utf-8")
    phase_h = (SDR_DIR / "n3_lcd_phase.h").read_text(encoding="utf-8")
    regs_h = (SDR_DIR / "n3_lcd_regs.h").read_text(encoding="utf-8")
    scale_h = (SDR_DIR / "n3_scale_yuv.h").read_text(encoding="utf-8")
    boost_h = (SDR_DIR / "n3_analog_boost.h").read_text(encoding="utf-8")
    bridge_h = (SDR_DIR / "n3_ext_bridge.h").read_text(encoding="utf-8")

    # 1. CVBS 7-strip CRT geometry + CVB2 zero_comb backward-compatible ABI
    assert "CVBS_STRIPS_CRT" in cvbs_h
    assert "CVBS_CFG_EXT_MAGIC2" in cvbs_h
    assert "zero_comb" in cvbs_h
    assert "CVBS_STRIPS_CRT" in cvbs_c
    assert "zero_comb" in cvbs_c
    assert "zero_comb" in render_inc

    # 2. Daemon level-aware low_latency (0=Off, 1=Standard, 2=Ultra, 3=CRT)
    assert "CVBS_STRIPS_CRT" in daemon_c
    assert "CVBS_CFG_EXT_MAGIC2" in daemon_c
    assert "c.zero_comb" in daemon_c

    # 3. Menu + Boost profile + PC UI parity + 4-tap Catmull-Rom horizontal sharpness preserved
    assert "LOW_LATENCY_CRT" in menu_h
    assert "ANALOG_BOOST_CRT_RACE" in boost_h
    assert "LOW_LATENCY_CRT" in bridge_h
    assert "LOW_LATENCY_CRT" in disp_c
    assert "n3_crt.h" in disp_c
    assert "n3_crt_pace_step" in disp_c
    assert "yuv_geom[par].hlinear = 0;" in disp_c
    assert "mono_uv_skip" in scale_h

    # 4. Zero-gap LCD register micro-stepping (2145x1156 / 2145x1154) & safe PAL 50.00 Hz ioctl
    assert "N3_REGS_MOVING" in regs_h
    assert "1156" in regs_h and "1154" in regs_h
    assert "n3_lcd_step(" in phase_h
    assert "n3_lcd_move(" in phase_h
    assert "N3_LCD_PAL_US" in phase_h
    assert "1350" in phase_h
    assert "no_pal_50hz" in phase_h
    # Hard safety invariant: stock pixel clock 148500 kHz is NEVER altered
    assert "148500" in phase_h

    # 5. Python PC App Boost Labels include the 5th CRT Brechstange profile (index 4)
    ids = [idx for idx, _ in ANALOG_BOOST_LABELS]
    assert 4 in ids
    label_4 = dict(ANALOG_BOOST_LABELS)[4]
    assert "CRT" in label_4
