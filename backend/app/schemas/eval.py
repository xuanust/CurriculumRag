"""离线评测配置、用例筛选与报告的 Pydantic 模型（§5.3.12–5.3.13）。

职责：
- 定义消融实验开关配置、用例筛选条件、评测启动请求/回执与完整评测报告结构。

输入/输出：
- 输入：管理端评测 API 请求体；
- 输出：经校验的评测配置与指标报告 DTO。

上下游调用关系：
- 上游：`app.api.routes_eval` 与 `app.modules.eval.service`；
- 下游：依赖 Pydantic `BaseModel`。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class EvalRunConfig(BaseModel):
    """单次评测批次的管线与消融实验参数配置。"""
    retrieval: str = "hybrid_rerank"
    chunking: str = "row_structured"
    top_k_dense: int = 20
    top_k_sparse: int = 20
    rrf_k: int = 60
    rerank_top_n: int = 6
    gate1_min_score: float = 0.35
    verifier_enabled: bool = True
    version_filter_enabled: bool = True
    credit_constraint_enabled: bool = True
    rewrite_enabled: bool = True
    model: str | None = None
    judge_model: str | None = None


class EvalCaseFilter(BaseModel):
    """评测用例筛选条件（按问句类型、专业、年级与最大条数过滤）。"""
    question_type: list[str] = Field(
        default_factory=lambda: ["direct", "multihop", "credit", "out_of_scope"]
    )
    major: str | None = None
    grade: int | None = None
    limit: int = 120


class EvalRunRequest(BaseModel):
    """启动评测批次请求体。"""
    run_code: str = Field(..., min_length=1)
    config: EvalRunConfig = Field(default_factory=EvalRunConfig)
    case_filter: EvalCaseFilter = Field(default_factory=EvalCaseFilter)


class EvalRunResponse(BaseModel):
    """评测执行完成/触发后的批次摘要回执。"""
    run_id: int
    run_code: str
    status: str
    case_count: int
    corpus_hash: str


class EvalReportResponse(BaseModel):
    """完整评测报告（总体指标、分题型指标与失败案例列表）。"""
    run_id: int
    run_code: str
    corpus_hash: str
    case_count: int
    overall: dict[str, Any] = Field(default_factory=dict)
    by_type: dict[str, Any] = Field(default_factory=dict)
    failures: list[dict[str, Any]] = Field(default_factory=list)
