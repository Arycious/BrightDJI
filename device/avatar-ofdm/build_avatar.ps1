# SPDX-License-Identifier: GPL-3.0-or-later
param(
    [string]$Ndk = "$env:USERPROFILE\AppData\Local\Android\Sdk\ndk\26.1.10909125"
)
$ErrorActionPreference = 'Stop'
$bin = Join-Path $Ndk 'toolchains\llvm\prebuilt\windows-x86_64\bin'
$Root = Resolve-Path (Join-Path $PSScriptRoot '..\..')

Push-Location $Root
try {
    $src = 'device/avatar-ofdm'
    $out = 'device/prebuilt/avatar'
    New-Item -ItemType Directory -Force build, $out | Out-Null

    # 1. Assemble clean-room CEVA-X VLIW 4R-MRC + OFDM overlay
    & .\.venv\Scripts\python.exe tools\cevax_asm.py
    if ($LASTEXITCODE) { throw 'CEVA-X DSP overlay assembly failed' }

    # 2. Cross-compile ARM64 E3T NEON QC-LDPC + AR9201 Link Daemon
    & "$bin\aarch64-linux-android28-clang.cmd" -O3 -mcpu=cortex-a55 -mno-outline-atomics `
        -Wall -Wextra -Werror=incompatible-pointer-types `
        -I $src -o build/n3_avatar_daemon "$src/n3_avatar_daemon.c"
    if ($LASTEXITCODE) { throw 'n3_avatar_daemon ARM64 build failed' }

    # 3. Cross-compile ARM64 DUSS HAL Zero-Copy HEVC + NEON CAS + VSYNC Phase-Lock Renderer
    #    (-Wl,--export-dynamic ensures debug_hub_init symbol interposition overrides libduml_vcodec.so!)
    & "$bin\aarch64-linux-android28-clang.cmd" -O3 -mcpu=cortex-a55 -mno-outline-atomics `
        -Wall -Wextra -Werror=incompatible-pointer-types '-Wl,--export-dynamic' `
        -I $src -o build/n3_avatar_disp "$src/n3_avatar_disp.c" -ldl -pthread
    if ($LASTEXITCODE) { throw 'n3_avatar_disp ARM64 build failed' }

    & "$bin\llvm-strip.exe" -o "$out/n3_avatar_daemon" build/n3_avatar_daemon
    if ($LASTEXITCODE) { throw 'Strip n3_avatar_daemon failed' }
    & "$bin\llvm-strip.exe" -o "$out/n3_avatar_disp" build/n3_avatar_disp
    if ($LASTEXITCODE) { throw 'Strip n3_avatar_disp failed' }

    Copy-Item -LiteralPath "$src/dsp/n3_avatar_dsp_overlay.bin" -Destination "$out/n3_avatar_dsp_overlay.bin" -Force

    # 4. Copy LF-verified shell scripts into prebuilt bundle
    $Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    foreach ($shName in @('s2_avatar_rf_switch.sh', 'n3_avatar_launcher.sh')) {
        $shPath = Join-Path $Root "$src/$shName"
        $txt = [IO.File]::ReadAllText($shPath).Replace("`r`n", "`n").Replace("`r", "`n")
        [IO.File]::WriteAllText($shPath, $txt, $Utf8NoBom)
        Copy-Item -LiteralPath $shPath -Destination "$out/$shName" -Force
    }

    # 5. Write SHA256SUMS.txt (LF)
    $files = @('n3_avatar_daemon', 'n3_avatar_disp', 'n3_avatar_dsp_overlay.bin', 's2_avatar_rf_switch.sh', 'n3_avatar_launcher.sh')
    $sumLines = foreach ($f in $files) {
        $h = (Get-FileHash -LiteralPath "$out/$f" -Algorithm SHA256).Hash.ToLowerInvariant()
        "$h  $f"
    }
    [IO.File]::WriteAllText((Join-Path (Resolve-Path $out).Path 'SHA256SUMS.txt'), (($sumLines -join "`n") + "`n"), $Utf8NoBom)
    Write-Host "Walksnail Avatar N3 ARM64 bundle ready in $out ($($files.Count) verified files)"
} finally {
    Pop-Location
}
