"""Credit aggregation and transcript paste schemas (v1.2 §5.3.10–5.3.11)."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class PasteTranscriptRow(BaseModel):
    seq: int | None = None
    semester: str | None = None
    course_code: str | None = None
    course_name: str
    department: str | None = None
    credit: float
    hours: float | None = None
    score_raw: str | None = None
    score_num: float | None = None
    grade_point: float | None = None
    score_flag: str | None = None
    retake_semester: str | None = None
    exam_method: str | None = None
    exam_nature: str | None = None
    course_attr: str | None = None
    course_nature: str | None = None
    gen_ed_category: str | None = None


class IncompleteRowWarning(BaseModel):
    seq: int | None = None
    course_code: str | None = None
    course_name: str = ""
    reason: str


class ParsePasteRequest(BaseModel):
    html: str | None = None
    text: str = ""
    existing_rows: list[PasteTranscriptRow] = Field(default_factory=list)


class ParsePasteResponse(BaseModel):
    parsed_rows: list[PasteTranscriptRow]
    added_count: int
    dedup_skipped: int
    incomplete_rows: list[IncompleteRowWarning] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class CreditAnalyzeRequest(BaseModel):
    student_hash: str | None = None
    major: str = "软件工程"
    enrollment_ym: str | None = None
    grade: int | None = None
    rows: list[PasteTranscriptRow] = Field(default_factory=list)
    manual_overrides: dict[str, str] = Field(default_factory=dict)


class ModuleCreditItem(BaseModel):
    module_code: str
    module_name: str
    earned_credit: float
    required_credit: float | None = None
    gap: float | None = None
    baseline_status: str
    unresolved_count: int = 0


class ReconciliationReport(BaseModel):
    raw_total_credit: float
    earned_credit: float
    failed_excluded: float
    retake_dedup: float
    unmatched_credit: float
    diff: float
    passed: bool


class CreditAnalyzeResponse(BaseModel):
    student_hash: str
    major: str
    grade: int | None = None
    total_earned: float
    modules: list[ModuleCreditItem]
    baseline_missing: list[str] = Field(default_factory=list)
    ambiguous: list[dict[str, Any]] = Field(default_factory=list)
    unmatched: list[dict[str, Any]] = Field(default_factory=list)
    reconciliation: ReconciliationReport
    warnings: list[str] = Field(default_factory=list)
    disclaimer: str


class LatestCreditResponse(BaseModel):
    has_data: bool
    major: str | None = None
    grade: int | None = None
    rows: list[PasteTranscriptRow] = Field(default_factory=list)
    summary: CreditAnalyzeResponse | None = None


class GapReportResponse(BaseModel):
    module_code: str
    module_name: str
    earned_credit: float
    required_credit: float | None = None
    gap: float | None = None
    baseline_status: str
    missing_courses: list[dict[str, Any]] = Field(default_factory=list)
    note: str
    disclaimer: str
