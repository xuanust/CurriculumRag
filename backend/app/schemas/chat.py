"""Chat and session schemas (v1.2 §5.3.1–5.3.3)."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator


class CreateSessionRequest(BaseModel):
    major: str = "软件工程"
    enrollment_ym: str | None = Field(
        default=None, description="学生入学年月 YYYY-MM，如 2023-09"
    )
    grade: int | None = Field(default=None, description="可选显式指定方案年份")
    client_label: str | None = None

    @field_validator("enrollment_ym")
    @classmethod
    def _validate_ym(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        parts = v.strip().split("-")
        if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
            raise ValueError("enrollment_ym 必须为 YYYY-MM 格式")
        m = int(parts[1])
        if not 1 <= m <= 12:
            raise ValueError("enrollment_ym 月份必须在 01–12 之间")
        return f"{int(parts[0]):04d}-{m:02d}"


class VersionRuleItem(BaseModel):
    grade: int
    effective_from_ym: str | None = None
    doc_code: str
    title: str


class CreateSessionResponse(BaseModel):
    session_key: str
    major: str
    enrollment_ym: str | None = None
    grade: int | None = None
    available_grades: list[int]
    version_rules: list[VersionRuleItem] = Field(default_factory=list)
    created_at: str


class ChatQueryOptions(BaseModel):
    top_k: int = Field(default=30, ge=1, le=100)
    include_evidence_only: bool = False
    debug: bool = False
    student_hash: str | None = None


class ChatQueryRequest(BaseModel):
    session_key: str | None = None
    question: str = Field(..., min_length=1, max_length=2000, pattern=r"\S")
    major: str | None = None
    enrollment_ym: str | None = None
    grade: int | None = None
    options: ChatQueryOptions = Field(default_factory=ChatQueryOptions)


class MessageItem(BaseModel):
    id: int
    role: str
    content: str
    rewritten_query: str | None = None
    intent: str | None = None
    status: str
    refusal_code: str | None = None
    citations: list[dict[str, Any]] = Field(default_factory=list)
    verify: dict[str, Any] | None = None
    latency_ms: int | None = None
    created_at: str


class SessionListItem(BaseModel):
    session_key: str
    major: str
    enrollment_ym: str | None = None
    grade: int | None = None
    title: str
    turn_count: int
    created_at: str
    last_active_at: str


class SessionDetailResponse(BaseModel):
    session_key: str
    major: str
    enrollment_ym: str | None = None
    grade: int | None = None
    turn_count: int
    messages: list[MessageItem]
