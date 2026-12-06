"""
Regression tests for ``core.profit_ranker``.

Pin the contract:

* Cold-start (no published videos / no revenue data) → every
  ``rank_topic`` returns 0.0 and ``is_unprofitable`` returns False.
  This guarantees the topic generator's behaviour is unchanged
  until real revenue starts flowing.
* High-RPM + high-retention keyword → top of ``top_keywords``.
* Low-EPV keyword with ≥MIN_SAMPLES → appears in ``unprofitable_keywords``.
* Single-keyword topic with that keyword → ``is_unprofitable`` True.
* Keyword with <MIN_SAMPLES videos is NOT auto-banned (avoids
  premature pruning on noisy single-video signal).
* In-memory cache respects TTL.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest


@pytest.fixture(autouse=True)
def isolate_storage(tmp_path, monkeypatch):
    from core import profit_ranker as pr
    monkeypatch.setattr(pr, "_PATH", tmp_path / "profit_ranker.yaml")
    # Reset the in-memory cache between tests so each test starts clean.
    pr._cache.clear()
    pr._cache.update({"computed_at": 0.0, "rows": [], "by_keyword": {}})
    yield


def _stub_rows(monkeypatch, rows: list[dict]) -> None:
    """Stub the DB scan + revenue lookup to a fixed dataset."""
    from core import profit_ranker as pr
    monkeypatch.setattr(pr, "_published_videos", lambda: list(rows))
    # _attach_revenue is given the rows we control; let it pass-through
    # since the test rows already include revenue/rpm fields.
    monkeypatch.setattr(pr, "_attach_revenue", lambda rs: rs)


# ─── Cold start ────────────────────────────────────────────────────────────

def test_cold_start_returns_zero_for_every_topic(monkeypatch):
    from core import profit_ranker as pr
    _stub_rows(monkeypatch, [])
    assert pr.rank_topic("любой топик") == 0.0
    assert pr.is_unprofitable("любой топик") is False
    assert pr.top_keywords() == []
    assert pr.unprofitable_keywords() == []


# ─── Top keywords ──────────────────────────────────────────────────────────

def test_high_rpm_keyword_ranks_top(monkeypatch):
    from core import profit_ranker as pr
    rows = [
        {"topic": "криптовалюта биткоин",
         "retention": 70.0, "views": 50_000.0,
         "revenue_usd": 5.0, "rpm_usd": 5.0, "external_id": "a1"},
        {"topic": "криптовалюта эфириум",
         "retention": 65.0, "views": 40_000.0,
         "revenue_usd": 4.0, "rpm_usd": 4.5, "external_id": "a2"},
        {"topic": "криптовалюта инвестиции",
         "retention": 68.0, "views": 45_000.0,
         "revenue_usd": 4.5, "rpm_usd": 5.5, "external_id": "a3"},
        # Low-RPM cohort
        {"topic": "приколы коты",
         "retention": 75.0, "views": 100_000.0,
         "revenue_usd": 0.20, "rpm_usd": 0.10, "external_id": "b1"},
        {"topic": "приколы собаки",
         "retention": 72.0, "views": 90_000.0,
         "revenue_usd": 0.15, "rpm_usd": 0.10, "external_id": "b2"},
        {"topic": "приколы животные",
         "retention": 78.0, "views": 110_000.0,
         "revenue_usd": 0.25, "rpm_usd": 0.10, "external_id": "b3"},
    ]
    _stub_rows(monkeypatch, rows)

    top = pr.top_keywords(5)
    keywords = [r["keyword"] for r in top]
    # The crypto keyword should outrank the low-RPM one even though
    # the latter has more views.
    assert "криптовалюта" in keywords
    crypto_rank = keywords.index("криптовалюта")
    if "приколы" in keywords:
        prikol_rank = keywords.index("приколы")
        assert crypto_rank < prikol_rank


def test_topic_score_sums_keyword_epvs(monkeypatch):
    from core import profit_ranker as pr
    rows = [
        {"topic": "инвестиции акции",
         "retention": 60.0, "views": 30_000.0,
         "revenue_usd": 3.0, "rpm_usd": 5.0, "external_id": f"x{i}"}
        for i in range(5)
    ]
    _stub_rows(monkeypatch, rows)
    pr.refresh(force=True)

    s_one = pr.rank_topic("инвестиции")
    s_two = pr.rank_topic("инвестиции акции")
    # "акции" was also in the topics, so it has its own EPV; combined > single
    assert s_two >= s_one


# ─── Unprofitable filter ───────────────────────────────────────────────────

def test_unprofitable_keyword_listed(monkeypatch):
    from core import profit_ranker as pr
    rows = [
        # 4 videos with this keyword, all earning ~$0.01 → EPV ~tiny
        {"topic": f"бесполезный контент {i}",
         "retention": 30.0, "views": 100.0,
         "revenue_usd": 0.001, "rpm_usd": 0.01, "external_id": f"u{i}"}
        for i in range(4)
    ]
    _stub_rows(monkeypatch, rows)

    bad = pr.unprofitable_keywords()
    assert "бесполезный" in bad


def test_few_samples_not_auto_banned(monkeypatch):
    """A single bad video must NOT poison the keyword forever."""
    from core import profit_ranker as pr
    rows = [
        {"topic": "новый-эксперимент",
         "retention": 5.0, "views": 50.0,
         "revenue_usd": 0.0001, "rpm_usd": 0.001, "external_id": "z1"},
    ]
    _stub_rows(monkeypatch, rows)

    assert "новый-эксперимент" not in pr.unprofitable_keywords()


def test_is_unprofitable_only_when_every_keyword_bad(monkeypatch):
    from core import profit_ranker as pr
    rows = [
        # "криптовалюта" — high EPV
        {"topic": f"криптовалюта обзор {i}",
         "retention": 70.0, "views": 50_000.0,
         "revenue_usd": 5.0, "rpm_usd": 5.0, "external_id": f"g{i}"}
        for i in range(3)
    ] + [
        # "приколы" — terrible EPV
        {"topic": f"приколы видео {i}",
         "retention": 25.0, "views": 100.0,
         "revenue_usd": 0.001, "rpm_usd": 0.01, "external_id": f"b{i}"}
        for i in range(3)
    ]
    _stub_rows(monkeypatch, rows)

    # All-bad topic → True.
    assert pr.is_unprofitable("приколы видео") is True
    # Mixed topic with ONE good keyword → False (don't ban whole topic).
    assert pr.is_unprofitable("криптовалюта приколы") is False
    # All-good topic → False.
    assert pr.is_unprofitable("криптовалюта обзор") is False


# ─── Cache TTL ─────────────────────────────────────────────────────────────

def test_refresh_uses_cache_within_ttl(monkeypatch):
    from core import profit_ranker as pr
    call_count = {"n": 0}

    def _fake_rows():
        call_count["n"] += 1
        # Use real 4+ char tokens so _tokens() actually populates the
        # cache; "x y z" would tokenise to nothing and falsy the cache
        # check, defeating the test.
        return [{"topic": "тестовая инвестиция обзор",
                 "retention": 50.0, "views": 1000.0,
                 "revenue_usd": 1.0, "rpm_usd": 1.0, "external_id": "a"}]
    monkeypatch.setattr(pr, "_published_videos", _fake_rows)
    monkeypatch.setattr(pr, "_attach_revenue", lambda r: r)

    pr.refresh(force=True)
    pr.refresh()
    pr.refresh()
    # Only the first call should hit _published_videos; subsequent calls
    # within TTL must come from the cache.
    assert call_count["n"] == 1


def test_force_refresh_bypasses_cache(monkeypatch):
    from core import profit_ranker as pr
    call_count = {"n": 0}

    def _fake_rows():
        call_count["n"] += 1
        return []
    monkeypatch.setattr(pr, "_published_videos", _fake_rows)
    monkeypatch.setattr(pr, "_attach_revenue", lambda r: r)

    pr.refresh(force=True)
    pr.refresh(force=True)
    assert call_count["n"] == 2


# ─── Stats / persist ───────────────────────────────────────────────────────

def test_stats_returns_safe_zero_on_empty(monkeypatch):
    from core import profit_ranker as pr
    _stub_rows(monkeypatch, [])
    s = pr.stats()
    assert s["n_keywords"] == 0
    assert s["total_revenue_usd"] == 0.0
    assert s["top"] == []


def test_persist_writes_yaml_on_refresh(monkeypatch, tmp_path):
    from core import profit_ranker as pr
    rows = [{"topic": f"тест видео {i}",
             "retention": 50.0, "views": 1000.0,
             "revenue_usd": 1.0, "rpm_usd": 1.0, "external_id": f"x{i}"}
            for i in range(4)]
    _stub_rows(monkeypatch, rows)

    pr.refresh(force=True)
    assert pr._PATH.exists()
    import yaml
    saved = yaml.safe_load(pr._PATH.read_text(encoding="utf-8"))
    assert saved["n_rows"] == 4
    assert "by_keyword" in saved


# ─── Defensive ─────────────────────────────────────────────────────────────

def test_db_failure_returns_safe_empty(monkeypatch):
    from core import profit_ranker as pr

    def _boom():
        raise RuntimeError("db down")
    monkeypatch.setattr(pr, "_published_videos", _boom)

    # Must not propagate — the topic generator can't crash if revenue
    # tracking is broken.
    try:
        result = pr.rank_topic("any topic")
    except Exception:
        pytest.fail("rank_topic propagated DB exception")
    assert result == 0.0
