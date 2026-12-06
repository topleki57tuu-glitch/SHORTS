"""Regression tests for ``Pipeline._reset_zombie_videos``.

A crashed compose() leaves a Video row pinned to GENERATING with no
exit path. This test fixture verifies the startup-time sweep cleans
those up without touching legitimately-in-flight rows.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.db import db as global_db
from core.models import Base, Video, VideoStatus


@pytest.fixture()
def isolated_db(monkeypatch):
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(global_db, "engine", engine)
    monkeypatch.setattr(global_db, "SessionLocal", SessionLocal)
    yield SessionLocal
    engine.dispose()


def _add(s, topic, status, updated_offset_h):
    """Insert a Video with a back-dated updated_at."""
    v = Video(topic=topic, format_type="educational", status=status)
    s.add(v)
    s.commit()
    s.refresh(v)
    # The default `updated_at=onupdate=utcnow` doesn't fire on initial insert
    # when we set it explicitly, so we update separately.
    v.updated_at = datetime.now(timezone.utc) - timedelta(hours=updated_offset_h)
    s.commit()
    return v.id


def test_resets_stale_generating_videos(isolated_db):
    """Videos in GENERATING for >2h must be flipped to FAILED."""
    from core.pipeline import Pipeline

    with isolated_db() as s:
        stale_id = _add(s, "stale topic", VideoStatus.GENERATING, updated_offset_h=5)
        fresh_id = _add(s, "fresh topic", VideoStatus.GENERATING, updated_offset_h=0.1)
        done_id = _add(s, "completed",   VideoStatus.PUBLISHED,  updated_offset_h=5)

    p = Pipeline()
    p._reset_zombie_videos()

    with isolated_db() as s:
        assert s.query(Video).filter(Video.id == stale_id).first().status == VideoStatus.FAILED
        # Fresh in-flight video must NOT be touched.
        assert s.query(Video).filter(Video.id == fresh_id).first().status == VideoStatus.GENERATING
        # PUBLISHED rows must NEVER be touched even if very old.
        assert s.query(Video).filter(Video.id == done_id).first().status == VideoStatus.PUBLISHED


def test_no_zombies_is_a_no_op(isolated_db):
    """When nothing is stale, the sweep must not crash and not mutate anything."""
    from core.pipeline import Pipeline

    with isolated_db() as s:
        _add(s, "a", VideoStatus.GENERATING, updated_offset_h=0.05)
        _add(s, "b", VideoStatus.PUBLISHED, updated_offset_h=10)

    p = Pipeline()
    p._reset_zombie_videos()  # must not raise

    with isolated_db() as s:
        statuses = {v.status for v in s.query(Video).all()}
        assert VideoStatus.FAILED not in statuses


def test_failed_status_is_not_re_failed(isolated_db):
    """Already-FAILED rows must not be picked up (idempotent sweep)."""
    from core.pipeline import Pipeline

    with isolated_db() as s:
        failed_id = _add(s, "old failed", VideoStatus.FAILED, updated_offset_h=10)

    p = Pipeline()
    p._reset_zombie_videos()

    with isolated_db() as s:
        v = s.query(Video).filter(Video.id == failed_id).first()
        assert v.status == VideoStatus.FAILED  # still FAILED, just not re-touched
