"""
Pipeline orchestration for AI Shorts Factory
Full chain: generate script -> TTS -> compose video -> publish to YouTube.
"""

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from config import settings
from core.analyzer import TopicAnalyzer
from core.db import db, init_db
from core.generator import ScenarioGenerator
from core.logger import logger
from core.models import Task, Topic, Video, VideoStatus
from core.scheduler import Scheduler
from core.tts_service import tts_service
from core.video_composer import video_composer
from core.youtube_publisher import youtube_publisher
from core.stock_video import fetch_background
from core.visual_keywords import scene_keywords
from core.metadata_generator import generate_metadata
from core.transcriber import transcribe_words
from core.step_timer import step as _step_timer
from core.quality_gate import validate as qg_validate
from core.thumbnail import extract as extract_thumbnail
from core.scene_align import split_beats, align_beats
from core.ab_select import pick_best_script


def utcnow():
    # Return naive UTC datetime — Task.run_after is stored as naive
    # (no tzinfo). Mixing aware and naive datetimes breaks SQLAlchemy
    # comparisons on SQLite, silently filtering out deferred publish
    # tasks (the query `run_after <= utcnow()` evaluates to False
    # when one side is aware and the other is naive).
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Pipeline:
    """Main pipeline for content generation"""

    def __init__(self):
        self.running = False
        self.generator = ScenarioGenerator()
        self.analyzer = TopicAnalyzer()
        self.scheduler = Scheduler()

    async def initialize(self):
        logger.info("Initializing pipeline...")
        init_db()
        self._reset_zombie_tasks()
        self._reset_zombie_videos()
        self.scheduler.start()
        logger.info("Pipeline initialized successfully")

    def _reset_zombie_tasks(self):
        """Reset tasks left in_progress by a previous crash so they can be retried."""
        with db.get_session() as session:
            zombies = session.query(Task).filter(Task.status == "in_progress").all()
            if not zombies:
                return
            for t in zombies:
                t.status = "pending"
                t.run_after = utcnow()
                t.error_message = (t.error_message or "") + " | reset on pipeline restart"
            session.commit()
            logger.warning(f"Pipeline: reset {len(zombies)} zombie in_progress task(s) -> pending")

    def _reset_zombie_videos(self):
        """Mark stale GENERATING videos as FAILED.

        Pipeline crashes (heap corruption, kill -9, watchdog memory-cap)
        leave Video rows in GENERATING with audio but no video. They never
        recover: the corresponding Task was already reset to ``pending``
        and will create a NEW Video row for the same topic — meanwhile
        the old row sits in GENERATING forever, polluting dashboards and
        triggering ``dedup_topic`` blocks.
        Threshold (2h) is conservative: a real compose() takes 5-15min;
        anything older than 2h is unambiguously a crash leftover.
        """
        from datetime import timedelta
        cutoff = utcnow() - timedelta(hours=2)
        with db.get_session() as session:
            zombies = (
                session.query(Video)
                .filter(Video.status == VideoStatus.GENERATING)
                .filter(Video.updated_at < cutoff)
                .all()
            )
            if not zombies:
                return
            ids = []
            for v in zombies:
                v.status = VideoStatus.FAILED
                ids.append(v.id)
            session.commit()
            logger.warning(
                f"Pipeline: marked {len(ids)} zombie video(s) as FAILED "
                f"(stuck in GENERATING > 2h): {ids[:10]}{'...' if len(ids) > 10 else ''}"
            )

    async def run(self):
        await self.initialize()
        self.running = True
        logger.info("Pipeline started")

        from core.net_resilience import heartbeat, detect_wake, wait_for_network

        while self.running:
            try:
                # Detect OS sleep / long pause; if so, wait for network to stabilise.
                gap = detect_wake()
                if gap > 0:
                    logger.warning(
                        f"Pipeline: detected ~{gap:.0f}s gap (likely OS wake). "
                        f"Waiting for network..."
                    )
                    await asyncio.to_thread(wait_for_network, 60.0)
                heartbeat()

                await self.process_tasks()
                await asyncio.sleep(5)
            except Exception as e:
                # Top-level guard: ANY uncaught error must not kill the pipeline.
                # We log, sleep, and continue. Transient SSL/network errors are common.
                logger.opt(exception=True).error(f"Pipeline error: {e}")
                await asyncio.sleep(15)

    async def process_tasks(self):
        with db.get_session() as session:
            from sqlalchemy import or_
            pending = (
                session.query(Task)
                .filter(Task.status == "pending")
                .filter(or_(Task.run_after.is_(None), Task.run_after <= utcnow()))
                .order_by(Task.run_after.is_(None).desc(), Task.created_at.asc())
                .limit(settings.MAX_CONCURRENT_TASKS)
                .all()
            )
            if not pending:
                return
            logger.info(f"Processing {len(pending)} pending tasks")
            for task in pending:
                await self.execute_task(task, session)

    async def execute_task(self, task: Task, session):
        logger.info(f"Executing task {task.id}: {task.task_type}")
        try:
            task.status = "in_progress"
            task.started_at = utcnow()
            session.commit()

            if task.task_type == "generate":
                await self.generate_full(task, session)
            elif task.task_type == "analyze":
                await self.analyze_topic(task, session)
            elif task.task_type == "publish":
                await self.publish_video(task, session)
            else:
                raise ValueError(f"Unknown task type: {task.task_type}")

            task.status = "completed"
            task.completed_at = utcnow()
            session.commit()

        except Exception as e:
            task.retry_count += 1
            task.error_message = str(e)
            # HG — smart retry: classify error & schedule next attempt with
            # exponential backoff. 'permanent' errors short-circuit retries.
            applied_kind = None
            try:
                from core.smart_retry import apply as _retry_apply, classify as _retry_classify
                applied_kind = _retry_classify(str(e))
            except Exception:
                applied_kind = None
            if applied_kind == "permanent":
                try:
                    _retry_apply(task, error=str(e))
                except Exception:
                    task.status = "failed"
                logger.opt(exception=True).error(
                    f"Task {task.id} permanent failure: {e}"
                )
            elif task.retry_count < settings.RETRY_ATTEMPTS:
                if applied_kind in ("transient", "quota", "unknown"):
                    try:
                        _retry_apply(task, error=str(e))
                    except Exception:
                        task.status = "pending"
                else:
                    task.status = "pending"
                import traceback
                tb_str = "".join(traceback.format_exception(type(e), e, e.__traceback__))
                logger.warning(
                    f"Task {task.id} failed (attempt {task.retry_count}); "
                    f"retrying [{applied_kind}]. {e}\n{tb_str}"
                )
            else:
                task.status = "failed"
                logger.opt(exception=True).error(f"Task {task.id} failed permanently: {e}")
            session.commit()

    # --- Full pipeline: script -> tts -> video -> publish ---
    async def generate_full(self, task: Task, session):
        # HH — budget guard. Refuse to start new paid work if daily /
        # monthly caps are exceeded. Raises BudgetExceeded which the
        # smart_retry classifier maps to 'permanent' (no infinite loop).
        if getattr(settings, "BUDGET_GUARD_ENABLED", True):
            try:
                from core.budget_guard import check_or_raise as _budget_check
                _budget_check()
            except Exception as e:
                # BudgetExceeded subclasses RuntimeError → bubbles up as
                # a permanent failure via smart_retry's pattern matcher.
                raise

        config = json.loads(task.config) if task.config else {}
        topic = config.get("topic", "AI Technology")

        # IC — pre-script topic deduplication. Refuse to spend any budget
        # on a topic that's >85% similar to something we already published
        # or queued. Raises a permanent error (smart_retry classifies as
        # 'permanent' via 'dedup_topic blocked' substring → no retry loop).
        if getattr(settings, "DEDUP_TOPIC_ENABLED", True):
            try:
                from core.dedup_topic import check_or_raise as _dedup_check
                _dedup_check(topic)
            except Exception:
                raise

        format_type = config.get("format_type", "educational")

        logger.info(f"[task {task.id}] generate_full for topic: {topic}")

        # Checkpoint resume: if this task already created a Video on a previous
        # run (e.g. it crashed mid-render and got retried), pick up where we
        # left off instead of duplicating LLM/TTS/stock work. Each step below
        # checks `video.<field>` and the on-disk artifact before regenerating.
        # Disable via `CHECKPOINT_RESUME_ENABLED=False` for forced clean runs.
        resume_enabled = bool(getattr(settings, "CHECKPOINT_RESUME_ENABLED", True))
        video = None
        if resume_enabled and task.video_id:
            video = session.query(Video).filter_by(id=task.video_id).first()
            if video:
                logger.info(
                    f"[task {task.id}] resume: found existing video {video.id} "
                    f"(status={video.status}, has_script={bool(video.script)}, "
                    f"has_audio={bool(video.audio_path)}, has_video={bool(video.video_path)})"
                )

        if video is None:
            video = Video(
                topic=topic,
                format_type=format_type,
                status=VideoStatus.GENERATING,
                hook_style=config.get("hook_style", "curiosity"),
                content_type=config.get("content_type", "fact"),
                cta_type=config.get("cta_type", "follow"),
            )
            session.add(video)
            session.commit()
            task.video_id = video.id
            session.commit()

        # Bind ambient video id so cost_tracker can attribute LLM/TTS calls
        # to this run without threading video_id through every call site.
        try:
            from core.cost_tracker import set_current_video as _cost_bind
            _cost_bind(video.id)
        except Exception:
            pass

        # 1. LLM script — A/B: generate N variants in parallel, judge picks best.
        # If this task is part of a series, inject a teaser hint for the closing beat.
        gen_config = dict(config)
        teaser = config.get("series_teaser_hint")
        if teaser:
            gen_config["topic"] = f"{config.get('topic','')}. {teaser}"

        # Resume short-circuit: if we already have a script from a previous
        # attempt of this task, reuse it (saves the most expensive LLM step).
        script_was_resumed = False
        if resume_enabled and video.script and len(video.script.strip()) > 40:
            script = video.script
            script_was_resumed = True
            logger.info(f"[task {task.id}] resume: reusing existing script ({len(script)} chars)")
        else:
            n_variants = int(config.get("ab_variants", settings.AB_VARIANTS))
            if n_variants > 1:
                _gen_one = lambda: self.generator.generate_with_config(gen_config)
            else:
                _gen_one = lambda: self.generator.generate_with_config(gen_config)
            # Wrap the generator in the content quality auditor — judges the
            # whole script across hook/specificity/cta/coherence and
            # regenerates if below threshold. Disabled per setting.
            with _step_timer("pipeline.script_gen", video_id=video.id,
                             n_variants=n_variants):
                try:
                    from core.script_judge import judge_or_regenerate
                    async def _auditor():
                        if n_variants > 1:
                            return await pick_best_script(_gen_one, n=n_variants)
                        return await _gen_one()
                    script = await judge_or_regenerate(
                        _auditor, topic=gen_config.get("topic", "")
                    )
                except Exception as e:
                    logger.warning(f"[task {task.id}] script auditor skipped ({e})")
                    if n_variants > 1:
                        script = await pick_best_script(_gen_one, n=n_variants)
                    else:
                        script = await _gen_one()

            # Retention quality gate. ``script_judge`` audits *content
            # specificity*; this gate adds *structural* checks
            # (cliffhanger density + mid-hook reset) that the LLM mostly
            # gets right or wrong on first draft — no injector downstream
            # can manufacture missing cliffhangers post-hoc, so a retry
            # with a rotated hook_style is the only fix. Cheap: each
            # retry is one LLM call (~30s) vs ~10 minutes of compose.
            if getattr(settings, "SCRIPT_QUALITY_RETRY_ENABLED", True):
                try:
                    from core.script_quality import (
                        should_retry as _q_should_retry,
                        next_hook_style as _q_next_hook,
                    )
                    _max_retries = int(getattr(
                        settings, "SCRIPT_QUALITY_MAX_RETRIES", 2
                    ))
                    _threshold = float(getattr(
                        settings, "SCRIPT_QUALITY_THRESHOLD", 0.5
                    ))
                    _tgt = float(getattr(
                        settings, "VIDEO_TARGET_DURATION_S", 30.0
                    ))
                    for _retry_n in range(_max_retries):
                        _retry, _info = _q_should_retry(
                            script,
                            target_duration_s=_tgt,
                            threshold=_threshold,
                            retries_done=_retry_n,
                            max_retries=_max_retries,
                        )
                        if not _retry:
                            # Always log the final gate decision so it's
                            # visible in `step_timer` data and ad-hoc log
                            # greps; without this the gate is invisible
                            # when scripts pass on first try (most common
                            # path).
                            _passed_reasons = _info.get("reasons") or []
                            if _passed_reasons:
                                logger.info(
                                    f"[task {task.id}] script_quality: "
                                    f"PASS score={_info['score']} after "
                                    f"{_retry_n} retries (residual: "
                                    f"{_passed_reasons})"
                                )
                            else:
                                logger.info(
                                    f"[task {task.id}] script_quality: "
                                    f"PASS score={_info['score']} clean"
                                )
                            break
                        _old_style = gen_config.get("hook_style", "")
                        _new_style = _q_next_hook(_old_style)
                        logger.info(
                            f"[task {task.id}] script_quality: "
                            f"score={_info['score']} < {_threshold} "
                            f"(reasons={_info['reasons']}); retry "
                            f"#{_retry_n + 1}/{_max_retries} with "
                            f"hook_style={_old_style!r} -> {_new_style!r}"
                        )
                        gen_config["hook_style"] = _new_style
                        if n_variants > 1:
                            script = await pick_best_script(
                                _gen_one, n=n_variants
                            )
                        else:
                            script = await _gen_one()
                except Exception as e:
                    logger.warning(
                        f"[task {task.id}] script_quality gate skipped ({e})"
                    )

        # On a fresh script, run fact-check + hook polish. On resume we skip
        # both — they were already applied when the script was first saved.
        if not script_was_resumed:
            # 1b. Fact-check pass (softens fabricated specifics).
            if getattr(settings, "FACT_CHECK_ENABLED", True):
                try:
                    from core.fact_check import fact_check
                    script, report = await fact_check(script)
                    if report.get("changed"):
                        logger.info(f"[task {task.id}] fact-check revised script "
                                    f"({len(report.get('issues', []))} issues)")
                except Exception as e:
                    logger.warning(f"[task {task.id}] fact-check skipped ({e})")

            # 1b-bis. Hook polish — the first 1-2 seconds drive ~70% of Shorts
            # retention, so we invest one extra LLM round-trip to grade & (if
            # necessary) rewrite just the opening sentence. Fail-open.
            if getattr(settings, "HOOK_JUDGE_ENABLED", True):
                try:
                    from core.hook_judge import polish_hook_if_weak
                    threshold = float(getattr(settings, "HOOK_JUDGE_THRESHOLD", 7.0))
                    script = await polish_hook_if_weak(
                        script, topic=config.get("topic", ""), threshold=threshold,
                    )
                except Exception as e:
                    logger.warning(f"[task {task.id}] hook_judge skipped ({e})")

            # 1b-ter. Hook DUEL — generate N hook candidates from DIFFERENT
            # formulas, score each, splice the winner into the final script.
            # Wins on top of single-formula generation: the floor of the worst
            # formula's draw is replaced by the best of N. Each candidate's
            # score is logged for retrospective formula-weight refresh.
            if getattr(settings, "HOOK_DUEL_ENABLED", True):
                try:
                    from core.hook_duel import duel_and_splice
                    n = int(getattr(settings, "HOOK_DUEL_N", 2))
                    new_script, winner = await duel_and_splice(
                        script,
                        topic=config.get("topic", "") or "",
                        n=n,
                        video_id=video.id,
                    )
                    if winner and new_script and new_script != script:
                        script = new_script
                        # Re-bind hook formula to the duel winner so
                        # downstream hook_perf credit lands on the right id.
                        try:
                            self.generator.last_formula_id = winner.get("formula_id")
                        except Exception:
                            pass
                        logger.info(
                            f"[task {task.id}] hook_duel: spliced winner "
                            f"formula='{winner.get('formula_id')}' "
                            f"score={winner.get('score')}"
                        )
                except Exception as e:
                    logger.warning(f"[task {task.id}] hook_duel skipped ({e})")

            # 1b-quater. Mid-roll cliffhanger injection — patch the retention
            # dip between beat 2 and 3 with a short LLM-generated teaser. One
            # extra LLM round-trip; skipped silently if the script already has
            # a teaser there.
            if getattr(settings, "MID_CLIFFHANGER_ENABLED", True):
                try:
                    from core.mid_cliff import inject as _mid_inject
                    after = int(getattr(settings, "MID_CLIFFHANGER_AFTER_BEAT", 2))
                    new_script, phrase = await _mid_inject(script, after_beat=after)
                    if phrase and new_script != script:
                        script = new_script
                        logger.info(
                            f"[task {task.id}] mid_cliff: '{phrase}' "
                            f"(after beat {after})"
                        )
                except Exception as e:
                    logger.warning(f"[task {task.id}] mid_cliff skipped ({e})")

        video.script = script
        session.commit()

        # FG — Brand-safe content gate. Refuse to render TTS / video for
        # scripts that would trigger limited-or-no-ads (LPM) on YouTube.
        # Fail-open: only blocks on UNSAFE; LIMITED is logged but allowed.
        if getattr(settings, "BRAND_SAFE_ENABLED", True):
            try:
                from core.brand_safe import check_or_block as _bs_check
                ok, report = _bs_check(script or "", label=f"task {task.id}")
                if not ok:
                    video.status = VideoStatus.FAILED
                    session.commit()
                    raise RuntimeError(
                        f"brand_safe blocked script (score={report['score']}, "
                        f"categories={report.get('matched_categories')})"
                    )
            except RuntimeError:
                raise
            except Exception as e:
                logger.warning(f"[task {task.id}] brand_safe check skipped ({e})")

        # BF — Retention skeleton scorer: audit the finalized script against
        # all 8 pillars and log per-pillar breakdown for offline analysis.
        if getattr(settings, "RETENTION_SKELETON_SCORE_ENABLED", True):
            try:
                from core.retention_skeleton import (
                    score as _rs_score, record as _rs_record,
                )
                result = _rs_score(
                    script=script or "",
                    has_visual_hook=getattr(settings, "VISUAL_HOOK_ENABLED", True),
                    pattern_interrupt_on=getattr(
                        settings, "PATTERN_INTERRUPT_ENABLED", True
                    ),
                    cut_velocity_first_s=float(getattr(
                        settings, "CUT_VELOCITY_FIRST_S", 1.8
                    )),
                    loop_ending_on=getattr(settings, "LOOP_ENDING_ENABLED", True),
                )
                _rs_record(video.id, result)
                logger.info(
                    f"[task {task.id}] retention skeleton: "
                    f"{result['total']}/{result['max']} "
                    f"({result['pillars']})"
                )
            except Exception as e:
                logger.warning(f"[task {task.id}] retention_skeleton skipped ({e})")

        # 1c. Record which hook formula was used (for adaptive bias).
        try:
            fid = getattr(self.generator, "last_formula_id", None)
            if fid:
                from core.hook_perf import record_choice
                record_choice(video.id, fid)
        except Exception as e:
            logger.warning(f"hook_perf record failed: {e}")

        # 1c-bis. Record which dynamic-CTA was injected so the bandit can
        # later credit subscriber gains back to the chosen variant.
        try:
            cid = getattr(self.generator, "last_cta_id", None)
            if cid:
                from core.cta_optimizer import record_choice as _cta_record
                _cta_record(video.id, cid)
        except Exception as e:
            logger.debug(f"cta_optimizer record failed: {e}")

        # CB — record viral template choice for retention bandit.
        try:
            tid = getattr(self.generator, "last_viral_template_id", None)
            if tid:
                from core.viral_templates import record_choice as _vt_record
                _vt_record(video.id, tid)
        except Exception as e:
            logger.debug(f"viral_templates record failed: {e}")

        # HB — record hook-length bucket so bandit_feedback.refresh_all
        # can credit retention back to the chosen length once analytics
        # arrive. Without this, ab_hook_length never sees rewards for
        # production picks.
        try:
            hb = getattr(self.generator, "last_hook_bucket", None)
            if hb:
                from core.ab_hook_length import record_choice as _hb_record
                _hb_record(video.id, hb)
        except Exception as e:
            logger.debug(f"ab_hook_length record failed: {e}")

        # GB — record comment-bait impression so its bandit can later
        # credit observed reply / view counts back to the chosen variant.
        try:
            bid = getattr(self.generator, "last_bait_id", None)
            if bid:
                from core.comment_bait import record_impression as _cb_record
                _cb_record(bid, video_id=str(video.id))
        except Exception as e:
            logger.debug(f"comment_bait record failed: {e}")

        # CE — Controversy audit. If the finalized script has no debatable
        # claim, log a warning. Hard-block is intentionally NOT enabled by
        # default — we only block via SCRIPT_JUDGE_THRESHOLD. This audit
        # surfaces the signal for offline review.
        if getattr(settings, "CONTROVERSY_AUDIT_ENABLED", True):
            try:
                from core.controversy_audit import audit as _contro
                report = await _contro(
                    script,
                    use_llm=bool(getattr(settings, "CONTROVERSY_USE_LLM", True)),
                    min_score=int(getattr(settings, "CONTROVERSY_MIN_SCORE", 1)),
                )
                logger.info(
                    f"[task {task.id}] controversy: score={report.get('score')} "
                    f"method={report.get('method')} ok={report.get('ok')}"
                )
            except Exception as e:
                logger.warning(f"[task {task.id}] controversy audit failed ({e})")

        # Length safety net — if the LLM ignored the word-count window in
        # LANG_INSTRUCTIONS and produced a script >115% of the per-language
        # budget, trim trailing sentences until it fits. Cheap insurance
        # against the occasional 41s-on-30s-target outlier we saw in
        # audits. Runs on resumed scripts too — the budget might have
        # been bumped since the first attempt.
        try:
            from core.generator import clamp_script_length
            _clamped = clamp_script_length(script)
            if _clamped != script:
                script = _clamped
                if video.script is not None:
                    video.script = script
                    session.commit()
        except Exception as e:
            logger.debug(f"[task {task.id}] length clamp skipped ({e})")

        # 2. TTS — skip if a prior run already produced the audio file.
        # Validate the RIFF header to reject pre-fix MP3-in-WAV-shell artefacts
        # (older ElevenLabs path used to write raw MP3 bytes into a .wav file,
        # which then desynced Whisper word timestamps -> karaoke drift).
        from pathlib import Path as _P
        def _is_valid_wav(p: _P) -> bool:
            try:
                with p.open("rb") as fh:
                    head = fh.read(4)
                return head == b"RIFF"
            except Exception:
                return False

        audio_was_regenerated = False
        if (resume_enabled and video.audio_path
                and _P(video.audio_path).exists()
                and _P(video.audio_path).stat().st_size > 1024
                and _is_valid_wav(_P(video.audio_path))):
            audio_path = video.audio_path
            logger.info(f"[task {task.id}] resume: reusing existing TTS audio "
                        f"({_P(audio_path).stat().st_size // 1024}KB)")
        else:
            audio_was_regenerated = True
            if (resume_enabled and video.audio_path
                    and _P(video.audio_path).exists()
                    and not _is_valid_wav(_P(video.audio_path))):
                logger.warning(
                    f"[task {task.id}] resume: existing audio at {video.audio_path} "
                    f"has invalid WAV header (likely pre-fix MP3-in-shell); regenerating"
                )
                try:
                    _P(video.audio_path).unlink()
                except Exception:
                    pass
            # Stale word-timing sidecar must die with the audio it described —
            # otherwise the new audio plays at different timings than the
            # words pinned in the JSON and karaoke desyncs again. Same
            # logic for the code-cards sidecar: it embeds anchor phrases
            # tied to a specific script that may have just been regen'd.
            if video.audio_path:
                _audio = _P(video.audio_path)
                for _suffix in (".words.json", ".code_cards.json"):
                    _stale = _audio.with_suffix(_suffix)
                    if _stale.exists():
                        try:
                            _stale.unlink()
                        except Exception:
                            pass
            with _step_timer("pipeline.tts", video_id=video.id):
                audio_path = await tts_service.synthesize(script, video.id)
            # Only trim silence when we DON'T have native word timings.
            # trim_silence rewrites the audio with the leading silence
            # removed, which would shift every timestamp in the sidecar
            # JSON and put us right back in karaoke-desync territory.
            # ElevenLabs already produces tight audio so the trim is a
            # no-op of value here anyway.
            _has_sidecar = _P(audio_path).with_suffix(".words.json").exists()
            if _has_sidecar:
                logger.debug(
                    f"[task {task.id}] skipping audio_trim — native word "
                    f"sidecar present (would invalidate timings)"
                )
            else:
                try:
                    from core.audio_trim import trim_silence
                    await asyncio.to_thread(trim_silence, audio_path)
                except Exception as e:
                    logger.debug(f"[task {task.id}] audio trim skipped: {e}")
            video.audio_path = audio_path
            session.commit()

        # 2b. Split script into narrative beats; one B-roll scene per beat.
        # Bumped target from 6 → 7 and floor from 3 → 4 after observing
        # viewers complain about a single b-roll clip "playing too long".
        # For a ~30s Short that puts avg scene dur at ~4-5s, which the
        # downstream `rapid_cut` further subdivides into ~1.5s micro-cuts.
        beats = split_beats(script, target_n=config.get("scenes", 7))
        n_scenes_floor = int(getattr(settings, "SCENES_FLOOR", 4))
        n_scenes_ceiling = int(getattr(settings, "SCENES_CEILING", 7))
        n_scenes = max(n_scenes_floor, min(n_scenes_ceiling, len(beats)))
        beats = beats[:n_scenes]
        logger.info(f"[task {task.id}] {n_scenes} narrative beats")

        backgrounds = []
        try:
            kws = await scene_keywords(topic, script, n=n_scenes)
            # Record keywords used for this video so the B-roll performance
            # tracker can later correlate them with retention.
            try:
                from core.broll_perf import record_scene_keywords
                record_scene_keywords(video.id, kws)
            except Exception as e:
                logger.debug(f"broll_perf record failed: {e}")
            # Parallel B-roll fetch. Each scene = one independent Pexels
            # request (~0.8-2s of network RTT each). Sequentially this was
            # the single biggest latency contributor. We keep order by
            # zipping back to the keyword index so backgrounds[i] still
            # maps to scene i.
            # Per-fetch hard cap. Pexels download timeout is 120s but
            # on a parallel batch one slow CDN edge can block all 7
            # fetches via asyncio.gather. We've seen 31s outliers in
            # the wild — cap individually so the slowest just drops
            # and the rest land fast.
            _fetch_timeout = float(getattr(
                settings, "BROLL_FETCH_TIMEOUT_S", 12.0))
            _concurrent_limit = int(getattr(
                settings, "BROLL_CONCURRENT_LIMIT", 3))
            sem = asyncio.Semaphore(_concurrent_limit)

            async def _fetch_one(idx: int, kw: str):
                async with sem:
                    with _step_timer("pipeline.broll_fetch_one",
                                     video_id=video.id, scene=idx):
                        return await asyncio.wait_for(
                            asyncio.to_thread(
                                fetch_background, kw, video.id, f"_s{idx}"),
                            timeout=_fetch_timeout,
                        )

            with _step_timer("pipeline.broll_fetch_all",
                             video_id=video.id, n_scenes=len(kws)):
                results = await asyncio.gather(
                    *[_fetch_one(i, kw) for i, kw in enumerate(kws)],
                    return_exceptions=True,
                )
            # Output dir for typewriter-fallback MP4s — co-located with
            # other broll so cleanup / cache logic doesn't need a new path.
            from pathlib import Path as _PathTW
            _typewriter_dir = (_PathTW(settings.PROJECT_ROOT) / "output" / "broll"
                               if hasattr(settings, "PROJECT_ROOT")
                               else _PathTW("output/broll"))
            _typewriter_dir.mkdir(parents=True, exist_ok=True)
            for i, (kw, r) in enumerate(zip(kws, results)):
                if isinstance(r, Exception):
                    logger.warning(f"[task {task.id}] scene {i} '{kw}' failed: {r}")
                    # F — typewriter fallback: if the keyword matches a
                    # curated snippet (e.g. "enumerate function example"),
                    # render a typewriter MP4 instead of dropping the
                    # scene. Worth showing the actual concept on screen
                    # even when stock has no relevant footage.
                    if getattr(settings, "TYPEWRITER_FALLBACK_ENABLED", True):
                        try:
                            from core.code_for_keyword import lookup as _kw_lookup
                            snip = _kw_lookup(kw)
                            if snip:
                                from core.code_animation import make_typewriter_mp4
                                tw_path = _typewriter_dir / f"typewriter_{video.id}_s{i}.mp4"
                                # Animation duration is filled later by
                                # the composer (which clips to scene
                                # length); we just produce ~5s of usable
                                # source material here.
                                fb_dur = float(getattr(
                                    settings, "TYPEWRITER_FALLBACK_DURATION_S", 6.0
                                ))
                                await asyncio.to_thread(
                                    make_typewriter_mp4,
                                    snip["code"],
                                    out_path=str(tw_path),
                                    lang=snip["lang"],
                                    duration_s=fb_dur,
                                )
                                logger.info(
                                    f"[task {task.id}] scene {i} '{kw}' → "
                                    f"typewriter fallback ({snip['key']!r})"
                                )
                                backgrounds.append(str(tw_path))
                                continue
                        except Exception as fb_e:
                            logger.debug(
                                f"[task {task.id}] typewriter fallback for scene {i} "
                                f"'{kw}' skipped ({fb_e})"
                            )
                    continue
                backgrounds.append(r)
        except Exception as e:
            logger.warning(f"[task {task.id}] scene keywords failed ({e})")

        if not backgrounds:
            logger.warning(f"[task {task.id}] no backgrounds; using solid color")

        # Quality guard: if too many stock-video fetches failed, the result will be a
        # mostly-black video. Refuse to compose; mark task for retry with a delay so
        # the next attempt can re-fetch when the stock CDN is reachable again.
        min_required = max(2, (n_scenes + 1) // 2)  # >= 50% of scenes, at least 2
        if len(backgrounds) < min_required:
            from datetime import timedelta
            task.run_after = utcnow() + timedelta(minutes=30)
            raise RuntimeError(
                f"stock_quality_guard: only {len(backgrounds)}/{n_scenes} backgrounds "
                f"available (need >= {min_required}); will retry in 30 min"
            )

        # 2c. Word-level transcription for karaoke subtitles
        words = []
        if settings.KARAOKE_SUBTITLES:
            try:
                with _step_timer("pipeline.transcribe", video_id=video.id):
                    words = await asyncio.to_thread(transcribe_words, audio_path)
            except Exception as e:
                logger.warning(f"[task {task.id}] transcription failed ({e}); chunk subs")

            # 2c-pre. Snap mis-heard Whisper words to their script
            # counterparts. Whisper occasionally renders ``облачные`` as
            # ``ОБЛИЧНЫЕ`` etc., which lands verbatim in karaoke and looks
            # like a typo on screen. We have the exact script the TTS read,
            # so we Levenshtein-match each token to the script and swap when
            # confidence is high. Soft-fails — any error keeps raw Whisper.
            if words and getattr(settings, "TRANSCRIPT_ALIGN_ENABLED", True):
                try:
                    from core.transcript_align import align_words as _align
                    words = _align(words, script)
                except Exception as e:
                    logger.warning(
                        f"[task {task.id}] transcript_align skipped ({e})"
                    )

        # 2c-bis. Write SRT alongside the audio so the publish task can upload
        # it as a YouTube caption track (free SEO + auto-translation reach).
        if words:
            try:
                from core.captions import write_srt_for_video
                _lang = getattr(settings, "CONTENT_LANGUAGE", "ru") or "ru"
                await asyncio.to_thread(
                    lambda: write_srt_for_video(video.id, words, lang=_lang)
                )
            except Exception as e:
                logger.warning(f"[task {task.id}] SRT write failed ({e})")

        # 2c-ter. Code-card overlays (Carbon-style PNG of a snippet pinned
        # to the moment the narrator says the matching line). LLM-proposed
        # in a tiny second pass; soft-fails cleanly if the topic isn't
        # technical enough to warrant cards. Sidecar-driven so the
        # composer step can read it without us threading a new arg.
        if getattr(settings, "CODE_CARDS_ENABLED", False):
            try:
                from core.code_cards import (
                    propose_code_cards,
                    write_sidecar as _write_cards,
                )
                cards = await propose_code_cards(
                    topic, script,
                    max_cards=int(getattr(settings, "CODE_CARDS_MAX_PER_VIDEO", 3)),
                )
                if cards:
                    _write_cards(video.id, cards)
            except Exception as e:
                logger.warning(f"[task {task.id}] code_cards skipped ({e})")

        # 2d. Align beats to audio timestamps -> per-scene durations.
        scene_durations = None
        if backgrounds:
            try:
                from moviepy.editor import AudioFileClip as _AC
                with _AC(audio_path) as _a:
                    audio_dur = _a.duration
                ranges = align_beats(beats[:len(backgrounds)], words, audio_dur)
                scene_durations = [e - s for s, e in ranges]
            except Exception as e:
                logger.warning(f"[task {task.id}] beat alignment failed ({e}); equal split")

        # 3a. Pick a teaser for the outro card (next episode or next queued topic).
        outro_text = ""
        outro_label = ""
        outro_cta = ""
        try:
            sid = config.get("series_id")
            if sid:
                from core.series import snapshot as _series_snap
                snap = _series_snap()
                s = (snap.get("series") or {}).get(sid) or {}
                eps = s.get("episodes") or []
                cur_n = int(config.get("series_episode") or config.get("episode_n") or 0)
                nxt = next((e for e in eps if e.get("n", 0) > cur_n
                            and e.get("status") in (None, "queued", "pending")), None)
                if nxt:
                    outro_text = nxt.get("topic", "") or ""
                    outro_label = f"ЧАСТЬ {nxt.get('n', cur_n + 1)} — ЗАВТРА"
                    outro_cta = "ПОДПИШИСЬ ЧТОБЫ НЕ ПРОПУСТИТЬ"
            if not outro_text:
                from core.topic_queue import topic_queue as _tq
                # Pass exclude_topic + seed so consecutive videos show
                # DIFFERENT teasers. Without seed, peek_next always
                # returned the same "next-fresh" topic, so every video
                # rendered before that topic actually got picked
                # advertised it on its outro card. Seed = video.id
                # keeps the choice idempotent across re-renders.
                cand = (
                    _tq.peek_next(exclude_topic=video.topic or "",
                                  seed=int(video.id or 0))
                    if hasattr(_tq, "peek_next") else None
                )
                if cand and isinstance(cand, dict):
                    outro_text = cand.get("topic", "") or ""
        except Exception as e:
            logger.warning(f"[task {task.id}] outro teaser pick failed ({e})")

        # 3b. Channel-loop end-card. Priority order:
        #   1) Upcoming-topic teaser ("СКОРО НА КАНАЛЕ ...") — never goes
        #      stale because it points at queued content, not deleted videos.
        #   2) Channel's past top video (legacy) — only when nothing is
        #      queued. Stale-video issue motivated this rework.
        # Set CHANNEL_LOOP_PREFER_UPCOMING=False to revert to old behaviour.
        channel_loop = None
        if getattr(settings, "CHANNEL_LOOP_ENABLED", True):
            current_topic = topic or ""
            if getattr(settings, "CHANNEL_LOOP_PREFER_UPCOMING", True):
                try:
                    from core.upcoming_teaser import get_upcoming_card
                    channel_loop = await asyncio.to_thread(
                        get_upcoming_card, exclude_topic=current_topic,
                    )
                except Exception as e:
                    logger.warning(f"[task {task.id}] upcoming teaser failed ({e})")
            if not channel_loop:
                try:
                    from core.channel_top import get_top_video
                    channel_loop = await asyncio.to_thread(get_top_video)
                except Exception as e:
                    logger.warning(f"[task {task.id}] channel_top fetch failed ({e})")

        # 3. Video composition — skip if a prior run already produced the MP4.
        # Two resume sources, in priority order:
        #   (a) DB column ``video.video_path`` (happy path).
        #   (b) Conventional on-disk file ``output/videos/video_<id>.mp4``
        #       — covers the case where the previous run was Ctrl+C'd
        #       *between* compose() returning and the DB commit (so the
        #       file exists but the column is NULL). Without this fallback
        #       the next run wastes ~8 min re-encoding the same video.
        existing_mp4 = None
        if resume_enabled and audio_was_regenerated:
            # Audio was just rebuilt -> any pre-existing MP4 has stale karaoke
            # baked in (Whisper word timestamps were computed from the old
            # audio). Discard the orphan to force a fresh compose.
            stale_mp4 = _P("output") / "videos" / f"video_{video.id}.mp4"
            if stale_mp4.exists():
                try:
                    stale_mp4.unlink()
                    logger.info(
                        f"[task {task.id}] resume: discarded stale MP4 "
                        f"because audio was regenerated this run"
                    )
                except Exception as e:
                    logger.warning(f"[task {task.id}] could not unlink stale MP4: {e}")
            video.video_path = None
        if resume_enabled and not audio_was_regenerated:
            if (video.video_path and _P(video.video_path).exists()
                    and _P(video.video_path).stat().st_size > 100_000):
                existing_mp4 = video.video_path
            else:
                # NOTE: Reusing an "orphaned" MP4 (file exists, DB column empty)
                # is dangerous: the file can only land in this state if compose()
                # succeeded but the DB commit was interrupted by a crash. The
                # window is tiny, but in that window the on-disk file may be
                # complete *or* may be a partial/freeze-padded encode where
                # NVENC ran out of source frames mid-encode. We saw exactly
                # this on video_117: container duration was correct (45.6s
                # matching audio) but visuals froze at 29s. Container-level
                # duration checks cannot reliably distinguish the two cases
                # without a full frame walk, which is expensive.
                #
                # Trade-off: delete the orphan and re-compose. We pay ~5 min
                # of duplicate work in a rare crash scenario; we never
                # publish a video with frozen-frame padding.
                conventional = _P("output") / "videos" / f"video_{video.id}.mp4"
                if conventional.exists():
                    try:
                        conventional.unlink()
                        logger.info(
                            f"[task {task.id}] resume: discarded orphaned MP4 "
                            f"(DB column was empty -> cannot trust integrity); "
                            f"will re-compose"
                        )
                    except Exception as e:
                        logger.warning(
                            f"[task {task.id}] could not unlink orphaned MP4: {e}"
                        )
        if existing_mp4:
            video_path = existing_mp4
            logger.info(f"[task {task.id}] resume: reusing existing MP4 "
                        f"({_P(video_path).stat().st_size // (1024*1024)}MB)")
        else:
            # Compose with up to 1 auto-recompose retry triggered by
            # ``postcompose_qa``. The retry path is the same as a fresh
            # compose: we delete the bad MP4 (and the words sidecar when
            # it's blamed) and re-enter the encode block. We never loop
            # more than ``MAX_RECOMPOSE_ATTEMPTS`` times so a structural
            # failure quarantines instead of burning encode time forever.
            from core import postcompose_qa as _qa
            attempts_left = _qa.MAX_RECOMPOSE_ATTEMPTS + 1
            video_path = None
            qa_report = None
            while attempts_left > 0:
                attempts_left -= 1
                attempt_idx = _qa.MAX_RECOMPOSE_ATTEMPTS + 1 - attempts_left
                with _step_timer("pipeline.compose", video_id=video.id,
                                 n_scenes=len(backgrounds)):
                    video_path = await asyncio.to_thread(
                        video_composer.compose,
                        audio_path, script, video.id, backgrounds, words, scene_durations,
                        outro_text,
                        config.get("hook_style", "") or "",
                        config.get("format_type", "") or video.format_type or "",
                        outro_label,
                        outro_cta,
                        channel_loop,
                    )
                # Post-compose QA — semantic checks beyond the technical
                # quality_gate that runs at publish time. Auto-recovers
                # the well-known failure modes (truncated TTS alignment,
                # frozen mid-encode, duration drift) before publish gets
                # a chance to reject them.
                try:
                    qa_report = await asyncio.to_thread(
                        _qa.evaluate,
                        video_path=video_path, audio_path=audio_path,
                        script=script or "",
                        # Format-typed bucket lets vlm_calibrator learn
                        # a per-niche threshold instead of one static.
                        bucket=getattr(video, "format_type", None),
                    )
                    _qa.record(video.id, qa_report)
                except Exception as e:
                    logger.warning(f"[task {task.id}] postcompose_qa skipped ({e})")
                    qa_report = None
                if not qa_report or qa_report.action == "pass":
                    if qa_report:
                        logger.info(
                            f"[task {task.id}] postcompose_qa: PASS "
                            f"(coverage={qa_report.karaoke_coverage:.2f}, "
                            f"vid={qa_report.video_duration_s:.1f}s, "
                            f"aud={qa_report.audio_duration_s:.1f}s)"
                        )
                    break
                # Log every anomaly so the operator can see the chain.
                for a in qa_report.anomalies:
                    logger.warning(
                        f"[task {task.id}] postcompose_qa: {a.kind} "
                        f"({a.severity}) — {a.detail}"
                    )
                if qa_report.action == "recompose" and attempts_left > 0:
                    logger.warning(
                        f"[task {task.id}] postcompose_qa: triggering "
                        f"auto-recompose (attempt {attempt_idx} of "
                        f"{_qa.MAX_RECOMPOSE_ATTEMPTS + 1})"
                    )
                    await asyncio.to_thread(
                        _qa.prepare_recompose,
                        video_id=video.id,
                        audio_path=audio_path,
                        video_path=video_path,
                        anomalies=qa_report.anomalies,
                    )
                    # Re-run transcribe so the next compose sees the
                    # Whisper-aligned words list when sidecar was nuked.
                    if any(a.kind == "karaoke_coverage" for a in qa_report.anomalies):
                        try:
                            with _step_timer("pipeline.transcribe.recompose",
                                             video_id=video.id):
                                words = await asyncio.to_thread(
                                    transcribe_words, audio_path,
                                )
                            logger.info(
                                f"[task {task.id}] postcompose_qa: "
                                f"re-transcribed via Whisper "
                                f"({len(words)} words)"
                            )
                        except Exception as e:
                            logger.warning(
                                f"[task {task.id}] postcompose_qa: "
                                f"re-transcribe failed ({e})"
                            )
                    continue  # retry compose
                # Quarantine path — out of attempts or anomaly is not
                # recoverable. Mark FAILED and surface so the publish
                # step doesn't pick this video up.
                logger.error(
                    f"[task {task.id}] postcompose_qa: quarantine "
                    f"(action={qa_report.action}, "
                    f"{len(qa_report.anomalies)} anomalies)"
                )
                video.status = VideoStatus.FAILED
                session.commit()
                raise RuntimeError(
                    f"postcompose_qa rejected video {video.id}: "
                    + "; ".join(a.detail for a in qa_report.anomalies)
                )

            video.video_path = video_path
        video.status = VideoStatus.COMPLETED
        session.commit()

        # Config journal — record the retention-affecting settings used to
        # render this video. Powers ``regression_guard`` so a future
        # config change that hurts retention can be flagged automatically.
        # Best-effort: a journal failure must not block publish.
        try:
            from core import config_journal as _cj
            _cj.record(video.id)
        except Exception as e:
            logger.debug(f"[task {task.id}] config_journal record skipped ({e})")

        # 4. Schedule publish if enabled
        if config.get("auto_publish", True):
            # ``generate_metadata`` chains 3-5 LLM calls (title gen, A/B
            # judge, self-Q&A, trending-tag mining). Any single one can
            # hang on a slow / mid-flight rate-limited provider, and the
            # whole pipeline freezes after the MP4 is already on disk.
            # Hard-cap the whole step and fall back to a deterministic
            # title/description so we still queue a publish task.
            try:
                meta = await asyncio.wait_for(
                    generate_metadata(topic, script),
                    timeout=getattr(settings, "METADATA_TIMEOUT_S", 120.0),
                )
            except asyncio.TimeoutError:
                logger.warning(
                    f"[task {task.id}] generate_metadata exceeded "
                    f"{getattr(settings, 'METADATA_TIMEOUT_S', 120.0)}s — "
                    f"using deterministic fallback so pipeline can proceed"
                )
                meta = {
                    "title": (topic or "AI Short")[:90],
                    "description": (script[:280] + "\n\n#Shorts") if script else "#Shorts",
                    "hashtags": ["#Shorts", "#AI"],
                    "title_variants": [(topic or "AI Short")[:90]],
                    "seed_comment": "",
                }
            tags = [h.lstrip("#") for h in meta["hashtags"]][:15]
            # Smart publish timing — pick next peak slot in configured tz.
            run_after = None
            try:
                from core.publish_timing import compute_run_after
                run_after = compute_run_after()
            except Exception as e:
                logger.warning(f"smart publish timing failed ({e}); publishing now")
            # Persist title variants sidecar so the A/B-swap job can rotate
            # underperforming titles to the next variant after publish.
            try:
                from core.title_ab import save_variants
                save_variants(video.id, meta.get("title_variants") or [meta["title"]])
            except Exception as e:
                logger.debug(f"title_variants persist failed: {e}")

            publish_task = Task(
                task_type="publish",
                video_id=video.id,
                status="pending",
                config=json.dumps({
                    "title": meta["title"],
                    "description": meta["description"][:4500],
                    "tags": tags,
                    "privacy": config.get("privacy", settings.YOUTUBE_PRIVACY_DEFAULT),
                    "seed_comment": meta.get("seed_comment", ""),
                }),
                run_after=run_after,
            )
            session.add(publish_task)
            session.commit()
            if run_after:
                logger.info(
                    f"[task {task.id}] queued publish task {publish_task.id} "
                    f"deferred until {run_after.isoformat()}Z (peak window)"
                )
            else:
                logger.info(f"[task {task.id}] queued publish task {publish_task.id}")

        # 5. Mark series episode progress if applicable.
        sid = config.get("series_id")
        if sid and config.get("series_episode"):
            try:
                from core.series import mark_progress
                mark_progress(sid, int(config["series_episode"]),
                              video_id=video.id, status="generating_done")
            except Exception as e:
                logger.warning(f"series mark_progress failed: {e}")

        logger.info(f"[task {task.id}] generate_full done; video {video.id}")

    async def analyze_topic(self, task: Task, session):
        config = json.loads(task.config) if task.config else {}
        topic = config.get("topic", "AI Technology")
        analysis = await self.analyzer.analyze_topic(topic)

        existing = session.query(Topic).filter(Topic.topic == topic).first()
        if existing:
            existing.viral_score = analysis.get("viral_score", existing.viral_score)
            existing.recommended_format = analysis.get(
                "recommended_format", existing.recommended_format
            )
        else:
            session.add(
                Topic(
                    topic=topic,
                    category=config.get("category", "general"),
                    viral_score=analysis.get("viral_score", 7.0),
                    recommended_format=analysis.get("recommended_format", "educational"),
                    target_audience=analysis.get("target_audience", "general"),
                )
            )
        session.commit()

    async def publish_video(self, task: Task, session):
        if not task.video_id:
            raise ValueError("publish task has no video_id")
        video = session.query(Video).get(task.video_id)
        if not video or not video.video_path:
            raise ValueError(f"video {task.video_id} has no rendered file")

        # Idempotency guard. If a previous attempt already uploaded this
        # video to YouTube (external_id is set), DO NOT re-upload — YT
        # doesn't dedupe and the channel ends up with a public duplicate.
        # This was observed in the wild on 2026-05-24: task 196 retried
        # after a transient quota error and produced a second public
        # copy of "Figure AI 200-час теста" before the operator noticed.
        if video.external_id:
            logger.info(
                f"publish_video: video {video.id} already on YT "
                f"(external_id={video.external_id}); skipping re-upload."
            )
            # Make sure DB reflects the published state too.
            if video.status != VideoStatus.PUBLISHED:
                video.status = VideoStatus.PUBLISHED
                if not video.published_at:
                    video.published_at = utcnow()
                session.commit()
            return

        # Tiered regression guard hard-pause. When the guard has
        # detected a >=50% retention drop with >=5 videos of evidence
        # it writes ``data/regression_pause_until.txt`` to defer all
        # YouTube uploads. We DO NOT cancel the task — we just retry
        # later. That keeps already-rendered MP4s on disk for the
        # operator to review while protecting the channel's signal
        # from a flood of bad uploads.
        try:
            from core.regression_guard import is_publish_paused
            paused, remaining_s = is_publish_paused()
        except Exception as e:
            logger.debug(f"regression_guard pause-check skipped ({e})")
            paused, remaining_s = (False, 0)
        if paused:
            from datetime import timedelta as _td
            mins = max(1, remaining_s // 60)
            logger.warning(
                f"publish_video: HARD-PAUSE active for video {video.id} — "
                f"deferring upload by {mins}min "
                f"(rm data/regression_pause_until.txt to override)"
            )
            # Defer this task by parking it back in ``pending`` with a
            # ``run_after`` that lines up with the pause deadline, plus
            # a small jitter so multiple deferred tasks don't all wake
            # up the same second. The dispatcher's existing scheduler
            # (``run_after`` filter) handles re-pickup; we don't need
            # to raise.
            task.status = "pending"
            task.run_after = utcnow() + _td(seconds=int(remaining_s) + 60)
            task.error_message = (
                f"regression_guard hard-pause; deferred {mins}min"
            )
            session.commit()
            return

        config = json.loads(task.config) if task.config else {}

        ok, reason = qg_validate(video.video_path)
        if not ok:
            # Quarantine the bad file so it's no longer mistaken for a
            # publish-ready asset on the next resume, and stash a reason.txt
            # next to it for forensics.
            try:
                from core.quality_gate import quarantine as _qg_quarantine
                from core.quality_gate import record_rejection as _qg_record
                quarantined = _qg_quarantine(video.video_path, video.id, reason)
                _qg_record(video.id, reason, video.video_path)
                if quarantined:
                    video.video_path = quarantined  # so it's still findable
            except Exception as e:
                logger.warning(f"QG: post-fail bookkeeping failed ({e})")
            video.status = VideoStatus.FAILED
            session.commit()
            logger.error(f"Quality gate FAILED for video {video.id}: {reason}")
            raise RuntimeError(f"QG rejected: {reason}")
        # Track passes for dashboard stats.
        try:
            from core.quality_gate import record_pass as _qg_pass
            _qg_pass(video.id)
        except Exception:
            pass
        logger.info(f"Quality gate OK for video {video.id}")

        # Audio validation gate — catches silent tracks AND missing-music
        # regressions (e.g. truncated ducked WAV, empty assets/music). Failures
        # here should not be hard-FAIL by default: a music-less video is still
        # publishable, just lower-quality. We log loudly and (optionally) block
        # publish via AUDIO_VALIDATE_BLOCK_PUBLISH=True if the operator wants
        # zero-tolerance.
        if getattr(settings, "AUDIO_VALIDATE_ENABLED", True):
            try:
                from core.audio_validate import validate_render
                music_required = bool(getattr(settings, "AUDIO_VALIDATE_REQUIRE_MUSIC", True))
                ok_av, av_info = validate_render(video.video_path, music_required=music_required)
                # Append validation result to the per-video render report
                # — composer wrote the music/SFX side, we add the actual
                # measured audio output. Best-effort.
                try:
                    import json as _json
                    cur = _json.loads(video.render_report) if video.render_report else {}
                    cur["audio_validate_ok"] = bool(ok_av)
                    cur["audio_validate"] = av_info
                    video.render_report = _json.dumps(cur, ensure_ascii=False, default=str)
                    session.commit()
                except Exception as _re:
                    logger.debug(f"audio_validate: report merge skipped ({_re})")
                if not ok_av:
                    logger.warning(
                        f"audio_validate: video {video.id} failed -> {av_info}"
                    )
                    if getattr(settings, "AUDIO_VALIDATE_BLOCK_PUBLISH", False):
                        video.status = VideoStatus.FAILED
                        session.commit()
                        raise RuntimeError(f"audio_validate rejected: {av_info}")
                else:
                    logger.info(f"audio_validate: video {video.id} OK ({av_info})")
            except RuntimeError:
                raise
            except Exception as e:
                logger.warning(f"audio_validate skipped (error: {e})")

        # Generate custom thumbnail (best-effort) with hook overlay.
        # Prefer an LLM-generated punchy 3-6-word hook (better CTR); fall back to
        # the first sentence of the script if the LLM call fails.
        thumb_path = None
        try:
            from core.thumbnail import _hook_from_script
            from core.thumbnail_hook import generate_hook as _llm_thumb_hook
            llm_hook = await asyncio.to_thread(
                _llm_thumb_hook, video.topic or "", video.script or "", video.id
            )
            hook = llm_hook or (
                _hook_from_script(video.script or "") if video.script else ""
            )
            thumb_path = await asyncio.to_thread(
                extract_thumbnail, video.video_path, video.id, 10, hook
            )
            video.thumbnail_path = thumb_path
            session.commit()
            # Generate 2 extra A/B variants for YouTube Studio Test & Compare.
            try:
                from core.thumbnail_variants import generate_variants
                await asyncio.to_thread(
                    generate_variants,
                    video.video_path, video.id, video.script or "",
                    video.topic or "",
                )
            except Exception as e:
                logger.warning(f"Thumbnail variants failed: {e}")
        except Exception as e:
            logger.warning(f"Thumbnail extraction failed: {e}")

        # Idempotency guard — if this publish task is a retry, a previous
        # attempt may have completed the YouTube upload but crashed before
        # committing external_id. Before re-uploading, check whether a video
        # with the same title was published to our channel in the last 6h;
        # if so, adopt that id to avoid duplicates.
        retry_count = int(getattr(task, "retry_count", 0) or 0)
        is_reset = "reset on pipeline restart" in (task.error_message or "")
        planned_title = config.get("title") or video.topic or ""
        external_id = None
        if (retry_count > 0 or is_reset) and planned_title:
            try:
                external_id = await asyncio.to_thread(
                    youtube_publisher.find_recent_by_title, planned_title,
                )
                if external_id:
                    logger.warning(
                        f"idempotency: adopting existing YT id {external_id} "
                        f"for video {video.id} (title='{planned_title[:60]}')"
                    )
            except Exception as e:
                logger.debug(f"idempotency lookup skipped: {e}")

        if not external_id:
            external_id = await asyncio.to_thread(
                youtube_publisher.upload,
                video.video_path,
                planned_title,
                config.get("description", video.script or ""),
                config.get("tags", []),
                config.get("privacy", settings.YOUTUBE_PRIVACY_DEFAULT),
                thumb_path,
            )
            # YT Data API insert costs 1600 quota units; thumbnail upload +50.
            try:
                from core.cost_tracker import track_youtube_quota
                track_youtube_quota(units=1600, op="videos.insert", video_id=video.id)
                if thumb_path:
                    track_youtube_quota(units=50, op="thumbnails.set", video_id=video.id)
            except Exception:
                pass

        video.platform = "youtube"
        video.external_id = external_id
        video.status = VideoStatus.PUBLISHED
        video.published_at = utcnow()
        session.commit()
        logger.info(f"Published video {video.id} -> {external_id}")

        # Capture topic+script for post-publish tasks (avoids detached-session issues).
        topic_for_post = video.topic
        script_for_post = video.script or ""
        video_id_for_post = video.id

        # Mark series episode as published if this video is part of a series.
        active_series_id = None
        try:
            from core.series import snapshot, mark_progress
            snap = snapshot()
            for sid, s in (snap.get("series", {}) or {}).items():
                for ep in s.get("episodes", []):
                    if ep.get("video_id") == video_id_for_post:
                        mark_progress(sid, ep["n"], status="published")
                        active_series_id = sid
                        logger.info(f"Series '{sid}' ep#{ep['n']} marked published")
                        break
        except Exception as e:
            logger.warning(f"series publish mark failed: {e}")

        # --- Post-publish boosters (best-effort, never fail the task) ---

        # Upload SRT caption track — YouTube auto-translates it on the watch
        # page into all supported languages, lifting foreign reach for free.
        if getattr(settings, "CAPTIONS_UPLOAD_ENABLED", True):
            try:
                from core.captions import srt_path_for
                srt_p = srt_path_for(video_id_for_post)
                if srt_p.exists():
                    _lang = getattr(settings, "CONTENT_LANGUAGE", "ru") or "ru"
                    await asyncio.to_thread(
                        youtube_publisher.upload_captions,
                        external_id, str(srt_p),
                        language=_lang,
                    )
            except Exception as e:
                logger.warning(f"captions upload failed: {e}")

        # Auto-pinned CTA comment (creator badge; pin manually in Studio).
        # A fire-and-forget self-reply is scheduled a few minutes later to
        # seed the thread — `AUTO_COMMENT_REPLY_SEED` toggles that.
        cta_comment_id = None
        if getattr(settings, "AUTO_COMMENT_ENABLED", True):
            try:
                from core.auto_comment import post_pinned
                seed = config.get("seed_comment", "") if isinstance(config, dict) else ""
                cta_comment_id = await post_pinned(
                    external_id, topic_for_post, script_for_post, seed,
                    reply_delay_s=int(getattr(settings, "AUTO_COMMENT_REPLY_DELAY_S", 600)),
                    schedule_reply=bool(getattr(settings, "AUTO_COMMENT_REPLY_SEED", True)),
                )
            except Exception as e:
                logger.warning(f"auto-comment post failed: {e}")

        # CA — Engagement Velocity Launcher: TG owner alert + T+5/15min
        # comment-count probes + T+15min secondary self-reply to extend
        # the discussion thread depth.
        if getattr(settings, "VELOCITY_LAUNCHER_ENABLED", True):
            try:
                from core.velocity_launcher import launch as _vel_launch
                await _vel_launch(
                    external_id, topic_for_post,
                    cta_comment_id=cta_comment_id,
                )
            except Exception as e:
                logger.warning(f"velocity_launcher failed: {e}")

        # CH — Persist video_id → title mapping so title_perf can correlate
        # patterns with CTR after analytics flow back.
        if getattr(settings, "TITLE_PERF_ENABLED", True):
            try:
                _published_title = (
                    config.get("title") if isinstance(config, dict) else None
                )
                if _published_title:
                    from core.title_perf import record_title as _tp_record
                    _tp_record(video_id_for_post, str(_published_title))
            except Exception as e:
                logger.debug(f"title_perf record failed: {e}")

        # CG — Pinned part-N pointer comments on adjacent series episodes.
        if (active_series_id
                and getattr(settings, "SERIES_PIN_ENABLED", True)):
            try:
                cur_n = 0
                from core.series import snapshot as _snap
                snap = _snap() or {}
                s = (snap.get("series") or {}).get(active_series_id) or {}
                for ep in s.get("episodes") or []:
                    if ep.get("video_id") == video_id_for_post:
                        cur_n = int(ep.get("n") or 0)
                        break
                if cur_n > 0:
                    from core.series_pin import post_series_pointers
                    await asyncio.to_thread(
                        post_series_pointers,
                        series_id=active_series_id, current_n=cur_n,
                        current_external_id=external_id,
                    )
            except Exception as e:
                logger.warning(f"series_pin failed: {e}")

        # FE — Pinned lead-magnet (Telegram channel) comment.
        # Skipped on series episodes where series_pin already posted the
        # part-N pointer (unless LEAD_MAGNET_OVERRIDE_SERIES_PIN is True).
        if getattr(settings, "LEAD_MAGNET_PIN_ENABLED", True):
            try:
                from core.lead_magnet_pin import post_pinned as _lm_post
                lang = "ru" if getattr(settings, "TELEGRAM_LEAD_MAGNET_RU", "") else "en"
                await _lm_post(
                    external_id, lang=lang,
                    is_series_episode=bool(active_series_id),
                )
            except Exception as e:
                logger.warning(f"lead_magnet_pin failed: {e}")

        # CI — Cross-Platform repost bundle for TikTok / IG Reels.
        if getattr(settings, "CROSS_POST_EXPORT_ENABLED", True):
            try:
                from core.cross_post_export import export as _cp_export
                published_title = (
                    config.get("title") if isinstance(config, dict) else None
                ) or topic_for_post
                await asyncio.to_thread(
                    _cp_export,
                    video_id=video_id_for_post,
                    video_path=video.video_path,
                    title=published_title or "",
                    topic=topic_for_post or "",
                    description=config.get("description", "") if isinstance(config, dict) else "",
                    youtube_url=f"https://youtu.be/{external_id}",
                )
            except Exception as e:
                logger.warning(f"cross_post_export failed: {e}")

        # Add to series playlist (auto-creates if missing).
        if active_series_id and getattr(settings, "AUTO_PLAYLISTS_ENABLED", True):
            try:
                from core.playlists import add_video as _add_to_pl
                await asyncio.to_thread(_add_to_pl, active_series_id, external_id)
            except Exception as e:
                logger.warning(f"playlist add failed: {e}")

        # Cross-post to Telegram channel for additional reach.
        try:
            from core.telegram_cross_post import post_video as _tg_post
            published_title = config.get("title") if isinstance(config, dict) else None
            published_tags = config.get("hashtags") if isinstance(config, dict) else None
            await asyncio.to_thread(
                _tg_post,
                external_id,
                published_title or topic_for_post,
                "",
                published_tags or [],
            )
        except Exception as e:
            logger.warning(f"telegram cross-post failed: {e}")

        # Broadcast a DM to opted-in bot users — drives the first dozens of
        # views in the first hour, which is the strongest algorithmic signal
        # YouTube uses to decide whether to push a Short into the feed.
        try:
            from core.telegram_bot import broadcast_new_video
            bcast_title = (config.get("title") if isinstance(config, dict) else None) or topic_for_post
            res = await asyncio.to_thread(broadcast_new_video, external_id, bcast_title)
            if res.get("sent"):
                logger.info(f"telegram broadcast: sent={res['sent']} failed={res['failed']}")
        except Exception as e:
            logger.warning(f"telegram broadcast failed: {e}")

        # Immediate post-publish cleanup — the video is now on YouTube (the
        # source of truth) and every post-publish booster above has already
        # used the local files. Delete the render artifacts right away when
        # enabled, instead of waiting for the daily disk_hygiene sweep. The
        # periodic sweep still runs as a backstop for anything missed here.
        if (getattr(settings, "POST_UPLOAD_CLEANUP_ENABLED", True)
                and getattr(settings, "POST_UPLOAD_CLEANUP_IMMEDIATE", False)):
            try:
                from core.disk_hygiene import cleanup_video_artifacts
                await asyncio.to_thread(
                    cleanup_video_artifacts,
                    video_id_for_post,
                    grace_hours=0.0,
                    keep_final_mp4=bool(
                        getattr(settings, "POST_UPLOAD_CLEANUP_KEEP_MP4", False)),
                    apply=True,
                )
            except Exception as e:
                logger.warning(f"post-publish cleanup failed: {e}")

    def stop(self):
        self.running = False
        self.scheduler.stop()
        logger.info("Pipeline stop requested")
