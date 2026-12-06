"""
Regression: ``viral_loop.scan_and_chain`` and ``anomaly_detector._per_day_*``
must not raise ``DetachedInstanceError`` when iterating their query results.

The previous code closed the session before iterating, so the *expire-on-commit*
default behaviour stripped every attribute and the next ``video.external_id`` /
``task.created_at`` read raised. Production logs every 30 min / 4 h were:

    viral_loop scan failed: Instance <Video at ...> is not bound to a Session
    anomaly scan failed: Instance <Task at ...> is not bound to a Session

This suite seeds a temporary in-memory SQLite DB, runs both scans against
real ORM objects, and asserts no exception is raised.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.db import db as global_db
from core.models import Base, Task, Video, VideoStatus, Topic


@pytest.fixture()
def isolated_db(monkeypatch):
    """Spin up a fresh in-memory SQLite, swap it onto ``core.db.db``."""
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(global_db, "engine", engine)
    monkeypatch.setattr(global_db, "SessionLocal", SessionLocal)
    yield SessionLocal
    engine.dispose()


def test_viral_loop_scan_no_detached_instance_error(isolated_db, tmp_path, monkeypatch):
    """Iterating Video rows after session.commit() used to raise; must not now."""
    # Seed a published video that LOOKS viral so the loop hits enqueue path.
    SessionLocal = isolated_db
    pub = datetime.now(timezone.utc) - timedelta(hours=3)
    with SessionLocal() as s:
        v = Video(
            topic="test viral topic",
            format_type="educational",
            status=VideoStatus.PUBLISHED,
            published_at=pub,
            external_id="abc123",
            views=10_000,
            avg_view_pct=70.0,
            comments_count=100,
        )
        s.add(v)
        s.commit()

    # Redirect viral-loop persistence to a tmp file so the assertion below
    # doesn't depend on any pre-existing chain log.
    from core import viral_loop
    monkeypatch.setattr(viral_loop, "LOG_PATH", tmp_path / "viral_log.yaml")

    # The bug: this used to raise DetachedInstanceError.
    n = viral_loop.scan_and_chain()
    assert n >= 1, "viral_loop should have enqueued at least one follow-up"

    # And the Topic table actually got rows.
    with SessionLocal() as s:
        assert s.query(Topic).count() >= 1


def test_anomaly_scan_no_detached_instance_error(isolated_db, tmp_path, monkeypatch):
    """Iterating Task / Video rows used to raise after session close."""
    SessionLocal = isolated_db
    now = datetime.now(timezone.utc)
    with SessionLocal() as s:
        # Seven days of mostly-passing tasks so we have a baseline,
        # then a spike of failures today (>= 5 tasks needed).
        for d in range(1, 8):
            for _ in range(5):
                s.add(Task(
                    task_type="generate",
                    status="completed",
                    created_at=now - timedelta(days=d),
                ))
        for _ in range(6):
            s.add(Task(
                task_type="generate",
                status="failed",
                created_at=now,
            ))
        s.commit()

    from core import anomaly_detector
    monkeypatch.setattr(anomaly_detector, "LOG_PATH", tmp_path / "anomaly_log.yaml")

    # The bug: used to raise DetachedInstanceError on `t.created_at`.
    alerts = anomaly_detector.scan()
    # Spike should fire SOME alert (today rate=1.0 vs baseline 0.0).
    assert isinstance(alerts, list)
    # We don't assert content because z-score requires variance and our
    # baseline is uniform 0.0 → z is None and no alert fires; the key
    # assertion is that scan() returned cleanly without crashing.
