# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only live telemetry & safe 5D-Stick orientation helper for DJI Goggles N3.

Reads live performance counters from ``/data/local/tmp/odji/analog_disp.log``,
``/data/dji/analog/analog.conf``, ``/data/local/tmp/odji/o4_race_boost.conf``, and
``/data/local/tmp/odji/n3_menu.log`` in a single lightweight ADB shell call — zero
writes on read, zero ``/system`` touches ever.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from .goggles_detect import FAMILY_LABELS, classify_device_id, guard_require_goggle_family

STICK_MODES: tuple[tuple[str, str], ...] = (
    ("0", "Normal"),
    ("1", "Vertical"),
    ("2", "180°"),
)

_LOW_LAT_NAMES = {
    0: "Off",
    1: "Standard",
    2: "Ultra",
    3: "CRT Zero-Flip",
}

_O4_MODE_BY_NUM = {
    "0": "off",
    "1": "clean",
    "2": "60hz",
    "3": "67hz",
    "4": "brechstange",
}

_SHM3_RE = re.compile(
    r"shm3:.*?\bfps=(?P<fps>[0-9.]+).*?\bfreq=(?P<freq>\d+)MHz.*?\brssi=(?P<rssi>-?\d+)dB"
    r".*?\bhsync=(?P<hsync>\d+)%.*?\bwork_us=(?P<work>\d+).*?\blat_us=(?P<p50>\d+)/(?P<p95>\d+)"
)
_CRT_RE = re.compile(
    r"crt:\s+zero_flip=(?P<zf>\d+)/(?P<tot>\d+)\s+latches=(?P<latches>\d+)\s+mono=(?P<mono>\d+)\s+pal=(?P<pal>\d+)"
    r"(?:.*?\bslack_min_us=(?P<slack>-?\d+))?(?:.*?\blate=(?P<late>\d+))?(?:.*?\bsteps=(?P<steps>\d+))?"
)
_LCD_RE = re.compile(r"LCDPHASE\s+(.+)")
_BOOT_RE = re.compile(r"(?:menu_supervisor|boot)[^\r\n]*?(\d+(?:\.\d+)?)\s*s\b", re.IGNORECASE)


@dataclass(frozen=True)
class LiveTelemetry:
    connected: bool = False
    device_id: str = ""
    fps: float | None = None
    lat_p50_ms: float | None = None
    lat_p95_ms: float | None = None
    work_ms: float | None = None
    rssi_db: int | None = None
    hsync_pct: int | None = None
    freq_mhz: int | None = None
    crt_zero_flips: int | None = None
    crt_total: int | None = None
    crt_slack_us: int | None = None
    crt_late: int | None = None
    crt_steps: int | None = None
    crt_pal: bool = False
    lcd_state: str = "Stock 60 Hz"
    low_latency_mode: int = 0
    stick_invert: int = 0
    o4_boost_mode: str = "off"
    boot_note: str = ""
    error: str = ""

    @property
    def latency_tile(self) -> tuple[str, str]:
        if self.lat_p50_ms is not None and self.lat_p95_ms is not None:
            fps_s = f" · {self.fps:.1f} fps" if self.fps is not None else ""
            return f"{self.lat_p50_ms:.2f} ms", f"p95 {self.lat_p95_ms:.2f} ms{fps_s}"
        return "–", _LOW_LAT_NAMES.get(self.low_latency_mode, "Analog inaktiv")

    @property
    def crt_tile(self) -> tuple[str, str]:
        if self.crt_zero_flips is not None and self.crt_total:
            slack_s = f"Slack {self.crt_slack_us / 1000.0:+.2f} ms" if self.crt_slack_us is not None else "Zero-Flip"
            step_s = f" · {self.crt_steps} Steps" if self.crt_steps else ""
            late_s = f" · {self.crt_late} late" if self.crt_late else ""
            return f"{self.crt_zero_flips}/{self.crt_total}", f"{slack_s}{step_s}{late_s}"
        return "–", _LOW_LAT_NAMES.get(self.low_latency_mode, "Off")

    @property
    def lcd_tile(self) -> tuple[str, str]:
        low = self.lcd_state.lower()
        if "59.94" in low or "crt" in low or "moved by" in low or "fast-catch" in low or "drift step" in low:
            return "59.94 Hz", self.lcd_state[:44]
        if "50.00" in low or "pal" in low:
            return "50.00 Hz", self.lcd_state[:44]
        return "60.00 Hz", self.lcd_state[:44]

    @property
    def headset_label(self) -> str:
        fam = classify_device_id(self.device_id)
        return FAMILY_LABELS.get(fam, self.device_id or "Goggles N3")

    @property
    def mode_tile(self) -> tuple[str, str]:
        o4 = self.o4_boost_mode or "off"
        stick_lbl = dict(STICK_MODES).get(str(self.stick_invert), "Normal")
        return f"O4: {o4.upper()}", f"Stick: {stick_lbl}" + (f" · {self.boot_note}" if self.boot_note else "")


def _parse_kv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def parse_goggles_telemetry(
    disp_log: str,
    analog_conf: str,
    o4_conf: str = "",
    menu_log: str = "",
    *,
    connected: bool = True,
    device_id: str = "e3t_zv300",
) -> LiveTelemetry:
    """Parse live N3 telemetry logs and config files into structured metrics."""
    conf = _parse_kv(analog_conf)
    o4 = _parse_kv(o4_conf)

    def _int(d: dict[str, str], k: str, default: int = 0) -> int:
        try:
            return int(d.get(k, str(default)))
        except ValueError:
            return default

    stick_invert = max(0, min(2, _int(conf, "stick_invert", 0)))
    low_lat = max(0, min(3, _int(conf, "low_latency", 0)))
    o4_raw = (o4.get("mode") or "off").strip().lower()
    o4_mode = _O4_MODE_BY_NUM.get(o4_raw, o4_raw)

    fps: float | None = None
    lat_p50: float | None = None
    lat_p95: float | None = None
    work_ms: float | None = None
    rssi: int | None = None
    hsync: int | None = None
    freq: int | None = None

    crt_zf: int | None = None
    crt_tot: int | None = None
    crt_slack: int | None = None
    crt_late: int | None = None
    crt_steps: int | None = None
    crt_pal = False
    lcd_state = "Stock 60 Hz"

    for line in (disp_log or "").splitlines():
        m_shm = _SHM3_RE.search(line)
        if m_shm:
            fps = float(m_shm.group("fps"))
            freq = int(m_shm.group("freq"))
            rssi = int(m_shm.group("rssi"))
            hsync = int(m_shm.group("hsync"))
            work_ms = int(m_shm.group("work")) / 1000.0
            lat_p50 = int(m_shm.group("p50")) / 1000.0
            lat_p95 = int(m_shm.group("p95")) / 1000.0
        m_crt = _CRT_RE.search(line)
        if m_crt:
            crt_zf = int(m_crt.group("zf"))
            crt_tot = int(m_crt.group("tot"))
            crt_pal = m_crt.group("pal") == "1"
            if m_crt.group("slack") is not None:
                crt_slack = int(m_crt.group("slack"))
            if m_crt.group("late") is not None:
                crt_late = int(m_crt.group("late"))
            if m_crt.group("steps") is not None:
                crt_steps = int(m_crt.group("steps"))
        m_lcd = _LCD_RE.search(line)
        if m_lcd:
            lcd_state = m_lcd.group(1).strip()

    boot_note = ""
    for line in reversed((menu_log or "").splitlines()):
        m_b = _BOOT_RE.search(line)
        if m_b:
            boot_note = f"Boot {m_b.group(1)}s"
            break
        if "dji_glasses" in line and "bound" in line:
            boot_note = "Fast-Boot OK"
            break

    return LiveTelemetry(
        connected=connected,
        device_id=(device_id or "").strip(),
        fps=fps,
        lat_p50_ms=lat_p50,
        lat_p95_ms=lat_p95,
        work_ms=work_ms,
        rssi_db=rssi,
        hsync_pct=hsync,
        freq_mhz=freq,
        crt_zero_flips=crt_zf,
        crt_total=crt_tot,
        crt_slack_us=crt_slack,
        crt_late=crt_late,
        crt_steps=crt_steps,
        crt_pal=crt_pal,
        lcd_state=lcd_state,
        low_latency_mode=low_lat,
        stick_invert=stick_invert,
        o4_boost_mode=o4_mode,
        boot_note=boot_note,
    )


def _shell(dev: Any, cmd: str, *, timeout: float) -> Any:
    """Execute one ADB shell command via ``DeviceController.shell`` (with legacy ``run_adb`` stub fallback)."""
    if hasattr(dev, "shell"):
        return dev.shell(cmd, timeout=timeout)
    if hasattr(dev, "run_adb"):
        return dev.run_adb(["shell", cmd], timeout=timeout)
    raise AttributeError(f"{type(dev).__name__} has neither .shell() nor .run_adb()")


def read_live_telemetry(dev: Any) -> LiveTelemetry:
    """Single read-only ADB query fetching latest N3 Analog/CRT/LCD/O4 telemetry."""
    sep = "===BRIGHTDJI_TELEM_SEP==="
    cmd = (
        f"getprop ro.product.device 2>/dev/null; "
        f"echo '{sep}'; tail -n 120 /data/local/tmp/odji/analog_disp.log 2>/dev/null; "
        f"echo '{sep}'; cat /data/dji/analog/analog.conf 2>/dev/null; "
        f"echo '{sep}'; cat /data/local/tmp/odji/o4_race_boost.conf 2>/dev/null; "
        f"echo '{sep}'; tail -n 40 /data/local/tmp/odji/n3_menu.log 2>/dev/null"
    )
    try:
        res = _shell(dev, cmd, timeout=5.0)
    except Exception as exc:
        return LiveTelemetry(connected=False, error=str(exc))
    if res.returncode != 0:
        err = (res.stderr or res.stdout or "Keine ADB-Verbindung").strip()
        return LiveTelemetry(connected=False, error=err)
    parts = (res.stdout or "").split(sep)
    dev_id = (parts[0] if len(parts) > 0 else "").strip()
    disp_log = parts[1] if len(parts) > 1 else ""
    analog_conf = parts[2] if len(parts) > 2 else ""
    o4_conf = parts[3] if len(parts) > 3 else ""
    menu_log = parts[4] if len(parts) > 4 else ""
    return parse_goggles_telemetry(disp_log, analog_conf, o4_conf, menu_log, connected=True, device_id=dev_id)


def write_stick_invert(dev: Any, mode: int) -> tuple[bool, str]:
    """Persist ``stick_invert=<0|1|2>`` into ``/data/dji/analog/analog.conf`` (N3-guarded, atomic)."""
    if mode not in (0, 1, 2):
        return False, f"Ungültiger 5D-Stick-Modus: {mode}"
    try:
        probe = _shell(dev, "getprop ro.product.device", timeout=4.0)
        actual_dev = (probe.stdout or "").strip() if probe.returncode == 0 else ""
    except Exception:
        actual_dev = ""
    ok_g, msg_g = guard_require_goggle_family(actual_dev, ("n3",), "5D-Stick-Ausrichtung speichern")
    if not ok_g:
        return False, msg_g
    script = (
        "mkdir -p /data/dji/analog && "
        "f=/data/dji/analog/analog.conf; t=$f.tmp; "
        "{ [ -f \"$f\" ] && grep -v '^stick_invert=' \"$f\" 2>/dev/null || true; "
        f"echo 'stick_invert={mode}'; }} > \"$t\" && mv -f \"$t\" \"$f\" && "
        "grep '^stick_invert=' \"$f\""
    )
    try:
        res = _shell(dev, script, timeout=6.0)
    except Exception as exc:
        return False, f"ADB-Fehler: {exc}"
    if res.returncode != 0 or f"stick_invert={mode}" not in (res.stdout or ""):
        return False, f"Konnte stick_invert nicht speichern: {(res.stderr or res.stdout).strip()}"
    lbl = dict(STICK_MODES).get(str(mode), str(mode))
    return True, f"5D-Stick auf '{lbl}' gespeichert (wirkt sofort live & beim nächsten Analog-Start)."
