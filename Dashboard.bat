@echo off
REM Launch AI Shorts Factory Dashboard and open it in the default browser.
title AI Shorts Factory · Dashboard
cd /d "%~dp0"

REM If already running on :8765, just open the browser and exit.
powershell -NoProfile -Command "try { (Invoke-WebRequest -UseBasicParsing -TimeoutSec 1 http://127.0.0.1:8765/api/stats).StatusCode } catch { exit 1 }" >nul 2>&1
if %ERRORLEVEL%==0 (
    start "" "http://127.0.0.1:8765"
    exit /b 0
)

REM Open browser after a short delay so server has time to bind.
start "" powershell -NoProfile -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:8765'"

REM Run dashboard in this window (Ctrl+C to stop).
C:\Python\python.exe dashboard.py
