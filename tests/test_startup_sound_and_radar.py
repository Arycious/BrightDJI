# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit & brick-safety tests for BrightDJI Custom Startup-Sound Studio and 21-Repo Upstream Radar."""

from __future__ import annotations

import io
import math
from pathlib import Path
import struct
import subprocess
import wave

import pytest

from openn3display import ecosystem_radar, startup_sound


def test_all_16_builtin_startup_sound_presets_compile_cleanly() -> None:
    assert len(startup_sound.SOUND_PRESETS) == 16
    assert startup_sound.SOUND_PRESETS[0].key == "bright_official"
    assert "Solar Drift" in startup_sound.SOUND_PRESETS[0].label
    assert startup_sound.SOUND_PRESETS[1].key == "bright_race_now"
    assert startup_sound.SOUND_PRESETS[2].key == "cyber_dawn"
    assert startup_sound.SOUND_PRESETS[3].key == "horizon_pulse"
    for preset in startup_sound.SOUND_PRESETS:
        cfg = startup_sound.StartupSoundConfig(preset_key=preset.key, custom_rtttl=preset.rtttl, volume_pct=65)
        title, notes, wav_bytes = startup_sound.compile_sound_config(cfg, include_voice=False)
        assert title
        assert 1 <= len(notes) <= startup_sound.MAX_NOTES
        assert sum(n.duration_ms for n in notes) <= startup_sound.MAX_DURATION_MS
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            assert wf.getnchannels() == 2
            assert wf.getsampwidth() == 2
            assert wf.getframerate() == 48_000
            assert wf.getnframes() > 500

    # Verify flagship BRIGHT Solar Drift uses warm mid-low 392->880 Hz ramp + dynamic duty & soft piezo sim
    title_s, bright_notes, _ = startup_sound.compile_sound_config(
        startup_sound.StartupSoundConfig(preset_key="bright_official"), include_voice=False
    )
    assert title_s == "BRIGHT Solar Drift"
    sh = startup_sound.build_buzzer_shell_script(bright_notes, volume_pct=65)
    assert "test_buzzer -c 392 12 " in sh and "test_buzzer -c 880 26 " in sh
    duties = [int(ln.split()[3]) for ln in sh.splitlines() if "test_buzzer -c " in ln]
    assert duties == [12, 17, 23, 26]  # exact smooth sunrise PWM duty ramp!
    piezo_wav = startup_sound.synthesize_piezo_sim_wav(bright_notes, volume_pct=65)
    with wave.open(io.BytesIO(piezo_wav), "rb") as wf:
        assert wf.getframerate() == 48_000 and wf.getnframes() > 40_000


def test_bright_boot_logo_asset_exists_and_installs_safely_all_goggles(tmp_path: Path) -> None:
    logo = startup_sound.bundled_boot_logo_path()
    bg = startup_sound.bundled_custom_bg_path()
    assert logo.is_file() and logo.stat().st_size > 20_000
    assert bg.is_file() and bg.stat().st_size > 20_000
    assert startup_sound.probe_jpeg_dimensions(logo) == (1920, 1080)
    assert startup_sound.probe_jpeg_dimensions(bg) == (1920, 1080)

    # Verify 2304x1080 mirrored-edge screensaver builder on Windows
    import sys

    if sys.platform == "win32":
        idle_out = startup_sound.prepare_idle_screensaver_2304x1080(logo, tmp_path / "idle_2304.jpg")
        assert startup_sound.probe_jpeg_dimensions(idle_out) == (2304, 1080)

    for dev_id, expected_dsts in (
        ("e3t_zv300", ("/data/dji/bright_boot_logo.jpg", "/data/dji/bright_idle_logo.jpg", "/data/dji/bright_custom_bg.jpg")),
        ("e3t_zv901", ("/blackbox/halo/extern_bitmap/background_disconnect.jpg", "/blackbox/halo/wallpapers/BRIGHT_Logo.jpg")),
        ("e3t_zv902", ("/data/local/tmp/odji/bg/bright_home.jpg", "/data/local/tmp/odji/bg/bright_idle.jpg")),
        ("wm150_gls", ("/blackbox/bright_boot_logo.jpg", "/blackbox/bright_custom_bg.jpg")),
    ):
        cmds: list[list[str]] = []

        def fake_runner(cmd: list[str], timeout: float = 10.0) -> subprocess.CompletedProcess:
            cmds.append(cmd)
            if cmd[1:] == ["devices"]:
                return subprocess.CompletedProcess(cmd, 0, "List of devices attached\nS1\tdevice\n", "")
            if len(cmd) >= 5 and "DEV=$(getprop ro.product.device)" in cmd[4]:
                return subprocess.CompletedProcess(cmd, 0, f"DEV={dev_id}\nHALO=1\n", "")
            return subprocess.CompletedProcess(cmd, 0, "HALO=1\nLOGO_OK\nUNDO_OK\n", "")

        ok_i, msg_i = startup_sound.install_boot_logo_on_goggles(adb_exe="adb", runner=fake_runner)
        assert ok_i, msg_i
        ok_r, msg_r = startup_sound.restore_stock_boot_logo_on_goggles(adb_exe="adb", runner=fake_runner)
        assert ok_r, msg_r
        joined = "\n".join(" ".join(c) for c in cmds)
        for dst in expected_dsts:
            assert dst in joined
        assert "halo_boot.sh" not in joined
        assert "remount" not in joined
        push_targets = [c[-1] for c in cmds if "push" in c]
        assert push_targets and all(not t.startswith(("/vendor", "/system", "/boot")) for t in push_targets)


def test_custom_png_wallpaper_auto_converts_to_1920x1080_and_supports_open_source_goggles2(tmp_path: Path) -> None:
    """Verify ANY vertical PNG is center-cropped cleanly to 1920x1080 JPEG and deploys without HaloOS on Goggles 2."""
    import sys

    if sys.platform != "win32":
        pytest.skip("GDI+ PNG->JPEG conversion test runs on Windows")

    # Create a real vertical 600x900 PNG via System.Drawing so we test the real conversion pipeline end-to-end
    src_png = tmp_path / "vertical_phone_photo.png"
    ps_make = (
        "Add-Type -AssemblyName System.Drawing; "
        "$b = New-Object System.Drawing.Bitmap(600, 900); "
        "$g = [System.Drawing.Graphics]::FromImage($b); "
        "$g.Clear([System.Drawing.Color]::FromArgb(20, 45, 90)); "
        "$g.Dispose(); "
        f"$b.Save('{str(src_png).replace(chr(39), chr(39)*2)}', [System.Drawing.Imaging.ImageFormat]::Png); "
        "$b.Dispose()"
    )
    mk = subprocess.run(["powershell", "-NoProfile", "-Command", ps_make], capture_output=True, text=True)
    assert mk.returncode == 0 and src_png.is_file()

    out_jpg = startup_sound.prepare_custom_wallpaper_1080p(src_png, tmp_path / "out_1080p.jpg")
    assert out_jpg.is_file()
    assert startup_sound.probe_jpeg_dimensions(out_jpg) == (1920, 1080)

    # Also verify 100 % Open-Source Goggles 2 (HALO=0 -> OpenG2 / OpenDJI path, ZERO HaloOS!)
    cmds: list[list[str]] = []

    def fake_g2_opensource(cmd: list[str], timeout: float = 10.0) -> subprocess.CompletedProcess:
        cmds.append(cmd)
        if cmd[1:] == ["devices"]:
            return subprocess.CompletedProcess(cmd, 0, "List of devices attached\nG2OS\tdevice\n", "")
        if len(cmd) >= 5 and "DEV=$(getprop ro.product.device)" in cmd[4]:
            return subprocess.CompletedProcess(cmd, 0, "DEV=e3t_zv900\nHALO=0\n", "")
        if len(cmd) >= 5 and "[ -d /blackbox/halo ]" in cmd[4]:
            return subprocess.CompletedProcess(cmd, 0, "HALO=0\n", "")
        return subprocess.CompletedProcess(cmd, 0, "LOGO_OK\nUNDO_OK\nG2_OS_SND_OK\nHALO_UNDO_OK\n", "")

    ok_w, msg_w = startup_sound.install_boot_logo_on_goggles(logo_path=src_png, adb_exe="adb", runner=fake_g2_opensource)
    assert ok_w, msg_w
    assert "OpenDJI/OpenG2" in msg_w

    ok_s, msg_s = startup_sound.install_startup_sound_on_goggles(
        startup_sound.StartupSoundConfig(preset_key="bright_official"),
        adb_exe="adb",
        runner=fake_g2_opensource,
    )
    assert ok_s, msg_s
    assert "100 % Open-Source" in msg_s

    joined = "\n".join(" ".join(c) for c in cmds)
    assert "/data/local/tmp/odji/bg/bright_home.jpg" in joined
    assert "/data/dji/brightdji_startup_sound.sh" in joined
    assert "/blackbox/halo/extern_bitmap" not in joined
    assert "halo_boot.sh" not in joined
    push_targets = [c[-1] for c in cmds if "push" in c]
    assert push_targets and all(not t.startswith(("/vendor", "/system", "/boot")) for t in push_targets)


def test_rtttl_parser_handles_bluejay_melodies_and_clamps_runaway_inputs() -> None:
    # Real Bluejay / BLHeli_32 style melody with sharps, dotted notes, octaves, and rests
    title, notes = startup_sound.parse_rtttl("TopQuad:d=8,o=5,b=160:16c#,8e.,16p,4a6.")
    assert title == "TopQuad"
    assert len(notes) == 4
    assert notes[0].freq_hz > 500
    assert notes[2].freq_hz == 0  # rest
    assert notes[3].freq_hz > 1500

    # Runaway 200-note string must clamp strictly to MAX_NOTES and MAX_DURATION_MS
    huge = "Runaway:d=2,o=5,b=60:" + ",".join(["c6"] * 200)
    _, clamped = startup_sound.parse_rtttl(huge)
    assert len(clamped) <= startup_sound.MAX_NOTES
    assert sum(e.duration_ms for e in clamped) <= startup_sound.MAX_DURATION_MS

    with pytest.raises(ValueError):
        startup_sound.parse_rtttl("")
    with pytest.raises(ValueError):
        startup_sound.parse_rtttl("Bad:d=8,o=5,b=120:xyz99")


def test_custom_wav_import_resamples_to_48k_stereo_and_extracts_buzzer_pitch(tmp_path: Path) -> None:
    # Generate a 22050 Hz mono 16-bit WAV with a pure 880 Hz tone (0.36 s)
    sr_in = 22_050
    n_samp = int(sr_in * 0.36)
    pcm_in = bytearray()
    for i in range(n_samp):
        s = int(20000 * math.sin(2.0 * math.pi * 880.0 * i / sr_in))
        pcm_in.extend(struct.pack("<h", s))
    src_wav = tmp_path / "custom_chime.wav"
    with wave.open(str(src_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr_in)
        wf.writeframes(bytes(pcm_in))

    out_wav, notes = startup_sound.load_and_convert_custom_wav(src_wav, volume_pct=70)
    with wave.open(io.BytesIO(out_wav), "rb") as wf:
        assert (wf.getnchannels(), wf.getsampwidth(), wf.getframerate()) == (2, 2, 48_000)
        assert abs(wf.getnframes() - int(48_000 * 0.36)) <= 50

    audible = [n for n in notes if n.freq_hz > 0]
    assert audible and all(820 <= n.freq_hz <= 940 for n in audible)


def test_buzzer_shell_script_enforces_charger_silence_and_once_per_boot_lock() -> None:
    _, notes = startup_sound.parse_rtttl(startup_sound.SOUND_PRESETS[0].rtttl)
    sh = startup_sound.build_buzzer_shell_script(notes, volume_pct=65, wav_fallback_path="/blackbox/test.wav")
    assert "[Cc][Hh][Aa][Rr][Gg][Ee][Rr]*)" in sh
    assert '/sys/devices/platform/soc/soc:bootmode/bootmode' in sh
    assert "startup_snd_${BID}.done" in sh
    assert "/system/bin/test_buzzer -c " in sh
    assert "/system/bin/tinyplay" in sh


@pytest.mark.parametrize(
    ("dev_id", "extra_probe", "expected_marker"),
    [
        ("e3t_zv300", "", "/data/dji/brightdji_startup_sound.sh"),
        ("e3t_zv901", "HALO=1", "/blackbox/halo/.halo_boot_v2.wav"),
        ("e3t_zv900", "HALO=1", "/blackbox/halo/.halo_boot_v2.wav"),
        ("wm150_gls", "W=1", "dinitctl -u enable brightdji-startup-sound"),
        ("e3t_zv902", "PERSIST=1", "/data/dji/brightdji_startup_sound.sh"),
    ],
)
def test_startup_sound_install_and_restore_all_5_goggles_zero_forbidden_writes(
    dev_id: str,
    extra_probe: str,
    expected_marker: str,
) -> None:
    cmds: list[list[str]] = []

    def fake_runner(cmd: list[str], timeout: float = 10.0) -> subprocess.CompletedProcess:
        cmds.append(cmd)
        if cmd[1:] == ["devices"]:
            return subprocess.CompletedProcess(cmd, 0, "List of devices attached\nSER1\tdevice\n", "")
        if len(cmd) >= 5 and "DEV=$(getprop ro.product.device)" in cmd[4]:
            return subprocess.CompletedProcess(cmd, 0, f"DEV={dev_id}\nFW0=01.00.1600\nHALO=1\nWTFOS=1\n", "")
        if len(cmd) >= 5 and cmd[3] == "shell":
            out = f"{extra_probe}\nN3_SND_OK\nHALO_SND_OK\nV2_SND_OK\nG3_SND_OK\nRM_OK\nHALO_UNDO_OK\nV2_UNDO_OK\n"
            return subprocess.CompletedProcess(cmd, 0, out, "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    cfg = startup_sound.StartupSoundConfig(preset_key="fighter_hud")
    ok_t, msg_t = startup_sound.test_play_startup_sound_on_goggles(cfg, adb_exe="adb", runner=fake_runner)
    assert ok_t, msg_t

    ok_i, msg_i = startup_sound.install_startup_sound_on_goggles(cfg, adb_exe="adb", runner=fake_runner)
    assert ok_i, msg_i

    ok_r, msg_r = startup_sound.restore_stock_startup_sound_on_goggles(adb_exe="adb", runner=fake_runner)
    assert ok_r, msg_r

    joined = "\n".join(" ".join(c) for c in cmds)
    assert expected_marker in joined
    # Hard brick-safety assertions across ALL 5 goggles:
    assert "halo_boot.sh" not in joined
    assert "remount" not in joined
    assert "/dev/block" not in joined
    push_targets = [c[-1] for c in cmds if "push" in c]
    assert push_targets
    assert all(not t.startswith(("/vendor", "/system", "/boot")) for t in push_targets)


def test_goggles_3_volatile_session_refuses_persistent_emmc_write() -> None:
    def fake_runner(cmd: list[str], timeout: float = 10.0) -> subprocess.CompletedProcess:
        if cmd[1:] == ["devices"]:
            return subprocess.CompletedProcess(cmd, 0, "List of devices attached\nG3STOCK\tdevice\n", "")
        if len(cmd) >= 5 and "DEV=$(getprop ro.product.device)" in cmd[4]:
            return subprocess.CompletedProcess(cmd, 0, "DEV=e3t_zv902\nFW0=01.00.1600\n", "")
        if len(cmd) >= 5 and "PERSIST=" in cmd[4]:
            return subprocess.CompletedProcess(cmd, 0, "PERSIST=0\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    ok, msg = startup_sound.install_startup_sound_on_goggles(
        startup_sound.StartupSoundConfig(), adb_exe="adb", runner=fake_runner
    )
    assert not ok
    assert "Live auf Brille testen" in msg


def test_upstream_repos_manifest_covers_all_5_goggles_and_enforces_agpl_firewall(tmp_path: Path) -> None:
    tracked = ecosystem_radar.load_tracked_repos()
    assert len(tracked) >= 21

    covered_goggles = {g for r in tracked for g in r.goggles}
    assert covered_goggles == {"n3", "goggles_3", "goggles_2", "integra", "goggles_v2"}

    # Every AGPL-3.0 repo MUST have can_adopt_code == False!
    agpl_repos = [r for r in tracked if r.license_spdx.startswith("AGPL")]
    assert len(agpl_repos) >= 2
    assert all(not r.can_adopt_code for r in agpl_repos)

    # Simulate an incoming high-value commit on LAP87/OpenDJI and an AGPL commit on tinkerglass
    odji = next(r for r in tracked if r.repo == "LAP87/OpenDJI")
    tg = next(r for r in tracked if r.repo == "tinkerglass-org/tinkerglass")

    rep_odji = ecosystem_radar.evaluate_repo_commits(
        odji,
        [
            {"sha": "999999999999", "commit": {"committer": {"date": "2026-12-26"}, "message": "feat(sdr): unlock G3 1600 low-latency VSYNC"}},
            {"sha": odji.baseline_sha, "commit": {"committer": {"date": "2026-12-25"}, "message": "prev"}},
        ],
    )
    assert rep_odji.status == "updates_available"
    assert rep_odji.has_high_value_update is True
    assert "ADOPT-KANDIDAT" in rep_odji.recommendation

    rep_tg = ecosystem_radar.evaluate_repo_commits(
        tg,
        [{"sha": "888888888888", "commit": {"committer": {"date": "2026-12-26"}, "message": "feat: new G3 osd"}}],
    )
    assert rep_tg.status == "updates_available"
    assert "WATCH-ONLY (AGPL-3.0): KEINEN Code kopieren" in rep_tg.recommendation

    summary = ecosystem_radar.format_radar_summary([rep_odji, rep_tg])
    assert "[HIGH-VALUE]" in summary and "[WATCH-ONLY AGPL]" in summary

    # Test acknowledge_repo_baseline on a temporary copy
    tmp_manifest = tmp_path / "upstream_repos.json"
    tmp_manifest.write_bytes(ecosystem_radar.manifest_path().read_bytes())
    assert ecosystem_radar.acknowledge_repo_baseline("LAP87/OpenDJI", "999999999999", "2026-12-26", path=tmp_manifest)
    reloaded = next(r for r in ecosystem_radar.load_tracked_repos(tmp_manifest) if r.repo == "LAP87/OpenDJI")
    assert reloaded.baseline_sha == "999999999999"


def test_i18n_supports_all_10_languages_completely() -> None:
    from openn3display import i18n

    assert len(i18n.LANGUAGES) == 10
    assert set(i18n.VALID_LANGUAGES) == {"de", "en", "es", "fr", "it", "pl", "pt", "tr", "zh", "ja"}
    base_keys = set(i18n.STRINGS["de"].keys())
    assert len(base_keys) >= 50
    for code in i18n.VALID_LANGUAGES:
        i18n.set_language(code)
        assert i18n.get_language() == code
        assert i18n.language_display(code)
        for key in base_keys:
            val = i18n.tr(key)
            assert val and val != key, f"Missing translation {code}:{key}"
    i18n.set_language("de")


def test_o4_grap_osd_never_punches_transparent_holes_and_restores_patches() -> None:
    osd_hdr = (Path(__file__).resolve().parents[1] / "device" / "analog-sdr" / "n3_o4_grap_osd.h").read_text(
        encoding="utf-8"
    )
    # Regression guard: NEVER erase GRAP0 rectangles with 0x00000000u (which cut BATTERY FULL / * * * / NOT DISARMED in half)
    code_only = "\n".join(ln for ln in osd_hdr.splitlines() if not ln.lstrip().startswith(("*", "/*")))
    assert "0x00000000u" not in code_only
    assert "n3_o4_blend_px" in osd_hdr
    assert "n3_o4_patch_begin" in osd_hdr
    assert "n3_o4_restore_patch_if_untouched" in osd_hdr


def test_mod_n3_menu_so_exports_fopen_access_stat_for_libimageloader() -> None:
    so_path = Path(__file__).resolve().parents[1] / "device" / "prebuilt" / "analog" / "mod_n3_menu.so"
    b = so_path.read_bytes()
    e_shoff = struct.unpack_from("<Q", b, 0x28)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", b, 0x3A)
    shdrs = [struct.unpack_from("<IIQQQQIIQQ", b, e_shoff + i * e_shentsize) for i in range(e_shnum)]
    shstr = b[shdrs[e_shstrndx][4] : shdrs[e_shstrndx][4] + shdrs[e_shstrndx][5]]

    defined_globals: set[str] = set()
    for sh in shdrs:
        end0 = shstr.index(0, sh[0])
        if shstr[sh[0] : end0] == b".dynsym":
            sym_data = b[sh[4] : sh[4] + sh[5]]
            str_sh = shdrs[sh[6]]
            dynstr = b[str_sh[4] : str_sh[4] + str_sh[5]]
            for off in range(0, len(sym_data), 24):
                st_name, st_info, _st_other, st_shndx, _st_val, _st_sz = struct.unpack_from("<IBBHQQ", sym_data, off)
                bind = st_info >> 4
                if st_shndx != 0 and bind == 1 and st_name:  # STB_GLOBAL and defined!
                    end = dynstr.index(0, st_name)
                    defined_globals.add(dynstr[st_name:end].decode("ascii", errors="replace"))

    for required_sym in ("fopen", "access", "faccessat", "open", "openat", "stat", "fstatat"):
        assert required_sym in defined_globals, f"mod_n3_menu.so missing exported interposer {required_sym}"


def test_custom_bg_path_persists_and_fast_boot_sequence_is_configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from openn3display import bundle, device

    fake_settings = tmp_path / "settings.json"
    monkeypatch.setattr(startup_sound, "settings_file_path", lambda: fake_settings)
    custom_img = tmp_path / "my_quad.png"
    custom_img.write_bytes(b"fake")

    cfg = startup_sound.StartupSoundConfig(preset_key="bright_official", custom_bg_path=str(custom_img))
    startup_sound.save_startup_sound_config(cfg)
    loaded = startup_sound.load_startup_sound_config()
    assert loaded.custom_bg_path == str(custom_img)

    # Fast-boot sequence checks:
    assert "sleep 10" not in device.PERSIST_SCRIPT
    assert "sleep 6" not in device.PERSIST_SCRIPT
    assert 'if [ "$EARLY" -ge 3 ]; then' in device.PERSIST_SCRIPT
    hook = bundle.BOOT_HOOK_TEXT
    assert hook.index("brightdji_startup_sound.sh") < hook.index("n3_menu_supervisor.sh")
