"""Schema-drift detector — the pragmatic alternative to Alembic.

Why not Alembic? For a single-machine SQLite deployment where every
historical migration has been a simple ``ADD COLUMN``, Alembic's
versioning ceremony costs more than it saves. What we actually need is:

  1. **Detection** — flag any column declared in ``core/models.py`` that
     doesn't yet exist in the live DB. ``core/db.py`` already does
     compensatory ``ALTER TABLE`` on startup, but it relies on a hand-
     maintained whitelist (``_lightweight_migrations``). When a developer
     adds a model field and forgets to update that whitelist, the field
     reads ``None`` from every row forever and nobody notices.
  2. **Auditability** — every successful auto-migration writes a row to
     a ``schema_migrations`` table so a human can answer "when did
     column X get added?" without ``git log``-ing.
  3. **Daily check integration** — exposes a ``check_drift()`` that
     returns ``(ok, report)`` so ``scripts/system_check.py`` can show
     drift as a first-class status alongside heartbeat / disk / licenses.

This module is read-only (apart from writing to its own
``schema_migrations`` audit table). It NEVER alters production tables —
those alterations remain owned by ``core.db._lightweight_migrations``.
This separation is deliberate: drift detection must be safe to run
from any process at any time (e.g. health-check during a render).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable

from sqlalchemy import Column, DateTime, Integer, String, Text, inspect, text
from sqlalchemy.orm import declarative_base

from core.db import db
from core.logger import logger
from core.models import Base as ModelsBase


# Separate Base so our audit table is independent of the production
# models — adding/removing it never affects pipeline schema.
_AuditBase = declarative_base()


class SchemaMigration(_AuditBase):
    """One row per auto-migration that ran. Append-only audit log."""
    __tablename__ = "schema_migrations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    table_name = Column(String(64), nullable=False)
    column_name = Column(String(64), nullable=False)
    ddl = Column(Text, nullable=False)
    applied_at = Column(DateTime, nullable=False,
                        default=lambda: datetime.now(timezone.utc))
    source = Column(String(32), nullable=False, default="lightweight")


def ensure_audit_table() -> None:
    """Create ``schema_migrations`` if absent. Idempotent."""
    _AuditBase.metadata.create_all(bind=db.engine,
                                   tables=[SchemaMigration.__table__])


def _live_columns(table_name: str) -> set[str]:
    """Return the set of column names currently present in the live DB.

    Returns empty set if the table doesn't exist yet — caller treats
    that as a "create_all hasn't run" signal, not as drift.
    """
    insp = inspect(db.engine)
    if table_name not in insp.get_table_names():
        return set()
    return {col["name"] for col in insp.get_columns(table_name)}


def _model_columns(model_cls) -> set[str]:
    """Column names declared in a SQLAlchemy model class."""
    return {col.name for col in model_cls.__table__.columns}


def _iter_models() -> Iterable[Any]:
    """All concrete tables registered under the production ``Base``.

    We skip the audit table — it lives under a separate base, but if a
    future refactor moves it under the same Base we don't want false
    "drift" alarms on our own bookkeeping.
    """
    for table in ModelsBase.metadata.sorted_tables:
        yield table


def check_drift() -> dict[str, Any]:
    """Return a structured drift report. Safe to call anytime.

    Result shape:
        {
            "ok": bool,
            "missing_columns": [(table, column), ...],
            "missing_tables": [table, ...],
            "extra_columns": [(table, column), ...],
        }

    * ``missing_columns`` = declared in models, NOT in live DB. This
      is the dangerous case — silently null-reads in prod.
    * ``missing_tables`` = whole table not in DB. Means ``create_all``
      was never run, not drift per se.
    * ``extra_columns`` = exists in live DB but no model field. Usually
      a leftover from a removed feature — informational, not blocking.
    """
    insp = inspect(db.engine)
    live_tables = set(insp.get_table_names())

    missing_cols: list[tuple[str, str]] = []
    missing_tables: list[str] = []
    extra_cols: list[tuple[str, str]] = []

    for table in _iter_models():
        if table.name not in live_tables:
            missing_tables.append(table.name)
            continue
        live = _live_columns(table.name)
        declared = {col.name for col in table.columns}
        for col in sorted(declared - live):
            missing_cols.append((table.name, col))
        for col in sorted(live - declared):
            # Skip SQLite's hidden rowid and any internal alembic-style
            # tables a previous migration system may have left behind.
            if col.startswith("sqlite_"):
                continue
            extra_cols.append((table.name, col))

    return {
        "ok": not missing_cols and not missing_tables,
        "missing_columns": missing_cols,
        "missing_tables": missing_tables,
        "extra_columns": extra_cols,
    }


def record_migration(table_name: str, column_name: str, ddl: str,
                     *, source: str = "lightweight") -> None:
    """Append a row to ``schema_migrations``. Best-effort: a failure
    here must never block the actual migration (which already
    succeeded — we'd just lose audit trail for one entry)."""
    try:
        ensure_audit_table()
        with db.get_session() as session:
            session.add(SchemaMigration(
                table_name=table_name,
                column_name=column_name,
                ddl=ddl,
                source=source,
            ))
    except Exception as e:
        logger.warning(f"schema_drift: audit row insert failed ({e})")


def migration_history(limit: int = 50) -> list[dict[str, Any]]:
    """Most recent N audit rows. Used by the dashboard and the
    ``scripts/db_schema_check.py`` CLI."""
    try:
        ensure_audit_table()
        with db.get_session() as session:
            rows = (session.query(SchemaMigration)
                    .order_by(SchemaMigration.id.desc())
                    .limit(limit).all())
            return [{
                "id": r.id,
                "table": r.table_name,
                "column": r.column_name,
                "ddl": r.ddl,
                "applied_at": r.applied_at.isoformat() if r.applied_at else "",
                "source": r.source,
            } for r in rows]
    except Exception as e:
        logger.warning(f"schema_drift: history read failed ({e})")
        return []
