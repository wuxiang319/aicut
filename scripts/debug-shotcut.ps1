# Run the locally built Shotcut under gdb (MSYS2 UCRT64) and write all thread
# backtraces to $env:TEMP\aicut-gdb.txt when it crashes. Run it in the background.
#   powershell -File scripts\debug-shotcut.ps1 [-MltDebug]
# -MltDebug uses libmlt / libmltcore / libmltavformat with symbols from
# scripts\build-mlt-debug.ps1 (other MLT modules stay the MSYS2 ones).
param([switch]$MltDebug)
$Root = Split-Path -Parent $PSScriptRoot
$Exe  = Join-Path $Root 'dist\shotcut\shotcut.exe'
$Ucrt = 'C:\msys64\ucrt64'
$env:PATH = "$Ucrt\bin;$env:PATH"
$env:QT_PLUGIN_PATH = "$Ucrt\share\qt6\plugins"
$env:QML_IMPORT_PATH = "$Ucrt\share\qt6\qml"
$env:MLT_REPOSITORY    = "$Ucrt\lib\mlt"
$env:MLT_DATA          = "$Ucrt\share\mlt"
$env:MLT_PROFILES_PATH = "$Ucrt\share\mlt\profiles"
$env:MLT_PRESETS_PATH  = "$Ucrt\share\mlt\presets"
$env:FREI0R_PATH       = "$Ucrt\lib\frei0r-1"
$env:AICUT_MELT        = "$Ucrt\bin\melt.exe"
$env:AICUT_SIDECAR_DIR = Join-Path $Root 'sidecar'
$env:LADSPA_PATH       = "$Ucrt\lib\ladspa"
if ($MltDebug) {
    $dbg = Join-Path $Root 'build\mlt-dbg'
    $repo = Join-Path $Root 'build\mlt-repo-dbg'
    New-Item -ItemType Directory -Force $repo | Out-Null
    Copy-Item "$Ucrt\lib\mlt\*" $repo -Force
    Copy-Item (Join-Path $dbg 'out\lib\mlt\libmltavformat.dll') $repo -Force
    Copy-Item (Join-Path $dbg 'out\lib\mlt\libmltcore.dll') $repo -Force
    $env:MLT_REPOSITORY = $repo
    $env:PATH = (Join-Path $dbg 'out') + ';' + $env:PATH
}
# Act as the watchdog child directly so gdb sees the real process.
$env:SHOTCUT_WATCHDOG  = '1'
$env:QSG_RHI_BACKEND   = 'd3d11'
$out = Join-Path $env:TEMP 'aicut-gdb.txt'
Push-Location (Split-Path $Exe)
& "$Ucrt\bin\gdb.exe" -batch -nx `
    -ex 'set pagination off' -ex 'set print thread-events off' `
    -ex 'handle SIGTRAP nostop noprint' `
    -ex 'run' -ex 'echo \n=== CRASH THREAD ===\n' -ex 'bt 200' `
    -ex 'echo \n=== ALL THREADS ===\n' -ex 'thread apply all bt 60' `
    --args $Exe *> $out
Pop-Location
