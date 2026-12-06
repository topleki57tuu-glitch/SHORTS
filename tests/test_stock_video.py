"""Tests for relevance-ranked cache fallback in core.stock_video."""
from pathlib import Path

import pytest

from core import stock_video


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(stock_video, "_MANIFEST_PATH", tmp_path / "_m.yaml")
    yield


def test_record_fetch_persists_query(monkeypatch, tmp_path):
    monkeypatch.setattr(stock_video, "_MANIFEST_PATH", tmp_path / "_m.yaml")
    stock_video._record_fetch("pexels_1.mp4", "python coding laptop")
    m = stock_video._load_manifest()
    assert m["pexels_1.mp4"] == "python coding laptop"


def test_record_fetch_ignores_empty():
    stock_video._record_fetch("", "x")
    stock_video._record_fetch("f.mp4", "")
    assert stock_video._load_manifest() == {}


def test_rank_prefers_matching_query(tmp_path):
    # Create dummy files with manifest entries.
    files = []
    for name, q in [
        ("a.mp4", "vegan pasta carbonara recipe"),
        ("b.mp4", "python coding tutorial laptop"),
        ("c.mp4", "coffee farmer harvest forest"),
    ]:
        p = tmp_path / name
        p.write_bytes(b"x")
        stock_video._record_fetch(str(p), q)
        files.append(p)
    ranked = stock_video._rank_cached_by_query(
        "python developer typing keyboard", files,
    )
    # The python clip must rank #1.
    assert ranked[0][0].name == "b.mp4"
    assert ranked[0][1] > ranked[-1][1]


def test_rank_unknown_files_get_zero(tmp_path):
    # No manifest entries → all 0; query is non-empty.
    files = [tmp_path / "x.mp4"]
    files[0].write_bytes(b"x")
    ranked = stock_video._rank_cached_by_query("anything", files)
    assert ranked[0][1] == 0.0


def test_fallback_refuses_when_no_relevant_match(monkeypatch, tmp_path):
    # Make a single cached file tagged with totally unrelated query.
    f = tmp_path / "irrelevant.mp4"
    f.write_bytes(b"x")
    stock_video._record_fetch(str(f), "vegan pasta")
    # Point _CACHE_DIRS to our tmp_path.
    monkeypatch.setattr(stock_video, "_CACHE_DIRS", (str(tmp_path),))
    monkeypatch.setattr(stock_video.settings, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(stock_video, "_FALLBACK_MIN_SIMILARITY", 0.20)
    out = stock_video._local_cache_fallback(
        99, "_a", query="python programming git commands",
    )
    # Should refuse rather than serve the unrelated clip.
    assert out is None


def test_fallback_accepts_when_no_query_given(monkeypatch, tmp_path):
    # If caller passes empty query, fallback degrades to legacy behaviour
    # (any cached clip is fine).
    f = tmp_path / "any.mp4"
    f.write_bytes(b"x")
    monkeypatch.setattr(stock_video, "_CACHE_DIRS", (str(tmp_path),))
    monkeypatch.setattr(stock_video.settings, "PROJECT_ROOT", tmp_path)
    out = stock_video._local_cache_fallback(99, "_a", query="")
    assert out is not None
