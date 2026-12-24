"""SQLite engine, PRAGMA hooks, and session management."""
from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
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


def _run_sqlite_migrations(engine: Engine) -> None:
    """Idempotent in-place SQLite schema upgrades preserving existing data."""
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS idx_messages_session_id ON messages (session_id, id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS idx_issues_doc_resolved ON parse_issues (document_id, resolved)"
        ))
        for table_name, index_name in (
            ("sessions", "idx_sessions_user"),
            ("student_transcript", "idx_transcript_user"),
        ):
            cols = {
                row[1]
                for row in conn.execute(text(f"PRAGMA table_info({table_name})")).fetchall()
            }
            if cols and "user_id" not in cols:
                conn.execute(
                    text(
                        f"ALTER TABLE {table_name} "
                        "ADD COLUMN user_id INTEGER REFERENCES users(id) ON DELETE SET NULL"
                    )
                )
            if cols:
                conn.execute(
                    text(
                        f"CREATE INDEX IF NOT EXISTS {index_name} "
                        f"ON {table_name} (user_id)"
                    )
                )

        audit_sql = conn.execute(
            text(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='audit_log'"
            )
        ).scalar()
        if audit_sql and "auth_register" not in audit_sql:
            conn.execute(
                text(
                    """
                    CREATE TABLE audit_log_new (
                        id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
                        ts TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        session_id INTEGER,
                        message_id INTEGER,
                        payload_json TEXT,
                        duration_ms INTEGER,
                        CONSTRAINT ck_audit_event_type CHECK (
                            event_type IN (
                                'refusal','citation','assertion_check','gate1_block',
                                'parse_fail','api_error','degrade','manual_fix',
                                'auth_register','auth_login_success','auth_login_fail',
                                'auth_password_change','auth_key_rotate','auth_user_manage'
                            )
                        )
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    INSERT INTO audit_log_new
                        (id, ts, event_type, session_id, message_id, payload_json, duration_ms)
                    SELECT
                        id, ts, event_type, session_id, message_id, payload_json, duration_ms
                    FROM audit_log
                    """
                )
            )
            conn.execute(text("DROP TABLE audit_log"))
            conn.execute(text("ALTER TABLE audit_log_new RENAME TO audit_log"))
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_audit_ts "
                    "ON audit_log (ts, event_type)"
                )
            )


def init_db(engine: Engine) -> None:
    """Create all tables/indexes and run idempotent in-place SQLite migrations."""
    Base.metadata.create_all(bind=engine)
    _run_sqlite_migrations(engine)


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
