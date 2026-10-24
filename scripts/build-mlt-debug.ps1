# Dev helper: build MLT's core library + avformat module with debug info (RelWithDebInfo)
# from build\mlt-src, so gdb shows symbols for crashes inside MLT/avformat.
# Output DLLs land in build\mlt-dbg; debug-shotcut.ps1 -MltDebug puts them in front.
$Root = Split-Path -Parent $PSScriptRoot
$Src = Join-Path $Root 'build\mlt-src'
$Out = Join-Path $Root 'build\mlt-dbg'
$env:PATH = "C:\msys64\ucrt64\bin;C:\msys64\usr\bin;C:\Windows\System32;C:\Windows"
$env:PKG_CONFIG_PATH = "C:\msys64\ucrt64\lib\pkgconfig"
$env:MSYSTEM = 'UCRT64'
$off = 'DECKLINK FREI0R GDK JACKRACK KDENLIVE NDI NORMALIZE OLDFILM OPENCV MOVIT PLUS PLUSGPL QT QT6 RESAMPLE RTAUDIO RUBBERBAND SDL1 SDL2 SOX SPATIALAUDIO VIDSTAB VORBIS XINE XML GLAXNIMATE GLAXNIMATE_QT6'
$opts = $off.Split(' ') | ForEach-Object { "-DMOD_$_=OFF" }
& cmake -S $Src -B $Out -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo -DCMAKE_PREFIX_PATH=C:/msys64/ucrt64 `
    -DMOD_AVFORMAT=ON -DBUILD_TESTING=OFF -DSWIG_PYTHON=OFF -DBUILD_DOCS=OFF -DMLT_CPP=ON @opts
if ($LASTEXITCODE -ne 0) { throw "configure failed" }
& cmake --build $Out --parallel 16
if ($LASTEXITCODE -ne 0) { throw "build failed" }
Get-ChildItem (Join-Path $Out 'out') -Recurse -Include 'libmlt-7.dll', 'libmlt++-7.dll', 'libmltavformat.dll', 'libmltcore.dll' |
    Select-Object FullName, Length
