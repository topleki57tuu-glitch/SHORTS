# Daily morning check

A 60-second routine to verify the pipeline is healthy. Designed so a
cold-eye operator can run it without context.

## 1. Single-shot health probe

```powershell
python scripts/system_check.py
```

Expected: `7 OK, 0 WARN, 0 FAIL`. Anything else → see remediation table below.

### Hands-off mode

To run via Windows Task Scheduler / cron and get a Telegram DM only
when something breaks:

```powershell
python scripts/system_check.py --alert
```

This DMs `TELEGRAM_OWNER_CHAT_ID` on FAIL items only (silent on WARN
and OK). Use `--alert-on-warn` if you want WARN-level pings too.
Empty `TELEGRAM_OWNER_CHAT_ID` makes the alert a no-op — no
exceptions, no noise — so it's safe to enable on dev machines.

| Check | Meaning |
|---|---|
| `heartbeat` | Pipeline process is alive and writing to `logs/heartbeat.txt` every ~30s. Stale (>120s) = hung or killed. |
| `zombies` | Videos stuck in GENERATING > 2h. Auto-swept on pipeline startup, but check anyway in case the sweep itself failed. |
| `music_sfx_separation` | No SFX-sized files (<500 KB) in `assets/music/`. Misplacement caused video 101/102 to ship with 2-second whoosh as background music. |
| `licenses` | Every audio asset is documented in `assets/LICENSES.md`. YouTube monetisation requires source URLs on file. |
| `throughput` | At least 2 videos published in last 24h. Below = scheduler stuck or budget cap hit. |
| `step_timer` | `data/step_timings.yaml` updated within 48h. Confirms compose pipeline actually ran. |
| `log_errors` | Fewer than 50 ERROR / 200 WARNING in last 24h. |
| `disk_usage` | <10 GB total under `output/`. |

## 2. Throughput sanity

```powershell
python scripts/health_snapshot.py
```

Confirms today's published count and the most recent video's status.

## 3. If anything is off

| Symptom | Action |
|---|---|
| heartbeat stale | Check `logs/watchdog.log`. Pipeline likely crashed; watchdog should restart it. If watchdog itself is dead, `Start-Process powershell -ArgumentList "-File","scripts\watchdog.ps1"` |
| zombies > 0 | `python scripts/zombie_videos.py --reset` |
| zombies > 0 with orphan tasks | `python scripts/zombie_videos.py --reset --tasks` |
| disk_usage WARN | `python scripts/cleanup_published.py` |
| log_errors high | `python scripts/perf_audit.py` for top error patterns. Most network errors are transient — circuit breaker will absorb them. |
| `music_sfx_separation` FAIL | Move whoosh/sting/ding files from `assets/music/` to `assets/sfx/`, then `python scripts/refresh_licenses.py` |
| Specific bad video | `python scripts/show_video.py <id>` for full diagnostic |

## 4. Performance audit (weekly)

```powershell
python scripts/perf_audit.py
python -m core.step_timer --top 15 --days 7
```

Look for stages whose p95 grew >2× since last week — usually points at
a recent code change or external API regression.

## 5. Restart pipeline (if needed)

```powershell
# Stop any current watchdog + pipeline
Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" | Where-Object { $_.CommandLine -match 'watchdog\.ps1' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match 'main\.py' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

# Start fresh watchdog (which spawns the pipeline)
Start-Process powershell -ArgumentList "-ExecutionPolicy","Bypass","-File","scripts\watchdog.ps1" -WindowStyle Hidden -WorkingDirectory "C:\Users\armen\Desktop\SHORTS"
```

Wait 30 seconds, then re-run `python scripts/system_check.py`.
