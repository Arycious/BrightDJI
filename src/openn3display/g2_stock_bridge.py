# SPDX-License-Identifier: GPL-3.0-or-later
"""100 fps (~12 ms) Stock-Firmware PC -> DJI Goggles 2 (`ZV900`) & Goggles Integra (`ZV901`) USB Bridge.

Adapted from `Ammaar-Alam/goggles-bridge` (Copyright (c) 2026 Ammaar Alam, GNU GPL v3.0 or later;
see `THIRD_PARTY_NOTICES.md` section 1).

Streams any Windows display / FPV simulator (Liftoff, Uncrashed, Velocidrone, Tryp, DRL) over USB
at up to 1080p100 directly into **100 % stock, unrooted** DJI Goggles 2 & Goggles Integra in
`More -> DJI Virtual Flight` mode:
- Supports BOTH WinUSB (`libusb_package` / Zadig) AND DJI Assistant 2's verified `libusb0_device.dll`.
- Strict `DEVICE_INFO` hardware check (`E3T ZV900` / `E3T ZV901` only — never sends video to wrong hardware).
- Auto-selects NVIDIA NVENC (`h264_nvenc`), AMD AMF (`h264_amf`), Intel Quick Sync (`h264_qsv`), or `libx264`.
"""

from __future__ import annotations

import binascii
import ctypes as C
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from typing import Callable

from .paths import resource_root

VENDOR_ID, PRODUCT_ID = 0x2CA3, 0x0020
INTERFACE, OUT_ENDPOINT, IN_ENDPOINT = 4, 0x04, 0x85
VERIFIED_DJI_LIBUSB0_SHA256 = "d2c16bd7c7fb2344408259fd083c8fdbeda3b096b8c9d07e48848e99fc2c3743"
DEFAULT_DJI_DLL = Path(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "libusb0_device.dll")
_WINGET_LINKS = Path(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Links")

V1_OVERHEAD = 13
V1_MAX_LENGTH = 1023
VIDEO_CMD = (0x0B, 0x53)
VIDEO_HEADER_SIZE = 32
MAX_PC_VIDEO_CHUNK = V1_MAX_LENGTH - V1_OVERHEAD - VIDEO_HEADER_SIZE

PC_ADDR = (10, 1)
GOGGLES_ADDR = 0x1C
HEARTBEAT_CMD = (0x00, 0x00)
DEVICE_INFO_CMD = (0x00, 0xFF)
SIM_MODE_CMD = (0x0B, 0x1A)
HEARTBEAT_SECONDS = 0.5

SUPPORTED_MODELS: dict[str, str] = {
    "ZV900": "DJI Goggles 2",
    "ZV901": "DJI Goggles Integra",
}
SIMULATOR_HINT = (
    "Brille antwortet, ignoriert aber den Simulator-Modus — öffne in der Brille 'Mehr > DJI Virtual Flight'!"
)

_AUD_RE = re.compile(rb"\x00\x00(?:\x00)?\x01\x09")
_START_RE = re.compile(rb"\x00\x00(?:\x00)?\x01")


def _crc8_table(poly: int) -> tuple[int, ...]:
    out: list[int] = []
    for val in range(256):
        for _ in range(8):
            val = (val >> 1) ^ (poly if (val & 1) else 0)
        out.append(val)
    return tuple(out)


_CRC8_TAB = _crc8_table(0x8C)
_REV_BITS = bytes(int(f"{v:08b}"[::-1], 2) for v in range(256))


def crc8(data: bytes | bytearray | memoryview) -> int:
    val = 0x77
    for b in data:
        val = _CRC8_TAB[val ^ b]
    return val


def crc16(data: bytes | bytearray | memoryview) -> int:
    val = binascii.crc_hqx(bytes(data).translate(_REV_BITS), 0x496C)
    return (_REV_BITS[val & 255] << 8) | _REV_BITS[val >> 8]


def video_fragments(frame: bytes, chunk_size: int, chunk_id: int, timestamp_ms: int | None = None) -> list[bytes]:
    """Fragment one non-empty H.264 access unit into Virtual Flight 32-byte header payloads."""
    if not frame:
        raise ValueError("Empty H.264 access unit")
    payloads: list[bytes] = []
    for off in range(0, len(frame), chunk_size):
        chunk = frame[off : off + chunk_size]
        ms = (time.time_ns() // 1_000_000) if timestamp_ms is None else timestamp_ms
        ts32 = ((ms + (1 << 31)) % (1 << 32)) - (1 << 31)
        hdr = struct.pack(
            "<BBBBIqIIB7x",
            0,
            len(frame) > chunk_size,
            off + len(chunk) == len(frame),
            0,
            (chunk_id + len(payloads)) & 0xFFFFFFFF,
            ts32,
            VIDEO_HEADER_SIZE,
            len(chunk),
            off == 0,
        )
        payloads.append(hdr + chunk)
    return payloads


@dataclass(frozen=True)
class V1Packet:
    """DUML V1 control/video packet on the PC USB route."""

    command_set: int
    command_id: int
    sender_type: int
    sender_id: int
    receiver_type: int
    receiver_id: int
    is_response: int
    ack: int
    sequence: int
    payload: bytes = b""

    @property
    def command(self) -> tuple[int, int]:
        return self.command_set, self.command_id

    def serialize(self) -> bytes:
        length = len(self.payload) + V1_OVERHEAD
        if length > V1_MAX_LENGTH:
            raise ValueError("V1 packet exceeds 10-bit length limit")
        hdr = b"\x55" + struct.pack("<H", length | 0x400)
        body = (
            hdr
            + bytes(
                (
                    crc8(hdr),
                    (self.sender_type & 0x1F) | ((self.sender_id & 0x07) << 5),
                    (self.receiver_type & 0x1F) | ((self.receiver_id & 0x07) << 5),
                )
            )
            + struct.pack(
                "<HBBB",
                self.sequence & 0xFFFF,
                ((self.is_response & 1) << 7) | ((self.ack & 3) << 5),
                self.command_set & 0xFF,
                self.command_id & 0xFF,
            )
            + self.payload
        )
        return body + struct.pack("<H", crc16(body))

    @classmethod
    def parse(cls, data: bytes | bytearray) -> V1Packet:
        b = bytes(data)
        if len(b) < V1_OVERHEAD or b[0] != 0x55:
            raise ValueError("Missing V1 header")
        size_ver = struct.unpack_from("<H", b, 1)[0]
        if (size_ver >> 10) != 1 or (size_ver & V1_MAX_LENGTH) != len(b):
            raise ValueError("V1 version or length mismatch")
        if crc8(b[:3]) != b[3] or crc16(b[:-2]) != struct.unpack_from("<H", b, len(b) - 2)[0]:
            raise ValueError("V1 CRC mismatch")
        if b[8] & 0x1F:
            raise ValueError("Unsupported V1 reserved/encryption bits")
        return cls(
            b[9],
            b[10],
            b[4] & 0x1F,
            b[4] >> 5,
            b[5] & 0x1F,
            b[5] >> 5,
            b[8] >> 7,
            (b[8] >> 5) & 3,
            struct.unpack_from("<H", b, 6)[0],
            b[11:-2],
        )


class V1Stream:
    """Reassemble CRC-validated DUML V1 packets across arbitrary USB reads."""

    def __init__(self) -> None:
        self.buffer = bytearray()

    def feed(self, data: bytes | bytearray) -> list[V1Packet]:
        self.buffer.extend(data)
        out: list[V1Packet] = []
        while len(self.buffer) >= 4:
            sv = struct.unpack_from("<H", self.buffer, 1)[0]
            sz = sv & V1_MAX_LENGTH
            if self.buffer[0] != 0x55 or (sv >> 10) != 1 or sz < V1_OVERHEAD or crc8(self.buffer[:3]) != self.buffer[3]:
                del self.buffer[0]
                continue
            if len(self.buffer) < sz:
                break
            try:
                pkt = V1Packet.parse(self.buffer[:sz])
            except ValueError:
                del self.buffer[0]
                continue
            out.append(pkt)
            del self.buffer[:sz]
        return out


def make_heartbeat(seq: int) -> V1Packet:
    return V1Packet(*HEARTBEAT_CMD, *PC_ADDR, GOGGLES_ADDR, 0, 0, 2, seq, bytes.fromhex("000020000000"))


def make_device_info(seq: int) -> V1Packet:
    return V1Packet(*DEVICE_INFO_CMD, *PC_ADDR, GOGGLES_ADDR, 1, 0, 2, seq, b"\x00")


def make_sim_mode(seq: int) -> V1Packet:
    return V1Packet(*SIM_MODE_CMD, *PC_ADDR, GOGGLES_ADDR, 0, 0, 2, seq, bytes.fromhex("01010000"))


@dataclass
class _PendingReq:
    packet: V1Packet
    sent_at: float
    attempts: int = 1


class ControlSession:
    """Stateful Virtual Flight control handshake (`heartbeat -> identity -> simulator -> ready`)."""

    def __init__(self, *, enter_simulator: bool = True) -> None:
        self.enter_simulator = enter_simulator
        self.sequence = 0
        self.state = "new"
        self.identity = ""
        self.model = ""
        self.pending: dict[int, _PendingReq] = {}
        self.started_at: float | None = None
        self.unanswered_heartbeats: int | None = None
        self.next_heartbeat: float = 0.0

    def reserve_sequence(self) -> int:
        if self.state == "failed":
            raise RuntimeError("Session failed")
        for _ in range(65536):
            seq = self.sequence
            self.sequence = (self.sequence + 1) & 0xFFFF
            if seq not in self.pending:
                return seq
        raise RuntimeError("Sequence space exhausted")

    def _new(self, factory: Callable[[int], V1Packet], now: float) -> V1Packet:
        pkt = factory(self.reserve_sequence())
        self.pending[pkt.sequence] = _PendingReq(pkt, now)
        return pkt

    def _fail(self, msg: str) -> None:
        self.state = "failed"
        self.pending.clear()
        raise RuntimeError(msg)

    def poll(self, now: float) -> list[V1Packet]:
        if self.state == "failed":
            raise RuntimeError("Session failed")
        if self.started_at is None:
            self.started_at = now
            self.next_heartbeat = now
            self.state = "heartbeat"
        if self.state not in ("ready", "identified") and (now - self.started_at) >= 4.0:
            self._fail("USB-Handshake Timeout — ist die Goggles 2 / Integra eingeschaltet und im Virtual-Flight-Modus?")
        outgoing: list[V1Packet] = []
        for seq, item in list(self.pending.items()):
            if (now - item.sent_at) < 0.5:
                continue
            if item.packet.command == HEARTBEAT_CMD:
                del self.pending[seq]
                if self.unanswered_heartbeats is not None:
                    self.unanswered_heartbeats += 1
                    if self.unanswered_heartbeats >= 3:
                        self._fail("Verbindung verloren (3 unbeantwortete Heartbeats).")
            elif item.attempts >= 3:
                if item.packet.command == SIM_MODE_CMD:
                    self._fail(SIMULATOR_HINT)
                self._fail("Keine Antwort der Brille nach 3 Versuchen.")
            else:
                item.attempts += 1
                item.sent_at = now
                outgoing.append(item.packet)
        if now >= self.next_heartbeat:
            outgoing.append(self._new(make_heartbeat, now))
            self.next_heartbeat = now + HEARTBEAT_SECONDS
        return outgoing

    def receive(self, reply: V1Packet, now: float) -> list[V1Packet]:
        if self.state == "failed":
            return []
        pend = self.pending.get(reply.sequence)
        if pend is None or not reply.is_response:
            return []
        req = pend.packet
        if (reply.command, reply.sender_type, reply.sender_id, reply.receiver_type, reply.receiver_id) != (
            req.command,
            req.receiver_type,
            req.receiver_id,
            req.sender_type,
            req.sender_id,
        ):
            return []
        del self.pending[reply.sequence]
        if reply.payload[:1] != b"\x00":
            self._fail(f"Brille hat Befehl {req.command_set:02X}/{req.command_id:02X} abgelehnt.")
        if reply.command == HEARTBEAT_CMD:
            self.unanswered_heartbeats = 0
            if self.state == "heartbeat":
                self.state = "identity"
                return [self._new(make_device_info, now)]
        elif reply.command == DEVICE_INFO_CMD and self.state == "identity":
            self.identity = reply.payload[1:].rstrip(b"\x00").decode("ascii", errors="replace")
            matched = next(
                (lbl for code, lbl in SUPPORTED_MODELS.items() if self.identity.upper().startswith(f"E3T {code}")),
                "",
            )
            if not matched:
                self._fail(
                    f"BRICK-SAFETY / MODELL-CHECK: '{self.identity}' ist keine Goggles 2 (ZV900) oder Integra (ZV901). "
                    "Für Goggles N3 nutze den Tab 'Stream'."
                )
            self.model = matched
            if not self.enter_simulator:
                self.state = "identified"
                return []
            self.state = "simulator"
            return [self._new(make_sim_mode, now)]
        elif reply.command == SIM_MODE_CMD and self.state == "simulator":
            self.state = "ready"
        return []


class PcVideoPacketizer:
    """Fragment H.264 access units into DUML V1 packets for the Goggles 2 / Integra PC USB route."""

    def __init__(self, *, chunk_id: int = 0) -> None:
        self.chunk_id = chunk_id & 0xFFFFFFFF

    def packetize(
        self,
        frame: bytes,
        next_sequence: Callable[[], int],
        *,
        timestamp_ms: int | None = None,
    ) -> list[bytes]:
        payloads = video_fragments(frame, MAX_PC_VIDEO_CHUNK, self.chunk_id, timestamp_ms)
        self.chunk_id = (self.chunk_id + len(payloads)) & 0xFFFFFFFF
        return [
            V1Packet(*VIDEO_CMD, *PC_ADDR, GOGGLES_ADDR, 1, 0, 0, next_sequence(), pl).serialize()
            for pl in payloads
        ]


def strip_aud(data: bytes | bytearray) -> bytes:
    """Strip the leading H.264 Access Unit Delimiter (NAL type 9) from one access unit."""
    b = bytes(data)
    aud = _AUD_RE.match(b)
    if not aud:
        raise ValueError("Encoder output must begin each access unit with an AUD")
    m = _START_RE.search(b, aud.end())
    if m is None:
        raise ValueError("Empty H.264 access unit")
    return b[m.start() :]


class AccessUnitStream:
    """Split a continuous AUD-delimited Annex-B H.264 byte stream into complete frames."""

    def __init__(self, max_frame_bytes: int = 2 * 1024 * 1024) -> None:
        self.limit = max_frame_bytes
        self.buffer = bytearray()

    def feed(self, data: bytes | bytearray) -> list[bytes]:
        self.buffer.extend(data)
        bounds = [m.start() for m in _AUD_RE.finditer(self.buffer)]
        if not bounds:
            if len(self.buffer) > self.limit:
                self.buffer.clear()
            return []
        if bounds[0] > 0:
            del self.buffer[: bounds[0]]
            bounds = [b - bounds[0] for b in bounds]
        frames: list[bytes] = []
        for s, e in zip(bounds, bounds[1:]):
            if (e - s) <= self.limit:
                try:
                    frames.append(strip_aud(self.buffer[s:e]))
                except ValueError:
                    pass
        if len(bounds) > 1:
            del self.buffer[: bounds[-1]]
        return frames


def find_ffmpeg() -> str:
    """Locate `ffmpeg.exe` in bundled `bin/`, system `PATH`, or WinGet links."""
    exe = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    bundled = resource_root() / "bin" / exe
    if bundled.is_file():
        return str(bundled)
    found = shutil.which("ffmpeg")
    if found:
        return found
    if _WINGET_LINKS.is_dir():
        found_wg = shutil.which("ffmpeg", path=str(_WINGET_LINKS))
        if found_wg:
            return found_wg
    return ""


def _preferred_windows_encoder() -> str:
    sys32 = Path(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    if (sys32 / "nvEncodeAPI64.dll").is_file():
        return "h264_nvenc"
    if (sys32 / "amfrt64.dll").is_file():
        return "h264_amf"
    return "libx264"


def build_ffmpeg_g2_command(
    ffmpeg_exe: str,
    *,
    fps: int = 100,
    bitrate_mbps: int = 28,
    display_index: int = 0,
    encoder: str = "",
) -> list[str]:
    """Build low-latency AUD-delimited Annex-B 1920x1080 H.264 desktop capture command for G2/Integra."""
    enc = encoder or _preferred_windows_encoder()
    fps_i = 100 if fps >= 90 else 60
    bps = max(8, min(32, int(bitrate_mbps))) * 1_000_000
    vbv = min(bps * 2 // fps_i, 400_000)
    gop = fps_i * 2
    lvl = "5.1" if fps_i > 60 else "4.2"

    vf = (
        f"ddagrab=output_idx={display_index}:framerate={fps_i}:draw_mouse=1,"
        "hwdownload,format=bgra,"
        "scale=1920:1080:force_original_aspect_ratio=decrease:flags=fast_bilinear,"
        "pad=1920:1080:(ow-iw)/2:(oh-ih)/2,format=nv12"
    )
    cmd = [
        ffmpeg_exe,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-filter_complex",
        vf,
        "-r",
        str(fps_i),
        "-an",
        "-c:v",
        enc,
    ]
    if enc == "h264_nvenc":
        cmd += ["-preset", "p1", "-tune", "ull", "-rc", "cbr", "-zerolatency", "1", "-aud", "1"]
    elif enc == "h264_amf":
        cmd += ["-usage", "ultralowlatency", "-rc", "cbr", "-aud", "1"]
    elif enc == "h264_qsv":
        cmd += ["-preset", "veryfast", "-async_depth", "1", "-aud", "1"]
    else:
        cmd += ["-preset", "ultrafast", "-tune", "zerolatency", "-x264-params", "aud=1"]

    cmd += [
        "-profile:v",
        "high",
        "-level:v",
        lvl.replace(".", "") if enc == "h264_qsv" else lvl,
        "-b:v",
        str(bps),
        "-maxrate",
        str(bps),
        "-bufsize",
        str(vbv),
        "-bf",
        "0",
        "-g",
        str(gop),
        "-flush_packets",
        "1",
        "-f",
        "h264",
        "-",
    ]
    return cmd


def _select_control_device(devices: object) -> object:
    candidates: list[tuple[object, int]] = []
    for dev in devices:  # type: ignore[attr-defined]
        for cfg in dev:
            for iface in cfg:
                if (
                    iface.bInterfaceNumber != INTERFACE
                    or iface.bAlternateSetting != 0
                    or (iface.bInterfaceClass, iface.bInterfaceSubClass, iface.bInterfaceProtocol) != (255, 67, 1)
                ):
                    continue
                eps = list(iface)
                if (
                    len(eps) == 2
                    and {(e.bEndpointAddress, e.bmAttributes) for e in eps} == {(OUT_ENDPOINT, 2), (IN_ENDPOINT, 2)}
                    and eps[0].wMaxPacketSize in (64, 512)
                ):
                    candidates.append((dev, int(eps[0].wMaxPacketSize)))
    if not candidates:
        raise RuntimeError(
            "Keine Goggles 2 / Integra auf USB-Interface 4 gefunden (Brille einschalten & 'Mehr > DJI Virtual Flight' öffnen)."
        )
    dev, pkt_sz = candidates[0]
    if pkt_sz == 64:
        raise RuntimeError("USB läuft nur mit Full-Speed (12 Mbps) — bitte ein USB-2.0/3.0 High-Speed-Datenkabel verwenden!")
    return dev


def _open_dji_libusb0_backend() -> object | None:
    if sys.platform != "win32" or C.sizeof(C.c_void_p) != 8 or not DEFAULT_DJI_DLL.is_file():
        return None
    if hashlib.sha256(DEFAULT_DJI_DLL.read_bytes()).hexdigest() != VERIFIED_DJI_LIBUSB0_SHA256:
        return None
    import usb.backend.libusb0 as libusb0

    if libusb0.get_backend(find_library=lambda _: str(DEFAULT_DJI_DLL)) is None:
        return None

    class DjiDevice(C.Structure):
        _pack_ = 1

    DjiDevice._fields_ = [
        ("next", C.POINTER(DjiDevice)),
        ("prev", C.POINTER(DjiDevice)),
        ("filename", C.c_char * 512),
        ("location", C.c_char * 512),
        ("bus", C.POINTER(libusb0._usb_bus)),
        ("descriptor", libusb0._usb_device_descriptor),
        ("config", C.POINTER(libusb0._usb_config_descriptor)),
        ("dev", C.c_void_p),
        ("devnum", C.c_uint8),
        ("num_children", C.c_uint8),
        ("children", C.POINTER(C.POINTER(DjiDevice))),
    ]

    class Backend(libusb0._LibUSB):
        def enumerate_devices(self):
            for device in super().enumerate_devices():
                yield C.cast(C.pointer(device), C.POINTER(DjiDevice)).contents

    libusb0._lib.usb_open.argtypes = [C.POINTER(DjiDevice)]
    return Backend()


class G2StockBridgeWorker:
    """Background 100 fps PC -> Stock DJI Goggles 2 / Integra Virtual-Flight streamer."""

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

    def start(
        self,
        *,
        fps: int = 100,
        bitrate_mbps: int = 28,
        display_index: int = 0,
        on_status: Callable[[str, bool], None] | None = None,
    ) -> tuple[bool, str]:
        with self._lock:
            if self.is_running:
                return True, "Stock PC-Stream für Goggles 2 / Integra läuft bereits."
            ffmpeg = find_ffmpeg()
            if not ffmpeg:
                return False, "ffmpeg.exe nicht gefunden — bitte FFmpeg installieren ('winget install Gyan.FFmpeg')."
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run,
                args=(ffmpeg, fps, bitrate_mbps, display_index, on_status),
                name="g2-stock-bridge",
                daemon=True,
            )
            self._thread.start()
            return True, (
                f"Verbinde mit Stock Goggles 2 / Integra ({fps} fps) — "
                "bitte in der Brille 'Mehr > DJI Virtual Flight' geöffnet lassen…"
            )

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
            t.join(timeout=2.5)

    def _open_usb_device(self) -> tuple[object, object]:
        import libusb_package
        import usb.core
        import usb.util

        last_err = ""
        backends = [libusb_package.get_libusb1_backend(), _open_dji_libusb0_backend()]
        for be in backends:
            if be is None:
                continue
            try:
                devs = list(usb.core.find(find_all=True, backend=be, idVendor=VENDOR_ID, idProduct=PRODUCT_ID) or [])
                if not devs:
                    continue
                dev = _select_control_device(devs)
                usb.util.claim_interface(dev, INTERFACE)
                return dev, usb.util
            except Exception as exc:
                last_err = str(exc)
        raise RuntimeError(
            last_err
            or "Keine Stock Goggles 2 / Integra (0x2CA3:0x0020 MI_04) erreichbar (WinUSB per Zadig oder DJI Assistant 2 Treiber nötig)."
        )

    def _run(
        self,
        ffmpeg: str,
        fps: int,
        bitrate_mbps: int,
        display_index: int,
        on_status: Callable[[str, bool], None] | None,
    ) -> None:
        dev = None
        usb_util = None
        end_msg = "Goggles 2 / Integra Stock PC-Stream beendet."
        end_ok = True
        try:
            import usb.core

            dev, usb_util = self._open_usb_device()
            rx_stream = V1Stream()
            session = ControlSession(enter_simulator=True)

            def _write_usb(payload: bytes) -> None:
                for off in range(0, len(payload), 16384):
                    dev.write(OUT_ENDPOINT, payload[off : off + 16384], timeout=500)  # type: ignore[attr-defined]

            def _pump_control() -> None:
                now = time.monotonic()
                for pkt in session.poll(now):
                    _write_usb(pkt.serialize())
                try:
                    raw = bytes(dev.read(IN_ENDPOINT, 4096, timeout=15))  # type: ignore[attr-defined]
                except usb.core.USBError as exc:
                    if isinstance(exc, usb.core.USBTimeoutError) or getattr(exc, "backend_error_code", None) == -116:
                        raw = b""
                    else:
                        raise
                if raw:
                    now = time.monotonic()
                    for reply in rx_stream.feed(raw):
                        for nxt in session.receive(reply, now):
                            _write_usb(nxt.serialize())

            # Step 1: Complete Virtual Flight control handshake before launching encoder
            while not self._stop.is_set() and session.state != "ready":
                _pump_control()
                if session.state != "ready":
                    time.sleep(0.02)

            if self._stop.is_set():
                return

            enc = _preferred_windows_encoder()
            cmd = build_ffmpeg_g2_command(
                ffmpeg, fps=fps, bitrate_mbps=bitrate_mbps, display_index=display_index, encoder=enc
            )
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=flags,
            )
            live_msg = f"LIVE Stock PC-Stream → {session.model} ({fps} fps · {enc} · Virtual Flight)!"
            self._log(live_msg)
            if on_status:
                on_status(live_msg, True)

            au_stream = AccessUnitStream()
            video_pkt = PcVideoPacketizer()
            last_ctrl = 0.0
            gpu_boosted = False

            assert self._proc.stdout is not None
            while not self._stop.is_set():
                chunk = self._proc.stdout.read(32768)
                if not chunk:
                    err_tail = ""
                    if self._proc.stderr:
                        err_tail = self._proc.stderr.read().decode("utf-8", errors="replace").strip()[-240:]
                    raise RuntimeError(f"FFmpeg Capture beendet: {err_tail or 'kein Bildstrom'}")

                if not gpu_boosted and sys.platform == "win32":
                    gpu_boosted = True
                    try:
                        h = getattr(self._proc, "_handle", None)
                        if h:
                            C.WinDLL("gdi32").D3DKMTSetProcessSchedulingPriorityClass(C.c_void_p(int(h)), 5)
                    except Exception:
                        pass

                now_m = time.monotonic()
                if (now_m - last_ctrl) >= 0.08:
                    _pump_control()
                    last_ctrl = now_m

                for frame in au_stream.feed(chunk):
                    wire = b"".join(video_pkt.packetize(frame, session.reserve_sequence))
                    _write_usb(wire)
        except Exception as exc:
            end_msg = f"Stock PC-Stream Fehler: {exc}"
            end_ok = False
            self._log(end_msg)
        finally:
            if self._proc is not None:
                try:
                    self._proc.terminate()
                except Exception:
                    pass
                self._proc = None
            if dev is not None and usb_util is not None:
                try:
                    usb_util.release_interface(dev, INTERFACE)
                except Exception:
                    pass
                try:
                    usb_util.dispose_resources(dev)
                except Exception:
                    pass
            if on_status is not None:
                on_status(end_msg, end_ok)
