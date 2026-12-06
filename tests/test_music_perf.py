"""Unit tests for core.music_perf — track-level retention learning."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import music_perf  # noqa: E402


def test_record_and_load(tmp_path, monkeypatch):
    monkeypatch.setattr(music_perf, "PERF_PATH", tmp_path / "music_perf.yaml")
    music_perf.record_track(1, "track_a.mp3")
    music_perf.record_track(2, "track_b.mp3")
    data = music_perf._load()
    assert data["videos"] == {"1": "track_a.mp3", "2": "track_b.mp3"}


def test_record_strips_path(tmp_path, monkeypatch):
    monkeypatch.setattr(music_perf, "PERF_PATH", tmp_path / "music_perf.yaml")
    music_perf.record_track(7, "/abs/path/to/track.mp3")
    assert music_perf._load()["videos"]["7"] == "track.mp3"


def test_record_empty_skips(tmp_path, monkeypatch):
    monkeypatch.setattr(music_perf, "PERF_PATH", tmp_path / "music_perf.yaml")
    music_perf.record_track(1, "")
    assert music_perf._load()["videos"] == {}


def test_weight_for_unknown_returns_default(tmp_path, monkeypatch):
    monkeypatch.setattr(music_perf, "PERF_PATH", tmp_path / "music_perf.yaml")
    assert music_perf.weight_for("never_used.mp3") == music_perf.NEW_TRACK_WEIGHT


def test_track_weights_empty_when_no_perf_file(tmp_path, monkeypatch):
    monkeypatch.setattr(music_perf, "PERF_PATH", tmp_path / "music_perf.yaml")
    assert music_perf.track_weights() == {}


def test_weight_for_returns_cached(tmp_path, monkeypatch):
    perf = tmp_path / "music_perf.yaml"
    monkeypatch.setattr(music_perf, "PERF_PATH", perf)
    music_perf._save({"videos": {}, "weights": {"hot.mp3": 0.85}, "detail": {}})
    assert music_perf.weight_for("hot.mp3") == 0.85
    assert music_perf.weight_for("/path/to/hot.mp3") == 0.85
