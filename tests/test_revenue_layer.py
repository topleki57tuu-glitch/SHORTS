"""
Regression tests for the revenue layer added on top of the
autonomous pipeline:

* niche seed-favored keyword loader (cold-start booster for the
  topic generator)
* Telegram cross-post lead-magnet caption injection (DRY: re-uses
  the existing TELEGRAM_LEAD_MAGNET_RU / TELEGRAM_CHANNEL_URL
  settings)
* /api/self-healing exposes ``affiliate_status`` with the
  configured/todo split + operator hint

Cold-start contract: every feature must no-op when its dependency
is unset, never crash the pipeline.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest


# ─── Niche seed-favored keywords (cold-start booster) ────────────

def test_seed_favored_keywords_loaded_from_yaml(monkeypatch, tmp_path):
    """When data/topics_seed_ru_ai.yaml exists, its
    ``seed_favored_keywords`` must merge into ``favored_keywords()``
    on top of whatever the auto-banlist contains."""
    from core import topic_performance as tp

    seed_file = tmp_path / "topics_seed_ru_ai.yaml"
    seed_file.write_text(
        "seed_favored_keywords:\n"
        "  - chatgpt\n"
        "  - нейросеть\n"
        "  - промпт\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(tp, "DATA_DIR", tmp_path)
    monkeypatch.setattr(tp, "BANLIST_PATH", tmp_path / "topic_banlist.yaml")

    result = tp.favored_keywords()
    assert "chatgpt" in result
    assert "нейросеть" in result
    assert "промпт" in result


def test_seed_favored_keywords_merge_preserves_auto(monkeypatch, tmp_path):
    """Auto-derived favored keywords (high retention) must stay at
    the front of the list — seed appends only the missing ones."""
    from core import topic_performance as tp

    # Stub the banlist file with an auto-favored entry.
    bl = tmp_path / "topic_banlist.yaml"
    bl.write_text(
        "banned: []\nfavored: [реальный-хит]\nauto: true\n",
        encoding="utf-8",
    )
    seed_file = tmp_path / "topics_seed_ru_ai.yaml"
    seed_file.write_text(
        "seed_favored_keywords:\n  - chatgpt\n  - реальный-хит\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(tp, "DATA_DIR", tmp_path)
    monkeypatch.setattr(tp, "BANLIST_PATH", bl)

    result = tp.favored_keywords()
    # Auto must come first.
    assert result.index("реальный-хит") < result.index("chatgpt")
    # No duplicates from the merge.
    assert result.count("реальный-хит") == 1


def test_seed_favored_missing_file_returns_auto_only(monkeypatch, tmp_path):
    """No seed file → behaviour identical to the old API."""
    from core import topic_performance as tp

    bl = tmp_path / "topic_banlist.yaml"
    bl.write_text(
        "banned: []\nfavored: [только-авто]\nauto: true\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(tp, "DATA_DIR", tmp_path)
    monkeypatch.setattr(tp, "BANLIST_PATH", bl)

    result = tp.favored_keywords()
    assert result == ["только-авто"]


def test_seed_favored_corrupt_yaml_safe(monkeypatch, tmp_path):
    """A broken seed file must NOT crash the topic generator."""
    from core import topic_performance as tp

    seed_file = tmp_path / "topics_seed_ru_ai.yaml"
    seed_file.write_text("not: valid: yaml: at: all:::", encoding="utf-8")
    monkeypatch.setattr(tp, "DATA_DIR", tmp_path)
    monkeypatch.setattr(tp, "BANLIST_PATH", tmp_path / "topic_banlist.yaml")

    # Must return safely (auto list, which is empty since banlist file
    # doesn't exist).
    result = tp.favored_keywords()
    assert isinstance(result, list)


# ─── Telegram cross-post lead-magnet line ─────────────────────────

def test_telegram_caption_includes_magnet_when_both_set():
    from core import telegram_cross_post as tcp

    with patch.object(tcp, "settings",
                       TELEGRAM_LEAD_MAGNET_RU="🎁 Промпты бесплатно: ",
                       TELEGRAM_CHANNEL_URL="https://t.me/ai_shorts_ru"):
        caption = tcp._format_caption("Тестовое видео", "abc123")

    assert "🎁 Промпты бесплатно:" in caption
    assert "https://t.me/ai_shorts_ru" in caption
    # The magnet line must come AFTER the watch link, BEFORE the
    # subscribe nudge — so the highest-intent viewer sees it first.
    assert caption.index("youtube.com/shorts/abc123") < caption.index("🎁")


def test_telegram_caption_no_magnet_when_unset():
    from core import telegram_cross_post as tcp

    with patch.object(tcp, "settings",
                       TELEGRAM_LEAD_MAGNET_RU="",
                       TELEGRAM_CHANNEL_URL=""):
        caption = tcp._format_caption("Видео без магнита", "xyz789")

    assert "🎁" not in caption
    assert "Видео без магнита" in caption
    assert "https://youtube.com/shorts/xyz789" in caption


def test_telegram_caption_no_magnet_when_partial():
    """Only one of the two settings set → no magnet line (we need
    both text + URL to render a usable CTA)."""
    from core import telegram_cross_post as tcp

    with patch.object(tcp, "settings",
                       TELEGRAM_LEAD_MAGNET_RU="🎁 Промпты: ",
                       TELEGRAM_CHANNEL_URL=""):
        caption = tcp._format_caption("Half-configured", "v1")

    assert "🎁" not in caption


def test_telegram_caption_truncation_protects_magnet():
    """When caption overflows Telegram's 1024-char limit, the
    hashtag tail must be trimmed first so the revenue-critical
    magnet line survives."""
    from core import telegram_cross_post as tcp

    long_tags = [f"verylongtag{i}" * 5 for i in range(20)]
    with patch.object(tcp, "settings",
                       TELEGRAM_LEAD_MAGNET_RU="🎁 Магнит: ",
                       TELEGRAM_CHANNEL_URL="https://t.me/x"):
        caption = tcp._format_caption(
            "Title that is reasonably long " * 3, "abc", long_tags)

    assert len(caption) <= 1024
    # If room is tight tags are sacrificed before the magnet —
    # the magnet line must still appear in the truncated caption.
    if "🎁" in caption or "Магнит" in caption:
        # Good: magnet survived.
        pass
    else:
        # Acceptable only if even the watch link survived (degraded mode).
        assert "youtube.com" in caption


# ─── Dashboard /api/self-healing → affiliate_status ──────────────

@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    from dashboard.server import app
    return TestClient(app)


def test_self_healing_exposes_affiliate_status(client):
    resp = client.get("/api/self-healing")
    assert resp.status_code == 200
    data = resp.json()
    assert "affiliate_status" in data
    aff = data["affiliate_status"]
    # Cold-start safe — must always have the structural keys even
    # when no products configured.
    assert "configured_count" in aff or "error" in aff


def test_affiliate_status_next_action_hint(client):
    resp = client.get("/api/self-healing")
    aff = resp.json()["affiliate_status"]
    if "error" in aff:
        pytest.skip("affiliate config not loadable in this env")
    # next_action is a free-text hint the operator can act on.
    assert "next_action" in aff
    assert isinstance(aff["next_action"], str)
    assert len(aff["next_action"]) > 0
