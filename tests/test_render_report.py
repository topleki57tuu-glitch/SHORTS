"""Tests for the per-video render-report observability layer."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.db import db as global_db
from core.models import Base, Video, VideoStatus


@pytest.fixture()
def isolated_db(monkeypatch):
    """Fresh in-memory SQLite swapped onto ``core.db.db`` for the test."""
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(global_db, "engine", engine)
    monkeypatch.setattr(global_db, "SessionLocal", SessionLocal)
    yield SessionLocal
    engine.dispose()


def _seed_video(SessionLocal) -> int:
    with SessionLocal() as s:
        v = Video(topic="t", format_type="educational", status=VideoStatus.GENERATING)
        s.add(v)
        s.commit()
        s.refresh(v)
        return v.id


def test_builder_set_and_flush_round_trip(isolated_db):
    """Builder.flush() must persist as JSON readable by get_report()."""
    from core.render_report import ReportBuilder, get_report

    vid = _seed_video(isolated_db)

    rep = ReportBuilder(video_id=vid)
    rep.set("music_track", "calm_bg.mp3")
    rep.update(music_ducking_ok=True, music_mix_mode="ducked")
    rep.set("sfx_numeric_count", 3)
    assert rep.flush() is True

    got = get_report(vid)
    assert got["music_track"] == "calm_bg.mp3"
    assert got["music_ducking_ok"] is True
    assert got["music_mix_mode"] == "ducked"
    assert got["sfx_numeric_count"] == 3


def test_builder_increment_and_append(isolated_db):
    """Counters and lists support iterative composition."""
    from core.render_report import ReportBuilder, get_report

    vid = _seed_video(isolated_db)
    rep = ReportBuilder(video_id=vid)
    rep.increment("emoji_bursts")
    rep.increment("emoji_bursts", by=4)
    rep.append("warnings", "music_short")
    rep.append("warnings", "scene_3_blank")
    rep.flush()

    got = get_report(vid)
    assert got["emoji_bursts"] == 5
    assert got["warnings"] == ["music_short", "scene_3_blank"]


def test_flush_missing_video_returns_false(isolated_db):
    """Flush for a non-existent video must not crash and must return False."""
    from core.render_report import ReportBuilder

    rep = ReportBuilder(video_id=999_999)
    rep.set("anything", 1)
    assert rep.flush() is False


def test_get_report_returns_empty_for_unknown(isolated_db):
    """Reading a video with no report yet must return ``{}``, not raise."""
    from core.render_report import get_report

    vid = _seed_video(isolated_db)
    assert get_report(vid) == {}


def test_get_report_handles_malformed_json(isolated_db):
    """Operator-injected garbage in render_report must not crash readers."""
    from core.render_report import get_report

    vid = _seed_video(isolated_db)
    with isolated_db() as s:
        v = s.query(Video).filter(Video.id == vid).first()
        v.render_report = "{not valid json"
        s.commit()

    assert get_report(vid) == {}


def test_serialise_falls_back_on_unjsonable(isolated_db):
    """Non-serialisable objects must not break flush — ``default=str`` covers them."""
    from datetime import datetime, timezone
    from core.render_report import ReportBuilder, get_report

    vid = _seed_video(isolated_db)
    rep = ReportBuilder(video_id=vid)
    rep.set("started_at", datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc))
    assert rep.flush() is True

    got = get_report(vid)
    # Round-trips via str() — exact format doesn't matter, just no crash.
    assert isinstance(got["started_at"], str)
    assert "2026" in got["started_at"]
