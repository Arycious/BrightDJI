# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for live N3 telemetry parsing, 5D-Stick orientation persistence, and topbar update pill."""

from __future__ import annotations

from types import SimpleNamespace

from openn3display.telemetry import LiveTelemetry, parse_goggles_telemetry, write_stick_invert


def test_parse_goggles_telemetry_extracts_crt_v2_and_lcd_phase() -> None:
    disp_log = "\n".join([
        "LCDPHASE locked 59.94006 Hz for CRT (prior phase 6320 us)",
        "LCDPHASE moved by -950 us",
        "shm3: frames=1200 fps=59.9 640x240 freq=5806MHz rssi=-48dB hsync=99% mode=1 blit_us=120 fmt=0x11 scale_us=90 work_us=1150 blit_max_us=220 work_max_us=1600 inflight=1.00 recyc_us=16683 recyc_n=0 recyc_min_us=0 lat_us=1480/1820 restage=0",
        "crt: zero_flip=119/120 latches=1 mono=0 pal=0 rem_rows=0 slack_min_us=910 late=0 steps=2",
    ])
    analog_conf = "conf_v=3\nlow_latency=3\nstick_invert=2\n"
    o4_conf = "mode=aggressive\n"
    menu_log = "n3_menu_supervisor: dji_glasses bound after 12.4 s\n"

    t = parse_goggles_telemetry(disp_log, analog_conf, o4_conf, menu_log)
    assert t.connected is True
    assert t.fps == 59.9
    assert t.freq_mhz == 5806
    assert t.rssi_db == -48
    assert t.hsync_pct == 99
    assert t.lat_p50_ms == 1.48
    assert t.lat_p95_ms == 1.82
    assert t.crt_zero_flips == 119
    assert t.crt_total == 120
    assert t.crt_slack_us == 910
    assert t.crt_late == 0
    assert t.crt_steps == 2
    assert t.stick_invert == 2
    assert t.low_latency_mode == 3
    assert t.o4_boost_mode == "aggressive"

    assert t.latency_tile == ("1.48 ms", "p95 1.82 ms · 59.9 fps")
    assert t.crt_tile == ("119/120", "Slack +0.91 ms · 2 Steps")
    assert t.lcd_tile[0] == "59.94 Hz"
    assert "moved by -950 us" in t.lcd_tile[1]
    assert t.mode_tile[0] == "O4: AGGRESSIVE"
    assert "180°" in t.mode_tile[1]


def test_parse_goggles_telemetry_handles_empty_logs_safely() -> None:
    t = parse_goggles_telemetry("", "", "")
    assert t.connected is True
    assert t.latency_tile == ("–", "Off")
    assert t.crt_tile == ("–", "Off")
    assert t.lcd_tile[0] == "60.00 Hz"
    assert t.stick_invert == 0


def test_write_stick_invert_rejects_wrong_goggle_family_and_invalid_mode() -> None:
    ok_bad, _ = write_stick_invert(SimpleNamespace(), 9)
    assert not ok_bad

    class _FakeIntegraDev:
        def run_adb(self, args: list[str], timeout: int = 5) -> SimpleNamespace:
            if "ro.product.device" in " ".join(args):
                return SimpleNamespace(returncode=0, stdout="e3t_zv901\n", stderr="")
            raise AssertionError("Must never write to non-N3 headset!")

    ok_fam, msg_fam = write_stick_invert(_FakeIntegraDev(), 2)
    assert not ok_fam
    assert "e3t_zv901" in msg_fam or "N3" in msg_fam


def test_write_stick_invert_persists_on_n3() -> None:
    calls: list[str] = []

    class _FakeN3Dev:
        def run_adb(self, args: list[str], timeout: int = 5) -> SimpleNamespace:
            cmd = " ".join(args)
            calls.append(cmd)
            if "ro.product.device" in cmd:
                return SimpleNamespace(returncode=0, stdout="e3t_zv300\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="stick_invert=1\n", stderr="")

    ok, msg = write_stick_invert(_FakeN3Dev(), 1)
    assert ok is True
    assert "Vertical" in msg
    assert any("stick_invert=1" in c for c in calls)
    assert not any("/system" in c for c in calls)
