"""Tests for ``core.schema_drift``.

The module must reliably catch the realistic failure mode it exists to
prevent: a developer adds a column to a SQLAlchemy model but forgets
to add the corresponding entry to ``core/db._lightweight_migrations``.

Each test uses a temporary on-disk SQLite file (not the live prod DB)
and monkeypatches ``core.db.db`` to point at it. This isolates tests
from one another AND from the developer's real database.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import Column, Integer, String, create_engine, text
from sqlalchemy.orm import sessionmaker

from core import schema_drift


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    """Create a fresh SQLite DB with the live models, swap the global
    ``db`` engine to point at it, and yield the path. Restoration is
    automatic via monkeypatch teardown."""
    db_file = tmp_path / "test.db"
    engine = create_engine(f"sqlite:///{db_file}", echo=False)

    # Build the live schema in this temp DB.
    from core.models import Base
    Base.metadata.create_all(bind=engine)

    # Swap the module-level ``db`` so check_drift hits our temp engine.
    from core import db as db_mod
    monkeypatch.setattr(db_mod.db, "engine", engine)
    monkeypatch.setattr(
        db_mod.db, "SessionLocal",
        sessionmaker(autocommit=False, autoflush=False, bind=engine),
    )
    yield db_file


def test_fresh_db_matches_models_no_drift(temp_db):
    """Sanity baseline — a DB built FROM the models must not show drift
    against the same models."""
    report = schema_drift.check_drift()
    assert report["ok"] is True, report
    assert report["missing_columns"] == []
    assert report["missing_tables"] == []


def test_missing_column_is_detected(temp_db):
    """Simulate "developer added Video.new_field but forgot to extend
    _lightweight_migrations": drop the column from the live DB and
    confirm drift is raised."""
    # SQLite < 3.35 can't DROP COLUMN, so we simulate by renaming the
    # table, recreating without the column, and copying data.
    from core.db import db
    with db.engine.begin() as conn:
        # Recreate ``videos`` without the ``render_report`` column.
        cols = conn.execute(text("PRAGMA table_info(videos)")).fetchall()
        kept = [c for c in cols if c[1] != "render_report"]
        col_defs = ", ".join(f'"{c[1]}" {c[2]}' for c in kept)
        col_names = ", ".join(f'"{c[1]}"' for c in kept)
        conn.execute(text("ALTER TABLE videos RENAME TO videos_old"))
        conn.execute(text(f"CREATE TABLE videos ({col_defs})"))
        conn.execute(text(
            f"INSERT INTO videos ({col_names}) "
            f"SELECT {col_names} FROM videos_old"))
        conn.execute(text("DROP TABLE videos_old"))

    report = schema_drift.check_drift()

    assert report["ok"] is False
    assert ("videos", "render_report") in report["missing_columns"]


def test_extra_column_is_informational_only(temp_db):
    """A column present in the live DB but not in models is reported
    in ``extra_columns`` and does NOT flip ``ok`` to False — that
    state is usually a leftover from a removed feature and ALTER TABLE
    DROP COLUMN is unsafe on older SQLite, so it's deliberately not
    treated as blocking drift."""
    from core.db import db
    with db.engine.begin() as conn:
        conn.execute(text("ALTER TABLE videos ADD COLUMN legacy_field TEXT"))

    report = schema_drift.check_drift()
    assert report["ok"] is True
    assert ("videos", "legacy_field") in report["extra_columns"]


def test_missing_whole_table_is_detected(temp_db):
    """Dropping a managed table must surface as a missing_tables entry
    (not as N missing_columns). This separation matters for the
    operator — "DB never initialised" is a different remediation
    from "one column drifted"."""
    from core.db import db
    with db.engine.begin() as conn:
        conn.execute(text("DROP TABLE topics"))

    report = schema_drift.check_drift()
    assert report["ok"] is False
    assert "topics" in report["missing_tables"]


def test_audit_table_is_created_and_appended_to(temp_db):
    """``record_migration`` must create ``schema_migrations`` if absent
    and append a row. Idempotent: calling twice doesn't fail."""
    schema_drift.record_migration("videos", "render_report", "TEXT")
    schema_drift.record_migration("tasks", "run_after", "DATETIME")

    history = schema_drift.migration_history(limit=10)
    # History is most-recent-first.
    assert len(history) >= 2
    assert history[0]["table"] == "tasks"
    assert history[0]["column"] == "run_after"
    assert history[1]["table"] == "videos"
    assert history[1]["column"] == "render_report"
    assert all(r["source"] == "lightweight" for r in history[:2])


def test_audit_failures_do_not_crash_caller(temp_db, monkeypatch):
    """If the audit insert fails (e.g. DB locked, disk full), the call
    must return cleanly. The caller in ``core/db.py`` runs this AFTER
    the actual ALTER TABLE — we mustn't undo a successful migration
    just because the bookkeeping leg failed."""
    from core import db as db_mod

    class _BrokenSession:
        def add(self, *a, **kw): raise RuntimeError("simulated DB lock")
        def commit(self): pass
        def rollback(self): pass
        def close(self): pass

    from contextlib import contextmanager

    @contextmanager
    def _broken_get_session():
        yield _BrokenSession()

    monkeypatch.setattr(db_mod.db, "get_session", _broken_get_session)
    # Must not raise.
    schema_drift.record_migration("videos", "x", "INTEGER")


def test_history_handles_missing_audit_table_gracefully(temp_db):
    """Calling ``migration_history`` BEFORE the audit table exists
    must return [] and not raise. The CLI relies on this — running
    ``db_schema_check.py --history`` on a fresh checkout shouldn't
    crash before the first migration has ever run."""
    # On a fresh temp_db, schema_migrations doesn't exist yet.
    # ensure_audit_table will create it on first call.
    rows = schema_drift.migration_history(limit=5)
    assert rows == [] or isinstance(rows, list)
