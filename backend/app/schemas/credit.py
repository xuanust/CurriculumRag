"""学分归集、GPA 汇总与成绩单粘贴解析的 Pydantic 模型（§5.3.10–5.3.11）。

职责：
- 定义成绩单粘贴行、残缺行告警、归集分析请求、对账报告、GPA 汇总、最新快照与模块缺口报告模型。

输入/输出：
- 输入：成绩单粘贴/导入/分析 API 载荷；
- 输出：经类型校验的学分与 GPA 结构化 DTO。

上下游调用关系：
- 上游：`app.api.routes_credit`、`app.modules.credit.*`（parser/aggregator）；
- 下游：依赖 Pydantic `BaseModel`。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class PasteTranscriptRow(BaseModel, allow_inf_nan=False):
    """单条标准化成绩单记录（兼容教务粘贴、Excel 与 CSV 字段）。"""
    seq: int | None = None
    semester: str | None = None
    course_code: str | None = None
    course_name: str = Field(min_length=1, pattern=r"\S")
    department: str | None = None
    credit: float = Field(ge=0)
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
    """粘贴解析时因缺少学分/课程名等字段而跳过或待补全的告警项。"""
    seq: int | None = None
    course_code: str | None = None
    course_name: str = ""
    reason: str


class ParsePasteRequest(BaseModel):
    """成绩单 HTML/纯文本粘贴解析请求（可附带已有行做去重合并）。"""
    html: str | None = None
    text: str = ""
    existing_rows: list[PasteTranscriptRow] = Field(default_factory=list)


class ParsePasteResponse(BaseModel):
    """粘贴解析响应（返回解析行、新增/去重计数与残缺行告警）。"""
    parsed_rows: list[PasteTranscriptRow]
    added_count: int
    dedup_skipped: int
    incomplete_rows: list[IncompleteRowWarning] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class CreditAnalyzeRequest(BaseModel):
    """学分归集分析 JSON 请求体（支持手工覆盖课程归属模块）。"""
    student_hash: str | None = None
    major: str = Field(default="软件工程", pattern=r"\S", max_length=100)
    enrollment_ym: str | None = Field(default=None, pattern=r"^20[0-9]{2}-(0[1-9]|1[0-2])$")
    grade: int | None = Field(default=None, ge=1000, le=9999)
    rows: list[PasteTranscriptRow] = Field(default_factory=list, max_length=10000)
    manual_overrides: dict[str, str] = Field(default_factory=dict)


class ModuleCreditItem(BaseModel):
    """单个培养方案模块的已获学分、要求学分、缺口与基线状态。"""
    module_code: str
    module_name: str
    earned_credit: float
    required_credit: float | None = None
    gap: float | None = None
    baseline_status: str
    unresolved_count: int = 0


class ReconciliationReport(BaseModel):
    """学分归集恒等式对账报告（原始总学分与已获/挂科/重修去重/未匹配之和校验）。"""
    raw_total_credit: float
    earned_credit: float
    failed_excluded: float
    retake_dedup: float
    unmatched_credit: float
    diff: float
    passed: bool


class GpaSummary(BaseModel):
    """加权平均绩点、均分、分学期排名及高低分课程汇总。"""
    weighted_gpa: float | None = None
    weighted_avg_score: float | None = None
    gpa_credits: float = 0.0
    graded_course_count: int = 0
    passed_course_count: int = 0
    failed_course_count: int = 0
    retake_passed_count: int = 0
    by_semester: list[dict[str, Any]] = Field(default_factory=list)
    best_semester: dict[str, Any] | None = None
    worst_semester: dict[str, Any] | None = None
    gpa_credits_note: str = ""
    highest_courses: list[dict[str, Any]] = Field(default_factory=list)
    lowest_passed_courses: list[dict[str, Any]] = Field(default_factory=list)


class CreditAnalyzeResponse(BaseModel):
    """学分归集完整分析响应（含模块进度、GPA、挂科/重修补考、通识明细与免责声明）。"""
    student_hash: str
    major: str
    grade: int | None = None
    total_earned: float
    total_required: float | None = None
    total_module_gap: float | None = None
    total_net_diff: float | None = None
    total_gap_note: str = ""
    modules: list[ModuleCreditItem]
    baseline_missing: list[str] = Field(default_factory=list)
    ambiguous: list[dict[str, Any]] = Field(default_factory=list)
    unmatched: list[dict[str, Any]] = Field(default_factory=list)
    gpa_summary: GpaSummary | None = None
    failed_courses: list[dict[str, Any]] = Field(default_factory=list)
    retake_makeup_courses: list[dict[str, Any]] = Field(default_factory=list)
    gen_ed_breakdown: list[dict[str, Any]] = Field(default_factory=list)
    reconciliation: ReconciliationReport
    warnings: list[str] = Field(default_factory=list)
    disclaimer: str


class LatestCreditResponse(BaseModel):
    """当前用户最近一份已保存成绩单及实时归集摘要响应。"""
    has_data: bool
    major: str | None = None
    grade: int | None = None
    rows: list[PasteTranscriptRow] = Field(default_factory=list)
    summary: CreditAnalyzeResponse | None = None


class GapReportResponse(BaseModel):
    """指定模块学分缺口及未修必修/选修候选课程报告。"""
    module_code: str
    module_name: str
    earned_credit: float
    required_credit: float | None = None
    gap: float | None = None
    baseline_status: str
    missing_courses: list[dict[str, Any]] = Field(default_factory=list)
    note: str
    disclaimer: str
