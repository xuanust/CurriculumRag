"""问答接口的 Pydantic 模型。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ChatQueryRequest(BaseModel):
    session_key: str | None = None
    question: str = Field(min_length=1)
    grade: int | None = None
    options: dict[str, Any] = Field(default_factory=dict)


class SessionCreateRequest(BaseModel):
    grade: int | None = None
    client_label: str | None = None


class Citation(BaseModel):
    index: int
    doc_code: str
    doc_title: str = ""
    grade: int
    chunk_type: str = ""
    page_no: int = 1
    path: str = ""
    table_no: str | None = None
    row_no: int | None = None
    snippet: str = ""
    is_subtotal: bool = False
