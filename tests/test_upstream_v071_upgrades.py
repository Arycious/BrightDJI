# SPDX-License-Identifier: GPL-3.0-or-later
"""Verification tests for the 2026-12-30 upstream v0.7.0/v0.7.1/PR#85/PR#73/OpenDJI upgrades."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ANALOG = ROOT / "device" / "analog-sdr"
SDR = ANALOG / "sdr"


def test_n3_rt_sig_host_c_harness(tmp_path: Path) -> None:
    """Compile and execute OpenN3Display v0.7.1's real-time signal 37 survival harness."""
    cc = shutil.which("gcc") or shutil.which("clang") or shutil.which("cc")
    if not cc:
        pytest.skip("Host C compiler unavailable")
    exe = tmp_path / "test_n3_rt_sig.exe"
    subprocess.run(
        [cc, "-O2", "-Wall", "-Wextra", "-Werror", "-I", str(SDR), str(SDR / "test_n3_rt_sig.c"), "-o", str(exe)],
        check=True,
        timeout=60,
    )
    res = subprocess.run([str(exe)], check=True, timeout=30, capture_output=True, text=True)
    assert "ALL PASS" in res.stdout


def test_daemon_rt_sig37_and_resume_wiring() -> None:
    src = (ANALOG / "s2_sdr_daemon_n3.c").read_text(encoding="utf-8")
    assert '#include "n3_rt_sig.h"' in src
    assert "#define SYS_rt_sigaction  134" in src
    assert "n3_rt_sig_install(set_rt_action)" in src
    assert "sys_reap_urb(" in src
    assert "N3_RETRY_EINTR(" in src
    assert 'streq(argv[i], "--resume")' in src
    assert "start_wait = !resumed;" in src
    assert 'buf_str(mp, "[perf] sig37=")' in src
    # Installs signal handler before spawning any worker threads in c_main
    main = src[src.index("int c_main("):]
    assert main.index("n3_rt_sig_install(set_rt_action)") < main.index("spawn_worker_thread(")


def test_renderer_log_pipe_and_rx_state_wiring() -> None:
    disp = (ANALOG / "n3_analog_disp.c").read_text(encoding="utf-8")
    pipe = (ANALOG / "n3_log_pipe.h").read_text(encoding="utf-8")
    assert pipe.startswith("/* SPDX-License-Identifier: GPL-3.0-or-later */")
    assert '#include "n3_log_pipe.h"' in disp
    assert "log_pipe_start();" in disp
    assert disp.index("log_pipe_start();") < disp.index("hal_init(devs)")
    assert "RX_STATE_PATH" in disp
    assert "receiver_came_back(&ic);" in disp
    assert "receiver_notice(rx_state_read(RX_STATE_PATH));" in disp
    assert "SPAWN_ACTIONS" in (ANALOG / "n3_buzzer.h").read_text(encoding="utf-8")
    assert "SPAWN_ACTIONS" in (ANALOG / "n3_dvr.h").read_text(encoding="utf-8")


def test_lk_quick_dc_and_media_player_refresh_and_receiver_watch() -> None:
    lk_h = (ANALOG / "n3_lk_load.h").read_text(encoding="utf-8")
    lk_c = (ANALOG / "n3_lk_load.c").read_text(encoding="utf-8")
    rf = (ANALOG / "s2_rf_switch.sh").read_text(encoding="utf-8")
    launcher = (ANALOG / "n3_analog_launcher.sh").read_text(encoding="utf-8")
    sup = (ANALOG / "n3_menu_supervisor.sh").read_text(encoding="utf-8")

    assert "#define LK_QUICK_DC       0x710152c8u" in lk_h
    assert "#define LK_QUICK_DC_STOCK 0x735df36eu" in lk_h
    assert "#define LK_QUICK_DC_OFF   0x735df36fu" in lk_h
    assert "no_quick_dc_off" in lk_c and "no_quick_dc_off" in rf
    assert "0x710152c8 0x735df36f" in rf
    assert "media_player_refresh()" in launcher and "media_player_refresh()" in sup
    assert "receiver_watch()" in launcher and "wait_renderer()" in launcher
    assert 'wait_renderer "$disp_pid"' in launcher
    # Verify pure LF endings on all device shell scripts
    for sh in (rf, launcher, sup):
        assert "\r" not in sh


def test_lcd_regs_dark_guard_and_post_o4_5994_recovery() -> None:
    regs = (ANALOG / "n3_lcd_regs.h").read_text(encoding="utf-8")
    phase = (ANALOG / "n3_lcd_phase.h").read_text(encoding="utf-8")
    assert "n3_regs_dark(void)" in regs
    assert "n3_regs_error(void)" in regs
    assert "if (n3_regs_dark()) return;" in regs
    assert "n3_lcd_is_o4_stock(int fd)" in phase
    assert "cur.timing[4] == 2214u" in phase and "cur.timing[9] == 1119u" in phase
    assert "done = !n3_regs_dark() && n3_regs_link_well();" in phase


def test_uninstall_cleans_leftovers_and_empty_dvr(monkeypatch) -> None:
    from openn3display.analog import AnalogController
    from openn3display.config import StreamConfig
    from openn3display.device import DeviceController

    cfg = StreamConfig(auto_enable_adb=False)
    dev = DeviceController(cfg)
    mgr = AnalogController(cfg)
    mgr.dev = dev
    calls: list[str] = []
    dji_cmds: list[str] = []

    def fake_shell(cmd: str, timeout: float = 15.0):
        calls.append(cmd)
        if "RUN=1" in cmd:
            return subprocess.CompletedProcess(["adb"], 0, "RUN=0\nV0=0\nSUP=0\n", "")
        if "MENU=1" in cmd:
            return subprocess.CompletedProcess(["adb"], 0, "MENU=0\nEXP=0\nBUNDLE=0\nSCRATCH=1\n", "")
        return subprocess.CompletedProcess(["adb"], 0, "", "")

    monkeypatch.setattr(mgr, "_has_adb", lambda: True)
    monkeypatch.setattr(dev, "shell", fake_shell)
    monkeypatch.setattr(dev, "check_persistent_root", lambda: (False, "NOT INSTALLED"))
    monkeypatch.setattr(dev, "run_in_dji_services", lambda c, timeout=15.0: (dji_cmds.append(c) or 0, ""))
    monkeypatch.setattr(dev, "restore_stock_ui", lambda: (True, "ok"))

    ok, _msg = mgr.uninstall_everything()
    assert ok is True
    assert any("grep -q OpenN3Display persist.sh" in c for c in dji_cmds)
    assert any("rmdir dvr 2>/dev/null" in c for c in calls)


def test_upstream_radar_tracks_tinkerv2() -> None:
    data = json.loads((ROOT / "tools" / "upstream_repos.json").read_text(encoding="utf-8"))
    repos = {r["repo"]: r for r in data["repos"]}
    assert "neonlightzz/tinkerv2" in repos
    assert repos["neonlightzz/tinkerv2"]["policy"] == "direct_adopt"
    assert "goggles_v2" in repos["neonlightzz/tinkerv2"]["goggles"]
