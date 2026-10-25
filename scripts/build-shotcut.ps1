# Build Shotcut (aicut fork) with MSYS2 UCRT64 prebuilt dependencies.
#
# Usage:
#   .\scripts\build-shotcut.ps1              # configure (if needed) + build + install
#   .\scripts\build-shotcut.ps1 -Clean       # wipe build dir first
#   .\scripts\build-shotcut.ps1 -BuildType Debug
#
# Output:
#   build\shotcut\           CMake/Ninja build tree
#   dist\shotcut\shotcut.exe installed app (qml/resources under share\shotcut)
# Run with scripts\run-shotcut.ps1 (puts MSYS2 runtime DLLs on PATH).

param(
    [ValidateSet('Release', 'RelWithDebInfo', 'Debug')]
    [string]$BuildType = 'Release',
    [switch]$Clean,
    [int]$Jobs = [Environment]::ProcessorCount
)

$ErrorActionPreference = 'Stop'

$Root    = Split-Path -Parent $PSScriptRoot
$Src     = Join-Path $Root 'third_party\shotcut'
$Build   = Join-Path $Root 'build\shotcut'
$Dist    = Join-Path $Root 'dist\shotcut'
$Msys    = 'C:\msys64'
$Ucrt    = Join-Path $Msys 'ucrt64'

if (-not (Test-Path (Join-Path $Ucrt 'bin\cmake.exe'))) {
    throw "MSYS2 UCRT64 cmake not found under $Ucrt. Install MSYS2 and the packages listed in docs/build.md."
}

# Use only the MSYS2 toolchain; keep conda/other compilers out of the way.
$env:PATH = "$Ucrt\bin;$Msys\usr\bin;C:\Windows\System32;C:\Windows"
$env:PKG_CONFIG_PATH = "$Ucrt\lib\pkgconfig"
$env:MSYSTEM = 'UCRT64'

if ($Clean -and (Test-Path $Build)) {
    Remove-Item -Recurse -Force $Build
}

if (-not (Test-Path (Join-Path $Build 'build.ninja'))) {
    & cmake -S $Src -B $Build -G Ninja `
        "-DCMAKE_BUILD_TYPE=$BuildType" `
        "-DCMAKE_PREFIX_PATH=$Ucrt" `
        "-DCMAKE_INSTALL_PREFIX=$Dist" `
        -DCLANG_FORMAT=OFF `
        -DBUILD_DOCS=OFF `
        -DWINDOWS_DEPLOY=ON
    if ($LASTEXITCODE -ne 0) { throw "CMake configure failed ($LASTEXITCODE)" }
}

& cmake --build $Build --parallel $Jobs
if ($LASTEXITCODE -ne 0) { throw "Build failed ($LASTEXITCODE)" }

# Right after Shotcut exits (or crashes) Windows Error Reporting can still hold
# shotcut.exe for a few seconds, which makes the install fail with "Permission denied".
if (Get-Process shotcut -ErrorAction SilentlyContinue) {
    throw "Shotcut is running; close it before installing (or build only with: cmake --build $Build)"
}
for ($try = 1; ; $try++) {
    & cmake --install $Build
    if ($LASTEXITCODE -eq 0) { break }
    if ($try -ge 5) { throw "Install failed ($LASTEXITCODE)" }
    Write-Host "Install failed, retrying in 3 s (file still locked?)"
    Start-Sleep 3
}

# CuteLogger is built as a shared library but not installed by upstream CMake.
Copy-Item (Join-Path $Build 'CuteLogger\libCuteLogger.dll') $Dist -Force

# Patched MLT core library (patches\mlt-*.patch; built by scripts\build-mlt-debug.ps1).
# Next to shotcut.exe it is loaded instead of MSYS2's copy, also by the MLT modules.
$Mlt = Join-Path $Root 'build\mlt-dbg\out\libmlt-7.dll'
if (Test-Path $Mlt) {
    Copy-Item $Mlt $Dist -Force
} else {
    Write-Warning "patched libmlt-7.dll not found: run scripts\build-mlt-debug.ps1 (bulk timeline edits can crash without it)"
}

# On Windows MLT ignores FREI0R_PATH and only looks in <MLT_APPDIR>\lib\frei0r-1, where
# MLT_APPDIR is the exe directory for our libmlt (built with WINDOWS_DEPLOY). Without this
# the frei0r filters (Glitch, Glow, RGB Shift, Mosaic, Saturation, ...) are missing.
$Frei0r = Join-Path $Dist 'lib\frei0r-1'
if (-not (Test-Path $Frei0r)) {
    New-Item -ItemType Directory -Force (Join-Path $Dist 'lib') | Out-Null
    New-Item -ItemType Junction -Path $Frei0r -Target (Join-Path $Ucrt 'lib\frei0r-1') | Out-Null
}

# On Windows Shotcut loads UI translations from <exe dir>\share\translations,
# but upstream only installs them for Linux. Needed for the Chinese UI.
$Tr = Join-Path $Dist 'share\translations'
New-Item -ItemType Directory -Force $Tr | Out-Null
Copy-Item (Join-Path $Build 'translations\*.qm') $Tr -Force

Write-Host "OK: $Dist\shotcut.exe"
