# SPDX-License-Identifier: GPL-3.0-or-later
"""100 % brick-safe DJI FPV Goggles V2 (`wm150_gls`) WTFOS + `msp-osd` v0.12+ integration.

Built cleanly on open-source MIT / GPL-3.0 specifications:
- `fpv-wtf/wtfos` (MIT) & `fpv-wtf/msp-osd` (GPL-3.0): 4-page horizontal color PNG fonts
  (`96x9216` HD & `144x13824` SD) searched in `/storage/sdcard0` and `/blackbox`.
- `fpv-wtf/voc-poc` & `fpvout/DigiView-Android` (MIT): `RMVT` (`0x524d5654`) USB bulk live video out.
- `Slayerwen/fix-bind-loss-o3-vista` (MIT) & `neonlightzz/goggles-v2-analog-sdr` (MIT): read-only
  status checks for O3/Vista bind persistence and `/tmp` RAM-only 5.8 GHz Analog SDR.

Strict safety guarantees:
- NEVER touches `/system`, `/vendor`, `/boot`, `/recovery`, or RF TX registers.
- Gates every device action on `guard_require_goggle_family(..., {"goggles_v2"}, ...)`.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Callable

from .config import StreamConfig
from .goggles_detect import classify_device_id, guard_require_goggle_family
from .multi_fonts import (
    export_builtin_font_to_4page_pngs,
    export_n3font_to_4page_pngs,
    export_wtfos_v2_font_files,
    resolve_fc_stack_filenames,
)
from .paths import find_adb
from .usb_state import goggles_v2_on_usb

V2_SDCARD_DIR = "/storage/sdcard0"
V2_BLACKBOX_DIR = "/blackbox"
V2_WTFOS_ROOT = "/blackbox/wtfos"
V2_MSPOSD_CONFIG = "/blackbox/wtfos/opt/etc/msp-osd/config.json"
V2_MSPOSD_CONFIG_BAK = "/blackbox/wtfos/opt/etc/msp-osd/config.json.bn3.bak"


@dataclass(frozen=True)
class GogglesV2Info:
    """Read-only snapshot of a connected DJI FPV Goggles V2 (`wm150_gls`)."""

    connected: bool = False
    usb_only: bool = False
    serial: str = ""
    device_id: str = ""
    build_id: str = ""
    wtfos_installed: bool = False
    msp_osd_installed: bool = False
    sdcard_mounted: bool = False
    dvr_osd_recording: bool | None = None
    bind_fix_present: bool = False
    ram_analog_sdr_active: bool = False
    fonts_found: tuple[str, ...] = ()
    error: str = ""

    @property
    def summary_line(self) -> str:
        if not self.connected:
            if self.usb_only:
                return (
                    "DJI FPV Goggles V2 über USB erkannt (VID_2CA3&PID_001F), aber ADB ist aus/nicht autorisiert. "
                    "Für ADB-Sync WTFOS aktivieren oder Fonts direkt für die microSD exportieren."
                )
            return self.error or "Keine DJI FPV Goggles V2 (wm150_gls) über ADB/USB erkannt."
        wtfos_str = (
            "WTFOS + msp-osd aktiv"
            if (self.wtfos_installed and self.msp_osd_installed)
            else ("WTFOS aktiv (msp-osd fehlt)" if self.wtfos_installed else "Stock (kein WTFOS)")
        )
        sd_str = "SD gemountet" if self.sdcard_mounted else "nur /blackbox"
        dvr_str = (
            " • DVR-OSD: AN"
            if self.dvr_osd_recording is True
            else (" • DVR-OSD: AUS" if self.dvr_osd_recording is False else "")
        )
        sdr_str = " • 5.8G RAM-SDR läuft" if self.ram_analog_sdr_active else ""
        return f"DJI FPV Goggles V2 ({self.device_id}) • {wtfos_str} • {sd_str}{dvr_str}{sdr_str}"


def is_goggles_v2_device_id(dev_id: str) -> bool:
    return classify_device_id(dev_id) == "goggles_v2"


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


def find_goggles_v2_serial(
    cfg: StreamConfig | None = None,
    *,
    adb_exe: str = "",
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> tuple[str, str]:
    """Scan online ADB devices and return ``(serial, ro.product.device)`` for a Goggles V2."""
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
                if is_goggles_v2_device_id(dev_id):
                    return ser, dev_id
    return "", ""


def detect_goggles_v2(
    cfg: StreamConfig | None = None,
    *,
    adb_exe: str = "",
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    usb_check_fn: Callable[[], bool] = goggles_v2_on_usb,
) -> GogglesV2Info:
    """Read-only ADB + USB probe for DJI FPV Goggles V2 (`wm150_gls`)."""
    exe = adb_exe or find_adb(cfg.adb_path if cfg else "")
    serial, dev_id = find_goggles_v2_serial(cfg, adb_exe=exe, runner=runner)
    if not serial:
        if usb_check_fn():
            return GogglesV2Info(connected=False, usb_only=True)
        return GogglesV2Info(connected=False)

    probe_sh = (
        "echo DEV=$(getprop ro.product.device); "
        "echo BUILD=$(getprop ro.build.display.id); "
        f"[ -d {V2_WTFOS_ROOT} ] && echo WTFOS=1 || echo WTFOS=0; "
        "[ -f /blackbox/wtfos/opt/bin/msp-osd -o -f /opt/bin/msp-osd ] && echo MSPOSD=1 || echo MSPOSD=0; "
        f"grep -q '{V2_SDCARD_DIR}' /proc/mounts 2>/dev/null && echo SD=1 || echo SD=0; "
        f"echo CFG=$(cat {V2_MSPOSD_CONFIG} 2>/dev/null | tr '\\n' ' '); "
        "ls /blackbox/wtfos/opt/etc/dinit.d/*bind* /blackbox/*bind* >/dev/null 2>&1 && echo BINDFIX=1 || echo BINDFIX=0; "
        "ps 2>/dev/null | grep -q 'sdr_analog_live' && echo SDR=1 || echo SDR=0; "
        f"echo FONTS=$(ls -1 {V2_SDCARD_DIR}/font*.png {V2_BLACKBOX_DIR}/font*.png 2>/dev/null | tr '\\n' ',')"
    )
    try:
        r = _run_adb(exe, ["-s", serial, "shell", probe_sh], timeout=8.0, runner=runner)
    except Exception as exc:
        return GogglesV2Info(connected=False, error=f"Goggles V2 ADB-Abfrage fehlgeschlagen: {exc}")
    if r.returncode != 0:
        return GogglesV2Info(connected=False, error=(r.stderr or r.stdout or "Goggles V2 ADB-Fehler").strip())

    kv: dict[str, str] = {}
    for line in (r.stdout or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()

    real_dev = kv.get("DEV") or dev_id
    ok_guard, _ = guard_require_goggle_family(real_dev, {"goggles_v2"}, "Goggles V2 Read-Only Probe")
    if not ok_guard:
        return GogglesV2Info(connected=False)

    dvr_rec: bool | None = None
    cfg_raw = kv.get("CFG", "").strip()
    if cfg_raw:
        try:
            parsed = json.loads(cfg_raw)
            if isinstance(parsed, dict) and "rec_enabled" in parsed:
                dvr_rec = bool(parsed["rec_enabled"])
        except Exception:
            pass

    fonts = tuple(Path(p.strip()).name for p in kv.get("FONTS", "").split(",") if p.strip())
    return GogglesV2Info(
        connected=True,
        serial=serial,
        device_id=real_dev,
        build_id=kv.get("BUILD", ""),
        wtfos_installed=kv.get("WTFOS") == "1",
        msp_osd_installed=kv.get("MSPOSD") == "1",
        sdcard_mounted=kv.get("SD") == "1",
        dvr_osd_recording=dvr_rec,
        bind_fix_present=kv.get("BINDFIX") == "1",
        ram_analog_sdr_active=kv.get("SDR") == "1",
        fonts_found=fonts,
    )


def sync_4page_font_to_goggles_v2(
    style_id: str,
    *,
    custom_n3font: bytes | None = None,
    fg_color: str = "#FFFFFF",
    fc_stack: str = "btfl",
    target_location: str = "blackbox",
    cfg: StreamConfig | None = None,
    adb_exe: str = "",
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    on_log: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Compile and push 4-page color WTFOS `msp-osd` v0.12+ PNGs (`96x9216` & `144x13824`) to Goggles V2.

    ``target_location``:
    - ``"blackbox"`` (default): pushes to ``/blackbox/font_*`` (always persistent even when swapping SD cards).
    - ``"sdcard"``: pushes to ``/storage/sdcard0/font_*`` (#1 in `msp-osd` search priority).
    """
    exe = adb_exe or find_adb(cfg.adb_path if cfg else "")
    info = detect_goggles_v2(cfg, adb_exe=exe, runner=runner, usb_check_fn=lambda: False)
    if not info.connected:
        return False, "Keine DJI FPV Goggles V2 (wm150_gls) über ADB erkannt (USB-C anschließen, WTFOS aktiv)."

    ok_guard, msg_guard = guard_require_goggle_family(info.device_id, {"goggles_v2"}, "Goggles V2 WTFOS Font Sync")
    if not ok_guard:
        return False, msg_guard

    if target_location == "sdcard":
        if not info.sdcard_mounted:
            return False, "Keine microSD-Karte in der Goggles V2 gemountet (/storage/sdcard0) — wähle '/blackbox' oder lege eine SD ein."
        remote_dir = V2_SDCARD_DIR
    else:
        remote_dir = V2_BLACKBOX_DIR

    if custom_n3font is not None:
        png_hd, png_sd = export_n3font_to_4page_pngs(custom_n3font, fg_color=fg_color)
    else:
        png_hd, png_sd = export_builtin_font_to_4page_pngs(style_id, fg_color=fg_color)

    targets = resolve_fc_stack_filenames(fc_stack, include_sd=True)
    pushed_names: list[str] = []
    with tempfile.TemporaryDirectory(prefix="v2_wtfos_font_") as tmp:
        tdir = Path(tmp)
        for fname, is_hd in targets:
            local_f = tdir / fname
            local_f.write_bytes(png_hd if is_hd else png_sd)
            r_push = _run_adb(
                exe,
                ["-s", info.serial, "push", str(local_f), f"{remote_dir}/{fname}"],
                timeout=20.0,
                runner=runner,
            )
            if r_push.returncode != 0:
                return False, f"ADB push fehlgeschlagen ({fname}): {(r_push.stderr or r_push.stdout).strip()}"
            pushed_names.append(fname)

    chmod_targets = " ".join(f"{remote_dir}/{fn}" for fn in pushed_names)
    _run_adb(exe, ["-s", info.serial, "shell", f"chmod 644 {chmod_targets}"], timeout=8.0, runner=runner)
    msg = (
        f"Goggles V2 4-Page Color Font ('{style_id}') nach {remote_dir}/ übertragen "
        f"({', '.join(pushed_names)}) — inkl. Betaflight 4.5+ Warnfarben (Grün/Amber/Rot)!"
    )
    if on_log:
        on_log(msg)
    return True, msg


def set_v2_msp_osd_dvr_recording(
    enable: bool,
    cfg: StreamConfig | None = None,
    *,
    adb_exe: str = "",
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    on_log: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Safely toggle `rec_enabled` inside WTFOS `msp-osd` `/blackbox/wtfos/opt/etc/msp-osd/config.json`."""
    exe = adb_exe or find_adb(cfg.adb_path if cfg else "")
    info = detect_goggles_v2(cfg, adb_exe=exe, runner=runner, usb_check_fn=lambda: False)
    if not info.connected:
        return False, "Keine DJI FPV Goggles V2 über ADB erkannt."
    ok_guard, msg_guard = guard_require_goggle_family(info.device_id, {"goggles_v2"}, "Goggles V2 msp-osd Config")
    if not ok_guard:
        return False, msg_guard
    if not info.wtfos_installed or not info.msp_osd_installed:
        return False, "WTFOS / msp-osd ist auf dieser Goggles V2 noch nicht installiert."

    r_read = _run_adb(
        exe,
        ["-s", info.serial, "shell", f"[ -f {V2_MSPOSD_CONFIG} ] && cat {V2_MSPOSD_CONFIG}"],
        timeout=8.0,
        runner=runner,
    )
    cfg_obj: dict[str, object] = {}
    raw = (r_read.stdout or "").strip()
    if r_read.returncode == 0 and raw:
        try:
            loaded = json.loads(raw)
            if not isinstance(loaded, dict):
                return False, "Unerwartetes Format in msp-osd config.json — Datei unverändert gelassen."
            cfg_obj = dict(loaded)
        except json.JSONDecodeError as exc:
            return False, f"msp-osd config.json konnte nicht geparst werden ({exc}) — unverändert gelassen."

    cfg_obj["rec_enabled"] = bool(enable)
    new_json = json.dumps(cfg_obj, indent=2) + "\n"

    # Backup original config once if it existed
    _run_adb(
        exe,
        [
            "-s",
            info.serial,
            "shell",
            f"mkdir -p /blackbox/wtfos/opt/etc/msp-osd && "
            f"([ ! -f {V2_MSPOSD_CONFIG} ] || [ -f {V2_MSPOSD_CONFIG_BAK} ] || cp -p {V2_MSPOSD_CONFIG} {V2_MSPOSD_CONFIG_BAK})",
        ],
        timeout=8.0,
        runner=runner,
    )

    remote_tmp = f"{V2_MSPOSD_CONFIG}.bn3.tmp"
    with tempfile.TemporaryDirectory(prefix="v2_cfg_") as tmp:
        lf = Path(tmp) / "config.json"
        lf.write_bytes(new_json.encode("utf-8"))
        r_push = _run_adb(exe, ["-s", info.serial, "push", str(lf), remote_tmp], timeout=10.0, runner=runner)
        if r_push.returncode != 0:
            return False, f"ADB push fehlgeschlagen: {(r_push.stderr or r_push.stdout).strip()}"

    r_mv = _run_adb(
        exe,
        ["-s", info.serial, "shell", f"chmod 644 {remote_tmp} && mv -f {remote_tmp} {V2_MSPOSD_CONFIG} && echo CFG_OK"],
        timeout=8.0,
        runner=runner,
    )
    if r_mv.returncode != 0 or "CFG_OK" not in (r_mv.stdout or ""):
        return False, f"Konnte msp-osd config.json nicht aktualisieren: {(r_mv.stderr or r_mv.stdout).strip()}"

    state = "AKTIVIERT (.osd DVR-Aufnahme an)" if enable else "DEAKTIVIERT"
    msg = f"Goggles V2 WTFOS msp-osd DVR-Aufnahme {state} (Backup: config.json.bn3.bak)."
    if on_log:
        on_log(msg)
    return True, msg


def export_v2_sd_card_pack(
    dest_dir: Path,
    *,
    style_id: str = "monolith_rune",
    custom_n3font: bytes | None = None,
    fg_color: str = "#FFFFFF",
    fc_stack: str = "btfl",
) -> list[Path]:
    """Export ready-to-fly Goggles V2 WTFOS 4-page PNG font files + Betaflight 4.5 quick guide for microSD."""
    files = export_wtfos_v2_font_files(
        dest_dir,
        style_id=style_id,
        custom_n3font=custom_n3font,
        fg_color=fg_color,
        fc_stack=fc_stack,
        include_sd=True,
    )
    readme = dest_dir / "README-BrightDJI-GogglesV2.txt"
    readme.write_text(
        "BrightDJI — 4-Page Color OSD Font Pack für DJI FPV Goggles V2 (WTFOS msp-osd v0.12+)\n"
        "====================================================================================\n\n"
        "1. Kopiere die generierten 'font_*_hd.png' (96x9216) & 'font_*.png' (144x13824) Dateien\n"
        "   direkt ins Hauptverzeichnis (Root) deiner Goggles V2 microSD-Karte.\n"
        "2. Für farbige Warnungen in Betaflight 4.5+ im Betaflight-CLI eingeben:\n"
        "     set displayport_msp_fonts = 0,1,2,3\n"
        "     save\n"
        "   (Seite 0 = Primärfarbe, Seite 1 = Grün, Seite 2 = Amber-Warnung, Seite 3 = Rot-Kritisch)\n",
        encoding="utf-8",
    )
    files.append(readme)
    return files
