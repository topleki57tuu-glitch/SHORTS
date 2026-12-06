"""
Configuration settings for AI Shorts Factory
"""

import os
from pathlib import Path
from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings"""
    
    # Project paths
    PROJECT_ROOT: Path = Path(__file__).parent
    PROMPTS_DIR: Path = PROJECT_ROOT / "prompts"
    CORE_DIR: Path = PROJECT_ROOT / "core"

    # Workspace isolation: when running a second pipeline instance (e.g. an
    # English-language fork via `python main.py --config .env.en`), set
    # WORKSPACE_NAME to a unique tag (e.g. "en"). The pipeline then uses a
    # workspace-suffixed YouTube oauth token cache and dashboard port, so
    # the two instances don't fight over the same files / sockets.
    # The default workspace keeps legacy filenames untouched.
    WORKSPACE_NAME: str = "default"
    DASHBOARD_PORT: int = 8765

    # Database
    DATABASE_URL: str = "sqlite:///ai_shorts_factory.db"
    
    # LLM API settings
    LLM_API_KEY: Optional[str] = os.getenv("LLM_API_KEY")
    LLM_MODEL: str = "gpt-4o-mini"
    LLM_TEMPERATURE: float = 0.7
    LLM_PROVIDER: str = "openai"

    # TTS settings
    TTS_PROVIDER: str = "gemini"  # gemini | elevenlabs | edge
    GEMINI_API_KEY: Optional[str] = os.getenv("GEMINI_API_KEY")
    GEMINI_TTS_MODEL: str = "gemini-2.5-flash-preview-tts"
    GEMINI_VOICE: str = "Kore"  # Kore, Puck, Zephyr, Charon, Aoede, Leda, Orus...
    GEMINI_VOICE_POOL: list = ["Kore", "Aoede", "Puck", "Zephyr", "Leda"]
    VOICE_ROTATE: bool = True

    # ElevenLabs TTS — more expressive voices, native RU via multilingual_v2.
    # Voice IDs are alphanumeric strings from elevenlabs.io/voice-lab. Find
    # them in the dashboard or via `client.voices.get_all()`. Default IDs
    # below are Rachel (female, calm) and Adam (male, deep) — both work in
    # Russian. Override per-channel in .env.
    # Comma-separated list of keys is supported for failover. When the
    # active key returns a quota/auth error (401/402/403/429), the service
    # transparently advances to the next key and retries the same call.
    # Example .env value:  ELEVENLABS_API_KEY=sk_aaa,sk_bbb,sk_ccc
    ELEVENLABS_API_KEY: Optional[str] = os.getenv("ELEVENLABS_API_KEY")
    ELEVENLABS_MODEL: str = "eleven_multilingual_v2"  # supports RU; or `eleven_turbo_v2_5` (EN-only, cheaper)
    # Free-tier-safe premade voice IDs (verified 2026-05 against API):
    #   Males OK:  Adam, Antoni, Arnold, Charlie, George, Liam
    #   Females OK: Bella  (Rachel/Domi/Elli are paid-only via API now)
    # Library voices and "professional" voices return HTTP 402 on free
    # accounts — stick to these IDs unless you upgrade subscription.
    ELEVENLABS_VOICE: str = "pNInz6obpgDQGcFmaJgB"          # Adam — male, deep (free-tier OK)
    ELEVENLABS_DIALOG_VOICE_A: str = "pNInz6obpgDQGcFmaJgB"  # Adam — male
    ELEVENLABS_DIALOG_VOICE_B: str = "EXAVITQu4vr4xnSDxMaL"  # Bella — female, soft (only female that works free)
    # Voice parameters (0..1). stability=lower → more expressive but less
    # consistent. similarity_boost=higher → closer to reference voice.
    ELEVENLABS_STABILITY: float = 0.45
    ELEVENLABS_SIMILARITY_BOOST: float = 0.75
    ELEVENLABS_STYLE: float = 0.10  # 0=neutral, higher=more dramatic
    # Inject SSML <break time=".."/> tags before reveal phrases / after
    # questions / around numbers so the voice feels less robotic.
    # DISABLED 2026-05-22: in practice EL's eleven_multilingual_v2 pronounces
    # the digit fragments of `<break time="250ms"/>` aloud ("25", "250 ms")
    # AND leaks them into char alignment as fake spoken words. Confirmed on
    # videos 86-100 (multiple Russian renders). Until EL stops mis-parsing
    # these tags, the natural-pause feature is not worth the audio garbage.
    # Leave the field so operators can re-enable for A/B testing if EL fixes it.
    ELEVENLABS_SSML_BREAKS_ENABLED: bool = False

    # Dialog TTS: split a script tagged with [A]:/[B]: between two voices.
    # Adds variety, signals "podcast snippet" format that the algorithm boosts.
    DIALOG_TTS_ENABLED: bool = True
    DIALOG_VOICE_A: str = "Puck"     # male, upbeat (Gemini)
    DIALOG_VOICE_B: str = "Aoede"    # female, breezy (Gemini)
    # Probability per video that the generator will produce a dialog script.
    DIALOG_PROBABILITY: float = 0.5
    AUDIO_SPEED: float = 1.05  # >1 speeds up speech

    # Target spoken duration in seconds. Drives both the LLM length
    # window (see core.generator.LANG_INSTRUCTIONS) and several
    # retention helpers (cliffhanger spacing, mid-hook reset, comment
    # bait). 30s is the Shorts retention sweet spot on this channel —
    # bump up cautiously and only when analytics show longer holds.
    VIDEO_TARGET_DURATION_S: float = 30.0

    # Content language
    CONTENT_LANGUAGE: str = "ru"  # ru | en

    # Background video providers
    PEXELS_API_KEY: Optional[str] = os.getenv("PEXELS_API_KEY")
    PIXABAY_API_KEY: Optional[str] = os.getenv("PIXABAY_API_KEY")
    BROLL_CONCURRENT_LIMIT: int = 3

    # Karaoke subtitles (faster-whisper)
    KARAOKE_SUBTITLES: bool = True
    WHISPER_MODEL: str = "base"  # tiny | base | small | medium

    # Scheduler jitter (anti-spam pattern)
    SCHEDULER_JITTER_MINUTES: int = 15

    # Topic source: "trends" (Reddit+HN), "queue" (topics_queue.yaml), or "mixed"
    TOPIC_SOURCE: str = "mixed"

    # How many videos to generate per scheduler tick (batch pre-gen)
    BATCH_PER_TICK: int = 1

    # A/B testing for scripts and titles
    AB_VARIANTS: int = 2  # set to 1 to disable A/B for scripts

    # When a generate task is retried after crashing/being killed mid-render,
    # resume from saved Video.script / .audio_path / .video_path instead of
    # restarting the LLM + TTS + ffmpeg work from scratch. Set False to force
    # clean reruns (useful for debugging weird states).
    CHECKPOINT_RESUME_ENABLED: bool = True

    # Content quality
    FACT_CHECK_ENABLED: bool = True       # second LLM pass to soften invented specifics
    TTS_PROSODY_ENABLED: bool = True      # per-beat emotional style directive (Gemini)

    # YouTube publishing defaults
    YOUTUBE_PRIVACY_DEFAULT: str = "public"  # public | unlisted | private

    # Niche binding for trends. Comma-separated keywords (russian or english).
    # Leave empty to disable filtering. Example:
    #   NICHE_KEYWORDS=ai,нейросет,программ,python
    NICHE_KEYWORDS: str = ""

    # When True, every topic candidate (queue / comment-mined / reply-to-viral
    # / trends) must match at least one NICHE_KEYWORDS substring or it is
    # rejected. Set False to log mismatches without rejecting them — useful
    # when bootstrapping a new niche. Has no effect if NICHE_KEYWORDS is
    # empty.
    NICHE_STRICT_MODE: bool = True

    # Channel-loop "watch next" card.
    # When True (default): card teases the next QUEUED topic ("СКОРО ...")
    #   so viewers are pulled toward upcoming content. Stale-proof.
    # When False: card shows the channel's past top video (old behaviour);
    #   risk of advertising deleted/unlisted videos until the 12h cache
    #   expires.
    CHANNEL_LOOP_PREFER_UPCOMING: bool = True

    # Comments bot
    COMMENTS_BOT_ENABLED: bool = True   # poll every 30min
    COMMENTS_AUTOPOST: bool = False     # true = auto-post, false = moderation queue

    # Post-publish boosters
    AUTO_COMMENT_ENABLED: bool = True   # post a CTA comment as creator (pin manually in Studio)
    AUTO_COMMENT_REPLY_SEED: bool = True   # fire-and-forget self-reply under CTA to seed the thread
    AUTO_COMMENT_REPLY_DELAY_S: int = 600  # seconds to wait before the seeded reply (default 10 min)

    # Smart re-upload of underperforming "dud" Shorts as repackaged v2:
    # same mp4, fresh title + thumbnail + description, original goes unlisted.
    # Off by default — opt in once you've audited the dud-detection thresholds
    # against your channel's actual baseline.
    REPUBLISH_ENABLED: bool = False
    REPUBLISH_MIN_AGE_DAYS: int = 14
    REPUBLISH_MAX_VIEWS: int = 30
    REPUBLISH_MAX_RETENTION_PCT: float = 40.0
    REPUBLISH_MAX_PER_RUN: int = 1

    # Retention curve auto-fix: learn from per-second YT Analytics where
    # viewers bail on THIS channel and feed those seconds into the script
    # generator as constraints. No-op if Analytics scope absent.
    RETENTION_AUTOFIX_ENABLED: bool = True

    # Channel persona — recurring narrator voice/traits/banned phrases for
    # parasocial recognition. Edit `data/persona.yaml` (auto-created).
    PERSONA_ENABLED: bool = True

    # Story-arc mode: probabilistically swap fact-list template for narrative
    # (setup → tension → reveal → payoff). 0.3 = ~every 3rd video. Higher
    # retention but slightly less topic-density per clip; tune to taste.
    STORY_ARC_PROBABILITY: float = 0.3

    # Multi-source factual grounding — fetch Wikipedia + RSS/HN snippets per
    # topic and distill into 5-7 fact bullets fed into the script LLM.
    # Drops hallucination, raises specificity (real numbers/years/names).
    RESEARCH_ENABLED: bool = True
    # Minimum char-trigram cosine similarity between topic and snippet
    # for an item to survive the research relevance gate. 0.15 is loose
    # enough to keep partial matches (different phrasings) but blocks
    # cross-domain drift (Habr article about prompting in a Git video).
    RESEARCH_RELEVANCE_THRESHOLD: float = 0.15

    # Zerve Bridge — optional cross-channel fact cache. When enabled,
    # research.py first asks the bridge for cached facts (warm hit
    # from a sister channel) before running its own Wikipedia + RSS +
    # LLM-summarize pipeline. After a fresh fetch it ingests the
    # result back so other channels reuse it. Soft-fails on any
    # network / 5xx error — the local pipeline always remains
    # authoritative. Empty URL disables the integration.
    ZERVE_BRIDGE_URL: str = ""  # e.g. "http://localhost:8000"
    ZERVE_BRIDGE_TOKEN: str = ""  # optional bearer token
    ZERVE_BRIDGE_TIMEOUT_S: float = 4.0
    ZERVE_BRIDGE_MIN_FACTS: int = 3
    ZERVE_BRIDGE_MAX_AGE_S: int = 7 * 24 * 3600  # accept hits ≤ 7 days old
    ZERVE_BRIDGE_CHANNEL_ID: str = ""  # identifies this channel on ingest

    # Per-scene cut SFX (whoosh/pop on every scene boundary). Top-tier
    # Shorts channels rely on these transients to anchor pacing — the
    # ear locks onto the cuts and viewers *feel* faster pacing even when
    # scene durations are unchanged. We place at scene boundaries only
    # (rapid_cut sub-cuts already feel rhythmic from the visual jump).
    CUT_SFX_ENABLED: bool = True
    CUT_SFX_VOLUME: float = 0.30
    CUT_SFX_MIN_GAP_S: float = 0.6

    # Overlay-triggered SFX: pop на дудлы, keyboard tap на text_reveal,
    # glitch/whoosh на pattern_interrupt. Синхронизирует звук с визуальными
    # событиями по аналогии с каналами Hormozi / Ali Abdaal.
    # Работает поверх существующих cut_sfx — отдельный уровень звуков.
    OVERLAY_SFX_ENABLED: bool = True

    # Top-edge progress bar — thin horizontal track that fills as the
    # video plays. Subtle commitment cue → +2-4pp watch-through.
    PROGRESS_BAR_ENABLED: bool = True
    PROGRESS_BAR_HEIGHT_PX: int = 6
    PROGRESS_BAR_Y_OFFSET_PX: int = 18

    # Beat-sync — snap scene boundaries to nearest beat in the picked
    # music track. Optional dependency librosa; falls back to duration-
    # aligned cuts if unavailable. +3-7pp retention vs unsync'd in our
    # internal A/B history.
    BEAT_SYNC_ENABLED: bool = True
    BEAT_SYNC_MAX_SHIFT_S: float = 0.4
    BEAT_SYNC_MIN_SCENE_S: float = 1.5

    # B-roll fetch hard cap (per-scene). At parallel batch time, one
    # slow Pexels CDN edge can block all 7 fetches. Above this cap the
    # slow one is cancelled and the remaining scenes proceed. 50%+ of
    # scenes still need to land for quality_gate to allow composition.
    BROLL_FETCH_TIMEOUT_S: float = 12.0

    # ffmpeg encoder for the final mp4. Hardware encoders cut compose
    # time from ~15min to ~2-3min on a 30s 1080×1920 short.
    #   libx264     — CPU (default, portable, slowest)
    #   h264_nvenc  — NVIDIA GPU (GTX 1050+, RTX any)
    #   h264_qsv    — Intel iGPU (HD Graphics 530+)
    # Override in .env: `VIDEO_ENCODER=h264_nvenc`.
    VIDEO_ENCODER: str = "libx264"

    # Karaoke caption layer mode.
    #   True  — render all word frames into ONE VideoClip with a make_frame
    #           callback (single layer, ~30-40% faster compose).
    #   False — legacy: one ImageClip per word (~80 layers per CompositeVideoClip).
    # Set False in .env if word-level fade-in is required (legacy preserves it).
    KARAOKE_UNIFIED_LAYER: bool = True

    # Pre-bake bg through a single ffmpeg filtergraph (concat scenes +
    # zoompan/ken_burns + colorchannelmixer/eq color_grade + rapid_cut
    # offsets) into one MP4 that moviepy reads sequentially. Eliminates
    # per-frame Python (fl_image, ken_burns wrapper, per-scene
    # VideoFileClip lookups) from the bg path.
    #
    # Phase 1 limitations:
    #   - Only the "cut" scene transition is handled by ffmpeg. Other
    #     transitions (crossfade / whip_blur / push_left / zoom_punch)
    #     fall back to the moviepy path automatically.
    #   - The per-scene `_load_clip` punch-zoom is dropped; ken_burns
    #     produces a similar effect anyway.
    # Hook_zoom (first 2.5s ease-out) is still applied via moviepy on the
    # already-baked bg, so the opener look is preserved.
    BG_PREBAKE_ENABLED: bool = False

    # When BG_PREBAKE is on, force the scene transition to "cut" so the
    # ffmpeg path is always taken. Default True — prebake can shave
    # ~10-15 minutes off compose, which dwarfs the retention impact of
    # transition variety. Flip to False to keep the transitions bandit;
    # in that case prebake will be skipped on ~80% of videos and the
    # legacy moviepy path will run instead.
    BG_PREBAKE_FORCE_CUT: bool = True

    # Render karaoke captions as an ASS subtitle file burned into the
    # prebake video by libass, instead of as N (or 1 unified) moviepy
    # ImageClip overlays. libass is C; the per-frame Python karaoke
    # overhead disappears. Trade-off: ASS cannot draw the per-word
    # rounded "capsule" highlight — the active word still uses the
    # palette colour but the capsule background is dropped. Off by
    # default until visual review.
    KARAOKE_VIA_ASS: bool = False

    # When True, video_composer dumps a per-layer probe YAML at
    # output/_compose_probe_<id>.yaml — used by the full-ffmpeg-compose
    # development path to introspect the moviepy layer stack without
    # threading state through the long compose function.
    FFMPEG_COMPOSE_PROBE: bool = False

    # AI-image storyboard mode — replace stock B-roll with per-beat
    # LLM-generated images animated via Ken-Burns. Visually distinctive
    # but each render costs OpenAI Images quota; off by default.
    STORYBOARD_ENABLED: bool = False

    # Counter-narrative topic source — "All say X, but actually Y" hooks.
    # Pool of mainstream takes lives in `data/counter_narrative_pool.yaml`
    # (auto-seeded). LLM generates a defensible counter for each. Probability
    # is per topic-pick tick.
    COUNTER_NARRATIVE_ENABLED: bool = True
    COUNTER_NARRATIVE_PROBABILITY: float = 0.10

    # Caption polish — minor renderer tweaks for the karaoke captions:
    #   FADE: short crossfade-in per active-word frame (~50ms).
    #   LIFT: active word draws ~8px higher than its siblings for a "pop".
    # Both ON by default; disable individually if any visual regression.
    CAPTION_FADE_ENABLED: bool = True
    CAPTION_LIFT_ENABLED: bool = True

    # Stop-scroll opener — a ~0.4s static high-saturation frame with the hook
    # text rendered HUGE, prepended BEFORE the main video. Silent (no audio
    # attached); TTS lands right after. Designed to halt mid-scroll viewers.
    STOP_SCROLL_ENABLED: bool = True
    STOP_SCROLL_DURATION_S: float = 0.6  # Increased from 0.4s for stronger impact
    STOP_SCROLL_ADD_SFX: bool = True  # Add attention-grabbing sound effect

    # Content quality auditor — LLM judges whole script across
    # hook/specificity/cta/coherence (1-5 each). Below threshold → regenerate.
    # Catches AI slop BEFORE render compute. Costs 1 extra LLM call per video
    # (≈ 1-3 if regenerations trigger).
    SCRIPT_JUDGE_ENABLED: bool = True
    SCRIPT_JUDGE_THRESHOLD: float = 3.5
    SCRIPT_JUDGE_MAX_RETRIES: int = 2

    # Virality stack (CA-CI).
    # CA — fire TG owner alert + comment-count probes at T+5/15min after publish.
    VELOCITY_LAUNCHER_ENABLED: bool = True
    # CB — viral hook template enforcer (POV / Wait for it / Nobody talks…).
    VIRAL_TEMPLATES_ENABLED: bool = True
    VIRAL_TEMPLATES_EPSILON: float = 0.30
    # CC — fast-poll comments every 5min for the first hour after publish.
    COMMENTS_FAST_POLL_ENABLED: bool = True
    # CD — boost music_perf weights ×1.3 for tracks flagged trending.
    TRENDING_SOUNDS_ENABLED: bool = True
    # CE — controversy auditor; if a script lacks any debatable claim, the LLM
    # judge decides whether to keep or regenerate.
    CONTROVERSY_AUDIT_ENABLED: bool = True
    CONTROVERSY_USE_LLM: bool = True
    CONTROVERSY_MIN_SCORE: int = 1
    # CF — replay-bait outro card on last 1.0s ("посмотри ещё раз").
    REPLAY_BAIT_ENABLED: bool = True
    REPLAY_BAIT_DURATION_S: float = 1.0
    # CG — post part-N pointer comments on adjacent series episode videos.
    SERIES_PIN_ENABLED: bool = True
    # CH — title-pattern → CTR feedback bandit refresh on analytics tick.
    TITLE_PERF_ENABLED: bool = True
    # CI — write a ready-to-upload bundle for TikTok / IG Reels after publish.
    CROSS_POST_EXPORT_ENABLED: bool = True

    # Retention stack (DA-DH).
    # DA — rapid-cut pacing: jump-cut between offsets of the same B-roll
    # so each scene has 2-3 micro-cuts at ~1.5s spacing.
    RAPID_CUT_ENABLED: bool = True
    RAPID_CUT_TARGET_S: float = 1.2     # was 1.5 — tighter cuts per viewer feedback

    # Scene count bounds — keeps the viewer from seeing the same b-roll too long.
    # For ~30s Shorts, 4-7 scenes => avg 4-7s per scene, further subdivided by
    # `rapid_cut` into ~1.2s micro-cuts.
    SCENES_FLOOR: int = 4
    SCENES_CEILING: int = 7
    # DB — guaranteed time-grid for pattern_interrupt (every N seconds).
    PATTERN_INTERRUPT_TIME_GRID_ENABLED: bool = True
    PATTERN_INTERRUPT_GRID_S: float = 4.5
    # DC — word-burst (large-scale pop on emphasis words).
    WORD_BURST_ENABLED: bool = True
    WORD_BURST_DURATION_S: float = 0.42
    # DD — cliffhanger injector (mini-zacepkas every ~7s).
    CLIFFHANGER_ENABLED: bool = True
    CLIFFHANGER_SPACING_S: float = 7.0
    # DE — keyword-synced cutaway flash on numbers / proper nouns.
    KEYWORD_CUTAWAY_ENABLED: bool = True
    KEYWORD_CUTAWAY_DURATION_S: float = 0.22
    # DF — next-video filmstrip teaser at the end (3 frames from prev video).
    NEXT_VIDEO_TEASER_ENABLED: bool = True
    NEXT_VIDEO_TEASER_DURATION_S: float = 1.6
    # DG — mid-hook reset phrase at ~T+8s for scripts ≥22s.
    MID_HOOK_ENABLED: bool = True
    # DH — visual brand lock (data/visual_brand.yaml is the source of truth).
    VISUAL_BRAND_ENABLED: bool = True

    # 8-Pillar retention framework: structural enforcement.
    # BA — Open Loop opener: prepend curiosity-gap sentence if LLM missed it.
    OPEN_LOOP_ENABLED: bool = True
    # BB — Micro Conflicts: inject 2-3 contrast connectors at flat beat gaps.
    MICRO_CONFLICTS_ENABLED: bool = True
    MICRO_CONFLICTS_MAX_INJECTIONS: int = 3
    # Code-card overlays: after the script is finalised, the LLM is asked
    # to surface 0-3 short code snippets with anchor phrases. Each card
    # is rendered Carbon-style and overlaid on top of B-roll while the
    # narrator says the corresponding line. Costs ~1 LLM call per video.
    CODE_CARDS_ENABLED: bool = True
    CODE_CARDS_MAX_PER_VIDEO: int = 3
    CODE_CARDS_DURATION_S: float = 4.5
    # Typewriter fallback: when Pexels b-roll fetch fails AND the scene
    # keyword matches one of the curated `data/code_snippets.yaml`
    # entries (enumerate / lambda / list comprehension / …) the pipeline
    # renders a Carbon-style typewriter MP4 in place of the dropped
    # scene. ~1.5s of work per fallback; replaces "snake-and-waterfall"
    # stock with code on the exact concept the narrator is teaching.
    TYPEWRITER_FALLBACK_ENABLED: bool = True
    TYPEWRITER_FALLBACK_DURATION_S: float = 6.0
    # Post-upload cleanup: after a video is successfully published to YT
    # the local render artifacts (final MP4, audio, sidecars, scene B-roll)
    # are no longer needed for distribution. We schedule them for delayed
    # deletion via ``disk_hygiene.cleanup_video_artifacts``. Grace lets
    # the operator inspect a freshly-published video before files vanish;
    # keep_mp4 retains just the deliverable while still reclaiming the
    # bulky scene/audio sources.
    POST_UPLOAD_CLEANUP_ENABLED: bool = True
    POST_UPLOAD_CLEANUP_GRACE_HOURS: float = 24.0
    POST_UPLOAD_CLEANUP_KEEP_MP4: bool = False
    # Delete a video's render artifacts right after it publishes, inside the
    # publish task itself (grace=0), instead of waiting for the daily
    # disk_hygiene sweep. The periodic sweep still runs as a backstop.
    POST_UPLOAD_CLEANUP_IMMEDIATE: bool = False
    # Audio validation gate — runs after compose, before publish. Detects
    # silent tracks (composer crashed mid-mix) AND missing-music regressions
    # (e.g. truncated ducked WAV, empty assets/music dir). REQUIRE_MUSIC
    # enables the chunked-RMS music presence heuristic. BLOCK_PUBLISH=False
    # by default keeps it advisory (loud warning, video still publishes);
    # set True for zero-tolerance environments.
    AUDIO_VALIDATE_ENABLED: bool = True
    AUDIO_VALIDATE_REQUIRE_MUSIC: bool = True
    AUDIO_VALIDATE_BLOCK_PUBLISH: bool = False
    # Liveness heartbeat — main process touches logs/heartbeat.txt every
    # HEARTBEAT_INTERVAL_S so an external watchdog can detect a hung
    # process (deadlocked, GIL-stuck) by mtime-staleness. Watchdog kills
    # and respawns when (now - mtime) > 3 * INTERVAL_S.
    HEARTBEAT_INTERVAL_S: int = 30
    # BD — Reveal Delay: payoff must land in last 30% — reorder beats if not.
    REVEAL_DELAY_ENABLED: bool = True
    # BE — Loop Ending: morph last ~0.45s into a copy of the first B-roll
    # frame so YT's auto-replay is seamless.
    LOOP_ENDING_ENABLED: bool = True
    LOOP_ENDING_DURATION_S: float = 0.45
    # BF — Retention Skeleton scorer: score every script against 8 pillars,
    # log to data/retention_skeleton_log.yaml for offline analysis.
    RETENTION_SKELETON_SCORE_ENABLED: bool = True

    # Ken Burns motion — slow zoom + pan applied to every B-roll scene.
    # Bandit picks a direction per video; weights credited via retention.
    KEN_BURNS_ENABLED: bool = True
    KEN_BURNS_EPSILON: float = 0.30

    # Dynamic Zoom — резкие scale-cut скачки зума на границах предложений.
    # Создаёт эффект «многокамерной съёмки» (multi-cam) из одного B-roll:
    # нечётные сегменты = zoom DYNAMIC_ZOOM_AMOUNT, чётные = 1.0x.
    # Стиль Hormozi. Работает поверх Ken Burns и hook zoom.
    DYNAMIC_ZOOM_ENABLED: bool = True
    DYNAMIC_ZOOM_AMOUNT: float = 1.12       # масштаб акцентного кадра
    DYNAMIC_ZOOM_MIN_SENTENCE_S: float = 2.0  # минимальный зазор между переключениями
    DYNAMIC_ZOOM_MAX_CUTS: int = 12         # максимум scale-cut на видео

    # Doodle annotation — hand-drawn red circle/arrow/underline at attention
    # cue phrases ("обрати внимание", "вот тут", "посмотри сюда").
    DOODLE_ENABLED: bool = True

    # Kinetic Captions — анимационные эффекты для акцентных слов в субтитрах:
    # scale-pop (25% увеличение), bounce (подпрыгивание), wiggle (дрожание
    # на warning-словах), color-pulse (пульсация яркости на win-словах).
    # Стиль Hormozi / MrBeast / Ali Abdaal.
    KINETIC_CAPTIONS_ENABLED: bool = True
    KINETIC_SCALE_POP: float = 1.25   # множитель размера шрифта для акцентных слов

    # Image cutaway — pop a small icon card on screen when the narrator says a
    # known keyword (Python, GitHub, Docker…). Triggers and labels live in
    # ``assets/icons/_manifest.yaml``. Drop a PNG at ``assets/icons/<icon>.png``
    # to use a real icon — falls back to a colored monogram disc otherwise.
    IMAGE_CUTAWAY_ENABLED: bool = True
    IMAGE_CUTAWAY_DURATION_S: float = 0.7
    IMAGE_CUTAWAY_MAX_PER_VIDEO: int = 4
    IMAGE_CUTAWAY_MIN_GAP_S: float = 3.0

    # Impact frame — a brief full-screen flash + radial speed-lines painted
    # at high-energy beats (end of hook, beat-aligned scene cuts, just
    # before the outro card opens). Adds "viral edit" punch to cuts.
    IMPACT_FRAME_ENABLED: bool = True
    IMPACT_FRAME_DURATION_S: float = 0.10
    IMPACT_FRAME_MAX_PER_VIDEO: int = 3
    IMPACT_FRAME_MIN_GAP_S: float = 2.0
    IMPACT_FRAME_INTENSITY: float = 0.85    # 0..1 — alpha of the white wash
    IMPACT_FRAME_SPEEDLINES: int = 14       # 0 disables the radial lines

    # Stat card — picks THE one big number in the script and reveals it as a
    # large centred card that ticks 0 → target, holds, then fades. At most
    # ONE per video. Suppresses ``number_callout`` for the same digit so we
    # don't double-pop. Co-exists with everything else.
    STAT_CARD_ENABLED: bool = True
    STAT_CARD_TICK_DUR_S: float = 0.40
    STAT_CARD_HOLD_DUR_S: float = 1.00
    STAT_CARD_FADE_DUR_S: float = 0.20

    # Lower-third nameplate — wide horizontal bar above the karaoke band
    # introducing a 'named entity' (Python, OpenAI, GitHub…) on first
    # mention. Reuses ``assets/icons/_manifest.yaml``. AT MOST ONE per
    # video. Suppresses the small image_cutaway badge for the same icon
    # so the brand never appears in two visual styles at once.
    NAMEPLATE_ENABLED: bool = True
    NAMEPLATE_HOLD_DUR_S: float = 1.6
    NAMEPLATE_FADE_IN_S: float = 0.20
    NAMEPLATE_FADE_OUT_S: float = 0.25

    # Question-mark sting — pop a big stylised "?" in the upper-third on
    # the LAST word of every '?'-sentence in the script. Reinforces the
    # rhythm of the question right before the payoff. Universal (works
    # on any topic, not just tech).
    QUESTION_STING_ENABLED: bool = True
    QUESTION_STING_DURATION_S: float = 0.55
    QUESTION_STING_MAX_PER_VIDEO: int = 2
    QUESTION_STING_MIN_GAP_S: float = 3.0

    # Satisfying split screen (ADHD-friendly top/bottom screen split).
    # OFF by default: it sacrifices the top half of the main b-roll for a
    # secondary satisfying clip. Useful as an A/B test, not as a default —
    # collapses our cinematic Ken-Burns work into a tiny window.
    SPLIT_SCREEN_SATISFYING_ENABLED: bool = False

    # Quiz cards (interactive Q&A cards). The overlay only fires when
    # the script contains a parseable ``Угадай:/Вопрос:/Quiz:`` block —
    # see ``core.quiz_inject`` for the prompt directive that asks the
    # LLM to embed one (probabilistic so we keep variety).
    QUIZ_CARDS_ENABLED: bool = True
    QUIZ_INJECT_ENABLED: bool = True
    QUIZ_INJECT_PROBABILITY: float = 0.5

    # VLM post-compose semantic judge — sends N keyframes plus the
    # narration script to a vision-capable LLM and scores how well
    # the visuals match the script. OFF by default: requires an
    # OpenAI API key and adds ~$0.0005 per video. When enabled,
    # postcompose_qa surfaces a "vlm_mismatch" warning when the
    # score < 0.5 and (optionally) blocks publish when score falls
    # below ``VLM_JUDGE_BLOCK_THRESHOLD`` (default 0.0 = never block).
    VLM_JUDGE_ENABLED: bool = False
    VLM_JUDGE_MODEL: str = "gpt-4o-mini"
    VLM_JUDGE_FRAMES: int = 4
    VLM_JUDGE_MAX_TOKENS: int = 300
    VLM_JUDGE_MAX_COST_USD: float = 0.05
    VLM_JUDGE_BLOCK_THRESHOLD: float = 0.0  # 0 = warn-only

    # Per-overlay binary A/B bandits. When enabled for a given overlay
    # the static ``<NAME>_ENABLED`` flag is *ignored* — the bandit
    # decides per-video whether to fire, based on retention from
    # previous renders. Cold-start: 50/50. Once each arm has
    # ``MIN_SAMPLES_PER_ARM`` measured videos and the retention delta
    # exceeds 2pp, weights tilt toward the better arm. Disabled by
    # default so prod stays deterministic until the operator opts in.
    OVERLAY_BANDIT_QUIZ_CARD_ENABLED: bool = False
    OVERLAY_BANDIT_AUDIO_WAVEFORM_ENABLED: bool = False
    OVERLAY_BANDIT_NEON_GLOW_ENABLED: bool = False
    OVERLAY_BANDIT_SPLIT_SCREEN_ENABLED: bool = False

    # Audio waveform (dynamic audio visualizer spectrogram)
    AUDIO_WAVEFORM_ENABLED: bool = True

    # Neon border glow (pulsating premium vignette)
    NEON_GLOW_ENABLED: bool = True

    # Speed-ramp freeze frames — 0.25s freeze on the B-roll at number-callout
    # and retention-zone moments, with subtle zoom punch. Audio plays through.
    SPEED_RAMP_ENABLED: bool = True
    SPEED_RAMP_DURATION_S: float = 0.25

    # Animated big-claim text reveal — typewriter character-by-character with
    # glitch on active char, on detected "claim" sentences.
    TEXT_REVEAL_ENABLED: bool = True

    # Color grading — per-series / per-topic LUT applied to the B-roll
    # layer. Same series_id always receives the same palette; topics route
    # to a palette via keyword match. "neutral" applies no transform.
    COLOR_GRADE_ENABLED: bool = True

    # Scene transition pool — bandit-picked transition style applied between
    # consecutive B-roll scenes. cut / crossfade / whip_blur / push_left /
    # zoom_punch. Off-by-default until enough samples accumulate.
    SCENE_TRANSITIONS_ENABLED: bool = True
    SCENE_TRANSITION_DURATION_S: float = 0.20
    SCENE_TRANSITION_EPSILON: float = 0.25

    # Keyword color emphasis — semantic per-word colour in the karaoke
    # subtitle line (warning=red, win=green, proper=cyan, number=orange,
    # emphasis=orange, plain=yellow). Lists in data/keyword_palette.yaml.
    KEYWORD_COLOR_ENABLED: bool = True

    # Pattern-interrupt overlays — short visual disruption (RGB-glitch /
    # color flash) at the seconds where retention_curve says THIS channel
    # consistently loses viewers. Capped at 3 per video. No-op until
    # retention zones are populated by analytics.
    PATTERN_INTERRUPT_ENABLED: bool = True
    PATTERN_INTERRUPT_DURATION_S: float = 0.08

    # On-screen citation overlay — when research module attached fact
    # bullets + sources, surface a lower-third pill (Wikipedia · ...) at
    # the moment the fact is being narrated. Soft-fail without word
    # timings or sources.
    CITATION_OVERLAY_ENABLED: bool = True
    CITATION_OVERLAY_DURATION_S: float = 1.5

    # Animated number callout — detect numbers/percentages/years in the
    # script, time-align with TTS, render as huge bouncing-text overlay.
    NUMBER_CALLOUT_ENABLED: bool = True
    NUMBER_CALLOUT_DURATION_S: float = 0.6

    # Visual hook variant pool — bandit-picked stop-scroll opener style
    # (static_pop / zoom_pulse / flash_invert / slide_in_text / split_diag).
    # Falls back to legacy static-only frame when disabled.
    VISUAL_HOOK_POOL_ENABLED: bool = True
    VISUAL_HOOK_EPSILON: float = 0.20

    # Channel watermark — persistent corner overlay with @CHANNEL_HANDLE
    # and optional logo from BRAND_LOGO_PATH (defaults to assets/brand/logo.png).
    WATERMARK_ENABLED: bool = True
    WATERMARK_OPACITY: float = 0.35
    WATERMARK_POSITION: str = "top_right"  # top_right | top_left | bottom_*
    BRAND_LOGO_PATH: str = ""              # optional, relative to project root

    # Outro brand stamp — short end-card with full-size logo + handle.
    BRAND_STAMP_ENABLED: bool = True
    BRAND_STAMP_DURATION_S: float = 1.5
    BRAND_TAGLINE: str = ""

    # Daily backup of data/*.yaml + sqlite db into data/.backup/YYYY-MM-DD/.
    # Cheap insurance against accidental wipes / corrupt yaml / disk faults.
    BACKUP_ENABLED: bool = True
    BACKUP_RETENTION_DAYS: int = 14
    # Off-machine mirror. If set, each daily snapshot is also copied to
    # this path (USB drive, mounted OneDrive/GDrive/Dropbox folder,
    # network share — anything shutil.copytree can write to). Without
    # this, a dead SSD kills both prod AND its local backups.
    BACKUP_OFFSITE_PATH: str = ""

    # Dry-run mode for the publish path. When True, the YouTube upload
    # is replaced with a local file copy + synthetic external_id; the
    # rest of the pipeline (TTS, compose, brand-safe, fact-check) runs
    # normally. Use to test pipeline changes without burning YT quota
    # or polluting the channel with experimental output. Toggle via
    # ``python scripts/dry_run.py on|off`` for sticky changes, or
    # ``DRY_RUN_PUBLISH=1`` in ``.env`` for permanent dev boxes.
    DRY_RUN_PUBLISH: bool = False
    # Passphrase used to encrypt the secrets bundle (``.env``,
    # ``client_secret.json``, ``youtube_token.pickle``). Loaded from
    # env so it doesn't accidentally end up in git. Without it, secrets
    # are simply omitted from the backup — yaml/db are still backed up.
    BACKUP_PASSPHRASE: str = ""

    # Health monitor — periodic probe of pipeline freshness, circuit breakers,
    # disk usage, log heartbeat, QG rejection rate, YT quota; on transitions
    # DMs the configured TELEGRAM_OWNER_CHAT_ID. Throttled to one alert per
    # issue per HEALTH_REPEAT_HOURS so a single root cause won't spam.
    HEALTH_ALERT_ENABLED: bool = True
    HEALTH_CHECK_INTERVAL_MIN: int = 15

    # Mid-roll cliffhanger — between beat 2 and 3 inject a short LLM-generated
    # teaser ("но дальше — самое странное") that leads into the next beat.
    # Targets the known retention dip at ~30-50% of Shorts runtime. One extra
    # LLM call per video. Skipped if the next beat already has a teaser.
    MID_CLIFFHANGER_ENABLED: bool = True
    MID_CLIFFHANGER_AFTER_BEAT: int = 2

    # Script quality auto-retry (DI). After the LLM generates the
    # initial script, run a structural retention check (cliffhanger
    # density + mid-hook reset). If score < threshold, regenerate
    # with a rotated ``hook_style`` up to ``MAX_RETRIES`` times before
    # accepting whatever we have. Cheap: each retry is ~30s of LLM
    # time vs ~10 minutes of compose downstream — catching one weak
    # script saves more than the gate costs across all videos.
    SCRIPT_QUALITY_RETRY_ENABLED: bool = True
    SCRIPT_QUALITY_THRESHOLD: float = 0.5  # 0.5 = pass at least one of
                                            # cliffhanger / mid_hook
    SCRIPT_QUALITY_MAX_RETRIES: int = 2

    # Per-video cost & quota tracking. Records LLM tokens, TTS chars, image
    # generations and YouTube quota into data/cost_log.yaml so the dashboard
    # can show $/video and $/1k-views.
    COST_TRACKING_ENABLED: bool = True

    # ── Hook formula performance optimization ──
    # Blocked formulas: these hooks consistently underperform (<41% retention).
    # pick_formula() skips them entirely. Data-driven from hook_perf.yaml.
    BLOCKED_HOOK_FORMULAS: list = [
        "youre_in_year",     # 32.0% retention (3 samples)
        "lifehack_payoff",   # 37.8% retention (3 samples)
        "everyone_wrong",    # 39.9% retention (3 samples) - REMOVED from block, too early
        "wait_what",         # 39.6% retention (2 samples) - REMOVED, needs more data
        "checklist_n",       # 40.4% retention (2 samples)
        "tier_list",         # 40.9% retention (4 samples)
        "stop_doing",        # New block - too aggressive for tech audience
    ]
    # Boost multipliers for top-performing formulas. Applied on top of
    # retention-based weights in pick_formula().
    HOOK_BOOST_MULTIPLIERS: dict = {
        "promise_payoff": 3.0,   # 96.8% retention — CHAMPION, boost heavily
        "before_after": 2.5,     # 83.4% retention — proven winner
        "shock_stat": 2.0,       # 83.3% retention — reliable performer
        "two_camps": 2.0,        # 82.0% retention — polarization works
        "quiz_pick": 1.5,        # Good for engagement
        "secret_cost": 1.5,      # Curiosity driver
        "three_mistakes": 1.3,   # Open loop works
    }
    # If average retention of first 3 buckets < this threshold, inject
    # a "critical first 3 seconds" warning into the LLM prompt.
    RETENTION_CRITICAL_DROP_THRESHOLD: float = 1.0

    # Hook duel — generate N hook candidates from DIFFERENT formulas, score
    # each via hook_judge, splice the winner into the script. Layer ON TOP of
    # the existing single-formula generation. Costs N+1 LLM calls per video.
    HOOK_DUEL_ENABLED: bool = True
    HOOK_DUEL_N: int = 2

    # Auto-remix top performers — periodic job mines the channel's recent
    # top videos (by views * retention) and enqueues fresh-angle remixes
    # as candidate topics. The scheduler picks from that queue with
    # AUTO_REMIX_PROBABILITY before falling through to other sources.
    AUTO_REMIX_ENABLED: bool = True
    AUTO_REMIX_PROBABILITY: float = 0.20
    AUTO_REMIX_TOP_K: int = 3
    AUTO_REMIX_WINDOW_DAYS: int = 14
    AUTO_REMIX_MIN_VIEWS: int = 100
    AUTO_REMIX_MAX_PER_RUN: int = 1

    # Dynamic CTA optimizer — bandit picks one CTA from a curated bank,
    # weighted by per-CTA sub-rate (subscribers_gained / views). Replaces
    # the hard-coded `cta_type` for the LLM end-of-script directive.
    CTA_OPTIMIZER_ENABLED: bool = True
    CTA_EPSILON: float = 0.15

    # Telegram owner control panel — admin commands like /queue, /pause,
    # /republish are gated to this chat_id only. Find yours by DMing
    # @userinfobot. Empty string = no admin commands available.
    TELEGRAM_OWNER_CHAT_ID: str = ""
    AUTO_PLAYLISTS_ENABLED: bool = True  # series → YouTube playlist (auto-create + append)
    SELF_QA_ENABLED: bool = True        # FAQ block in description + seed comment for engagement

    # Channel branding & growth
    CHANNEL_HANDLE: str = "@aidevshorts"        # used in subscribe overlay + outro
    SUB_OVERLAY_ENABLED: bool = True            # show animated SUBSCRIBE pill at last 2s
    SUB_OVERLAY_MULTI_TRIGGER: bool = True      # Also show at 50% mark for longer videos
    SUB_OVERLAY_WITH_SFX: bool = True           # Add notification sound effect
    TELEGRAM_BOT_TOKEN: str = ""                # for cross-posting (BotFather → /newbot)
    TELEGRAM_BOT_USERNAME: str = ""             # without @ — enables /start deep-link in description
    TELEGRAM_CHANNEL_ID: str = ""               # @aidevshorts or numeric -1001234567890
    TELEGRAM_CROSS_POST_ENABLED: str = "1"      # "0" to silently disable (e.g. when api.telegram.org is unreachable)
    # When True the pipeline runs a long-poll loop in a daemon thread that
    # responds to /start commands with the lead magnet from
    # data/telegram_lead_magnet.yaml. Bot must be configured (token+username).
    TELEGRAM_BOT_DM_ENABLED: bool = True
    # Lead-magnet deep-link key sent in YT description (must match a top-level
    # entry in data/telegram_lead_magnet.yaml).
    TELEGRAM_LEAD_MAGNET_KEY: str = "prompts"
    # When True, after each successful YT publish the bot DMs every opted-in
    # user with a link to the new Short. ~95% open rate vs ~10% channel posts;
    # the early views are the single strongest signal for YT's Shorts feed.
    TELEGRAM_BROADCAST_ENABLED: bool = True
    AUTO_REPLY_ENABLED: bool = True             # bot replies to viewer comments
    AUTO_REPLY_MAX_PER_VIDEO: int = 5           # how many top comments to reply to per video

    # Monetization
    AFFILIATE_ENABLED: bool = True       # inject relevant referral links into description
    TELEGRAM_CHANNEL_URL: str = ""       # e.g. "https://t.me/aidevshorts"
    TELEGRAM_LEAD_MAGNET_RU: str = (
        "🎁 Все промпты и шаблоны из роликов — в Telegram-канале (бесплатно): "
    )
    TELEGRAM_LEAD_MAGNET_EN: str = ""

    # FG — brand-safe content filter. Pre-publish gate that blocks scripts
    # exceeding a risk score on profanity / violence / dangerous-acts /
    # medical-claims keyword lists. See core/brand_safe.py.
    BRAND_SAFE_ENABLED: bool = True

    # EG — auto-pin top engagement comment ~24h after publish.
    COMMENT_PIN_ENABLED: bool = True

    # FE — pinned lead-magnet comment (Telegram channel CTA) on each upload.
    LEAD_MAGNET_PIN_ENABLED: bool = True
    # If True, the lead-magnet comment also posts on series episodes,
    # potentially overriding the series Part-N pointer. Default False so
    # series_pin keeps priority for episodes.
    LEAD_MAGNET_OVERRIDE_SERIES_PIN: bool = False

    # FF — revenue-per-video tracker (YT Analytics monetary scope).
    REVENUE_TRACKER_ENABLED: bool = True

    # FA — sponsor-slot eligibility detector.
    SPONSOR_SLOT_ENABLED: bool = True
    SPONSOR_MIN_VIEWS_48H: int = 5000
    SPONSOR_MIN_RETENTION_PCT: float = 50.0
    SPONSOR_MIN_ENGAGEMENT_PCT: float = 4.0
    SPONSOR_MAX_BRAND_RISK: float = 0.30

    # FD — outro CTA (membership / Patreon / Boosty / Ko-fi / Telegram).
    # Only providers with a configured URL are picked.
    OUTRO_CTA_ENABLED: bool = True
    OUTRO_CTA_PROVIDERS: list = ["telegram"]
    OUTRO_CTA_EPSILON: float = 0.2
    PATREON_URL: str = ""
    BOOSTY_URL: str = ""
    KOFI_URL: str = ""
    MEMBERSHIP_JOIN_URL: str = ""

    # FC — subtle merch overlay (last 2.5s, opposite corner from teaser).
    MERCH_OVERLAY_ENABLED: bool = False
    MERCH_PRODUCT_NAME: str = ""

    # FH — sponsor pitch deck auto-generator.
    SPONSOR_DECK_ENABLED: bool = True

    # EE — long-form crosspost end-screen frame.
    END_SCREEN_ENABLED: bool = True
    YOUTUBE_CHANNEL_HANDLE: str = ""

    # GA — collab / feature-fit candidate finder.
    COLLAB_FINDER_ENABLED: bool = True

    # GB — comment-bait phrase bandit (last-line CTA-attached prompt).
    COMMENT_BAIT_ENABLED: bool = True
    COMMENT_BAIT_EPSILON: float = 0.25

    # GC — niche-pivot detector (per-format performance trend alerts).
    NICHE_PIVOT_ENABLED: bool = True

    # GD — viral-loop chain queue (auto-followups for early-viral hits).
    VIRAL_LOOP_ENABLED: bool = True
    VIRAL_LOOP_FOLLOWUPS: int = 2

    # GE — reply-mining → topic queue auto-feed.
    REPLY_TOPIC_FEED_ENABLED: bool = True

    # GF — subscriber milestone celebrations.
    MILESTONE_ENABLED: bool = True
    MILESTONE_LEVELS: list = []  # [] → use built-in defaults

    # GG — cross-creator shoutout detector. Off by default; opt-in when
    # signature terms (BRAND_NAME / SHOUTOUT_TERMS) are configured.
    SHOUTOUT_DETECTOR_ENABLED: bool = False
    BRAND_NAME: str = ""
    SHOUTOUT_TERMS: list = []

    # GH — channel-trailer auto-refresh (monthly).
    CHANNEL_TRAILER_ENABLED: bool = True

    # HB — A/B hook-length bandit.
    AB_HOOK_LENGTH_ENABLED: bool = True
    HOOK_LENGTH_BUCKETS: list = [15, 18, 22, 26, 32]   # tenths-of-second
    HOOK_LENGTH_EPSILON: float = 0.25

    # HC — pipeline anomaly detector.
    ANOMALY_DETECTOR_ENABLED: bool = True
    ANOMALY_Z_THRESHOLD: float = 2.0

    # HE — daily ops dashboard digest.
    OPS_DASHBOARD_ENABLED: bool = True

    # HF — multi-channel orchestrator (off until channels.yaml is populated).
    MULTI_CHANNEL_ENABLED: bool = False

    # HH — daily / monthly budget caps. Fail-open: 0 == unlimited.
    BUDGET_GUARD_ENABLED: bool = True
    BUDGET_DAILY_USD: float = 5.0
    BUDGET_MONTHLY_USD: float = 100.0
    BUDGET_SOFT_CAP_FRAC: float = 0.80

    # IA — trend nowcasting (momentum forecast).
    TREND_NOWCAST_ENABLED: bool = True

    # IB — semantic topic clustering (TF-IDF char-trigram cosine).
    TOPIC_CLUSTERS_ENABLED: bool = True

    # IC — pre-publish topic deduplication gate.
    DEDUP_TOPIC_ENABLED: bool = True
    DEDUP_BLOCK_THRESHOLD: float = 0.85
    DEDUP_WARN_THRESHOLD: float = 0.70

    # ID — audience persona learning from comment replies.
    AUDIENCE_PERSONA_ENABLED: bool = True

    # IE — predictive view-count model (closed-form OLS).
    VIEW_PREDICTOR_ENABLED: bool = True

    # IF — hindsight hook few-shot injector.
    HINDSIGHT_HOOKS_ENABLED: bool = True
    HINDSIGHT_HOOKS_TOP_K: int = 5

    # IG — transcript highlight extractor (peaks in retention curve).
    HIGHLIGHT_EXTRACTOR_ENABLED: bool = True

    # IH — content-gap finder (combines clusters + trends + viewer-questions).
    CONTENT_GAP_ENABLED: bool = True

    # Smart publish timing — defer publish tasks to peak audience hours.
    SMART_PUBLISH_ENABLED: bool = True
    PUBLISH_TIMEZONE: str = "Europe/Moscow"  # IANA tz name
    # Peak windows (local time, 24h). Comma-separated HH:MM-HH:MM ranges.
    # Optimized for Russian tech audience: morning commute + lunch + evening peak
    PUBLISH_PEAK_WINDOWS: str = "07:30-09:30,12:00-13:30,18:00-22:00"
    # Spread published videos across peak by this min interval.
    PUBLISH_MIN_GAP_MINUTES: int = 75  # Reduced from 90 for more frequency

    # Burst publish: stack N videos into a single peak window (gap shrinks
    # from PUBLISH_MIN_GAP_MINUTES to PUBLISH_BURST_GAP_MIN for the first
    # N inside that window). YT's session-feed algorithm bundles same-channel
    # Shorts published close together — we get cross-promo within one feed
    # cluster. Set BURST_COUNT=1 to disable (legacy spread-out behaviour).
    PUBLISH_BURST_COUNT: int = 3  # Increased from 2 for stronger clustering
    PUBLISH_BURST_GAP_MIN: int = 12  # Increased from 8 for safer spacing

    # Cut-velocity boost: clamp the first background scene to this many
    # seconds so an early visual cut lands at ~1.5-2s — the moment when
    # Shorts scroll-away peaks. Excess time is donated to scene 2.
    CUT_VELOCITY_FIRST_S: float = 1.5  # Reduced from 1.8s for faster hook

    # Thumbnail face-zoom: when cv2 detects a face in the chosen frame,
    # crop around it (head + shoulders) before scaling up. Doubles CTR
    # in YouTube studies. No-op without `opencv-python(-headless)`.
    THUMBNAIL_FACE_ZOOM: bool = True

    # Viral thumbnail enhancements (emoji, red circle, aggressive color grading)
    THUMBNAIL_VIRAL_MODE: bool = True

    # News-jacking: surface fresh AI/dev RSS items as candidate topics.
    # Stories matching NICHE_KEYWORDS within NEWS_MAX_AGE_HOURS get
    # priority over comment_topics / reply_mining / queue. Algorithmic
    # boost on day-of-release is real — 5-10x feed pickup vs evergreen.
    NEWS_JACKING_ENABLED: bool = True
    NEWS_PROBABILITY: float = 0.35       # per-tick chance to attempt news pick
    NEWS_MAX_AGE_HOURS: int = 24
    # Default feeds: Russian AI/ML/GPT hubs on Habr + 3DNews tech feed.
    # All produce RU-language titles + RU-language articles, so the digest
    # links land on Russian pages. To add English sources back, override
    # NEWS_FEEDS in .env (and set NEWS_HN_ENABLED=True).
    NEWS_FEEDS: str = (
        "https://habr.com/ru/rss/hub/artificial_intelligence/articles/,"
        "https://habr.com/ru/rss/hub/machine_learning/articles/,"
        "https://3dnews.ru/news/rss/"
    )
    # Hacker News is English-only — keep off when targeting RU audience.
    NEWS_HN_ENABLED: bool = False
    NEWS_HN_LIMIT: int = 25

    # Daily AI-news digest posted to the Telegram channel (separate from
    # news-jacking which generates Shorts). Keeps the channel populated
    # even on days the pipeline doesn't ship a video.
    NEWS_DIGEST_ENABLED: bool = True
    NEWS_DIGEST_TOP_K: int = 5

    # Trending-audio biasing — refresh YouTube Most-Popular Music titles
    # and boost local music tracks whose filename genre overlaps with
    # currently-trending titles. Quota cost: 1 unit per refresh.
    TRENDING_AUDIO_ENABLED: bool = True
    TRENDING_AUDIO_REGION: str = "RU"

    # Audio post-processing (loudnorm + high-pass for clean voice)
    AUDIO_NORMALIZE: bool = True
    AUDIO_LOUDNESS_LUFS: float = -16.0  # YouTube target ~ -14, voice-only -16 sounds natural
    AUDIO_HIGHPASS_HZ: int = 80
    
    # Pipeline settings
    MAX_CONCURRENT_TASKS: int = 3
    RETRY_ATTEMPTS: int = 3
    RETRY_DELAY: int = 5
    
    # Logging
    LOG_LEVEL: str = "INFO"
    LOG_FORMAT: str = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    
    # Scheduler
    SCHEDULER_ENABLED: bool = True
    SCHEDULER_INTERVAL_MINUTES: int = 144  # 10 videos / day
    
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
