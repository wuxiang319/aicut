# Dev helper: type a message into the AI 助手 panel and press 发送 via UI Automation.
param([string]$Text)
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Windows.Forms
$A = [System.Windows.Automation.AutomationElement]
$p = Get-Process shotcut | Where-Object MainWindowTitle -like '*Shotcut*' | Select-Object -First 1
$root = $A::FromHandle($p.MainWindowHandle)
$edit = New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::Edit)
$send = $root.FindFirst('Descendants', (New-Object System.Windows.Automation.PropertyCondition($A::NameProperty, '发送')))
if (-not $send) { throw 'send button not found (is the AI 助手 panel open?)' }
# The input is the Edit control closest to (and left of) the send button.
$sr = $send.Current.BoundingRectangle
$box = $root.FindAll('Descendants', $edit) | Where-Object { $r = $_.Current.BoundingRectangle; $r.Right -le $sr.Left + 5 -and $r.Bottom -ge $sr.Top -and $r.Top -le $sr.Bottom } | Select-Object -First 1
if (-not $box) { throw 'input box not found' }
$box.SetFocus()
Start-Sleep -Milliseconds 300
[System.Windows.Forms.Clipboard]::SetText($Text)
[System.Windows.Forms.SendKeys]::SendWait('^a^v')
Start-Sleep -Milliseconds 300
$send.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
Write-Host 'sent'
