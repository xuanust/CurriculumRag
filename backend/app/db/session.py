"""SQLite engine, PRAGMA hooks, and session management."""
from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.db.models import Base


def _apply_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
    """Enforce SQLite foreign keys, WAL journal mode, and busy timeout on every connection."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys = ON;")
    cursor.execute("PRAGMA journal_mode = WAL;")
    cursor.execute("PRAGMA busy_timeout = 5000;")
    cursor.close()


def create_sqlite_engine(db_path: Path | str) -> Engine:
    """Create a SQLAlchemy engine for SQLite with required PRAGMA hooks."""
    path_str = str(db_path)
    if path_str != ":memory:":
        p = Path(path_str)
        p.parent.mkdir(parents=True, exist_ok=True)
        url = f"sqlite:///{p.as_posix()}"
    else:
        url = "sqlite:///:memory:"

    engine = create_engine(
        url,
        connect_args={"check_same_thread": False},
        future=True,
    )
    event.listen(engine, "connect", _apply_sqlite_pragmas)
    return engine


def init_db(engine: Engine) -> None:
    """Create all 14 tables and indexes if they do not exist."""
    Base.metadata.create_all(bind=engine)


_ENGINE: Engine | None = None
_SESSION_FACTORY: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    """Return process-wide SQLite engine."""
    global _ENGINE
    if _ENGINE is None:
        settings = get_settings()
        _ENGINE = create_sqlite_engine(settings.db_file)
        init_db(_ENGINE)
    return _ENGINE


def reset_engine(db_path: Path | str | None = None) -> Engine:
    """Reset engine and session factory (used in tests or DB reload)."""
    global _ENGINE, _SESSION_FACTORY
    if _ENGINE is not None:
        _ENGINE.dispose()
    target = db_path if db_path is not None else get_settings().db_file
    _ENGINE = create_sqlite_engine(target)
    init_db(_ENGINE)
    _SESSION_FACTORY = sessionmaker(bind=_ENGINE, autoflush=False, expire_on_commit=False)
    return _ENGINE


def get_session_factory() -> sessionmaker[Session]:
    """Return process-wide sessionmaker."""
    global _SESSION_FACTORY
    if _SESSION_FACTORY is None:
        _SESSION_FACTORY = sessionmaker(
            bind=get_engine(), autoflush=False, expire_on_commit=False
        )
    return _SESSION_FACTORY


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a SQLAlchemy Session."""
    factory = get_session_factory()
    db = factory()
    try:
        yield db
    finally:
        db.close()
