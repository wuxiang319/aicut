# Starts the portable package with a PATH that has no MSYS2 / conda on it, waits for the editor
# and the AI service, and reports any module loaded from outside the package or Windows.
#   .\scripts\check-portable.ps1 [-Pkg C:\path\AICut]
param([string]$Pkg = (Join-Path (Split-Path -Parent $PSScriptRoot) 'package\AICut'))
$ErrorActionPreference = 'Stop'
if (Get-Process shotcut -ErrorAction SilentlyContinue) { throw 'close AICut first' }
$py = Join-Path $Pkg 'sidecar\python\python.exe'
& $py -c "import aicut_agent, starlette, httpx, mcp; print('python ok', aicut_agent.__file__)"
$clean = "$env:WINDIR\System32;$env:WINDIR;$env:WINDIR\System32\WindowsPowerShell\v1.0"
$psi = New-Object System.Diagnostics.ProcessStartInfo 'cmd.exe', "/c `"$Pkg\AICut.cmd`""
$psi.UseShellExecute = $false
$psi.EnvironmentVariables['PATH'] = $clean
foreach ($k in 'QT_PLUGIN_PATH', 'QML_IMPORT_PATH', 'MLT_REPOSITORY', 'MLT_DATA', 'AICUT_SIDECAR_DIR', 'PYTHONHOME', 'PYTHONPATH', 'CONDA_PREFIX') {
    $psi.EnvironmentVariables.Remove($k)
}
[System.Diagnostics.Process]::Start($psi) | Out-Null
$p = $null
for ($i = 0; $i -lt 60 -and -not $p; $i++) { Start-Sleep 1; $p = Get-Process shotcut -ErrorAction SilentlyContinue | Select-Object -First 1 }
if (-not $p) { throw 'shotcut did not start' }
Start-Sleep 20
$p = Get-Process -Id $p.Id
"shotcut pid $($p.Id), window '$($p.MainWindowTitle)'"
$outside = $p.Modules | Where-Object { $_.FileName -notlike "$Pkg*" -and $_.FileName -notlike "$env:WINDIR*" } | Select-Object -ExpandProperty FileName
"modules outside the package / Windows: $(@($outside).Count)"
$outside | Select-Object -First 15
$svc = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like '*aicut_agent.service*' }
"AI service: " + $(if ($svc) { $svc.ExecutablePath } else { 'not running' })
