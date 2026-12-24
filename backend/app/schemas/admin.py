"""Admin, document, table-editor, baseline, and index schemas (v1.2 §5.3.4–5.3.9)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class DocumentSummary(BaseModel):
    id: int
    doc_code: str
    title: str
    major: str
    grade: int
    effective_from_ym: str | None = None
    doc_type: str
    version_tag: str
    effective_year: int | None = None
    revision_status: str
    parse_status: str
    parse_version: int
    is_answerable: int
    page_count: int | None = None
    char_count: int | None = None
    uploaded_at: str
    parsed_at: str | None = None
    issues_unresolved: int = 0


class DocumentUploadResponse(BaseModel):
    doc_id: int
    doc_code: str
    parse_status: str
    duplicate_of: str | None = None
    message: str


class ParseTriggerResponse(BaseModel):
    task_id: str
    doc_id: int
    parse_version: int
    status: str


class TaskStatusResponse(BaseModel):
    task_id: str
    status: Literal["running", "succeeded", "failed"]
    progress: float = 0.0
    result: dict[str, Any] | None = None
    error: str | None = None


class TableHeaderCol(BaseModel):
    col: int
    name: str
    span: int = 1


class TableRowEdit(BaseModel):
    row_no: int
    page: int | None = None
    is_subtotal: bool = False
    module_code: str | None = None
    cells: dict[str, Any]
    inherited_fields: list[str] = Field(default_factory=list)
    subtotal_note: str | None = None


class TableBlockEditRequest(BaseModel):
    header: list[TableHeaderCol]
    rows: list[TableRowEdit]
    footnotes: list[str] = Field(default_factory=list)
    resolve_issue_ids: list[int] = Field(default_factory=list)


class TableBlockEditResponse(BaseModel):
    block_id: int
    rechunked: int
    reembedded: int
    skipped_cached: int
    parse_version: int


class IndexRebuildRequest(BaseModel):
    doc_codes: list[str] = Field(default_factory=list)
    force: bool = False


class IndexRebuildResponse(BaseModel):
    task_id: str | None = None
    status: str
    corpus_hash: str


class BaselineInput(BaseModel):
    major: str = "软件工程"
    grade: int
    module_code: str = Field(..., min_length=1)
    module_name: str = Field(..., min_length=1)
    required_credit: float = Field(..., gt=0, allow_inf_nan=False)
    source_doc_code: str = Field(..., min_length=1)
    source_page: int | None = None
    source_row_no: int | None = None
    evidence_text: str = Field(..., min_length=1)
    status: Literal["draft", "confirmed", "deprecated"] = "draft"
    confirmed_by: str | None = None
    note: str | None = None


class BaselineItem(BaselineInput):
    id: int
    confirmed_at: str | None = None
    created_at: str
    updated_at: str


class BaselineImportRequest(BaseModel):
    items: list[BaselineInput]
