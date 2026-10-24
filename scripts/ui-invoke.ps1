# Dev helper: open a Shotcut menu item through Windows UI Automation, then screenshot.
#   .\ui-invoke.ps1 -Menu "AI" -Item "AI 设置…" -Out shot.png
param([string]$Menu, [string]$Item, [string]$Out, [int]$WaitMs = 2500)
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Windows.Forms, System.Drawing
$p = Get-Process shotcut | Where-Object MainWindowTitle -like '*Shotcut*' | Select-Object -First 1
$root = [System.Windows.Automation.AutomationElement]::FromHandle($p.MainWindowHandle)
$byName = { param($n) New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, $n) }
$menuEl = $root.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (& $byName $Menu))
if (-not $menuEl) { throw "menu '$Menu' not found" }
$ec = $menuEl.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern)
$ec.Expand()
Start-Sleep -Milliseconds 800
if ($Item) {
    $desk = [System.Windows.Automation.AutomationElement]::RootElement
    $itemEl = $desk.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (& $byName $Item))
    if (-not $itemEl) { throw "item '$Item' not found" }
    # Note: items that open a modal dialog block this call until the dialog closes,
    # so run the script in the background and screenshot separately.
    $itemEl.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
}
Start-Sleep -Milliseconds $WaitMs
$b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height
[System.Drawing.Graphics]::FromImage($bmp).CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size)
$bmp.Save($Out)
Write-Host "saved $Out"
