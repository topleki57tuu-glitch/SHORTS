' Launch the AI Shorts Factory watchdog fully hidden (no console flash).
' Used for Windows auto-start: a copy/shortcut of this lives in the user's
' Startup folder, so the watchdog (and thus main.py) comes up at logon and
' survives reboots. The watchdog itself handles crash-restart + health.
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = "D:\SHORTS"
sh.Run "powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""D:\SHORTS\scripts\watchdog.ps1""", 0, False
