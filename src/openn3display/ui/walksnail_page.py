# SPDX-License-Identifier: GPL-3.0-or-later
"""Dedicated Walksnail Avatar (AR9201 Mini 1S / V2 / Moonlight) N3 page for BrightDJI.exe."""

from __future__ import annotations

from dataclasses import replace
import tkinter as tk
from typing import Callable

from ..config import StreamConfig
from ..ecosystem_radar import filter_walksnail_repos
from ..flow import Model
from ..i18n import tr
from ..walksnail import (
    AVATAR_CHANNELS,
    WalksnailConfig,
    WalksnailLiveStatus,
    run_offline_meteor_1s_simulation,
)
from .pages import GAP, Act, Page, stack
from .theme import AMBER, CARD, FG, OK, RED, SOFT, SUB, Theme
from .widgets import Box, Button, Choice, Select, Switch, Text, frame, small_button


class WalksnailPage(Page):
    """Main BrightDJI tab for native DJI Goggles N3 Walksnail Avatar (Meteor 1S / AR9201)."""

    name = "Walksnail"

    def __init__(
        self,
        parent: tk.Misc,
        theme: Theme,
        act: Act,
        *,
        on_start: Callable[[WalksnailConfig], None],
        on_bind: Callable[[WalksnailConfig], None],
        on_stop: Callable[[], None],
        on_install_save: Callable[[WalksnailConfig], None],
        on_refresh_live: Callable[[], None],
        on_check_radar: Callable[[], None],
    ) -> None:
        super().__init__(parent, theme, act)
        self._on_start = on_start
        self._on_bind = on_bind
        self._on_stop = on_stop
        self._on_install_save = on_install_save
        self._on_refresh_live = on_refresh_live
        self._on_check_radar = on_check_radar
        self._ws_cfg = WalksnailConfig()

        px = theme.px

        # ---- Card 1: Quick Launch, Over-the-Air Mini 1S Bind & Offline Meteor Simulator ----
        self.hero_card, h = self._panel()
        self._title_lbl = Text(h, tr("ws.title"), theme.title)
        self._title_lbl.pack(anchor="w")
        self._sub_lbl = Text(h, tr("ws.sub"), theme.small, fg=SUB, wrap=True)
        self._sub_lbl.pack(anchor="w", fill="x", pady=(px(4), px(16)))

        btn_row = frame(h)
        btn_row.pack(fill="x")
        self._btn_start = Button(btn_row, theme, tr("ws.btn_start"), self._click_start, kind="main", height=44, pad=20)
        self._btn_start.pack(side="left")
        self._btn_bind = Button(btn_row, theme, tr("ws.btn_bind"), self._click_bind, kind="white", height=44, pad=18)
        self._btn_bind.pack(side="left", padx=(px(10), 0))
        self._btn_stop = small_button(btn_row, theme, tr("ws.btn_stop"), self._on_stop, kind="ghost")
        self._btn_stop.pack(side="left", padx=(px(10), 0))
        self._btn_sim = small_button(btn_row, theme, tr("ws.btn_sim"), self._click_sim, kind="ghost")
        self._btn_sim.pack(side="right")

        status_well = Box(h, theme, bg=SOFT, outside=CARD, radius=8)
        status_well.pack(fill="x", pady=(px(16), 0))
        sw_in = tk.Frame(status_well, bg=SOFT)
        sw_in.pack(fill="x", padx=px(16), pady=px(12))
        top_sw = tk.Frame(sw_in, bg=SOFT)
        top_sw.pack(fill="x")
        self._status_hdr = Text(top_sw, tr("ws.live_hdr"), theme.small_bold, fg=FG)
        self._status_hdr.pack(side="left")
        self._btn_live = small_button(top_sw, theme, tr("ws.btn_live"), self._on_refresh_live, kind="ghost")
        self._btn_live.pack(side="right")
        self._feedback_lbl = Text(sw_in, tr("ws.ready_hint"), theme.small, fg=OK, wrap=True)
        self._feedback_lbl.pack(anchor="w", fill="x", pady=(px(6), 0))

        # ---- Card 2: Radio Channel, 20/40 MHz Mode, Indoor Flywheel Profile & Latency Boost ----
        self.radio_card, r = self._panel()
        self._radio_title = Text(r, tr("ws.radio_title"), theme.bold)
        self._radio_title.pack(anchor="w")
        self._radio_sub = Text(r, tr("ws.radio_sub"), theme.small, fg=SUB, wrap=True)
        self._radio_sub.pack(anchor="w", fill="x", pady=(px(2), px(8)))

        self._ln_ch = self._line(r, tr("ws.lbl_channel"), 150)
        self._sel_ch = Select(self._ln_ch, theme, self._pick_channel)
        self._sel_ch.pack(side="left", fill="x", expand=True)

        self._ln_bw = self._line(r, tr("ws.lbl_bw"), 150)
        self._sel_bw = Select(self._ln_bw, theme, self._pick_bw)
        self._sel_bw.pack(side="left", fill="x", expand=True)

        self._ln_prof = self._line(r, tr("ws.lbl_profile"), 150)
        self._sel_prof = Select(self._ln_prof, theme, self._pick_profile)
        self._sel_prof.pack(side="left", fill="x", expand=True)

        self._ln_lat = self._line(r, tr("ws.lbl_latency"), 150)
        self._choice_lat = Choice(
            self._ln_lat,
            theme,
            (
                ("0", "Clean HD (720p60)", "~27.4 ms"),
                ("1", "Race 60 Hz (720p60)", "~24.9 ms"),
                ("2", "Brechstange (720p100)", "~19.5 ms"),
            ),
            self._pick_latency,
            height=44,
        )
        self._choice_lat.pack(side="left", fill="x", expand=True)

        self._ln_corr = self._line(r, tr("ws.lbl_corr"), 150)
        self._sel_corr = Select(self._ln_corr, theme, self._pick_corr)
        self._sel_corr.pack(side="left", fill="x", expand=True)

        self._ln_img = self._line(r, tr("ws.lbl_img_prof"), 150)
        self._sel_img = Select(self._ln_img, theme, self._pick_img_prof)
        self._sel_img.pack(side="left", fill="x", expand=True)

        self._ln_asp = self._line(r, tr("ws.lbl_aspect"), 150)
        self._sel_asp = Select(self._ln_asp, theme, self._pick_aspect)
        self._sel_asp.pack(side="left", fill="x", expand=True)

        self._ln_shp = self._line(r, tr("ws.lbl_sharp"), 150)
        self._sel_shp = Select(self._ln_shp, theme, self._pick_sharp)
        self._sel_shp.pack(side="left", fill="x", expand=True)

        # ---- Card 3: Meteor 1S Bench Overheat Protection, CE/FCC, HD-OSD & USB-Safe DVR ----
        self.safety_card, s = self._panel()
        self._saf_title = Text(s, tr("ws.safety_title"), theme.bold)
        self._saf_title.pack(anchor="w")
        self._saf_sub = Text(s, tr("ws.safety_sub"), theme.small, fg=SUB, wrap=True)
        self._saf_sub.pack(anchor="w", fill="x", pady=(px(2), px(8)))

        self._ln_pwr = self._line(s, tr("ws.lbl_power"), 150)
        self._sel_pwr = Select(self._ln_pwr, theme, self._pick_power)
        self._sel_pwr.pack(side="left", fill="x", expand=True)

        self._sw_stby_lbl, self._sw_stby = self._switch_row(s, tr("ws.sw_standby"), self._toggle_standby)
        self._sw_fcc_lbl, self._sw_fcc = self._switch_row(s, tr("ws.sw_fcc"), self._toggle_fcc)
        self._sw_rec_lbl, self._sw_rec = self._switch_row(s, tr("ws.sw_rec"), self._toggle_rec)
        self._sw_hud_lbl, self._sw_hud = self._switch_row(s, tr("ws.sw_hud"), self._toggle_hud)

        save_row = frame(s)
        save_row.pack(fill="x", pady=(px(16), 0))
        self._btn_save = Button(
            save_row, theme, tr("ws.btn_install_save"), self._click_save, kind="white", height=42, pad=20
        )
        self._btn_save.pack(side="left")

        # ---- Card 4: Dedicated Walksnail / AR9201 / Sparrow2-DSP Upstream Radar ----
        self.radar_card, rd = self._panel()
        rd_top = frame(rd)
        rd_top.pack(fill="x")
        self._rd_title = Text(rd_top, tr("ws.radar_title"), theme.bold)
        self._rd_title.pack(side="left")
        self._btn_radar = small_button(rd_top, theme, tr("ws.btn_radar"), self._on_check_radar, kind="ghost")
        self._btn_radar.pack(side="right")
        self._rd_sub = Text(rd, tr("ws.radar_sub"), theme.small, fg=SUB, wrap=True)
        self._rd_sub.pack(anchor="w", fill="x", pady=(px(4), px(10)))
        self._rd_status = Text(rd, self._initial_radar_text(), theme.small, fg=FG, wrap=True)
        self._rd_status.pack(anchor="w", fill="x")

        stack(
            (
                (self.hero_card, True),
                (self.radio_card, True),
                (self.safety_card, True),
                (self.radar_card, True),
            ),
            px(GAP),
        )
        self._refresh_controls()

    def _switch_row(self, parent: tk.Misc, label_key_or_txt: str, cb: Callable[[bool], None]) -> tuple[Text, Switch]:
        px = self.theme.px
        row = frame(parent)
        row.pack(fill="x", pady=(px(12), 0))
        lbl = Text(row, label_key_or_txt, self.theme.label, fg=FG, wrap=True)
        lbl.pack(side="left", fill="x", expand=True, padx=(0, px(12)))
        sw = Switch(row, self.theme, cb)
        sw.pack(side="right")
        return lbl, sw

    def _initial_radar_text(self) -> str:
        ws_repos = filter_walksnail_repos()
        adopt = [r.repo for r in ws_repos if r.can_adopt_code]
        watch = [r.repo for r in ws_repos if r.license_spdx.startswith("AGPL")]
        return (
            f"Überwacht {len(ws_repos)} Walksnail-/DSP-Repos • "
            f"MIT/GPL-3.0 Adopt ({len(adopt)}): {', '.join(adopt[:4])} … • "
            f"AGPL Watch-Only ({len(watch)}): {', '.join(watch)}"
        )

    def _channel_options(self) -> list[tuple[str, str]]:
        opts: list[tuple[str, str]] = []
        for ch, freq, ce_ok in AVATAR_CHANNELS:
            if not self._ws_cfg.fcc_opt_in and not ce_ok:
                continue
            tag = "CE/FCC" if ce_ok else "FCC"
            opts.append((str(ch), f"CH {ch}  ·  {freq} MHz ({tag})"))
        return opts

    def _power_options(self) -> list[tuple[str, str]]:
        items = [(25, "25 mW (CE Safe Standard)")]
        if self._ws_cfg.fcc_opt_in:
            items.extend(
                [
                    (200, "200 mW (FCC)"),
                    (500, "500 mW (FCC)"),
                    (700, "700 mW (FCC)"),
                    (1200, "1200 mW (FCC Max — Lüfter am Boden!)"),
                ]
            )
        return [(str(mw), lbl) for mw, lbl in items]

    def _refresh_controls(self) -> None:
        self._ws_cfg = self._ws_cfg.sanitized()
        self._sel_ch.show(self._channel_options(), str(self._ws_cfg.channel))
        self._sel_bw.show(
            [
                ("0", tr("ws.bw_25")),
                ("1", tr("ws.bw_50")),
                ("2", tr("ws.bw_auto")),
            ],
            str(self._ws_cfg.bw_mode),
        )
        self._sel_prof.show(
            [
                ("0", tr("ws.prof_whoop")),
                ("1", tr("ws.prof_smart")),
                ("2", tr("ws.prof_race")),
            ],
            str(self._ws_cfg.profile),
        )
        self._choice_lat.choose(str(self._ws_cfg.latency_mode))
        self._sel_corr.show(
            [
                ("0", tr("ws.corr_dyn")),
                ("1", tr("ws.corr_gentle")),
                ("2", tr("ws.corr_fixed")),
            ],
            str(self._ws_cfg.corrector_mode),
        )
        self._sel_img.show(
            [
                ("0", tr("ws.img_indoor")),
                ("1", tr("ws.img_outdoor")),
                ("2", tr("ws.img_race")),
                ("3", tr("ws.img_raw")),
            ],
            str(self._ws_cfg.img_profile),
        )
        self._sel_asp.show(
            [
                ("0", tr("ws.asp_16_9")),
                ("1", tr("ws.asp_4_3")),
            ],
            str(self._ws_cfg.aspect_mode),
        )
        self._sel_shp.show(
            [
                ("0", tr("ws.shp_auto")),
                ("1", tr("ws.shp_0")),
                ("2", tr("ws.shp_1")),
                ("3", tr("ws.shp_2")),
                ("4", tr("ws.shp_3")),
            ],
            str(self._ws_cfg.sharpness),
        )
        self._sel_pwr.show(self._power_options(), str(self._ws_cfg.tx_power_mw))
        self._sw_stby.show(self._ws_cfg.auto_standby)
        self._sw_fcc.show(self._ws_cfg.fcc_opt_in)
        self._sw_rec.show(self._ws_cfg.takeoff_rec)
        self._sw_hud.show(self._ws_cfg.telemetry_bar)

    def _pick_channel(self, val: str) -> None:
        self._ws_cfg = replace(self._ws_cfg, channel=int(val)).sanitized()
        self._refresh_controls()

    def _pick_bw(self, val: str) -> None:
        self._ws_cfg = replace(self._ws_cfg, bw_mode=int(val)).sanitized()
        self._refresh_controls()

    def _pick_profile(self, val: str) -> None:
        self._ws_cfg = replace(self._ws_cfg, profile=int(val)).sanitized()
        self._refresh_controls()

    def _pick_latency(self, val: str) -> None:
        self._ws_cfg = replace(self._ws_cfg, latency_mode=int(val)).sanitized()
        self._refresh_controls()

    def _pick_corr(self, val: str) -> None:
        self._ws_cfg = replace(self._ws_cfg, corrector_mode=int(val)).sanitized()
        self._refresh_controls()

    def _pick_img_prof(self, val: str) -> None:
        self._ws_cfg = replace(self._ws_cfg, img_profile=int(val)).sanitized()
        self._refresh_controls()

    def _pick_aspect(self, val: str) -> None:
        self._ws_cfg = replace(self._ws_cfg, aspect_mode=int(val)).sanitized()
        self._refresh_controls()

    def _pick_sharp(self, val: str) -> None:
        self._ws_cfg = replace(self._ws_cfg, sharpness=int(val)).sanitized()
        self._refresh_controls()

    def _pick_power(self, val: str) -> None:
        self._ws_cfg = replace(self._ws_cfg, tx_power_mw=int(val)).sanitized()
        self._refresh_controls()

    def _toggle_standby(self, on: bool) -> None:
        self._ws_cfg = replace(self._ws_cfg, auto_standby=on).sanitized()
        self._refresh_controls()

    def _toggle_fcc(self, on: bool) -> None:
        self._ws_cfg = replace(self._ws_cfg, fcc_opt_in=on).sanitized()
        self._refresh_controls()

    def _toggle_rec(self, on: bool) -> None:
        self._ws_cfg = replace(self._ws_cfg, takeoff_rec=on).sanitized()
        self._refresh_controls()

    def _toggle_hud(self, on: bool) -> None:
        self._ws_cfg = replace(self._ws_cfg, telemetry_bar=on).sanitized()
        self._refresh_controls()

    def _click_start(self) -> None:
        self._on_start(self._ws_cfg)

    def _click_bind(self) -> None:
        self._on_bind(self._ws_cfg)

    def _click_save(self) -> None:
        self._on_install_save(self._ws_cfg)

    def _click_sim(self) -> None:
        rep = run_offline_meteor_1s_simulation(self._ws_cfg)
        self.set_feedback(rep.summary, ok=rep.passed)

    def set_feedback(self, msg: str, *, ok: bool = True, warn: bool = False) -> None:
        color = AMBER if warn else (OK if ok else RED)
        self._feedback_lbl.configure(text=msg, fg=color)

    def show_live_status(self, st: WalksnailLiveStatus, msg: str, *, ok: bool = True) -> None:
        hot = st.running and (st.vtx_temp_c >= 80 or st.s2_temp_c >= 72)
        self.set_feedback(msg, ok=ok, warn=hot)

    def set_radar_feedback(self, summary: str, *, ok: bool = True) -> None:
        self._rd_status.configure(text=summary, fg=OK if ok else AMBER)

    def apply_language(self) -> None:
        self._title_lbl.configure(text=tr("ws.title"))
        self._sub_lbl.configure(text=tr("ws.sub"))
        self._btn_start.update_button(text=tr("ws.btn_start"))
        self._btn_bind.update_button(text=tr("ws.btn_bind"))
        self._btn_stop.update_button(text=tr("ws.btn_stop"))
        self._btn_sim.update_button(text=tr("ws.btn_sim"))
        self._status_hdr.configure(text=tr("ws.live_hdr"))
        self._btn_live.update_button(text=tr("ws.btn_live"))
        self._radio_title.configure(text=tr("ws.radio_title"))
        self._radio_sub.configure(text=tr("ws.radio_sub"))
        self._ln_ch._label_widget.configure(text=tr("ws.lbl_channel"))  # type: ignore[attr-defined]
        self._ln_bw._label_widget.configure(text=tr("ws.lbl_bw"))  # type: ignore[attr-defined]
        self._ln_prof._label_widget.configure(text=tr("ws.lbl_profile"))  # type: ignore[attr-defined]
        self._ln_lat._label_widget.configure(text=tr("ws.lbl_latency"))  # type: ignore[attr-defined]
        self._ln_corr._label_widget.configure(text=tr("ws.lbl_corr"))  # type: ignore[attr-defined]
        self._ln_img._label_widget.configure(text=tr("ws.lbl_img_prof"))  # type: ignore[attr-defined]
        self._ln_asp._label_widget.configure(text=tr("ws.lbl_aspect"))  # type: ignore[attr-defined]
        self._ln_shp._label_widget.configure(text=tr("ws.lbl_sharp"))  # type: ignore[attr-defined]
        self._saf_title.configure(text=tr("ws.safety_title"))
        self._saf_sub.configure(text=tr("ws.safety_sub"))
        self._ln_pwr._label_widget.configure(text=tr("ws.lbl_power"))  # type: ignore[attr-defined]
        self._sw_stby_lbl.configure(text=tr("ws.sw_standby"))
        self._sw_fcc_lbl.configure(text=tr("ws.sw_fcc"))
        self._sw_rec_lbl.configure(text=tr("ws.sw_rec"))
        self._sw_hud_lbl.configure(text=tr("ws.sw_hud"))
        self._btn_save.update_button(text=tr("ws.btn_install_save"))
        self._rd_title.configure(text=tr("ws.radar_title"))
        self._rd_sub.configure(text=tr("ws.radar_sub"))
        self._btn_radar.update_button(text=tr("ws.btn_radar"))
        self._refresh_controls()

    def show(self, m: Model, cfg: StreamConfig) -> None:
        self._present(m, None)
