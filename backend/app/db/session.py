"""SQLite 引擎创建、PRAGMA 钩子、幂等在线迁移与 FastAPI 会话依赖。

职责：
- 为每个 SQLite 连接强制开启外键约束、WAL 并发日志模式及 5s busy_timeout；
- 在 `init_db` 中建表并执行向后兼容的幂等迁移（补齐 `user_id` 列及重建 `audit_log` CHECK 约束）；
- 管理进程级引擎与 `sessionmaker` 单例，提供 FastAPI `get_db()` 依赖与测试用 `reset_engine()`。

输入/输出：
- 输入：数据库文件路径或 `:memory:`；
- 输出：SQLAlchemy `Engine`、`sessionmaker` 或按请求周期关闭的 `Session` 生成器。

上下游调用关系：
- 上游：`app.main`、`app.cli` 与所有使用 `Depends(get_db)` 的 API 路由；
- 下游：依赖 `app.core.config.get_settings` 与 `app.db.models.Base`。
"""
from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.db.models import Base


def _apply_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
    """为每条 SQLite 连接开启外键约束、WAL 日志模式与 5 秒写锁等待超时。"""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys = ON;")
    cursor.execute("PRAGMA journal_mode = WAL;")
    cursor.execute("PRAGMA busy_timeout = 5000;")
    cursor.close()


def create_sqlite_engine(db_path: Path | str) -> Engine:
    """创建挂载 PRAGMA 钩子的 SQLite SQLAlchemy 引擎（允许跨线程复用连接给 FastAPI）。"""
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
    """执行幂等原地 SQLite 表结构升级，保留既有业务数据。"""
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

        # SQLite 不支持直接 ALTER CHECK 约束，需通过新建表 + 拷贝 + 替换的方式补齐认证事件类型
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
    """创建全部ORM表结构与索引，并执行幂等原地 SQLite 迁移。"""
    Base.metadata.create_all(bind=engine)
    _run_sqlite_migrations(engine)


_ENGINE: Engine | None = None
_SESSION_FACTORY: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    """获取进程级共享的 SQLite 引擎单例（首次调用时自动初始化建表与迁移）。"""
    global _ENGINE
    if _ENGINE is None:
        settings = get_settings()
        _ENGINE = create_sqlite_engine(settings.db_file)
        init_db(_ENGINE)
    return _ENGINE


def reset_engine(db_path: Path | str | None = None) -> Engine:
    """销毁并重建全局引擎与会话工厂（主要用于测试隔离或切换数据库文件）。"""
    global _ENGINE, _SESSION_FACTORY
    if _ENGINE is not None:
        _ENGINE.dispose()
    target = db_path if db_path is not None else get_settings().db_file
    _ENGINE = create_sqlite_engine(target)
    init_db(_ENGINE)
    _SESSION_FACTORY = sessionmaker(bind=_ENGINE, autoflush=False, expire_on_commit=False)
    return _ENGINE


def get_session_factory() -> sessionmaker[Session]:
    """返回进程级 `sessionmaker` 单例（关闭 expire_on_commit 防止响应序列化时触发额外查询）。"""
    global _SESSION_FACTORY
    if _SESSION_FACTORY is None:
        _SESSION_FACTORY = sessionmaker(
            bind=get_engine(), autoflush=False, expire_on_commit=False
        )
    return _SESSION_FACTORY


def get_db() -> Generator[Session, None, None]:
    """FastAPI 路由依赖：产出请求级 SQLAlchemy `Session` 并在结束后确保关闭。"""
    factory = get_session_factory()
    db = factory()
    try:
        yield db
    finally:
        db.close()
