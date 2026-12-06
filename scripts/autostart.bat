@echo off
REM Auto-start wrapper for AI Shorts Factory pipeline.
REM Restarts main.py forever — pipeline crashes (heap corruption, OOM, etc.) get auto-recovered.

chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

cd /d "D:\SHORTS"

if not exist "logs" mkdir logs

:loop
echo. >> logs\autostart.log
echo ====== Pipeline started at %DATE% %TIME% ====== >> logs\autostart.log

C:\Python\python.exe main.py >> logs\autostart.log 2>&1

echo ====== Pipeline exited at %DATE% %TIME% (code %ERRORLEVEL%) — restarting in 30s ====== >> logs\autostart.log

REM Wait 30s before restarting so we don't burn CPU on a tight crash loop.
ping -n 31 127.0.0.1 >nul

goto loop

