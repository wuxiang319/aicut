@echo off
rem Stress test for the timeline build: N replays of the visual-track placement, then
rem M full commentary runs. Results go to %TEMP%\aicut-stress.log.
rem   tests\stress_commentary.cmd <video> [replays=10] [runs=2]
setlocal
set PYTHONIOENCODING=utf-8
set VIDEO=%~1
set REPLAYS=%~2
if "%REPLAYS%"=="" set REPLAYS=10
set RUNS=%~3
if "%RUNS%"=="" set RUNS=2
cd /d %~dp0..
echo stress start %DATE% %TIME% > %TEMP%\aicut-stress.log
for /L %%i in (1,1,%REPLAYS%) do (
  .venv\Scripts\python.exe tests\repro_place.py >> %TEMP%\aicut-stress.log 2>&1
)
for /L %%i in (1,1,%RUNS%) do (
  .venv\Scripts\python.exe -u tests\smoke_commentary.py "%VIDEO%" recap 3 >> %TEMP%\aicut-stress.log 2>&1
)
echo stress end %DATE% %TIME% >> %TEMP%\aicut-stress.log
