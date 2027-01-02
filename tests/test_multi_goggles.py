# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit & safety tests for BrightDJI Multi-Goggles Stage 1 (N3, Goggles 3, Goggles 2, Integra, Goggles V2)."""

from __future__ import annotations

from pathlib import Path
import struct
import subprocess
import zlib

import pytest

from openn3display import (
    g2_stock_bridge,
    goggles_3,
    goggles_detect,
    goggles_v2,
    multi_fonts,
    rmvt_live_out,
    update,
    usb_state,
)
from openn3display.config import StreamConfig
from openn3display.device import DeviceController


def _decode_rgba_png(data: bytes) -> tuple[int, int, bytes]:
    """Verify PNG header/CRCs and decompress Filter-0 RGBA pixel data."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    off = 8
    w = h = 0
    idat_parts: list[bytes] = []
    while off < len(data):
        length, tag = struct.unpack_from(">I4s", data, off)
        payload = data[off + 8 : off + 8 + length]
        crc_got = struct.unpack_from(">I", data, off + 8 + length)[0]
        assert crc_got == (zlib.crc32(tag + payload) & 0xFFFFFFFF)
        if tag == b"IHDR":
            w, h, depth, ctype, comp, filt, inter = struct.unpack(">IIBBBBB", payload)
            assert (depth, ctype, comp, filt, inter) == (8, 6, 0, 0, 0)
        elif tag == b"IDAT":
            idat_parts.append(payload)
        elif tag == b"IEND":
            break
        off += 12 + length

    raw = zlib.decompress(b"".join(idat_parts))
    stride = w * 4
    assert len(raw) == (stride + 1) * h
    out = bytearray(stride * h)
    for y in range(h):
        assert raw[y * (stride + 1)] == 0
        row_start = y * (stride + 1) + 1
        out[y * stride : (y + 1) * stride] = raw[row_start : row_start + stride]
    return w, h, bytes(out)


def test_update_repo_points_to_brightdji() -> None:
    assert update.REPO == "Arycious/BrightDJI"
    assert "Arycious/BrightDJI" in update.RELEASES_PAGE


def test_usb_state_detects_goggles_v2_pid_001f() -> None:
    def instances(hwid: str):
        if "PID_001F" in hwid:
            yield (r"USB\VID_2CA3&PID_001F\V2_1", "WinUSB")

    assert usb_state.goggles_v2_on_usb(instances=instances, present=lambda _id: True) is True
    assert usb_state.detect_goggles_usb_model(instances=instances, present=lambda _id: True) == "goggles_v2"
    assert usb_state.goggles_on_usb(instances=instances, present=lambda _id: True) == "absent"


@pytest.mark.parametrize(
    ("dev_id", "expected"),
    [
        ("e3t_zv300", "n3"),
        ("e3t_zv902", "goggles_3"),
        ("e3t_zv901", "integra"),
        ("e3t_zv900", "goggles_2"),
        ("e3t_zv900_a", "goggles_2"),
        ("wm150_gls", "goggles_v2"),
        ("pigeon_wm150_gls", "goggles_v2"),
        ("mystery_dji_2099", "unknown"),
        ("", "unknown"),
    ],
)
def test_classify_device_id_all_five_goggles(dev_id: str, expected: str) -> None:
    assert goggles_detect.classify_device_id(dev_id) == expected


def test_cross_device_brick_guard_fails_closed() -> None:
    # Empty / unreadable ro.product.device MUST fail closed
    ok_empty, msg_empty = goggles_detect.guard_require_goggle_family("", {"n3"}, "N3 /vendor hook")
    assert not ok_empty and "BRICK-SAFETY BLOCK" in msg_empty

    # Goggles 3 rejected for N3 op, V2 op, and HaloOS op
    for target_fam in ({"n3"}, {"goggles_v2"}, {"integra", "goggles_2"}):
        ok, msg = goggles_detect.guard_require_goggle_family("e3t_zv902", target_fam, "Cross-Op")
        assert not ok and "DJI Goggles 3" in msg

    # Exact match succeeds
    ok_v2, msg_v2 = goggles_detect.guard_require_goggle_family("wm150_gls", {"goggles_v2"}, "V2 Font Sync")
    assert ok_v2 and msg_v2 == ""


def test_run_in_dji_services_blocks_goggles_v2_and_goggles_3_on_adb(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1) USB PID_001F (Goggles V2) blocked immediately before touching ADB/libusb
    monkeypatch.setattr(usb_state, "detect_goggles_usb_model", lambda: "goggles_v2")
    dev = DeviceController(StreamConfig())
    rc, err = dev.run_in_dji_services("id")
    assert rc == 1 and "Goggles V2" in err

    # 2) USB PID_0020 (shared with Goggles 3!), but ADB says e3t_zv902 -> MUST block!
    def fake_runner(cmd: list[str], timeout: float = 4.0) -> subprocess.CompletedProcess:
        if cmd[1:] == ["devices"]:
            return subprocess.CompletedProcess(cmd, 0, "List of devices attached\nG3SER\tdevice\n", "")
        if cmd[1:] == ["-s", "G3SER", "shell", "getprop ro.product.device"]:
            return subprocess.CompletedProcess(cmd, 0, "e3t_zv902\n", "")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    blocked, reason = goggles_detect.is_usb_or_adb_non_n3(
        adb_exe="adb", runner=fake_runner, usb_model_fn=lambda: "n3"
    )
    assert blocked is True
    assert "DJI Goggles 3" in reason


def test_4page_color_png_dimensions_palette_and_hud_icons() -> None:
    png_hd, png_sd = multi_fonts.export_builtin_font_to_4page_pngs("monolith_rune", fg_color="#38BDF8")
    w_hd, h_hd, rgba_hd = _decode_rgba_png(png_hd)
    assert (w_hd, h_hd) == (96, 9216)

    # Check only IHDR on SD to keep test lightning-fast while verifying exact 144x13824 geometry
    w_sd, h_sd = struct.unpack_from(">II", png_sd, 16)
    assert (w_sd, h_sd) == (144, 13824)

    # Verify all 4 color columns on glyph 'A' (0x41) AND HUD icons (0x01 RSSI, 0x06 Bolt, 0x70 Skull, 0x72 Crosshair)
    expected_cols = [
        (0x38, 0xBD, 0xF8),           # Page 0: Fighter Cyan (#38BDF8)
        multi_fonts.PAGE1_OK_GREEN,   # Page 1: Green
        multi_fonts.PAGE2_WARN_AMBER, # Page 2: Amber
        multi_fonts.PAGE3_CRIT_RED,   # Page 3: Red
    ]
    for slot in (0x41, 0x01, 0x06, 0x70, 0x72, 0x90, 0x9B):
        y0 = slot * 36
        for page_idx, want_rgb in enumerate(expected_cols):
            x0 = page_idx * 24
            found_exact_fg = False
            found_outline = False
            for dy in range(36):
                row_off = (y0 + dy) * 96 * 4
                for dx in range(24):
                    off = row_off + (x0 + dx) * 4
                    r, g, b, a = rgba_hd[off], rgba_hd[off + 1], rgba_hd[off + 2], rgba_hd[off + 3]
                    if a == 255 and (r, g, b) == want_rgb:
                        found_exact_fg = True
                    elif a > 80 and (r, g, b) == (0, 0, 0):
                        found_outline = True
            assert found_exact_fg, f"Slot 0x{slot:02X} page {page_idx} missing primary color {want_rgb}"
            assert found_outline, f"Slot 0x{slot:02X} page {page_idx} missing dark Betaflight outline"


def test_resolve_fc_stack_all_returns_10_files() -> None:
    files = multi_fonts.resolve_fc_stack_filenames("all", include_sd=True)
    assert len(files) == 10
    names = {fn for fn, _ in files}
    assert {"font_btfl_hd.png", "font_btfl.png", "font_inav_hd.png", "font_ardu_hd.png", "font_ultr_hd.png", "font_quic_hd.png"} <= names


def test_goggles_v2_detect_sync_and_dvr_toggle_never_touch_system_or_vendor(tmp_path: Path) -> None:
    cmds: list[list[str]] = []

    def fake_runner(cmd: list[str], timeout: float = 10.0) -> subprocess.CompletedProcess:
        cmds.append(cmd)
        if cmd[1:] == ["devices"]:
            return subprocess.CompletedProcess(cmd, 0, "List of devices attached\nV2WM150\tdevice\n", "")
        if cmd[1:] == ["-s", "V2WM150", "shell", "getprop ro.product.device"]:
            return subprocess.CompletedProcess(cmd, 0, "wm150_gls\n", "")
        if len(cmd) >= 5 and "MSPOSD=" in cmd[4]:
            out = (
                "DEV=wm150_gls\nBUILD=wm150_V01.00.0606\nWTFOS=1\nMSPOSD=1\nSD=1\n"
                'CFG={"rec_enabled": false}\nBINDFIX=1\nSDR=1\nFONTS=/blackbox/font_btfl_hd.png,\n'
            )
            return subprocess.CompletedProcess(cmd, 0, out, "")
        if len(cmd) >= 5 and "cat /blackbox/wtfos/opt/etc/msp-osd/config.json" in cmd[4]:
            return subprocess.CompletedProcess(cmd, 0, '{"rec_enabled": false, "osd_scale": 1}\n', "")
        if len(cmd) >= 5 and "CFG_OK" in cmd[4]:
            return subprocess.CompletedProcess(cmd, 0, "CFG_OK\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    info = goggles_v2.detect_goggles_v2(adb_exe="adb", runner=fake_runner, usb_check_fn=lambda: False)
    assert info.connected is True
    assert info.wtfos_installed and info.msp_osd_installed and info.sdcard_mounted
    assert info.dvr_osd_recording is False
    assert info.bind_fix_present and info.ram_analog_sdr_active

    ok_f, msg_f = goggles_v2.sync_4page_font_to_goggles_v2(
        "cyber_mono", fc_stack="btfl", target_location="blackbox", adb_exe="adb", runner=fake_runner
    )
    assert ok_f and "font_btfl_hd.png" in msg_f

    ok_d, msg_d = goggles_v2.set_v2_msp_osd_dvr_recording(True, adb_exe="adb", runner=fake_runner)
    assert ok_d and "AKTIVIERT" in msg_d

    joined = "\n".join(" ".join(c) for c in cmds)
    assert "/vendor" not in joined
    assert "/system" not in joined
    assert "/boot" not in joined

    sd_files = goggles_v2.export_v2_sd_card_pack(tmp_path, style_id="cyber_mono", fc_stack="btfl")
    assert (tmp_path / "font_btfl_hd.png").is_file()
    assert (tmp_path / "README-BrightDJI-GogglesV2.txt").is_file()
    assert len(sd_files) == 3


def test_goggles_3_firmware_gate_and_zero_vendor_font_sync(tmp_path: Path) -> None:
    t1600, _ = goggles_3.classify_goggles3_firmware("01.00.1600")
    assert t1600 == "opendji_and_secondsight"
    t1500, _ = goggles_3.classify_goggles3_firmware("", "e3t_zv902 35808 release")
    assert t1500 == "secondsight_only"
    t_future, note_future = goggles_3.classify_goggles3_firmware("01.00.1900")
    assert t_future == "read_only_stock" and "Fail-Closed" in note_future

    cmds: list[list[str]] = []

    def fake_runner(cmd: list[str], timeout: float = 10.0) -> subprocess.CompletedProcess:
        cmds.append(cmd)
        if cmd[1:] == ["devices"]:
            return subprocess.CompletedProcess(cmd, 0, "List of devices attached\nG3SDADB\tdevice\n", "")
        if cmd[1:] == ["-s", "G3SDADB", "shell", "getprop ro.product.device"]:
            return subprocess.CompletedProcess(cmd, 0, "e3t_zv902\n", "")
        if len(cmd) >= 5 and "SECSIGHT=" in cmd[4]:
            out = (
                "DEV=e3t_zv902\nBUILD=38460\nFW0=01.00.1600\nSECSIGHT=1\nODJI=0\nHFONTS=0\n"
                "FONTS=\nBAT=IntegratedBatteryManager: voltage[7.850000V], percent[82]\n"
            )
            return subprocess.CompletedProcess(cmd, 0, out, "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    info = goggles_3.detect_goggles_3(adb_exe="adb", runner=fake_runner)
    assert info.connected is True
    assert info.firmware == "01.00.1600"
    assert info.second_sight_active is True
    assert info.battery_pct == 82 and info.battery_mv == 7850

    ok_s, msg_s = goggles_3.sync_font_to_goggles_3("monolith_rune", adb_exe="adb", runner=fake_runner)
    assert ok_s and "/data/local/tmp/brightdji/fonts/bf_bn3_monolith_rune" in msg_s
    joined = "\n".join(" ".join(c) for c in cmds)
    assert "/vendor/lib64/mod" not in joined
    assert "push" in joined

    exported = goggles_3.export_goggles3_sd_pack(tmp_path, style_id="monolith_rune")
    assert len(exported) == 5


def test_rmvt_endpoint_selection_for_goggles_v2() -> None:
    assert rmvt_live_out.RMVT_MAGIC == b"\x52\x4d\x56\x54"

    class _Ep:
        def __init__(self, addr: int, attrs: int = 2) -> None:
            self.bEndpointAddress = addr
            self.bmAttributes = attrs

    class _Iface:
        def __init__(self, num: int, cls: int, eps: list[_Ep]) -> None:
            self.bInterfaceNumber = num
            self.bAlternateSetting = 0
            self.bInterfaceClass = cls
            self._eps = eps

        def __iter__(self):
            return iter(self._eps)

    fake_dev = [[_Iface(0, 0x02, [_Ep(0x81, 3)]), _Iface(3, 0xFF, [_Ep(0x03, 2), _Ep(0x84, 2)])]]
    inum, ep_out, ep_in = rmvt_live_out.select_rmvt_endpoints(fake_dev)
    assert (inum, ep_out, ep_in) == (3, 0x03, 0x84)


def test_g2_stock_bridge_handshake_and_cross_model_rejection() -> None:
    # 1) Full DUML V1 handshake for Stock DJI Goggles 2 (E3T ZV900) & Integra (E3T ZV901)
    for ident_code, expected_model in (("E3T ZV900 01.14", "DJI Goggles 2"), ("E3T ZV901 01.09", "DJI Goggles Integra")):
        sess = g2_stock_bridge.ControlSession(enter_simulator=True)
        stream = g2_stock_bridge.V1Stream()
        out0 = sess.poll(10.0)
        assert len(out0) == 1 and out0[0].command == g2_stock_bridge.HEARTBEAT_CMD

        # Feed noisy split bytes containing heartbeat ACK
        hb_ack = g2_stock_bridge.V1Packet(
            *g2_stock_bridge.HEARTBEAT_CMD,
            g2_stock_bridge.GOGGLES_ADDR,
            0,
            *g2_stock_bridge.PC_ADDR,
            1,
            0,
            out0[0].sequence,
            b"\x00",
        ).serialize()
        parsed = stream.feed(b"\xff\x00" + hb_ack[:5]) + stream.feed(hb_ack[5:])
        assert len(parsed) == 1
        req_id = sess.receive(parsed[0], 10.05)
        assert len(req_id) == 1 and req_id[0].command == g2_stock_bridge.DEVICE_INFO_CMD

        id_ack = g2_stock_bridge.V1Packet(
            *g2_stock_bridge.DEVICE_INFO_CMD,
            g2_stock_bridge.GOGGLES_ADDR,
            1,
            *g2_stock_bridge.PC_ADDR,
            1,
            0,
            req_id[0].sequence,
            b"\x00" + ident_code.encode("ascii") + b"\x00",
        )
        req_sim = sess.receive(id_ack, 10.10)
        assert sess.model == expected_model
        assert len(req_sim) == 1 and req_sim[0].command == g2_stock_bridge.SIM_MODE_CMD

        sim_ack = g2_stock_bridge.V1Packet(
            *g2_stock_bridge.SIM_MODE_CMD,
            g2_stock_bridge.GOGGLES_ADDR,
            0,
            *g2_stock_bridge.PC_ADDR,
            1,
            0,
            req_sim[0].sequence,
            b"\x00",
        )
        sess.receive(sim_ack, 10.15)
        assert sess.state == "ready"

    # 2) Reject Goggles N3 (E3T ZV300) / Goggles 3 (E3T ZV902) on Stock G2/Integra bridge!
    sess_bad = g2_stock_bridge.ControlSession(enter_simulator=True)
    hb = sess_bad.poll(1.0)[0]
    req_id2 = sess_bad.receive(
        g2_stock_bridge.V1Packet(*g2_stock_bridge.HEARTBEAT_CMD, 0x1C, 0, 10, 1, 1, 0, hb.sequence, b"\x00"),
        1.05,
    )[0]
    n3_id_ack = g2_stock_bridge.V1Packet(
        *g2_stock_bridge.DEVICE_INFO_CMD, 0x1C, 1, 10, 1, 1, 0, req_id2.sequence, b"\x00E3T ZV300\x00"
    )
    with pytest.raises(RuntimeError, match="BRICK-SAFETY / MODELL-CHECK"):
        sess_bad.receive(n3_id_ack, 1.10)


def test_g2_stock_bridge_annexb_aud_splitter_and_video_packetizer() -> None:
    au1 = b"\x00\x00\x00\x01\x09\x10\x00\x00\x00\x01\x67\x64\x00\x2a\x00\x00\x00\x01\x65" + (b"\xaa" * 2200)
    au2 = b"\x00\x00\x00\x01\x09\x30\x00\x00\x00\x01\x41\x9a\x22\x33"
    au3 = b"\x00\x00\x00\x01\x09\x30\x00\x00\x00\x01\x41\xbb"
    splitter = g2_stock_bridge.AccessUnitStream()
    frames = splitter.feed(au1 + au2 + au3)
    assert len(frames) == 2
    assert frames[0].startswith(b"\x00\x00\x00\x01\x67")
    assert frames[1].startswith(b"\x00\x00\x00\x01\x41")

    seq = 100

    def next_seq() -> int:
        nonlocal seq
        seq += 1
        return seq

    pktzr = g2_stock_bridge.PcVideoPacketizer()
    pkts = pktzr.packetize(frames[0], next_seq, timestamp_ms=123456)
    assert len(pkts) == 3  # 2200+ B split across MAX_PC_VIDEO_CHUNK (978 B) fragments
    parsed0 = g2_stock_bridge.V1Packet.parse(pkts[0])
    assert parsed0.command == g2_stock_bridge.VIDEO_CMD

    cmd = g2_stock_bridge.build_ffmpeg_g2_command("ffmpeg", fps=100, bitrate_mbps=28, encoder="h264_nvenc")
    assert "-aud" in cmd and "100" in cmd

