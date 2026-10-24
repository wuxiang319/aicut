# Dev helper: discard the current (test) project and close Shotcut cleanly, so the
# next start does not show the autosave-recovery dialog. Unsaved work is LOST.
$Py = Join-Path (Split-Path -Parent $PSScriptRoot) 'sidecar\.venv\Scripts\python.exe'
$code = @'
import asyncio
from aicut_agent.client import ShotcutClient
async def main():
    async with ShotcutClient(timeout=10) as sc:
        await sc.call("project.new", force=True)
asyncio.run(main())
'@
& $Py -c $code 2>$null
Get-Process shotcut -ErrorAction SilentlyContinue | ForEach-Object { [void]$_.CloseMainWindow() }
Start-Sleep -Seconds 4
Get-Process shotcut -ErrorAction SilentlyContinue | Stop-Process -Force
