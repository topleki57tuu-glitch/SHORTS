# English-language fork — setup guide

This pipeline is built around a single primary workspace (Russian / `.env`),
but supports running a **second instance** for an English-language YouTube
channel without forking the codebase.

## Architecture

A "workspace" is a tag (e.g. `default`, `en`) that namespaces three things
that two pipelines would otherwise fight over:

1. **YouTube OAuth token cache** — `youtube_token.<workspace>.pickle`
   so each workspace authenticates against its own channel.
2. **Dashboard port** — set `DASHBOARD_PORT=8766` for the EN instance so
   both dashboards can run at the same time.
3. **Database file** — set `DATABASE_URL` to a different SQLite path so
   the two workspaces don't share videos / tasks.

`assets/`, `prompts/`, and the codebase itself stay shared. Generated
videos are uploaded to YouTube and identified by `video_id`, which is
unique per DB, so output paths can also be shared.

## Step-by-step

### 1. Copy `.env` to `.env.en`

```powershell
Copy-Item .env .env.en
```

### 2. Edit `.env.en` — at minimum override these keys

```ini
# Workspace isolation (REQUIRED)
WORKSPACE_NAME=en
DASHBOARD_PORT=8766
DATABASE_URL=sqlite:///ai_shorts_factory_en.db

# Content language (REQUIRED for English channel)
CONTENT_LANGUAGE=en

# English niche keywords — tighten as you find your sub-niche
NICHE_KEYWORDS=ai,llm,gpt,claude,programming,python,javascript,typescript,coding,developer,devops,startup,machine learning

# Gemini voice pool — keep these or pick others. All Gemini voices speak
# both EN and RU but some sound noticeably more native in English.
GEMINI_VOICE=Charon
GEMINI_VOICE_POOL=["Charon", "Kore", "Orus", "Puck", "Aoede"]

# Telegram (optional — only if you have a separate EN channel)
# TELEGRAM_CHANNEL_URL=https://t.me/your_en_channel
# TELEGRAM_CHANNEL_ID=@your_en_channel

# Privacy default — start conservative
YOUTUBE_PRIVACY_DEFAULT=unlisted
```

### 3. First-run YouTube auth (one-time)

```powershell
python main.py --config .env.en
```

The first run opens a browser for Google OAuth — sign in with the
**English channel's** Google account. A `youtube_token.en.pickle` file is
created. The Russian workspace's `youtube_token.pickle` is untouched.

### 4. Run both pipelines side-by-side

```powershell
# Russian (default workspace)
Start-Process powershell -ArgumentList "-File","scripts\watchdog.ps1" -WindowStyle Hidden

# English — pass --config to a separate watchdog invocation, or run
# directly:
python main.py --config .env.en
```

Two dashboards:
- Russian:  http://127.0.0.1:8765
- English: http://127.0.0.1:8766

## What the EN fork inherits automatically

Every quality / stability feature (topic_judge, hook_judge, fact_check,
audio_duck, AI-disclosure, idempotent publish, disk hygiene, checkpoint
resume, face boost, voice picker, niche filter) works identically — they
read from `settings`, which `_early_load_env()` re-routes to `.env.en`
before `from config import settings` runs.

`AI_DISCLOSURE_ENABLED` outputs the English variant automatically because
`metadata_generator` already branches on `CONTENT_LANGUAGE`.

## What to verify on the EN channel before going public

```powershell
# 1. Tests still green
python -m pytest tests/ -q --ignore=tests/test_publish_timing.py

# 2. Dashboard is healthy (different port!)
Invoke-RestMethod http://127.0.0.1:8766/api/health

# 3. License verifier (assets shared with RU — already verified)
python scripts/verify_licenses.py

# 4. Topic queue has English-language entries
#    Edit prompts/topics_queue.yaml — add EN topics or maintain a separate
#    queue file (future improvement: per-workspace queue path).
```

## Known limitations

- `prompts/topics_queue.yaml` is shared between workspaces. If you mix
  RU and EN topics in it, both pipelines pick from the same pool. Either
  keep it RU-only and rely on trends/comment-mining for EN, or split into
  per-workspace files (small follow-up patch).
- `assets/music/` is shared. Pixabay tracks are language-agnostic so
  this is fine.
- `output/videos/` is shared but each video has a unique numeric id, so
  there's no conflict — just two workspaces' files in one folder.
