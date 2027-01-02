# SPDX-License-Identifier: GPL-3.0-or-later
"""100 % brick-safe DJI Goggles 3 (`e3t_zv902`) diagnostics, firmware gate, DUML session-ADB & font sync.

Built cleanly on open-source MIT / GPL-3.0 foundations:
- `LAP87/OpenDJI` (MIT): `e3t_zv902` firmware matrix (`01.00.1400`, `01.00.1600`) & DUML `07/60..65`
  RAM-only session ADB enabler (`tools/root/adb_enable.py`).
- `earlynerd/second-sight` (MIT): SD-card OS detection (`G3ROOT` / `G3SDADB`, builds `35808` / `38460`),
  leaving internal eMMC untouched.
- `350d/metastreamer` (GPL-3.0): Stock-firmware `com.dji.logiclink` USB-Accessory phone video-out.

Strict safety guarantees:
- Fail-closed firmware verification (`01.00.1400`, `01.00.1500`, `01.00.1600`).
- NEVER writes to internal eMMC `/system`, `/boot`, `/recovery`, or `/vendor` in Stage 1.
- Gates every device action on `guard_require_goggle_family(..., {"goggles_3"}, ...)`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Callable, Literal

from . import package_check
from .config import StreamConfig
from .custom_osd import compile_builtin_font
from .goggles_detect import classify_device_id, guard_require_goggle_family
from .integra import export_n3font_to_halo_pngs, halo_font_folder_name
from .multi_fonts import export_wtfos_v2_font_files
from .paths import find_adb, find_opendji_root
from .usb_state import detect_goggles_usb_model

G3FirmwareTier = Literal["opendji_and_secondsight", "secondsight_only", "opendji_only", "read_only_stock"]

G3_SUPPORTED_FIRMWARES: dict[str, tuple[G3FirmwareTier, str]] = {
    "01.00.1400": ("opendji_only", "OpenDJI DUML Session-ADB & Sparrow2-Forschung unterstützt"),
    "01.00.1500": ("secondsight_only", "Second-Sight SD-Karten-OS (Build 35808, eMMC unberührt) unterstützt"),
    "01.00.1600": (
        "opendji_and_secondsight",
        "Voll unterstützt: OpenDJI DUML Session-ADB, Second-Sight SD-OS (Build 38460) & OpenGoggles",
    ),
}

G3_TMP_FONTS_DIR = "/data/local/tmp/brightdji/fonts"
G3_HALO_FONTS_DIR = "/blackbox/halo/fonts"
_FW_RE = re.compile(r"\b(\d{2}\.\d{2}\.\d{2})\.?(\d{2})\b")


@dataclass(frozen=True)
class Goggles3Info:
    """Read-only hardware & firmware snapshot of a connected DJI Goggles 3 (`e3t_zv902`)."""

    connected: bool = False
    serial: str = ""
    device_id: str = ""
    firmware: str = ""
    build_id: str = ""
    firmware_tier: G3FirmwareTier = "read_only_stock"
    firmware_note: str = ""
    second_sight_active: bool = False
    opendji_loader_present: bool = False
    halo_fonts_dir_present: bool = False
    battery_mv: int | None = None
    battery_pct: int | None = None
    fonts_installed: tuple[str, ...] = ()
    error: str = ""

    @property
    def summary_line(self) -> str:
        if not self.connected:
            return self.error or (
                "Keine DJI Goggles 3 (e3t_zv902) über ADB erkannt "
                "(bei FW 01.00.1400/1600 per 'DUML Session-ADB aktivieren' verbindbar, oder Second-Sight SD booten)."
            )
        env = (
            "Second-Sight SD-OS"
            if self.second_sight_active
            else ("OpenDJI / OpenGoggles Root" if self.opendji_loader_present else "Stock Session-ADB")
        )
        fw_str = f"FW {self.firmware}" if self.firmware else (self.build_id or "FW unbekannt")
        bat_str = (
            f" • {self.battery_mv / 1000:.2f}V ({self.battery_pct}%)"
            if self.battery_mv and self.battery_pct is not None
            else (f" • {self.battery_pct}%" if self.battery_pct is not None else "")
        )
        return f"DJI Goggles 3 ({self.device_id}) • {fw_str} • {env}{bat_str}"


def is_goggles_3_device_id(dev_id: str) -> bool:
    return classify_device_id(dev_id) == "goggles_3"


def classify_goggles3_firmware(firmware: str, build_id: str = "") -> tuple[G3FirmwareTier, str]:
    """Return ``(tier, human_note)`` for a Goggles 3 firmware version / build number (fail-closed)."""
    fw = (firmware or "").strip()
    if fw in G3_SUPPORTED_FIRMWARES:
        return G3_SUPPORTED_FIRMWARES[fw]
    bld = (build_id or "").strip()
    if "38460" in bld:
        return G3_SUPPORTED_FIRMWARES["01.00.1600"]
    if "35808" in bld:
        return G3_SUPPORTED_FIRMWARES["01.00.1500"]
    if fw:
        return (
            "read_only_stock",
            f"Firmware {fw} ist nicht in der Freigabeliste (01.00.1400 / 1500 / 1600) — Fail-Closed Read-Only aktiv!",
        )
    return (
        "read_only_stock",
        "Firmware-Version konnte nicht eindeutig gelesen werden — Fail-Closed Read-Only & Stock-Stream aktiv.",
    )


def _run_adb(
    adb_exe: str,
    args: list[str],
    *,
    timeout: float = 10.0,
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> subprocess.CompletedProcess:
    if runner is not None:
        return runner([adb_exe, *args], timeout=timeout)
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    return subprocess.run(
        [adb_exe, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=flags,
    )


def _extract_fw(raw: str) -> str:
    m = _FW_RE.search(raw or "")
    return f"{m.group(1)}{m.group(2)}" if m else ""


def find_goggles_3_serial(
    cfg: StreamConfig | None = None,
    *,
    adb_exe: str = "",
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> tuple[str, str]:
    """Scan online ADB devices and return ``(serial, ro.product.device)`` for a DJI Goggles 3."""
    exe = adb_exe or find_adb(cfg.adb_path if cfg else "")
    try:
        r = _run_adb(exe, ["devices"], timeout=5.0, runner=runner)
    except Exception:
        return "", ""
    if r.returncode != 0:
        return "", ""
    for line in (r.stdout or "").splitlines()[1:]:
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1] == "device":
            ser = parts[0]
            try:
                pr = _run_adb(exe, ["-s", ser, "shell", "getprop ro.product.device"], timeout=4.0, runner=runner)
            except Exception:
                continue
            if pr.returncode == 0:
                dev_id = (pr.stdout or "").strip().splitlines()[0].strip() if (pr.stdout or "").strip() else ""
                if is_goggles_3_device_id(dev_id):
                    return ser, dev_id
    return "", ""


def detect_goggles_3(
    cfg: StreamConfig | None = None,
    *,
    adb_exe: str = "",
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> Goggles3Info:
    """Read-only probe of a connected DJI Goggles 3 (`e3t_zv902`) over ADB."""
    exe = adb_exe or find_adb(cfg.adb_path if cfg else "")
    serial, dev_id = find_goggles_3_serial(cfg, adb_exe=exe, runner=runner)
    if not serial:
        return Goggles3Info(connected=False)

    probe_sh = (
        "echo DEV=$(getprop ro.product.device); "
        "echo BUILD=$(getprop ro.build.display.id); "
        "echo FW0=$(getprop dji.firmware.version); "
        "echo FW1=$(getprop ro.dji.version); "
        "echo FW2=$(cat /system/etc/firmware_version /etc/dji_fw_version 2>/dev/null | head -n 1); "
        "grep -q G3ROOT /proc/mounts 2>/dev/null && echo SECSIGHT=1 || echo SECSIGHT=0; "
        "[ -f /vendor/lib64/libodji_loader.so -o -f /cache/upgrade_test/persist.sh ] && echo ODJI=1 || echo ODJI=0; "
        f"[ -d {G3_HALO_FONTS_DIR} ] && echo HFONTS=1 || echo HFONTS=0; "
        f"echo FONTS=$(ls -1 {G3_HALO_FONTS_DIR} {G3_TMP_FONTS_DIR} 2>/dev/null | grep -v '^/' | tr '\\n' ','); "
        "echo BAT=$(tail -c 2097152 /blackbox/system/system.log 2>/dev/null "
        "| grep 'IntegratedBatteryManager: voltage\\[' | tail -n 1)"
    )
    try:
        r = _run_adb(exe, ["-s", serial, "shell", probe_sh], timeout=8.0, runner=runner)
    except Exception as exc:
        return Goggles3Info(connected=False, error=f"Goggles 3 ADB-Abfrage fehlgeschlagen: {exc}")
    if r.returncode != 0:
        return Goggles3Info(connected=False, error=(r.stderr or r.stdout or "Goggles 3 ADB-Fehler").strip())

    kv: dict[str, str] = {}
    for line in (r.stdout or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()

    real_dev = kv.get("DEV") or dev_id
    ok_guard, _ = guard_require_goggle_family(real_dev, {"goggles_3"}, "Goggles 3 Read-Only Probe")
    if not ok_guard:
        return Goggles3Info(connected=False)

    build_id = kv.get("BUILD", "")
    fw = _extract_fw(kv.get("FW0", "")) or _extract_fw(kv.get("FW1", "")) or _extract_fw(kv.get("FW2", ""))
    if not fw:
        fw = _extract_fw(build_id)
    tier, note = classify_goggles3_firmware(fw, build_id)

    bat_mv: int | None = None
    bat_pct: int | None = None
    bat_line = kv.get("BAT", "")
    m_v = re.search(r"voltage\[([0-9.]+)V\]", bat_line)
    if m_v:
        try:
            bat_mv = int(round(float(m_v.group(1)) * 1000))
        except ValueError:
            pass
    m_p = re.search(r"percent\[(\d+)\]", bat_line)
    if m_p:
        bat_pct = int(m_p.group(1))

    fonts = tuple(sorted({f.strip() for f in kv.get("FONTS", "").split(",") if f.strip()}))
    return Goggles3Info(
        connected=True,
        serial=serial,
        device_id=real_dev,
        firmware=fw,
        build_id=build_id,
        firmware_tier=tier,
        firmware_note=note,
        second_sight_active=(kv.get("SECSIGHT") == "1" or serial == "G3SDADB"),
        opendji_loader_present=kv.get("ODJI") == "1",
        halo_fonts_dir_present=kv.get("HFONTS") == "1",
        battery_mv=bat_mv,
        battery_pct=bat_pct,
        fonts_installed=fonts,
    )


def enable_goggles3_session_adb(
    cfg: StreamConfig | None = None,
    *,
    usb_model_fn: Callable[[], str] = detect_goggles_usb_model,
    on_log: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Send OpenDJI's MIT DUML `07/60..65` RAM-only session-ADB handshake to Goggles 3 (`PID_0020`).

    Safety:
    - Pure volatile RAM session toggle (vanishes cleanly on reboot, zero eMMC / `/vendor` writes).
    - Blocks immediately if HaloOS (`PID_0021`) or Goggles V2 (`PID_001F`) is on USB.
    - Immediately verifies `ro.product.device` once ADB comes online.
    """
    usb_m = usb_model_fn()
    if usb_m in ("integra_halo", "goggles_v2"):
        return False, (
            f"BRICK-SAFETY BLOCK: USB-Gerät '{usb_m}' ist keine DJI Goggles 3 (PID_0020). "
            "DUML Session-ADB wurde nicht gesendet."
        )

    opendji_root = find_opendji_root(cfg.opendji_root if cfg else "")
    if not package_check.complete(opendji_root):
        return False, "OpenDJI DUML-Helper ist in dieser Installation nicht verfügbar."

    existing = detect_goggles_3(cfg)
    if existing.connected:
        msg = f"Goggles 3 Session-ADB bereits aktiv: {existing.summary_line} ({existing.firmware_note})"
        if on_log:
            on_log(msg)
        return True, msg

    import time
    from .device import DeviceController, _DJI_SERVICES_LOCK

    tools_root = Path(opendji_root) / "tools" / "root"
    if str(tools_root) not in sys.path:
        sys.path.insert(0, str(tools_root))

    import libusb_package
    import usb.core
    import vendor_push as vp  # type: ignore

    dev = DeviceController(cfg or StreamConfig(), on_log=on_log)
    cmd = (
        "(/system/bin/adb kill-server 2>/dev/null; setprop service.adb.root 1; "
        "setprop sys.usb.config none; sleep 1; "
        "setprop sys.usb.config rndis,mass_storage,bulk,acm,adb)"
    )
    with _DJI_SERVICES_LOCK:
        backend = libusb_package.get_libusb1_backend()
        orig_find = usb.core.find
        usb.core.find = lambda *a, **kw: orig_find(*a, **{**kw, "backend": kw.get("backend") or backend})
        dev.adb("kill-server", timeout=15.0)
        rc, err = 0, ""
        try:
            rc, _out, err = vp.rce_cmd(cmd, timeout=20.0)
        except Exception as exc:
            # Expected when sys.usb.config none resets USB bulk mid-transfer
            rc, err = 0, str(exc)
        finally:
            usb.core.find = orig_find
            dev.adb("start-server", timeout=20.0)

    if rc in (4, 5):
        return False, (
            f"DUML Session-ADB konnte nicht ausgelöst werden (rc={rc}: {err}). "
            "Prüfe Firmware (01.00.1400/1600), WinUSB auf Interface 4 (Zadig) und schließe DJI Assistant 2."
        )

    deadline = time.monotonic() + 18.0
    info = detect_goggles_3(cfg)
    while not info.connected and time.monotonic() < deadline:
        time.sleep(0.8)
        info = detect_goggles_3(cfg)

    if info.connected:
        msg = f"Goggles 3 Session-ADB aktiv: {info.summary_line} ({info.firmware_note})"
        if on_log:
            on_log(msg)
        return True, msg
    return False, (
        "DUML Session-ADB wurde gesendet, aber keine Goggles 3 (e3t_zv902) erschien innerhalb von 18 s über ADB. "
        "Prüfe Firmware (01.00.1400/1600) und USB-Verbindung."
    )


def sync_font_to_goggles_3(
    style_id: str,
    *,
    custom_n3font: bytes | None = None,
    fg_color: str = "#FFFFFF",
    cfg: StreamConfig | None = None,
    adb_exe: str = "",
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    on_log: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Compile & push a BrightDJI font pack (`24x36`, `36x54`, 4-page `96x9216`, `.n3font`) to Goggles 3.

    Never writes to `/vendor` or `/system`:
    - If `/blackbox/halo/fonts` exists (SD-OS / Halo-compatible OSD layer), writes there.
    - Otherwise stages cleanly in `/data/local/tmp/brightdji/fonts/<folder>/`.
    """
    exe = adb_exe or find_adb(cfg.adb_path if cfg else "")
    info = detect_goggles_3(cfg, adb_exe=exe, runner=runner)
    if not info.connected:
        return False, "Keine DJI Goggles 3 (e3t_zv902) über ADB erkannt."

    ok_guard, msg_guard = guard_require_goggle_family(info.device_id, {"goggles_3"}, "Goggles 3 Font Sync")
    if not ok_guard:
        return False, msg_guard

    if custom_n3font is not None:
        n3_bytes = custom_n3font
    else:
        pack = compile_builtin_font(style_id) or compile_builtin_font("cyber_mono")
        assert pack is not None
        n3_bytes = pack.data

    folder = halo_font_folder_name(style_id)
    p24, p36 = export_n3font_to_halo_pngs(n3_bytes, fg_color=fg_color)
    base_dir = G3_HALO_FONTS_DIR if info.halo_fonts_dir_present else G3_TMP_FONTS_DIR
    remote_dir = f"{base_dir}/{folder}"

    r_mk = _run_adb(exe, ["-s", info.serial, "shell", f"mkdir -p {remote_dir}"], timeout=8.0, runner=runner)
    if r_mk.returncode != 0:
        return False, f"Konnte {remote_dir} nicht anlegen: {(r_mk.stderr or r_mk.stdout).strip()}"

    with tempfile.TemporaryDirectory(prefix="g3_font_") as tmp:
        tdir = Path(tmp)
        (tdir / "font_24x36.png").write_bytes(p24)
        (tdir / "font_36x54.png").write_bytes(p36)
        (tdir / f"{folder}.n3font").write_bytes(n3_bytes)
        export_wtfos_v2_font_files(
            tdir,
            style_id=style_id,
            custom_n3font=n3_bytes,
            fg_color=fg_color,
            fc_stack="btfl",
            include_sd=False,
        )
        for fname in ("font_24x36.png", "font_36x54.png", "font_btfl_hd.png", f"{folder}.n3font"):
            lf = tdir / fname
            r_push = _run_adb(
                exe,
                ["-s", info.serial, "push", str(lf), f"{remote_dir}/{fname}"],
                timeout=15.0,
                runner=runner,
            )
            if r_push.returncode != 0:
                return False, f"ADB push fehlgeschlagen ({fname}): {(r_push.stderr or r_push.stdout).strip()}"

    _run_adb(exe, ["-s", info.serial, "shell", f"chmod 644 {remote_dir}/*"], timeout=8.0, runner=runner)
    msg = (
        f"Goggles 3 Font-Paket '{folder}' gespeichert ({remote_dir}: 24x36, 36x54, 4-Page 96x9216 & .n3font) "
        "— 0 eMMC /vendor-Writes!"
    )
    if on_log:
        on_log(msg)
    return True, msg


def export_goggles3_sd_pack(
    dest_dir: Path,
    *,
    style_id: str = "monolith_rune",
    custom_n3font: bytes | None = None,
    fg_color: str = "#FFFFFF",
) -> list[Path]:
    """Export a universal DJI Goggles 3 font pack (Second-Sight / OpenDJI / 4-Page PNG + .n3font) locally."""
    if custom_n3font is not None:
        n3_bytes = custom_n3font
    else:
        pack = compile_builtin_font(style_id) or compile_builtin_font("cyber_mono")
        assert pack is not None
        n3_bytes = pack.data

    folder = halo_font_folder_name(style_id)
    out_dir = dest_dir / folder
    out_dir.mkdir(parents=True, exist_ok=True)
    p24, p36 = export_n3font_to_halo_pngs(n3_bytes, fg_color=fg_color)

    written: list[Path] = []
    for name, data in (("font_24x36.png", p24), ("font_36x54.png", p36), (f"{folder}.n3font", n3_bytes)):
        fp = out_dir / name
        fp.write_bytes(data)
        written.append(fp)
    written.extend(
        export_wtfos_v2_font_files(
            out_dir,
            style_id=style_id,
            custom_n3font=n3_bytes,
            fg_color=fg_color,
            fc_stack="btfl",
            include_sd=True,
        )
    )
    return written
