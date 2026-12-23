"""SQLAlchemy 2.0 ORM models for all 14 tables (v1.2 §3.5.3 + multi-major & enrollment_ym)."""
from __future__ import annotations

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Float,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(
            "doc_type IN ('plan','syllabus','baseline','transcript')",
            name="ck_documents_doc_type",
        ),
        CheckConstraint(
            "revision_status IN ('draft','final','superseded')",
            name="ck_documents_revision_status",
        ),
        CheckConstraint(
            "parse_status IN ('uploaded','parsing','parsed','needs_fix','online','failed')",
            name="ck_documents_parse_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    doc_code: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    major: Mapped[str] = mapped_column(Text, nullable=False, default="软件工程")
    grade: Mapped[int] = mapped_column(Integer, nullable=False)
    effective_from_ym: Mapped[str | None] = mapped_column(Text, nullable=True)
    doc_type: Mapped[str] = mapped_column(Text, nullable=False)
    version_tag: Mapped[str] = mapped_column(Text, nullable=False, default="v1")
    effective_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    revision_status: Mapped[str] = mapped_column(Text, nullable=False, default="final")
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    file_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    char_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    parse_status: Mapped[str] = mapped_column(Text, nullable=False, default="uploaded")
    parse_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    parser_profile: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_answerable: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    uploaded_at: Mapped[str] = mapped_column(Text, nullable=False)
    parsed_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    blocks: Mapped[list["Block"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )
    chunks: Mapped[list["Chunk"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )
    issues: Mapped[list["ParseIssue"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )


class Block(Base):
    __tablename__ = "blocks"
    __table_args__ = (
        CheckConstraint(
            "block_type IN ('section','table','clause_group')",
            name="ck_blocks_type",
        ),
        Index("idx_blocks_doc", "document_id", "order_index"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    block_type: Mapped[str] = mapped_column(Text, nullable=False)
    block_no: Mapped[str | None] = mapped_column(Text, nullable=True)
    heading: Mapped[str | None] = mapped_column(Text, nullable=True)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    depth: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    page_start: Mapped[int] = mapped_column(Integer, nullable=False)
    page_end: Mapped[int] = mapped_column(Integer, nullable=False)
    order_index: Mapped[int] = mapped_column(Integer, nullable=False)
    text_plain: Mapped[str] = mapped_column(Text, nullable=False)
    structured_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    parent_block_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("blocks.id", ondelete="SET NULL"), nullable=True
    )
    char_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    char_end: Mapped[int | None] = mapped_column(Integer, nullable=True)

    document: Mapped["Document"] = relationship(back_populates="blocks")
    chunks: Mapped[list["Chunk"]] = relationship(
        back_populates="block", cascade="all, delete-orphan"
    )


class Chunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (
        CheckConstraint(
            "chunk_type IN ('clause','table_row','table_note','table_header','prose')",
            name="ck_chunks_type",
        ),
        CheckConstraint(
            "embed_status IN ('pending','done','failed')",
            name="ck_chunks_embed_status",
        ),
        Index("idx_chunks_block", "block_id", "seq_in_block"),
        Index("idx_chunks_filter", "major", "grade", "doc_code", "chunk_type"),
        Index("idx_chunks_course", "major", "grade", "course_code"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    block_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("blocks.id", ondelete="CASCADE"), nullable=False
    )
    document_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    chunk_type: Mapped[str] = mapped_column(Text, nullable=False)
    seq_in_block: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    structured_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    major: Mapped[str] = mapped_column(Text, nullable=False, default="软件工程")
    grade: Mapped[int] = mapped_column(Integer, nullable=False)
    doc_code: Mapped[str] = mapped_column(Text, nullable=False)
    page_no: Mapped[int] = mapped_column(Integer, nullable=False)
    row_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    table_no: Mapped[str | None] = mapped_column(Text, nullable=True)
    course_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    module_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_len: Mapped[int | None] = mapped_column(Integer, nullable=True)
    has_inherited: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_subtotal: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    embed_status: Mapped[str] = mapped_column(Text, nullable=False, default="pending")
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    embedding_dim: Mapped[int | None] = mapped_column(Integer, nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    chunk_hash: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)

    block: Mapped["Block"] = relationship(back_populates="chunks")
    document: Mapped["Document"] = relationship(back_populates="chunks")


class ParseIssue(Base):
    __tablename__ = "parse_issues"
    __table_args__ = (
        CheckConstraint(
            "severity IN ('low','medium','high')",
            name="ck_parse_issues_severity",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    block_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("blocks.id", ondelete="SET NULL"), nullable=True
    )
    page_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    table_no: Mapped[str | None] = mapped_column(Text, nullable=True)
    issue_type: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(Text, nullable=False, default="medium")
    raw_snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)

    document: Mapped["Document"] = relationship(back_populates="issues")


class Module(Base):
    __tablename__ = "modules"
    __table_args__ = (
        UniqueConstraint("module_code", "major", "grade", name="uq_modules_code_mg"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    module_code: Mapped[str] = mapped_column(Text, nullable=False)
    module_name: Mapped[str] = mapped_column(Text, nullable=False)
    major: Mapped[str] = mapped_column(Text, nullable=False, default="软件工程")
    grade: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_required: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class CurriculumBaseline(Base):
    __tablename__ = "curriculum_baseline"
    __table_args__ = (
        CheckConstraint("required_credit > 0", name="ck_baseline_credit_pos"),
        CheckConstraint(
            "length(trim(evidence_text)) > 0", name="ck_baseline_evidence_nonempty"
        ),
        CheckConstraint(
            "status IN ('draft','confirmed','deprecated')",
            name="ck_baseline_status",
        ),
        UniqueConstraint("major", "grade", "module_code", name="uq_baseline_mgm"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    major: Mapped[str] = mapped_column(Text, nullable=False, default="软件工程")
    grade: Mapped[int] = mapped_column(Integer, nullable=False)
    module_code: Mapped[str] = mapped_column(Text, nullable=False)
    module_name: Mapped[str] = mapped_column(Text, nullable=False)
    required_credit: Mapped[float] = mapped_column(Float, nullable=False)
    source_doc_code: Mapped[str] = mapped_column(Text, nullable=False)
    source_page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_row_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    evidence_text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="draft")
    confirmed_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    confirmed_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)


class Course(Base):
    __tablename__ = "courses"
    __table_args__ = (
        UniqueConstraint("course_code", "major", "grade", name="uq_courses_cmg"),
        Index("idx_courses_lookup", "major", "grade", "course_code"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    course_code: Mapped[str] = mapped_column(Text, nullable=False)
    course_name_std: Mapped[str] = mapped_column(Text, nullable=False)
    credit: Mapped[float | None] = mapped_column(Float, nullable=True)
    hours_lecture: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hours_lab: Mapped[int | None] = mapped_column(Integer, nullable=True)
    course_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    module_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    open_semester: Mapped[str | None] = mapped_column(Text, nullable=True)
    prerequisites: Mapped[str | None] = mapped_column(Text, nullable=True)
    major: Mapped[str] = mapped_column(Text, nullable=False, default="软件工程")
    grade: Mapped[int] = mapped_column(Integer, nullable=False)
    document_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    source_chunk_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("chunks.id", ondelete="SET NULL"), nullable=True
    )

    aliases: Mapped[list["CourseAlias"]] = relationship(
        back_populates="course", cascade="all, delete-orphan"
    )


class CourseAlias(Base):
    __tablename__ = "course_aliases"
    __table_args__ = (
        CheckConstraint(
            "alias_type IN ('abbr','old_name','full_name','english','typo','colloquial')",
            name="ck_course_aliases_type",
        ),
        UniqueConstraint("alias", "course_id", name="uq_alias_course"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    course_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    alias: Mapped[str] = mapped_column(Text, nullable=False)
    alias_type: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.9)
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)

    course: Mapped["Course"] = relationship(back_populates="aliases")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "role IN ('user','admin','super_admin')",
            name="ck_users_role",
        ),
        CheckConstraint("is_active IN (0,1)", name="ck_users_is_active"),
        Index("idx_users_role", "role"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    display_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False, default="user")
    default_major: Mapped[str | None] = mapped_column(Text, nullable=True)
    default_enrollment_ym: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    token_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    failed_login_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_login_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)


class SystemSecret(Base):
    __tablename__ = "system_secrets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    secret_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    encrypted_value: Mapped[str] = mapped_column(Text, nullable=False)
    value_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)


class StudentTranscript(Base):
    __tablename__ = "student_transcript"
    __table_args__ = (
        CheckConstraint(
            "match_status IN ('matched','ambiguous','unmatched','manual')",
            name="ck_transcript_match_status",
        ),
        Index("idx_transcript_student", "student_hash", "major", "grade"),
        Index("idx_transcript_user", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    student_hash: Mapped[str] = mapped_column(Text, nullable=False)
    major: Mapped[str] = mapped_column(Text, nullable=False, default="软件工程")
    grade: Mapped[int | None] = mapped_column(Integer, nullable=True)
    course_code_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    course_name_raw: Mapped[str] = mapped_column(Text, nullable=False)
    course_code_norm: Mapped[str | None] = mapped_column(Text, nullable=True)
    course_name_norm: Mapped[str | None] = mapped_column(Text, nullable=True)
    department: Mapped[str | None] = mapped_column(Text, nullable=True)
    credit: Mapped[float] = mapped_column(Float, nullable=False)
    hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    score_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    score_num: Mapped[float | None] = mapped_column(Float, nullable=True)
    grade_point: Mapped[float | None] = mapped_column(Float, nullable=True)
    score_flag: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_passed: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    semester: Mapped[str | None] = mapped_column(Text, nullable=True)
    retake_semester: Mapped[str | None] = mapped_column(Text, nullable=True)
    exam_method: Mapped[str | None] = mapped_column(Text, nullable=True)
    exam_nature: Mapped[str | None] = mapped_column(Text, nullable=True)
    course_attr_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    course_nature_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    gen_ed_category: Mapped[str | None] = mapped_column(Text, nullable=True)
    module_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    match_method: Mapped[str | None] = mapped_column(Text, nullable=True)
    match_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    match_status: Mapped[str] = mapped_column(Text, nullable=False, default="matched")
    source: Mapped[str] = mapped_column(Text, nullable=False, default="paste")
    imported_at: Mapped[str] = mapped_column(Text, nullable=False)


class Session(Base):
    __tablename__ = "sessions"
    __table_args__ = (Index("idx_sessions_user", "user_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    major: Mapped[str] = mapped_column(Text, nullable=False, default="软件工程")
    enrollment_ym: Mapped[str | None] = mapped_column(Text, nullable=True)
    grade: Mapped[int | None] = mapped_column(Integer, nullable=True)
    client_label: Mapped[str | None] = mapped_column(Text, nullable=True)
    turn_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    last_active_at: Mapped[str] = mapped_column(Text, nullable=False)

    messages: Mapped[list["Message"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint(
            "role IN ('user','assistant','system')", name="ck_messages_role"
        ),
        CheckConstraint(
            "status IN ('answered','degraded','refused','error')",
            name="ck_messages_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    rewritten_query: Mapped[str | None] = mapped_column(Text, nullable=True)
    intent: Mapped[str | None] = mapped_column(Text, nullable=True)
    citations_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    verify_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="answered")
    refusal_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_in: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_out: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)

    session: Mapped["Session"] = relationship(back_populates="messages")


class EvalCase(Base):
    __tablename__ = "eval_cases"
    __table_args__ = (
        CheckConstraint(
            "question_type IN ('direct','multihop','credit','out_of_scope')",
            name="ck_eval_cases_qtype",
        ),
        CheckConstraint(
            "label_status IN ('model_draft','human_verified','disputed','rejected')",
            name="ck_eval_cases_label_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_uid: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    question_type: Mapped[str] = mapped_column(Text, nullable=False)
    major: Mapped[str] = mapped_column(Text, nullable=False, default="软件工程")
    grade: Mapped[int | None] = mapped_column(Integer, nullable=True)
    standard_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    gold_chunk_ids: Mapped[str | None] = mapped_column(Text, nullable=True)
    gold_spans_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    key_elements: Mapped[str | None] = mapped_column(Text, nullable=True)
    label_status: Mapped[str] = mapped_column(Text, nullable=False, default="model_draft")
    labeled_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    verified_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


class EvalRun(Base):
    __tablename__ = "eval_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_code: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    config_json: Mapped[str] = mapped_column(Text, nullable=False)
    corpus_hash: Mapped[str] = mapped_column(Text, nullable=False)
    case_count: Mapped[int] = mapped_column(Integer, nullable=False)
    metrics_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    per_type_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[str] = mapped_column(Text, nullable=False)
    finished_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    operator: Mapped[str | None] = mapped_column(Text, nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('refusal','citation','assertion_check','gate1_block',"
            "'parse_fail','api_error','degrade','manual_fix',"
            "'auth_register','auth_login_success','auth_login_fail',"
            "'auth_password_change','auth_key_rotate','auth_user_manage')",
            name="ck_audit_event_type",
        ),
        Index("idx_audit_ts", "ts", "event_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[str] = mapped_column(Text, nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    session_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
