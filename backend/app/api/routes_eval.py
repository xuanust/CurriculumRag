"""离线评测运行、历史记录列表与报告详情接口（§5.3.12–5.3.13）。

职责：
- 向管理员提供评测历史批次列表与当前用例库数量；
- 支持触发消融/参数对比评测批次（受 `ENABLE_ADMIN_WRITE` 控制）及拉取完整评测报告（含失败明细）。

输入/输出：
- 输入：`EvalRunRequest` 评测配置与用例筛选条件，或 `run_id` / `limit` 参数；
- 输出：评测运行摘要、总体与分类指标字典及失败样本列表。

上下游调用关系：
- 上游：`app.main` 挂载于 `/api/eval`，管理端评测面板调用；
- 下游：委派至 `ServiceRegistry.eval`（`EvalService`）与 `ServiceRegistry.pipeline`（`ChatPipeline`），并查询 `EvalCase`/`EvalRun`。
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import ServiceRegistry, get_registry
from app.core.auth import require_admin, require_admin_write
from app.db.models import EvalCase, EvalRun, User
from app.db.session import get_db
from app.schemas.eval import EvalReportResponse, EvalRunRequest, EvalRunResponse

router = APIRouter(prefix="/api/eval", tags=["eval"])


@router.get("/runs", dependencies=[Depends(require_admin)])
def list_eval_runs(
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """查询历史评测批次列表及当前评测用例总数（列表接口剥离大体积 `failures` 字段）。"""
    total_cases = db.query(EvalCase).count()
    runs = db.query(EvalRun).order_by(EvalRun.id.desc()).limit(limit).all()
    items = []
    for r in runs:
        overall = json.loads(r.metrics_json) if r.metrics_json else {}
        if isinstance(overall, dict):
            # 列表页仅展示汇总指标，逐条失败样本留给报告详情接口按需拉取
            overall = {k: v for k, v in overall.items() if k != "failures"}
        by_type = json.loads(r.per_type_json) if r.per_type_json else {}
        cfg = json.loads(r.config_json) if r.config_json else {}
        items.append(
            {
                "run_id": r.id,
                "run_code": r.run_code,
                "config": cfg,
                "corpus_hash": r.corpus_hash,
                "case_count": r.case_count,
                "overall": overall,
                "by_type": by_type,
                "started_at": r.started_at,
                "finished_at": r.finished_at,
                "operator": r.operator,
            }
        )
    return {"eval_cases_count": total_cases, "items": items}


@router.post("/run", response_model=EvalRunResponse)
async def run_eval(
    req: EvalRunRequest,
    operator: User = Depends(require_admin_write),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> EvalRunResponse:
    """按指定检索/切片/核验配置执行一次评测批次并落库保存结果。"""
    res = await reg.eval.run_eval(
        db, req, pipeline=reg.pipeline, operator=operator.username
    )
    return EvalRunResponse(**res)


@router.get("/report/{run_id}", response_model=EvalReportResponse, dependencies=[Depends(require_admin)])
def get_eval_report(
    run_id: int,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> EvalReportResponse:
    """返回指定评测批次的完整指标报告与逐条失败分析明细。"""
    res = reg.eval.get_report(db, run_id)
    return EvalReportResponse(**res)
