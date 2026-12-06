"""Unit tests for core.news_source — niche scoring, dedup, polishing."""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import news_source  # noqa: E402


def test_score_no_niche_returns_modest_baseline(monkeypatch):
    monkeypatch.setattr(news_source.settings, "NICHE_KEYWORDS", "")
    s = news_source._score("Random news item", hours_old=2)
    assert 0 < s <= 1


def test_score_zero_when_stale(monkeypatch):
    monkeypatch.setattr(news_source.settings, "NICHE_KEYWORDS", "ai")
    s = news_source._score("OpenAI launches GPT-X", hours_old=48)
    assert s == 0.0


def test_niche_match_outscores_unrelated(monkeypatch):
    monkeypatch.setattr(news_source.settings, "NICHE_KEYWORDS", "ai,gpt,python")
    matched = news_source._score("OpenAI releases new GPT model", hours_old=2)
    unrelated = news_source._score("Cooking recipes for autumn", hours_old=2)
    assert matched > unrelated


def test_recency_curve_decreases(monkeypatch):
    monkeypatch.setattr(news_source.settings, "NICHE_KEYWORDS", "ai")
    fresh = news_source._score("AI breakthrough", hours_old=1)
    older = news_source._score("AI breakthrough", hours_old=12)
    stale = news_source._score("AI breakthrough", hours_old=23)
    assert fresh > older > stale > 0


def test_polish_title_strips_brackets():
    assert news_source._polish_title("Title (Reuters)") == "Title"
    assert news_source._polish_title("Title [exclusive]") == "Title"
    assert news_source._polish_title("Title | TechCrunch") == "Title"
    assert news_source._polish_title("Plain headline") == "Plain headline"


def test_seen_cache_isolates_videos(tmp_path, monkeypatch):
    monkeypatch.setattr(news_source, "SEEN_PATH", tmp_path / "seen.yaml")
    news_source.mark_used("https://example.com/a")
    data = news_source._load_seen()
    assert "https://example.com/a" in data["items"]
    assert "https://example.com/b" not in data["items"]


def test_prune_drops_old_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(news_source, "SEEN_PATH", tmp_path / "seen.yaml")
    data = {"items": {
        "fresh": {"ts": time.time()},
        "old": {"ts": time.time() - 60 * 86400},
    }}
    news_source._prune_seen(data, keep_days=30)
    assert "fresh" in data["items"]
    assert "old" not in data["items"]


def test_parse_date_rfc822_and_iso():
    rfc = "Tue, 13 May 2026 09:00:00 +0000"
    iso = "2026-05-13T09:00:00Z"
    assert news_source._parse_date(rfc) > 0
    assert news_source._parse_date(iso) > 0
    assert news_source._parse_date("") == 0.0
    assert news_source._parse_date("nonsense") == 0.0


def test_fetch_skips_when_disabled(monkeypatch):
    monkeypatch.setattr(news_source.settings, "NEWS_JACKING_ENABLED", False)
    assert news_source.fetch_news_topics() == []
