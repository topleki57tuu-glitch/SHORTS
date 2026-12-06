"""
Database connection and session management for AI Shorts Factory
"""

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker, Session
from contextlib import contextmanager
from config import settings
from core.models import Base
from core.logger import logger


@event.listens_for(Engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    """Optimize SQLite connections to prevent lock errors and boost write speeds"""
    # Verify we are on sqlite before running pragmas
    if type(dbapi_connection).__name__ == "Connection" or "sqlite" in type(dbapi_connection).__module__:
        try:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA temp_store=MEMORY")
            cursor.close()
        except Exception as e:
            logger.warning(f"Failed to set SQLite pragmas: {e}")


class Database:
    """Database connection manager"""
    
    def __init__(self):
        self.engine = create_engine(settings.DATABASE_URL, echo=False)
        self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        
    def create_tables(self):
        """Create all tables in the database"""
        Base.metadata.create_all(bind=self.engine)
        logger.info("Database tables created successfully")
        self._lightweight_migrations()

    def _lightweight_migrations(self):
        """Add new columns to existing tables (SQLite ALTER TABLE)."""
        from sqlalchemy import text
        migrations = [
            ("tasks", "run_after", "DATETIME"),
            # Real analytics columns on Video — added 2026-05.
            ("videos", "views", "INTEGER"),
            ("videos", "likes", "INTEGER"),
            ("videos", "comments_count", "INTEGER"),
            ("videos", "avg_view_pct", "FLOAT"),
            ("videos", "avg_view_duration_s", "FLOAT"),
            ("videos", "subs_gained", "INTEGER"),
            ("videos", "ctr", "FLOAT"),
            ("videos", "impressions", "INTEGER"),
            ("videos", "analytics_fetched_at", "DATETIME"),
            # Per-video render report (JSON blob) — added 2026-05 for
            # post-mortem observability without log-grep.
            ("videos", "render_report", "TEXT"),
        ]
        # Track successful migrations so we can stamp them into the
        # audit table AFTER the engine transaction commits. We can't
        # record from inside the begin() block because the audit
        # session uses its own connection and may try to write to
        # ``schema_migrations`` before the parent transaction commits.
        applied: list[tuple[str, str, str]] = []
        with self.engine.begin() as conn:
            for table, col, ddl in migrations:
                try:
                    cols = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})"))}
                    if col not in cols:
                        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))
                        logger.info(f"DB migration: added {table}.{col}")
                        applied.append((table, col, ddl))
                except Exception as e:
                    logger.warning(f"DB migration {table}.{col} failed: {e}")

        # Audit log — fire-and-forget. Failure here is non-fatal: the
        # ALTER TABLE has already succeeded and persisted; missing the
        # audit row just means the dashboard "schema history" won't
        # show this particular entry.
        if applied:
            try:
                from core.schema_drift import record_migration
                for table, col, ddl in applied:
                    record_migration(table, col, ddl, source="lightweight")
            except Exception as e:
                logger.warning(f"schema audit logging failed ({e})")
    
    def drop_tables(self):
        """Drop all tables from the database"""
        Base.metadata.drop_all(bind=self.engine)
        logger.info("Database tables dropped")
    
    @contextmanager
    def get_session(self) -> Session:
        """
        Context manager for database sessions
        
        Yields:
            Session: SQLAlchemy session
        """
        session = self.SessionLocal()
        try:
            yield session
            session.commit()
        except Exception as e:
            session.rollback()
            logger.error(f"Database session error: {e}")
            raise
        finally:
            session.close()


# Global database instance
db = Database()


def init_db():
    """Initialize database with tables"""
    db.create_tables()
