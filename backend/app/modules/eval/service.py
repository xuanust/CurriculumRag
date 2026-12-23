"""DB-backed evaluation runner for /api/eval/run and /api/eval/report/{run_id}."""
from __future__ import annotations

import json
import time
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings, now_iso
from app.core.errors import AppError
from app.core.pipeline import ChatPipeline
from app.db.models import EvalCase, EvalRun
from app.modules.retriever.index import compute_corpus_hash
from app.schemas.chat import ChatQueryOptions, ChatQueryRequest
from app.schemas.eval import EvalRunRequest


def _sanitize_config(cfg: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in cfg.items():
        if any(sec in k.lower() for sec in ("key", "token", "secret", "password")):
            continue
        out[k] = v
    return out


class EvalService:
    """Runs evaluation cases and persists sanitized EvalRun records."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    async def run_eval(
        self,
        db: Session,
        req: EvalRunRequest,
        pipeline: ChatPipeline | None = None,
        *,
        operator: str | None = None,
    ) -> dict[str, Any]:
        if db.query(EvalRun).filter(EvalRun.run_code == req.run_code).first():
            raise AppError(
                code="EVAL_RUN_EXISTS",
                message=f"评测编号 {req.run_code} 已存在",
                status_code=409,
            )

        q = db.query(EvalCase)
        if req.case_filter.question_type:
            q = q.filter(EvalCase.question_type.in_(req.case_filter.question_type))
        if req.case_filter.major:
            q = q.filter(EvalCase.major == req.case_filter.major)
        if req.case_filter.grade is not None:
            q = q.filter(EvalCase.grade == req.case_filter.grade)
        cases = q.order_by(EvalCase.id.asc()).limit(req.case_filter.limit).all()

        chash = compute_corpus_hash(db, req.case_filter.major)
        cfg_clean = _sanitize_config(req.config.model_dump())
        run = EvalRun(
            run_code=req.run_code,
            config_json=json.dumps(cfg_clean, ensure_ascii=False),
            corpus_hash=chash,
            case_count=len(cases),
            started_at=now_iso(),
            operator=operator or "api",
        )
        db.add(run)
        db.commit()
        db.refresh(run)

        pipe = pipeline or ChatPipeline(settings=self.settings)
        latencies: list[int] = []
        answered = 0
        refused = 0
        out_of_scope_total = 0
        out_of_scope_refused = 0
        failures: list[dict[str, Any]] = []
        by_type: dict[str, dict[str, int]] = {}

        for c in cases:
            t0 = time.perf_counter()
            events_data: dict[str, Any] = {}
            qreq = ChatQueryRequest(
                question=c.question,
                major=c.major,
                grade=c.grade,
                options=ChatQueryOptions(top_k=req.config.rerank_top_n * 5),
            )
            async for raw_sse in pipe.run_stream(db, qreq):
                for block in raw_sse.strip().split("\n\n"):
                    ev_name = ""
                    ev_data = {}
                    for ln in block.splitlines():
                        if ln.startswith("event:"):
                            ev_name = ln[6:].strip()
                        elif ln.startswith("data:"):
                            try:
                                ev_data = json.loads(ln[5:].strip())
                            except json.JSONDecodeError:
                                ev_data = {}
                    if ev_name:
                        events_data[ev_name] = ev_data

            lat = int((time.perf_counter() - t0) * 1000)
            latencies.append(lat)
            done = events_data.get("done") or {}
            status = done.get("status", "error")
            tstats = by_type.setdefault(c.question_type, {"total": 0, "answered": 0, "refused": 0})
            tstats["total"] += 1
            if status == "refused":
                refused += 1
                tstats["refused"] += 1
            elif status in ("answered", "degraded"):
                answered += 1
                tstats["answered"] += 1
            if c.question_type == "out_of_scope":
                out_of_scope_total += 1
                if status == "refused":
                    out_of_scope_refused += 1
                else:
                    failures.append(
                        {
                            "case_uid": c.case_uid,
                            "stage": "verification",
                            "reason": f"范围外问题未拒答 (status={status})",
                        }
                    )

        lat_sorted = sorted(latencies)
        p50 = lat_sorted[len(lat_sorted) // 2] if lat_sorted else 0
        p95 = lat_sorted[min(len(lat_sorted) - 1, int(len(lat_sorted) * 0.95))] if lat_sorted else 0
        overall = {
            "total": len(cases),
            "answered": answered,
            "refused": refused,
            "refusal_accuracy": round(out_of_scope_refused / out_of_scope_total, 4)
            if out_of_scope_total
            else None,
            "latency_p50_ms": p50,
            "latency_p95_ms": p95,
            "failures": failures,
        }
        run.metrics_json = json.dumps(overall, ensure_ascii=False)
        run.per_type_json = json.dumps(by_type, ensure_ascii=False)
        run.finished_at = now_iso()
        db.commit()

        return {
            "run_id": run.id,
            "run_code": run.run_code,
            "status": "succeeded",
            "case_count": run.case_count,
            "corpus_hash": run.corpus_hash,
        }

    def get_report(self, db: Session, run_id: int) -> dict[str, Any]:
        run = db.query(EvalRun).filter(EvalRun.id == run_id).first()
        if not run:
            raise AppError("EVAL_RUN_NOT_FOUND", f"评测记录 {run_id} 不存在", status_code=404)
        overall = json.loads(run.metrics_json) if run.metrics_json else {}
        by_type = json.loads(run.per_type_json) if run.per_type_json else {}
        failures = overall.pop("failures", []) if isinstance(overall, dict) else []
        return {
            "run_id": run.id,
            "run_code": run.run_code,
            "corpus_hash": run.corpus_hash,
            "case_count": run.case_count,
            "overall": overall,
            "by_type": by_type,
            "failures": failures,
        }
