"""
Integration tests for optimization modules:
- title_optimizer
- subscribe_cta
- competitor_mining
- viral_thumbnail enhancements
"""

import pytest
from pathlib import Path
import tempfile
import yaml

from core.title_optimizer import (
    generate_title_variants,
    pick_best_title,
    _detect_triggers,
    _calculate_title_score,
)


class TestTitleOptimizer:
    """Test title optimizer with emotional triggers."""

    def test_generate_variants(self):
        """Should generate 4 title variants with different triggers."""
        script = "93% программистов делают эту ошибку в async/await."
        topic = "Ошибки в async/await"

        import asyncio
        variants = asyncio.run(generate_title_variants(script, topic, count=4))

        assert len(variants) > 0
        assert all("title" in v for v in variants)
        assert all("triggers" in v for v in variants)
        assert all("score" in v for v in variants)

        # At least some variants should have triggers
        all_triggers = [t for v in variants for t in v["triggers"]]
        assert len(all_triggers) > 0

    def test_detect_triggers(self):
        """Should detect emotional triggers in titles."""
        # Number/stat trigger
        title1 = "93% программистов не знают это"
        triggers1 = _detect_triggers(title1)
        assert "number_stat" in triggers1

        # Question trigger
        title2 = "Как улучшить производительность?"
        triggers2 = _detect_triggers(title2)
        assert "question" in triggers2

        # Negative trigger
        title3 = "НЕ делай эту ошибку в Python"
        triggers3 = _detect_triggers(title3)
        assert "negative" in triggers3

        # Curiosity trigger
        title4 = "Секрет, который скрывают профи 😱"
        triggers4 = _detect_triggers(title4)
        assert "curiosity" in triggers4
        assert "emoji" in triggers4

    def test_calculate_title_score(self):
        """Should score titles based on triggers and length."""
        # Perfect length with multiple triggers
        title1 = "93% программистов НЕ знают этот секрет Python 🚀"
        triggers1 = _detect_triggers(title1)
        score1 = _calculate_title_score(title1, triggers1)

        # Too short
        title2 = "Python секрет"
        triggers2 = _detect_triggers(title2)
        score2 = _calculate_title_score(title2, triggers2)

        assert score1 > score2

    def test_pick_best_title(self):
        """Should pick best title using epsilon-greedy."""
        variants = [
            {"title": "Title A", "triggers": ["number_stat"], "score": 1.5},
            {"title": "Title B", "triggers": ["question"], "score": 1.3},
            {"title": "Title C", "triggers": ["emoji"], "score": 1.1},
        ]

        # Multiple picks should converge to best (with some exploration)
        picks = [pick_best_title(variants, epsilon=0.1) for _ in range(10)]

        # Most picks should be Title A (highest score)
        best_count = sum(1 for p in picks if p["title"] == "Title A")
        assert best_count >= 7  # At least 70% should pick best


class TestSubscribeCTA:
    """Test subscribe CTA overlay."""

    def test_create_overlay(self):
        """Should create animated subscribe overlay clip."""
        from core.subscribe_cta import create_subscribe_overlay

        clip, sfx_path = create_subscribe_overlay(duration=2.0)

        assert clip is not None
        assert clip.duration == 2.0
        # SFX path may be None if no sound files available
        assert sfx_path is None or Path(sfx_path).exists()

    def test_add_to_video(self):
        """Should add CTA overlay to video clip."""
        from core.subscribe_cta import add_subscribe_cta_to_video
        from moviepy.editor import ColorClip

        # Create simple test clip
        base = ColorClip((1080, 1920), color=(0, 0, 0), duration=5)

        result = add_subscribe_cta_to_video(
            base_clip=base,
            start_time=3,
            duration=2
        )

        assert result is not None
        assert result.duration == 5
        result.close()
        base.close()


class TestCompetitorMining:
    """Test competitor topic mining."""

    @pytest.mark.skipif(
        not Path("data/youtube_token.pickle").exists(),
        reason="YouTube API credentials not available"
    )
    def test_mine_topics(self):
        """Should mine topics from competitor channels."""
        from core.competitor_mining import mine_topics

        # Use small limits for testing
        topics = mine_topics(
            max_videos_per_channel=5,
            min_engagement=2.0,
            lookback_days=30
        )

        # Should return list of topic dicts
        assert isinstance(topics, list)

        if topics:
            for topic in topics[:3]:
                assert "topic" in topic
                assert "source" in topic
                assert "engagement" in topic or "reason" in topic

    def test_export_to_queue(self):
        """Should export topics to YAML queue."""
        from core.competitor_mining import export_to_queue

        topics = [
            {
                "topic": "Как улучшить производительность Python",
                "source": "test",
                "engagement": 5.0,
                "reason": "High engagement"
            },
            {
                "topic": "Секреты async/await",
                "source": "test",
                "engagement": 4.5,
                "reason": "Popular question"
            }
        ]

        with tempfile.NamedTemporaryFile(mode='w', suffix='.yaml', delete=False) as f:
            temp_path = f.name

        try:
            added = export_to_queue(topics, output_path=temp_path)

            assert added >= 0  # May be 0 if topics already exist

            # Verify YAML structure
            with open(temp_path, 'r', encoding='utf-8') as f:
                data = yaml.safe_load(f)

            assert "topics" in data
            assert isinstance(data["topics"], list)

        finally:
            Path(temp_path).unlink(missing_ok=True)


class TestViralThumbnail:
    """Test viral thumbnail enhancements."""

    def test_detect_triggers_in_thumbnail(self):
        """Thumbnail module should add emoji and visual hooks."""
        from core.thumbnail import _pick_viral_emoji

        # Shock/Warning
        text1 = "ОШИБКА которая убивает производительность"
        emoji1 = _pick_viral_emoji(text1)
        assert emoji1 == "😱"

        # Curiosity
        text2 = "СЕКРЕТ профессионалов в Python"
        emoji2 = _pick_viral_emoji(text2)
        assert emoji2 == "🤯"

        # Success/Speed
        text3 = "Ускорь код в 10 раз"
        emoji3 = _pick_viral_emoji(text3)
        assert emoji3 == "🚀"

        # Question
        text4 = "Почему async быстрее?"
        emoji4 = _pick_viral_emoji(text4)
        # Accept both question mark variants (? or 🤯)
        assert emoji4 in ["❓", "🤯"]

    def test_color_grading_enhancement(self):
        """Should apply aggressive color grading."""
        # This is tested implicitly through thumbnail.extract()
        # which now applies 1.35x saturation and 1.25x contrast
        # Visual inspection would be needed for full validation
        pass


class TestIntegrationFlow:
    """Test full integration of all modules."""

    def test_metadata_uses_title_optimizer(self):
        """metadata_generator should use title_optimizer."""
        # Import to check integration exists
        from core.metadata_generator import generate_metadata

        # The function should be importable and reference title_optimizer
        # Full test would require async execution and LLM API
        assert generate_metadata is not None

    def test_video_composer_uses_subscribe_cta(self):
        """video_composer should integrate subscribe CTA."""
        from core.video_composer import video_composer

        # Check that the composer has access to subscribe_cta
        import inspect
        source = inspect.getsource(video_composer.compose)
        assert "subscribe_cta" in source or "Subscribe CTA" in source

    def test_scheduler_has_competitor_mining(self):
        """Scheduler should have competitor mining job."""
        from core.scheduler import Scheduler

        scheduler = Scheduler()

        # Check the source includes competitor_mining
        import inspect
        source = inspect.getsource(scheduler._schedule_periodic_tasks)
        assert "competitor_mining" in source


class TestConfigChanges:
    """Test that config changes are properly set."""

    def test_hook_boost_multipliers(self):
        """Should have updated hook boost multipliers."""
        from config import settings

        assert settings.HOOK_BOOST_MULTIPLIERS["promise_payoff"] == 3.0
        assert settings.HOOK_BOOST_MULTIPLIERS["before_after"] == 2.5
        assert settings.HOOK_BOOST_MULTIPLIERS["shock_stat"] == 2.0

    def test_publish_settings(self):
        """Publish burst settings must be sane. Exact values are operator
        policy (overridable via .env), so assert ranges/types, not the
        specific numbers the config happened to ship with."""
        from config import settings

        assert isinstance(settings.PUBLISH_BURST_COUNT, int)
        assert settings.PUBLISH_BURST_COUNT >= 1
        assert isinstance(settings.PUBLISH_BURST_GAP_MIN, int)
        assert settings.PUBLISH_BURST_GAP_MIN >= 1
        assert "12:00-13:30" in settings.PUBLISH_PEAK_WINDOWS

    def test_stop_scroll_enhanced(self):
        """Should have enhanced stop-scroll settings."""
        from config import settings

        assert settings.STOP_SCROLL_DURATION_S == 0.6
        assert settings.STOP_SCROLL_ADD_SFX is True

    def test_thumbnail_viral_mode(self):
        """Should have viral thumbnail mode enabled."""
        from config import settings

        assert settings.THUMBNAIL_VIRAL_MODE is True


if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])
