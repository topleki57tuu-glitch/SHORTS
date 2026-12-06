"""Unit tests for core.news_digest — daily Telegram digest poster."""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import news_digest  # noqa: E402


def test_format_renders_titles_and_links():
    items = [
        {"topic": "OpenAI launches GPT-5", "_news_id": "https://x.com/a", "_news_age_h": 2},
        {"topic": "Claude 4 beats benchmark", "_news_id": "https://x.com/b", "_news_age_h": 5.5},
    ]
    out = news_digest._format(items)
    assert "OpenAI launches GPT-5" in out
    assert "Claude 4 beats benchmark" in out
    assert "https://x.com/a" in out
    assert "2ч назад" in out
    assert "5ч назад" in out


def test_format_handles_missing_age():
    items = [{"topic": "Headline", "_news_id": "https://x.com/c"}]
    out = news_digest._format(items)
    assert "Headline" in out
    assert "назад" not in out  # age should be omitted gracefully


def test_seen_persistence(tmp_path, monkeypatch):
    monkeypatch.setattr(news_digest, "SEEN_PATH", tmp_path / "ds.yaml")
    data = news_digest._load_seen()
    assert data["items"] == {}
    assert data["digests_sent"] == 0


def test_prune_removes_old(tmp_path, monkeypatch):
    monkeypatch.setattr(news_digest, "SEEN_PATH", tmp_path / "ds.yaml")
    data = {
        "items": {
            "fresh": {"ts": time.time()},
            "old": {"ts": time.time() - 30 * 86400},
        },
        "digests_sent": 0,
    }
    news_digest._prune(data, keep_days=14)
    assert "fresh" in data["items"]
    assert "old" not in data["items"]


def test_post_disabled_short_circuits(monkeypatch):
    monkeypatch.setattr(news_digest.settings, "NEWS_DIGEST_ENABLED", False)
    res = news_digest.post_daily_digest()
    assert res["posted"] is False
    assert res.get("reason") == "disabled"


def test_post_skips_already_seen(tmp_path, monkeypatch):
    """Items already in seen-cache should not be reposted."""
    monkeypatch.setattr(news_digest, "SEEN_PATH", tmp_path / "ds.yaml")
    monkeypatch.setattr(news_digest.settings, "NEWS_DIGEST_ENABLED", True)

    candidates = [
        {"topic": "Old story", "_news_id": "https://a/old", "_news_age_h": 10},
        {"topic": "New story", "_news_id": "https://a/new", "_news_age_h": 2},
    ]
    monkeypatch.setattr(news_digest, "fetch_news_topics",
                        lambda top_k=15: candidates, raising=False)
    # Patch the lazy-import path used inside post_daily_digest.
    import core.news_source as _ns
    monkeypatch.setattr(_ns, "fetch_news_topics", lambda top_k=15: candidates)

    # Pre-seed seen with the old story.
    news_digest._save_seen({
        "items": {"https://a/old": {"ts": time.time()}},
        "digests_sent": 0,
    })

    posted: list[str] = []
    monkeypatch.setattr(news_digest, "_post_to_channel",
                        lambda text: (posted.append(text), True)[1])

    res = news_digest.post_daily_digest(top_k=5)
    assert res["posted"] is True
    assert res["items"] == 1
    assert res["skipped_seen"] == 1
    assert "New story" in posted[0]
    assert "Old story" not in posted[0]


def test_post_when_nothing_new(tmp_path, monkeypatch):
    monkeypatch.setattr(news_digest, "SEEN_PATH", tmp_path / "ds.yaml")
    monkeypatch.setattr(news_digest.settings, "NEWS_DIGEST_ENABLED", True)
    import core.news_source as _ns
    monkeypatch.setattr(_ns, "fetch_news_topics", lambda top_k=15: [])
    res = news_digest.post_daily_digest(top_k=5)
    assert res["posted"] is False
    assert res["items"] == 0
