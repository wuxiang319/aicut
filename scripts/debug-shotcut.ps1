# Run the locally built Shotcut under gdb (MSYS2 UCRT64) and write all thread
# backtraces to $env:TEMP\aicut-gdb.txt when it crashes. Run it in the background.
#   powershell -File scripts\debug-shotcut.ps1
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
# Act as the watchdog child directly so gdb sees the real process.
$env:SHOTCUT_WATCHDOG  = '1'
$env:QSG_RHI_BACKEND   = 'd3d11'
$out = Join-Path $env:TEMP 'aicut-gdb.txt'
Push-Location (Split-Path $Exe)
& "$Ucrt\bin\gdb.exe" -batch -nx `
    -ex 'set pagination off' -ex 'set print thread-events off' `
    -ex 'handle SIGTRAP nostop noprint' `
    -ex 'run' -ex 'echo \n=== CRASH THREAD ===\n' -ex 'bt 40' `
    -ex 'echo \n=== ALL THREADS ===\n' -ex 'thread apply all bt 25' `
    --args $Exe *> $out
Pop-Location
