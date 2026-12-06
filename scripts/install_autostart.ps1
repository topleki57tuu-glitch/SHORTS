# Registers a Windows Task Scheduler entry that:
#   - runs at user logon
#   - restarts every 1 min on failure (up to 999 times)
#   - runs hidden (no console window)
#   - executes scripts\autostart.bat
#
# Run from PowerShell (no admin needed for "current user" tasks):
#   powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1
#
# To remove later:
#   schtasks /Delete /TN "ShortsFactory" /F

$TaskName = "ShortsFactory"
$BatPath  = "D:\SHORTS\scripts\autostart.bat"

if (-not (Test-Path $BatPath)) {
    Write-Error "autostart.bat not found at $BatPath"
    exit 1
}

# Remove existing task if present
schtasks /Query /TN $TaskName 2>$null | Out-Null
if ($LASTEXITCODE -eq 0) {
    Write-Host "Removing existing task..."
    schtasks /Delete /TN $TaskName /F | Out-Null
}

# Build action: run bat hidden via cmd
$Action    = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$BatPath`""
$Trigger   = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERNAME"
$Principal = New-ScheduledTaskPrincipal -UserId "$env:USERNAME" -LogonType Interactive -RunLevel Limited
$Settings  = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Days 0) `
    -Hidden

Register-ScheduledTask -TaskName $TaskName `
    -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings `
    -Description "AI Shorts Factory pipeline auto-start" | Out-Null

Write-Host "OK - Task '$TaskName' registered." -ForegroundColor Green
Write-Host ""
Write-Host "It will start automatically the next time you log in." -ForegroundColor Cyan
Write-Host "To start it RIGHT NOW, run:" -ForegroundColor Cyan
Write-Host "    schtasks /Run /TN $TaskName"
Write-Host ""
Write-Host "Logs go to: logs\autostart.log"
Write-Host "To stop:    schtasks /End /TN $TaskName"
Write-Host "To remove:  schtasks /Delete /TN $TaskName /F"

