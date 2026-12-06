# Self-Healing Subsystems — Operator Reference

Last updated: 2026-05-25

This document inventories the recovery / observability modules added
in the May-2026 reliability push. It does **not** describe the core
generation pipeline — only the loops that detect, alert, and fix
problems automatically.

---

## 1. Post-compose QA (`core/postcompose_qa.py`)

Runs after every `video_composer.compose()`, before publish. Three
probes:

| Probe              | Trigger                             | Recovery                       |
|--------------------|-------------------------------------|--------------------------------|
| `duration_drift`   | mp4 duration < audio duration       | recompose                      |
| `karaoke_coverage` | sidecar covers <70% of audio        | drop sidecar → Whisper fallback|
| `frame_freeze`     | >55% near-duplicate frames          | recompose                      |

Auto-recompose is capped at **1 retry** then quarantines the video
(status=FAILED). Reports persisted to `data/postcompose_qa/<id>.json`.

Wire point: `core/pipeline.py:951-1051` (compose → QA → recompose loop).

## 2. Heartbeat + Watchdog (`core/heartbeat.py`, `scripts/watchdog.ps1`)

* `core/heartbeat.py` writes `logs/heartbeat.txt` every 30s from a
  daemon thread started in `main.py`.
* `scripts/watchdog.ps1` polls every 30s; kills + respawns if:
  - heartbeat stale >120s
  - RSS >6GB
* `core/health_alert.py` adds two probes for ops visibility:
  - `_check_process_heartbeat` (5min stale → Telegram)
  - `_check_watchdog_incidents` (>2 kills/h or >3/24h → Telegram)

Run watchdog manually:
```powershell
Start-Process powershell -ArgumentList `
  "-ExecutionPolicy","Bypass","-File","scripts\watchdog.ps1" `
  -WindowStyle Hidden
```

## 3. Config Journal (`core/config_journal.py`)

Snapshots a whitelist of retention-affecting settings on every
successful render. Append-only `data/config_journal.jsonl`. Each entry
is hashed (SHA-1) so videos with identical config group naturally.

To add a new tracked setting: edit `TRACKED_KEYS` in the module. The
hash space resets when you do — that's intentional.

## 4. Regression Guard — Tiered (`core/regression_guard.py`)

Compares retention of the most-recent config cohort vs the previous
one. Severity matrix:

| Drop %     | Cohort size     | Severity      | Action                                         |
|------------|------------------|----------------|------------------------------------------------|
| <20%       | any              | `ok`           | nothing                                        |
| 20-35%     | ≥3 videos        | `alert`        | log warning + Telegram (via health_alert)      |
| 35-50%     | ≥5 videos        | `soft_revert`  | write `.env.rollback` with previous-cohort vals|
| ≥50%       | ≥5 videos        | `hard_pause`   | defer all publishes for 6h                     |

Triggered automatically inside `core/analytics_persist.py` after each
analytics refresh.

### Soft-revert workflow
1. `.env.rollback` is written at repo root with `KEY=value` pairs
   for every changed setting (restored to the previous-cohort value).
2. **You must rename it manually**: `mv .env.rollback .env`. We never
   auto-touch `.env` to keep the operator in the loop.
3. Audit trail in `data/regression_guard_actions.jsonl`.

### Hard-pause workflow
1. `data/regression_pause_until.txt` contains a unix timestamp.
2. `pipeline.publish_video` checks `regression_guard.is_publish_paused()`
   on every publish task; deferred tasks reschedule via `task.run_after`.
3. Auto-clears once the deadline passes.
4. Manual override:
   ```
   rm data/regression_pause_until.txt
   ```
   or `python -c "from core.regression_guard import clear_pause; clear_pause()"`.

### Inspect / manual revert (`scripts/revert_config.py`)
```
python scripts/revert_config.py            # diagnosis
python scripts/revert_config.py --env      # also show env diff
python scripts/revert_config.py --apply    # write .env.rollback
```

## 5. Bandit Feedback Loop (`core/bandit_feedback.py`)

Single orchestrator that calls `refresh_weights()` on every registered
bandit immediately after analytics persist new retention numbers.
Closes the analytics → reward loop for:

`cta_optimizer`, `viral_templates`, `hook_perf`, `transitions`,
`ken_burns`, `title_perf`, `music_perf`, `broll_perf`, `visual_hook`,
`comment_bait`, `ab_hook_length`.

`ab_hook_length` got two new helpers (`record_choice`, `refresh_from_db`)
since its existing API was caller-driven, not analytics-driven. Pipeline
wires them at `core/pipeline.py:534-554`.

To register a new bandit: add `(module_path, label)` to `_BANDITS` in
`core/bandit_feedback.py`. The smoke test
(`tests/test_bandit_feedback.py::test_real_registry_imports_cleanly`)
ensures the new entry is reachable and exposes `refresh_weights()`.

## 6. Dashboard Endpoint (`/api/self-healing`)

Single GET that consolidates all five subsystems:

```
{
  "qa":               {"recent": [...]},
  "heartbeat":        {"path": "...", "age_s": ..., "stale": false,
                       "watchdog_kills_60m": 0, "watchdog_kills_24h": 0},
  "config_diff":      {"previous_hash": ..., "current_hash": ...,
                       "changed_keys": [...]},
  "regression_guard": {"ok": true, "severity": "...", "drop_ratio": ...,
                       "current": {...}, "previous": {...}},
  "bandits":          {"cta": [{"variant": "...", "weight": 0.7}, ...]}
}
```

Every section is wrapped in its own try/except — a degraded probe never
takes down the panel.

---

## File Inventory

### Modules added
- `core/postcompose_qa.py`
- `core/heartbeat.py` *(pre-existing, just integrated)*
- `core/config_journal.py`
- `core/regression_guard.py` *(includes tiered actions)*
- `core/bandit_feedback.py`

### Modules extended
- `core/health_alert.py` — `_check_process_heartbeat`, `_check_watchdog_incidents`
- `core/analytics_persist.py` — bandit_feedback + regression_guard hooks
- `core/ab_hook_length.py` — `record_choice`, `refresh_from_db`
- `core/pipeline.py` — postcompose_qa loop, journal record, hook_length record_choice, hard-pause check

### Scripts
- `scripts/revert_config.py` — manual rollback CLI
- `scripts/watchdog.ps1` *(pre-existing)*

### Persistent state (`data/`)
| Path                                  | Owner          | Purpose                        |
|---------------------------------------|----------------|--------------------------------|
| `data/postcompose_qa/<id>.json`       | postcompose_qa | per-video QA history           |
| `data/config_journal.jsonl`           | config_journal | per-video config snapshots     |
| `data/regression_guard_actions.jsonl` | regression_guard | audit log of soft/hard actions |
| `data/regression_pause_until.txt`     | regression_guard | active pause deadline (ts)     |
| `.env.rollback`                       | regression_guard | proposed env override          |
| `logs/heartbeat.txt`                  | heartbeat      | liveness timestamp             |
| `logs/watchdog.log`                   | watchdog.ps1   | kill / respawn ledger          |

### Tests added (60 total)
- `tests/test_postcompose_qa.py` (9)
- `tests/test_health_alert_heartbeat.py` (8)
- `tests/test_regression_guard.py` (8)
- `tests/test_regression_guard_tiers.py` (10)
- `tests/test_bandit_feedback.py` (5)
- `tests/test_ab_hook_length_feedback.py` (8)
- `tests/test_dashboard_self_healing.py` (6)
- `tests/test_ab_hook_length.py` (6, pre-existing)

Run all self-healing tests:
```powershell
$env:PYTHONPATH = (Get-Location).Path
C:\Python314\python.exe -m pytest tests/test_postcompose_qa.py `
  tests/test_health_alert_heartbeat.py `
  tests/test_regression_guard.py tests/test_regression_guard_tiers.py `
  tests/test_bandit_feedback.py tests/test_ab_hook_length_feedback.py `
  tests/test_dashboard_self_healing.py
```

---

## Failure → Recovery Cheat-Sheet

| Symptom in prod                       | Auto-handled by             |
|---------------------------------------|-----------------------------|
| video frozen at N seconds              | postcompose_qa.frame_freeze |
| no karaoke / overlays despite full audio | postcompose_qa.karaoke_coverage |
| pipeline hangs silently >2min          | watchdog.ps1 kills + respawns |
| pipeline hangs 30s-5min                | health_alert Telegram       |
| watchdog kills repeatedly             | health_alert.watchdog_thrashing → Telegram |
| retention drops 25% after config change| regression_guard `alert`    |
| retention drops 40%                    | regression_guard `soft_revert` writes `.env.rollback` |
| retention drops 60%                    | regression_guard `hard_pause` defers publishes 6h |
| bandits pick stale variants            | bandit_feedback runs after every analytics refresh |
| operator wants to know current state   | `GET /api/self-healing`     |

---

## Known limitations

1. **`.env.rollback` is not auto-applied.** By design — we want a
   human in the loop for any actual config change. The file is just
   a ready-to-apply diff.
2. **Hard-pause does not stop already-running uploads.** The check
   runs at the start of each publish task; a quota-error retry
   already in flight will complete normally.
3. **Frame-freeze probe uses MoviePy.** If MoviePy can't open the
   mp4 the probe returns `None` and the QA gate treats it as ok.
   This means a corrupt MP4 with valid container metadata could
   slip past — but `quality_gate` (the pre-publish gate) catches
   that case independently.
4. **`ab_hook_length` only credits each video once.** If analytics
   later corrects a video's retention significantly, the bandit
   keeps the original number. Acceptable noise for the bucket-mean
   estimator.
