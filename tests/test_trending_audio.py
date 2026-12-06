"""Tests for trending_audio: signal extraction, cache + boost math."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from core import trending_audio


@pytest.fixture
def isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(trending_audio, "CACHE_PATH", tmp_path / "trending.yaml")
    return tmp_path


def test_extract_genre_signals_basic():
    titles = [
        "Best Synthwave Mix 2026",
        "Phonk Drift Beats",
        "Lofi Hip Hop Radio - Beats to Study",
        "Cinematic Epic Trailer Music",
        "Random Pop Song",
    ]
    sigs = trending_audio.extract_genre_signals(titles)
    assert sigs.get("synthwave", 0) >= 2  # Synthwave + Phonk both map → synthwave
    assert sigs.get("lofi", 0) == 1
    assert sigs.get("cinematic", 0) == 1


def test_extract_genre_signals_cyrillic():
    titles = ["Лучший Фонк Микс 2026", "Драйв Хит Декабря"]
    sigs = trending_audio.extract_genre_signals(titles)
    # Both Cyrillic keywords alias → synthwave bucket.
    assert sigs.get("synthwave", 0) >= 1


def test_extract_one_hit_per_title_per_genre():
    """A single title with multiple synthwave keywords should count once, not stack."""
    titles = ["Synthwave Phonk Drift Cyber Neon Pulse 2026"]
    sigs = trending_audio.extract_genre_signals(titles)
    assert sigs.get("synthwave", 0) == 1


def test_boost_for_genre_disabled_returns_base(monkeypatch, isolated_cache):
    monkeypatch.setattr(trending_audio.settings, "TRENDING_AUDIO_ENABLED", False)
    trending_audio._save_cache({"signals": {"synthwave": 10}, "fetched_at": int(time.time())})
    assert trending_audio.boost_for_genre("synthwave") == 1.0


def test_boost_for_genre_scales_with_hits(isolated_cache, monkeypatch):
    monkeypatch.setattr(trending_audio.settings, "TRENDING_AUDIO_ENABLED", True)
    trending_audio._save_cache({"signals": {"synthwave": 4}, "fetched_at": int(time.time())})
    boost = trending_audio.boost_for_genre("synthwave")
    assert 1.0 < boost <= 1.8
    # 4 hits * 0.05 = 1.20
    assert abs(boost - 1.20) < 1e-6


def test_boost_for_genre_caps_at_max(isolated_cache, monkeypatch):
    monkeypatch.setattr(trending_audio.settings, "TRENDING_AUDIO_ENABLED", True)
    trending_audio._save_cache({"signals": {"lofi": 100}, "fetched_at": int(time.time())})
    assert trending_audio.boost_for_genre("lofi") == 1.8


def test_boost_for_genre_no_signal_returns_base(isolated_cache, monkeypatch):
    monkeypatch.setattr(trending_audio.settings, "TRENDING_AUDIO_ENABLED", True)
    trending_audio._save_cache({"signals": {}, "fetched_at": int(time.time())})
    assert trending_audio.boost_for_genre("synthwave") == 1.0


def test_boost_for_filename_detects_genre(isolated_cache, monkeypatch):
    monkeypatch.setattr(trending_audio.settings, "TRENDING_AUDIO_ENABLED", True)
    trending_audio._save_cache({"signals": {"synthwave": 2}, "fetched_at": int(time.time())})
    assert trending_audio.boost_for_filename("Synthwave_pulse_03.mp3") > 1.0
    assert trending_audio.boost_for_filename("Unknown_track.mp3") == 1.0


def test_cache_fresh_window(isolated_cache):
    fresh = {"fetched_at": int(time.time()) - 60}
    stale = {"fetched_at": int(time.time()) - 13 * 3600}
    empty = {}
    assert trending_audio._cache_fresh(fresh) is True
    assert trending_audio._cache_fresh(stale) is False
    assert trending_audio._cache_fresh(empty) is False


def test_refresh_skips_when_fresh(isolated_cache, monkeypatch):
    """If cache is fresh and not forced, refresh() should NOT hit the API."""
    trending_audio._save_cache({
        "fetched_at": int(time.time()),
        "signals": {"lofi": 1},
        "titles": ["x"],
        "region": "RU",
    })
    def _boom(*a, **kw):
        raise AssertionError("API should not be called when cache is fresh")
    monkeypatch.setattr(trending_audio, "_fetch_titles", _boom)
    out = trending_audio.refresh()
    assert out["signals"] == {"lofi": 1}


def test_refresh_keeps_old_cache_on_api_error(isolated_cache, monkeypatch):
    trending_audio._save_cache({
        "fetched_at": int(time.time()) - 100000,
        "signals": {"cinematic": 3},
        "titles": ["old"],
        "region": "RU",
    })
    def _err(*a, **kw):
        raise RuntimeError("api down")
    monkeypatch.setattr(trending_audio, "_fetch_titles", _err)
    out = trending_audio.refresh()
    # Should return the previous cache, not raise.
    assert out["signals"] == {"cinematic": 3}


def test_refresh_updates_cache_on_success(isolated_cache, monkeypatch):
    monkeypatch.setattr(
        trending_audio, "_fetch_titles",
        lambda region=None, limit=50: ["Synthwave Pulse", "Lofi Chill", "Phonk Drift"],
    )
    out = trending_audio.refresh(force=True)
    assert "signals" in out
    assert out["signals"]["synthwave"] >= 2
    assert out["signals"]["lofi"] == 1
    # Persisted.
    reload = trending_audio._load_cache()
    assert reload["signals"]["synthwave"] >= 2
