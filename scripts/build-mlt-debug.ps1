# Build MLT 7.42.0 (same version as the MSYS2 package) with the AICut patches in
# patches\mlt-*.patch, RelWithDebInfo (optimized + symbols). Clones the source into
# build\mlt-src on first use. Outputs land in build\mlt-dbg\out.
# - build-shotcut.ps1 copies the patched libmlt-7.dll next to shotcut.exe (required:
#   it fixes a cache reference-count bug that crashed bulk timeline edits).
# - debug-shotcut.ps1 -MltDebug also uses the avformat/core modules with symbols.
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Src = Join-Path $Root 'build\mlt-src'
$Out = Join-Path $Root 'build\mlt-dbg'
if (-not (Test-Path (Join-Path $Src 'CMakeLists.txt'))) {
    & git clone --depth 1 --branch v7.42.0 https://github.com/mltframework/mlt.git $Src
    if ($LASTEXITCODE -ne 0) { throw "git clone failed" }
}
foreach ($patch in Get-ChildItem (Join-Path $Root 'patches') -Filter 'mlt-*.patch') {
    # via cmd: PowerShell 5 turns git's stderr into a terminating error under 'Stop'
    cmd /c "git -C `"$Src`" apply --check `"$($patch.FullName)`" 2>nul"
    if ($LASTEXITCODE -eq 0) {
        cmd /c "git -C `"$Src`" apply `"$($patch.FullName)`""
        if ($LASTEXITCODE -ne 0) { throw "applying $($patch.Name) failed" }
        Write-Host "applied $($patch.Name)"
    } else {
        cmd /c "git -C `"$Src`" apply --reverse --check `"$($patch.FullName)`" 2>nul"
        if ($LASTEXITCODE -ne 0) { throw "patch $($patch.Name) does not apply" }
        Write-Host "already applied: $($patch.Name)"
    }
}
$env:PATH = "C:\msys64\ucrt64\bin;C:\msys64\usr\bin;C:\Windows\System32;C:\Windows"
$env:PKG_CONFIG_PATH = "C:\msys64\ucrt64\lib\pkgconfig"
$env:MSYSTEM = 'UCRT64'
# Same as MSYS2's mingw-w64-mlt PKGBUILD: -DIN_WINPTHREAD makes libmlt define and export
# its own nanosleep(), which the MSYS2-built modules import from libmlt-7.dll.
$env:CFLAGS = '-DIN_WINPTHREAD -Wno-int-conversion'
$off = 'DECKLINK FREI0R GDK JACKRACK KDENLIVE NDI NORMALIZE OLDFILM OPENCV MOVIT PLUS PLUSGPL QT QT6 RESAMPLE RTAUDIO RUBBERBAND SDL1 SDL2 SOX SPATIALAUDIO VIDSTAB VORBIS XINE XML GLAXNIMATE GLAXNIMATE_QT6'
$opts = $off.Split(' ') | ForEach-Object { "-DMOD_$_=OFF" }
& cmake -S $Src -B $Out -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo -DCMAKE_PREFIX_PATH=C:/msys64/ucrt64 `
    -DMOD_AVFORMAT=ON -DBUILD_TESTING=OFF -DSWIG_PYTHON=OFF -DBUILD_DOCS=OFF -DMLT_CPP=ON @opts
if ($LASTEXITCODE -ne 0) { throw "configure failed" }
& cmake --build $Out --parallel 16
if ($LASTEXITCODE -ne 0) { throw "build failed" }
# The MSYS2 modules must find every libmlt symbol they import from our build.
$od = 'C:\msys64\ucrt64\bin\objdump.exe'
function Get-Exports($f) {
    & $od -p $f | Select-String '^\s+\[\s*\d+\]\s+\+base\[\s*\d+\]\s+[0-9a-f]+\s+(\S+)' |
        ForEach-Object { $_.Matches[0].Groups[1].Value }
}
$missing = Compare-Object (Get-Exports 'C:\msys64\ucrt64\bin\libmlt-7.dll') (Get-Exports (Join-Path $Out 'out\libmlt-7.dll')) |
    Where-Object { $_.SideIndicator -eq '<=' -and $_.InputObject -ne 'Export' } | ForEach-Object InputObject
if ($missing) { throw "patched libmlt-7.dll lacks exports of the MSYS2 build: $($missing -join ', ')" }
Get-ChildItem (Join-Path $Out 'out') -Recurse -Include 'libmlt-7.dll', 'libmlt++-7.dll', 'libmltavformat.dll', 'libmltcore.dll' |
    Select-Object FullName, Length
