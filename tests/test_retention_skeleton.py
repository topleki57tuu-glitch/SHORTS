"""Unit tests for core.retention_skeleton."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import retention_skeleton as rs  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(rs, "LOG_PATH", tmp_path / "log.yaml")
    yield


def test_score_perfect_script_high():
    s = (
        "Знаешь почему всё пошло не так? Досмотри до конца. "
        "Сначала компания росла на 300% в год. "
        "Но вот подвох: команда не справлялась с нагрузкой. "
        "Все были в ШОКЕ от того, что произошло дальше. "
        "А теперь самое странное: никто не заметил вовремя. "
        "Вот почему 87% стартапов закрываются на этом этапе. "
        "Подпишись."
    )
    result = rs.score(
        script=s, has_visual_hook=True,
        pattern_interrupt_on=True, cut_velocity_first_s=1.8,
        loop_ending_on=True,
    )
    assert result["total"] >= 6
    assert result["max"] == 8


def test_score_minimal_script_low():
    s = "Это краткий нейтральный текст без каких-либо приёмов."
    result = rs.score(
        script=s, has_visual_hook=False,
        pattern_interrupt_on=False, cut_velocity_first_s=4.0,
        loop_ending_on=False,
    )
    assert result["total"] <= 3


def test_record_and_load():
    rs.record(42, {"total": 7, "pillars": {p: 1 for p in rs.PILLARS}})
    d = rs._load()
    assert "42" in d["videos"]
    assert d["videos"]["42"]["total"] == 7


def test_score_pillars_keys_complete():
    result = rs.score(script="любой текст.")
    assert set(result["pillars"].keys()) == set(rs.PILLARS)


def test_correlate_needs_enough_samples(monkeypatch):
    # Empty log → empty correlation.
    out = rs.correlate_with_retention()
    assert out == {}


def test_correlate_with_synthetic_data(monkeypatch):
    # Plant 12 videos: 6 with all pillars=1, 6 with all=0.
    for vid in range(1, 7):
        rs.record(vid, {"total": 8, "pillars": {p: 1 for p in rs.PILLARS}})
    for vid in range(7, 13):
        rs.record(vid, {"total": 0, "pillars": {p: 0 for p in rs.PILLARS}})

    class _Sess:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def query(self, *args): return self
        def all(self):
            # High retention for pillar=1 group, low for pillar=0 group.
            return ([(i, 75.0) for i in range(1, 7)]
                    + [(i, 35.0) for i in range(7, 13)])

    class _DB:
        def get_session(self): return _Sess()

    import core.db
    monkeypatch.setattr(core.db, "db", _DB())
    out = rs.correlate_with_retention(min_samples=6)
    # All pillars should correlate strongly positive (~+1).
    for p in rs.PILLARS:
        assert p in out
        assert out[p] > 0.5
