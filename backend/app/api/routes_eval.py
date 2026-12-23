"""Evaluation endpoints (§5.3.12–5.3.13 + run list helper)."""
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
    """List historical evaluation runs and current testset case count."""
    total_cases = db.query(EvalCase).count()
    runs = db.query(EvalRun).order_by(EvalRun.id.desc()).limit(limit).all()
    items = []
    for r in runs:
        overall = json.loads(r.metrics_json) if r.metrics_json else {}
        if isinstance(overall, dict):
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
    res = reg.eval.get_report(db, run_id)
    return EvalReportResponse(**res)
