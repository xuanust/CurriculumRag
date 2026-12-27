"""管理端文档、异步任务、表格纠错、索引重建与学分基线的 Pydantic 模型（§5.3.4–5.3.9）。

职责：
- 定义文档摘要/上传、解析与任务轮询、表格块人工编辑、索引重建及基线导入的请求/响应校验结构。

输入/输出：
- 输入：管理端 API 请求 JSON 或 ORM 组装字段；
- 输出：经类型校验与序列化约束的 DTO 对象。

上下游调用关系：
- 上游：`app.api.routes_admin`、`app.modules.admin.service`、`app.cli`；
- 下游：依赖 Pydantic `BaseModel`。
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class DocumentSummary(BaseModel):
    """文档列表摘要信息（含解析版本与未解决问题计数）。"""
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
    """文档上传响应（若命中 SHA-256 去重则携带 `duplicate_of`）。"""
    doc_id: int
    doc_code: str
    parse_status: str
    duplicate_of: str | None = None
    message: str


class ParseTriggerResponse(BaseModel):
    """触发异步文档解析后的任务回执。"""
    task_id: str
    doc_id: int
    parse_version: int
    status: str


class TaskStatusResponse(BaseModel):
    """异步解析/重建任务状态轮询响应。"""
    task_id: str
    status: Literal["running", "succeeded", "failed"]
    progress: float = 0.0
    result: dict[str, Any] | None = None
    error: str | None = None


class TableHeaderCol(BaseModel):
    """表格块表头单列定义（含跨列 `span`）。"""
    col: int
    name: str
    span: int = 1


class TableRowEdit(BaseModel):
    """表格块人工编辑单行数据（含小计标记与继承字段记录）。"""
    row_no: int
    page: int | None = None
    is_subtotal: bool = False
    module_code: str | None = None
    cells: dict[str, Any]
    inherited_fields: list[str] = Field(default_factory=list)
    subtotal_note: str | None = None


class TableBlockEditRequest(BaseModel):
    """表格块手工修订请求体（支持同步标记已解决的 `resolve_issue_ids`）。"""
    header: list[TableHeaderCol]
    rows: list[TableRowEdit]
    footnotes: list[str] = Field(default_factory=list)
    resolve_issue_ids: list[int] = Field(default_factory=list)


class TableBlockEditResponse(BaseModel):
    """表格块修订后重切片与增量向量化统计响应。"""
    block_id: int
    rechunked: int
    reembedded: int
    skipped_cached: int
    parse_version: int


class IndexRebuildRequest(BaseModel):
    """索引重建请求体（`doc_codes` 为空时覆盖全部文档）。"""
    doc_codes: list[str] = Field(default_factory=list)
    force: bool = False


class IndexRebuildResponse(BaseModel):
    """索引重建任务触发响应。"""
    task_id: str | None = None
    status: str
    corpus_hash: str


class BaselineInput(BaseModel):
    """模块学分要求基线新增/更新入参（强校验学分大于 0 且附带非空原文依据）。"""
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
    """基线查询响应模型（含主键与确认/创建/更新时间戳）。"""
    id: int
    confirmed_at: str | None = None
    created_at: str
    updated_at: str


class BaselineImportRequest(BaseModel):
    """JSON 批量导入基线的请求包装体。"""
    items: list[BaselineInput]
