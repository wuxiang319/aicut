# Build a portable AICut folder that runs without C:\msys64 or the sidecar's .venv:
#   .\scripts\package-portable.ps1 [-Out C:\path\AICut] [-Zip]
#
# Layout:
#   AICut\AICut.cmd           launcher (sets the MLT / Qt / AI paths relative to itself)
#   AICut\shotcut\            shotcut.exe + every DLL it, MLT, Qt plugins, melt and ffmpeg need
#   AICut\shotcut\lib\mlt     MLT modules,  lib\frei0r-1, lib\ladspa
#   AICut\shotcut\share\mlt   MLT presets / profiles; share\qt6\plugins, share\qt6\qml
#   AICut\sidecar\python      a copy of the sidecar's CPython with aicut_agent installed into it
#
# Not included (they stay where they are and are found through AI 设置): the local Whisper
# Python (GPU, several GB) and your config / keys in %APPDATA%\aicut.
param(
    [string]$Out = (Join-Path (Split-Path -Parent $PSScriptRoot) 'package\AICut'),
    [switch]$Zip
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Ucrt = 'C:\msys64\ucrt64'
$Dist = Join-Path $Root 'dist\shotcut'
$Sidecar = Join-Path $Root 'sidecar'
$ObjDump = Join-Path $Ucrt 'bin\objdump.exe'
if (-not (Test-Path (Join-Path $Dist 'shotcut.exe'))) { throw 'Not built yet: run scripts\build-shotcut.ps1' }
if (Get-Process shotcut -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$Out*" }) {
    throw "AICut is running from $Out; close it first"
}

Write-Host "Packaging into $Out"
if (Test-Path $Out) { Remove-Item -Recurse -Force $Out }
$App = Join-Path $Out 'shotcut'
New-Item -ItemType Directory -Force $App | Out-Null

# 1. Shotcut install tree (lib\frei0r-1 there is a junction: copy the real folder instead)
robocopy $Dist $App /E /XJ /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy dist failed ($LASTEXITCODE)" }
$copies = @(
    @("$Ucrt\lib\mlt", "$App\lib\mlt"),
    @("$Ucrt\share\mlt", "$App\share\mlt"),
    @("$Ucrt\lib\frei0r-1", "$App\lib\frei0r-1"),
    @("$Ucrt\lib\ladspa", "$App\lib\ladspa"),
    @("$Ucrt\share\qt6\plugins", "$App\share\qt6\plugins"),
    @("$Ucrt\share\qt6\qml", "$App\share\qt6\qml")
)
foreach ($c in $copies) {
    if (Test-Path $c[0]) {
        robocopy $c[0] $c[1] /E /NFL /NDL /NJH /NJS /NP | Out-Null
        if ($LASTEXITCODE -ge 8) { throw "robocopy $($c[0]) failed" }
    }
}
foreach ($exe in 'melt.exe', 'ffmpeg.exe', 'ffprobe.exe') {
    Copy-Item "$Ucrt\bin\$exe" $App -Force
}

# 2. Every DLL the binaries need, found in ucrt64\bin (recursive, system DLLs left out)
$have = @{}
Get-ChildItem $App -Filter *.dll | ForEach-Object { $have[$_.Name.ToLower()] = $true }
$queue = New-Object System.Collections.Queue
Get-ChildItem $App -Recurse -Include *.exe, *.dll | ForEach-Object { $queue.Enqueue($_.FullName) }
$seen = @{}
$added = 0
while ($queue.Count -gt 0) {
    $file = $queue.Dequeue()
    if ($seen.ContainsKey($file)) { continue }
    $seen[$file] = $true
    $deps = & $ObjDump -p $file 2>$null | Select-String 'DLL Name:\s*(\S+)' | ForEach-Object { $_.Matches[0].Groups[1].Value }
    foreach ($d in $deps) {
        $key = $d.ToLower()
        if ($have.ContainsKey($key)) { continue }
        $src = Join-Path "$Ucrt\bin" $d
        if (Test-Path $src) {
            Copy-Item $src $App
            $have[$key] = $true
            $added++
            $queue.Enqueue((Join-Path $App $d))
        } else {
            $have[$key] = $true   # Windows system DLL
        }
    }
}
Write-Host "  added $added runtime DLLs"

# 3. Python for the AI service: copy the sidecar venv's base interpreter, install the sidecar into it
$cfg = Get-Content (Join-Path $Sidecar '.venv\pyvenv.cfg')
$home_ = ($cfg | Select-String '^home\s*=\s*(.+)$').Matches[0].Groups[1].Value.Trim()
$Py = Join-Path $Out 'sidecar\python'
robocopy $home_ $Py /E /NFL /NDL /NJH /NJS /NP /XD __pycache__ | Out-Null
if ($LASTEXITCODE -ge 8) { throw "copy python failed" }
Remove-Item (Join-Path $Py 'Lib\EXTERNALLY-MANAGED') -ErrorAction SilentlyContinue
Push-Location $Sidecar
try {
    & uv pip install --quiet --python (Join-Path $Py 'python.exe') --no-cache --compile-bytecode .
    if ($LASTEXITCODE -ne 0) { throw 'uv pip install failed' }
} finally { Pop-Location }

# 4. Launcher
@'
@echo off
rem AICut portable launcher: everything is relative to this folder.
setlocal
set "AICUT=%~dp0"
set "APP=%AICUT%shotcut"
set "PATH=%APP%;%PATH%"
set "QT_PLUGIN_PATH=%APP%\share\qt6\plugins"
set "QML_IMPORT_PATH=%APP%\share\qt6\qml"
set "QML2_IMPORT_PATH=%APP%\share\qt6\qml"
set "MLT_REPOSITORY=%APP%\lib\mlt"
set "MLT_DATA=%APP%\share\mlt"
set "MLT_PROFILES_PATH=%APP%\share\mlt\profiles"
set "MLT_PRESETS_PATH=%APP%\share\mlt\presets"
set "FREI0R_PATH=%APP%\lib\frei0r-1"
set "LADSPA_PATH=%APP%\lib\ladspa"
set "AICUT_MELT=%APP%\melt.exe"
set "AICUT_SIDECAR_DIR=%AICUT%sidecar"
start "" "%APP%\shotcut.exe" %*
'@ | Set-Content -Encoding ascii (Join-Path $Out 'AICut.cmd')
@'
AICut 便携版：双击 AICut.cmd 启动。可以整个文件夹复制到别的 Windows 电脑（64 位）。

- 配置和密钥在 %APPDATA%\aicut\config.toml（AI 菜单 > AI 设置），换电脑要重新填或把这个文件一起拷过去
- 本地 Whisper（字幕、粗剪、卡点用到的 Python）不在包里：在 AI 设置 > 语音识别 指定装了 faster-whisper 的 python.exe，
  或者把语音识别引擎改成 OpenAI 兼容 API
- 自带 ffmpeg / ffprobe / melt
'@ | Set-Content -Encoding utf8 (Join-Path $Out '说明.txt')

$size = (Get-ChildItem $Out -Recurse -File | Measure-Object Length -Sum).Sum / 1MB
Write-Host ("  {0:N0} MB" -f $size)
if ($Zip) {
    $zipPath = "$Out.zip"
    if (Test-Path $zipPath) { Remove-Item $zipPath }
    Compress-Archive -Path $Out -DestinationPath $zipPath -CompressionLevel Optimal
    Write-Host "  $zipPath"
}
Write-Host "OK: $Out"
