"""数据库：SQLAlchemy 引擎、会话与模型。"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Text,
    create_engine,
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

from app.core.config import get_settings

Base = declarative_base()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Document(Base):
    __tablename__ = "documents"

    id = Column(Integer, primary_key=True, autoincrement=True)
    doc_code = Column(Text, nullable=False, unique=True)
    title = Column(Text, nullable=False)
    major = Column(Text, nullable=False)
    grade = Column(Integer, nullable=False)
    doc_type = Column(Text, nullable=False)  # plan/syllabus/baseline/transcript
    version_tag = Column(Text, nullable=False, default="v1")
    revision_status = Column(Text, nullable=False, default="final")
    file_path = Column(Text, nullable=False)
    file_sha256 = Column(Text, nullable=False, default="")
    page_count = Column(Integer)
    char_count = Column(Integer)
    parse_status = Column(Text, nullable=False, default="uploaded")
    is_answerable = Column(Integer, nullable=False, default=1)
    uploaded_at = Column(Text, nullable=False, default=_now)
    parsed_at = Column(Text)

    blocks = relationship("Block", back_populates="document", cascade="all, delete-orphan")


class Block(Base):
    __tablename__ = "blocks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False)
    block_type = Column(Text, nullable=False)  # section/table/clause_group
    block_no = Column(Text)
    heading = Column(Text)
    path = Column(Text, nullable=False, default="")
    depth = Column(Integer, nullable=False, default=1)
    page_start = Column(Integer, nullable=False, default=1)
    page_end = Column(Integer, nullable=False, default=1)
    order_index = Column(Integer, nullable=False, default=0)
    text_plain = Column(Text, nullable=False, default="")
    structured_json = Column(Text)
    parent_block_id = Column(Integer, ForeignKey("blocks.id", ondelete="SET NULL"))

    document = relationship("Document", back_populates="blocks")
    chunks = relationship("Chunk", back_populates="block", cascade="all, delete-orphan")


class Chunk(Base):
    __tablename__ = "chunks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    block_id = Column(Integer, ForeignKey("blocks.id", ondelete="CASCADE"), nullable=False)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False)
    chunk_type = Column(Text, nullable=False)  # clause/table_row/table_note/table_header/prose
    seq_in_block = Column(Integer, nullable=False, default=0)
    text = Column(Text, nullable=False)
    structured_json = Column(Text)
    grade = Column(Integer, nullable=False)
    doc_code = Column(Text, nullable=False)
    page_no = Column(Integer, nullable=False, default=1)
    row_no = Column(Integer)
    table_no = Column(Text)
    course_code = Column(Text)
    module_code = Column(Text)
    is_subtotal = Column(Integer, nullable=False, default=0)
    has_inherited = Column(Integer, nullable=False, default=0)
    chunk_hash = Column(Text, nullable=False, default="")
    created_at = Column(Text, nullable=False, default=_now)

    block = relationship("Block", back_populates="chunks")


class Session(Base):
    __tablename__ = "sessions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_key = Column(Text, nullable=False, unique=True)
    grade = Column(Integer)
    turn_count = Column(Integer, nullable=False, default=0)
    created_at = Column(Text, nullable=False, default=_now)
    last_active_at = Column(Text, nullable=False, default=_now)

    messages = relationship("Message", back_populates="session", cascade="all, delete-orphan")


class Message(Base):
    __tablename__ = "messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False)
    role = Column(Text, nullable=False)
    content = Column(Text, nullable=False)
    rewritten_query = Column(Text)
    intent = Column(Text)
    citations_json = Column(Text)
    status = Column(Text, nullable=False, default="answered")
    refusal_code = Column(Text)
    created_at = Column(Text, nullable=False, default=_now)

    session = relationship("Session", back_populates="messages")


class AuditLog(Base):
    __tablename__ = "audit_log"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ts = Column(Text, nullable=False, default=_now)
    event_type = Column(Text, nullable=False)
    session_id = Column(Integer)
    message_id = Column(Integer)
    payload_json = Column(Text)


_engine = None
_SessionLocal = None


def init_engine(db_path: str | None = None):
    global _engine, _SessionLocal
    path = db_path or get_settings().db_path
    from pathlib import Path

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    _engine = create_engine(
        f"sqlite:///{path}",
        connect_args={"check_same_thread": False},
    )
    _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(_engine)
    return _engine


def get_session():
    if _SessionLocal is None:
        init_engine()
    return _SessionLocal()
