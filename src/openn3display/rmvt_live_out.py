# SPDX-License-Identifier: GPL-3.0-or-later
"""USB Bulk `RMVT` (`0x524d5654`) Live-Video-Out viewer for DJI FPV Goggles V2 (`0x2CA3:0x001F`).

Clean-room Python implementation of the MIT-licensed `fpv-wtf/voc-poc` handshake:
1. Claims USB interface 3 (Bulk OUT + Bulk IN) on `VID_2CA3&PID_001F` without modifying any goggles state.
2. Sends the 4-byte magic token `b"RMVT"` (`0x52 0x4D 0x56 0x54`) once to Bulk OUT.
3. Streams live Bulk IN video packets straight into low-latency `ffplay` on the PC (and/or optional `.ts` capture).
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from typing import Callable

from .paths import resource_root

DJI_VID = 0x2CA3
GOGGLES_V2_PID = 0x001F
RMVT_INTERFACE = 3
RMVT_MAGIC = b"RMVT"  # 0x52 0x4D 0x56 0x54
_WINGET_LINKS = Path(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Links")


def find_ffplay() -> str:
    """Locate `ffplay.exe` in bundled `bin/`, system `PATH`, or WinGet links."""
    exe_name = "ffplay.exe" if sys.platform == "win32" else "ffplay"
    bundled = resource_root() / "bin" / exe_name
    if bundled.is_file():
        return str(bundled)
    found = shutil.which("ffplay")
    if found:
        return found
    if _WINGET_LINKS.is_dir():
        found_wg = shutil.which("ffplay", path=str(_WINGET_LINKS))
        if found_wg:
            return found_wg
    return ""


def select_rmvt_endpoints(device: object) -> tuple[int, int, int]:
    """Inspect a PyUSB device configuration and return ``(iface_num, ep_out_addr, ep_in_addr)``.

    Prefers interface 3 (`voc-poc` default on Goggles V1/V2), falling back to any vendor-specific
    (`bInterfaceClass == 0xFF`) interface exposing both Bulk OUT and Bulk IN endpoints.
    """
    candidates: list[tuple[int, int, int]] = []
    for cfg in device:  # type: ignore[attr-defined]
        for iface in cfg:
            if getattr(iface, "bAlternateSetting", 0) != 0:
                continue
            ep_out: int | None = None
            ep_in: int | None = None
            for ep in iface:
                # bmAttributes & 0x03 == 2 -> Bulk transfer
                if (ep.bmAttributes & 0x03) != 2:
                    continue
                if (ep.bEndpointAddress & 0x80) == 0 and ep_out is None:
                    ep_out = int(ep.bEndpointAddress)
                elif (ep.bEndpointAddress & 0x80) != 0 and ep_in is None:
                    ep_in = int(ep.bEndpointAddress)
            if ep_out is not None and ep_in is not None:
                inum = int(iface.bInterfaceNumber)
                if inum == RMVT_INTERFACE:
                    return inum, ep_out, ep_in
                if int(getattr(iface, "bInterfaceClass", 0)) == 0xFF:
                    candidates.append((inum, ep_out, ep_in))
    if candidates:
        return candidates[0]
    raise RuntimeError("Kein RMVT USB-Bulk-Video-Interface auf der Goggles V2 gefunden (WinUSB-Treiber für MI_03 nötig).")


class RmvtLiveViewer:
    """Background USB `RMVT` -> `ffplay` live preview worker for DJI FPV Goggles V2."""

    def __init__(self, on_log: Callable[[str], None] | None = None) -> None:
        self._on_log = on_log
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()

    def _log(self, msg: str) -> None:
        if self._on_log:
            self._on_log(msg)

    @property
    def is_running(self) -> bool:
        t = self._thread
        return t is not None and t.is_alive()

    def start(self, *, ffplay_path: str = "", on_exit: Callable[[str], None] | None = None) -> tuple[bool, str]:
        with self._lock:
            if self.is_running:
                return True, "Goggles V2 RMVT Live-Vorschau läuft bereits."
            ffplay = ffplay_path or find_ffplay()
            if not ffplay:
                return False, (
                    "ffplay.exe nicht gefunden — bitte FFmpeg installieren (z. B. 'winget install Gyan.FFmpeg') "
                    "oder die Android-App für das Live-Bild nutzen."
                )
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._worker,
                args=(ffplay, on_exit),
                name="v2-rmvt-live",
                daemon=True,
            )
            self._thread.start()
            return True, "Starte Goggles V2 RMVT USB Live-Stream (FFplay öffnet sich, sobald ein Videosignal anliegt)…"

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)

    def _worker(self, ffplay: str, on_exit: Callable[[str], None] | None) -> None:
        exit_msg = "Goggles V2 RMVT Live-Vorschau beendet."
        dev = None
        claimed_iface: int | None = None
        usb_util = None
        try:
            import libusb_package
            import usb.core
            import usb.util as _uutil

            usb_util = _uutil
            backend = libusb_package.get_libusb1_backend()
            dev = usb.core.find(idVendor=DJI_VID, idProduct=GOGGLES_V2_PID, backend=backend)
            if dev is None:
                exit_msg = "Keine DJI FPV Goggles V2 (0x2CA3:0x001F) am USB-Port gefunden."
                self._log(exit_msg)
                return

            inum, ep_out, ep_in = select_rmvt_endpoints(dev)
            usb_util.claim_interface(dev, inum)
            claimed_iface = inum

            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            cmd = [
                ffplay,
                "-hide_banner",
                "-loglevel",
                "warning",
                "-fflags",
                "nobuffer",
                "-flags",
                "low_delay",
                "-framedrop",
                "-probesize",
                "32",
                "-analyzeduration",
                "1",
                "-sync",
                "ext",
                "-window_title",
                "BrightDJI — DJI FPV Goggles V2 Live Video (RMVT)",
                "-i",
                "-",
            ]
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )

            # Send 4-byte RMVT magic token to start goggles USB video feed
            dev.write(ep_out, RMVT_MAGIC, timeout=500)
            self._log(f"RMVT magic sent on interface {inum} (OUT=0x{ep_out:02X}, IN=0x{ep_in:02X})")

            while not self._stop.is_set():
                if self._proc.poll() is not None:
                    break
                try:
                    chunk = bytes(dev.read(ep_in, 16384, timeout=150))
                except usb.core.USBError as exc:
                    if isinstance(exc, usb.core.USBTimeoutError) or getattr(exc, "backend_error_code", None) == -116:
                        continue
                    raise
                if chunk and self._proc.stdin is not None:
                    try:
                        self._proc.stdin.write(chunk)
                    except (BrokenPipeError, OSError):
                        break
        except Exception as exc:
            exit_msg = f"RMVT USB-Stream Fehler: {exc}"
            self._log(exit_msg)
        finally:
            if self._proc is not None:
                try:
                    if self._proc.stdin:
                        self._proc.stdin.close()
                except Exception:
                    pass
                try:
                    self._proc.terminate()
                except Exception:
                    pass
                self._proc = None
            if dev is not None and usb_util is not None:
                if claimed_iface is not None:
                    try:
                        usb_util.release_interface(dev, claimed_iface)
                    except Exception:
                        pass
                try:
                    usb_util.dispose_resources(dev)
                except Exception:
                    pass
            if on_exit is not None:
                on_exit(exit_msg)
