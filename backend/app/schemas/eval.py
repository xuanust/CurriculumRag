"""Evaluation schemas (v1.2 §5.3.12–5.3.13)."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class EvalRunConfig(BaseModel):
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
    question_type: list[str] = Field(
        default_factory=lambda: ["direct", "multihop", "credit", "out_of_scope"]
    )
    major: str | None = None
    grade: int | None = None
    limit: int = 120


class EvalRunRequest(BaseModel):
    run_code: str = Field(..., min_length=1)
    config: EvalRunConfig = Field(default_factory=EvalRunConfig)
    case_filter: EvalCaseFilter = Field(default_factory=EvalCaseFilter)


class EvalRunResponse(BaseModel):
    run_id: int
    run_code: str
    status: str
    case_count: int
    corpus_hash: str


class EvalReportResponse(BaseModel):
    run_id: int
    run_code: str
    corpus_hash: str
    case_count: int
    overall: dict[str, Any] = Field(default_factory=dict)
    by_type: dict[str, Any] = Field(default_factory=dict)
    failures: list[dict[str, Any]] = Field(default_factory=list)
