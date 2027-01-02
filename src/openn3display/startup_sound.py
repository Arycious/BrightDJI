# SPDX-License-Identifier: GPL-3.0-or-later
"""BrightDJI Universal Custom Startup-Sound & Boot-Logo Studio (`N3 · Goggles 3 · Goggles 2 · Integra · Goggles V2`).

Flagship Audio-Logo (`bright_official` — "BRIGHT · Solar Drift"):
- Warm, modern Synthwave Filter-Sweep Sunrise (`G-Maj9`: `G4 392 -> D5 587 -> F#5 740 -> A5 880 Hz`)
  engineered for zero-harshness warm mid-low piezo clarity (`12% -> 17% -> 23% -> 26%` dynamic PWM
  duty ramp — smooth and modern without high-frequency piezo buzz).
- Paired with a lush 48 kHz Studio Stereo Analog-LPF-Swept Juno Pad (`360 -> 3200 Hz` sunrise filter
  opening + deep `G3` sub-swell + glassy 11 ms modern pluck + optional `"Race Now!"` cockpit voice
  for Goggles 2 / V2 headphones, HaloOS `.halo_boot_v2.wav`, and PC).
- Also includes `Cyber Dawn` (Ambient-Tech), `Horizon Pulse` (EV-Cockpit), 12 classic FPV presets,
  Bluejay / BLHeli_32 RTTTL melodies, custom `.wav` import, realistic N3-Piezo PC simulation, and
  100 % brick-safe Custom 1920x1080 Disconnect/Home Wallpaper & `BRIGHT` Boot-Logo installation.
"""

from __future__ import annotations

from dataclasses import dataclass
import io
import json
import math
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
from typing import Callable
import wave

from . import bundle
from .config import StreamConfig, settings_file_path
from .goggles_detect import FAMILY_LABELS, GoggleFamily, detect_primary_goggle, guard_require_goggle_family
from .paths import bundled_analog_dir, find_adb, find_ffmpeg, resource_root

SAMPLE_RATE = 48_000
MAX_NOTES = 64
MAX_DURATION_MS = 6_000
MIN_FREQ_HZ = 180
MAX_FREQ_HZ = 6_000

N3_SOUND_SCRIPT = "/data/dji/brightdji_startup_sound.sh"
N3_SOUND_WAV = "/data/dji/brightdji_startup.wav"
N3_SOUND_CONF = "/data/dji/brightdji_startup.conf"
N3_BOOT_LOGO = "/data/dji/bright_boot_logo.jpg"
N3_IDLE_LOGO = "/data/dji/bright_idle_logo.jpg"
N3_CUSTOM_BG = "/data/dji/bright_custom_bg.jpg"
HALO_BOOT_WAV = "/blackbox/halo/.halo_boot_v2.wav"
HALO_BOOT_WAV_BAK = "/blackbox/halo/.halo_boot_v2.wav.bn3.bak"
HALO_SOUND_SCRIPT = "/blackbox/halo/brightdji_startup_sound.sh"
HALO_BG_JPG = "/blackbox/halo/extern_bitmap/background_disconnect.jpg"
HALO_BG_JPG_BAK = "/blackbox/halo/extern_bitmap/background_disconnect.jpg.bn3.bak"
HALO_WALLPAPER_JPG = "/blackbox/halo/wallpapers/BRIGHT_Logo.jpg"
HALO_WALLPAPER_BG_JPG = "/blackbox/halo/wallpapers/BrightPV_BG.jpg"
G3_BG_DIR = "/data/local/tmp/odji/bg"
G3_BG_JPG = "/data/local/tmp/odji/bg/bright_home.jpg"
G3_IDLE_JPG = "/data/local/tmp/odji/bg/bright_idle.jpg"
G3_BG_CONF = "/data/local/tmp/odji/bg.conf"
V2_WAV_PATH = "/blackbox/brightdji_startup.wav"
V2_BOOT_LOGO = "/blackbox/bright_boot_logo.jpg"
V2_CUSTOM_BG = "/blackbox/bright_custom_bg.jpg"
V2_BIN_SCRIPT = "/blackbox/wtfos/opt/bin/brightdji-startup-sound"
V2_DINIT_UNIT = "/blackbox/wtfos/opt/etc/dinit.d/brightdji-startup-sound"
V2_DINIT_BOOT_LINK = "/blackbox/wtfos/opt/etc/dinit.d/boot.d/brightdji-startup-sound"


@dataclass(frozen=True)
class SoundPreset:
    key: str
    label: str
    rtttl: str
    description: str


@dataclass(frozen=True)
class NoteEvent:
    """One monophonic note or rest (`freq_hz == 0` means silence; `duty_scale` shapes per-note piezo punch)."""

    freq_hz: int
    duration_ms: int
    duty_scale: float = 1.0


# Flagship BRIGHT Audio-Logo ("Solar Drift" — Synthwave Filter-Sweep Dawn, G-Maj9):
#   Warm, modern, zero-scratch mid-low piezo ramp (`392 -> 587 -> 740 -> 880 Hz`,
#   gentle PWM duty `12% -> 17% -> 23% -> 26%` @ default 65 % intensity).
BRIGHT_OFFICIAL_NOTES: tuple[NoteEvent, ...] = (
    NoteEvent(392, 160, 0.39),  # G4  — warm dawn glow
    NoteEvent(587, 160, 0.55),  # D5  — wide fifth expansion
    NoteEvent(740, 180, 0.74),  # F#5 — dreamy maj7 sunrise shimmer
    NoteEvent(880, 430, 0.84),  # A5  — open golden add9 drift
)

BRIGHT_CYBER_DAWN_NOTES: tuple[NoteEvent, ...] = (
    NoteEvent(330, 150, 0.39),  # E4  — deep horizon wake
    NoteEvent(494, 150, 0.55),  # B4  — open fifth expansion
    NoteEvent(740, 185, 0.74),  # F#5 — sleek add9 lift
    NoteEvent(988, 430, 0.87),  # B5  — wide luminous horizon hold
)

BRIGHT_HORIZON_PULSE_NOTES: tuple[NoteEvent, ...] = (
    NoteEvent(294, 115, 0.42),  # D4  — low turbine wake
    NoteEvent(440, 115, 0.58),  # A4  — fifth lock
    NoteEvent(659, 135, 0.77),  # E5  — modern sus2 tension
    NoteEvent(0,    45, 0.00),  # crisp stylish breath
    NoteEvent(880, 410, 0.90),  # A5  — confident bright bloom
    NoteEvent(659, 190, 0.42),  # E5  — subtle modern tail
)

BRIGHT_OFFICIAL_RTTTL = "SolarDrift:d=8,o=5,b=188:g4,d,f#,4a."
_LEGACY_PRISM_RTTTL = "BRIGHT:d=32,o=6,b=195:d,a,d7,16p,e7,8f#7.,64p,d7,16f#7"

_MODERN_STUDIO_SPECS: dict[str, tuple[str, tuple[NoteEvent, ...], float, tuple[tuple[float, float], ...]]] = {
    "bright_official": (
        "BRIGHT Solar Drift",
        BRIGHT_OFFICIAL_NOTES,
        196.00,
        ((392.00, 0.28), (587.33, 0.24), (739.99, 0.18), (880.00, 0.14)),
    ),
    "bright_race_now": (
        "BRIGHT Solar Drift",
        BRIGHT_OFFICIAL_NOTES,
        196.00,
        ((392.00, 0.28), (587.33, 0.24), (739.99, 0.18), (880.00, 0.14)),
    ),
    "cyber_dawn": (
        "Cyber Dawn",
        BRIGHT_CYBER_DAWN_NOTES,
        164.81,
        ((329.63, 0.28), (493.88, 0.24), (739.99, 0.16), (987.77, 0.12)),
    ),
    "horizon_pulse": (
        "Horizon Pulse",
        BRIGHT_HORIZON_PULSE_NOTES,
        146.83,
        ((293.66, 0.30), (440.00, 0.25), (659.25, 0.18)),
    ),
}

SOUND_PRESETS: tuple[SoundPreset, ...] = (
    SoundPreset(
        "bright_official",
        "00 ★ BRIGHT Official Audio-Logo (Solar Drift)",
        BRIGHT_OFFICIAL_RTTTL,
        "Unser offizielles BRIGHT-Aushängeschild (~1,25 s, G-Maj9): Moderner Synthwave-Sonnenaufgang mit warmem Filter-Sweep (Studio) und samtweichem, kratzfreiem 392–880 Hz Brillen-Piezo!",
    ),
    SoundPreset(
        "bright_race_now",
        "01 ★ BRIGHT Solar Drift + 'Race Now!' Voice",
        BRIGHT_OFFICIAL_RTTTL,
        "Spielt unser BRIGHT Solar-Drift Audio-Logo auf jedem Brillen-Piezo + echte Cockpit-Stimme 'Race Now!' auf Goggles 2 / V2 (Kopfhörer), HaloOS & PC!",
    ),
    SoundPreset(
        "cyber_dawn",
        "02 · Cyber Dawn (Ambient-Tech Sunrise)",
        "CyberDawn:d=8,o=5,b=200:e4,b4,f#,4b.",
        "Kühler, edler PS5 / Vision-Pro Ambient-Tech Sonnenaufgang (E-add9, ~1,20 s).",
    ),
    SoundPreset(
        "horizon_pulse",
        "03 · Horizon Pulse (EV-Cockpit Sunrise)",
        "HorizonPulse:d=16,o=5,b=155:d4,a4,e,32p,4a.,8e",
        "Minimalistischer EV-Cockpit Startsound mit kurzer Atem-Pause & hellem Glow (D-sus2, ~1,10 s).",
    ),
    SoundPreset(
        "brightdji_sig",
        "04 · BrightDJI Classic Cockpit",
        "BrightDJI:d=16,o=5,b=185:c,e,g,b,8e6,32p,16b,4e6",
        "Klarer 5-Ton Cockpit-Chime — edel, schnell und sofort wiedererkennbar.",
    ),
    SoundPreset(
        "fighter_hud",
        "05 · F-22 Fighter HUD Lock-On",
        "FighterHUD:d=32,o=6,b=200:c,d,e,g,16p,16a,16p,8a",
        "Schneller Radar-Sweep + doppelter Target-Lock-Piepton wie im Kampfjet.",
    ),
    SoundPreset(
        "blheli_esc",
        "06 · Bluejay / BLHeli Quad Arm",
        "BluejayESC:d=8,o=5,b=165:c,d,e,8p,8c,4g",
        "Klassischer FPV-Copter-ESC-Arming-Sound (Do-Re-Mi + Ready-Lock).",
    ),
    SoundPreset(
        "cyber_arp",
        "07 · Cyberpunk Synth Arpeggio",
        "Cyberpunk:d=16,o=5,b=180:e,g,b,d6,f#6,d6,b,4e6",
        "Futuristisches Neon-Arpeggio (e-Moll-9).",
    ),
    SoundPreset(
        "f1_lights",
        "08 · F1 Start-Ampel (Lights Out)",
        "F1Lights:d=16,o=5,b=145:g,p,g,p,g,p,8d6",
        "Drei kurze Countdown-Impulse + hoher Grün-Startton für Race-Days.",
    ),
    SoundPreset(
        "arcade_1up",
        "09 · Retro Arcade 1-UP",
        "Arcade1UP:d=16,o=5,b=205:e,g,e6,c6,d6,8g6",
        "Der legendäre 8-Bit Power-Up-Sound.",
    ),
    SoundPreset(
        "starfighter",
        "10 · Orbital Starfighter Launch",
        "Starfighter:d=16,o=5,b=155:c,8g,16p,c6,e6,4g6",
        "Kraftvolle Sci-Fi-Quinten-Fanfare beim Einschalten.",
    ),
    SoundPreset(
        "monolith_rune",
        "11 · Alien Monolith Resonance",
        "Monolith:d=8,o=4,b=140:a,e5,a5,4c#6",
        "Tiefe harmonische Resonanz — passend zum Font #29 Monolith Alien Rune.",
    ),
    SoundPreset(
        "mech_reactor",
        "12 · Mech Reaktor Online",
        "MechOnline:d=16,o=4,b=175:g,a#,c5,d5,f5,g5,8c6",
        "Mehrstufiger Turbinen-Hochlauf beim Booten.",
    ),
    SoundPreset(
        "synthwave_84",
        "13 · 80s Outrun Sunset",
        "Synthwave:d=16,o=5,b=165:a,c6,e6,a6,e6,c6,4e6",
        "Warme Retro-Synth-Kaskade.",
    ),
    SoundPreset(
        "stealth_chirp",
        "14 · Stealth Double-Tick (Leise)",
        "StealthOps:d=32,o=6,b=180:e,p,g",
        "Ultrakurzer (~90 ms), dezenter Doppel-Impuls für Nacht- oder Wohnzimmer-Tests.",
    ),
    SoundPreset(
        "silent_boot",
        "15 · Silent Boot (Lautlos)",
        "SilentBoot:d=8,o=5,b=120:p",
        "Kein Start-Jingle (schaltet auf HaloOS auch den Halo-Boot-WAV stumm, mit Backup).",
    ),
)

PRESET_BY_KEY: dict[str, SoundPreset] = {p.key: p for p in SOUND_PRESETS}

_SEMITONES: dict[str, int] = {
    "c": 0,
    "c#": 1,
    "d": 2,
    "d#": 3,
    "e": 4,
    "f": 5,
    "f#": 6,
    "g": 7,
    "g#": 8,
    "a": 9,
    "a#": 10,
    "b": 11,
    "h": 11,
}
_NOTE_TOKEN_RE = re.compile(r"^(\d+)?([a-hp]#?)(\.)?(\d)?(\.)?$", re.IGNORECASE)


@dataclass
class StartupSoundConfig:
    preset_key: str = "bright_official"
    custom_rtttl: str = BRIGHT_OFFICIAL_RTTTL
    volume_pct: int = 65  # Maps cleanly to PWM duty cycle & WAV amplitude
    custom_wav_path: str = ""
    custom_bg_path: str = ""


def bundled_boot_logo_path() -> Path:
    """Return the path to BrightDJI's bundled 1920x1080 OLED `BRIGHT` Monolith Prism Start- & Idle-Logo."""
    cand = resource_root() / "openn3display" / "ui" / "assets" / "bright_boot_logo.jpg"
    if cand.is_file():
        return cand
    return Path(__file__).resolve().parent / "ui" / "assets" / "bright_boot_logo.jpg"


def bundled_custom_bg_path() -> Path:
    """Return the path to BrightDJI's bundled 1920x1080 OLED `BrightPV` default disconnect/home background."""
    cand = resource_root() / "openn3display" / "ui" / "assets" / "brightpv_custom_bg.jpg"
    if cand.is_file():
        return cand
    return Path(__file__).resolve().parent / "ui" / "assets" / "brightpv_custom_bg.jpg"


def local_startup_sound_config_path() -> Path:
    return settings_file_path().parent / "startup_sound.json"


def load_startup_sound_config() -> StartupSoundConfig:
    p = local_startup_sound_config_path()
    if not p.is_file():
        return StartupSoundConfig()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return StartupSoundConfig()
        pk = str(raw.get("preset_key", "bright_official"))
        default_r = PRESET_BY_KEY.get(pk, SOUND_PRESETS[0]).rtttl
        saved_rtttl = str(raw.get("custom_rtttl", default_r))
        if pk in ("bright_official", "bright_race_now") and saved_rtttl == _LEGACY_PRISM_RTTTL:
            saved_rtttl = BRIGHT_OFFICIAL_RTTTL
        vol = max(10, min(100, int(raw.get("volume_pct", 65))))
        return StartupSoundConfig(
            preset_key=pk,
            custom_rtttl=saved_rtttl,
            volume_pct=vol,
            custom_wav_path=str(raw.get("custom_wav_path", "")),
            custom_bg_path=str(raw.get("custom_bg_path", "")),
        )
    except Exception:
        return StartupSoundConfig()


def save_startup_sound_config(cfg: StartupSoundConfig) -> None:
    p = local_startup_sound_config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(
            {
                "preset_key": cfg.preset_key,
                "custom_rtttl": cfg.custom_rtttl,
                "volume_pct": max(10, min(100, int(cfg.volume_pct))),
                "custom_wav_path": cfg.custom_wav_path,
                "custom_bg_path": cfg.custom_bg_path,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# RTTTL Parser & Safety Validator (Bluejay / BLHeli_32 compatible)
# ---------------------------------------------------------------------------

def parse_rtttl(rtttl: str) -> tuple[str, list[NoteEvent]]:
    """Parse an RTTTL melody string into ``(title, [NoteEvent, ...])`` with strict safety bounds."""
    raw = (rtttl or "").strip()
    if not raw:
        raise ValueError("RTTTL-String ist leer.")
    parts = raw.split(":")
    if len(parts) == 2:
        title, header, body = "Custom", parts[0], parts[1]
    elif len(parts) >= 3:
        title, header, body = parts[0].strip() or "Custom", parts[1].strip(), ":".join(parts[2:]).strip()
    else:
        raise ValueError("Ungültiges RTTTL-Format (erwartet 'Name:d=16,o=5,b=180:c,e,g').")

    def_dur = 4
    def_oct = 5
    bpm = 140
    for kv in header.split(","):
        kv = kv.strip().lower()
        if "=" not in kv:
            continue
        k, v = (x.strip() for x in kv.split("=", 1))
        if not v.isdigit():
            continue
        iv = int(v)
        if k == "d" and iv in (1, 2, 4, 8, 16, 32, 64):
            def_dur = iv
        elif k == "o":
            def_oct = max(3, min(7, iv))
        elif k == "b":
            bpm = max(40, min(400, iv))

    whole_note_ms = (60_000.0 * 4.0) / float(bpm)
    events: list[NoteEvent] = []
    total_ms = 0

    for tok in body.split(","):
        tok = tok.strip()
        if not tok:
            continue
        if len(events) >= MAX_NOTES or total_ms >= MAX_DURATION_MS:
            break
        m = _NOTE_TOKEN_RE.match(tok)
        if not m:
            raise ValueError(f"Ungültige RTTTL-Note '{tok}' (Beispiel: '16c6', '8e.', '16p').")
        dur_s, pitch_s, dot1, oct_s, dot2 = m.groups()
        dur_div = int(dur_s) if (dur_s and int(dur_s) in (1, 2, 4, 8, 16, 32, 64)) else def_dur
        dur_ms = int(round(whole_note_ms / float(dur_div)))
        if dot1 or dot2:
            dur_ms = int(round(dur_ms * 1.5))
        dur_ms = max(20, min(1500, dur_ms))
        if total_ms + dur_ms > MAX_DURATION_MS:
            dur_ms = max(20, MAX_DURATION_MS - total_ms)

        pitch = pitch_s.lower()
        if pitch == "p":
            freq = 0
        else:
            octave = max(3, min(7, int(oct_s))) if oct_s else def_oct
            semi = _SEMITONES.get(pitch)
            if semi is None:
                raise ValueError(f"Unbekannter Ton '{pitch_s}'.")
            midi = (octave + 1) * 12 + semi
            freq_f = 440.0 * (2.0 ** ((midi - 69) / 12.0))
            freq = max(MIN_FREQ_HZ, min(MAX_FREQ_HZ, int(round(freq_f))))

        events.append(NoteEvent(freq_hz=freq, duration_ms=dur_ms))
        total_ms += dur_ms

    if not events:
        raise ValueError("Keine gültigen Noten im RTTTL-String gefunden.")
    return title[:32], events


# ---------------------------------------------------------------------------
# Studio Stereo Synthesizer, Realistic Piezo Sim, Cockpit Voice & WAV Import
# ---------------------------------------------------------------------------

def _encode_stereo_wav(left: list[float], right: list[float], *, volume_pct: int = 65) -> bytes:
    peak = max(max((abs(x) for x in left), default=1e-6), max((abs(x) for x in right), default=1e-6), 1e-6)
    vol = max(0.10, min(1.0, float(volume_pct) / 100.0)) * 0.88
    scale = vol / peak
    pcm = bytearray(len(left) * 4)
    for i, (lv, rv) in enumerate(zip(left, right)):
        li = max(-32767, min(32767, int(round(lv * scale * 32767.0))))
        ri = max(-32767, min(32767, int(round(rv * scale * 32767.0))))
        struct.pack_into("<hh", pcm, i * 4, li, ri)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(bytes(pcm))
    return buf.getvalue()


def _one_pole_lpf(samples: list[float], cutoff_hz_fn: Callable[[float], float]) -> list[float]:
    """Time-varying warm analog low-pass filter sweep (opens smoothly like sunrise)."""
    out = [0.0] * len(samples)
    y = 0.0
    dt = 1.0 / SAMPLE_RATE
    two_pi = 2.0 * math.pi
    for i, x in enumerate(samples):
        fc = cutoff_hz_fn(i * dt)
        rc = 1.0 / (two_pi * fc)
        a = dt / (rc + dt)
        y = y + a * (x - y)
        out[i] = y
    return out


def synthesize_bright_studio_logo(
    events: list[NoteEvent],
    *,
    volume_pct: int = 65,
    sub_hz: float = 196.00,
    pad_chord: tuple[tuple[float, float], ...] = ((392.00, 0.28), (587.33, 0.24), (739.99, 0.18), (880.00, 0.14)),
) -> tuple[list[float], list[float]]:
    """Render our flagship Synthwave Filter-Sweep Sunrise (`Solar Drift` / `Cyber Dawn` / `Horizon Pulse`) stereo audio."""
    t_ms = 0
    timed: list[tuple[int, int, int, float]] = []
    for ev in events:
        if ev.freq_hz > 0:
            timed.append((t_ms, ev.duration_ms, ev.freq_hz, max(0.15, min(1.0, ev.duty_scale))))
            t_ms += max(20, ev.duration_ms - 22)
        else:
            t_ms += ev.duration_ms

    total_ms = t_ms + 760
    total = max(1, int(SAMPLE_RATE * total_ms / 1000.0))
    pad_l = [0.0] * total
    pad_r = [0.0] * total
    lead_l = [0.0] * total
    lead_r = [0.0] * total

    # 1) Deep warm analog sub-swell + detuned Juno-style stereo pad (analog LPF swept 360 Hz -> 3200 Hz)
    pad_s = (t_ms + 640) / 1000.0
    pad_n = min(total, int(SAMPLE_RATE * pad_s))
    two_pi = 2.0 * math.pi
    for i in range(pad_n):
        t = i / SAMPLE_RATE
        rise = min(1.0, t / 0.42)
        fall = max(0.0, 1.0 - max(0.0, t - (pad_s - 0.62)) / 0.62)
        env = (0.5 - 0.5 * math.cos(math.pi * rise)) * (fall * fall)
        sub = 0.26 * env * math.sin(two_pi * sub_hz * t)
        pad_l[i] += sub
        pad_r[i] += sub

    for f_pad, amp in pad_chord:
        for det, pan_w in ((-0.0045, 0.72), (0.0, 0.50), (0.0045, 0.28)):
            freq = f_pad * (1.0 + det)
            for i in range(pad_n):
                t = i / SAMPLE_RATE
                rise = min(1.0, t / 0.48)
                fall = max(0.0, 1.0 - max(0.0, t - (pad_s - 0.65)) / 0.65)
                env = (0.5 - 0.5 * math.cos(math.pi * rise)) * (fall * fall)
                s = (
                    0.65 * math.sin(two_pi * freq * t)
                    + 0.24 * math.sin(2.0 * two_pi * freq * t)
                    + 0.11 * math.sin(3.0 * two_pi * freq * t)
                ) * amp * env * 0.42
                pad_l[i] += s * pan_w
                pad_r[i] += s * (1.0 - pan_w)

    cutoff = lambda t: 360.0 + 2840.0 * min(1.0, (t / 0.75) ** 1.3)
    pad_l = _one_pole_lpf(pad_l, cutoff)
    pad_r = _one_pole_lpf(pad_r, cutoff)

    # 2) Sleek modern glass-pluck lead notes (11 ms soft pluck + glowing sine body + airy 75 ms sparkle)
    for idx, (start_ms, dur_ms, freq_hz, weight) in enumerate(timed):
        s0 = int(SAMPLE_RATE * start_ms / 1000.0)
        ring_ms = max(dur_ms + 420, 560)
        ns = min(total - s0, int(SAMPLE_RATE * ring_ms / 1000.0))
        pan = -0.28 + 0.56 * (idx / max(1, len(timed) - 1))
        gl = math.cos((pan + 1.0) * math.pi * 0.25)
        gr = math.sin((pan + 1.0) * math.pi * 0.25)
        tau = (dur_ms / 1000.0) * 1.15 + 0.18
        f = float(freq_hz)
        for i in range(ns):
            t = i / SAMPLE_RATE
            atk = 0.5 - 0.5 * math.cos(math.pi * min(1.0, t / 0.011))
            env = atk * math.exp(-t / tau)
            sparkle = 0.22 * math.sin(2.0 * two_pi * f * t) * math.exp(-t / 0.075)
            body = 0.84 * math.sin(two_pi * f * t)
            sig = (body + sparkle) * env * (0.48 + 0.52 * weight)
            lead_l[s0 + i] += sig * gl
            lead_r[s0 + i] += sig * gr

    left = [pad_l[i] + lead_l[i] for i in range(total)]
    right = [pad_r[i] + lead_r[i] for i in range(total)]

    # 3) Wide modern ping-pong ambient shimmer
    for d_ms, g_l, g_r in ((68, 0.20, 0.11), (138, 0.10, 0.18), (215, 0.06, 0.07)):
        di = int(SAMPLE_RATE * d_ms / 1000.0)
        for i in range(di, total):
            left[i] += right[i - di] * g_l
            right[i] += left[i - di] * g_r
    return left, right


def synthesize_piezo_sim_wav(events: list[NoteEvent], *, volume_pct: int = 65) -> bytes:
    """Realistic simulation of how `/system/bin/test_buzzer -c <freq> <duty> <ms>` sounds on DJI Goggles N3."""
    base_duty = volume_to_pwm_duty(volume_pct)
    t_ms = 0
    timed: list[tuple[int, int, int, int]] = []
    for ev in events:
        if ev.freq_hz > 0:
            duty = max(6, min(48, int(round(base_duty * max(0.20, min(1.25, ev.duty_scale))))))
            timed.append((t_ms, max(18, ev.duration_ms - 8), ev.freq_hz, duty))
        t_ms += ev.duration_ms + (6 if ev.freq_hz > 0 else 0)

    total = max(1, int(SAMPLE_RATE * (t_ms + 70) / 1000.0))
    mono = [0.0] * total
    f_in = int(SAMPLE_RATE * 0.010)
    f_out = int(SAMPLE_RATE * 0.018)
    for start_ms, dur_ms, freq_hz, duty_pct in timed:
        s0 = int(SAMPLE_RATE * start_ms / 1000.0)
        ns = min(total - s0, int(SAMPLE_RATE * dur_ms / 1000.0))
        duty = max(0.06, min(0.48, duty_pct / 100.0))
        f = float(freq_hz)
        if f <= 1250.0:
            # Clean warm mid-low piezo timbre (zero harsh square-wave buzz, matches Solar Drift / Sunrise)
            amp = 0.28 + 0.72 * min(1.0, duty_pct / 28.0)
            for i in range(ns):
                t = i / SAMPLE_RATE
                env = 1.0
                if i < f_in:
                    env = 0.5 - 0.5 * math.cos(math.pi * (i / float(max(1, f_in))))
                elif (ns - 1 - i) < f_out:
                    env = 0.5 - 0.5 * math.cos(math.pi * ((ns - 1 - i) / float(max(1, f_out))))
                tone = (
                    0.80 * math.sin(2.0 * math.pi * f * t)
                    + 0.15 * math.sin(4.0 * math.pi * f * t)
                    + 0.05 * math.sin(6.0 * math.pi * f * t)
                )
                mono[s0 + i] += tone * amp * env
        else:
            # High-frequency miniature piezo resonance (>1.25 kHz)
            resp = 0.45 + 0.55 * math.exp(-((math.log2(max(200.0, f) / 2400.0)) ** 2) / 1.8)
            amp = (duty / 0.46) * resp
            for i in range(ns):
                t = i / SAMPLE_RATE
                atk = min(1.0, i / (SAMPLE_RATE * 0.002))
                rel = min(1.0, (ns - 1 - i) / (SAMPLE_RATE * 0.002))
                sq = 1.0 if ((f * t) % 1.0) < duty else -1.0
                tone = 0.55 * math.sin(2.0 * math.pi * f * t) + 0.30 * sq + 0.15 * math.sin(4.0 * math.pi * f * t)
                mono[s0 + i] += tone * amp * atk * rel
    return _encode_stereo_wav(mono, mono, volume_pct=volume_pct)


def _synthesize_windows_cockpit_voice_mono(phrase: str) -> list[float] | None:
    """Optionally render a short cockpit voice phrase ('Race now.') via Windows SAPI5 (offline, zero deps)."""
    if sys.platform != "win32":
        return None
    safe_phrase = re.sub(r"[^A-Za-z0-9 .,!?-]", "", phrase).strip()
    if not safe_phrase:
        return None
    with tempfile.TemporaryDirectory(prefix="bdji_tts_") as tmp:
        raw_wav = Path(tmp) / "voice.wav"
        ps = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "$en = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'en-*' } | Select-Object -First 1; "
            "if ($en) { $s.SelectVoice($en.VoiceInfo.Name) }; "
            "$s.Rate = 1; $s.Volume = 100; "
            f"$s.SetOutputToWaveFile('{raw_wav}'); "
            f"$s.Speak('{safe_phrase}'); $s.Dispose()"
        )
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True,
                timeout=8.0,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if r.returncode != 0 or not raw_wav.is_file():
                return None
            with wave.open(str(raw_wav), "rb") as wf:
                nch, sw, sr, nf = wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getnframes()
                raw = wf.readframes(nf)
        except Exception:
            return None

    stride = nch * sw
    count = len(raw) // stride
    if count < 200:
        return None
    mono = [0.0] * count
    for i in range(count):
        off = i * stride
        mono[i] = (struct.unpack_from("<h", raw, off)[0] / 32768.0) if sw == 2 else ((raw[off] - 128) / 128.0)
    pk = max((abs(x) for x in mono), default=1e-6) or 1e-6
    thr = pk * 0.025
    s0 = next((i for i, x in enumerate(mono) if abs(x) >= thr), 0)
    s1 = count - next((i for i, x in enumerate(reversed(mono)) if abs(x) >= thr), 0)
    mono = mono[max(0, s0 - int(sr * 0.015)) : min(count, s1 + int(sr * 0.05))]
    out_n = max(1, int(round(len(mono) * SAMPLE_RATE / float(sr))))
    ratio = len(mono) / float(out_n)
    res = [0.0] * out_n
    for j in range(out_n):
        f = j * ratio
        i0 = min(len(mono) - 1, int(f))
        i1 = min(len(mono) - 1, i0 + 1)
        res[j] = mono[i0] * (1.0 - (f - i0)) + mono[i1] * (f - i0)

    # Cockpit high-pass (260 Hz) + gentle saturation for avionics clarity
    rc = 1.0 / (2.0 * math.pi * 260.0)
    alpha = rc / (rc + (1.0 / SAMPLE_RATE))
    hp = [0.0] * out_n
    px = py = 0.0
    for i, x in enumerate(res):
        y = alpha * (py + x - px)
        hp[i] = y
        px, py = x, y
    pk2 = max((abs(x) for x in hp), default=1e-6) or 1e-6
    return [math.tanh((x / pk2) * 1.45) / math.tanh(1.45) for x in hp]


def synthesize_notes_to_wav(events: list[NoteEvent], *, volume_pct: int = 65) -> bytes:
    """Render ``NoteEvent`` sequence to a crisp 48 kHz 16-bit Stereo PCM `.wav` (rich piezo timbre)."""
    vol = max(0.05, min(1.0, float(volume_pct) / 100.0)) * 0.72
    pcm = bytearray()
    fade_samples = int(SAMPLE_RATE * 0.004)
    articulation_gap = int(SAMPLE_RATE * 0.008)

    for ev in events:
        n_total = max(1, int(SAMPLE_RATE * ev.duration_ms / 1000.0))
        if ev.freq_hz <= 0:
            pcm.extend(b"\x00\x00\x00\x00" * n_total)
            continue
        n_tone = max(1, n_total - min(articulation_gap, n_total // 4))
        n_gap = n_total - n_tone
        w1 = 2.0 * math.pi * float(ev.freq_hz) / float(SAMPLE_RATE)
        w2 = w1 * 2.0
        w3 = w1 * 3.0
        peak = 32760.0 * vol * max(0.20, min(1.0, ev.duty_scale))
        for i in range(n_tone):
            env = 1.0
            if i < fade_samples:
                env = i / float(fade_samples)
            elif (n_tone - 1 - i) < fade_samples:
                env = (n_tone - 1 - i) / float(fade_samples)
            sample_f = (0.76 * math.sin(w1 * i) + 0.16 * math.sin(w2 * i) + 0.08 * math.sin(w3 * i)) * env
            s16 = max(-32767, min(32767, int(round(sample_f * peak))))
            pcm.extend(struct.pack("<hh", s16, s16))
        if n_gap > 0:
            pcm.extend(b"\x00\x00\x00\x00" * n_gap)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(bytes(pcm))
    return buf.getvalue()


def load_and_convert_custom_wav(
    wav_path: str | Path,
    *,
    volume_pct: int = 65,
) -> tuple[bytes, list[NoteEvent]]:
    """Load a user `.wav` file, normalize to 48 kHz 16-bit Stereo (`<= 6.0 s`), and extract PWM buzzer notes."""
    p = Path(wav_path)
    with wave.open(str(p), "rb") as wf:
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        sr = wf.getframerate()
        nframes = wf.getnframes()
        if nch < 1 or sw not in (1, 2, 3, 4) or sr < 4000 or sr > 192000:
            raise ValueError(f"Nicht unterstütztes WAV-Format ({nch}ch, {sw * 8}-bit, {sr} Hz).")
        max_in = int(sr * (MAX_DURATION_MS / 1000.0))
        raw = wf.readframes(min(nframes, max_in))

    frame_stride = nch * sw
    count = len(raw) // frame_stride
    if count < 100:
        raise ValueError("WAV-Datei ist zu kurz.")
    mono = [0.0] * count
    for i in range(count):
        base = i * frame_stride
        acc = 0.0
        for c in range(nch):
            off = base + c * sw
            if sw == 1:
                v = (raw[off] - 128) / 128.0
            elif sw == 2:
                v = struct.unpack_from("<h", raw, off)[0] / 32768.0
            elif sw == 3:
                b0, b1, b2 = raw[off], raw[off + 1], raw[off + 2]
                ival = b0 | (b1 << 8) | (b2 << 16)
                if ival & 0x800000:
                    ival -= 1 << 24
                v = ival / 8388608.0
            else:
                v = struct.unpack_from("<i", raw, off)[0] / 2147483648.0
            acc += v
        mono[i] = acc / float(nch)

    peak_in = max(abs(x) for x in mono) or 1.0
    scale = (max(10, min(100, int(volume_pct))) / 100.0) * 0.85 / peak_in

    out_count = min(int(SAMPLE_RATE * (MAX_DURATION_MS / 1000.0)), max(1, int(round(count * SAMPLE_RATE / float(sr)))))
    ratio = count / float(out_count)
    fade = min(int(SAMPLE_RATE * 0.005), out_count // 4)
    pcm_out = bytearray(out_count * 4)
    for j in range(out_count):
        src_f = j * ratio
        idx0 = min(count - 1, int(src_f))
        idx1 = min(count - 1, idx0 + 1)
        frac = src_f - idx0
        val = (mono[idx0] * (1.0 - frac) + mono[idx1] * frac) * scale
        if fade > 0:
            if j < fade:
                val *= j / float(fade)
            elif (out_count - 1 - j) < fade:
                val *= (out_count - 1 - j) / float(fade)
        s16 = max(-32767, min(32767, int(round(val * 32767.0))))
        struct.pack_into("<hh", pcm_out, j * 4, s16, s16)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as out_wf:
        out_wf.setnchannels(2)
        out_wf.setsampwidth(2)
        out_wf.setframerate(SAMPLE_RATE)
        out_wf.writeframes(bytes(pcm_out))

    win_ms = 90
    win_len = max(64, int(sr * win_ms / 1000))
    notes: list[NoteEvent] = []
    rms_gate = peak_in * 0.10
    for w0 in range(0, count - win_len + 1, win_len):
        if len(notes) >= 48:
            break
        seg = mono[w0 : w0 + win_len]
        rms = math.sqrt(sum(x * x for x in seg) / float(win_len))
        if rms < rms_gate:
            freq = 0
        else:
            zc = 0
            prev = seg[0]
            for s in seg[1:]:
                if (prev < 0.0 <= s) or (prev > 0.0 >= s):
                    zc += 1
                prev = s
            est_hz = int(round((zc * sr) / float(2 * win_len)))
            freq = max(MIN_FREQ_HZ, min(MAX_FREQ_HZ, est_hz)) if est_hz >= 140 else 0
        if notes and abs(notes[-1].freq_hz - freq) <= 35 and (notes[-1].duration_ms + win_ms) <= 900:
            notes[-1] = NoteEvent(freq_hz=notes[-1].freq_hz, duration_ms=notes[-1].duration_ms + win_ms)
        else:
            notes.append(NoteEvent(freq_hz=freq, duration_ms=win_ms))

    if not notes:
        notes = [NoteEvent(freq_hz=1200, duration_ms=120)]
    return buf.getvalue(), notes


def compile_sound_config(cfg: StartupSoundConfig, *, include_voice: bool = True) -> tuple[str, list[NoteEvent], bytes]:
    """Compile a ``StartupSoundConfig`` into ``(title, note_events, wav_48k_stereo_bytes)``."""
    if cfg.preset_key == "silent_boot":
        silent_notes = [NoteEvent(freq_hz=0, duration_ms=100, duty_scale=0.0)]
        return "SilentBoot", silent_notes, synthesize_notes_to_wav(silent_notes, volume_pct=10)
    if cfg.custom_wav_path and Path(cfg.custom_wav_path).is_file():
        wav_bytes, notes = load_and_convert_custom_wav(cfg.custom_wav_path, volume_pct=cfg.volume_pct)
        return Path(cfg.custom_wav_path).stem[:32], notes, wav_bytes

    rtttl_in = (cfg.custom_rtttl or "").strip()
    preset_obj = PRESET_BY_KEY.get(cfg.preset_key)
    studio_spec = _MODERN_STUDIO_SPECS.get(cfg.preset_key)
    is_modern_studio = (
        studio_spec is not None
        and preset_obj is not None
        and (not rtttl_in or rtttl_in in (preset_obj.rtttl, _LEGACY_PRISM_RTTTL))
    )
    if is_modern_studio and studio_spec is not None:
        title, spec_notes, sub_hz, pad_chord = studio_spec
        notes = list(spec_notes)
        left, right = synthesize_bright_studio_logo(
            notes, volume_pct=cfg.volume_pct, sub_hz=sub_hz, pad_chord=pad_chord
        )
        if cfg.preset_key == "bright_race_now" and include_voice:
            voice = _synthesize_windows_cockpit_voice_mono("Race now.")
            if voice:
                title = "BRIGHT Solar Drift + Race Now!"
                off = int(SAMPLE_RATE * 0.36)
                d1, d2 = int(SAMPLE_RATE * 0.018), int(SAMPLE_RATE * 0.036)
                need = max(len(left), off + len(voice) + d2 + 1)
                if need > len(left):
                    left.extend([0.0] * (need - len(left)))
                    right.extend([0.0] * (need - len(right)))
                for i in range(len(left)):
                    if off <= i <= off + len(voice):
                        left[i] *= 0.56
                        right[i] *= 0.56
                for i, s in enumerate(voice):
                    left[off + i] += s * 1.12
                    right[off + i] += s * 1.12
                    left[off + i + d1] += s * 0.24
                    right[off + i + d2] += s * 0.22
        return title, notes, _encode_stereo_wav(left, right, volume_pct=cfg.volume_pct)

    rtttl = rtttl_in or PRESET_BY_KEY.get(cfg.preset_key, SOUND_PRESETS[0]).rtttl
    title, notes = parse_rtttl(rtttl)
    return title, notes, synthesize_notes_to_wav(notes, volume_pct=cfg.volume_pct)


def preview_sound_on_pc(cfg: StartupSoundConfig, *, piezo_sim: bool = False) -> tuple[bool, str]:
    """Play the selected startup jingle immediately through the Windows PC speakers (Studio OR N3 Piezo-Sim)."""
    try:
        title, notes, wav_bytes = compile_sound_config(cfg, include_voice=not piezo_sim)
        play_bytes = synthesize_piezo_sim_wav(notes, volume_pct=cfg.volume_pct) if piezo_sim else wav_bytes
    except Exception as exc:
        return False, f"Sound-Fehler: {exc}"
    if sys.platform != "win32":
        return False, "PC-Audio-Vorschau ist nur unter Windows (winsound) verfügbar."
    try:
        import winsound

        winsound.PlaySound(None, winsound.SND_PURGE)
        winsound.PlaySound(play_bytes, winsound.SND_MEMORY | winsound.SND_ASYNC)
        dur_s = sum(n.duration_ms for n in notes) / 1000.0
        mode_lbl = "N3-Piezo-Simulation" if piezo_sim else "Studio-Stereo"
        return True, f"Spiele '{title}' ({mode_lbl}, {len(notes)} Schritte, {dur_s:.2f} s) am PC ab…"
    except Exception as exc:
        return False, f"Windows Audio-Ausgabe fehlgeschlagen: {exc}"


# ---------------------------------------------------------------------------
# Device Shell Script Generator & Multi-Goggles Brick-Safe Deployment
# ---------------------------------------------------------------------------

def volume_to_pwm_duty(volume_pct: int) -> int:
    """Map 10..100 % UI volume safely to Piezo PWM duty cycle (`6..45 %`, where 50 % is max square energy)."""
    clamped = max(10, min(100, int(volume_pct)))
    return max(6, min(45, int(round(4 + clamped * 0.41))))


def build_buzzer_shell_script(
    events: list[NoteEvent],
    *,
    volume_pct: int = 65,
    wav_fallback_path: str = "",
    once_per_boot_dir: str = "/data/local/tmp/odji",
) -> str:
    """Generate a POSIX `/system/bin/sh` startup-jingle script with per-note dynamic duty & charger-boot guard."""
    base_duty = volume_to_pwm_duty(volume_pct)
    lines = [
        "#!/system/bin/sh",
        "# BrightDJI Custom Startup Sound — auto-generated, 0 /system or /vendor writes.",
        'case "$(getprop ro.bootmode 2>/dev/null)" in [Cc][Hh][Aa][Rr][Gg][Ee][Rr]*) exit 0 ;; esac',
        'BM=$(head -c 1 /sys/devices/platform/soc/soc:bootmode/bootmode 2>/dev/null)',
        '[ "$BM" = "1" ] && exit 0',
        'if [ "$1" != "--test" ]; then',
        '    BID=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)',
        f'    mkdir -p "{once_per_boot_dir}" 2>/dev/null',
        f'    if [ -n "$BID" ]; then mkdir "{once_per_boot_dir}/startup_snd_${{BID}}.done" 2>/dev/null || exit 0; fi',
        "fi",
    ]
    if wav_fallback_path:
        lines.extend(
            [
                f'if [ -x /system/bin/tinyplay ] && [ -e /dev/snd/pcmC0D0p ] && [ -f "{wav_fallback_path}" ]; then',
                f'    /system/bin/tinyplay "{wav_fallback_path}" >/dev/null 2>&1 &',
                "fi",
            ]
        )

    audible = [e for e in events if e.freq_hz > 0]
    if audible:
        lines.append("if [ -x /system/bin/test_buzzer ]; then")
        for ev in events:
            if ev.freq_hz > 0:
                play_ms = max(18, ev.duration_ms - 8)
                note_duty = max(6, min(48, int(round(base_duty * max(0.20, min(1.25, ev.duty_scale))))))
                lines.append(f"    /system/bin/test_buzzer -c {ev.freq_hz} {note_duty} {play_ms} >/dev/null 2>&1")
                lines.append("    usleep 8000 2>/dev/null || true")
            else:
                us = max(10_000, ev.duration_ms * 1000)
                sec_str = f"{ev.duration_ms / 1000.0:.2f}"
                lines.append(f"    usleep {us} 2>/dev/null || sleep {sec_str} 2>/dev/null || true")
        lines.append("fi")
    lines.append("exit 0")
    return "\n".join(lines) + "\n"


def _run_adb(
    adb_exe: str,
    args: list[str],
    *,
    timeout: float = 12.0,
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


def test_play_startup_sound_on_goggles(
    sound_cfg: StartupSoundConfig,
    stream_cfg: StreamConfig | None = None,
    *,
    adb_exe: str = "",
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    on_log: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Play the startup sound LIVE on whichever supported DJI goggles are connected over ADB (0 persistent writes!)."""
    try:
        title, notes, wav_bytes = compile_sound_config(sound_cfg)
    except Exception as exc:
        return False, f"Sound-Fehler: {exc}"

    exe = adb_exe or find_adb(stream_cfg.adb_path if stream_cfg else "")
    det = detect_primary_goggle(stream_cfg, adb_exe=exe, runner=runner, usb_model_fn=lambda: "")
    if not det.connected_adb:
        return False, "Keine DJI-Brille über ADB aktiv (für N3/G3 ggf. zuerst verbinden / Session-ADB aktivieren)."

    allowed: set[GoggleFamily] = {"n3", "goggles_3", "integra", "goggles_2", "goggles_v2"}
    ok_g, msg_g = guard_require_goggle_family(det.device_id, allowed, "Live Start-Sound Test")
    if not ok_g:
        return False, msg_g

    remote_tmp_dir = "/data/local/tmp"
    remote_wav = f"{remote_tmp_dir}/.brightdji_test.wav"
    remote_sh = f"{remote_tmp_dir}/.brightdji_test_snd.sh"
    script_txt = build_buzzer_shell_script(
        notes,
        volume_pct=sound_cfg.volume_pct,
        wav_fallback_path=remote_wav,
    )

    with tempfile.TemporaryDirectory(prefix="bdji_snd_test_") as tmp:
        l_sh = Path(tmp) / "test_snd.sh"
        l_wav = Path(tmp) / "test.wav"
        l_sh.write_bytes(script_txt.encode("utf-8"))
        l_wav.write_bytes(wav_bytes)
        r1 = _run_adb(exe, ["-s", det.serial, "push", str(l_sh), remote_sh], timeout=10.0, runner=runner)
        if r1.returncode != 0:
            return False, f"ADB push fehlgeschlagen: {(r1.stderr or r1.stdout).strip()}"
        _run_adb(exe, ["-s", det.serial, "push", str(l_wav), remote_wav], timeout=10.0, runner=runner)

    r_play = _run_adb(
        exe,
        [
            "-s",
            det.serial,
            "shell",
            f"chmod 755 {remote_sh} && /system/bin/sh {remote_sh} --test; rm -f {remote_sh} {remote_wav}",
        ],
        timeout=15.0,
        runner=runner,
    )
    if r_play.returncode != 0:
        return False, f"Live-Wiedergabe fehlgeschlagen: {(r_play.stderr or r_play.stdout).strip()}"
    msg = f"Live-Test '{title}' auf {det.product_name} ({det.device_id}) abgespielt (0 permanente Änderungen)!"
    if on_log:
        on_log(msg)
    return True, msg


def install_startup_sound_on_goggles(
    sound_cfg: StartupSoundConfig,
    stream_cfg: StreamConfig | None = None,
    *,
    adb_exe: str = "",
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    on_log: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Install the custom startup sound persistently & 100 % brick-safely on the connected DJI goggles."""
    try:
        title, notes, wav_bytes = compile_sound_config(sound_cfg)
    except Exception as exc:
        return False, f"Sound-Fehler: {exc}"

    exe = adb_exe or find_adb(stream_cfg.adb_path if stream_cfg else "")
    det = detect_primary_goggle(stream_cfg, adb_exe=exe, runner=runner, usb_model_fn=lambda: "")
    if not det.connected_adb:
        return False, "Keine DJI-Brille über ADB verbunden."

    fam = det.family
    ok_g, msg_g = guard_require_goggle_family(
        det.device_id, {"n3", "goggles_3", "integra", "goggles_2", "goggles_v2"}, "Custom Start-Sound Installation"
    )
    if not ok_g:
        return False, msg_g

    if fam == "n3":
        script_txt = build_buzzer_shell_script(notes, volume_pct=sound_cfg.volume_pct)
        with tempfile.TemporaryDirectory(prefix="bdji_n3_snd_") as tmp:
            l_sh = Path(tmp) / "brightdji_startup_sound.sh"
            l_boot = Path(tmp) / "on_boot.sh"
            l_sh.write_bytes(script_txt.encode("utf-8"))
            l_boot.write_bytes(bundle.BOOT_HOOK_TEXT.encode("ascii"))
            _run_adb(exe, ["-s", det.serial, "shell", "mkdir -p /data/dji"], timeout=6.0, runner=runner)
            r_p = _run_adb(
                exe, ["-s", det.serial, "push", str(l_sh), f"{N3_SOUND_SCRIPT}.tmp"], timeout=10.0, runner=runner
            )
            if r_p.returncode != 0:
                return False, f"ADB push fehlgeschlagen: {(r_p.stderr or r_p.stdout).strip()}"
            _run_adb(
                exe, ["-s", det.serial, "push", str(l_boot), "/data/dji/.on_boot.bn3.tmp"], timeout=10.0, runner=runner
            )

        commit_sh = (
            f"if /system/bin/sh -n {N3_SOUND_SCRIPT}.tmp 2>/dev/null; then "
            f"chmod 755 {N3_SOUND_SCRIPT}.tmp && mv -f {N3_SOUND_SCRIPT}.tmp {N3_SOUND_SCRIPT}; "
            "if [ -f /data/dji/on_boot.sh ] && [ -f /data/dji/.on_boot.bn3.tmp ]; then "
            "chmod 755 /data/dji/.on_boot.bn3.tmp && mv -f /data/dji/.on_boot.bn3.tmp /data/dji/on_boot.sh; "
            "elif [ ! -f /data/dji/on_boot.sh ] && [ -f /cache/upgrade_test/persist.sh ]; then "
            "chmod 755 /data/dji/.on_boot.bn3.tmp && mv -f /data/dji/.on_boot.bn3.tmp /data/dji/on_boot.sh; "
            "else rm -f /data/dji/.on_boot.bn3.tmp; fi; "
            "echo N3_SND_OK; else rm -f /data/dji/.on_boot.bn3.tmp " + f"{N3_SOUND_SCRIPT}.tmp; exit 2; fi"
        )
        r_c = _run_adb(exe, ["-s", det.serial, "shell", commit_sh], timeout=10.0, runner=runner)
        if r_c.returncode != 0 or "N3_SND_OK" not in (r_c.stdout or ""):
            return False, f"Konnte Start-Sound auf N3 nicht aktivieren: {(r_c.stderr or r_c.stdout).strip()}"
        msg = (
            f"Start-Sound '{title}' auf DJI Goggles N3 aktiviert ({N3_SOUND_SCRIPT})! "
            "Spielt automatisch bei jedem normalen Start (bleibt beim reinen Laden lautlos)."
        )
        if on_log:
            on_log(msg)
        return True, msg

    if fam in ("integra", "goggles_2"):
        r_chk = _run_adb(
            exe, ["-s", det.serial, "shell", "[ -d /blackbox/halo ] && echo HALO=1 || echo HALO=0"], timeout=6.0, runner=runner
        )
        has_halo = "HALO=1" in (r_chk.stdout or "")
        if not has_halo:
            # 100 % Open-Source OpenG2 / OpenDJI rooted Goggles 2 (or Integra without HaloOS):
            # store cleanly in /data/dji (zero /system, /vendor, or closed-source HaloOS dependency!)
            script_txt = build_buzzer_shell_script(
                notes,
                volume_pct=sound_cfg.volume_pct,
                wav_fallback_path=N3_SOUND_WAV,
                once_per_boot_dir="/data/local/tmp/odji",
            )
            with tempfile.TemporaryDirectory(prefix="bdji_g2_os_snd_") as tmp:
                l_wav = Path(tmp) / "startup.wav"
                l_sh = Path(tmp) / "brightdji_startup_sound.sh"
                l_wav.write_bytes(wav_bytes)
                l_sh.write_bytes(script_txt.encode("utf-8"))
                _run_adb(exe, ["-s", det.serial, "shell", "mkdir -p /data/dji"], timeout=6.0, runner=runner)
                rp_s = _run_adb(exe, ["-s", det.serial, "push", str(l_sh), f"{N3_SOUND_SCRIPT}.tmp"], timeout=10.0, runner=runner)
                if rp_s.returncode != 0:
                    return False, f"ADB push fehlgeschlagen: {(rp_s.stderr or rp_s.stdout).strip()}"
                _run_adb(exe, ["-s", det.serial, "push", str(l_wav), f"{N3_SOUND_WAV}.tmp"], timeout=15.0, runner=runner)

            hook_line = f"[ -f {N3_SOUND_SCRIPT} ] && nohup /system/bin/sh {N3_SOUND_SCRIPT} </dev/null >/dev/null 2>&1 &"
            os_sh = (
                f"if /system/bin/sh -n {N3_SOUND_SCRIPT}.tmp 2>/dev/null; then "
                f"chmod 755 {N3_SOUND_SCRIPT}.tmp && mv -f {N3_SOUND_SCRIPT}.tmp {N3_SOUND_SCRIPT}; "
                f"[ -f {N3_SOUND_WAV}.tmp ] && chmod 644 {N3_SOUND_WAV}.tmp && mv -f {N3_SOUND_WAV}.tmp {N3_SOUND_WAV}; "
                f"if [ -f /data/dji/on_boot.sh ] && ! grep -q brightdji_startup_sound /data/dji/on_boot.sh 2>/dev/null; then "
                f"printf '\\n%s\\n' '{hook_line}' >> /data/dji/on_boot.sh; fi; "
                "echo G2_OS_SND_OK; else rm -f " + f"{N3_SOUND_SCRIPT}.tmp {N3_SOUND_WAV}.tmp; exit 2; fi"
            )
            r_os = _run_adb(exe, ["-s", det.serial, "shell", os_sh], timeout=10.0, runner=runner)
            if r_os.returncode != 0 or "G2_OS_SND_OK" not in (r_os.stdout or ""):
                return False, f"Open-Source Start-Sound Aktivierung fehlgeschlagen: {(r_os.stderr or r_os.stdout).strip()}"
            msg = (
                f"Start-Sound '{title}' auf {det.product_name} (OpenG2/OpenDJI, 100 % Open-Source) installiert "
                f"({N3_SOUND_SCRIPT} + 48 kHz Stereo-WAV für 3,5-mm-Audio)!"
            )
            if on_log:
                on_log(msg)
            return True, msg

        script_txt = build_buzzer_shell_script(
            notes,
            volume_pct=sound_cfg.volume_pct,
            wav_fallback_path=HALO_BOOT_WAV,
            once_per_boot_dir="/data/local/tmp/halo_snd",
        )
        with tempfile.TemporaryDirectory(prefix="bdji_halo_snd_") as tmp:
            l_wav = Path(tmp) / "boot.wav"
            l_sh = Path(tmp) / "startup.sh"
            l_wav.write_bytes(wav_bytes)
            l_sh.write_bytes(script_txt.encode("utf-8"))
            r_pw = _run_adb(
                exe, ["-s", det.serial, "push", str(l_wav), f"{HALO_BOOT_WAV}.bn3.tmp"], timeout=15.0, runner=runner
            )
            if r_pw.returncode != 0:
                return False, f"ADB push WAV fehlgeschlagen: {(r_pw.stderr or r_pw.stdout).strip()}"
            _run_adb(exe, ["-s", det.serial, "push", str(l_sh), f"{HALO_SOUND_SCRIPT}.tmp"], timeout=10.0, runner=runner)

        swap_sh = (
            f"([ ! -f {HALO_BOOT_WAV} ] || [ -f {HALO_BOOT_WAV_BAK} ] || cp -p {HALO_BOOT_WAV} {HALO_BOOT_WAV_BAK}) && "
            f"chmod 644 {HALO_BOOT_WAV}.bn3.tmp && mv -f {HALO_BOOT_WAV}.bn3.tmp {HALO_BOOT_WAV} && "
            f"chmod 755 {HALO_SOUND_SCRIPT}.tmp && mv -f {HALO_SOUND_SCRIPT}.tmp {HALO_SOUND_SCRIPT} && echo HALO_SND_OK"
        )
        r_sw = _run_adb(exe, ["-s", det.serial, "shell", swap_sh], timeout=10.0, runner=runner)
        if r_sw.returncode != 0 or "HALO_SND_OK" not in (r_sw.stdout or ""):
            return False, f"HaloOS Boot-Sound Tausch fehlgeschlagen: {(r_sw.stderr or r_sw.stdout).strip()}"
        msg = (
            f"Start-Sound '{title}' auf {det.product_name} installiert ({HALO_BOOT_WAV}, "
            "Original gesichert als .bn3.bak, 0 Eingriffe in halo_boot.sh)!"
        )
        if on_log:
            on_log(msg)
        return True, msg

    if fam == "goggles_v2":
        r_chk = _run_adb(
            exe, ["-s", det.serial, "shell", "[ -d /blackbox/wtfos ] && echo W=1 || echo W=0"], timeout=6.0, runner=runner
        )
        if "W=1" not in (r_chk.stdout or ""):
            return False, "WTFOS (/blackbox/wtfos) wurde auf dieser Goggles V2 nicht gefunden."

        script_txt = build_buzzer_shell_script(
            notes,
            volume_pct=sound_cfg.volume_pct,
            wav_fallback_path=V2_WAV_PATH,
            once_per_boot_dir="/tmp/brightdji_snd",
        )
        unit_txt = f"type = scripted\ncommand = {V2_BIN_SCRIPT}\n"
        with tempfile.TemporaryDirectory(prefix="bdji_v2_snd_") as tmp:
            l_wav = Path(tmp) / "startup.wav"
            l_sh = Path(tmp) / "brightdji-startup-sound"
            l_unit = Path(tmp) / "unit"
            l_wav.write_bytes(wav_bytes)
            l_sh.write_bytes(script_txt.encode("utf-8"))
            l_unit.write_bytes(unit_txt.encode("utf-8"))
            _run_adb(
                exe,
                ["-s", det.serial, "shell", "mkdir -p /blackbox/wtfos/opt/bin /blackbox/wtfos/opt/etc/dinit.d/boot.d"],
                timeout=8.0,
                runner=runner,
            )
            for lf, rf in ((l_wav, V2_WAV_PATH), (l_sh, V2_BIN_SCRIPT), (l_unit, V2_DINIT_UNIT)):
                rp = _run_adb(exe, ["-s", det.serial, "push", str(lf), rf], timeout=12.0, runner=runner)
                if rp.returncode != 0:
                    return False, f"ADB push fehlgeschlagen ({rf}): {(rp.stderr or rp.stdout).strip()}"

        en_sh = (
            f"chmod 644 {V2_WAV_PATH} {V2_DINIT_UNIT} && chmod 755 {V2_BIN_SCRIPT} && "
            f"(/opt/sbin/dinitctl -u enable brightdji-startup-sound 2>/dev/null || "
            f"ln -sf ../brightdji-startup-sound {V2_DINIT_BOOT_LINK}) && echo V2_SND_OK"
        )
        r_en = _run_adb(exe, ["-s", det.serial, "shell", en_sh], timeout=10.0, runner=runner)
        if r_en.returncode != 0 or "V2_SND_OK" not in (r_en.stdout or ""):
            return False, f"WTFOS dinit-Aktivierung fehlgeschlagen: {(r_en.stderr or r_en.stdout).strip()}"
        msg = f"Start-Sound '{title}' als WTFOS dinit-Service auf DJI FPV Goggles V2 aktiviert!"
        if on_log:
            on_log(msg)
        return True, msg

    r_env = _run_adb(
        exe,
        [
            "-s",
            det.serial,
            "shell",
            "(grep -q G3ROOT /proc/mounts 2>/dev/null || [ -f /data/dji/on_boot.sh ]) && echo PERSIST=1 || echo PERSIST=0",
        ],
        timeout=6.0,
        runner=runner,
    )
    if "PERSIST=1" not in (r_env.stdout or ""):
        return False, (
            "DJI Goggles 3 läuft aktuell nur mit flüchtigem Session-ADB (ohne Second-Sight SD-OS / Persist-Boot). "
            "Nutze 'Live auf Brille testen' — es wird aus Sicherheitsgründen nichts in den internen eMMC geschrieben!"
        )

    script_txt = build_buzzer_shell_script(notes, volume_pct=sound_cfg.volume_pct)
    with tempfile.TemporaryDirectory(prefix="bdji_g3_snd_") as tmp:
        l_sh = Path(tmp) / "brightdji_startup_sound.sh"
        l_sh.write_bytes(script_txt.encode("utf-8"))
        _run_adb(exe, ["-s", det.serial, "shell", "mkdir -p /data/dji"], timeout=6.0, runner=runner)
        rp = _run_adb(exe, ["-s", det.serial, "push", str(l_sh), N3_SOUND_SCRIPT], timeout=10.0, runner=runner)
        if rp.returncode != 0:
            return False, f"ADB push fehlgeschlagen: {(rp.stderr or rp.stdout).strip()}"

    hook_line = f"[ -f {N3_SOUND_SCRIPT} ] && nohup /system/bin/sh {N3_SOUND_SCRIPT} </dev/null >/dev/null 2>&1 &"
    g3_sh = (
        f"chmod 755 {N3_SOUND_SCRIPT} && "
        f"if [ -f /data/dji/on_boot.sh ] && ! grep -q brightdji_startup_sound /data/dji/on_boot.sh 2>/dev/null; then "
        f"printf '\\n%s\\n' '{hook_line}' >> /data/dji/on_boot.sh; fi && echo G3_SND_OK"
    )
    rg3 = _run_adb(exe, ["-s", det.serial, "shell", g3_sh], timeout=8.0, runner=runner)
    if rg3.returncode != 0 or "G3_SND_OK" not in (rg3.stdout or ""):
        return False, f"Goggles 3 Aktivierung fehlgeschlagen: {(rg3.stderr or rg3.stdout).strip()}"
    msg = f"Start-Sound '{title}' auf DJI Goggles 3 ({N3_SOUND_SCRIPT}) gespeichert (0 /vendor-Writes)!"
    if on_log:
        on_log(msg)
    return True, msg


def restore_stock_startup_sound_on_goggles(
    stream_cfg: StreamConfig | None = None,
    *,
    adb_exe: str = "",
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    on_log: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Remove custom startup sound & restore 100 % original boot audio on the connected DJI goggles."""
    exe = adb_exe or find_adb(stream_cfg.adb_path if stream_cfg else "")
    det = detect_primary_goggle(stream_cfg, adb_exe=exe, runner=runner, usb_model_fn=lambda: "")
    if not det.connected_adb:
        return False, "Keine DJI-Brille über ADB verbunden."

    fam = det.family
    ok_g, msg_g = guard_require_goggle_family(
        det.device_id, {"n3", "goggles_3", "integra", "goggles_2", "goggles_v2"}, "Start-Sound Wiederherstellung"
    )
    if not ok_g:
        return False, msg_g

    if fam in ("n3", "goggles_3"):
        r = _run_adb(
            exe, ["-s", det.serial, "shell", f"rm -f {N3_SOUND_SCRIPT} {N3_SOUND_CONF} && echo RM_OK"], timeout=8.0, runner=runner
        )
        if r.returncode != 0 or "RM_OK" not in (r.stdout or ""):
            return False, f"Entfernen fehlgeschlagen: {(r.stderr or r.stdout).strip()}"
        msg = f"Custom Start-Sound auf {FAMILY_LABELS[fam]} entfernt (wieder 100 % Stock)!"
    elif fam in ("integra", "goggles_2"):
        undo_sh = (
            f"rm -f {HALO_SOUND_SCRIPT} {N3_SOUND_SCRIPT} {N3_SOUND_WAV} {N3_SOUND_CONF}; "
            f"if [ -f {HALO_BOOT_WAV_BAK} ]; then mv -f {HALO_BOOT_WAV_BAK} {HALO_BOOT_WAV}; fi; "
            "echo HALO_UNDO_OK"
        )
        r = _run_adb(exe, ["-s", det.serial, "shell", undo_sh], timeout=8.0, runner=runner)
        if r.returncode != 0 or "HALO_UNDO_OK" not in (r.stdout or ""):
            return False, f"Wiederherstellung fehlgeschlagen: {(r.stderr or r.stdout).strip()}"
        msg = f"Original Boot-Sound auf {det.product_name} wiederhergestellt!"
    else:
        v2_undo = (
            "/opt/sbin/dinitctl -u disable brightdji-startup-sound 2>/dev/null || true; "
            f"rm -f {V2_DINIT_BOOT_LINK} {V2_DINIT_UNIT} {V2_BIN_SCRIPT} {V2_WAV_PATH} && echo V2_UNDO_OK"
        )
        r = _run_adb(exe, ["-s", det.serial, "shell", v2_undo], timeout=8.0, runner=runner)
        if r.returncode != 0 or "V2_UNDO_OK" not in (r.stdout or ""):
            return False, f"WTFOS Entfernen fehlgeschlagen: {(r.stderr or r.stdout).strip()}"
        msg = "Custom Start-Sound auf DJI FPV Goggles V2 komplett entfernt!"

    if on_log:
        on_log(msg)
    return True, msg


# ---------------------------------------------------------------------------
# Brick-Safe Multi-Goggles Custom 1920x1080 OLED Wallpaper & Boot-Logo Studio
# ---------------------------------------------------------------------------

def probe_jpeg_dimensions(path: str | Path) -> tuple[int, int] | None:
    """Parse width & height from a JPEG file header in pure Python (zero third-party dependencies)."""
    data = Path(path).read_bytes()
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    i = 2
    n = len(data)
    while i + 3 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        while i < n and data[i] == 0xFF:
            i += 1
        if i >= n:
            break
        marker = data[i]
        i += 1
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        if i + 2 > n:
            break
        seg_len = struct.unpack_from(">H", data, i)[0]
        if seg_len < 2 or i + seg_len > n:
            break
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if i + 7 <= n:
                h, w = struct.unpack_from(">HH", data, i + 3)
                return int(w), int(h)
            break
        i += seg_len
    return None


def prepare_custom_wallpaper_1080p(
    src_path: str | Path,
    out_path: Path | None = None,
    *,
    width: int = 1920,
    height: int = 1080,
    quality: int = 92,
) -> Path:
    """Convert ANY user photo (`.png`, `.jpg`, `.bmp`, `.gif`, `.tif`) into a crisp center-cropped `1920x1080` OLED JPEG.

    Preserves aspect ratio (no stretching!), honors smartphone EXIF orientation tags, and outputs a baseline
    24-bit RGB JPEG that DJI's embedded libjpeg renders cleanly whenever no Air Unit / drone is connected.
    """
    src = Path(src_path)
    if not src.is_file():
        raise ValueError(f"Bilddatei nicht gefunden: {src}")

    dst = Path(out_path) if out_path is not None else Path(tempfile.mkstemp(prefix="bdji_bg_", suffix=".jpg")[1])
    dst.parent.mkdir(parents=True, exist_ok=True)
    q = max(60, min(98, int(quality)))

    if sys.platform == "win32":
        work_src = src
        tmp_decoded: Path | None = None
        if src.suffix.lower() in (".webp", ".avif", ".heic", ".heif"):
            ff = find_ffmpeg()
            cand_png = Path(tempfile.mkstemp(prefix="bdji_dec_", suffix=".png")[1])
            rf = subprocess.run(
                [ff, "-y", "-i", str(src), "-frames:v", "1", str(cand_png)],
                capture_output=True,
                timeout=15.0,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if rf.returncode == 0 and cand_png.is_file() and cand_png.stat().st_size > 64:
                work_src = cand_png
                tmp_decoded = cand_png
            else:
                cand_png.unlink(missing_ok=True)
        src_esc = str(work_src.resolve()).replace("'", "''")
        dst_esc = str(dst.resolve()).replace("'", "''")
        ps = (
            "Add-Type -AssemblyName System.Drawing; "
            f"$img = [System.Drawing.Image]::FromFile('{src_esc}'); "
            "try { "
            "  if ($img.PropertyIdList -contains 274) { "
            "    $ori = [BitConverter]::ToUInt16($img.GetPropertyItem(274).Value, 0); "
            "    switch ($ori) { "
            "      3 { $img.RotateFlip([System.Drawing.RotateFlipType]::Rotate180FlipNone) } "
            "      6 { $img.RotateFlip([System.Drawing.RotateFlipType]::Rotate90FlipNone) } "
            "      8 { $img.RotateFlip([System.Drawing.RotateFlipType]::Rotate270FlipNone) } "
            "    } "
            "  } "
            f"  $tw = {int(width)}; $th = {int(height)}; "
            "  $sw = [double]$img.Width; $sh = [double]$img.Height; "
            "  $scale = [Math]::Max($tw / $sw, $th / $sh); "
            "  $cw = $tw / $scale; $ch = $th / $scale; "
            "  $cx = ($sw - $cw) / 2.0; $cy = ($sh - $ch) / 2.0; "
            "  $bmp = New-Object System.Drawing.Bitmap($tw, $th, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb); "
            "  try { "
            "    $g = [System.Drawing.Graphics]::FromImage($bmp); "
            "    try { "
            "      $g.Clear([System.Drawing.Color]::FromArgb(4, 6, 10)); "
            "      $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic; "
            "      $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::HighQuality; "
            "      $g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality; "
            "      $g.CompositingQuality = [System.Drawing.Drawing2D.CompositingQuality]::HighQuality; "
            "      $dstRect = New-Object System.Drawing.RectangleF(0, 0, $tw, $th); "
            "      $srcRect = New-Object System.Drawing.RectangleF([float]$cx, [float]$cy, [float]$cw, [float]$ch); "
            "      $g.DrawImage($img, $dstRect, $srcRect, [System.Drawing.GraphicsUnit]::Pixel); "
            "    } finally { $g.Dispose() } "
            "    $enc = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' } | Select-Object -First 1; "
            "    $ep = New-Object System.Drawing.Imaging.EncoderParameters(1); "
            f"    $ep.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality, [long]{q}); "
            f"    $bmp.Save('{dst_esc}', $enc, $ep); "
            "  } finally { $bmp.Dispose() } "
            "} finally { $img.Dispose() }"
        )
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20.0,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if (r.returncode != 0 or not dst.is_file()) and tmp_decoded is None:
                # Fallback via ffmpeg for WebP / non-standard JPEGs / 16-bit PNGs
                ff = find_ffmpeg()
                rf2 = subprocess.run(
                    [
                        ff,
                        "-y",
                        "-i",
                        str(src),
                        "-vf",
                        f"scale={int(width)}:{int(height)}:force_original_aspect_ratio=increase,crop={int(width)}:{int(height)}",
                        "-frames:v",
                        "1",
                        "-q:v",
                        "2",
                        str(dst),
                    ],
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=15.0,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                if rf2.returncode == 0 and dst.is_file():
                    r = rf2
            if r.returncode != 0 or not dst.is_file():
                err = (r.stderr or r.stdout or "unbekannter Fehler").strip()
                raise ValueError(f"Bild konnte nicht in 1920×1080 JPEG konvertiert werden: {err}")
        finally:
            if tmp_decoded is not None:
                tmp_decoded.unlink(missing_ok=True)
    else:
        raw = src.read_bytes()
        if raw[:3] == b"\xff\xd8\xff":
            dst.write_bytes(raw)
        else:
            raise ValueError("Unter Nicht-Windows werden aktuell nur bereits konvertierte .jpg-Dateien unterstützt.")

    hdr = dst.read_bytes()[:3]
    if hdr != b"\xff\xd8\xff" or dst.stat().st_size < 1024:
        raise ValueError("Konvertierte Hintergrundbild-Datei ist kein gültiges JPEG.")
    return dst


def prepare_idle_screensaver_2304x1080(
    src_1080p: str | Path,
    out_path: Path | None = None,
    *,
    quality: int = 92,
) -> Path:
    """Build a `2304x1080` DJI anti-burn-in screensaver JPEG with mirrored 192 px side strips (OpenDJI MIT spec)."""
    src = Path(src_1080p)
    if not src.is_file():
        raise ValueError(f"Bilddatei nicht gefunden: {src}")
    dst = Path(out_path) if out_path is not None else Path(tempfile.mkstemp(prefix="bdji_idle_", suffix=".jpg")[1])
    dst.parent.mkdir(parents=True, exist_ok=True)
    q = max(60, min(98, int(quality)))

    if sys.platform == "win32":
        src_esc = str(src.resolve()).replace("'", "''")
        dst_esc = str(dst.resolve()).replace("'", "''")
        ps = (
            "Add-Type -AssemblyName System.Drawing; "
            f"$homeImg = [System.Drawing.Image]::FromFile('{src_esc}'); "
            "try { "
            "  $w = 1920; $h = 1080; $side = 192; $tw = 2304; "
            "  $base = New-Object System.Drawing.Bitmap($w, $h, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb); "
            "  try { "
            "    $gb = [System.Drawing.Graphics]::FromImage($base); "
            "    try { "
            "      $gb.Clear([System.Drawing.Color]::FromArgb(4, 6, 10)); "
            "      $gb.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic; "
            "      $gb.DrawImage($homeImg, 0, 0, $w, $h); "
            "    } finally { $gb.Dispose() } "
            "    $idle = New-Object System.Drawing.Bitmap($tw, $h, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb); "
            "    try { "
            "      $gi = [System.Drawing.Graphics]::FromImage($idle); "
            "      try { "
            "        $gi.Clear([System.Drawing.Color]::FromArgb(4, 6, 10)); "
            "        $gi.DrawImage($base, $side, 0, $w, $h); "
            "        $leftStrip = $base.Clone((New-Object System.Drawing.Rectangle(0, 0, $side, $h)), $base.PixelFormat); "
            "        $leftStrip.RotateFlip([System.Drawing.RotateFlipType]::RotateNoneFlipX); "
            "        $gi.DrawImage($leftStrip, 0, 0, $side, $h); $leftStrip.Dispose(); "
            "        $rightStrip = $base.Clone((New-Object System.Drawing.Rectangle(($w - $side), 0, $side, $h)), $base.PixelFormat); "
            "        $rightStrip.RotateFlip([System.Drawing.RotateFlipType]::RotateNoneFlipX); "
            "        $gi.DrawImage($rightStrip, ($side + $w), 0, $side, $h); $rightStrip.Dispose(); "
            "      } finally { $gi.Dispose() } "
            "      $enc = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' } | Select-Object -First 1; "
            "      $ep = New-Object System.Drawing.Imaging.EncoderParameters(1); "
            f"      $ep.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality, [long]{q}); "
            f"      $idle.Save('{dst_esc}', $enc, $ep); "
            "    } finally { $idle.Dispose() } "
            "  } finally { $base.Dispose() } "
            "} finally { $homeImg.Dispose() }"
        )
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20.0,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if r.returncode != 0 or not dst.is_file():
            err = (r.stderr or r.stdout or "unbekannter Fehler").strip()
            raise ValueError(f"2304×1080 Screensaver konnte nicht erstellt werden: {err}")
    else:
        dst.write_bytes(src.read_bytes())

    return dst


def _sync_and_reload_n3_wallpaper_live(
    stream_cfg: StreamConfig | None,
    exe: str,
    serial: str,
    *,
    has_menu_so: bool,
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    on_log: Callable[[str], None] | None = None,
) -> str:
    """Clear ImageLoader cache, auto-upgrade outdated `/vendor/mod_n3_menu.so` if needed, and reload UI live."""
    # 1) Clear libimageloader.so disk cache (/data/image_loader/) so decoded stock frames are never reused.
    _run_adb(
        exe,
        ["-s", serial, "shell", "rm -rf /data/image_loader/* 2>/dev/null; true"],
        timeout=6.0,
        runner=runner,
    )
    if runner is not None:
        return (
            " Sofort aktiv!"
            if has_menu_so
            else " Hinweis: Im Tab 'Start & Analog' einmal installieren/aktualisieren, damit mod_n3_menu.so aktiv ist."
        )

    cfg = stream_cfg or StreamConfig()
    bundled_so = bundled_analog_dir() / "mod_n3_menu.so"
    want_sha = ""
    if bundled_so.is_file():
        import hashlib

        want_sha = hashlib.sha256(bundled_so.read_bytes()).hexdigest().lower()

    r_probe = _run_adb(
        exe,
        [
            "-s",
            serial,
            "shell",
            "([ -e /data/local/tmp/odji/analog-on ] && echo BUSY=1 || echo BUSY=0); "
            "([ -f /vendor/mod_n3_menu.so ] && sha256sum /vendor/mod_n3_menu.so 2>/dev/null || echo NO_VENDOR_SO); "
            "([ -s /data/local/tmp/odji/menu_helper.pid ] && echo HELPER=1 || echo HELPER=0); "
            "([ -s /data/local/tmp/odji/menu_supervisor.pid ] && echo SUP=1 || echo SUP=0)",
        ],
        timeout=8.0,
    )
    out = r_probe.stdout or ""
    if "BUSY=1" in out:
        return " (Wird aktiv, sobald du den laufenden Analog-Modus beendest.)"

    # 2) If /vendor/mod_n3_menu.so is missing or from an older release (without fopen wallpaper redirect),
    #    run the atomic guided Installer transaction so /vendor/mod_n3_menu.so + fast-boot persist.sh update cleanly!
    need_vendor_sync = (not has_menu_so) or (bool(want_sha) and want_sha not in out.lower())
    if need_vendor_sync:
        try:
            from .install import Installer

            if on_log:
                on_log("N3 mod_n3_menu.so wird für Live-Hintergrundbild & OSD-Fix automatisch aktualisiert…")
            inst_out = Installer(cfg, on_log=on_log).run()
            if inst_out.ok:
                _run_adb(exe, ["-s", serial, "shell", "rm -rf /data/image_loader/* 2>/dev/null; true"], timeout=6.0)
                return " mod_n3_menu.so aktualisiert & Live-Hintergrund sofort in der Brille aktiviert!"
            if on_log:
                on_log(f"N3 auto-update skipped/deferred: {inst_out.message}")
            return f" Hinweis: Bitte im Tab 'Start & Analog' einmal aktualisieren ({inst_out.message})."
        except Exception as exc:
            if on_log:
                on_log(f"N3 auto-update warning: {exc}")

    # 3) /vendor/mod_n3_menu.so is already current -> trigger a clean 2-second UI reload so the new
    #    custom wallpaper renders immediately inside the goggles without needing a reboot!
    if "HELPER=1" in out or "SUP=1" in out:
        _run_adb(
            exe,
            [
                "-s",
                serial,
                "shell",
                "rm -f /data/local/tmp/odji/glasses_launch.lock && echo 1 > /data/local/tmp/odji/glasses_start",
            ],
            timeout=8.0,
        )
        return " Sofort live in der Brille geladen (kein Neustart nötig)!"

    try:
        from .analog import AnalogController

        ctl = AnalogController(cfg, on_log=on_log)
        ctl._stop_glasses_clean()
        ctl._start_single_menu_ui()
        return " Sofort live in der Brille geladen (kein Neustart nötig)!"
    except Exception:
        return " Ab nächstem Neustart aktiv!"


def install_boot_logo_on_goggles(
    stream_cfg: StreamConfig | None = None,
    *,
    logo_path: Path | None = None,
    custom_bg_path: Path | None = None,
    adb_exe: str = "",
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    on_log: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Install BOTH brick-safe visual slots on DJI goggles (0 `/system` or `/vendor` writes):

    - **Startbild & Screensaver (`BRIGHT` Monolith Prism):** `1920x1080` start/guide logo + `2304x1080`
      mirrored-strip idle screensaver (`screenprotector_1..3.jpg` / OpenDJI `idle=`).
    - **Custom Hintergrund (wenn keine Air Unit / Drohne verbunden ist):** `BrightPV` (`1920x1080`) by default,
      or ANY user `.png`/`.jpg`/`.bmp` photo passed via `custom_bg_path` (or legacy `logo_path`), auto-cropped to `1920x1080`!
    """
    # Backward compatibility: if a caller passes only `logo_path=<user_photo>` without `custom_bg_path`,
    # keep `BRIGHT` as the Start/Idle logo and apply the user's chosen photo as the Custom Disconnect Background!
    if custom_bg_path is None and logo_path is not None:
        raw_bg = Path(logo_path)
        is_user_bg = True
        raw_start = bundled_boot_logo_path()
    else:
        raw_start = Path(logo_path) if logo_path is not None else bundled_boot_logo_path()
        is_user_bg = custom_bg_path is not None
        raw_bg = Path(custom_bg_path) if custom_bg_path is not None else bundled_custom_bg_path()

    if not raw_start.is_file():
        return False, f"BRIGHT Startbild nicht gefunden: {raw_start}"
    if not raw_bg.is_file():
        return False, f"Custom Hintergrundbild nicht gefunden: {raw_bg}"

    exe = adb_exe or find_adb(stream_cfg.adb_path if stream_cfg else "")
    det = detect_primary_goggle(stream_cfg, adb_exe=exe, runner=runner, usb_model_fn=lambda: "")
    if not det.connected_adb:
        return False, "Keine DJI-Brille über ADB verbunden."

    fam = det.family
    ok_g, msg_g = guard_require_goggle_family(
        det.device_id, {"n3", "goggles_3", "integra", "goggles_2", "goggles_v2"}, "Startbild & Hintergrund Installation"
    )
    if not ok_g:
        return False, msg_g

    bg_label = f"Eigenes Hintergrundbild '{raw_bg.name}'" if is_user_bg else "BrightPV Custom-Hintergrund"

    with tempfile.TemporaryDirectory(prefix="bdji_bg_prep_") as tmp_dir:
        tmp_p = Path(tmp_dir)
        try:
            start_1080 = (
                raw_start
                if (raw_start == bundled_boot_logo_path() and probe_jpeg_dimensions(raw_start) == (1920, 1080))
                else prepare_custom_wallpaper_1080p(raw_start, tmp_p / "bright_start_1080p.jpg")
            )
            bg_1080 = (
                raw_bg
                if (not is_user_bg and probe_jpeg_dimensions(raw_bg) == (1920, 1080))
                else prepare_custom_wallpaper_1080p(raw_bg, tmp_p / "bright_custom_bg_1080p.jpg")
            )
            idle_2304 = prepare_idle_screensaver_2304x1080(start_1080, tmp_p / "bright_idle_2304x1080.jpg")
        except Exception as exc:
            return False, f"Bild-Konvertierung fehlgeschlagen: {exc}"

        if fam == "n3":
            _run_adb(exe, ["-s", det.serial, "shell", "mkdir -p /data/dji"], timeout=6.0, runner=runner)
            for local_f, remote_f in (
                (start_1080, f"{N3_BOOT_LOGO}.tmp"),
                (idle_2304, f"{N3_IDLE_LOGO}.tmp"),
                (bg_1080, f"{N3_CUSTOM_BG}.tmp"),
            ):
                r_p = _run_adb(exe, ["-s", det.serial, "push", str(local_f), remote_f], timeout=15.0, runner=runner)
                if r_p.returncode != 0:
                    return False, f"ADB push fehlgeschlagen ({remote_f}): {(r_p.stderr or r_p.stdout).strip()}"
            r_c = _run_adb(
                exe,
                [
                    "-s",
                    det.serial,
                    "shell",
                    f"chmod 644 {N3_BOOT_LOGO}.tmp {N3_IDLE_LOGO}.tmp {N3_CUSTOM_BG}.tmp && "
                    f"mv -f {N3_BOOT_LOGO}.tmp {N3_BOOT_LOGO} && "
                    f"mv -f {N3_IDLE_LOGO}.tmp {N3_IDLE_LOGO} && "
                    f"mv -f {N3_CUSTOM_BG}.tmp {N3_CUSTOM_BG} && "
                    "([ -f /vendor/mod_n3_menu.so ] && echo MENU=1 || echo MENU=0) && echo LOGO_OK",
                ],
                timeout=8.0,
                runner=runner,
            )
            if r_c.returncode != 0 or "LOGO_OK" not in (r_c.stdout or ""):
                return False, f"Konnte Bilder auf N3 nicht aktivieren: {(r_c.stderr or r_c.stdout).strip()}"
            menu_hint = _sync_and_reload_n3_wallpaper_live(
                stream_cfg,
                exe,
                det.serial,
                has_menu_so=("MENU=0" not in (r_c.stdout or "")),
                runner=runner,
                on_log=on_log,
            )
            msg = (
                f"BRIGHT Start-/Screensaver-Logo (1920×1080 + 2304×1080) & {bg_label} (1920×1080) "
                f"auf DJI Goggles N3 installiert (0 /system-Writes)!{menu_hint}"
            )
        elif fam in ("integra", "goggles_2"):
            r_chk = _run_adb(
                exe, ["-s", det.serial, "shell", "[ -d /blackbox/halo ] && echo HALO=1 || echo HALO=0"], timeout=6.0, runner=runner
            )
            if "HALO=1" in (r_chk.stdout or ""):
                _run_adb(
                    exe,
                    ["-s", det.serial, "shell", "mkdir -p /blackbox/halo/extern_bitmap /blackbox/halo/wallpapers"],
                    timeout=6.0,
                    runner=runner,
                )
                r_p1 = _run_adb(exe, ["-s", det.serial, "push", str(bg_1080), f"{HALO_BG_JPG}.bn3.tmp"], timeout=15.0, runner=runner)
                if r_p1.returncode != 0:
                    return False, f"ADB push fehlgeschlagen: {(r_p1.stderr or r_p1.stdout).strip()}"
                _run_adb(exe, ["-s", det.serial, "push", str(start_1080), HALO_WALLPAPER_JPG], timeout=15.0, runner=runner)
                sw = (
                    f"([ ! -f {HALO_BG_JPG} ] || [ -f {HALO_BG_JPG_BAK} ] || cp -p {HALO_BG_JPG} {HALO_BG_JPG_BAK}) && "
                    f"chmod 644 {HALO_BG_JPG}.bn3.tmp {HALO_WALLPAPER_JPG} 2>/dev/null; "
                    f"cp -f {HALO_BG_JPG}.bn3.tmp {HALO_WALLPAPER_BG_JPG} && "
                    f"mv -f {HALO_BG_JPG}.bn3.tmp {HALO_BG_JPG} && echo LOGO_OK"
                )
                r_c = _run_adb(exe, ["-s", det.serial, "shell", sw], timeout=8.0, runner=runner)
                if r_c.returncode != 0 or "LOGO_OK" not in (r_c.stdout or ""):
                    return False, f"HaloOS Hintergrund-Tausch fehlgeschlagen: {(r_c.stderr or r_c.stdout).strip()}"
                msg = (
                    f"{bg_label} als Disconnect-Hintergrund & BRIGHT Logo in /blackbox/halo/wallpapers "
                    f"auf {det.product_name} installiert (Original als .bn3.bak gesichert)!"
                )
            else:
                # 100 % Open-Source OpenG2 / OpenDJI path (no HaloOS required!)
                _run_adb(exe, ["-s", det.serial, "shell", f"mkdir -p {G3_BG_DIR}"], timeout=6.0, runner=runner)
                r_p1 = _run_adb(exe, ["-s", det.serial, "push", str(bg_1080), G3_BG_JPG], timeout=15.0, runner=runner)
                if r_p1.returncode != 0:
                    return False, f"ADB push fehlgeschlagen: {(r_p1.stderr or r_p1.stdout).strip()}"
                _run_adb(exe, ["-s", det.serial, "push", str(idle_2304), G3_IDLE_JPG], timeout=15.0, runner=runner)
                r_c = _run_adb(
                    exe,
                    [
                        "-s",
                        det.serial,
                        "shell",
                        f"chmod 644 {G3_BG_JPG} {G3_IDLE_JPG} && "
                        f"printf 'home={G3_BG_JPG}\\nidle={G3_IDLE_JPG}\\n' > {G3_BG_CONF} && echo LOGO_OK",
                    ],
                    timeout=8.0,
                    runner=runner,
                )
                if r_c.returncode != 0 or "LOGO_OK" not in (r_c.stdout or ""):
                    return False, f"OpenDJI Hintergrund-Setup fehlgeschlagen: {(r_c.stderr or r_c.stdout).strip()}"
                msg = (
                    f"BRIGHT Screensaver (2304×1080) & {bg_label} (1920×1080) auf {det.product_name} im "
                    f"100 % Open-Source OpenDJI/OpenG2-Format abgelegt ({G3_BG_CONF}, 0 /system-Writes)!"
                )
        elif fam == "goggles_3":
            _run_adb(exe, ["-s", det.serial, "shell", f"mkdir -p {G3_BG_DIR}"], timeout=6.0, runner=runner)
            r_p1 = _run_adb(exe, ["-s", det.serial, "push", str(bg_1080), G3_BG_JPG], timeout=15.0, runner=runner)
            if r_p1.returncode != 0:
                return False, f"ADB push fehlgeschlagen: {(r_p1.stderr or r_p1.stdout).strip()}"
            _run_adb(exe, ["-s", det.serial, "push", str(idle_2304), G3_IDLE_JPG], timeout=15.0, runner=runner)
            r_c = _run_adb(
                exe,
                [
                    "-s",
                    det.serial,
                    "shell",
                    f"chmod 644 {G3_BG_JPG} {G3_IDLE_JPG} && "
                    f"printf 'home={G3_BG_JPG}\\nidle={G3_IDLE_JPG}\\n' > {G3_BG_CONF} && echo LOGO_OK",
                ],
                timeout=8.0,
                runner=runner,
            )
            if r_c.returncode != 0 or "LOGO_OK" not in (r_c.stdout or ""):
                return False, f"Goggles 3 Hintergrund-Setup fehlgeschlagen: {(r_c.stderr or r_c.stdout).strip()}"
            msg = (
                f"BRIGHT Screensaver (2304×1080) & {bg_label} (1920×1080) auf DJI Goggles 3 abgelegt "
                f"({G3_BG_CONF}, 0 /vendor-Writes)!"
            )
        else:
            r_p1 = _run_adb(exe, ["-s", det.serial, "push", str(start_1080), V2_BOOT_LOGO], timeout=15.0, runner=runner)
            if r_p1.returncode != 0:
                return False, f"ADB push fehlgeschlagen: {(r_p1.stderr or r_p1.stdout).strip()}"
            _run_adb(exe, ["-s", det.serial, "push", str(bg_1080), V2_CUSTOM_BG], timeout=15.0, runner=runner)
            _run_adb(exe, ["-s", det.serial, "shell", f"chmod 644 {V2_BOOT_LOGO} {V2_CUSTOM_BG}"], timeout=6.0, runner=runner)
            msg = f"BRIGHT Start-Logo & {bg_label} auf DJI FPV Goggles V2 gespeichert (/blackbox)!"

    if on_log:
        on_log(msg)
    return True, msg


def restore_stock_boot_logo_on_goggles(
    stream_cfg: StreamConfig | None = None,
    *,
    adb_exe: str = "",
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    on_log: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Remove custom wallpaper, idle screensaver & `BRIGHT` logo and restore 100 % stock DJI background."""
    exe = adb_exe or find_adb(stream_cfg.adb_path if stream_cfg else "")
    det = detect_primary_goggle(stream_cfg, adb_exe=exe, runner=runner, usb_model_fn=lambda: "")
    if not det.connected_adb:
        return False, "Keine DJI-Brille über ADB verbunden."

    fam = det.family
    ok_g, msg_g = guard_require_goggle_family(
        det.device_id, {"n3", "goggles_3", "integra", "goggles_2", "goggles_v2"}, "Hintergrundbild Wiederherstellung"
    )
    if not ok_g:
        return False, msg_g

    if fam == "n3":
        r = _run_adb(
            exe,
            [
                "-s",
                det.serial,
                "shell",
                f"rm -f {N3_BOOT_LOGO} {N3_IDLE_LOGO} {N3_CUSTOM_BG} && "
                "rm -rf /data/image_loader/* 2>/dev/null; "
                "([ -f /vendor/mod_n3_menu.so ] && echo MENU=1 || echo MENU=0) && echo UNDO_OK",
            ],
            timeout=8.0,
            runner=runner,
        )
        reload_note = ""
        if r.returncode == 0 and "UNDO_OK" in (r.stdout or "") and runner is None and "MENU=1" in (r.stdout or ""):
            _run_adb(
                exe,
                [
                    "-s",
                    det.serial,
                    "shell",
                    "[ ! -e /data/local/tmp/odji/analog-on ] && "
                    "([ -s /data/local/tmp/odji/menu_helper.pid ] || [ -s /data/local/tmp/odji/menu_supervisor.pid ]) && "
                    "rm -f /data/local/tmp/odji/glasses_launch.lock && echo 1 > /data/local/tmp/odji/glasses_start; true",
                ],
                timeout=6.0,
            )
            reload_note = " (Sofort live in der Brille aktualisiert!)"
        msg = f"Original DJI N3 Start-/Screensaver- & Disconnect-Bilder wiederhergestellt!{reload_note}"
    elif fam in ("integra", "goggles_2"):
        r = _run_adb(
            exe,
            [
                "-s",
                det.serial,
                "shell",
                f"rm -f {HALO_WALLPAPER_JPG} {HALO_WALLPAPER_BG_JPG} /blackbox/halo/wallpapers/BRIGHT.jpg {G3_BG_JPG} {G3_IDLE_JPG}; "
                f"[ -f {G3_BG_CONF} ] && printf 'home=stock\\nidle=stock\\n' > {G3_BG_CONF}; "
                f"if [ -f {HALO_BG_JPG_BAK} ]; then mv -f {HALO_BG_JPG_BAK} {HALO_BG_JPG}; fi; echo UNDO_OK",
            ],
            timeout=8.0,
            runner=runner,
        )
        msg = f"Original Hintergrundbilder auf {det.product_name} wiederhergestellt!"
    elif fam == "goggles_3":
        r = _run_adb(
            exe,
            [
                "-s",
                det.serial,
                "shell",
                f"rm -f {G3_BG_JPG} {G3_IDLE_JPG} && printf 'home=stock\\nidle=stock\\n' > {G3_BG_CONF} && echo UNDO_OK",
            ],
            timeout=8.0,
            runner=runner,
        )
        msg = "Original DJI Goggles 3 Start-/Hintergrundbilder wiederhergestellt!"
    else:
        r = _run_adb(
            exe,
            ["-s", det.serial, "shell", f"rm -f {V2_BOOT_LOGO} {V2_CUSTOM_BG} && echo UNDO_OK"],
            timeout=8.0,
            runner=runner,
        )
        msg = "Custom Startbild & Hintergrund auf Goggles V2 entfernt!"

    if r.returncode != 0 or "UNDO_OK" not in (r.stdout or ""):
        return False, f"Wiederherstellung fehlgeschlagen: {(r.stderr or r.stdout).strip()}"
    if on_log:
        on_log(msg)
    return True, msg
