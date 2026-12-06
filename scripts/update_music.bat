@echo off
setlocal
cd /d "%~dp0\.."
echo ========================================
echo  AI Shorts Factory - Update Music
echo ========================================
echo.
echo Put new background tracks into:
echo   assets\music_incoming\
echo.
python scripts\update_music.py
echo.
pause
