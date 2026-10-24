# Report MLT plugins in MSYS2 UCRT64 whose DLL dependencies are missing.
$Ucrt = 'C:\msys64\ucrt64'
$objdump = Join-Path $Ucrt 'bin\objdump.exe'
$seen = @{}

function Get-MissingDeps([string]$dll, [int]$depth = 0) {
    $out = @()
    if ($depth -gt 6) { return $out }
    $names = & $objdump -p $dll 2>$null | Select-String 'DLL Name: (.+)' |
        ForEach-Object { $_.Matches[0].Groups[1].Value.Trim() }
    foreach ($n in $names) {
        $key = $n.ToLower()
        if ($seen.ContainsKey($key)) { if ($seen[$key] -eq 'missing') { $out += $n }; continue }
        $local = Join-Path "$Ucrt\bin" $n
        if (Test-Path $local) { $seen[$key] = 'ok'; $out += Get-MissingDeps $local ($depth + 1) }
        elseif (Test-Path (Join-Path "$env:WINDIR\System32" $n)) { $seen[$key] = 'ok' }
        elseif ($n -match '^(api-ms-|ext-ms-)') { $seen[$key] = 'ok' }
        else { $seen[$key] = 'missing'; $out += $n }
    }
    return $out
}

Get-ChildItem "$Ucrt\lib\mlt\*.dll" | ForEach-Object {
    $m = Get-MissingDeps $_.FullName | Sort-Object -Unique
    '{0,-28} {1}' -f $_.Name, $(if ($m) { 'MISSING: ' + ($m -join ', ') } else { 'ok' })
}
