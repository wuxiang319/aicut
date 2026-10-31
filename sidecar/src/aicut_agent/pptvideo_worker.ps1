# PowerPoint (COM) worker for AI > PPT 转解说视频. Windows PowerShell 5.1 + Microsoft PowerPoint.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File pptvideo_worker.ps1 <request.json>
#
# request.json (UTF-8): {"action": "check" | "inspect" | "states" | "video", "pptx": ..., "result": <path>, ...}
#   inspect {out_dir, width}            -> slide PNGs + slide size + shapes (id, name, text, bounds) + notes
#   states  {width, slides: [{index, out_dir, cues: [[shape ids]...]}]}
#                                       -> per slide state_00.png (cue shapes hidden) .. state_NN.png (cues 1..N shown)
#   video   {out, save_copy, height, fps, quality, slides: [{index, duration, transition, transition_duration,
#            effects: [{ids, effect, direction, delay, duration, emphasis}]}]}
#                                       -> silent MP4 with native animations (PowerPoint CreateVideo)
# Progress lines on stdout: "PROGRESS <0..100> <ascii message>". The result goes to request.result (UTF-8 JSON).
param([string]$RequestPath)
$ErrorActionPreference = 'Stop'

function Write-Result($obj) {
    $json = $obj | ConvertTo-Json -Depth 8 -Compress
    [IO.File]::WriteAllText($script:req.result, $json, (New-Object Text.UTF8Encoding $false))
}
function Progress([double]$p, [string]$msg) { Write-Output ("PROGRESS {0:0.0} {1}" -f $p, $msg) }

$script:req = Get-Content -LiteralPath $RequestPath -Raw -Encoding UTF8 | ConvertFrom-Json
$app = $null
$pres = $null
try {
    try {
        $app = New-Object -ComObject PowerPoint.Application
    } catch {
        Write-Result @{ ok = $false; error = "没有找到 Microsoft PowerPoint（需要安装 Office 的 PowerPoint 2016 或更新版本）" }
        exit 0
    }
    if ($req.action -eq 'check') {
        Write-Result @{ ok = $true; version = [string]$app.Version }
        exit 0
    }
    # ReadOnly, not Untitled, no window: nothing is ever written back to the user's file
    $pres = $app.Presentations.Open([string]$req.pptx, -1, 0, 0)
    $sw = [double]$pres.PageSetup.SlideWidth
    $sh = [double]$pres.PageSetup.SlideHeight

    function Export-Slide($slide, [string]$png, [int]$W, [int]$H) {
        # Slide.Export sometimes fails on a window-less presentation ("error while saving"): retry, then go
        # through a temporary copy of the single slide.
        for ($try = 1; $try -le 3; $try++) {
            try { $slide.Export($png, 'PNG', $W, $H); if ((Get-Item -LiteralPath $png).Length -gt 0) { return } } catch {}
            Start-Sleep -Milliseconds 400
        }
        $tmp = $app.Presentations.Add(0)
        try {
            $tmp.PageSetup.SlideWidth = $sw; $tmp.PageSetup.SlideHeight = $sh
            $slide.Copy(); Start-Sleep -Milliseconds 300
            $null = $tmp.Slides.Paste()
            $tmp.Slides.Item(1).Export($png, 'PNG', $W, $H)
        } finally { $tmp.Close() }
    }
    function Get-Bounds($s) {
        return @{ x = [Math]::Round([double]$s.Left / $sw, 4); y = [Math]::Round([double]$s.Top / $sh, 4)
                  w = [Math]::Round([double]$s.Width / $sw, 4); h = [Math]::Round([double]$s.Height / $sh, 4) }
    }
    $script:idmap = @{}
    function Get-ShapeById($slide, $id) {
        $id = [int]$id
        if ($script:idmap.ContainsKey($id)) { $id = $script:idmap[$id] }
        foreach ($s in $slide.Shapes) { if ($s.Id -eq $id) { return $s } }
        return $null
    }
    function Expand-Groups($slide, $ids) {
        # Shapes inside a group cannot be animated or hidden on their own: ungroup (in memory only,
        # the file is open read-only) the groups whose items are used; the items keep their ids.
        # Ungroup may give the items new ids: map the old ones (same order as GroupItems).
        foreach ($gid in @($ids)) {
            $g = Get-ShapeById $slide ([int]$gid)
            if (-not $g -or [int]$g.Type -ne 6) { continue }
            # GroupItems lists the leaf shapes (also of nested groups): ungroup all levels, then match
            # every leaf by name and position
            $old = @()
            foreach ($it in $g.GroupItems) {
                $old += @{ id = [int]$it.Id; key = ('{0}|{1:0}|{2:0}|{3:0}|{4:0}' -f $it.Name, $it.Left, $it.Top, $it.Width, $it.Height) }
            }
            try {
                $todo = @($g.Ungroup())
                $leaves = @()
                while ($todo.Count) {
                    $next = @()
                    foreach ($r in $todo) {
                        foreach ($x in @($r)) {
                            if ([int]$x.Type -eq 6) { $next += @($x.Ungroup()) } else { $leaves += $x }
                        }
                    }
                    $todo = $next
                }
                $byKey = @{}
                foreach ($x in $leaves) {
                    $byKey[('{0}|{1:0}|{2:0}|{3:0}|{4:0}' -f $x.Name, $x.Left, $x.Top, $x.Width, $x.Height)] = [int]$x.Id
                }
                foreach ($o in $old) { if ($byKey.ContainsKey($o.key)) { $script:idmap[$o.id] = $byKey[$o.key] } }
            } catch {}
        }
    }
    function Get-ShapeText($s) {
        $parts = @()
        try { if ($s.HasTextFrame -and $s.TextFrame.HasText) { $parts += $s.TextFrame.TextRange.Text } } catch {}
        try {
            if ($s.HasTable) {
                $t = $s.Table
                for ($r = 1; $r -le $t.Rows.Count; $r++) {
                    $row = @()
                    for ($c = 1; $c -le $t.Columns.Count; $c++) { $row += $t.Cell($r, $c).Shape.TextFrame.TextRange.Text }
                    $parts += ($row -join ' | ')
                }
            }
        } catch {}
        try { if ($s.Type -eq 6) { foreach ($g in $s.GroupItems) { $parts += (Get-ShapeText $g) } } } catch {}
        try { if ($s.HasSmartArt) { foreach ($n in $s.SmartArt.AllNodes) { $parts += $n.TextFrame2.TextRange.Text } } } catch {}
        try { if ($s.HasChart -and $s.Chart.HasTitle) { $parts += ('[图表] ' + $s.Chart.ChartTitle.Text) } } catch {}
        return (($parts | Where-Object { $_ }) -join "`n")
    }

    if ($req.action -eq 'inspect') {
        $out = [string]$req.out_dir
        New-Item -ItemType Directory -Force -Path $out | Out-Null
        $W = [int]$req.width
        $H = [int][Math]::Round($W * $sh / $sw)
        $slides = @()
        $n = $pres.Slides.Count
        # images first: Slide.Export can fail after the shapes of a slide were read through COM
        for ($i = 1; $i -le $n; $i++) {
            Progress (50.0 * ($i - 1) / [Math]::Max(1, $n)) "slide image $i/$n"
            Export-Slide $pres.Slides.Item($i) (Join-Path $out ('slide_{0:D2}.png' -f $i)) $W $H
        }
        for ($i = 1; $i -le $n; $i++) {
            $slide = $pres.Slides.Item($i)
            Progress (50.0 + 50.0 * ($i - 1) / [Math]::Max(1, $n)) "slide $i/$n"
            $png = Join-Path $out ('slide_{0:D2}.png' -f $i)
            $notes = ''
            try { $notes = [string]$slide.NotesPage.Shapes.Placeholders(2).TextFrame.TextRange.Text } catch {}
            $shapes = @()
            $title = ''
            foreach ($s in $slide.Shapes) {
                $ph = 0
                try { if ($s.Type -eq 14) { $ph = [int]$s.PlaceholderFormat.Type } } catch {}
                if ($ph -in 13, 15, 16) { continue }   # slide number, footer, date
                $text = Get-ShapeText $s
                if ($s.Type -eq 14 -and -not $text -and -not $s.HasChart -and -not $s.HasTable) { continue } # empty placeholder
                $b = Get-Bounds $s
                if ($b.w -le 0.004 -and $b.h -le 0.004) { continue }
                if ($b.x -ge 1 -or $b.y -ge 1 -or ($b.x + $b.w) -le 0 -or ($b.y + $b.h) -le 0) { continue }
                $isTitle = $ph -in 1, 3
                if ($isTitle -and -not $title) { $title = $text }
                $kind = switch ([int]$s.Type) { 13 { 'picture' } 3 { 'chart' } 19 { 'table' } 6 { 'group' } 24 { 'smartart' } 16 { 'media' } default { 'shape' } }
                try { if ($s.HasChart) { $kind = 'chart' } elseif ($s.HasTable) { $kind = 'table' } elseif ($s.HasSmartArt) { $kind = 'smartart' } } catch {}
                $children = @()
                if ([int]$s.Type -eq 6) {
                    foreach ($g in $s.GroupItems) {
                        $gb = Get-Bounds $g
                        $children += [ordered]@{ id = [int]$g.Id; text = (Get-ShapeText $g); x = $gb.x; y = $gb.y; w = $gb.w; h = $gb.h }
                    }
                }
                $shapes += [ordered]@{ id = [int]$s.Id; name = [string]$s.Name; kind = $kind; text = $text; title = $isTitle
                    x = $b.x; y = $b.y; w = $b.w; h = $b.h; children = $children }
            }
            $slides += [ordered]@{ index = $i; hidden = [bool]($slide.SlideShowTransition.Hidden -eq -1); title = $title
                notes = $notes; image = $png; shapes = $shapes }
        }
        Write-Result ([ordered]@{ ok = $true; slide_width = $sw; slide_height = $sh; width = $W; height = $H; slides = $slides })
        exit 0
    }

    if ($req.action -eq 'states') {
        $W = [int]$req.width
        $H = [int][Math]::Round($W * $sh / $sw)
        $done = 0
        $total = 0
        foreach ($p in $req.slides) { $total += 1 + @($p.cues).Count }
        $made = @()
        foreach ($p in $req.slides) {
            $slide = $pres.Slides.Item([int]$p.index)
            New-Item -ItemType Directory -Force -Path ([string]$p.out_dir) | Out-Null
            Expand-Groups $slide $p.ungroup
            $all = @()
            foreach ($cue in $p.cues) { foreach ($id in @($cue)) { $all += [int]$id } }
            foreach ($id in $all) { $s = Get-ShapeById $slide $id; if ($s) { $s.Visible = 0 } }
            $files = @()
            $png = Join-Path ([string]$p.out_dir) 'state_00.png'
            Export-Slide $slide $png $W $H; $files += $png
            $k = 0
            foreach ($cue in $p.cues) {
                $k++
                foreach ($id in @($cue)) { $s = Get-ShapeById $slide ([int]$id); if ($s) { $s.Visible = -1 } }
                $png = Join-Path ([string]$p.out_dir) ('state_{0:D2}.png' -f $k)
                Export-Slide $slide $png $W $H; $files += $png
                $done++
                Progress (100.0 * $done / [Math]::Max(1, $total)) "slide $($p.index) state $k"
            }
            $made += [ordered]@{ index = [int]$p.index; files = $files }
        }
        Write-Result ([ordered]@{ ok = $true; slides = $made })
        exit 0
    }

    if ($req.action -eq 'video') {
        $keep = @{}
        foreach ($p in $req.slides) { $keep[[int]$p.index] = $p }
        $warnings = @()
        foreach ($slide in $pres.Slides) {
            $i = [int]$slide.SlideIndex
            $t = $slide.SlideShowTransition
            if (-not $keep.ContainsKey($i)) { $t.Hidden = -1; continue }
            $p = $keep[$i]
            $t.Hidden = 0
            $seq = $slide.TimeLine.MainSequence
            for ($k = $seq.Count; $k -ge 1; $k--) { $seq.Item($k).Delete() }
            Expand-Groups $slide $p.ungroup
            try { $t.EntryEffect = [int]$p.transition } catch { try { $t.EntryEffect = 1793 } catch {} }
            try { $t.Duration = [double]$p.transition_duration } catch {}
            $t.AdvanceOnClick = 0
            $t.AdvanceOnTime = -1
            $t.AdvanceTime = [double]$p.duration
            foreach ($e in $p.effects) {
                foreach ($id in @($e.ids)) {
                    $s = Get-ShapeById $slide ([int]$id)
                    if (-not $s) { continue }
                    try {
                        $fx = $seq.AddEffect($s, [int]$e.effect, 0, 2)   # level: whole shape, trigger: with previous
                    } catch {
                        $fx = $seq.AddEffect($s, 10, 0, 2)               # fade
                    }
                    try { if ($e.direction) { $fx.EffectParameters.Direction = [int]$e.direction } } catch {}
                    $fx.Timing.Duration = [double]$e.duration
                    $fx.Timing.TriggerDelayTime = [double]$e.delay
                    if ($e.emphasis) {
                        try {
                            $em = $seq.AddEffect($s, 59, 0, 2)               # grow / shrink, then back
                            $em.EffectParameters.Size = 108
                            $em.Timing.Duration = 0.45
                            $em.Timing.AutoReverse = -1
                            $em.Timing.TriggerDelayTime = [double]$e.delay + [double]$e.duration + 0.15
                        } catch { $warnings += "emphasis failed on slide $i" }
                    }
                }
            }
        }
        if ($req.save_copy) { try { $pres.SaveCopyAs([string]$req.save_copy) } catch { $warnings += "save copy failed: $($_.Exception.Message)" } }
        if (Test-Path -LiteralPath ([string]$req.out)) { Remove-Item -LiteralPath ([string]$req.out) -Force }
        $pres.CreateVideo([string]$req.out, -1, 5, [int]$req.height, [int]$req.fps, [int]$req.quality)
        $expected = [double]$req.expected_seconds
        $t0 = Get-Date
        while ($true) {
            Start-Sleep -Seconds 2
            $st = [int]$pres.CreateVideoStatus      # 1 in progress, 2 queued, 3 done, 4 failed
            if ($st -eq 3) { break }
            if ($st -eq 4) { Write-Result @{ ok = $false; error = 'PowerPoint 导出视频失败（CreateVideoStatus = failed）' }; exit 0 }
            $el = ((Get-Date) - $t0).TotalSeconds
            if ($expected -gt 0) { Progress ([Math]::Min(99, 100.0 * $el / ($expected * 1.15))) "exporting $([int]$el)s" }
        }
        Write-Result ([ordered]@{ ok = $true; video = [string]$req.out; warnings = $warnings })
        exit 0
    }
    Write-Result @{ ok = $false; error = "unknown action $($req.action)" }
} catch {
    Write-Result @{ ok = $false; error = ("PowerPoint 操作失败：" + $_.Exception.Message + " (line " + $_.InvocationInfo.ScriptLineNumber + ")") }
} finally {
    if ($pres) { try { $pres.Close() } catch {} }
    if ($app -and $app.Presentations.Count -eq 0) { try { $app.Quit() } catch {} }
    if ($pres) { [void][Runtime.InteropServices.Marshal]::ReleaseComObject($pres) }
    if ($app) { [void][Runtime.InteropServices.Marshal]::ReleaseComObject($app) }
}
