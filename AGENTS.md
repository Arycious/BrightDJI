# BrightDJI — Project Memory, Multi-Goggles Safety & Upstream Radar Rules

## 1. Supported DJI Goggles & Strict Hardware Isolation (100 % Brick-Safe)
BrightDJI (`Arycious/BrightDJI`, `GPL-3.0-or-later`) supports all 5 DJI FPV / Digital Goggles families. Every device write MUST gate on `guard_require_goggle_family` (`src/openn3display/goggles_detect.py`):
- **DJI Goggles N3 (`e3t_zv300`)**: `VID_2CA3&PID_0020`, fw `01.00.0900` (watch `LAP87/OpenDJI` for `1000` / `1300`).
- **DJI Goggles 3 (`e3t_zv902`)**: `VID_2CA3&PID_0020`, fw `01.00.1400 / 1500 / 1600` (OpenDJI DUML Session-ADB, Second-Sight SD-OS `G3ROOT`, OpenGoggles).
- **DJI Goggles Integra (`e3t_zv901`)**: `PID_0020` (100 % Open-Source Stock Virtual-Flight `g2_stock_bridge.py` + `LogicLink` `350d/metastreamer`). **Open-Source Policy:** HaloOS (`/blackbox/halo`, `PID_0021`) is closed-source — never bundle or hard-depend on HaloOS; keep the passive/optional HaloOS interface active for users who already run HaloOS while no equally capable open-source Integra root exists yet, and keep watching `unRealityWorks/OpenG2` (`MIT`, Integra probe issues `#1`/`#4`, services `29/2` & `28/3`) and `LAP87/OpenDJI` (`MIT`) to adopt an open Integra root as soon as one lands. **NEVER touch `halo_boot.sh`, `/vendor`, `/system`, or `/data/enable_uvc`.**
- **DJI Goggles 2 (`e3t_zv900` / `e3t_zv900_a`)**: `PID_0020` (100 % Open-Source Stock Virtual-Flight + `LogicLink`) & `PID_0021` (100 % Open-Source `unRealityWorks/OpenG2` `MIT` root on `V01.05 -> V01.14` + `LAP87/OpenDJI` `MIT` Pigeon SDR).
- **DJI FPV Goggles V2 (`wm150_gls`)**: `VID_2CA3&PID_001F` (WTFOS `/blackbox/wtfos`, `msp-osd` v0.12+ 4-page color PNGs, `dinit.d`, `RMVT` `0x524d5654` bulk video out, RAM-only `/tmp` 5.8 GHz analog SDR).

## 2. Permanent Multi-Repo Upstream Radar (Always Check & Adopt Improvements!)
All 21 upstream & ecosystem repositories across all 5 goggles are permanently tracked in [`tools/upstream_repos.json`](tools/upstream_repos.json) with pinned `baseline_sha` and `our_baseline` benchmarks.

### Mandatory Upstream Workflow
1. **Run the Radar regularly (and whenever the user asks for updates or before major releases):**
   ```powershell
   .\.venv\Scripts\python.exe tools\check_upstream_updates.py
   ```
   *(Or filter per headset with `--goggle n3|goggles_3|goggles_2|integra|goggles_v2`, or click **Updates prüfen** in BrightDJI → `Brillen` → `Start-Sound`.)*
2. **Evaluate incoming commits against `our_baseline`:**
   - If an upstream **`MIT`** or **`GPL-3.0-or-later`** repository lands an improvement that **beats or strengthens** what we built (lower latency, cleaner sync/CVBS demod, newly unlocked firmware like N3 `1000`/`1300` or G3 Sparrow2/G2 Pigeon SDR, better USB driver handling, or stronger brick-safety), **adopt/merge it cleanly**, add attribution in `THIRD_PARTY_NOTICES.md`, run full pytest verification, and update `baseline_sha`:
     ```powershell
     .\.venv\Scripts\python.exe tools\check_upstream_updates.py --ack <owner/repo>
     ```
   - If our implementation is already faster, cleaner, or safer than upstream, keep ours and acknowledge the reviewed SHA so the radar stays noise-free.
3. **Strict License Firewall (`GPL-3.0-or-later`):**
   - **Directly compatible (`policy: "direct_adopt"`):** `MIT` and `GPL-3.0-or-later` (`nitinbngowda/OpenN3Display`, `LAP87/OpenDJI`, `earlynerd/second-sight`, `unRealityWorks/OpenG2`, `Ammaar-Alam/goggles-bridge`, `0x902/dji-goggles-cast`, `350d/metastreamer`, `YLabs-FPV/YMirror`, `fpv-wtf/wtfos`, `fpv-wtf/msp-osd`, `fpv-wtf/voc-poc`, `fpv-wtf/wtfos-tweaks`, `fpv-wtf/dji-moonlight-shim`, `fpvout/DigiView-Android`, `neonlightzz/goggles-v2-analog-sdr`, `Slayerwen/fix-bind-loss-o3-vista`, `MattBodey/v2-bridge`).
   - **Special caution:** In `morrob955/OpenGoggles` (`MIT`), never use `calm`/`field_calm` from its daemon patch (derived from AGPL `tinkerglass`); always use our own `GPL-3.0-or-later` `s2_sdr_daemon`.
   - **NEVER copy code (`policy: "concept_watch_only_never_copy_code"`):** `AGPL-3.0` repos (`AndriiShramko/shramko-goggles-link`, `tinkerglass-org/tinkerglass`, `grom-labs/toolya`, `grom-labs/natartos`, `LeZed97/OpenG3`, `devilcg/pigeon-view`).

## 3. Build & Packaging Rules on Windows
- Always include `# SPDX-License-Identifier: GPL-3.0-or-later` on line 1 of every new first-party `.py`, `.c`, `.h`, `.sh`, and `.ps1` file (`tests/test_licenses.py` enforces this).
- When building `dist/OpenN3Display.exe`, always pass `-OpenDjiRoot` from a temporary copy (e.g. `Copy-Item build\opendji_stage build\opendji_src -Recurse; .\build_exe.ps1 -OpenDjiRoot build\opendji_src`) so OpenDJI + `adb.exe` + DLLs are embedded inside the single `.exe`.
