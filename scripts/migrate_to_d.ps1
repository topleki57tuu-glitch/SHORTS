#requires -Version 5.1
<#
.SYNOPSIS
  Migrate the SHORTS project from C:\Users\armen\Desktop\SHORTS to D:\SHORTS.

  Steps performed (each is interactive — you confirm Y/N at every stage):
    1. Stop watchdog scheduled task + python.exe pipeline processes.
    2. Robocopy C:\...\SHORTS  ->  D:\SHORTS  (mirror, with verification).
    3. Patch hardcoded paths in autostart / watchdog scripts.
    4. Re-register the watchdog scheduled task pointing at D:\SHORTS.
    5. Print final manual cleanup command (rmdir of old C:\ folder).
       NB: the script never deletes the old folder by itself — you do that
       after smoke-testing the new location.

.NOTES
  Run from an elevated PowerShell (Run as Administrator) so it can stop
  scheduled tasks and write to D:\.
#>

[CmdletBinding()]
param(
    [string]$Source = 'C:\Users\armen\Desktop\SHORTS',
    [string]$Dest   = 'D:\SHORTS',
    [string]$WatchdogTaskName = 'SHORTS_Watchdog'
)

$ErrorActionPreference = 'Stop'

function Confirm-Step([string]$msg) {
    $r = Read-Host "`n>>> $msg  Continue? (y/N)"
    if ($r -ne 'y' -and $r -ne 'Y') {
        Write-Host 'Aborted.' -ForegroundColor Yellow
        exit 1
    }
}

Write-Host "== SHORTS migration: $Source -> $Dest ==" -ForegroundColor Cyan

# ── 1. STOP everything that touches the project ─────────────────────────
Confirm-Step '1) Stop watchdog scheduled task + all python.exe pipeline procs'

try {
    schtasks /End /TN $WatchdogTaskName 2>$null | Out-Null
    Write-Host "  - watchdog task ended"
} catch { Write-Host "  - watchdog task not running (ok)" }

Get-Process python -ErrorAction SilentlyContinue | ForEach-Object {
    try {
        Stop-Process -Id $_.Id -Force
        Write-Host "  - killed python pid=$($_.Id)"
    } catch { Write-Host "  - could not kill pid=$($_.Id) ($_)" }
}
Start-Sleep -Seconds 2

# ── 2. Robocopy MIRROR C: -> D: ─────────────────────────────────────────
Confirm-Step "2) Robocopy MIRROR $Source -> $Dest (this can take a while)"

if (-not (Test-Path $Dest)) { New-Item -ItemType Directory -Path $Dest | Out-Null }

# /MIR mirror (delete extras at dest), /Z resumable, /R retry, /MT multithread,
# /XJ skip junctions to avoid loops, /NFL no per-file list to keep log short.
robocopy $Source $Dest /MIR /Z /R:2 /W:2 /MT:8 /XJ /NFL /NDL /NP `
    /XD '.git' '__pycache__' '.pytest_cache' '.venv' 'venv'
$rc = $LASTEXITCODE
if ($rc -ge 8) {
    Write-Host "robocopy reported error (exit=$rc). Aborting." -ForegroundColor Red
    exit 1
}
Write-Host "  - robocopy done (exit=$rc; <8 means success/copied/skipped)"

# Re-copy .git separately — robocopy /XD excluded it because git locks
# files.  Use git clone --local for a hardlinked, fast copy if available.
if (Test-Path "$Source\.git") {
    Write-Host "  - copying .git (git working tree)…"
    robocopy "$Source\.git" "$Dest\.git" /MIR /Z /R:1 /W:1 /MT:4 /NFL /NDL /NP | Out-Null
}

# ── 3. Patch hardcoded paths ────────────────────────────────────────────
Confirm-Step '3) Rewrite hardcoded "C:\Users\armen\Desktop\SHORTS" -> "D:\SHORTS" in the new copy'

$patchTargets = @(
    'scripts\autostart.bat',
    'scripts\install_autostart.ps1',
    'scripts\watchdog.ps1'
)
foreach ($rel in $patchTargets) {
    $p = Join-Path $Dest $rel
    if (-not (Test-Path $p)) { continue }
    $orig = Get-Content $p -Raw -Encoding UTF8
    $new = $orig `
        -replace 'C:\\Users\\armen\\Desktop\\SHORTS', 'D:\SHORTS' `
        -replace 'c:\\Users\\armen\\Desktop\\SHORTS', 'D:\SHORTS' `
        -replace 'C:/Users/armen/Desktop/SHORTS',     'D:/SHORTS' `
        -replace 'c:/Users/armen/Desktop/SHORTS',     'D:/SHORTS'
    if ($new -ne $orig) {
        Set-Content -Path $p -Value $new -Encoding UTF8 -NoNewline:$false
        Write-Host "  - patched $rel"
    }
}

# ── 4. Re-register the watchdog scheduled task ──────────────────────────
Confirm-Step '4) Re-register watchdog scheduled task pointing at D:\SHORTS'

# Delete the old task; install_autostart.ps1 in the NEW copy will
# (re)create it with the new path.
schtasks /Delete /TN $WatchdogTaskName /F 2>$null | Out-Null
$installScript = Join-Path $Dest 'scripts\install_autostart.ps1'
if (Test-Path $installScript) {
    Write-Host "  - running $installScript"
    & powershell.exe -ExecutionPolicy Bypass -File $installScript
} else {
    Write-Host "  ! install_autostart.ps1 not found at $installScript"
}

# ── 5. Final manual step ─────────────────────────────────────────────────
Write-Host "`n== Migration done ==" -ForegroundColor Green
Write-Host "Smoke-test the new location:"
Write-Host "  cd D:\SHORTS"
Write-Host "  python -m pytest tests -q --tb=no"
Write-Host ""
Write-Host "Once the pipeline is healthy on D:, free up C: with:"
Write-Host "  Remove-Item -Recurse -Force '$Source'" -ForegroundColor Yellow
Write-Host "(Do this manually — the script will NOT delete the old folder.)"
