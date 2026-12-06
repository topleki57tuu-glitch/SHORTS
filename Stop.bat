@echo off
title AI Shorts Factory · Stop
cd /d "%~dp0"

echo ===================================================
echo Stopping AI Shorts Factory and cleaning up...
echo ===================================================

REM 1. Stop any running watchdog PowerShell scripts
echo [1/3] Terminating background watchdogs...
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='powershell.exe'\" | Where-Object { $_.CommandLine -match 'watchdog\.ps1' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

REM 2. Stop any running main.py and dashboard.py instances
echo [2/3] Terminating Python instances (main.py, dashboard.py)...
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -match 'main\.py' -or $_.CommandLine -match 'dashboard\.py' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

REM 3. Stop orphaned FFmpeg instances that might lock output files
echo [3/3] Terminating orphaned FFmpeg processes...
taskkill /f /im ffmpeg.exe >nul 2>&1

echo ===================================================
echo Cleanup complete. You can now start the pipeline fresh.
echo ===================================================
pause
