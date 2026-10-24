@echo off
rem Double-click to start AICut (Shotcut + AI service).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\run-shotcut.ps1" %*
