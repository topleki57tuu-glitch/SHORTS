# Watchdog for AI Shorts Factory pipeline.
# Restarts python main.py forever -- survives any silent process death.
# Writes per-iteration log entries.
#
# Why Python 3.13 (not 3.14): faulthandler captured an access violation
# in ssl.recv() inside httplib2 -> google_auth_httplib2 -> youtube_stats
# every 6-7 minutes under Python 3.14.3. Three concurrent SSL recv calls
# (telegram-bot poll, dashboard /api/stats, comments_bot fetch) would
# overlap and trip a use-after-free in the 3.14 _ssl C extension.
# Python 3.13.9 has a stable SSL stack and does not exhibit the bug.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File scripts\watchdog.ps1
#
# Run hidden in background:
#   Start-Process powershell -ArgumentList "-ExecutionPolicy","Bypass","-File","scripts\watchdog.ps1" -WindowStyle Hidden

$ErrorActionPreference = 'Continue'
$ProjectRoot = "D:\SHORTS"
$Python = "C:\Python\python.exe"   # Python 3.13.9, stable SSL
$LogPath = Join-Path $ProjectRoot "logs\watchdog.log"
$HeartbeatPath = Join-Path $ProjectRoot "logs\heartbeat.txt"
$RestartDelaySec = 30
# Pipeline writes heartbeat every 30s; we tolerate 3x that (90s).
# Anything beyond that is a real hang — kill and respawn.
$HeartbeatTimeoutSec = 120
# Pipeline RSS ceiling. Python + moviepy can drift to 6-8 GB on
# multi-day runs (FFmpeg pipe leftovers, Whisper model retention).
# Past this we'd rather restart fresh than keep paging.
$MemoryCapMB = 6144
# Re-check liveness every N seconds while pipeline runs.
$LivenessCheckSec = 30

Set-Location $ProjectRoot
if (-not (Test-Path "logs")) { New-Item -ItemType Directory -Path "logs" | Out-Null }

# Env for UTF-8 console output.
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

function Write-Log($msg) {
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') | $msg"
    Add-Content -Path $LogPath -Value $line -Encoding UTF8
}

# Single-instance guard: refuse to start if another watchdog is already running.
# Prevents the "two watchdogs fight over main.py" scenario where both keep
# respawning pipeline instances that collide on the DB and dashboard port.
try {
    $others = Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine -match 'watchdog\.ps1' -and $_.ProcessId -ne $PID }
    if ($others) {
        $ids = ($others | ForEach-Object { $_.ProcessId }) -join ', '
        Write-Log "Another watchdog already running (PID $ids) -- exiting to avoid duplicate."
        exit 0
    }
} catch {
    Write-Log "Single-instance check failed (non-fatal): $_"
}

Write-Log "==== Watchdog started (PID $PID) ===="

# Disable Windows Error Reporting UI for this user -- a Python 3.14 access
# violation otherwise pops a modal "python.exe Application Error" dialog
# that blocks WaitForExit() forever. Idempotent.
try {
    $werKey = "HKCU:\Software\Microsoft\Windows\Windows Error Reporting"
    if (-not (Test-Path $werKey)) { New-Item -Path $werKey -Force | Out-Null }
    Set-ItemProperty -Path $werKey -Name "DontShowUI" -Value 1 -Type DWord -Force
    Set-ItemProperty -Path $werKey -Name "Disabled"   -Value 1 -Type DWord -Force
    Write-Log "WER UI disabled for this user."
} catch {
    Write-Log "WER tweak failed (non-fatal): $_"
}

function Stop-ZombiePythons {
    # Kill any python.exe whose CommandLine includes "main.py" (our pipeline)
    # to clear stuck/crashed instances before respawning. Modal dialogs leave
    # the process alive; this is the cure.
    try {
        $procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue
        foreach ($p in $procs) {
            if ($p.CommandLine -and $p.CommandLine -match 'main\.py') {
                Write-Log "Killing zombie python.exe PID $($p.ProcessId)"
                try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop } catch { Write-Log "  kill failed: $_" }
            }
        }
        # Also kill any orphan WerFault.exe waiting on python.exe.
        Get-Process -Name "WerFault" -ErrorAction SilentlyContinue | ForEach-Object {
            Write-Log "Killing WerFault PID $($_.Id)"
            try { Stop-Process -Id $_.Id -Force -ErrorAction Stop } catch {}
        }
    } catch {
        Write-Log "Zombie scan failed: $_"
    }
}

function Test-PipelineHealth($proc) {
    # Returns $null if healthy, otherwise a string describing why we should
    # kill+restart. Three failure modes covered:
    #   1) heartbeat file stale  -> process is hung (deadlock / GIL freeze)
    #   2) heartbeat file missing for too long after start -> failed init
    #   3) RSS > $MemoryCapMB     -> memory drift, restart for hygiene
    try {
        $proc.Refresh()
    } catch {}

    # Memory check (cheap, always run).
    try {
        $rssMB = [math]::Round($proc.WorkingSet64 / 1MB, 0)
        if ($rssMB -gt $MemoryCapMB) {
            return "memory_cap (${rssMB}MB > ${MemoryCapMB}MB)"
        }
    } catch {}

    # Heartbeat check. Tolerate first 60s of grace (process may still be
    # importing heavy deps like Whisper / moviepy on cold start).
    $procAge = (Get-Date) - $proc.StartTime
    if ($procAge.TotalSeconds -lt 60) { return $null }

    if (-not (Test-Path $HeartbeatPath)) {
        return "heartbeat_missing (no $HeartbeatPath after $([int]$procAge.TotalSeconds)s)"
    }
    try {
        $hbAge = (Get-Date) - (Get-Item $HeartbeatPath).LastWriteTime
        if ($hbAge.TotalSeconds -gt $HeartbeatTimeoutSec) {
            return "heartbeat_stale ($([int]$hbAge.TotalSeconds)s > ${HeartbeatTimeoutSec}s)"
        }
    } catch {
        return "heartbeat_unreadable ($_)"
    }

    return $null
}

while ($true) {
    Stop-ZombiePythons
    # Reset heartbeat so a stale file from a previous crashed run can't
    # falsely look "fresh" right after spawn (would race with init grace).
    try { Remove-Item $HeartbeatPath -Force -ErrorAction SilentlyContinue } catch {}

    Write-Log "Spawning: $Python main.py"
    try {
        $proc = Start-Process -FilePath $Python -ArgumentList "main.py" `
            -WorkingDirectory $ProjectRoot -NoNewWindow -PassThru `
            -RedirectStandardOutput "logs\stdout.log" `
            -RedirectStandardError  "logs\stderr.log"
        Write-Log "Pipeline started (PID $($proc.Id))"

        # Liveness loop: poll until the process exits OR we decide to kill it.
        while (-not $proc.HasExited) {
            Start-Sleep -Seconds $LivenessCheckSec
            if ($proc.HasExited) { break }
            $reason = Test-PipelineHealth $proc
            if ($reason) {
                Write-Log "Pipeline UNHEALTHY (PID $($proc.Id)): $reason -- killing"
                try { Stop-Process -Id $proc.Id -Force -ErrorAction Stop } catch {
                    Write-Log "  Stop-Process failed: $_"
                }
                # Give the process up to 10s to actually die before we move on.
                $deadline = (Get-Date).AddSeconds(10)
                while (-not $proc.HasExited -and (Get-Date) -lt $deadline) {
                    Start-Sleep -Milliseconds 500
                }
                break
            }
        }
        $code = if ($proc.HasExited) { $proc.ExitCode } else { "killed" }
        Write-Log "Pipeline EXITED (PID $($proc.Id), code $code)"
    } catch {
        Write-Log "Spawn failed: $_"
    }
    Write-Log "Sleeping ${RestartDelaySec}s before restart..."
    Start-Sleep -Seconds $RestartDelaySec
}

