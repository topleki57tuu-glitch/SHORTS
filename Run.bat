@echo off
REM Launch AI Shorts Factory (pipeline + dashboard) and open the UI.
title AI Shorts Factory · Run
cd /d "%~dp0"

REM Open browser after a short delay.
start "" powershell -NoProfile -Command "Start-Sleep -Seconds 3; Start-Process 'http://127.0.0.1:8765'"

C:\Python\python.exe main.py
