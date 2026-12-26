"""评测服务模块：驱动 `/api/eval/run` 与 `/api/eval/report/{run_id}` 的数据库持久化评测执行器。

输入：评测运行配置 `EvalRunRequest`（筛选条件、检索/切块/开关参数）或 `run_id`。
输出：脱敏落库的 `EvalRun` 记录、汇总指标报告（拒答准确率、误拒率、召回/精确、引用命中、延迟分位）与失败明细。
上下游：由 eval 路由调用；复用 `ChatPipeline.run_stream`、`FixedLengthIndexStore` 及 `eval/scripts/metrics.py` 指标函数，读写 `EvalCase`/`EvalRun` 表。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import REPO_ROOT, Settings, get_settings, now_iso
from app.core.errors import AppError
from app.core.pipeline import ChatPipeline
from app.db.models import EvalCase, EvalRun
from app.modules.retriever.index import FixedLengthIndexStore, compute_corpus_hash
from app.schemas.chat import ChatQueryOptions, ChatQueryRequest
from app.schemas.eval import EvalRunRequest

if str(REPO_ROOT / "eval" / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "eval" / "scripts"))


def _sanitize_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """落库前剔除包含 key/token/secret/password 的敏感配置字段，避免密钥泄露。"""
    out = {}
    for k, v in cfg.items():
        if any(sec in k.lower() for sec in ("key", "token", "secret", "password")):
            continue
        out[k] = v
    return out


def _map_config_to_overrides(cfg: Any, fixed_store: FixedLengthIndexStore | None = None) -> dict[str, Any]:
    """将评测配置项映射为 `ChatPipeline.run_stream` 所需的 `eval_overrides` 消融参数字典。"""
    ret = str(cfg.retrieval or "hybrid_rerank")
    if ret == "dense_only":
        mode, use_rr = "dense_only", False
    elif ret in ("hybrid", "hybrid_rrf"):
        mode, use_rr = "hybrid", False
    elif ret == "bm25_only":
        mode, use_rr = "sparse_only", False
    else:
        mode, use_rr = "hybrid", True
    return {
        "retrieval_mode": mode,
        "use_rerank": use_rr,
        "chunking_strategy": str(cfg.chunking or "row_structured"),
        "fixed_index_store": fixed_store,
        "verifier_enabled": bool(getattr(cfg, "verifier_enabled", True)),
        "version_filter_enabled": bool(getattr(cfg, "version_filter_enabled", True)),
        "credit_constraint_enabled": bool(getattr(cfg, "credit_constraint_enabled", True)),
        "rewrite_enabled": bool(getattr(cfg, "rewrite_enabled", True)),
    }


def _mean_or_none(vals: list[float | None]) -> float | None:
    clean = [float(v) for v in vals if v is not None]
    return round(sum(clean) / len(clean), 4) if clean else None


def _percentile(vals: list[int | None], pct: float) -> int | None:
    clean = sorted(int(v) for v in vals if v is not None and v >= 0)
    if not clean:
        return None
    return clean[min(len(clean) - 1, int(len(clean) * pct))]


class EvalService:
    """执行数据库评测集并持久化脱敏后的 `EvalRun` 指标与报告。"""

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
        """按筛选条件逐用例回放 `ChatPipeline.run_stream`，计算整体及分题型指标并写回 `EvalRun`。"""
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
        # 若选用固定长度切块基线对比，按需构建独立索引存储
        fixed_store: FixedLengthIndexStore | None = None
        if req.config.chunking == "fixed_length":
            fixed_store = FixedLengthIndexStore(self.settings)
            await fixed_store.ensure_built(db, pipe.embed)

        overrides = _map_config_to_overrides(req.config, fixed_store=fixed_store)

        # 按需复用离线评测脚本中的召回/引用指标函数；缺失时降级跳过相应指标
        try:
            from metrics import (
                compute_citation_hit,
                compute_uncited_assertion_rate,
                match_gold_spans,
            )
        except Exception:
            compute_citation_hit = None
            compute_uncited_assertion_rate = None
            match_gold_spans = None

        latencies: list[int] = []
        ttfts: list[int | None] = []
        answered = 0
        refused = 0
        answerable_total = 0
        false_refused = 0
        out_of_scope_total = 0
        out_of_scope_refused = 0
        recalls: list[float | None] = []
        precisions: list[float | None] = []
        cite_hits: list[float | None] = []
        uncited_rates: list[float | None] = []
        failures: list[dict[str, Any]] = []
        by_type: dict[str, dict[str, int]] = {}

        for c in cases:
            t0 = time.perf_counter()
            events_data: dict[str, Any] = {}
            delta_buf: list[str] = []
            qreq = ChatQueryRequest(
                question=c.question,
                major=c.major,
                grade=c.grade,
                options=ChatQueryOptions(top_k=max(20, req.config.rerank_top_n * 5)),
            )
            # 解析 SSE 事件流：拼接 delta 正文并采集 done/citations/eval_trace 等终态载荷
            async for raw_sse in pipe.run_stream(db, qreq, eval_overrides=overrides):
                for block in raw_sse.strip().split("\n\n"):
                    ev_name = ""
                    ev_data: dict[str, Any] = {}
                    for ln in block.splitlines():
                        if ln.startswith("event:"):
                            ev_name = ln[6:].strip()
                        elif ln.startswith("data:"):
                            try:
                                ev_data = json.loads(ln[5:].strip())
                            except json.JSONDecodeError:
                                ev_data = {}
                    if ev_name == "delta":
                        delta_buf.append(str(ev_data.get("text") or ""))
                    elif ev_name:
                        events_data[ev_name] = ev_data

            lat = int((time.perf_counter() - t0) * 1000)
            latencies.append(lat)
            done = events_data.get("done") or {}
            ttfts.append(done.get("first_token_ms"))
            status = done.get("status", "error")
            answer_txt = "".join(delta_buf).strip()
            citations = (events_data.get("citations") or {}).get("citations") or []
            eval_trace = events_data.get("eval_trace") or {}
            gold_spans = json.loads(c.gold_spans_json) if c.gold_spans_json else []

            tstats = by_type.setdefault(c.question_type, {"total": 0, "answered": 0, "refused": 0})
            tstats["total"] += 1
            if status == "refused":
                refused += 1
                tstats["refused"] += 1
            elif status in ("answered", "degraded"):
                answered += 1
                tstats["answered"] += 1

            # 范围外用例考核拒答准确率；可答用例考核误拒率与检索/引用质量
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
            else:
                answerable_total += 1
                if status == "refused":
                    false_refused += 1
                if match_gold_spans is not None and gold_spans:
                    rec, prec = match_gold_spans(
                        eval_trace.get("final_chunks") or [], gold_spans
                    )
                    recalls.append(rec)
                    precisions.append(prec)
                if compute_citation_hit is not None and citations:
                    cite_hits.append(compute_citation_hit(answer_txt, citations, gold_spans))
                if compute_uncited_assertion_rate is not None and status in ("answered", "degraded"):
                    uncited_rates.append(compute_uncited_assertion_rate(answer_txt))

        overall = {
            "total": len(cases),
            "answered": answered,
            "refused": refused,
            "refusal_accuracy": round(out_of_scope_refused / out_of_scope_total, 4)
            if out_of_scope_total
            else None,
            "false_refusal_rate": round(false_refused / answerable_total, 4)
            if answerable_total
            else None,
            "context_recall": _mean_or_none(recalls),
            "context_precision": _mean_or_none(precisions),
            "citation_hit_rate": _mean_or_none(cite_hits),
            "uncited_assertion_rate": _mean_or_none(uncited_rates),
            "ttft_p50_ms": _percentile(ttfts, 0.50),
            "ttft_p95_ms": _percentile(ttfts, 0.95),
            "latency_p50_ms": _percentile(latencies, 0.50),
            "latency_p95_ms": _percentile(latencies, 0.95),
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
        """读取指定评测记录详情，并将 `failures` 从整体指标字典中弹出作为顶层字段返回。"""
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
