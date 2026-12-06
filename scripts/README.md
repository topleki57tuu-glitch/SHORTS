# scripts/ — operations toolkit

Quick reference for the operational scripts that ship with this repo.
All scripts run from the project root with `python scripts/<name>.py`.

## Daily-driver commands

| Command | Purpose | When to run |
|---|---|---|
| `python scripts/system_check.py` | One-shot health probe (heartbeat, zombies, disk, licenses, log noise, throughput). Exits 0/1/2 by severity. | Every morning, or before declaring a deployment "green" |
| `python scripts/system_check.py --alert` | Same + DM Telegram owner on FAIL items only. No-op if `TELEGRAM_OWNER_CHAT_ID` empty. | Cron / scheduled task |
| `python scripts/system_check.py --alert-on-warn` | Same as `--alert` but also sends WARNs. Noisier — use sparingly. | When debugging a regression |
| `python scripts/show_video.py <id>` | Print full DB row + render report + on-disk artifacts for one video. Replaces ad-hoc `probe_video_NN.py` | Diagnosing a single bad render |
| `python scripts/show_video.py <id> --json` | Just the raw `render_report` JSON | Piping into `jq` / further analysis |
| `python scripts/health_snapshot.py` | Compact totals: published / failed / generating | Quick eyeball check |
| `python scripts/perf_audit.py` | Detailed performance audit: stage timings, throughput, error patterns, disk | Weekly; after suspecting a slowdown |

## Disk hygiene

| Command | Purpose |
|---|---|
| `python scripts/cleanup_published.py` | Delete render artifacts for PUBLISHED videos older than 24h grace |
| `python scripts/cleanup_published.py --grace=48` | Same with custom grace window |
| `python scripts/zombie_videos.py` | List videos stuck in GENERATING / PROCESSING |
| `python scripts/zombie_videos.py --reset` | Mark stale GENERATING videos as FAILED so the pipeline can retry |
| `python scripts/zombie_videos.py --reset --tasks` | Same + fail orphan generate tasks (was `cleanup_stuck.py`) |

## Asset management

| Command | Purpose |
|---|---|
| `python scripts/refresh_licenses.py` | Regenerate `assets/LICENSES.md` from actual filesystem (preserves manual edits) |
| `python scripts/refresh_licenses.py --check` | Exit 1 if changes needed (CI / pre-commit) |
| `python scripts/verify_licenses.py` | Hard check: every audio asset has a license row |
| `python scripts/listen_voice.py` | Synthesize a sample line through ElevenLabs to preview the voice |

## Git hooks

| Command | Purpose |
|---|---|
| `python scripts/install_hooks.py` | Install repo Git hooks (pre-commit) into `.git/hooks/`. Run once after a fresh clone. |
| `python scripts/install_hooks.py --check` | Verify installed hook matches the canonical version under `scripts/git-hooks/`. Exit 1 if drift. |

The pre-commit hook runs license verification + the "invariants" test
subset (visual_keywords_anchor, script_quality, system_check_alert,
comments_bot_post_reply, dashboard_port_fallback) — ~3 seconds total.
Skip with `git commit --no-verify`.

## Audio diagnostics

| Command | Purpose |
|---|---|
| `python scripts/audit_audio_all.py` | Walk every published mp4 and verify it has audio + music |
| `python scripts/probe_videos_audio.py` | Per-video audio breakdown (narration / music / ducked WAVs) |
| `python scripts/fix_ssml_in_sidecars.py` | Clean SSML residue from existing `*.words.json` sidecars |

## Pipeline lifecycle

| Command | Purpose |
|---|---|
| `pwsh scripts/watchdog.ps1` | Spawn the pipeline under the watchdog (auto-restart on crash, hang, OOM) |
| `python -m core.step_timer --top 15 --days 7` | Slowest pipeline stages over the last week |

## Conventions

- **Production logs** never get touched by tests (`tests/conftest.py` strips loguru sinks at session start)
- **Scripts assume cwd = project root** — they prepend the root to `sys.path` themselves
- **Read-only by default** — anything that modifies state requires an explicit flag (`--reset`, `--apply`)
- **One file per concern** — when a probe grows past ~200 lines or starts handling state mutation, it should graduate to `core/`

## Adding new scripts

1. Put the script in `scripts/`, named `<verb>_<noun>.py`
2. Top of file: short docstring explaining the *one* thing it does
3. Add `sys.path.insert(0, str(Path(__file__).resolve().parent.parent))` if importing `core.*`
4. Add a row to the table above
5. If it's a routine check, also wire it into `system_check.py`
