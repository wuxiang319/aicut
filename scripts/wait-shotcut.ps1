# Wait until a freshly started AICut answers on its remote API (dev helper).
#   .\wait-shotcut.ps1 [-OldPid <pid>] [-TimeoutSec 120]
param([int]$OldPid = 0, [int]$TimeoutSec = 120)
$info = Join-Path $env:LOCALAPPDATA 'Meltytech\Shotcut\aicut-remote.json'
$sidecar = Join-Path (Split-Path -Parent $PSScriptRoot) 'sidecar'
$py = Join-Path $sidecar '.venv\Scripts\python.exe'
$probe = Join-Path $sidecar 'tests\ping.py'
$deadline = (Get-Date).AddSeconds($TimeoutSec)
while ((Get-Date) -lt $deadline) {
    Start-Sleep 2
    $j = Get-Content $info -ErrorAction SilentlyContinue | ConvertFrom-Json
    if (-not $j -or $j.pid -eq $OldPid) { continue }
    $out = & $py $probe 2>$null
    if ($LASTEXITCODE -eq 0 -and "$out".Trim() -eq "$($j.pid)") { "AICut ready, pid $($j.pid)"; exit 0 }
}
"AICut not ready after $TimeoutSec s"; exit 1
