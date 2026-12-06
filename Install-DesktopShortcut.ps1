# Creates desktop shortcuts for starting, stopping, and viewing the dashboard of the AI Shorts Factory.
# Usage: powershell -ExecutionPolicy Bypass -File .\Install-DesktopShortcut.ps1

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$desktop = [Environment]::GetFolderPath('Desktop')
$ws = New-Object -ComObject WScript.Shell

# 1. Dashboard Shortcut
$targetDash = Join-Path $here 'Dashboard.bat'
$linkDash = Join-Path $desktop 'AI Shorts Dashboard.lnk'
$scDash = $ws.CreateShortcut($linkDash)
$scDash.TargetPath = $targetDash
$scDash.WorkingDirectory = $here
$scDash.IconLocation = "$env:SystemRoot\System32\SHELL32.dll,167"
$scDash.Description = 'AI Shorts Factory · Dashboard'
$scDash.Save()
Write-Host "Shortcut created: $linkDash"

# 2. Start Pipeline Shortcut
$targetStart = Join-Path $here 'Run.bat'
$linkStart = Join-Path $desktop 'AI Shorts Start Pipeline.lnk'
$scStart = $ws.CreateShortcut($linkStart)
$scStart.TargetPath = $targetStart
$scStart.WorkingDirectory = $here
$scStart.IconLocation = "$env:SystemRoot\System32\SHELL32.dll,243"
$scStart.Description = 'AI Shorts Factory · Start Pipeline'
$scStart.Save()
Write-Host "Shortcut created: $linkStart"

# 3. Stop Pipeline Shortcut
$targetStop = Join-Path $here 'Stop.bat'
$linkStop = Join-Path $desktop 'AI Shorts Stop Pipeline.lnk'
$scStop = $ws.CreateShortcut($linkStop)
$scStop.TargetPath = $targetStop
$scStop.WorkingDirectory = $here
$scStop.IconLocation = "$env:SystemRoot\System32\SHELL32.dll,131"
$scStop.Description = 'AI Shorts Factory · Stop Pipeline'
$scStop.Save()
Write-Host "Shortcut created: $linkStop"

Write-Host "All shortcuts created successfully!" -ForegroundColor Green
