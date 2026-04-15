from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from src.db.models import Base

logger = logging.getLogger(__name__)

_engine = None
_SessionFactory: sessionmaker | None = None

DEFAULT_DB_PATH = "jobagent.db"


def init_db(db_path: str = DEFAULT_DB_PATH) -> None:
    """Create the SQLite engine, bind a session factory, and create all tables."""
    global _engine, _SessionFactory

    db_url = f"sqlite:///{db_path}"
    _engine = create_engine(db_url, echo=False)
    _SessionFactory = sessionmaker(bind=_engine)

    Base.metadata.create_all(_engine)
    _ensure_users_profile_columns(_engine)
    _ensure_jobs_columns(_engine)
    logger.info("Database initialized: %s", Path(db_path).resolve())


def _ensure_users_profile_columns(engine) -> None:
    """Lightweight forward-only migrations for new users profile fields."""
    with engine.begin() as conn:
        rows = conn.execute(text("PRAGMA table_info(users)")).fetchall()
        columns = {row[1] for row in rows}
        if "gender" not in columns:
            conn.execute(text("ALTER TABLE users ADD COLUMN gender VARCHAR DEFAULT ''"))
        if "ethnicity" not in columns:
            conn.execute(text("ALTER TABLE users ADD COLUMN ethnicity VARCHAR DEFAULT ''"))


def _ensure_jobs_columns(engine) -> None:
    """Forward-only migrations for new jobs table columns."""
    with engine.begin() as conn:
        rows = conn.execute(text("PRAGMA table_info(jobs)")).fetchall()
        columns = {row[1] for row in rows}
        if "posted_at" not in columns:
            conn.execute(text("ALTER TABLE jobs ADD COLUMN posted_at DATETIME"))


def get_session() -> Session:
    """Return a new SQLAlchemy session. Caller is responsible for closing it."""
    if _SessionFactory is None:
        raise RuntimeError("Database not initialized — call init_db() first")
    return _SessionFactory()


@contextmanager
def session_scope():
    """Context manager that yields a session and handles commit/rollback/close.

    Usage:
        with session_scope() as session:
            repo = JobRepository(session)
            repo.create(...)
    """
    session = get_session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
