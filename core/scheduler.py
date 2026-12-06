"""
Task scheduler for AI Shorts Factory
Manages automated task creation and scheduling
"""

import asyncio
import json
import random
from datetime import datetime, timedelta
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from core.logger import logger
from core.db import db
from core.models import Task
from core.topic_queue import topic_queue
from config import settings


class Scheduler:
    """Task scheduler for automated content generation"""
    
    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.running = False
        
    def start(self):
        """Start the scheduler"""
        if settings.SCHEDULER_ENABLED:
            self.scheduler.start()
            self.running = True
            logger.info("Scheduler started")
            
            # Add periodic tasks
            self._schedule_periodic_tasks()
        else:
            logger.info("Scheduler disabled in config")
    
    def stop(self):
        """Stop the scheduler"""
        if self.running:
            self.scheduler.shutdown()
            self.running = False
            logger.info("Scheduler stopped")
    
    def _schedule_periodic_tasks(self):
        """Schedule periodic tasks with random ±15min jitter to avoid spam patterns."""
        jitter_seconds = getattr(settings, "SCHEDULER_JITTER_MINUTES", 15) * 60
        self.scheduler.add_job(
            self._schedule_generation_tasks,
            trigger=IntervalTrigger(
                minutes=settings.SCHEDULER_INTERVAL_MINUTES,
                jitter=jitter_seconds,
            ),
            id='content_generation',
            name='Content Generation',
            replace_existing=True,
            next_run_time=datetime.now(),
        )

        logger.info(
            f"Scheduled content generation every {settings.SCHEDULER_INTERVAL_MINUTES}min "
            f"(±{jitter_seconds//60}min jitter); first run: now"
        )

        # Daily topic-performance refresh (banlist + favored).
        self.scheduler.add_job(
            self._refresh_topic_performance,
            trigger=IntervalTrigger(hours=6),
            id="topic_performance",
            name="Topic performance (banlist refresh)",
            replace_existing=True,
            next_run_time=datetime.now() + timedelta(minutes=2),
        )
        logger.info("Scheduled topic-performance refresh every 6h")

        # Weekly post-publish report.
        self.scheduler.add_job(
            self._weekly_report,
            trigger=IntervalTrigger(days=7),
            id="weekly_report",
            name="Weekly post-publish report",
            replace_existing=True,
            next_run_time=datetime.now() + timedelta(days=1),
        )
        logger.info("Scheduled weekly report every 7d")

        # Weekly recap Short: auto-build a "TOP-3 of the week" compilation
        # from our own top performers and queue it for publish.
        if getattr(settings, "WEEKLY_RECAP_ENABLED", True):
            self.scheduler.add_job(
                self._weekly_recap_build,
                trigger=IntervalTrigger(days=7),
                id="weekly_recap",
                name="Weekly recap Short",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(days=2),
            )
            logger.info("Scheduled weekly recap Short every 7d")

        # Title A/B-swap: rotate underperforming video titles to the next
        # variant every hour. Cheap, fully self-contained.
        if getattr(settings, "TITLE_AB_ENABLED", True):
            self.scheduler.add_job(
                self._title_ab_cycle,
                trigger=IntervalTrigger(hours=1),
                id="title_ab",
                name="Title A/B swap",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(minutes=10),
            )
            logger.info("Scheduled title A/B swap every 1h")

        # Learn channel-specific publish peak hours daily.
        if getattr(settings, "LEARNED_TIMING_ENABLED", True):
            self.scheduler.add_job(
                self._learn_timing,
                trigger=IntervalTrigger(hours=24),
                id="timing_learner",
                name="Publish-timing learner",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(minutes=30),
            )
            logger.info("Scheduled publish-timing learner every 24h")

        # Mine reply-to-viral topics from top-performing competitor Shorts.
        if getattr(settings, "REPLY_MINING_ENABLED", True):
            self.scheduler.add_job(
                self._mine_reply_topics,
                trigger=IntervalTrigger(hours=24),
                id="reply_mining",
                name="Reply-to-viral mining",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(minutes=25),
            )
            logger.info("Scheduled reply-to-viral mining every 24h")

        # Mine viewer questions from comments into a topic-queue every 12h.
        if getattr(settings, "COMMENT_TOPICS_ENABLED", True):
            self.scheduler.add_job(
                self._mine_comment_topics,
                trigger=IntervalTrigger(hours=12),
                id="comment_topics",
                name="Comment-to-topic mining",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(minutes=15),
            )
            logger.info("Scheduled comment-topic mining every 12h")

        # NEW: Competitor topic mining — parse top Shorts from competitor channels
        # Extract trending topics from titles + questions from comments
        # Runs daily at 6:00 AM to populate topics_queue with fresh ideas
        try:
            from core.competitor_mining import run_competitor_mining_job

            self.scheduler.add_job(
                run_competitor_mining_job,
                trigger=IntervalTrigger(hours=24),
                id="competitor_mining",
                name="Competitor topic mining",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(minutes=20),
            )
            logger.info("Scheduled competitor topic mining every 24h")
        except ImportError as e:
            logger.warning(f"competitor_mining not available: {e}")

        # Thumbnail re-roll: every 2h check for underperforming thumbs and swap.
        if getattr(settings, "THUMBNAIL_AB_ENABLED", True):
            self.scheduler.add_job(
                self._thumbnail_ab_cycle,
                trigger=IntervalTrigger(hours=2),
                id="thumbnail_ab",
                name="Thumbnail re-roll",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(minutes=20),
            )
            logger.info("Scheduled thumbnail re-roll every 2h")

        # Disk-hygiene sweep: delete ephemeral TTS/stock/thumbnail cache
        # older than their TTL (see core/disk_hygiene.DEFAULT_RULES). Keeps
        # output/videos/*.mp4 untouched — those are the published assets.
        if getattr(settings, "DISK_HYGIENE_ENABLED", True):
            self.scheduler.add_job(
                self._disk_hygiene_cycle,
                trigger=IntervalTrigger(hours=24),
                id="disk_hygiene",
                name="Disk hygiene sweep",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(hours=1),
            )
            logger.info("Scheduled disk hygiene every 24h")

        # Daily AI-news digest to TG channel — keeps the channel active even
        # on days the pipeline produces nothing publishable.
        if getattr(settings, "NEWS_DIGEST_ENABLED", True):
            self.scheduler.add_job(
                self._post_news_digest,
                trigger=IntervalTrigger(hours=24),
                id="news_digest",
                name="Daily AI-news digest",
                replace_existing=True,
                # Stagger ~30min after start so we don't dogpile API on boot.
                next_run_time=datetime.now() + timedelta(minutes=30),
            )
            logger.info("Scheduled daily AI-news digest")

        # Channel-wide A/B experiments tick — evaluate any running experiments
        # registered via core.experiments.register().
        self.scheduler.add_job(
            self._experiments_tick,
            trigger=IntervalTrigger(hours=12),
            id="experiments_tick",
            name="Evaluate A/B experiments",
            replace_existing=True,
            next_run_time=datetime.now() + timedelta(minutes=20),
        )
        logger.info("Scheduled experiments tick every 12h")

        # Daily backup of data/*.yaml + sqlite db.
        if getattr(settings, "BACKUP_ENABLED", True):
            self.scheduler.add_job(
                self._backup_tick,
                trigger=IntervalTrigger(hours=24),
                id="backup",
                name="Daily backup",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(minutes=45),
            )
            logger.info("Scheduled daily backup")

        # Operational health monitor — checks pipeline / breakers / disk / log
        # heartbeat / QG rejects / YT quota and DMs owner on transitions.
        if getattr(settings, "HEALTH_ALERT_ENABLED", True):
            interval = max(5, int(getattr(settings, "HEALTH_CHECK_INTERVAL_MIN", 15)))
            self.scheduler.add_job(
                self._health_tick,
                trigger=IntervalTrigger(minutes=interval),
                id="health_alert",
                name="Health monitor",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(minutes=5),
            )
            logger.info(f"Scheduled health monitor every {interval}min")

        # Auto-remix top performers — every 24h scan recent winners and
        # enqueue fresh-angle remixes as candidate topics.
        if getattr(settings, "AUTO_REMIX_ENABLED", True):
            self.scheduler.add_job(
                self._auto_remix_tick,
                trigger=IntervalTrigger(hours=24),
                id="auto_remix",
                name="Auto-remix top performers",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(hours=3),
            )
            logger.info("Scheduled auto-remix sweep every 24h")

        # Smart re-upload of underperforming videos as repackaged v2.
        # Disabled by default; opt-in via REPUBLISH_ENABLED once thresholds
        # are tuned to the channel's baseline.
        if getattr(settings, "REPUBLISH_ENABLED", False):
            self.scheduler.add_job(
                self._republish_duds,
                trigger=IntervalTrigger(hours=24),
                id="republish_duds",
                name="Republish dud Shorts",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(hours=2),
            )
            logger.info("Scheduled daily dud-republish sweep")

        # Trending-audio refresh — pulls YT Most-Popular Music titles every
        # 12h and stores genre-signal counts that bias the music picker.
        if getattr(settings, "TRENDING_AUDIO_ENABLED", True):
            self.scheduler.add_job(
                self._refresh_trending_audio,
                trigger=IntervalTrigger(hours=12),
                id="trending_audio",
                name="Trending audio refresh",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(minutes=10),
            )
            logger.info("Scheduled trending-audio refresh every 12h")

        # Comments-bot polling (drafts go to approval queue unless autopost is on).
        if getattr(settings, "COMMENTS_BOT_ENABLED", True):
            self.scheduler.add_job(
                self._poll_comments,
                trigger=IntervalTrigger(minutes=30),
                id="comments_bot",
                name="Comments bot poll",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(minutes=5),
            )
            logger.info("Scheduled comments bot poll every 30min")

            # CC — Fast-poll mode: during the first hour after a publish, poll
            # every 5 minutes for fresh comments → reply latency drops from
            # 30→<5 min, doubling engagement velocity in the algorithmic
            # decision window. Cheap (extra API calls only when we have a
            # fresh video).
            if getattr(settings, "COMMENTS_FAST_POLL_ENABLED", True):
                self.scheduler.add_job(
                    self._fast_poll_comments,
                    trigger=IntervalTrigger(minutes=5),
                    id="comments_bot_fast",
                    name="Comments bot fast-poll (first hour)",
                    replace_existing=True,
                    next_run_time=datetime.now() + timedelta(minutes=2),
                )
                logger.info("Scheduled comments fast-poll every 5min (first-hour videos)")

        # EG — auto-pin top engagement comment ~24h after publish.
        if getattr(settings, "COMMENT_PIN_ENABLED", True):
            self.scheduler.add_job(
                self._comment_pin_cycle,
                trigger=IntervalTrigger(hours=4),
                id="comment_pin",
                name="Auto-pin top comment",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(hours=1),
            )
            logger.info("Scheduled comment-pin sweep every 4h")

        # FF — revenue-per-video tracker refresh.
        if getattr(settings, "REVENUE_TRACKER_ENABLED", True):
            self.scheduler.add_job(
                self._revenue_refresh,
                trigger=IntervalTrigger(hours=12),
                id="revenue_tracker",
                name="Revenue tracker refresh",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(minutes=45),
            )
            logger.info("Scheduled revenue tracker refresh every 12h")

        # GD — viral-loop chain detector (every 30 min during prime
        # window — early-viral signal lives in T+1..T+12h after publish).
        if getattr(settings, "VIRAL_LOOP_ENABLED", True):
            self.scheduler.add_job(
                self._viral_loop_scan,
                trigger=IntervalTrigger(minutes=30),
                id="viral_loop",
                name="Viral-loop chain scan",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(minutes=15),
            )
            logger.info("Scheduled viral-loop scan every 30min")

        # GE — viewer reply mining → topic queue feed.
        if getattr(settings, "REPLY_TOPIC_FEED_ENABLED", True):
            self.scheduler.add_job(
                self._reply_topic_feed,
                trigger=IntervalTrigger(hours=12),
                id="reply_topic_feed",
                name="Viewer reply → topic queue",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(hours=1),
            )
            logger.info("Scheduled reply→topic feed every 12h")

        # GC — niche-pivot detector (daily).
        if getattr(settings, "NICHE_PIVOT_ENABLED", True):
            self.scheduler.add_job(
                self._niche_pivot_run,
                trigger=IntervalTrigger(hours=24),
                id="niche_pivot",
                name="Niche-pivot detector",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(hours=3),
            )
            logger.info("Scheduled niche-pivot detector every 24h")

        # GF — subscriber milestone watcher (every 6h is plenty).
        if getattr(settings, "MILESTONE_ENABLED", True):
            self.scheduler.add_job(
                self._milestone_check,
                trigger=IntervalTrigger(hours=6),
                id="milestone",
                name="Subscriber milestone watcher",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(hours=2),
            )
            logger.info("Scheduled milestone watcher every 6h")

        # GG — cross-creator shoutout detector (daily; quota-sensitive).
        if getattr(settings, "SHOUTOUT_DETECTOR_ENABLED", False):
            self.scheduler.add_job(
                self._shoutout_scan,
                trigger=IntervalTrigger(hours=24),
                id="shoutout_detector",
                name="Cross-creator shoutout scan",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(hours=4),
            )
            logger.info("Scheduled shoutout detector every 24h")

        # GH — channel-trailer auto-refresh (weekly check; monthly action).
        if getattr(settings, "CHANNEL_TRAILER_ENABLED", True):
            self.scheduler.add_job(
                self._channel_trailer_run,
                trigger=IntervalTrigger(days=7),
                id="channel_trailer",
                name="Channel trailer refresh",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(days=1),
            )
            logger.info("Scheduled channel-trailer refresh every 7d")

        # HC — pipeline anomaly scan (every 4h).
        if getattr(settings, "ANOMALY_DETECTOR_ENABLED", True):
            self.scheduler.add_job(
                self._anomaly_scan,
                trigger=IntervalTrigger(hours=4),
                id="anomaly_detector",
                name="Pipeline anomaly scan",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(minutes=20),
            )
            logger.info("Scheduled anomaly scan every 4h")

        # HE — daily ops dashboard (once a day, 09:00 local).
        if getattr(settings, "OPS_DASHBOARD_ENABLED", True):
            self.scheduler.add_job(
                self._ops_dashboard_build,
                trigger=IntervalTrigger(hours=24),
                id="ops_dashboard",
                name="Daily ops digest",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(hours=1),
            )
            logger.info("Scheduled daily ops digest")

        # HB — A/B hook-length weight refresh (nightly).
        if getattr(settings, "AB_HOOK_LENGTH_ENABLED", True):
            self.scheduler.add_job(
                self._ab_hook_length_refresh,
                trigger=IntervalTrigger(hours=24),
                id="ab_hook_length",
                name="A/B hook-length refresh",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(hours=5),
            )
            logger.info("Scheduled A/B hook-length refresh nightly")

        # IB — semantic topic clustering (nightly).
        if getattr(settings, "TOPIC_CLUSTERS_ENABLED", True):
            self.scheduler.add_job(
                self._topic_clusters_run,
                trigger=IntervalTrigger(hours=24),
                id="topic_clusters",
                name="Topic clustering",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(hours=2),
            )
            logger.info("Scheduled topic clusters nightly")

        # ID — audience persona learning (daily).
        if getattr(settings, "AUDIENCE_PERSONA_ENABLED", True):
            self.scheduler.add_job(
                self._audience_persona_run,
                trigger=IntervalTrigger(hours=24),
                id="audience_persona",
                name="Audience persona learning",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(hours=6),
            )
            logger.info("Scheduled audience persona learning daily")

        # IE — view predictor refit (daily).
        if getattr(settings, "VIEW_PREDICTOR_ENABLED", True):
            self.scheduler.add_job(
                self._view_predictor_fit,
                trigger=IntervalTrigger(hours=24),
                id="view_predictor",
                name="View predictor refit",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(hours=4),
            )
            logger.info("Scheduled view predictor refit daily")

        # IF — hindsight hook refresh (daily).
        if getattr(settings, "HINDSIGHT_HOOKS_ENABLED", True):
            self.scheduler.add_job(
                self._hindsight_hooks_refresh,
                trigger=IntervalTrigger(hours=24),
                id="hindsight_hooks",
                name="Hindsight hook refresh",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(minutes=90),
            )
            logger.info("Scheduled hindsight hook refresh daily")

        # IH — content gap finder (every 12h, after clusters + nowcast).
        if getattr(settings, "CONTENT_GAP_ENABLED", True):
            self.scheduler.add_job(
                self._content_gap_run,
                trigger=IntervalTrigger(hours=12),
                id="content_gap",
                name="Content gap finder",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(hours=3),
            )
            logger.info("Scheduled content gap finder every 12h")

        # GB — comment-bait weight refresh (cheap, every 6h).
        if getattr(settings, "COMMENT_BAIT_ENABLED", True):
            self.scheduler.add_job(
                self._comment_bait_refresh,
                trigger=IntervalTrigger(hours=6),
                id="comment_bait",
                name="Comment-bait weight refresh",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(hours=1),
            )
            logger.info("Scheduled comment-bait weight refresh every 6h")

        # FA + FH — sponsor-slot snapshot & pitch deck rebuild.
        if getattr(settings, "SPONSOR_SLOT_ENABLED", True):
            self.scheduler.add_job(
                self._sponsor_slot_snapshot,
                trigger=IntervalTrigger(hours=6),
                id="sponsor_slot",
                name="Sponsor-slot snapshot",
                replace_existing=True,
                next_run_time=datetime.now() + timedelta(minutes=30),
            )
            logger.info("Scheduled sponsor-slot snapshot every 6h")

    async def _refresh_topic_performance(self):
        # Persist real analytics into DB first so downstream consumers (banlist,
        # hook_perf, dashboards, smart B-roll) can read directly from the table.
        try:
            from core.analytics_persist import refresh_video_analytics
            await asyncio.to_thread(refresh_video_analytics)
        except Exception as e:
            logger.warning(f"analytics persist failed: {e}")
        try:
            from core.topic_performance import refresh_banlist
            await asyncio.to_thread(refresh_banlist)
        except Exception as e:
            logger.warning(f"topic performance refresh failed: {e}")
        # Refresh the profit ranker too. It reads revenue_tracker
        # state (already populated nightly) and ranks keywords by
        # expected revenue per video. Topic generator consults
        # ``rank_topic`` / ``is_unprofitable`` next time it picks.
        try:
            from core import profit_ranker
            await asyncio.to_thread(profit_ranker.refresh, True)
        except Exception as e:
            logger.warning(f"profit_ranker refresh failed: {e}")
        # Piggy-back: refresh hook-formula weights too.
        try:
            from core.hook_perf import refresh_weights
            await asyncio.to_thread(refresh_weights)
        except Exception as e:
            logger.warning(f"hook_perf refresh failed: {e}")
        # And per-CTA bandit weights — credits sub-rate to past CTA picks.
        try:
            from core.cta_optimizer import refresh_weights as _cta_refresh
            await asyncio.to_thread(_cta_refresh)
        except Exception as e:
            logger.warning(f"cta_optimizer refresh failed: {e}")
        # Visual-hook variant bandit — retention-credit per opener style.
        try:
            from core.visual_hook import refresh_weights as _vh_refresh
            await asyncio.to_thread(_vh_refresh)
        except Exception as e:
            logger.warning(f"visual_hook refresh failed: {e}")
        # CB — viral template bandit refresh.
        try:
            from core.viral_templates import refresh_weights as _vt_refresh
            await asyncio.to_thread(_vt_refresh)
        except Exception as e:
            logger.warning(f"viral_templates refresh failed: {e}")
        # CH — title-pattern → CTR feedback refresh.
        try:
            if getattr(settings, "TITLE_PERF_ENABLED", True):
                from core.title_perf import refresh_weights as _tp_refresh
                await asyncio.to_thread(_tp_refresh)
        except Exception as e:
            logger.warning(f"title_perf refresh failed: {e}")
        # CD — owner-curated trending-sound entries: expire stale ones.
        try:
            if getattr(settings, "TRENDING_SOUNDS_ENABLED", True):
                from core.trending_sounds import expire_stale as _ts_expire
                await asyncio.to_thread(_ts_expire)
        except Exception as e:
            logger.debug(f"trending_sounds expiry failed: {e}")
        # Scene-transition bandit — credit retention per transition kind.
        try:
            from core.transitions import refresh_weights as _tr_refresh
            await asyncio.to_thread(_tr_refresh)
        except Exception as e:
            logger.warning(f"transitions refresh failed: {e}")
        # Ken Burns motion bandit — retention-credit per zoom/pan kind.
        try:
            from core.ken_burns import refresh_weights as _kb_refresh
            await asyncio.to_thread(_kb_refresh)
        except Exception as e:
            logger.warning(f"ken_burns refresh failed: {e}")
        # Also refresh B-roll keyword weights from the persisted retention data.
        try:
            from core.broll_perf import refresh_weights as _broll_refresh
            await asyncio.to_thread(_broll_refresh)
        except Exception as e:
            logger.warning(f"broll_perf refresh failed: {e}")
        # And per-track music retention weights — picks bias toward winners.
        try:
            from core.music_perf import refresh_weights as _music_refresh
            await asyncio.to_thread(_music_refresh)
        except Exception as e:
            logger.warning(f"music_perf refresh failed: {e}")
        # Saga spawn — if a recent video went viral (high retention + views),
        # ride that wave by auto-planning a series seeded from its topic.
        # Runs BEFORE the static-pool fallback so we always prefer a hit-driven
        # theme over a generic one when available.
        try:
            from core.series_perf import maybe_spawn_saga_from_hit
            spawned = await maybe_spawn_saga_from_hit()
        except Exception as e:
            logger.warning(f"saga spawn failed: {e}")
            spawned = None

        # Static-pool fallback: when no viral hit is available and the active
        # series is exhausted AND series-mode is outperforming single-shots.
        if not spawned:
            try:
                from core.series_perf import maybe_auto_plan_next
                await maybe_auto_plan_next()
            except Exception as e:
                logger.warning(f"series auto-plan failed: {e}")

    async def _weekly_report(self):
        try:
            from core.weekly_report import build_report
            await build_report()
        except Exception as e:
            logger.warning(f"weekly report failed: {e}")

    async def _title_ab_cycle(self):
        try:
            from core.title_ab import maybe_swap_titles
            await maybe_swap_titles()
        except Exception as e:
            logger.warning(f"title_ab cycle failed: {e}")

    async def _thumbnail_ab_cycle(self):
        try:
            from core.thumbnail_ab import maybe_reroll_thumbnails
            await maybe_reroll_thumbnails()
        except Exception as e:
            logger.warning(f"thumbnail_ab cycle failed: {e}")

    async def _weekly_recap_build(self):
        try:
            from core.weekly_recap import build_and_publish_recap
            await build_and_publish_recap()
        except Exception as e:
            logger.warning(f"weekly recap build failed: {e}")

    async def _post_news_digest(self):
        """Push a daily AI-news digest to the Telegram channel."""
        try:
            from core.news_digest import post_daily_digest
            top_k = int(getattr(settings, "NEWS_DIGEST_TOP_K", 5) or 5)
            res = await asyncio.to_thread(post_daily_digest, top_k)
            if res.get("posted"):
                logger.info(
                    f"news_digest: posted {res['items']} items "
                    f"(skipped {res['skipped_seen']} already-seen)"
                )
        except Exception as e:
            logger.warning(f"news_digest run failed: {e}")

    async def _experiments_tick(self):
        """Evaluate registered experiments; conclude winners when ready."""
        try:
            from core.experiments import tick
            await asyncio.to_thread(tick)
        except Exception as e:
            logger.warning(f"experiments tick failed: {e}")

    async def _backup_tick(self):
        try:
            from core.backup import run_backup
            retention = int(getattr(settings, "BACKUP_RETENTION_DAYS", 14))
            await asyncio.to_thread(run_backup, retention=retention)
        except Exception as e:
            logger.warning(f"backup tick failed: {e}")

    async def _health_tick(self):
        try:
            from core.health_alert import run_once
            res = await asyncio.to_thread(run_once)
            if res.get("alert_sent"):
                logger.warning(
                    f"health_alert: sent owner DM "
                    f"(new={res.get('new_issues')}, "
                    f"cleared={res.get('cleared_issues')})"
                )
        except Exception as e:
            logger.warning(f"health_alert tick failed: {e}")

    async def _auto_remix_tick(self):
        """Mine top-performers and enqueue remix topics."""
        try:
            from core.auto_remix import maybe_enqueue_remixes
            await maybe_enqueue_remixes(
                max_per_run=int(getattr(settings, "AUTO_REMIX_MAX_PER_RUN", 1)),
                window_days=int(getattr(settings, "AUTO_REMIX_WINDOW_DAYS", 14)),
                top_k=int(getattr(settings, "AUTO_REMIX_TOP_K", 3)),
                min_views=int(getattr(settings, "AUTO_REMIX_MIN_VIEWS", 100)),
            )
        except Exception as e:
            logger.warning(f"auto_remix tick failed: {e}")

    async def _republish_duds(self):
        """Repackage and re-upload underperforming Shorts as v2."""
        try:
            from core.republish import republish_eligible_duds
            new_ids = await republish_eligible_duds()
            if new_ids:
                logger.info(f"republish: published {len(new_ids)} v2(s): {new_ids}")
        except Exception as e:
            logger.warning(f"republish sweep failed: {e}")

    async def _refresh_trending_audio(self):
        """Refresh trending music titles + genre signals (best-effort)."""
        try:
            from core.trending_audio import refresh
            await asyncio.to_thread(refresh, None, False)
        except Exception as e:
            logger.warning(f"trending_audio refresh failed: {e}")

    async def _comment_pin_cycle(self):
        """EG — auto-pin top comment on videos ~24h old."""
        try:
            from core.comment_pin import run_pin_pass
            n = await run_pin_pass()
            if n:
                logger.info(f"comment_pin: pinned {n} top comments")
        except Exception as e:
            logger.warning(f"comment_pin cycle failed: {e}")

    async def _revenue_refresh(self):
        """FF — refresh per-video revenue metrics."""
        try:
            from core.revenue_tracker import refresh
            await refresh()
        except Exception as e:
            logger.warning(f"revenue_tracker refresh failed: {e}")

    async def _viral_loop_scan(self):
        try:
            from core.viral_loop import scan_and_chain
            n = await asyncio.to_thread(scan_and_chain)
            if n:
                logger.info(f"viral_loop: enqueued {n} follow-ups")
        except Exception as e:
            logger.warning(f"viral_loop scan failed: {e}")

    async def _reply_topic_feed(self):
        try:
            from core.reply_topic_feed import feed_once
            n = await asyncio.to_thread(feed_once)
            if n:
                logger.info(f"reply_topic_feed: queued {n} viewer-asked topics")
        except Exception as e:
            logger.warning(f"reply_topic_feed failed: {e}")

    async def _niche_pivot_run(self):
        try:
            from core.niche_pivot import run as _np_run
            await asyncio.to_thread(_np_run)
        except Exception as e:
            logger.warning(f"niche_pivot run failed: {e}")

    async def _milestone_check(self):
        try:
            from core.milestone import run as _m_run
            await asyncio.to_thread(_m_run)
        except Exception as e:
            logger.warning(f"milestone check failed: {e}")

    async def _shoutout_scan(self):
        try:
            from core.shoutout_detector import run as _so_run
            await asyncio.to_thread(_so_run)
        except Exception as e:
            logger.warning(f"shoutout scan failed: {e}")

    async def _channel_trailer_run(self):
        try:
            from core.channel_trailer import run as _ct_run
            await asyncio.to_thread(_ct_run)
        except Exception as e:
            logger.warning(f"channel_trailer run failed: {e}")

    async def _anomaly_scan(self):
        try:
            from core.anomaly_detector import scan
            await asyncio.to_thread(scan)
        except Exception as e:
            logger.warning(f"anomaly scan failed: {e}")

    async def _ops_dashboard_build(self):
        try:
            # send_to_owner builds the markdown file AND DMs the owner
            # (no-op DM if TELEGRAM_OWNER_CHAT_ID isn't set).
            from core.ops_dashboard import send_to_owner
            await asyncio.to_thread(send_to_owner)
        except Exception as e:
            logger.warning(f"ops_dashboard build failed: {e}")

    async def _ab_hook_length_refresh(self):
        try:
            from core.ab_hook_length import refresh_weights
            await asyncio.to_thread(refresh_weights)
        except Exception as e:
            logger.warning(f"ab_hook_length refresh failed: {e}")

    async def _topic_clusters_run(self):
        try:
            from core.topic_clusters import cluster
            await asyncio.to_thread(cluster)
        except Exception as e:
            logger.warning(f"topic_clusters run failed: {e}")

    async def _audience_persona_run(self):
        try:
            from core.audience_persona import run as _ap_run
            await asyncio.to_thread(_ap_run)
        except Exception as e:
            logger.warning(f"audience_persona run failed: {e}")

    async def _view_predictor_fit(self):
        try:
            from core.view_predictor import fit
            await asyncio.to_thread(fit)
        except Exception as e:
            logger.warning(f"view_predictor fit failed: {e}")

    async def _hindsight_hooks_refresh(self):
        try:
            from core.hindsight_hooks import refresh
            await asyncio.to_thread(refresh)
        except Exception as e:
            logger.warning(f"hindsight_hooks refresh failed: {e}")

    async def _content_gap_run(self):
        try:
            from core.content_gap import find
            await asyncio.to_thread(find)
        except Exception as e:
            logger.warning(f"content_gap run failed: {e}")

    async def _comment_bait_refresh(self):
        try:
            from core.comment_bait import refresh_weights
            await asyncio.to_thread(refresh_weights)
        except Exception as e:
            logger.warning(f"comment_bait refresh failed: {e}")

    async def _sponsor_slot_snapshot(self):
        """FA — write current slot-ready video list, plus rebuild deck."""
        try:
            from core import sponsor_slot
            await asyncio.to_thread(sponsor_slot.persist_snapshot)
        except Exception as e:
            logger.warning(f"sponsor_slot snapshot failed: {e}")
        if getattr(settings, "SPONSOR_DECK_ENABLED", True):
            try:
                from core import sponsor_deck
                await asyncio.to_thread(sponsor_deck.build)
            except Exception as e:
                logger.warning(f"sponsor_deck build failed: {e}")

    async def _disk_hygiene_cycle(self):
        try:
            from core.disk_hygiene import sweep, post_upload_sweep
            # 1. Time-based sweep — generic TTL on output/audio, output/pexels,
            #    output/pixabay, output/thumbnails (see DEFAULT_RULES).
            sweep(apply=True)
            # 2. Event-based sweep — for every video already published to YT
            #    and past the grace window, drop the local render artifacts
            #    (final MP4, audio sidecars, scene B-roll). YT is now the
            #    source of truth so the bulky local copy is just disk waste.
            if getattr(settings, "POST_UPLOAD_CLEANUP_ENABLED", True):
                post_upload_sweep(apply=True)
        except Exception as e:
            logger.warning(f"disk hygiene sweep failed: {e}")

    async def _mine_comment_topics(self):
        try:
            from core.comment_topics import mine_top_questions
            await mine_top_questions()
        except Exception as e:
            logger.warning(f"comment_topics mining failed: {e}")

    async def _learn_timing(self):
        try:
            from core.publish_timing_learner import learn_peak_slots
            await asyncio.to_thread(learn_peak_slots)
        except Exception as e:
            logger.warning(f"publish-timing learner failed: {e}")

    async def _mine_reply_topics(self):
        try:
            from core.reply_mining import mine_reply_topics
            await mine_reply_topics()
        except Exception as e:
            logger.warning(f"reply_mining failed: {e}")

    async def _poll_comments(self):
        try:
            from core.comments_bot import run_once
            # AUTO_REPLY_ENABLED is the user-facing flag; COMMENTS_AUTOPOST kept
            # for backward-compat. Either being on enables autoposting.
            autopost = bool(
                getattr(settings, "AUTO_REPLY_ENABLED", False)
                or getattr(settings, "COMMENTS_AUTOPOST", False)
            )
            await run_once(autopost=autopost)
        except Exception as e:
            logger.warning(f"comments poll failed: {e}")

    async def _fast_poll_comments(self):
        """CC — Poll only videos published in the last hour (viral window).

        Falls back silently if comments_bot.run_once doesn't support the
        `published_within_hours` arg (older versions); in that case the
        regular 30-min poll still picks them up eventually.
        """
        try:
            from core.comments_bot import run_once
            autopost = bool(
                getattr(settings, "AUTO_REPLY_ENABLED", False)
                or getattr(settings, "COMMENTS_AUTOPOST", False)
            )
            try:
                await run_once(autopost=autopost, published_within_hours=1)
            except TypeError:
                # Backwards-compat: older run_once signature.
                await run_once(autopost=autopost)
        except Exception as e:
            logger.debug(f"comments fast-poll failed: {e}")
    
    async def _pick_topic(self):
        """Pick topic per TOPIC_SOURCE: series | trends | queue | mixed.

        Honours the runtime pause flag (set via `/pause` from the owner's
        Telegram). When paused, returns None so no new task gets enqueued.
        """
        try:
            from core.admin_state import is_paused, paused_until
            if is_paused():
                until = paused_until()
                logger.info(f"_pick_topic: paused until ts={until}")
                return None
        except Exception as e:
            logger.debug(f"_pick_topic: pause check skipped ({e})")
        return await self._pick_topic_impl()

    async def _pick_topic_impl(self):
        """Pick topic per TOPIC_SOURCE: series | trends | queue | mixed.

        Every non-series candidate is filtered through `topic_judge` (LLM
        scores curiosity_gap / specificity / shorts_fit) — anything below
        TOPIC_JUDGE_THRESHOLD is rejected and we move on. Keeps weak topics
        from burning TTS quota + render time.
        """
        from core.trends_source import pick_trending_topic
        from core.series import next_pending_config
        from core.topic_judge import passes_quality_bar

        async def _vetted(cfg, label: str):
            """Return cfg if it passes BOTH the niche gate and the LLM judge.

            Order matters: niche check first (free, instant) then the LLM
            judge (paid). Series content bypasses both — episodes are
            committed up-front, so vetoing one mid-stream would break
            narrative.
            """
            if not cfg:
                return cfg
            topic = cfg.get("topic", "") or ""

            # 1) Free niche filter — drops obvious drift before paying the LLM.
            try:
                from core.niche_filter import gate as _niche_gate
                if not _niche_gate(topic, source=label):
                    return None
            except Exception as e:
                logger.debug(f"niche_filter {label} skipped ({e})")

            # 2) LLM topic judge — quality bar (curiosity / specificity / fit).
            if not getattr(settings, "TOPIC_JUDGE_ENABLED", True):
                return cfg
            threshold = float(getattr(settings, "TOPIC_JUDGE_THRESHOLD", 6.0))
            try:
                ok = await passes_quality_bar(
                    topic,
                    threshold=threshold,
                    language=getattr(settings, "CONTENT_LANGUAGE", "ru"),
                )
            except Exception as e:
                logger.debug(f"topic_judge {label} skipped ({e})")
                return cfg
            if not ok:
                logger.info(f"topic_judge: dropped {label} candidate")
                return None
            return cfg

        # Active series always takes priority when one exists.
        series_cfg = next_pending_config()
        if series_cfg:
            logger.info(
                f"Series: '{series_cfg['series_id']}' ep#{series_cfg['series_episode']} "
                f"-> {series_cfg['topic'][:60]}"
            )
            return series_cfg

        # Auto-remix: AUTO_REMIX_PROBABILITY chance to consume one queued
        # remix of a recent top performer. We dequeue first then niche/judge-
        # vet — if it gets rejected, the parent stays in the log so we don't
        # try the same parent again. Goes BEFORE news-jacking because remix
        # candidates are seeded from PROVEN winners on this channel.
        if (getattr(settings, "AUTO_REMIX_ENABLED", True)
                and random.random() < float(getattr(settings, "AUTO_REMIX_PROBABILITY", 0.20))):
            try:
                from core.auto_remix import consume as _consume_remix
                cfg = await _vetted(_consume_remix(), "auto-remix")
                if cfg:
                    logger.info(
                        f"Picked auto-remix topic (parent={cfg.get('_remix_of')}): "
                        f"{cfg['topic'][:60]}"
                    )
                    return cfg
            except Exception as e:
                logger.debug(f"auto_remix pick skipped: {e}")

        # News-jacking: NEWS_PROBABILITY chance to ride a fresh AI/dev story.
        # Goes BEFORE comment-topics / reply-mining so genuinely newsworthy
        # items get first dibs — a 4-hour-old release headline outperforms
        # cached evergreens. Falls back instantly if nothing fresh matches
        # NICHE_KEYWORDS.
        if (getattr(settings, "NEWS_JACKING_ENABLED", True)
                and random.random() < float(getattr(settings, "NEWS_PROBABILITY", 0.35))):
            try:
                from core.news_source import consume as _consume_news
                cfg = await _vetted(_consume_news(), "news")
                if cfg:
                    logger.info(
                        f"Picked news-jacking topic "
                        f"(score={cfg.get('_news_score')}, age={cfg.get('_news_age_h')}h): "
                        f"{cfg['topic'][:60]}"
                    )
                    return cfg
            except Exception as e:
                logger.debug(f"news_source pick skipped: {e}")

        # Viewer-question loop: 30% chance to pick a topic mined from comments
        # (when queue is non-empty). Strong engagement boost — addressed viewers
        # tend to become regulars.
        if getattr(settings, "COMMENT_TOPICS_ENABLED", True) and random.random() < 0.30:
            try:
                from core.comment_topics import consume as _consume_comment_topic
                cfg = await _vetted(_consume_comment_topic(), "comment-topic")
                if cfg:
                    logger.info(f"Picked viewer-question topic: {cfg['topic'][:60]}")
                    return cfg
            except Exception as e:
                logger.debug(f"comment_topics pick skipped: {e}")

        # Counter-narrative: low-probability pick of a "Все говорят X, но Y"
        # video. Strong polarisation → comments. Pool drains over time so this
        # naturally caps how many contrarian takes a channel posts.
        if (getattr(settings, "COUNTER_NARRATIVE_ENABLED", True)
                and random.random() < float(getattr(settings, "COUNTER_NARRATIVE_PROBABILITY", 0.10))):
            try:
                from core.counter_narrative import consume as _consume_counter
                cfg = await _vetted(await _consume_counter(), "counter-narrative")
                if cfg:
                    logger.info(f"Picked counter-narrative topic: {cfg['topic'][:60]}")
                    return cfg
            except Exception as e:
                logger.debug(f"counter_narrative pick skipped: {e}")

        # Reply-to-viral: 20% chance to ride a recent competitor viral's
        # audience signal. Capped by reply_mining queue contents.
        if getattr(settings, "REPLY_MINING_ENABLED", True) and random.random() < 0.20:
            try:
                from core.reply_mining import consume as _consume_reply_topic
                cfg = await _vetted(_consume_reply_topic(), "reply-to-viral")
                if cfg:
                    logger.info(f"Picked reply-to-viral topic: {cfg['topic'][:60]}")
                    return cfg
            except Exception as e:
                logger.debug(f"reply_mining pick skipped: {e}")

        src = (settings.TOPIC_SOURCE or "queue").lower()
        if src == "mixed":
            src = random.choice(["trends", "queue"])

        if src == "trends":
            cfg = await _vetted(await pick_trending_topic(), "trends")
            if cfg:
                return cfg
            logger.info("Trends rejected/empty; falling back to queue")

        # Queue fallback — also vetted; if judge keeps rejecting, queue is
        # drained and we'll return None => scheduler simply skips this tick.
        # ``seen`` accumulates topics rejected by the niche/judge filters
        # this tick, so ``get_next`` walks down the queue instead of handing
        # us the same off-niche candidate five times in a row.
        seen: set[str] = set()
        for _ in range(5):
            cand = topic_queue.get_next(exclude=seen)
            if cand is None:
                break
            seen.add(cand["topic"])
            cfg = await _vetted(cand, "queue")
            if cfg:
                return cfg
        return None

    async def _schedule_generation_tasks(self):
        """Create up to BATCH_PER_TICK generation tasks per tick."""
        logger.info("Scheduling generation tasks")

        batch = max(1, getattr(settings, "BATCH_PER_TICK", 1))
        created = 0

        with db.get_session() as session:
            pending_count = session.query(Task).filter(
                Task.status.in_(["pending", "in_progress"])
            ).count()

            slots = max(0, settings.MAX_CONCURRENT_TASKS - pending_count + batch - 1)
            slots = min(slots, batch)
            if slots <= 0:
                logger.info(f"Skip: {pending_count} active tasks")
                return

            for _ in range(slots):
                topic_cfg = await self._pick_topic()
                if not topic_cfg:
                    logger.warning("No topic available; stopping batch")
                    break
                task = Task(
                    task_type="generate",
                    status="pending",
                    config=json.dumps(topic_cfg),
                )
                session.add(task)
                session.commit()
                logger.info(f"Created task {task.id} for topic: {topic_cfg['topic']}")
                created += 1

        logger.info(f"Batch tick: created {created} task(s)")
    
    def schedule_task(self, task_type: str, config: dict = None):
        """Schedule a single task"""
        with db.get_session() as session:
            task = Task(
                task_type=task_type,
                status="pending",
                config=json.dumps(config) if config else None,
            )
            session.add(task)
            session.commit()
            logger.info(f"Scheduled task: {task.id} ({task_type})")
            return task.id
    
    def get_scheduled_tasks(self):
        """Get list of scheduled tasks"""
        jobs = self.scheduler.get_jobs()
        return [
            {
                'id': job.id,
                'name': job.name,
                'next_run': job.next_run_time
            }
            for job in jobs
        ]
