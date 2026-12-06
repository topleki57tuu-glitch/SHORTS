# AI Shorts Factory

Autonomous pipeline that researches trending tech topics, writes short
video scripts, narrates them with AI voices, composes the final video,
and publishes to YouTube Shorts — end-to-end, on a schedule, with no
human in the loop. Designed for a single operator running 4–10 videos
per day on a single Windows machine.

## What it actually does

```
trending topics  ──┐
   ↓               │
LLM script gen     │   ← cliffhanger / hook-duel / micro-conflicts injectors
   ↓               │
quality gate ─────►│   ← auto-retry with rotated hook_style if score < 0.5
   ↓               │
TTS narration      │
   ↓               │
B-roll fetch       │   ← Pexels / Pixabay, anchor-filter for tech keywords
   ↓               │
video composer     │   ← NVENC if available, karaoke captions, audio ducking
   ↓               │
quality_gate (FG)  │   ← brand-safe block (LPM/UNSAFE refusal)
   ↓               │
YouTube publish    │   ← title A/B, thumbnail variants, end-screen, playlist
   ↓               │
analytics loop     │   ← retention curve → next-video prompts, hook_perf bias
   ↓               │
post-upload sweep ─┘   ← deletes render artifacts after 24h grace
```

Each new video reads from the **same DB as the analytics loop**, so the
factory genuinely learns from yesterday's failures. See
`@/c:/Users/armen/Desktop/SHORTS/docs/daily-check.md` for the operator's
morning routine.

---

## Quick start

### 1. Prerequisites

| Requirement | Tested with |
|---|---|
| Windows 10/11 + PowerShell 7 | (other OSes likely work; main.py uses no Windows-only APIs but the watchdog is `.ps1`) |
| Python | 3.12 or 3.14 |
| FFmpeg on PATH | 6.0+ |
| NVIDIA GPU (optional) | activates `h264_nvenc` — ~3× faster compose |
| ImageMagick on PATH (optional) | needed by some Pillow effects |

### 2. Install

```powershell
git clone <repo>
cd SHORTS
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
python scripts/install_hooks.py    # opt-in pre-commit hook
```

### 3. Configure `.env`

Create a `.env` file in the repo root. Minimum viable set:

```env
# LLM (script generation, hook duels, fact-checking)
LLM_API_KEY=sk-...

# TTS (one of these — Gemini is the default and cheapest at scale)
GEMINI_API_KEY=AIza...
# or:
ELEVENLABS_API_KEY=sk_...

# Stock footage (at least one of the two)
PEXELS_API_KEY=...
PIXABAY_API_KEY=...

# YouTube — the OAuth flow runs the first time you launch
# (creates youtube_token.pickle automatically). Drop your OAuth
# client JSON next to main.py as client_secret.json.

# Telegram (optional, but enables daily health alerts +
# Shorts cross-posting + lead magnet capture)
TELEGRAM_BOT_TOKEN=...           # from @BotFather
TELEGRAM_OWNER_CHAT_ID=...       # DM @userinfobot to find yours
TELEGRAM_CHANNEL_ID=@yourchannel # for cross-posting
```

Full list of settings is in `@/c:/Users/armen/Desktop/SHORTS/config.py`
(every field has a comment explaining what it does).

### 4. First run

```powershell
python main.py
```

The pipeline initialises its DB, runs a zombie-video sweep, starts the
scheduler, and begins producing videos. You'll see ~30 log lines per
minute under steady state. Stop with `Ctrl+C`.

For long-running production use the watchdog instead — it auto-restarts
on crash and runs unattended:

```powershell
Start-Process powershell -ArgumentList "-File","scripts\watchdog.ps1" `
    -WindowStyle Hidden -WorkingDirectory $PWD
```

### 5. First sanity check

```powershell
python scripts/system_check.py
```

You should see `7 OK, 0 WARN, 0 FAIL` once the first video has
published. If not, the failed check tells you exactly where to look.

---

## Architecture

### Top-level entry points

| File | Role |
|---|---|
| `@/c:/Users/armen/Desktop/SHORTS/main.py` | Bootstraps `Pipeline`, wraps it in supervised auto-restart, hosts the dashboard HTTP server, owns the OS-wake-up detector. |
| `@/c:/Users/armen/Desktop/SHORTS/core/pipeline.py` | The loop. Polls DB tasks (`analyze`, `generate`, `publish`), runs them, emits heartbeats. |
| `@/c:/Users/armen/Desktop/SHORTS/core/scheduler.py` | APScheduler jobs: topic refresh, comments bot, title A/B, retention pull, health alerts. |
| `@/c:/Users/armen/Desktop/SHORTS/scripts/watchdog.ps1` | Unkillable parent that re-spawns `main.py` if it exits non-zero. |

### Module map (selected)

| Module | What it owns |
|---|---|
| `core/generator.py` | LLM script generation + all prompt-side injectors (cliffhanger, mid-hook, persona, retention-curve). |
| `core/script_judge.py` | Content auditor — regenerates if score < threshold. |
| `core/script_quality.py` | **Structural** auditor (cliffhanger density + mid-hook reset) — retries with rotated `hook_style`. |
| `core/hook_duel.py` | Generates N hook candidates from different formulas, scores each, splices the winner. |
| `core/tts_service.py` | TTS abstraction (Gemini / ElevenLabs / Edge), multi-voice support, retry/breaker. |
| `core/video_composer.py` | The big one. ffmpeg pipeline: BG prebake, karaoke ASS, ken burns, audio duck, NVENC encode. |
| `core/youtube_publisher.py` | YouTube Data v3 upload, OAuth token refresh, quota tracking. |
| `core/comments_bot.py` | Polls latest comments, drafts replies via LLM, posts them. Circuit-broken on both read and write paths. |
| `core/health_alert.py` | In-process health monitor — DMs Telegram owner on state transitions (every 15 min). |
| `core/disk_hygiene.py` | Post-upload sweep. Deletes render artifacts for PUBLISHED videos older than 24h. |
| `core/circuit_breaker.py` | Generic breaker primitive. Used by YT stats, comments fetch/post, etc. |

### Data layout

| Path | Purpose |
|---|---|
| `ai_shorts_factory.db` | SQLite — videos, tasks, hook formula performance, A/B tests. |
| `data/*.yaml` | Persistent state outside the DB (cost log, step timings, hook bias, etc.). |
| `output/videos/video_NN.mp4` | Final renders. Auto-cleaned 24h after publish. |
| `output/audio/`, `output/pexels/`, `output/thumbnails/` | Intermediate artifacts. Auto-cleaned. |
| `logs/ai_shorts_factory.log` | Rotated at 10 MB, kept 7 days, zip-compressed. |
| `logs/heartbeat.txt` | Touched every 30s by the live pipeline — staleness = crash signal. |
| `assets/music/`, `assets/sfx/` | Royalty-free audio. Licensed in `assets/LICENSES.md`. |

---

## Daily operations

The operator workflow is documented standalone:
`@/c:/Users/armen/Desktop/SHORTS/docs/daily-check.md`

Short version:

```powershell
python scripts/system_check.py          # 60-second go/no-go
python scripts/system_check.py --alert  # same + Telegram DM on FAIL (cron-friendly)
python scripts/show_video.py 105        # full per-video diagnostic
python scripts/perf_audit.py            # weekly performance audit
python scripts/zombie_videos.py --reset # after a crash
```

A Windows Task Scheduler job `ShortsHealthCheck` runs
`system_check.py --alert` every day at 09:00 by default. To inspect /
change:

```powershell
schtasks /Query /TN ShortsHealthCheck /FO LIST /V
schtasks /Change /TN ShortsHealthCheck /ST 08:00
```

The complete operations toolkit (~38 scripts) is indexed in
`@/c:/Users/armen/Desktop/SHORTS/scripts/README.md`.

---

## Common tasks

### "I want to change the channel topic / niche"

```powershell
python scripts/set_niche.py
```

Interactive — picks one of the canned niches (AI dev, gadgets,
science…) or accepts a custom comma-separated keyword list. Rewrites
`config.py` constants + clears the topic cache.

### "I want to preview the voice before going live"

```powershell
python scripts/listen_voice.py
```

Synthesises a sample line through the currently-configured TTS provider
and plays it back.

### "A specific video came out bad — what happened?"

```powershell
python scripts/show_video.py <id>
```

Prints the full DB row + on-disk artifacts + the per-video render
report (which scenes used which b-roll, which hook formula won the
duel, every step's wall-time, all retention-skeleton scores).

### "Reset the OAuth tokens"

Delete `youtube_token.pickle` and re-run `python main.py`. The console
will print a Google OAuth URL; paste the resulting code back in.

---

## Troubleshooting

| Symptom | Diagnosis | Fix |
|---|---|---|
| Pipeline crashes immediately after start | Missing API key in `.env` | Check the first WARNING line in `logs/ai_shorts_factory.log` — it names the missing key |
| `[Errno 10048] address already in use` | Dashboard port held by a zombie python.exe | The dashboard now hunts for the next free port automatically. Check `logs/ai_shorts_factory.log` for the actual port used. |
| No videos published in 24h | Topic queue empty, or `BUDGET_GUARD` tripped | `python scripts/health_snapshot.py` to see queue depth; `data/cost_log.yaml` to see today's spend |
| Videos publish but with weak b-roll | Visual keyword filter rejecting too many tags | Lower threshold in `core/visual_keywords.py:_MIN_CONCRETE_RATIO` |
| 100+ identical WARNING lines per hour | A circuit breaker hasn't been wired in a new code path | Look at how `_fetch_comments` and `_post_reply` do it in `core/comments_bot.py` and mirror |
| `LF will be replaced by CRLF` warning on every git command | Windows git auto-converts line endings | Harmless. Set `git config core.autocrlf false` to silence if it annoys you |
| `bash: not found` when trying to run pre-commit manually | Git Bash isn't on PATH | Use `& "C:\Program Files\Git\bin\sh.exe" .git/hooks/pre-commit` |

---

## Development

Tests run via `pytest`:

```powershell
python -m pytest tests/ -q                # full suite (~90s)
python -m pytest tests/test_script_quality.py -v
```

The pre-commit hook (installed via `scripts/install_hooks.py`) runs a
~3-second invariants subset on every `git commit`. Skip with
`git commit --no-verify`.

Project conventions:

- **Loguru** for logging. Don't `import logging`.
- **Type hints everywhere**, but `from __future__ import annotations`.
- **No print()** outside `scripts/` — anything in `core/` logs.
- **Rate-limit any periodic WARNING** by `type(e).__name__` to avoid
  log flood during transient outages. Pattern: see `_fetch_comments` /
  `_post_reply` in `comments_bot.py`.
- **All paid external calls** must respect `BUDGET_GUARD` and route
  through `cost_tracker.record(...)`.

## License

Private / unlicensed. Audio assets in `assets/` are individually
licensed — see `@/c:/Users/armen/Desktop/SHORTS/assets/LICENSES.md`.
