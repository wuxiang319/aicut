# Launch the locally built Shotcut with the MSYS2 UCRT64 runtime on PATH.
# Extra arguments are passed through to shotcut.exe (e.g. a project file).

$Root = Split-Path -Parent $PSScriptRoot
$Exe  = Join-Path $Root 'dist\shotcut\shotcut.exe'
$Ucrt = 'C:\msys64\ucrt64'

if (-not (Test-Path $Exe)) { throw "Not built yet: run scripts\build-shotcut.ps1" }

# Qt, MLT, FFmpeg DLLs live in ucrt64\bin; MLT finds plugins in ucrt64\lib\mlt
# relative to libmlt-7.dll, and Qt finds plugins/QML via its built-in prefix.
$env:PATH = "$Ucrt\bin;$env:PATH"
$env:QT_PLUGIN_PATH = "$Ucrt\share\qt6\plugins"
$env:QML_IMPORT_PATH = "$Ucrt\share\qt6\qml"
# MLT on Windows derives lib\mlt from the exe location, which is wrong for this
# layout. The aicut fork passes MLT_REPOSITORY to Mlt::Factory::init().
$env:MLT_REPOSITORY    = "$Ucrt\lib\mlt"
$env:MLT_DATA          = "$Ucrt\share\mlt"
$env:MLT_PROFILES_PATH = "$Ucrt\share\mlt\profiles"
$env:MLT_PRESETS_PATH  = "$Ucrt\share\mlt\presets"
$env:FREI0R_PATH       = "$Ucrt\lib\frei0r-1"
# Export / audio-extraction jobs run melt; MSYS2's melt finds its own plugins.
$env:AICUT_MELT        = "$Ucrt\bin\melt.exe"
# The AI sidecar service that Shotcut starts (AI menu).
$env:AICUT_SIDECAR_DIR = Join-Path $Root 'sidecar'
$env:LADSPA_PATH       = "$Ucrt\lib\ladspa"

$startArgs = @{ FilePath = $Exe; WorkingDirectory = (Split-Path $Exe) }
if ($args.Count -gt 0) { $startArgs.ArgumentList = $args }
Start-Process @startArgs
