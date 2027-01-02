# SPDX-License-Identifier: GPL-3.0-or-later
"""Unified 100 % brick-safe BrightDJI Multi-Goggles Hub (`Goggles 2 & Integra · Goggles V2 · Goggles 3`).

Combines all non-N3 DJI goggles workflows in one clean, auto-detecting workspace:
1. Universal USB + ADB Multi-Goggles Auto-Detector (auto-switches to the connected headset!)
2. DJI Goggles 2 (`e3t_zv900`) & Goggles Integra (`e3t_zv901`) — HaloOS latency live-patch, 30 fonts, Fast-USB
3. DJI FPV Goggles V2 (`wm150_gls`) — WTFOS `msp-osd` v0.12+ 4-Page Color PNG fonts (`96x9216` & `144x13824`),
   FC-stack selector (Betaflight 4.5+, INAV, ArduPilot, Kiss, Quicksilver), DVR-OSD toggle & SD export
4. DJI Goggles 3 (`e3t_zv902`) — Firmware gate (`01.00.1400 / 1500 / 1600`), RAM-only DUML Session-ADB
   (OpenDJI MIT), Second-Sight SD-OS detection & 30-font pack sync/export
"""

from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import filedialog
from typing import Callable

from ..config import StreamConfig
from ..custom_osd import BUILTIN_FONT_STYLES, CompiledFontPack, compile_custom_font_file
from ..flow import Model
from ..goggles_3 import Goggles3Info, export_goggles3_sd_pack
from ..goggles_detect import DetectedGoggle
from ..goggles_v2 import GogglesV2Info, export_v2_sd_card_pack
from ..integra import (
    IntegraInfo,
    export_halo_fonts_to_folder,
    export_n3font_to_halo_pngs,
    halo_font_folder_name,
)
from ..i18n import tr
from ..multi_fonts import FC_STACK_CHOICES
from ..startup_sound import (
    PRESET_BY_KEY,
    SOUND_PRESETS,
    StartupSoundConfig,
    bundled_boot_logo_path,
    bundled_custom_bg_path,
    load_startup_sound_config,
    preview_sound_on_pc,
    save_startup_sound_config,
)
from .pages import GAP, Act, Page, stack
from .theme import AMBER, BLUE, CARD, FG, LINE, OK, SOFT, SUB, Theme
from .widgets import Box, Button, Choice, Select, Text, frame, separator, small_button

FONT_COLOR_CHOICES: tuple[tuple[str, str], ...] = (
    ("#FFFFFF", "Weiß (#FFFFFF · Standard)"),
    ("#38BDF8", "Fighter Cyan (#38BDF8)"),
    ("#34D399", "HUD Emerald Grün (#34D399)"),
    ("#FBBF24", "Tactical Amber (#FBBF24)"),
    ("#F472B6", "Neon Magenta (#F472B6)"),
)


class IntegraPage(Page):
    """BrightDJI Multi-Goggles Control Center (`Goggles 2 & Integra · Goggles V2 · Goggles 3`)."""

    name = "Brillen"

    def __init__(
        self,
        parent: tk.Misc,
        theme: Theme,
        act: Act,
        *,
        on_scan: Callable[[], None],
        on_apply_latency: Callable[[int], None],
        on_restore_latency: Callable[[], None],
        on_sync_font: Callable[[str, bytes | None, str], None],
        on_sync_all_fonts: Callable[[str], None],
        on_set_fastusb: Callable[[bool], None],
        on_open_releases: Callable[[], None],
        on_log: Callable[[str], None],
        on_v2_sync_font: Callable[[str, bytes | None, str, str, str], None] | None = None,
        on_v2_set_dvr: Callable[[bool], None] | None = None,
        on_v2_toggle_rmvt: Callable[[bool], None] | None = None,
        on_g2_toggle_pc_stream: Callable[[bool, int], None] | None = None,
        on_g3_enable_adb: Callable[[], None] | None = None,
        on_g3_sync_font: Callable[[str, bytes | None, str], None] | None = None,
        on_sound_test_goggles: Callable[[StartupSoundConfig], None] | None = None,
        on_sound_install_goggles: Callable[[StartupSoundConfig], None] | None = None,
        on_sound_restore_goggles: Callable[[], None] | None = None,
        on_logo_install_goggles: Callable[[Path | None], None] | None = None,
        on_logo_restore_goggles: Callable[[], None] | None = None,
        on_check_ecosystem: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent, theme, act)
        self._on_scan = on_scan
        self._on_apply_latency = on_apply_latency
        self._on_restore_latency = on_restore_latency
        self._on_sync_font = on_sync_font
        self._on_sync_all_fonts = on_sync_all_fonts
        self._on_set_fastusb = on_set_fastusb
        self._on_open_releases = on_open_releases
        self._on_log = on_log
        self._on_v2_sync_font = on_v2_sync_font
        self._on_v2_set_dvr = on_v2_set_dvr
        self._on_v2_toggle_rmvt = on_v2_toggle_rmvt
        self._on_g2_toggle_pc_stream = on_g2_toggle_pc_stream
        self._on_g3_enable_adb = on_g3_enable_adb
        self._on_g3_sync_font = on_g3_sync_font
        self._on_sound_test_goggles = on_sound_test_goggles
        self._on_sound_install_goggles = on_sound_install_goggles
        self._on_sound_restore_goggles = on_sound_restore_goggles
        self._on_logo_install_goggles = on_logo_install_goggles
        self._on_logo_restore_goggles = on_logo_restore_goggles
        self._on_check_ecosystem = on_check_ecosystem

        self._mode = "sound"  # Default uncluttered Design & Sound studio ("sound" | "halo" | "v2" | "g3")
        self._sound_cfg = load_startup_sound_config()
        saved_bg = Path(self._sound_cfg.custom_bg_path) if self._sound_cfg.custom_bg_path else None
        self._custom_bg_preview_path: Path = (
            saved_bg if (saved_bg is not None and saved_bg.is_file()) else bundled_custom_bg_path()
        )
        self._preview_refs: list[tk.PhotoImage] = []
        self._g2_fps = 100
        self._selected_buffers = 2
        self._selected_font = "monolith_rune"
        self._selected_color = "#FFFFFF"
        self._v2_fc_stack = "btfl"
        self._v2_target_loc = "blackbox"
        self._custom_font_pack: CompiledFontPack | None = None
        self._custom_font_name = ""
        self._select_widgets: list[Select] = []
        self._color_widgets: list[Select] = []

        px = theme.px

        # =====================================================================
        # TOP CARD: Universal Multi-Goggles Auto-Detector & Headset Selector
        # =====================================================================
        self.status_card, st_in = self._panel()
        top = frame(st_in)
        top.pack(fill="x")
        words = frame(top)
        words.pack(side="left", fill="x", expand=True)
        self._hub_title = Text(words, tr("hub.title"), theme.title)
        self._hub_title.pack(anchor="w")
        self._hub_sub = Text(words, tr("hub.sub"), theme.small, fg=SUB, wrap=True)
        self._hub_sub.pack(anchor="w", fill="x", pady=(px(4), 0))
        self.scan_btn = Button(top, theme, tr("hub.scan"), self._scan_clicked, kind="white")
        self.scan_btn.pack(side="right", padx=(px(12), 0))

        self._status_lbl = Text(
            st_in,
            tr("hub.ready"),
            theme.label_bold,
            fg=SUB,
            wrap=True,
        )
        self._status_lbl.pack(anchor="w", fill="x", pady=(px(10), px(4)))

        self._safety_lbl = Text(
            st_in,
            "✓ " + tr("top.safe_badge"),
            theme.small,
            fg=OK,
            wrap=True,
        )
        self._safety_lbl.pack(anchor="w", fill="x", pady=(0, px(10)))

        self._area_row = self._line(st_in, tr("hub.area"), 96)
        self.mode_choice = Choice(
            self._area_row,
            theme,
            [
                ("sound", tr("hub.tab.sound"), tr("hub.tab.sound_sub")),
                ("halo", tr("hub.tab.halo"), tr("hub.tab.halo_sub")),
                ("v2", tr("hub.tab.v2"), tr("hub.tab.v2_sub")),
                ("g3", tr("hub.tab.g3"), tr("hub.tab.g3_sub")),
            ],
            self._pick_mode,
            height=48,
        )
        self.mode_choice.pack(side="left", fill="x", expand=True)
        self.mode_choice.choose("sound")

        # =====================================================================
        # MODE 1: DJI Goggles 2 & Goggles Integra (HaloOS)
        # =====================================================================
        self.latency_card, l_in = self._panel()
        Text(l_in, "Goggles 2 & Integra — Analog-Latenz Live-Patch (HaloOS)", theme.bold).pack(anchor="w")
        Text(
            l_in,
            "Reduziert die OMX-Display-Pufferkette in /blackbox/halo/halo_analog.sh (Standard: 4 → 2 oder 3 Buffer, "
            "spart bis zu ~16–32 ms Anzeigelatenz). Mit .bn3.bak-Backup, sh -n Syntax-Check & 1-Klick-Undo.",
            theme.small,
            fg=SUB,
            wrap=True,
        ).pack(anchor="w", fill="x", pady=(px(2), px(10)))

        self.buf_choice = Choice(
            self._line(l_in, "Display-Puffer", 112),
            theme,
            [
                ("2", "2 Buffer (Race)", "Max. Low-Latency"),
                ("3", "3 Buffer (Safe)", "Balanced"),
                ("4", "4 Buffer (Stock)", "HaloOS Standard"),
            ],
            self._pick_buffers,
            height=46,
        )
        self.buf_choice.pack(side="left", fill="x", expand=True)
        self.buf_choice.choose("2")

        l_btns = frame(l_in)
        l_btns.pack(fill="x", pady=(px(12), 0))
        self.apply_lat_btn = Button(l_btns, theme, "Live-Patch anwenden", self._apply_latency_clicked)
        self.apply_lat_btn.pack(side="left", padx=(0, px(8)))
        self.restore_lat_btn = small_button(
            l_btns, theme, "Original wiederherstellen (Undo)", self._restore_latency_clicked
        )
        self.restore_lat_btn.pack(side="left")

        self._lat_lbl = Text(
            l_in,
            "Nach dem Anwenden Analog im HaloOS-Menü einmal aus- und wieder einschalten.",
            theme.small,
            fg=SUB,
            wrap=True,
        )
        self._lat_lbl.pack(anchor="w", fill="x", pady=(px(8), 0))

        self.fonts_card, fn_in = self._panel()
        Text(fn_in, "30 BrightDJI Custom-Fonts → Goggles 2 & Integra (/blackbox/halo/fonts/)", theme.bold).pack(
            anchor="w"
        )
        Text(
            fn_in,
            "Exportiert alle 30 BrightDJI-Fonts (inkl. #29 Monolith Alien Rune) oder eigene .ttf/.otf/.mcm-Dateien "
            "als native HaloOS HD-OSD-Sheets (font_24x36.png & font_36x54.png) auf Goggles 2 oder Integra.",
            theme.small,
            fg=SUB,
            wrap=True,
        ).pack(anchor="w", fill="x", pady=(px(2), px(8)))

        self._build_font_selector_rows(fn_in)

        fn_btns = frame(fn_in)
        fn_btns.pack(fill="x", pady=(px(12), 0))
        Button(fn_btns, theme, "Font → G2 / Integra", self._sync_one_clicked).pack(side="left", padx=(0, px(8)))
        small_button(fn_btns, theme, "Alle 30 Fonts → Brille", self._sync_all_clicked).pack(
            side="left", padx=(0, px(8))
        )
        small_button(fn_btns, theme, "Für SD exportieren…", self._export_local_clicked).pack(side="left")

        self._font_lbl = Text(
            fn_in,
            "Danach in der Brille unter HaloOS › OSD › Font den gewünschten 'bf_bn3_…' Font auswählen.",
            theme.small,
            fg=SUB,
            wrap=True,
        )
        self._font_lbl.pack(anchor="w", fill="x", pady=(px(8), 0))

        self.stream_card, s_in = self._panel()
        Text(s_in, "Goggles 2 & Integra — Handy-Live-Stream & Zuschauer-WLAN", theme.bold).pack(anchor="w")
        Text(
            s_in,
            "Live-Bild am Android-Handy + :8080 WLAN-Hotspot für iPhone Safari / Freunde (funktioniert über "
            "HaloOS UVC, HaloOS Fast-USB H.264 und Stock USB-Accessory).",
            theme.small,
            fg=SUB,
            wrap=True,
        ).pack(anchor="w", fill="x", pady=(px(2), px(10)))

        guide = Box(s_in, theme, bg=SOFT, outside=CARD, radius=14)
        guide.pack(fill="x")
        g_in = frame(guide)
        g_in.pack(fill="x", padx=px(16), pady=px(12))
        Text(
            g_in,
            "1. 'OpenN3Field-Android.apk' auf dem Android-Handy installieren & Brille per USB-C anstecken.\n"
            "2. Für Freunde (iPhone Safari / Laptop): WLAN-Hotspot am Handy an → http://<ip>:8080 öffnen.",
            theme.small,
            fg=SUB,
            wrap=True,
        ).pack(anchor="w", fill="x")

        separator(s_in, theme).pack(fill="x", pady=(px(12), px(8)))
        s_btns = frame(s_in)
        s_btns.pack(fill="x")
        small_button(s_btns, theme, "HaloOS Fast-USB Video AN", lambda: self._fastusb_clicked(True)).pack(
            side="left", padx=(0, px(8))
        )
        small_button(s_btns, theme, "Standard UVC", lambda: self._fastusb_clicked(False)).pack(
            side="left", padx=(0, px(8))
        )
        small_button(s_btns, theme, "Android APK (GitHub)", self._on_open_releases).pack(side="left")

        self._stream_lbl = Text(
            s_in,
            "Im Standard-Modus (uvc,adb) oder auf Stock-Firmware (LogicLink) startet der Handy-Stream sofort.",
            theme.small,
            fg=SUB,
            wrap=True,
        )
        self._stream_lbl.pack(anchor="w", fill="x", pady=(px(8), 0))

        self.g2_pc_card, g2p_in = self._panel()
        Text(g2p_in, "PC → Goggles 2 & Integra — 100 fps Simulator-Stream (100 % Stock-FW, ohne Root!)", theme.bold).pack(
            anchor="w"
        )
        Text(
            g2p_in,
            "Streamt deinen PC-Bildschirm / FPV-Simulator (Liftoff, Uncrashed, Velocidrone) mit ~12 ms Latenz "
            "über USB direkt in ungerootete Stock-Brillen! Einfach in der Brille 'Mehr › DJI Virtual Flight' öffnen.",
            theme.small,
            fg=SUB,
            wrap=True,
        ).pack(anchor="w", fill="x", pady=(px(2), px(10)))

        self.g2_fps_choice = Choice(
            self._line(g2p_in, "Bildrate", 112),
            theme,
            [
                ("100", "100 fps (Race)", "~12 ms · Max Smooth"),
                ("60", "60 fps (Eco)", "Niedrigere GPU-Last"),
            ],
            self._pick_g2_fps,
            height=44,
        )
        self.g2_fps_choice.pack(side="left", fill="x", expand=True)
        self.g2_fps_choice.choose("100")

        g2p_btns = frame(g2p_in)
        g2p_btns.pack(fill="x", pady=(px(12), 0))
        Button(g2p_btns, theme, "100 fps PC-Stream starten", lambda: self._g2_pc_clicked(True)).pack(
            side="left", padx=(0, px(8))
        )
        small_button(g2p_btns, theme, "Stream stoppen", lambda: self._g2_pc_clicked(False)).pack(side="left")

        self._g2_pc_lbl = Text(
            g2p_in,
            "Unterstützt NVENC, AMD AMF, Intel Quick Sync & CPU (goggles-bridge GPL-3.0 Pipeline).",
            theme.small,
            fg=SUB,
            wrap=True,
        )
        self._g2_pc_lbl.pack(anchor="w", fill="x", pady=(px(8), 0))

        # =====================================================================
        # MODE 2: DJI FPV Goggles V2 (`wm150_gls` · WTFOS + `msp-osd` v0.12+)
        # =====================================================================
        self.v2_fonts_card, v2f_in = self._panel()
        Text(v2f_in, "DJI FPV Goggles V2 — 4-Page Color OSD Fonts (WTFOS msp-osd v0.12+)", theme.bold).pack(anchor="w")
        Text(
            v2f_in,
            "Kompiliert alle 30 BrightDJI-Fonts als echte 4-Seiten-Farb-PNGs (96×9216 HD & 144×13824 SD: "
            "Seite 0 = Wunschfarbe, Seite 1 = Grün, Seite 2 = Amber-Warnung, Seite 3 = Rot-Kritisch + Blitz/Skull-Icons) "
            "für Betaflight 4.5+ ('set displayport_msp_fonts = 0,1,2,3'), INAV, ArduPilot, Kiss & Quicksilver.",
            theme.small,
            fg=SUB,
            wrap=True,
        ).pack(anchor="w", fill="x", pady=(px(2), px(8)))

        self._build_font_selector_rows(v2f_in)

        fc_row = self._line(v2f_in, "FC-System", 112)
        self.v2_fc_select = Select(fc_row, theme, self._pick_v2_fc)
        self.v2_fc_select.pack(side="left", fill="x", expand=True)
        self.v2_fc_select.show(list(FC_STACK_CHOICES), self._v2_fc_stack)

        self.v2_loc_choice = Choice(
            self._line(v2f_in, "Ziel auf V2", 112),
            theme,
            [
                ("blackbox", "/blackbox (Persistent)", "Bleibt ohne SD erhalten"),
                ("sdcard", "/storage/sdcard0", "microSD Priorität #1"),
            ],
            self._pick_v2_loc,
            height=44,
        )
        self.v2_loc_choice.pack(side="left", fill="x", expand=True)
        self.v2_loc_choice.choose("blackbox")

        v2f_btns = frame(v2f_in)
        v2f_btns.pack(fill="x", pady=(px(12), 0))
        Button(v2f_btns, theme, "4-Page Font → Goggles V2", self._v2_sync_clicked).pack(side="left", padx=(0, px(8)))
        small_button(v2f_btns, theme, "Für V2 microSD exportieren…", self._v2_export_sd_clicked).pack(
            side="left", padx=(0, px(8))
        )
        small_button(v2f_btns, theme, "BF 4.5 CLI kopieren", self._copy_bf45_cli).pack(side="left")

        self._v2_font_lbl = Text(
            v2f_in,
            "Tipp: In Betaflight 4.5+ 'set displayport_msp_fonts = 0,1,2,3' aktivieren für automatische Warnfarben!",
            theme.small,
            fg=SUB,
            wrap=True,
        )
        self._v2_font_lbl.pack(anchor="w", fill="x", pady=(px(8), 0))

        self.v2_tweaks_card, v2t_in = self._panel()
        Text(v2t_in, "Goggles V2 — WTFOS msp-osd DVR & Diagnose", theme.bold).pack(anchor="w")
        Text(
            v2t_in,
            "Schaltet die .osd-DVR-Aufzeichnung von msp-osd sicher in /blackbox/wtfos/opt/etc/msp-osd/config.json um "
            "(mit .bn3.bak-Backup) und prüft O3/Vista-Bind-Fix sowie RAM-only (/tmp) 5,8 GHz Analog-SDR.",
            theme.small,
            fg=SUB,
            wrap=True,
        ).pack(anchor="w", fill="x", pady=(px(2), px(10)))

        v2t_btns = frame(v2t_in)
        v2t_btns.pack(fill="x")
        Button(v2t_btns, theme, "Live-Bild am PC (RMVT)", lambda: self._v2_rmvt_clicked(True)).pack(
            side="left", padx=(0, px(8))
        )
        small_button(v2t_btns, theme, "Live-Bild stoppen", lambda: self._v2_rmvt_clicked(False)).pack(
            side="left", padx=(0, px(8))
        )
        small_button(v2t_btns, theme, "DVR-OSD AN", lambda: self._v2_dvr_clicked(True)).pack(
            side="left", padx=(0, px(8))
        )
        small_button(v2t_btns, theme, "DVR-OSD AUS", lambda: self._v2_dvr_clicked(False)).pack(side="left")

        self._v2_tweak_lbl = Text(
            v2t_in,
            "Null /system- oder /vendor-Writes — arbeitet ausschließlich in /blackbox und /storage/sdcard0.",
            theme.small,
            fg=SUB,
            wrap=True,
        )
        self._v2_tweak_lbl.pack(anchor="w", fill="x", pady=(px(8), 0))

        # =====================================================================
        # MODE 3: DJI Goggles 3 (`e3t_zv902` · OpenDJI / Second-Sight)
        # =====================================================================
        self.g3_adb_card, g3a_in = self._panel()
        Text(g3a_in, "DJI Goggles 3 (e3t_zv902) — Firmware-Gate & DUML Session-ADB", theme.bold).pack(anchor="w")
        Text(
            g3a_in,
            "Prüft Firmware & Umgebung deiner Goggles 3 (01.00.1400 / 01.00.1500 Second-Sight SD-OS / 01.00.1600 "
            "OpenDJI & Second-Sight). Der DUML Session-ADB-Schalter aktiviert Root-ADB rein flüchtig im RAM "
            "(0 eMMC-Writes, nach Neustart wieder 100 % Stock!).",
            theme.small,
            fg=SUB,
            wrap=True,
        ).pack(anchor="w", fill="x", pady=(px(2), px(10)))

        g3a_btns = frame(g3a_in)
        g3a_btns.pack(fill="x")
        Button(g3a_btns, theme, "DUML Session-ADB aktivieren (RAM)", self._g3_adb_clicked).pack(
            side="left", padx=(0, px(8))
        )
        small_button(g3a_btns, theme, "Goggles 3 Status prüfen", self._scan_clicked).pack(side="left")

        self._g3_adb_lbl = Text(
            g3a_in,
            "Unterstützte Firmwares: 01.00.1400, 01.00.1500 (Build 35808) & 01.00.1600 (Build 38460). Neuere Firmwares bleiben automatisch Fail-Closed Read-Only.",
            theme.small,
            fg=SUB,
            wrap=True,
        )
        self._g3_adb_lbl.pack(anchor="w", fill="x", pady=(px(8), 0))

        self.g3_fonts_card, g3f_in = self._panel()
        Text(g3f_in, "30 BrightDJI Custom-Fonts → DJI Goggles 3 (Second-Sight / OpenDJI)", theme.bold).pack(anchor="w")
        Text(
            g3f_in,
            "Erstellt das komplette Goggles-3-Font-Paket (24×36, 36×54, 4-Page 96×9216 & .n3font) ohne /vendor-Schreibzugriff "
            "für Second-Sight SD-OS (/blackbox/halo/fonts) oder /data/local/tmp/brightdji/fonts.",
            theme.small,
            fg=SUB,
            wrap=True,
        ).pack(anchor="w", fill="x", pady=(px(2), px(8)))

        self._build_font_selector_rows(g3f_in)

        g3f_btns = frame(g3f_in)
        g3f_btns.pack(fill="x", pady=(px(12), 0))
        Button(g3f_btns, theme, "Font-Paket → Goggles 3", self._g3_sync_clicked).pack(side="left", padx=(0, px(8)))
        small_button(g3f_btns, theme, "Für G3 SD exportieren…", self._g3_export_sd_clicked).pack(side="left")

        self._g3_font_lbl = Text(
            g3f_in,
            "Kein Schreibzugriff auf den internen eMMC (/system oder /vendor).",
            theme.small,
            fg=SUB,
            wrap=True,
        )
        self._g3_font_lbl.pack(anchor="w", fill="x", pady=(px(8), 0))

        # =====================================================================
        # MODE 4: Uncluttered Design 4 v2 — Visual Previews, Startup Sound & Radar
        # =====================================================================
        self.visuals_card, vis_in = self._panel()
        self._vis_title = Text(vis_in, tr("vis.title"), theme.bold)
        self._vis_title.pack(anchor="w")
        self._vis_sub = Text(vis_in, tr("vis.sub"), theme.small, fg=SUB, wrap=True)
        self._vis_sub.pack(anchor="w", fill="x", pady=(px(4), px(12)))

        # Side-by-side real image preview cards (Startbild BRIGHT + Custom BG BrightPV / user photo)
        prev_row = frame(vis_in)
        prev_row.pack(fill="x", pady=(0, px(14)))
        prev_row.grid_columnconfigure(0, weight=1, uniform="vis")
        prev_row.grid_columnconfigure(1, weight=1, uniform="vis")

        slot1_box = Box(prev_row, theme, bg=SOFT, outside=CARD, radius=10)
        slot1_box.grid(row=0, column=0, sticky="nsew", padx=(0, px(8)))
        s1_in = frame(slot1_box)
        s1_in.pack(fill="both", expand=True, padx=px(12), pady=px(10))
        self._slot1_lbl = Text(s1_in, tr("vis.slot1"), theme.label_bold)
        self._slot1_lbl.pack(anchor="w", pady=(0, px(6)))
        self._start_img_lbl = tk.Label(s1_in, bg="#050507", bd=0, highlightthickness=1, highlightbackground=LINE)
        self._start_img_lbl.pack(fill="x")

        slot2_box = Box(prev_row, theme, bg=SOFT, outside=CARD, radius=10)
        slot2_box.grid(row=0, column=1, sticky="nsew", padx=(px(8), 0))
        s2_in = frame(slot2_box)
        s2_in.pack(fill="both", expand=True, padx=px(12), pady=px(10))
        self._slot2_lbl = Text(s2_in, tr("vis.slot2"), theme.label_bold)
        self._slot2_lbl.pack(anchor="w", pady=(0, px(6)))
        self._bg_img_lbl = tk.Label(
            s2_in,
            bg="#050507",
            bd=0,
            cursor="hand2",
            highlightthickness=1,
            highlightbackground=LINE,
        )
        self._bg_img_lbl.pack(fill="x")
        self._bg_img_lbl.bind("<Button-1>", lambda _e: self._logo_pick_custom_clicked())
        self._refresh_visual_previews()

        logo_btns = frame(vis_in)
        logo_btns.pack(fill="x")
        self._logo_install_btn = Button(logo_btns, theme, tr("vis.btn_install"), self._logo_install_current_clicked)
        self._logo_install_btn.pack(side="left", padx=(0, px(8)))
        self._logo_custom_btn = small_button(logo_btns, theme, tr("vis.btn_custom"), self._logo_pick_custom_clicked)
        self._logo_custom_btn.pack(side="left", padx=(0, px(8)))
        self._logo_default_bg_btn = small_button(
            logo_btns, theme, tr("vis.btn_default_bg"), self._logo_reset_brightpv_clicked
        )
        self._logo_default_bg_btn.pack(side="left", padx=(0, px(8)))
        self._logo_stock_btn = small_button(logo_btns, theme, tr("vis.btn_stock"), self._logo_restore_clicked)
        self._logo_stock_btn.pack(side="left")

        self._logo_feedback_lbl = Text(
            vis_in,
            tr("vis.ready"),
            theme.small,
            fg=SUB,
            wrap=True,
        )
        self._logo_feedback_lbl.pack(anchor="w", fill="x", pady=(px(10), 0))

        self.sound_card, snd_in = self._panel()
        self._snd_title = Text(snd_in, tr("snd.title"), theme.bold)
        self._snd_title.pack(anchor="w")
        self._snd_sub = Text(snd_in, tr("snd.sub"), theme.small, fg=SUB, wrap=True)
        self._snd_sub.pack(anchor="w", fill="x", pady=(px(4), px(10)))

        snd_row = self._line(snd_in, "Start-Sound", 112)
        self.snd_preset_select = Select(snd_row, theme, self._pick_sound_preset)
        self.snd_preset_select.pack(side="left", fill="x", expand=True, padx=(0, px(8)))
        self.snd_preset_select.show(
            [(p.key, p.label) for p in SOUND_PRESETS],
            self._sound_cfg.preset_key if self._sound_cfg.preset_key in PRESET_BY_KEY else "bright_official",
        )
        small_button(snd_row, theme, "Eigene .wav…", self._pick_custom_wav).pack(side="right")

        self._snd_desc_lbl = Text(
            snd_in,
            PRESET_BY_KEY.get(self._sound_cfg.preset_key, SOUND_PRESETS[0]).description,
            theme.small,
            fg=SUB,
            wrap=True,
        )
        self._snd_desc_lbl.pack(anchor="w", fill="x", pady=(px(4), px(8)))

        rtttl_row = self._line(snd_in, "RTTTL / Noten", 112)
        self._rtttl_var = tk.StringVar(value=self._sound_cfg.custom_rtttl)
        self._rtttl_entry = tk.Entry(
            rtttl_row,
            textvariable=self._rtttl_var,
            bg=SOFT,
            fg=FG,
            insertbackground=FG,
            relief="flat",
            highlightthickness=1,
            highlightbackground=LINE,
            highlightcolor=BLUE,
            font=theme.mono,
        )
        self._rtttl_entry.pack(side="left", fill="x", expand=True, ipady=px(5))

        self.snd_vol_choice = Choice(
            self._line(snd_in, "Intensität", 112),
            theme,
            [
                ("30", "Leise (30%)", "Nacht / Indoor"),
                ("65", "Normal (65%)", "Ausgewogen"),
                ("95", "Maximal (95%)", "Flugfeld / Race"),
            ],
            self._pick_sound_vol,
            height=44,
        )
        self.snd_vol_choice.pack(side="left", fill="x", expand=True)
        vol_key = "30" if self._sound_cfg.volume_pct <= 40 else ("95" if self._sound_cfg.volume_pct >= 85 else "65")
        self.snd_vol_choice.choose(vol_key)

        snd_btns = frame(snd_in)
        snd_btns.pack(fill="x", pady=(px(14), 0))
        self._snd_pc_btn = Button(snd_btns, theme, tr("snd.btn_pc"), lambda: self._sound_preview_pc_clicked(False), kind="white")
        self._snd_pc_btn.pack(side="left", padx=(0, px(8)))
        self._snd_piezo_btn = small_button(snd_btns, theme, tr("snd.btn_piezo"), lambda: self._sound_preview_pc_clicked(True))
        self._snd_piezo_btn.pack(side="left", padx=(0, px(8)))
        self._snd_live_btn = small_button(snd_btns, theme, tr("snd.btn_live"), self._sound_test_goggles_clicked)
        self._snd_live_btn.pack(side="left", padx=(0, px(8)))
        self._snd_save_btn = Button(snd_btns, theme, tr("snd.btn_save"), self._sound_install_clicked)
        self._snd_save_btn.pack(side="left", padx=(0, px(8)))
        self._snd_stock_btn = small_button(snd_btns, theme, tr("snd.btn_stock"), self._sound_restore_clicked)
        self._snd_stock_btn.pack(side="left")

        wav_info = (
            f"Aktive .wav-Datei: {Path(self._sound_cfg.custom_wav_path).name}"
            if self._sound_cfg.custom_wav_path
            else "100 % Brick-Safe: Beim reinen Akku-Laden im ausgeschalteten Zustand bleibt die Brille automatisch stumm."
        )
        self._snd_feedback_lbl = Text(snd_in, wav_info, theme.small, fg=SUB, wrap=True)
        self._snd_feedback_lbl.pack(anchor="w", fill="x", pady=(px(8), 0))

        self.radar_card, rad_in = self._panel()
        rad_top = frame(rad_in)
        rad_top.pack(fill="x")
        rad_words = frame(rad_top)
        rad_words.pack(side="left", fill="x", expand=True)
        self._radar_title = Text(rad_words, tr("radar.title"), theme.bold)
        self._radar_title.pack(anchor="w")
        self._radar_sub = Text(rad_words, tr("radar.sub"), theme.small, fg=SUB, wrap=True)
        self._radar_sub.pack(anchor="w", fill="x", pady=(px(3), 0))
        self._radar_btn = Button(rad_top, theme, tr("radar.btn"), self._radar_check_clicked, kind="white")
        self._radar_btn.pack(side="right", padx=(px(12), 0))

        self._radar_lbl = Text(
            rad_in,
            "Klicke auf 'Updates prüfen', um alle 21 überwachten Brillen-Repos live gegen unseren Stand abzugleichen.",
            theme.small,
            fg=SUB,
            wrap=True,
        )
        self._radar_lbl.pack(anchor="w", fill="x", pady=(px(10), 0))

    # ----------------------------------------------------------------- Shared Font Selector Builder

    def _build_font_selector_rows(self, container: tk.Widget) -> None:
        px = self.theme.px
        font_row = self._line(container, "Font wählen", 112)
        sel = Select(font_row, self.theme, self._pick_font)
        sel.pack(side="left", fill="x", expand=True, padx=(0, px(8)))
        self._select_widgets.append(sel)
        small_button(font_row, self.theme, "Eigene Datei (.ttf/.otf/.mcm)…", self._load_custom_font).pack(side="right")

        col_row = self._line(container, "Primärfarbe", 112)
        csel = Select(col_row, self.theme, self._pick_color)
        csel.pack(side="left", fill="x", expand=True)
        self._color_widgets.append(csel)
        self._refresh_font_select()

    def _refresh_font_select(self) -> None:
        opts = [(fid, lbl) for fid, lbl in BUILTIN_FONT_STYLES if fid != "default"]
        if self._custom_font_pack is not None and self._custom_font_name:
            opts.append(("__custom__", f"Datei: {self._custom_font_name}"))
        for sel in self._select_widgets:
            sel.show(opts, self._selected_font)
        col_opts = list(FONT_COLOR_CHOICES)
        for csel in self._color_widgets:
            csel.show(col_opts, self._selected_color)

    # ----------------------------------------------------------------- Mode & Option Callbacks

    def _pick_mode(self, mode_key: str) -> None:
        if mode_key in ("halo", "v2", "g3", "sound"):
            self._mode = mode_key
            self._restack()

    def _scan_clicked(self) -> None:
        self._status_lbl.configure(text="Scanne alle angeschlossenen DJI-Brillen über USB & ADB…", fg=SUB)
        self._on_scan()

    def _pick_buffers(self, val: str) -> None:
        self._selected_buffers = int(val)

    def _pick_font(self, style_id: str) -> None:
        self._selected_font = style_id
        self._refresh_font_select()

    def _pick_color(self, hex_col: str) -> None:
        self._selected_color = hex_col
        self._refresh_font_select()

    def _pick_v2_fc(self, fc_key: str) -> None:
        self._v2_fc_stack = fc_key

    def _pick_v2_loc(self, loc_key: str) -> None:
        self._v2_target_loc = loc_key

    def _pick_g2_fps(self, val: str) -> None:
        self._g2_fps = int(val)

    def _g2_pc_clicked(self, start: bool) -> None:
        if self._on_g2_toggle_pc_stream is None:
            return
        self._g2_pc_lbl.configure(
            text="Starte Stock Virtual-Flight USB-Stream…" if start else "Stoppe Stock PC-Stream…",
            fg=SUB,
        )
        self._on_g2_toggle_pc_stream(start, self._g2_fps)

    def _v2_rmvt_clicked(self, start: bool) -> None:
        if self._on_v2_toggle_rmvt is None:
            return
        self._v2_tweak_lbl.configure(
            text="Starte RMVT USB-Bulk Live-Vorschau…" if start else "Stoppe RMVT Live-Vorschau…",
            fg=SUB,
        )
        self._on_v2_toggle_rmvt(start)

    def _current_style_and_bytes(self) -> tuple[str, bytes | None]:
        if self._selected_font == "__custom__" and self._custom_font_pack is not None:
            return Path(self._custom_font_name).stem, self._custom_font_pack.data
        return self._selected_font, None

    def _load_custom_font(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="Eigene Font-Datei wählen (.ttf, .otf, Betaflight .mcm, .n3font)",
            filetypes=[
                ("Alle OSD-Schriften", "*.ttf *.otf *.ttc *.mcm *.n3font"),
                ("TrueType / OpenType", "*.ttf *.otf *.ttc"),
                ("Betaflight / INAV OSD (.mcm)", "*.mcm"),
                ("OpenN3 Font Pack (.n3font)", "*.n3font"),
            ],
        )
        if not path:
            return
        try:
            pack = compile_custom_font_file(path)
        except Exception as exc:
            self.set_font_feedback(f"Font-Fehler: {exc}", ok=False)
            self._on_log(f"Multi-Goggles custom font compile failed ({path}): {exc}")
            return
        self._custom_font_pack = pack
        self._custom_font_name = Path(path).name
        self._selected_font = "__custom__"
        self._refresh_font_select()
        msg = f"Custom Font '{pack.family_name}' bereit für Export."
        self.set_font_feedback(msg, ok=True)
        self.set_v2_font_feedback(msg, ok=True)
        self.set_g3_font_feedback(msg, ok=True)

    # ----------------------------------------------------------------- Goggles 2 & Integra Actions

    def _apply_latency_clicked(self) -> None:
        self._lat_lbl.configure(
            text=f"Wende Live-Patch (bufferCount={self._selected_buffers}) mit Backup & Syntax-Check an…",
            fg=SUB,
        )
        self._on_apply_latency(self._selected_buffers)

    def _restore_latency_clicked(self) -> None:
        self._lat_lbl.configure(text="Stelle Original halo_analog.sh aus Backup wieder her…", fg=SUB)
        self._on_restore_latency()

    def _sync_one_clicked(self) -> None:
        self._font_lbl.configure(text="Konvertiere Font zu HaloOS PNG (24×36 & 36×54) & übertrage…", fg=SUB)
        style, data = self._current_style_and_bytes()
        self._on_sync_font(style, data, self._selected_color)

    def _sync_all_clicked(self) -> None:
        self._font_lbl.configure(text="Konvertiere & übertrage alle 30 Custom Fonts auf G2 / Integra…", fg=SUB)
        self._on_sync_all_fonts(self._selected_color)

    def _export_local_clicked(self) -> None:
        dest = filedialog.askdirectory(
            parent=self,
            title="Zielordner für HaloOS Fonts wählen (z. B. SD-Karte / halo/fonts/)",
        )
        if not dest:
            return
        try:
            dest_p = Path(dest)
            style, data = self._current_style_and_bytes()
            if data is not None:
                folder = dest_p / halo_font_folder_name(style)
                folder.mkdir(parents=True, exist_ok=True)
                p24, p36 = export_n3font_to_halo_pngs(data, fg_color=self._selected_color)
                (folder / "font_24x36.png").write_bytes(p24)
                (folder / "font_36x54.png").write_bytes(p36)
                self.set_font_feedback(f"Custom Font lokal exportiert: {folder}", ok=True)
            else:
                created = export_halo_fonts_to_folder(dest_p, [style], fg_color=self._selected_color)
                self.set_font_feedback(f"HaloOS PNG-Font lokal exportiert: {created[0]}", ok=True)
        except Exception as exc:
            self.set_font_feedback(f"Export-Fehler: {exc}", ok=False)

    def _fastusb_clicked(self, enable: bool) -> None:
        self._stream_lbl.configure(text="Schalte HaloOS USB-Modus um (ca. 2–5 Sekunden)…", fg=SUB)
        self._on_set_fastusb(enable)

    # ----------------------------------------------------------------- FPV Goggles V2 Actions

    def _v2_sync_clicked(self) -> None:
        if self._on_v2_sync_font is None:
            return
        self._v2_font_lbl.configure(
            text="Kompiliere 4-Page Color PNGs (96×9216 & 144×13824) & übertrage auf Goggles V2…",
            fg=SUB,
        )
        style, data = self._current_style_and_bytes()
        self._on_v2_sync_font(style, data, self._selected_color, self._v2_fc_stack, self._v2_target_loc)

    def _v2_export_sd_clicked(self) -> None:
        dest = filedialog.askdirectory(
            parent=self,
            title="Zielordner für Goggles V2 WTFOS Fonts wählen (z. B. microSD Hauptverzeichnis)",
        )
        if not dest:
            return
        try:
            style, data = self._current_style_and_bytes()
            files = export_v2_sd_card_pack(
                Path(dest),
                style_id=style,
                custom_n3font=data,
                fg_color=self._selected_color,
                fc_stack=self._v2_fc_stack,
            )
            self.set_v2_font_feedback(
                f"{len(files)} Dateien für Goggles V2 exportiert nach {dest} (inkl. 4-Page Warnfarben)!",
                ok=True,
            )
        except Exception as exc:
            self.set_v2_font_feedback(f"V2 Export-Fehler: {exc}", ok=False)

    def _copy_bf45_cli(self) -> None:
        cli = "set displayport_msp_fonts = 0,1,2,3\nsave"
        try:
            self.clipboard_clear()
            self.clipboard_append(cli)
            self.set_v2_font_feedback("Kopiert! Im Betaflight-CLI einfügen: set displayport_msp_fonts = 0,1,2,3", ok=True)
        except Exception:
            self.set_v2_font_feedback(cli, ok=True)

    def _v2_dvr_clicked(self, enable: bool) -> None:
        if self._on_v2_set_dvr is None:
            return
        self._v2_tweak_lbl.configure(text="Aktualisiere WTFOS msp-osd config.json (mit Backup)…", fg=SUB)
        self._on_v2_set_dvr(enable)

    # ----------------------------------------------------------------- DJI Goggles 3 Actions

    def _g3_adb_clicked(self) -> None:
        if self._on_g3_enable_adb is None:
            return
        self._g3_adb_lbl.configure(text="Sende OpenDJI DUML Session-ADB Handshake (flüchtig im RAM)…", fg=SUB)
        self._on_g3_enable_adb()

    def _g3_sync_clicked(self) -> None:
        if self._on_g3_sync_font is None:
            return
        self._g3_font_lbl.configure(text="Kompiliere Goggles-3-Font-Paket & übertrage per ADB…", fg=SUB)
        style, data = self._current_style_and_bytes()
        self._on_g3_sync_font(style, data, self._selected_color)

    def _g3_export_sd_clicked(self) -> None:
        dest = filedialog.askdirectory(
            parent=self,
            title="Zielordner für DJI Goggles 3 Font-Paket wählen",
        )
        if not dest:
            return
        try:
            style, data = self._current_style_and_bytes()
            files = export_goggles3_sd_pack(
                Path(dest),
                style_id=style,
                custom_n3font=data,
                fg_color=self._selected_color,
            )
            self.set_g3_font_feedback(f"Goggles 3 Font-Paket ({len(files)} Dateien) exportiert nach {dest}!", ok=True)
        except Exception as exc:
            self.set_g3_font_feedback(f"G3 Export-Fehler: {exc}", ok=False)

    # ----------------------------------------------------------------- Feedback & Auto-Switch Setters

    def show_detected_overview(
        self,
        primary: DetectedGoggle,
        integra_info: IntegraInfo | None = None,
        v2_info: GogglesV2Info | None = None,
        g3_info: Goggles3Info | None = None,
    ) -> None:
        """Update the universal banner and auto-select the matching headset family chip."""
        if integra_info is not None and integra_info.connected:
            self.show_integra_info(integra_info)
            self.mode_choice.choose("halo")
            self._mode = "halo"
        elif v2_info is not None and (v2_info.connected or v2_info.usb_only):
            self._status_lbl.configure(text=v2_info.summary_line, fg=OK if v2_info.connected else AMBER)
            if v2_info.connected:
                bind_txt = "O3/Vista Bind-Fix erkannt" if v2_info.bind_fix_present else "Standard WTFOS Bind"
                fonts_txt = f"{len(v2_info.fonts_found)} Font-PNGs gefunden" if v2_info.fonts_found else "Noch keine Custom-PNGs"
                self._v2_tweak_lbl.configure(text=f"{bind_txt} • {fonts_txt}.", fg=OK)
            self.mode_choice.choose("v2")
            self._mode = "v2"
        elif g3_info is not None and g3_info.connected:
            self._status_lbl.configure(text=g3_info.summary_line, fg=OK)
            tone = OK if g3_info.firmware_tier != "read_only_stock" else AMBER
            self._g3_adb_lbl.configure(text=g3_info.firmware_note, fg=tone)
            self.mode_choice.choose("g3")
            self._mode = "g3"
        elif primary.connected_adb or primary.connected_usb:
            tone = OK if primary.connected_adb else AMBER
            note = primary.summary_line
            if primary.family == "n3" and primary.connected_adb:
                note += " → Nutze für die N3 direkt die Tabs Analog, OSD & Device!"
            self._status_lbl.configure(text=note, fg=tone)
        else:
            self._status_lbl.configure(text=primary.summary_line, fg=FG)
        self._restack()

    def show_integra_info(self, info: IntegraInfo) -> None:
        self._status_lbl.configure(text=info.summary_line, fg=OK if info.connected else FG)
        if info.connected and info.analog_buffer_count in (2, 3, 4):
            self._selected_buffers = info.analog_buffer_count
            self.buf_choice.choose(str(info.analog_buffer_count))
            bak_note = " (Original-Backup .bn3.bak vorhanden)" if info.analog_backup_exists else ""
            self._lat_lbl.configure(
                text=f"Aktuell auf der Brille: bufferCount={info.analog_buffer_count}{bak_note}.",
                fg=OK if info.analog_buffer_count < 4 else SUB,
            )

    def set_latency_feedback(self, msg: str, *, ok: bool = True) -> None:
        self._lat_lbl.configure(text=msg, fg=OK if ok else FG)

    def set_font_feedback(self, msg: str, *, ok: bool = True) -> None:
        self._font_lbl.configure(text=msg, fg=OK if ok else FG)

    def set_stream_feedback(self, msg: str, *, ok: bool = True) -> None:
        self._stream_lbl.configure(text=msg, fg=OK if ok else FG)

    def set_v2_font_feedback(self, msg: str, *, ok: bool = True) -> None:
        self._v2_font_lbl.configure(text=msg, fg=OK if ok else FG)

    def set_v2_tweak_feedback(self, msg: str, *, ok: bool = True) -> None:
        self._v2_tweak_lbl.configure(text=msg, fg=OK if ok else FG)

    def set_g3_adb_feedback(self, msg: str, *, ok: bool = True) -> None:
        self._g3_adb_lbl.configure(text=msg, fg=OK if ok else FG)

    def set_g3_font_feedback(self, msg: str, *, ok: bool = True) -> None:
        self._g3_font_lbl.configure(text=msg, fg=OK if ok else FG)

    def set_g2_pc_feedback(self, msg: str, *, ok: bool = True) -> None:
        self._g2_pc_lbl.configure(text=msg, fg=OK if ok else FG)

    # ----------------------------------------------------------------- Startup Sound & Radar Actions

    def _current_sound_cfg(self) -> StartupSoundConfig:
        self._sound_cfg.custom_rtttl = self._rtttl_var.get().strip()
        save_startup_sound_config(self._sound_cfg)
        return self._sound_cfg

    def _pick_sound_preset(self, preset_key: str) -> None:
        pr = PRESET_BY_KEY.get(preset_key)
        if pr is None:
            return
        self._sound_cfg.preset_key = preset_key
        self._sound_cfg.custom_wav_path = ""
        self._sound_cfg.custom_rtttl = pr.rtttl
        self._rtttl_var.set(pr.rtttl)
        self._snd_desc_lbl.configure(text=pr.description)
        save_startup_sound_config(self._sound_cfg)
        self.set_sound_feedback(f"Preset '{pr.label}' gewählt — klicke auf 'Am PC anhören' für Sofort-Vorschau!", ok=True)

    def _pick_custom_wav(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="Eigene Start-Sound WAV-Datei wählen (max. 6 Sekunden)",
            filetypes=[("WAV Audio", "*.wav"), ("Alle Dateien", "*.*")],
        )
        if not path:
            return
        self._sound_cfg.custom_wav_path = path
        save_startup_sound_config(self._sound_cfg)
        self.set_sound_feedback(
            f"Eigene WAV geladen: {Path(path).name} (wird automatisch auf 48 kHz Stereo + Piezo-Noten konvertiert).",
            ok=True,
        )

    def _pick_sound_vol(self, val: str) -> None:
        self._sound_cfg.volume_pct = int(val)
        save_startup_sound_config(self._sound_cfg)

    def _sound_preview_pc_clicked(self, piezo_sim: bool = False) -> None:
        cfg = self._current_sound_cfg()
        ok, msg = preview_sound_on_pc(cfg, piezo_sim=piezo_sim)
        self.set_sound_feedback(msg, ok=ok)

    def _active_user_bg_path(self) -> Path | None:
        if self._sound_cfg.custom_bg_path:
            p = Path(self._sound_cfg.custom_bg_path)
            if p.is_file():
                return p
        return None

    def _logo_install_current_clicked(self) -> None:
        self._logo_install_clicked(self._active_user_bg_path())

    def _logo_reset_brightpv_clicked(self) -> None:
        self._sound_cfg.custom_bg_path = ""
        save_startup_sound_config(self._sound_cfg)
        self._custom_bg_preview_path = bundled_custom_bg_path()
        self._refresh_visual_previews()
        self._logo_install_clicked(None)

    def _logo_install_clicked(self, custom_path: Path | None) -> None:
        if self._on_logo_install_goggles is None:
            return
        if custom_path is not None:
            self.set_logo_feedback(
                f"Installiere BRIGHT Start-/Screensaver-Logo & konvertiere '{custom_path.name}' auf 1920×1080 Hintergrund…",
                ok=True,
            )
        else:
            self.set_logo_feedback(
                "Installiere BRIGHT Start-/Screensaver-Logo (1920×1080 + 2304×1080) & BrightPV Custom-Hintergrund…",
                ok=True,
            )
        self._on_logo_install_goggles(custom_path)

    def _refresh_visual_previews(self) -> None:
        px = self.theme.px
        tw, th = px(320), px(180)
        self._preview_refs = []
        im1 = self.theme.preview_image(bundled_boot_logo_path(), tw, th)
        if im1 is not None:
            self._preview_refs.append(im1)
            self._start_img_lbl.configure(image=im1, text="")
        else:
            self._start_img_lbl.configure(text="BRIGHT (1920×1080)", fg=FG, height=8)
        im2 = self.theme.preview_image(self._custom_bg_preview_path, tw, th)
        if im2 is not None:
            self._preview_refs.append(im2)
            self._bg_img_lbl.configure(image=im2, text="")
        else:
            self._bg_img_lbl.configure(text="BrightPV (1920×1080)", fg=FG, height=8)

    def apply_language(self) -> None:
        self._hub_title.configure(text=tr("hub.title"))
        self._hub_sub.configure(text=tr("hub.sub"))
        self.scan_btn.update_button(text=tr("hub.scan"))
        self._status_lbl.configure(text=tr("hub.ready"))
        self._safety_lbl.configure(text="✓ " + tr("top.safe_badge"))
        self._area_row._label_widget.configure(text=tr("hub.area"))  # type: ignore[attr-defined]
        self.mode_choice.chips["sound"].update_button(text=tr("hub.tab.sound"), detail=tr("hub.tab.sound_sub"))
        self.mode_choice.chips["halo"].update_button(text=tr("hub.tab.halo"), detail=tr("hub.tab.halo_sub"))
        self.mode_choice.chips["v2"].update_button(text=tr("hub.tab.v2"), detail=tr("hub.tab.v2_sub"))
        self.mode_choice.chips["g3"].update_button(text=tr("hub.tab.g3"), detail=tr("hub.tab.g3_sub"))
        self._vis_title.configure(text=tr("vis.title"))
        self._vis_sub.configure(text=tr("vis.sub"))
        self._slot1_lbl.configure(text=tr("vis.slot1"))
        self._slot2_lbl.configure(text=tr("vis.slot2"))
        self._logo_install_btn.update_button(text=tr("vis.btn_install"))
        self._logo_custom_btn.update_button(text=tr("vis.btn_custom"))
        self._logo_default_bg_btn.update_button(text=tr("vis.btn_default_bg"))
        self._logo_stock_btn.update_button(text=tr("vis.btn_stock"))
        self._logo_feedback_lbl.configure(text=tr("vis.ready"))
        self._snd_title.configure(text=tr("snd.title"))
        self._snd_sub.configure(text=tr("snd.sub"))
        self._snd_pc_btn.update_button(text=tr("snd.btn_pc"))
        self._snd_piezo_btn.update_button(text=tr("snd.btn_piezo"))
        self._snd_live_btn.update_button(text=tr("snd.btn_live"))
        self._snd_save_btn.update_button(text=tr("snd.btn_save"))
        self._snd_stock_btn.update_button(text=tr("snd.btn_stock"))
        self._radar_title.configure(text=tr("radar.title"))
        self._radar_sub.configure(text=tr("radar.sub"))
        self._radar_btn.update_button(text=tr("radar.btn"))

    def _logo_pick_custom_clicked(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="Eigenes Hintergrundbild wählen (wird automatisch auf 1920×1080 zugeschnitten)",
            filetypes=[
                ("Alle Bilder (JPG, PNG, WebP, BMP)", "*.png *.jpg *.jpeg *.jfif *.webp *.bmp *.gif *.tif *.tiff"),
                ("JPEG / WebP Bild", "*.jpg *.jpeg *.jfif *.webp"),
                ("PNG Bild", "*.png"),
                ("Alle Dateien", "*.*"),
            ],
        )
        if path:
            chosen = Path(path)
            self._sound_cfg.custom_bg_path = str(chosen)
            save_startup_sound_config(self._sound_cfg)
            self._custom_bg_preview_path = chosen
            self._refresh_visual_previews()
            self._logo_install_clicked(chosen)

    def _logo_restore_clicked(self) -> None:
        if self._on_logo_restore_goggles is None:
            return
        self._sound_cfg.custom_bg_path = ""
        save_startup_sound_config(self._sound_cfg)
        self._custom_bg_preview_path = bundled_custom_bg_path()
        self._refresh_visual_previews()
        self.set_logo_feedback("Stelle originales DJI Hintergrundbild wieder her…", ok=True)
        self._on_logo_restore_goggles()

    def set_logo_feedback(self, msg: str, *, ok: bool = True) -> None:
        self._logo_feedback_lbl.configure(text=msg, fg=OK if ok else AMBER)

    def _sound_test_goggles_clicked(self) -> None:
        if self._on_sound_test_goggles is None:
            return
        cfg = self._current_sound_cfg()
        self.set_sound_feedback("Spiele Start-Sound live über ADB auf der verbundenen Brille ab…", ok=True)
        self._on_sound_test_goggles(cfg)

    def _sound_install_clicked(self) -> None:
        if self._on_sound_install_goggles is None:
            return
        cfg = self._current_sound_cfg()
        self.set_sound_feedback("Installiere Start-Sound brick-sicher auf der verbundenen Brille…", ok=True)
        self._on_sound_install_goggles(cfg)

    def _sound_restore_clicked(self) -> None:
        if self._on_sound_restore_goggles is None:
            return
        self.set_sound_feedback("Stelle Original-Boot-Sound auf der Brille wieder her…", ok=True)
        self._on_sound_restore_goggles()

    def _radar_check_clicked(self) -> None:
        if self._on_check_ecosystem is None:
            return
        self._radar_lbl.configure(text="Prüfe alle 21 überwachten GitHub-Repos auf neue Commits & Verbesserungen…", fg=SUB)
        self._on_check_ecosystem()

    def set_sound_feedback(self, msg: str, *, ok: bool = True) -> None:
        self._snd_feedback_lbl.configure(text=msg, fg=OK if ok else AMBER)

    def set_radar_feedback(self, msg: str, *, ok: bool = True) -> None:
        self._radar_lbl.configure(text=msg, fg=OK if ok else AMBER)

    def _restack(self) -> None:
        is_halo = self._mode == "halo"
        is_v2 = self._mode == "v2"
        is_g3 = self._mode == "g3"
        is_snd = self._mode == "sound"
        stack(
            [
                (self.status_card, True),
                (self.visuals_card, is_snd),
                (self.sound_card, is_snd),
                (self.radar_card, is_snd),
                (self.g2_pc_card, is_halo),
                (self.latency_card, is_halo),
                (self.fonts_card, is_halo),
                (self.stream_card, is_halo),
                (self.v2_fonts_card, is_v2),
                (self.v2_tweaks_card, is_v2),
                (self.g3_adb_card, is_g3),
                (self.g3_fonts_card, is_g3),
            ],
            self.theme.px(GAP),
        )

    def show(self, m: Model, cfg: StreamConfig) -> None:
        if not self._present(m, None):
            return
        self._restack()
