@echo off
rem End-to-end checks for the commentary features, logged to %TEMP%\aicut-e2e.log:
rem   1. remote API smoke test (markers, filters, ...)
rem   2. Chinese film as an episode with an excluded opening range
rem   3. episode 2 of a series with episode 1 as the "前情承接" source (not the finale)
rem   4. N more plain runs of the Chinese film (timeline-build stability), default 2
setlocal
set PYTHONIOENCODING=utf-8
cd /d %~dp0..
set ZH=C:\WuXiang\Dev\OpenMontage\downloads\Human_Traffickers_Kidnapped_Girl_Trained_Killer_Mother_Chinese_Dubbed_1080p.mp4
set EP=C:\WuXiang\Dev\REA\aicut\samples\episodes
set EXTRA=%~1
if "%EXTRA%"=="" set EXTRA=2
echo e2e start %DATE% %TIME% > %TEMP%\aicut-e2e.log
rem wait until AICut answers (up to ~2 minutes)
for /L %%i in (1,1,40) do (
  .venv\Scripts\python.exe tests\ping.py >nul 2>&1 && goto ready
  timeout /t 3 /nobreak >nul
)
:ready
echo ===== smoke_remote >> %TEMP%\aicut-e2e.log
.venv\Scripts\python.exe tests\smoke_remote.py >> %TEMP%\aicut-e2e.log 2>&1
echo ===== zh film, excluded 0:00-0:40 >> %TEMP%\aicut-e2e.log
.venv\Scripts\python.exe -u tests\smoke_commentary.py "%ZH%" recap 3 --exclude "0:00-0:40" >> %TEMP%\aicut-e2e.log 2>&1
echo ===== ep02 with prev ep01 >> %TEMP%\aicut-e2e.log
.venv\Scripts\python.exe -u tests\smoke_commentary.py "%EP%\ep02.mp4" recap 3 --prev "%EP%\ep01.mp4" --not-finale --language en >> %TEMP%\aicut-e2e.log 2>&1
for /L %%i in (1,1,%EXTRA%) do (
  echo ===== zh film, extra run %%i >> %TEMP%\aicut-e2e.log
  .venv\Scripts\python.exe -u tests\smoke_commentary.py "%ZH%" recap 3 >> %TEMP%\aicut-e2e.log 2>&1
)
echo e2e end %DATE% %TIME% >> %TEMP%\aicut-e2e.log
