"""Evaluation endpoints (§5.3.12–5.3.13)."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import ServiceRegistry, get_registry
from app.core.auth import require_admin, require_admin_write
from app.db.session import get_db
from app.schemas.eval import EvalReportResponse, EvalRunRequest, EvalRunResponse

router = APIRouter(prefix="/api/eval", tags=["eval"])


@router.post("/run", response_model=EvalRunResponse, dependencies=[Depends(require_admin_write)])
async def run_eval(
    req: EvalRunRequest,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> EvalRunResponse:
    res = await reg.eval.run_eval(db, req, pipeline=reg.pipeline)
    return EvalRunResponse(**res)


@router.get("/report/{run_id}", response_model=EvalReportResponse, dependencies=[Depends(require_admin)])
def get_eval_report(
    run_id: int,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> EvalReportResponse:
    res = reg.eval.get_report(db, run_id)
    return EvalReportResponse(**res)
