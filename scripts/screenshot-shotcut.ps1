# Bring the Shotcut main window to the front and save a screenshot (dev helper).
param([string]$Out = (Join-Path (Split-Path -Parent $PSScriptRoot) 'screen-ui.png'))

Add-Type @"
using System; using System.Runtime.InteropServices;
public class AicutWin {
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
}
"@
Add-Type -AssemblyName System.Windows.Forms, System.Drawing

$p = Get-Process shotcut -ErrorAction SilentlyContinue | Where-Object MainWindowTitle -like '*Shotcut*' | Select-Object -First 1
if (-not $p) { throw 'Shotcut window not found' }
[void][AicutWin]::ShowWindow($p.MainWindowHandle, 3)   # SW_MAXIMIZE
[void][AicutWin]::SetForegroundWindow($p.MainWindowHandle)
Start-Sleep -Milliseconds 1500

$b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size)
$bmp.Save($Out)
Write-Host "saved $Out"
