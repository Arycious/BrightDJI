# BrightDJI — Multi-Goggles Upstream Ecosystem & Update Radar

BrightDJI tracks **21 open-source GitHub repositories** across all 5 supported DJI Goggles (**Goggles N3**, **Goggles 3**, **Goggles 2**, **Goggles Integra**, and **FPV Goggles V2**) in [`tools/upstream_repos.json`](../tools/upstream_repos.json).

## How to Check All 21 Repositories for Improvements

### 1. Inside the Desktop App (`BrightDJI`)
Open **`Brillen` → `Start-Sound` → `Updates prüfen`** to query GitHub live and display any new commits or high-value improvements across all 5 goggles.

### 2. From the Command Line
```powershell
# Check all 21 tracked repositories across all 5 goggles:
.\.venv\Scripts\python.exe tools\check_upstream_updates.py

# Filter for one goggle family (n3, goggles_3, goggles_2, integra, goggles_v2):
.\.venv\Scripts\python.exe tools\check_upstream_updates.py --goggle goggles_3

# Sync upstream OpenN3Display AND run the 21-repo ecosystem check together:
powershell -ExecutionPolicy Bypass -File tools\sync_upstream.ps1 -CheckEcosystem

# After reviewing or adopting an upstream improvement, advance its pinned baseline SHA:
.\.venv\Scripts\python.exe tools\check_upstream_updates.py --ack LAP87/OpenDJI
```

## Tracked Repositories & License Matrix

| Repository | License | Goggles | Role in BrightDJI |
| :--- | :--- | :--- | :--- |
| `nitinbngowda/OpenN3Display` | `GPL-3.0-or-later` | N3 | Base platform, PC DXGI/NVENC streamer, Analog SDR foundation |
| `LAP87/OpenDJI` | `MIT` | N3, G3, G2 | DUML ADB root, Sparrow2 & Pigeon SDR research, UI/sound hooks, N3 1000/1300 bringup |
| `morrob955/OpenGoggles` | `MIT` *(skip AGPL calm)* | G3 | G3 `01.00.1600` persistent root, `s2_ap_hook.bin` & menu UX |
| `earlynerd/second-sight` | `MIT` | G3 | Clean-room SD-card OS (`kexec`, `G3ROOT`/`G3SDADB`) on G3 `1500` & `1600` |
| `unRealityWorks/OpenG2` | `MIT` | G2, Integra | G2 `V01.14` root, GRAPH0 display & `libtinyalsa` audio helpers |
| `Ammaar-Alam/goggles-bridge` | `GPL-3.0-or-later` | G2, Integra | Stock-firmware 100 fps (`~12 ms`) PC Virtual-Flight USB display bridge |
| `0x902/dji-goggles-cast` | `GPL-3.0-or-later` | G2, Integra | Stock-firmware Virtual-Flight auto-start UX reference |
| `350d/metastreamer` | `GPL-3.0-or-later` | G2, Integra, G3, N3 | Stock-firmware `com.dji.logiclink` (`0x574A`) USB-Accessory H.264 + telemetry |
| `YLabs-FPV/YMirror` | `GPL-3.0-or-later` | G2, Integra | Android/PC screen mirroring to Goggles 2 & Integra |
| `fpv-wtf/wtfos` | `MIT` | V2 | Rooted Goggles V2 mod framework & `dinit` service system |
| `fpv-wtf/msp-osd` | `GPL-3.0-or-later` | V2 | 4-page color PNG font specification (`96×9216` & `144×13824`) & DVR `.osd` |
| `fpv-wtf/voc-poc` | `MIT` | V2 | `RMVT` (`0x524d5654`) USB bulk live video out handshake |
| `fpvout/DigiView-Android` | `MIT` | V2, G2, Integra | Android USB live viewer reference |
| `fpv-wtf/wtfos-tweaks` | `MIT` | V2 | WTFOS `dinit.d` scripted boot unit patterns & upgrade-block safety |
| `Slayerwen/fix-bind-loss-o3-vista` | `MIT` | V2 | O3 ↔ Air Unit/Vista bind-persistence fix on rooted Goggles V2 |
| `neonlightzz/goggles-v2-analog-sdr` | `MIT` | V2 | RAM-only (`/tmp`) 5.8 GHz PAL/NTSC internal radio analog SDR |
| `jesuslg123/dji-goggles-v2-analog` | `GPL-2.0` | V2 | Secondary V2 internal analog RX research |
| `fpv-wtf/dji-moonlight-shim` | `GPL-3.0-or-later` | V2 | Desktop/game streaming receiver on rooted Goggles V2 |
| `MattBodey/v2-bridge` | `GPL-3.0-or-later` | V2 | Desktop streamer companion for `dji-moonlight-shim` |
| `AndriiShramko/shramko-goggles-link` | `AGPL-3.0` *(Watch-Only)* | G3, Integra, G2, N3 | **Never copy code** — changelog & feature-parity watch only |
| `tinkerglass-org/tinkerglass` | `AGPL-3.0` *(Watch-Only)* | G3 | **Never copy code** — G3 firmware compatibility watch only |
