# SPDX-License-Identifier: GPL-3.0-or-later
"""BrightPV Stealth Clean (`Design 4 v2`) colour palette, fonts, display scaling and pictures."""

from __future__ import annotations

import base64
import ctypes
from pathlib import Path
import subprocess
import sys
import tkinter as tk
from tkinter import font as tkfont

from ..paths import find_ffmpeg
from . import sprites

# BrightPV Stealth Clean palette (pure pitch-black, crisp hairline borders, bone white & Signal Red CTA)
BG, SIDE_BG, CARD, SOFT, RAISE, LINE = "#070709", "#0A0A0C", "#0E0E12", "#141419", "#1C1C23", "#23232B"
FG, SUB, MUTED = "#F4F4F5", "#A1A1AA", "#686875"
ACCENT = "#EF4444"       # Signal Red: primary action CTA, active toggle & sidebar indicator
BLUE = "#FAFAFA"         # Bone White: high-contrast active channel/segment chips (Design 4 v2)
OK, AMBER, RED = "#22C55E", "#F59E0B", "#EF4444"
INK = "#FFFFFF"          # text on Signal Red primary CTA buttons
INK_WHITE = "#050507"    # text on Bone White buttons/chips
INK_BLUE = "#050507"     # text on active chips
INK_RED = "#FFFFFF"      # text on danger/red buttons

TONES = {"sub": SUB, "ok": OK, "blue": FG, "amber": AMBER, "red": RED}


def make_dpi_aware() -> None:
    """Ask Windows not to stretch the window, so it stays sharp. Call before creating Tk."""
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass


def blend(a: str, b: str, t: float) -> str:
    """Colour between a (t = 0) and b (t = 1)."""
    pairs = [(int(a[i:i + 2], 16), int(b[i:i + 2], 16)) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in pairs)


def load_preview_photo(root: tk.Misc, path: Path, width: int, height: int) -> tk.PhotoImage | None:
    """Load any JPEG/PNG/WebP/BMP into a crisp scaled ``tk.PhotoImage`` (instant zero-process fast-path for bundled PNGs)."""
    if not path.is_file() or width < 8 or height < 8:
        return None
    # Instant zero-PowerShell fast-path (~1.5 ms!) when a pre-rendered *_preview.png exists next to a bundled asset
    fast_png = path.with_name(f"{path.stem}_preview.png")
    if fast_png.is_file():
        try:
            return tk.PhotoImage(master=root, file=str(fast_png))
        except Exception:
            pass
    if sys.platform == "win32":
        import tempfile

        work_src = path
        tmp_png: Path | None = None
        if path.suffix.lower() in (".webp", ".avif", ".heic", ".heif"):
            cand = Path(tempfile.mkstemp(prefix="bdji_prev_", suffix=".png")[1])
            try:
                rf = subprocess.run(
                    [find_ffmpeg(), "-y", "-i", str(path), "-frames:v", "1", str(cand)],
                    capture_output=True,
                    timeout=8.0,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                if rf.returncode == 0 and cand.is_file() and cand.stat().st_size > 64:
                    work_src = cand
                    tmp_png = cand
                else:
                    cand.unlink(missing_ok=True)
            except Exception:
                cand.unlink(missing_ok=True)

        src_esc = str(work_src.resolve()).replace("'", "''")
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
            "  $bmp = New-Object System.Drawing.Bitmap($tw, $th); "
            "  try { "
            "    $g = [System.Drawing.Graphics]::FromImage($bmp); "
            "    try { "
            "      $g.Clear([System.Drawing.Color]::FromArgb(5, 5, 7)); "
            "      $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic; "
            "      $g.DrawImage($img, (New-Object System.Drawing.RectangleF(0, 0, $tw, $th)), "
            "        (New-Object System.Drawing.RectangleF([float]$cx, [float]$cy, [float]$cw, [float]$ch)), "
            "        [System.Drawing.GraphicsUnit]::Pixel); "
            "    } finally { $g.Dispose() } "
            "    $ms = New-Object System.IO.MemoryStream; "
            "    $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png); "
            "    [Convert]::ToBase64String($ms.ToArray()); "
            "    $ms.Dispose(); "
            "  } finally { $bmp.Dispose() } "
            "} finally { $img.Dispose() }"
        )
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=8.0,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            b64 = (r.stdout or "").strip()
            if r.returncode == 0 and b64:
                return tk.PhotoImage(master=root, data=b64)
        except Exception:
            return None
        finally:
            if tmp_png is not None:
                tmp_png.unlink(missing_ok=True)
    elif path.suffix.lower() == ".png":
        try:
            return tk.PhotoImage(master=root, data=base64.b64encode(path.read_bytes()).decode("ascii"))
        except Exception:
            return None
    return None


class Theme:
    """Sizes, fonts and pictures for one window at its display scaling."""

    def __init__(self, root: tk.Misc) -> None:
        self.root = root
        dpi = root.winfo_fpixels("1i")
        self.scale = max(1.0, min(3.0, dpi / 96.0))
        known = set(tkfont.families(root))

        def family(*names: str) -> str:
            return next((n for n in names if n in known), "TkDefaultFont")

        text = family("Segoe UI Variable Text", "Segoe UI")
        strong = family("Segoe UI Variable Text Semibold", "Segoe UI Semibold", "Segoe UI")
        display = family("Segoe UI Variable Display Semib", "Segoe UI Variable Display Semibold", "Segoe UI Semibold")
        mono = family("Cascadia Mono", "Consolas", "Courier New")
        # Negative sizes are pixels, which keeps the layout the same at every scaling.
        self.micro = (strong, -self.px(11))
        self.small = (text, -self.px(13))
        self.body = (text, -self.px(15))
        self.label = (text, -self.px(14))
        self.label_bold = (strong, -self.px(14))
        self.small_bold = (strong, -self.px(13))
        self.bold = (strong, -self.px(15))
        self.name = (display, -self.px(16))
        self.title = (display, -self.px(26))
        self.channel = (mono, -self.px(48))
        self.mono = (mono, -self.px(13))
        self._corners: dict[tuple[int, str, str, str], tk.PhotoImage] = {}
        self._pictures: dict[str, tk.PhotoImage] = {}
        self._previews: dict[tuple[str, int, int], tk.PhotoImage | None] = {}
        self._sheet: tk.PhotoImage | None = None
        want = round(self.scale * 100)
        self._percent = max((s for s in sprites.SCALES if s <= want), default=sprites.SCALES[0])

    def px(self, value: float) -> int:
        return round(value * self.scale)

    def preview_image(self, path: Path, width: int, height: int) -> tk.PhotoImage | None:
        key = (str(path.resolve()), width, height)
        if key not in self._previews:
            self._previews[key] = load_preview_photo(self.root, path, width, height)
        return self._previews[key]

    def corner(self, radius: int, inside: str, outside: str, where: str) -> tk.PhotoImage:
        """A smooth quarter circle. ``radius`` is in real pixels, ``where`` is nw, ne, sw or se."""
        key = (radius, inside, outside, where)
        img = self._corners.get(key)
        if img is None:
            ramp = [blend(outside, inside, i / 16) for i in range(17)]
            rows = []
            for y in range(radius):
                dy = radius - y - 0.5 if where[0] == "n" else y + 0.5
                row = []
                for x in range(radius):
                    dx = radius - x - 0.5 if where[1] == "w" else x + 0.5
                    cover = radius + 0.5 - (dx * dx + dy * dy) ** 0.5
                    row.append(ramp[round(16 * min(1.0, max(0.0, cover)))])
                rows.append("{" + " ".join(row) + "}")
            img = tk.PhotoImage(master=self.root, width=radius, height=radius)
            img.put(" ".join(rows))
            self._corners[key] = img
        return img

    def picture(self, name: str) -> tk.PhotoImage:
        img = self._pictures.get(name)
        if img is None:
            if self._sheet is None:
                path = Path(__file__).resolve().parent / "assets" / f"sheet-{self._percent}.png"
                self._sheet = tk.PhotoImage(master=self.root, file=str(path))
            x, y, w, h = sprites.box(name)
            # Round the edges, not the sizes: at 125 % a rounded size reaches one pixel into the
            # next picture, or outside the sheet, which Tk refuses.
            left, top, right, bottom = (round(v * self._percent / 100) for v in (x, y, x + w, y + h))
            img = tk.PhotoImage(master=self.root, width=right - left, height=bottom - top)
            img.tk.call(img, "copy", self._sheet, "-from", left, top, right, bottom)
            self._pictures[name] = img
        return img

    def picture_room(self, name: str) -> tuple[int, int]:
        """Width and height to keep free for a picture. At 125 % pictures of one kind differ by a pixel."""
        _x, _y, w, h = sprites.box(name)
        return round(w * self._percent / 100), round(h * self._percent / 100)
