# SPDX-License-Identifier: GPL-3.0-or-later
"""Unified read-only multi-goggles hardware detector & cross-device brick-safety guard.

Covers all 5 DJI FPV / Digital Goggles families supported by BrightDJI:
- DJI Goggles N3       (`e3t_zv300`   — E3T + Sparrow2, VID_2CA3&PID_0020)
- DJI Goggles 3        (`e3t_zv902`   — E3T + Sparrow2, VID_2CA3&PID_0020 / Second-Sight / OpenDJI)
- DJI Goggles Integra  (`e3t_zv901`   — E3T + Pigeon,   VID_2CA3&PID_0021 HaloOS / PID_0020 Stock)
- DJI Goggles 2        (`e3t_zv900`   — E3T + Pigeon,   VID_2CA3&PID_0021 HaloOS / PID_0020 Stock)
- DJI FPV Goggles V2   (`wm150_gls`   — Pigeon V1,      VID_2CA3&PID_001F WTFOS / RMVT Bulk)

Every mutating operation in BrightDJI MUST gate on ``guard_require_goggle_family`` so no
low-level hook, partition helper, or config tweak can ever execute on the wrong headset.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
import subprocess
import sys
from typing import Callable, Literal

from .config import StreamConfig
from .paths import find_adb
from .usb_state import detect_goggles_usb_model, goggles_on_usb, goggles_v2_on_usb, integra_halo_on_usb

GoggleFamily = Literal["n3", "goggles_3", "integra", "goggles_2", "goggles_v2", "unknown"]

FAMILY_LABELS: dict[GoggleFamily, str] = {
    "n3": "DJI Goggles N3",
    "goggles_3": "DJI Goggles 3",
    "integra": "DJI Goggles Integra",
    "goggles_2": "DJI Goggles 2",
    "goggles_v2": "DJI FPV Goggles V2",
    "unknown": "Unbekannte DJI-Brille",
}

DEVICE_ID_TO_FAMILY: dict[str, GoggleFamily] = {
    "e3t_zv300": "n3",
    "e3t_zv300_a": "n3",
    "e3t_zv902": "goggles_3",
    "e3t_zv902_a": "goggles_3",
    "e3t_zv901": "integra",
    "e3t_zv901_a": "integra",
    "e3t_zv900": "goggles_2",
    "e3t_zv900_a": "goggles_2",
    "wm150_gls": "goggles_v2",
    "wm150": "goggles_v2",
    "wm150_a": "goggles_v2",
    "pigeon_wm150_gls": "goggles_v2",
}

FAMILY_CAPABILITIES: dict[GoggleFamily, tuple[str, ...]] = {
    "n3": (
        "5.8 GHz Sparrow2 Zero-Flip CRT Analog",
        "O4 Race Mode Boost (-2.4 bis -10 ms)",
        "30 Custom Fonts (.n3font + GRAP0)",
        "100 fps PC-Stream & Live-Out (AOA / view.local)",
    ),
    "goggles_3": (
        "Read-Only Hardware & Firmware Check (01.00.1400/1500/1600)",
        "DUML Session-ADB Enabler (OpenDJI MIT)",
        "30 Custom Fonts (Second-Sight / 4-Page PNG / SD-Export)",
        "Stock LogicLink Handy-Live-Out (:8080 Wi-Fi Relay)",
    ),
    "integra": (
        "HaloOS Analog-Latenz Live-Patch (bufferCount 4 -> 2/3)",
        "30 Custom Fonts -> /blackbox/halo/fonts/ (1-Page & 4-Page)",
        "HaloOS Fast-USB H.264 & UVC Handy-Live-Stream",
        "Stock Virtual-Flight & LogicLink USB-Support",
    ),
    "goggles_2": (
        "HaloOS Analog-Latenz Live-Patch (bufferCount 4 -> 2/3)",
        "30 Custom Fonts -> /blackbox/halo/fonts/ (1-Page & 4-Page)",
        "HaloOS Fast-USB H.264 & UVC Handy-Live-Stream",
        "OpenG2 / OpenDJI ZV900 Diagnose & Stock LogicLink",
    ),
    "goggles_v2": (
        "WTFOS msp-osd v0.12+ 4-Page Color Fonts (96x9216 HD & 144x13824 SD)",
        "Betaflight 4.5+ / INAV / ArduPilot / Kiss / Quicksilver Support",
        "WTFOS DVR-OSD Toggle & O3/Vista Bind-Persistence Check",
        "RMVT (0x524d5654) USB-Live-Out & RAM-only (/tmp) Analog-SDR Check",
    ),
    "unknown": ("Nur Read-Only Diagnose (Fail-Closed Brick-Safety aktiv)",),
}

# Authoritative N3 build-number map (OpenDJI 804ef69 / PR #93): on N3 01.00.1000 (build 32056),
# dji.prop.external_version can still report stale "01.00.09.00", so incremental build wins!
N3_BUILD_TO_FW: dict[str, str] = {
    "29024": "01.00.0900",
    "32056": "01.00.1000",
    "35808": "01.00.1100",
    "38448": "01.00.1300",
}

_FW_RE = re.compile(r"\b(\d{2}\.\d{2}\.\d{2})\.?(\d{2})\b")


@dataclass(frozen=True)
class DetectedGoggle:
    """Immutable read-only snapshot of one detected DJI headset (via ADB and/or USB)."""

    family: GoggleFamily = "unknown"
    product_name: str = "Keine DJI-Brille erkannt"
    connected_adb: bool = False
    connected_usb: bool = False
    usb_hint: str = ""
    serial: str = ""
    device_id: str = ""
    firmware: str = ""
    build_id: str = ""
    mod_platform: str = ""
    battery_pct: int | None = None
    battery_mv: int | None = None
    capabilities: tuple[str, ...] = ()

    @property
    def summary_line(self) -> str:
        if not self.connected_adb and not self.connected_usb:
            return "Keine DJI-Brille erkannt (USB-C anschließen und Brille einschalten)."
        parts = [self.product_name]
        if self.device_id:
            parts[0] = f"{self.product_name} ({self.device_id})"
        if self.firmware:
            parts.append(f"FW {self.firmware}")
        elif self.build_id:
            parts.append(f"Build {self.build_id}")
        if self.mod_platform:
            parts.append(self.mod_platform)
        if self.battery_pct is not None:
            if self.battery_mv:
                parts.append(f"{self.battery_mv / 1000:.2f}V ({self.battery_pct}%)")
            else:
                parts.append(f"Akku {self.battery_pct}%")
        conn = "ADB aktiv" if self.connected_adb else f"USB erkannt ({self.usb_hint or 'ADB aus'})"
        parts.append(conn)
        return " • ".join(parts)


def classify_device_id(dev_id: str) -> GoggleFamily:
    """Map an Android ``ro.product.device`` string to one of the 5 known DJI goggle families."""
    norm = (dev_id or "").strip().lower()
    if not norm:
        return "unknown"
    if norm in DEVICE_ID_TO_FAMILY:
        return DEVICE_ID_TO_FAMILY[norm]
    if norm.startswith("wm150") or "wm150" in norm:
        return "goggles_v2"
    if "zv300" in norm:
        return "n3"
    if "zv902" in norm:
        return "goggles_3"
    if "zv901" in norm:
        return "integra"
    if "zv900" in norm:
        return "goggles_2"
    return "unknown"


def guard_require_goggle_family(
    actual_device_id: str,
    allowed_families: set[GoggleFamily] | frozenset[GoggleFamily] | tuple[GoggleFamily, ...],
    op_name: str,
) -> tuple[bool, str]:
    """Fail-closed cross-device brick-safety guard.

    Rejects empty/unverified ``actual_device_id`` AND any hardware ID whose family is not in
    ``allowed_families``.
    """
    allowed = frozenset(allowed_families)
    norm = (actual_device_id or "").strip()
    if not norm:
        want = ", ".join(FAMILY_LABELS.get(f, f) for f in sorted(allowed))
        return False, (
            f"BRICK-SAFETY BLOCK: '{op_name}' abgebrochen — Hardware-Kennung (ro.product.device) "
            f"konnte nicht verifiziert werden (erforderlich: {want})."
        )
    fam = classify_device_id(norm)
    if fam not in allowed:
        actual_lbl = FAMILY_LABELS.get(fam, norm)
        want_lbl = ", ".join(FAMILY_LABELS.get(f, f) for f in sorted(allowed))
        return False, (
            f"BRICK-SAFETY BLOCK: '{op_name}' ist nur für [{want_lbl}] freigegeben, "
            f"aber aktuell ist '{actual_lbl}' ({norm}) verbunden. Vorgang ohne Schreibzugriff gestoppt."
        )
    return True, ""


def _run_adb(
    adb_exe: str,
    args: list[str],
    *,
    timeout: float = 6.0,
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


def _normalize_fw(raw: str) -> str:
    m = _FW_RE.search(raw or "")
    return f"{m.group(1)}{m.group(2)}" if m else ""


def _probe_adb_serial(
    adb_exe: str,
    serial: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> DetectedGoggle | None:
    probe_cmd = (
        "echo DEV=$(getprop ro.product.device); "
        "echo BLD=$(getprop ro.build.display.id); "
        "echo INC=$(getprop ro.build.version.incremental); "
        "echo FW0=$(getprop dji.prop.external_version); "
        "echo FW1=$(getprop dji.firmware.version); "
        "echo FW2=$(getprop ro.dji.version); "
        "echo FW3=$(cat /etc/dji_version /system/etc/firmware_version /etc/dji_fw_version 2>/dev/null | head -n 1); "
        "[ -d /blackbox/halo ] && echo HALO=1 || echo HALO=0; "
        "echo HVER=$(cat /blackbox/halo/.halo_version 2>/dev/null | head -n 1); "
        "[ -d /blackbox/wtfos ] && echo WTFOS=1 || echo WTFOS=0; "
        "[ -f /blackbox/wtfos/opt/bin/msp-osd -o -f /opt/bin/msp-osd ] && echo MSPOSD=1 || echo MSPOSD=0; "
        "[ -f /vendor/mod_n3_menu.so ] && echo N3MOD=1 || echo N3MOD=0; "
        "[ -f /vendor/lib64/libodji_loader.so -o -d /data/local/tmp/odji ] && echo ODJI=1 || echo ODJI=0; "
        "grep -q G3ROOT /proc/mounts 2>/dev/null && echo SECSIGHT=1 || echo SECSIGHT=0"
    )
    try:
        r = _run_adb(adb_exe, ["-s", serial, "shell", probe_cmd], timeout=6.0, runner=runner)
    except Exception:
        return None
    if r.returncode != 0:
        return None

    kv: dict[str, str] = {}
    for line in (r.stdout or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()

    dev_id = kv.get("DEV", "")
    if not dev_id:
        return None
    fam = classify_device_id(dev_id)
    fw = (
        _normalize_fw(kv.get("FW0", ""))
        or _normalize_fw(kv.get("FW1", ""))
        or _normalize_fw(kv.get("FW2", ""))
        or _normalize_fw(kv.get("FW3", ""))
        or _normalize_fw(kv.get("BLD", ""))
    )
    inc = kv.get("INC", "").strip()
    if fam == "n3" and inc:
        fw = N3_BUILD_TO_FW.get(inc, f"build-{inc}")

    if kv.get("SECSIGHT") == "1" or serial == "G3SDADB":
        mod_plat = "Second-Sight SD-OS"
    elif kv.get("HALO") == "1":
        hver = kv.get("HVER", "")
        mod_plat = f"HaloOS {hver}".strip()
    elif kv.get("WTFOS") == "1":
        mod_plat = "WTFOS + msp-osd" if kv.get("MSPOSD") == "1" else "WTFOS"
    elif kv.get("N3MOD") == "1":
        mod_plat = "BrightDJI / OpenN3 aktiv"
    elif kv.get("ODJI") == "1":
        mod_plat = "OpenDJI Root aktiv"
    else:
        mod_plat = "Stock / ADB aktiv"

    return DetectedGoggle(
        family=fam,
        product_name=FAMILY_LABELS.get(fam, dev_id),
        connected_adb=True,
        connected_usb=True,
        usb_hint="ADB",
        serial=serial,
        device_id=dev_id,
        firmware=fw,
        build_id=kv.get("BLD", ""),
        mod_platform=mod_plat,
        capabilities=FAMILY_CAPABILITIES.get(fam, FAMILY_CAPABILITIES["unknown"]),
    )


def detect_all_connected_goggles(
    cfg: StreamConfig | None = None,
    *,
    adb_exe: str = "",
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    usb_model_fn: Callable[[], str] = detect_goggles_usb_model,
) -> list[DetectedGoggle]:
    """Return all currently attached DJI goggles across ADB and passive Windows USB enumeration."""
    exe = adb_exe or find_adb(cfg.adb_path if cfg else "")
    found: list[DetectedGoggle] = []
    try:
        r = _run_adb(exe, ["devices"], timeout=4.0, runner=runner)
    except Exception:
        r = None

    if r is not None and r.returncode == 0:
        for line in (r.stdout or "").splitlines()[1:]:
            parts = line.strip().split()
            if len(parts) >= 2 and parts[1] == "device":
                g = _probe_adb_serial(exe, parts[0], runner=runner)
                if g is not None:
                    found.append(g)

    if found:
        return found

    # Fallback: passive USB VID_2CA3 detection without ADB online yet
    usb_model = usb_model_fn()
    if usb_model == "goggles_v2":
        found.append(
            DetectedGoggle(
                family="goggles_v2",
                product_name=FAMILY_LABELS["goggles_v2"],
                connected_adb=False,
                connected_usb=True,
                usb_hint="VID_2CA3&PID_001F",
                mod_platform="USB Bulk / RMVT bereit (ADB noch nicht aktiv)",
                capabilities=FAMILY_CAPABILITIES["goggles_v2"],
            )
        )
    elif usb_model == "integra_halo":
        found.append(
            DetectedGoggle(
                family="integra",
                product_name="DJI Goggles Integra / Goggles 2 (HaloOS USB)",
                connected_adb=False,
                connected_usb=True,
                usb_hint="VID_2CA3&PID_0021",
                mod_platform="HaloOS USB erkannt (ADB-Autorisierung prüfen)",
                capabilities=FAMILY_CAPABILITIES["integra"],
            )
        )
    elif usb_model == "n3":
        usb_st = goggles_on_usb() if usb_model_fn is detect_goggles_usb_model else "ready"
        found.append(
            DetectedGoggle(
                family="n3",
                product_name="DJI Goggles N3 / Goggles 3 / Goggles 2 (Stock USB)",
                connected_adb=False,
                connected_usb=True,
                usb_hint=f"VID_2CA3&PID_0020 ({usb_st})",
                mod_platform="Stock USB erkannt (ADB-Session aktivierbar)",
                capabilities=FAMILY_CAPABILITIES["n3"],
            )
        )
    return found


def detect_primary_goggle(
    cfg: StreamConfig | None = None,
    *,
    adb_exe: str = "",
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    usb_model_fn: Callable[[], str] = detect_goggles_usb_model,
) -> DetectedGoggle:
    """Return the primary attached DJI goggle (or an empty disconnected ``DetectedGoggle``)."""
    items = detect_all_connected_goggles(cfg, adb_exe=adb_exe, runner=runner, usb_model_fn=usb_model_fn)
    return items[0] if items else DetectedGoggle()


def is_usb_or_adb_non_n3(
    cfg: StreamConfig | None = None,
    *,
    adb_exe: str = "",
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    usb_model_fn: Callable[[], str] = detect_goggles_usb_model,
) -> tuple[bool, str]:
    """Return ``(True, reason)`` if a non-N3 goggle is clearly attached on USB or ADB.

    Used by N3's low-level ``run_in_dji_services`` (`blackbox 19/31` USB trigger) so it
    NEVER fires when Goggles V2 (`PID_001F`), HaloOS (`PID_0021`), Goggles 3 (`e3t_zv902`),
    Goggles 2 (`e3t_zv900`), or Integra (`e3t_zv901`) is connected.
    """
    usb_m = usb_model_fn()
    if usb_m == "integra_halo":
        return True, (
            "BRICK-SAFETY BLOCK: DJI Goggles Integra/2 (HaloOS PID_0021) erkannt. "
            "N3 USB-Trigger (blackbox 19/31) ist für Integra/Goggles 2 gesperrt."
        )
    if usb_m == "goggles_v2":
        return True, (
            "BRICK-SAFETY BLOCK: DJI FPV Goggles V2 (PID_001F) erkannt. "
            "N3 USB-Trigger (blackbox 19/31) ist für Goggles V2 gesperrt."
        )
    # Also check ADB if an E3T headset (e.g. Goggles 3 e3t_zv902 on PID_0020!) already has ADB open
    exe = adb_exe or find_adb(cfg.adb_path if cfg else "")
    try:
        r = _run_adb(exe, ["devices"], timeout=2.5, runner=runner)
    except Exception:
        return False, ""
    if r.returncode != 0:
        return False, ""
    serials = [
        ln.strip().split()[0]
        for ln in (r.stdout or "").splitlines()[1:]
        if len(ln.strip().split()) >= 2 and ln.strip().split()[1] == "device"
    ]
    for ser in serials:
        try:
            pr = _run_adb(exe, ["-s", ser, "shell", "getprop ro.product.device"], timeout=2.5, runner=runner)
        except Exception:
            continue
        if pr.returncode == 0:
            dev_id = (pr.stdout or "").strip().splitlines()[0].strip() if (pr.stdout or "").strip() else ""
            if dev_id and classify_device_id(dev_id) != "n3":
                ok, msg = guard_require_goggle_family(dev_id, {"n3"}, "N3 USB-Service-Trigger (19/31)")
                if not ok:
                    return True, msg
    return False, ""
