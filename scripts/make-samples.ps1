# Regenerate the test media in samples\ (not stored in git).
#   clip_a.mp4 (10s test pattern + 440Hz), clip_b.mp4 (6s bars + 660Hz),
#   still.png, tone.wav, speech_zh.mp4 (Chinese narration via Edge TTS, needs internet)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$S = Join-Path $Root 'samples'
New-Item -ItemType Directory -Force $S | Out-Null
$ff = (Get-Command ffmpeg -ErrorAction SilentlyContinue).Source
if (-not $ff) { $ff = 'C:\msys64\ucrt64\bin\ffmpeg.exe'; $env:PATH = "C:\msys64\ucrt64\bin;$env:PATH" }
$q = @('-hide_banner', '-loglevel', 'error', '-y')
& $ff @q -f lavfi -i 'testsrc2=size=1280x720:rate=30:duration=10' -f lavfi -i 'sine=frequency=440:duration=10' -c:v libx264 -pix_fmt yuv420p -c:a aac -shortest "$S\clip_a.mp4"
& $ff @q -f lavfi -i 'smptebars=size=1280x720:rate=30:duration=6' -f lavfi -i 'sine=frequency=660:duration=6' -c:v libx264 -pix_fmt yuv420p -c:a aac -shortest "$S\clip_b.mp4"
& $ff @q -f lavfi -i 'mandelbrot=size=1280x720' -frames:v 1 "$S\still.png"
& $ff @q -f lavfi -i 'sine=frequency=220:duration=8' "$S\tone.wav"
$env:PYTHONIOENCODING = 'utf-8'
& (Join-Path $Root 'sidecar\.venv\Scripts\python.exe') (Join-Path $Root 'sidecar\tests\make_speech_sample.py')
Get-ChildItem $S | Select-Object Name, Length
