# SPDX-License-Identifier: GPL-3.0-or-later
"""4-Page Color PNG Font Engine for WTFOS (`msp-osd` v0.12+), HaloOS & Second-Sight.

Generates standard 256-glyph vertical & 4-column horizontal RGBA PNG font sheets
from all 30 built-in BrightDJI procedural fonts (as well as custom `.ttf`/`.otf`/`.mcm`
compiled `.n3font` packs) using pure Python stdlib (`struct` + `zlib`):

- **WTFOS `msp-osd` v0.12+ 4-Page Color Format (Goggles V2, Betaflight 4.5+):**
  - HD (`24x36` cell x 4 pages x 256 glyphs): **`96 x 9216 px`** (`font_btfl_hd.png`, ...)
  - SD (`36x54` cell x 4 pages x 256 glyphs): **`144 x 13824 px`** (`font_btfl.png`, ...)
  - Columns: Page 0 = Primary/Custom, Page 1 = Green (`#34D399`), Page 2 = Amber (`#FBBF24`),
    Page 3 = Critical Red (`#FF3B30`) for `displayport_msp_fonts = 0,1,2,3`.
- **Flight Controller Stacks:** Betaflight (`btfl`), INAV (`inav`), ArduPilot (`ardu`),
  KISS Ultra (`ultr`), Quicksilver (`quic`), plus generic fallback (`font_hd.png` / `font.png`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from .custom_osd import BUILTIN_FONT_STYLES, compile_builtin_font
from .integra import HALO_FONT_SLOTS, _hex_to_rgb, _parse_n3fn_tier, encode_rgba_png

# Default 4-page MSP DisplayPort palette (Page 0 is user-configurable; Pages 1..3 are semantic HUD colors)
PAGE1_OK_GREEN: tuple[int, int, int] = (52, 211, 153)     # #34D399 Crisp Emerald Green
PAGE2_WARN_AMBER: tuple[int, int, int] = (251, 191, 36)   # #FBBF24 High-Contrast Amber
PAGE3_CRIT_RED: tuple[int, int, int] = (255, 59, 48)      # #FF3B30 Fighter-HUD Critical Red

FC_STACK_PREFIXES: dict[str, tuple[str, str]] = {
    "btfl": ("font_btfl_hd.png", "font_btfl.png"),
    "inav": ("font_inav_hd.png", "font_inav.png"),
    "ardu": ("font_ardu_hd.png", "font_ardu.png"),
    "ultr": ("font_ultr_hd.png", "font_ultr.png"),
    "quic": ("font_quic_hd.png", "font_quic.png"),
    "generic": ("font_hd.png", "font.png"),
}

FC_STACK_CHOICES: tuple[tuple[str, str], ...] = (
    ("btfl", "Betaflight (font_btfl_hd.png)"),
    ("all", "Alle FC-Stacks (BF + INAV + Ardu + Kiss + Quicksilver)"),
    ("inav", "INAV (font_inav_hd.png)"),
    ("ardu", "ArduPilot (font_ardu_hd.png)"),
    ("ultr", "KISS Ultra (font_ultr_hd.png)"),
    ("quic", "Quicksilver (font_quic_hd.png)"),
)


def _compute_tile_masks(
    alpha_grid: bytearray | bytes,
    cell_w: int,
    cell_h: int,
    outline_r: int,
) -> list[tuple[int, int, int]]:
    """Precompute active `(pixel_offset_in_tile, fg_alpha, outline_alpha)` entries once per glyph.

    Stamping 4 horizontal color columns from this sparse list avoids repeating the 2D outline
    neighborhood scan 4 times and skips empty transparent background pixels altogether.
    """
    active: list[tuple[int, int, int]] = []
    for ty in range(cell_h):
        row_off = ty * cell_w
        y_lo = 0 if ty < outline_r else ty - outline_r
        y_hi = cell_h - 1 if ty + outline_r >= cell_h else ty + outline_r
        for tx in range(cell_w):
            a_fg = alpha_grid[row_off + tx]
            if a_fg >= 220:
                active.append((ty * (cell_w * 10000) + tx, a_fg, 255))
                continue
            max_nb = 0
            x_lo = 0 if tx < outline_r else tx - outline_r
            x_hi = cell_w - 1 if tx + outline_r >= cell_w else tx + outline_r
            for ny in range(y_lo, y_hi + 1):
                nrow = ny * cell_w
                for nx in range(x_lo, x_hi + 1):
                    v = alpha_grid[nrow + nx]
                    if v > max_nb:
                        max_nb = v
                        if max_nb >= 200:
                            break
                if max_nb >= 200:
                    break
            if a_fg == 0 and max_nb < 48:
                continue
            a_out = min(255, int(max_nb * 0.92))
            active.append((ty * (cell_w * 10000) + tx, a_fg, a_out))
    return active


def _build_hud_icon_grids(cell_w: int, cell_h: int, pad_x: int, pad_y: int) -> dict[int, bytearray]:
    """Generate crisp vector pixel-art HUD symbols for standard Betaflight/MSP OSD icon slots."""
    icons: dict[int, bytearray] = {}
    cx, cy = cell_w // 2, cell_h // 2

    # 0x01: RSSI 4 ascending signal bars
    rssi = bytearray(cell_w * cell_h)
    bar_w = max(2, (cell_w - 2 * pad_x - 6) // 4)
    base_y = cell_h - pad_y - 2
    max_bar_h = cell_h - 2 * pad_y - 4
    total_w = 4 * bar_w + 3 * 2
    x_start = max(pad_x, (cell_w - total_w) // 2)
    for b in range(4):
        bh = max(3, int(round(max_bar_h * (b + 1) / 4.0)))
        bx0 = x_start + b * (bar_w + 2)
        for y in range(base_y - bh + 1, base_y + 1):
            for x in range(bx0, min(cell_w - 1, bx0 + bar_w)):
                rssi[y * cell_w + x] = 255
    icons[0x01] = rssi

    # 0x06: Compact Fighter-HUD Lightning Bolt (Voltage / Power warning)
    bolt = bytearray(cell_w * cell_h)
    top_y, bot_y = pad_y + 2, cell_h - pad_y - 2
    mid_y = (top_y + bot_y) // 2
    half_w = max(4, (cell_w - 2 * pad_x) // 2 - 1)
    for y in range(top_y, mid_y + 2):
        t = (y - top_y) / float(max(1, mid_y + 1 - top_y))
        x_left = int(round((cx + 2) * (1.0 - t) + (cx - half_w) * t))
        x_right = min(cell_w - pad_x, x_left + max(3, half_w // 2 + 2))
        for x in range(max(pad_x, x_left), x_right):
            bolt[y * cell_w + x] = 255
    for y in range(mid_y - 1, bot_y + 1):
        t = (y - (mid_y - 1)) / float(max(1, bot_y - (mid_y - 1)))
        x_right = int(round((cx + half_w) * (1.0 - t) + (cx - 2) * t))
        x_left = max(pad_x, x_right - max(3, half_w // 2 + 2))
        for x in range(x_left, min(cell_w - pad_x, x_right)):
            bolt[y * cell_w + x] = 255
    icons[0x06] = bolt

    # 0x70: Compact High-Contrast Skull Warning Icon
    skull = bytearray(cell_w * cell_h)
    rx = max(5, (cell_w - 2 * pad_x) // 2 - 1)
    ry = max(5, (cell_h - 2 * pad_y) // 3)
    scy = pad_y + ry + 2
    eye_dx = max(2, rx // 2)
    eye_r = 1 if cell_w <= 24 else 2
    for y in range(max(pad_y, scy - ry), min(cell_h - pad_y, scy + ry + 1)):
        for x in range(max(pad_x, cx - rx), min(cell_w - pad_x, cx + rx + 1)):
            nx = (x - cx) / float(rx)
            ny = (y - scy) / float(ry)
            if nx * nx + ny * ny <= 1.0:
                in_left_eye = abs(x - (cx - eye_dx)) <= eye_r and abs(y - scy) <= eye_r
                in_right_eye = abs(x - (cx + eye_dx)) <= eye_r and abs(y - scy) <= eye_r
                if not in_left_eye and not in_right_eye:
                    skull[y * cell_w + x] = 255
    jaw_w = max(3, rx - 2)
    jaw_y0 = min(cell_h - pad_y - 2, scy + ry)
    jaw_y1 = min(cell_h - pad_y, jaw_y0 + max(3, cell_h // 9))
    for y in range(jaw_y0, jaw_y1):
        for x in range(cx - jaw_w, cx + jaw_w + 1):
            if (x - (cx - jaw_w)) % 2 == 0 or y == jaw_y0:
                skull[y * cell_w + x] = 255
    icons[0x70] = skull

    # 0x72: Crisp Center Crosshair
    ch_grid = bytearray(cell_w * cell_h)
    arm = max(4, cell_w // 3)
    for dx in range(-arm, arm + 1):
        if abs(dx) >= 2:
            ch_grid[cy * cell_w + (cx + dx)] = 255
    for dy in range(-arm, arm + 1):
        if abs(dy) >= 2:
            ch_grid[(cy + dy) * cell_w + cx] = 255
    ch_grid[cy * cell_w + cx] = 255
    icons[0x72] = ch_grid

    # 0x90..0x96: 7-level Battery Gauge (Full -> Empty)
    for lvl in range(7):
        b_grid = bytearray(cell_w * cell_h)
        bx0, bx1 = pad_x + 2, cell_w - pad_x - 2
        by0, by1 = pad_y + 4, cell_h - pad_y - 3
        for x in range(cx - 2, cx + 3):
            for y in range(max(1, by0 - 3), by0):
                b_grid[y * cell_w + x] = 255
        for x in range(bx0, bx1 + 1):
            b_grid[by0 * cell_w + x] = 255
            b_grid[by1 * cell_w + x] = 255
        for y in range(by0, by1 + 1):
            b_grid[y * cell_w + bx0] = 255
            b_grid[y * cell_w + bx1] = 255
        fill_frac = max(0.0, (6 - lvl) / 6.0)
        inner_bh = max(1, by1 - by0 - 3)
        fill_h = int(round(inner_bh * fill_frac))
        for y in range(by1 - 1 - fill_h, by1 - 1):
            for x in range(bx0 + 2, bx1 - 1):
                b_grid[y * cell_w + x] = 255
        icons[0x90 + lvl] = b_grid

    # 0x9B & 0x9C: Flight Timer Clock Icon
    clk = bytearray(cell_w * cell_h)
    cr = max(5, min(cell_w, cell_h) // 2 - pad_x - 1)
    for y in range(max(1, cy - cr - 1), min(cell_h - 1, cy + cr + 2)):
        for x in range(max(1, cx - cr - 1), min(cell_w - 1, cx + cr + 2)):
            dist2 = (x - cx) * (x - cx) + (y - cy) * (y - cy)
            if (cr - 1) * (cr - 1) <= dist2 <= cr * cr:
                clk[y * cell_w + x] = 255
    for dy in range(-cr + 2, 1):
        clk[(cy + dy) * cell_w + cx] = 255
    for dx in range(0, cr - 2):
        clk[cy * cell_w + (cx + dx)] = 255
    icons[0x9B] = clk
    icons[0x9C] = bytearray(clk)
    return icons


def render_4page_msp_sheet(
    glyphs: dict[int, tuple[int, int, int, int, bytes]],
    cell_w: int,
    cell_h: int,
    *,
    page_colors: Sequence[tuple[int, int, int]] | None = None,
    outline_rgb: tuple[int, int, int] = (0, 0, 0),
) -> bytes:
    """Render an N-column (default 4-page) x 256-row MSP DisplayPort RGBA PNG font sheet.

    With ``pages=4``:
    - ``cell_w=24, cell_h=36`` -> ``96 x 9216 px`` (`font_*_hd.png`)
    - ``cell_w=36, cell_h=54`` -> ``144 x 13824 px`` (`font_*.png`)
    """
    palette = tuple(page_colors) if page_colors else (
        (255, 255, 255),
        PAGE1_OK_GREEN,
        PAGE2_WARN_AMBER,
        PAGE3_CRIT_RED,
    )
    num_pages = len(palette)
    sheet_w = cell_w * num_pages
    sheet_h = cell_h * HALO_FONT_SLOTS
    rgba = bytearray(sheet_w * sheet_h * 4)

    pad_x = 2 if cell_w <= 24 else 3
    pad_y = 3 if cell_h <= 36 else 4
    inner_w = cell_w - 2 * pad_x
    inner_h = cell_h - 2 * pad_y
    outline_r = 1 if cell_w <= 24 else 2

    ref_heights = [glyphs[cp][1] for cp in (72, 48, 65) if cp in glyphs and glyphs[cp][1] > 0]
    ref_h = max(ref_heights) if ref_heights else max(1, inner_h)
    base_scale = inner_h / float(ref_h)
    baseline_y = cell_h - pad_y - max(2, cell_h // 9)
    ol_r, ol_g, ol_b = outline_rgb

    def _stamp_slot(slot: int, alpha_grid: bytearray | bytes) -> None:
        active = _compute_tile_masks(alpha_grid, cell_w, cell_h, outline_r)
        if not active:
            return
        tile_y0 = slot * cell_h
        denom = cell_w * 10000
        for packed_xy, a_fg, a_out in active:
            ty, tx = divmod(packed_xy, denom)
            row_base = (tile_y0 + ty) * sheet_w * 4
            if a_fg >= 220:
                for p_idx, (fg_r, fg_g, fg_b) in enumerate(palette):
                    off = row_base + (p_idx * cell_w + tx) * 4
                    rgba[off] = fg_r
                    rgba[off + 1] = fg_g
                    rgba[off + 2] = fg_b
                    rgba[off + 3] = 255
            elif a_fg > 0:
                w_fg = a_fg / 255.0
                w_ol = 1.0 - w_fg
                a_tot = a_fg if a_fg >= a_out else a_out
                for p_idx, (fg_r, fg_g, fg_b) in enumerate(palette):
                    off = row_base + (p_idx * cell_w + tx) * 4
                    rgba[off] = int(round(fg_r * w_fg + ol_r * w_ol))
                    rgba[off + 1] = int(round(fg_g * w_fg + ol_g * w_ol))
                    rgba[off + 2] = int(round(fg_b * w_fg + ol_b * w_ol))
                    rgba[off + 3] = a_tot
            else:
                for p_idx in range(num_pages):
                    off = row_base + (p_idx * cell_w + tx) * 4
                    rgba[off] = ol_r
                    rgba[off + 1] = ol_g
                    rgba[off + 2] = ol_b
                    rgba[off + 3] = a_out

    # 1) Printable ASCII glyphs (33..126)
    for cp in range(33, 127):
        g = glyphs.get(cp)
        if not g:
            continue
        gw, gh, _gx, gy, nibs = g
        if gw == 0 or gh == 0 or not nibs:
            continue
        scale = min(base_scale, inner_w / float(gw), inner_h / float(gh))
        dw = max(1, min(inner_w, int(round(gw * scale))))
        dh = max(1, min(inner_h, int(round(gh * scale))))
        ox = (cell_w - dw) // 2
        oy = int(round(baseline_y + gy * scale))
        oy = max(pad_y, min(cell_h - pad_y - dh, oy))

        alpha_grid = bytearray(cell_w * cell_h)
        sx_ratio = gw / float(dw)
        sy_ratio = gh / float(dh)
        for dy in range(dh):
            sy_f = (dy + 0.5) * sy_ratio - 0.5
            sy0 = max(0, min(gh - 1, int(sy_f)))
            sy1 = min(gh - 1, sy0 + 1)
            fy = max(0.0, min(1.0, sy_f - sy0))
            r0 = sy0 * gw
            r1 = sy1 * gw
            dst_r = (oy + dy) * cell_w
            for dx in range(dw):
                sx_f = (dx + 0.5) * sx_ratio - 0.5
                sx0 = max(0, min(gw - 1, int(sx_f)))
                sx1 = min(gw - 1, sx0 + 1)
                fx = max(0.0, min(1.0, sx_f - sx0))
                v00 = nibs[r0 + sx0]
                v10 = nibs[r0 + sx1]
                v01 = nibs[r1 + sx0]
                v11 = nibs[r1 + sx1]
                val = (
                    (v00 * (1.0 - fx) + v10 * fx) * (1.0 - fy)
                    + (v01 * (1.0 - fx) + v11 * fx) * fy
                )
                a = int(round(val * 17.0))
                alpha_grid[dst_r + ox + dx] = 255 if a > 255 else a
        _stamp_slot(cp, alpha_grid)

    # 2) Non-ASCII HUD Icon Slots (RSSI, Voltage Bolt, Skull Warning, Crosshair, Battery Bars, Clock)
    for slot, icon_grid in _build_hud_icon_grids(cell_w, cell_h, pad_x, pad_y).items():
        _stamp_slot(slot, icon_grid)

    return encode_rgba_png(sheet_w, sheet_h, rgba)


def export_n3font_to_4page_pngs(
    n3font_bytes: bytes,
    *,
    fg_color: str = "#FFFFFF",
) -> tuple[bytes, bytes]:
    """Compile a validated `.n3font` binary into `(png_hd_96x9216, png_sd_144x13824)` 4-page PNGs."""
    page0 = _hex_to_rgb(fg_color)
    palette = (page0, PAGE1_OK_GREEN, PAGE2_WARN_AMBER, PAGE3_CRIT_RED)
    g_hd = _parse_n3fn_tier(n3font_bytes, 0)
    g_sd = _parse_n3fn_tier(n3font_bytes, 1)
    png_hd = render_4page_msp_sheet(g_hd, 24, 36, page_colors=palette)
    png_sd = render_4page_msp_sheet(g_sd, 36, 54, page_colors=palette)
    return png_hd, png_sd


def export_builtin_font_to_4page_pngs(
    style_id: str,
    *,
    fg_color: str = "#FFFFFF",
) -> tuple[bytes, bytes]:
    """Compile one of BrightDJI's 30 built-in fonts into `(png_hd_96x9216, png_sd_144x13824)`."""
    pack = compile_builtin_font(style_id)
    if pack is None:
        pack = compile_builtin_font("cyber_mono")
        assert pack is not None
    return export_n3font_to_4page_pngs(pack.data, fg_color=fg_color)


def resolve_fc_stack_filenames(fc_stack: str, *, include_sd: bool = True) -> list[tuple[str, bool]]:
    """Return list of ``(filename, is_hd)`` for a chosen flight-controller stack (`btfl`, `all`, ...)."""
    key = (fc_stack or "btfl").strip().lower()
    stacks = ("btfl", "inav", "ardu", "ultr", "quic") if key == "all" else (
        (key,) if key in FC_STACK_PREFIXES else ("btfl",)
    )
    files: list[tuple[str, bool]] = []
    for st in stacks:
        hd_name, sd_name = FC_STACK_PREFIXES[st]
        files.append((hd_name, True))
        if include_sd:
            files.append((sd_name, False))
    return files


def export_wtfos_v2_font_files(
    dest_dir: Path,
    *,
    style_id: str = "monolith_rune",
    custom_n3font: bytes | None = None,
    fg_color: str = "#FFFFFF",
    fc_stack: str = "btfl",
    include_sd: bool = True,
) -> list[Path]:
    """Write WTFOS `msp-osd` v0.12+ 4-page PNG font files (`font_btfl_hd.png`, ...) to ``dest_dir``."""
    if custom_n3font is not None:
        png_hd, png_sd = export_n3font_to_4page_pngs(custom_n3font, fg_color=fg_color)
    else:
        png_hd, png_sd = export_builtin_font_to_4page_pngs(style_id, fg_color=fg_color)

    dest_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for fname, is_hd in resolve_fc_stack_filenames(fc_stack, include_sd=include_sd):
        out_p = dest_dir / fname
        out_p.write_bytes(png_hd if is_hd else png_sd)
        written.append(out_p)
    return written


def list_non_default_builtin_fonts() -> list[tuple[str, str]]:
    """Return all 30 non-default built-in BrightDJI font ``(style_id, label)`` pairs."""
    return [(fid, lbl) for fid, lbl in BUILTIN_FONT_STYLES if fid != "default"]
