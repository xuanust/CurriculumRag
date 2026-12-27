"""
职责：M3 完整评估执行器，覆盖外部依赖预检、40 题 smoke 测试、3×2 全因子主实验（A1-C2）、
      4 项消融实验（E3-E6）、断点续跑、eval_runs DB 持久化及验收报告生成。

输入：
  - eval/testset/testset_v1.jsonl、credit_fixtures.json
  - eval/testset/ablation_e4_version.jsonl、ablation_e6_rewrite.jsonl
  - SQLite 数据库 curriculum.db 与外部生成/向量/重排服务

输出：
  - 单次运行明细与断点缓存：eval/reports/runs/<run_code>.{progress.jsonl,json}
  - 汇总与验收报告：eval/reports/summary_main_3x2.{json,md}、
    summary_ablations.{json,md}、acceptance_report_v1.md
  - 指定 --save-db 时 upsert 写入 eval_runs 表

命令行用法：
  python eval/scripts/run_eval.py --preflight-only
  python eval/scripts/run_eval.py --mode smoke|main|ablation|all
      [--config A1..C2] [--ablation E3..E6] [--concurrency 4]
      [--judge/--no-judge] [--save-db] [--resume]

上下游依赖：
  - 上游：build_testset.py / validate_testset.py 冻结测试集、eval/scripts/metrics.py、
    后端 ChatPipeline / FixedLengthIndexStore / CourseNormalizer / CreditAggregator / Providers
  - 下游：eval/reports/ 评估报告产物与数据库 eval_runs 表
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
EVAL_SCRIPTS_DIR = REPO_ROOT / "eval" / "scripts"
for p in (str(BACKEND_DIR), str(EVAL_SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.core.config import get_settings, now_iso
from app.core.pipeline import ChatPipeline
from app.db.models import EvalRun
from app.db.session import get_session_factory
from app.modules.eval.evidence import resolve_evidence
from app.modules.credit.aggregator import CreditAggregator
from app.modules.normalizer.normalizer import CourseNormalizer
from app.modules.retriever.index import FixedLengthIndexStore, compute_corpus_hash, get_index_manager
from app.providers.embed import EmbedProvider
from app.providers.health import DepsHealthCache
from app.providers.llm import LLMProvider
from app.providers.rerank import RerankProvider
from app.schemas.chat import ChatQueryOptions, ChatQueryRequest
from app.schemas.credit import PasteTranscriptRow
from metrics import (
    aggregate_metrics,
    classify_failure_stage,
    compute_citation_hit,
    compute_key_element_hit,
    compute_uncited_assertion_rate,
    judge_answer_with_llm,
    match_gold_spans,
)

TESTSET_DIR = REPO_ROOT / "eval" / "testset"
REPORTS_DIR = REPO_ROOT / "eval" / "reports"
RUNS_DIR = REPORTS_DIR / "runs"

# 3×2 全因子主实验矩阵：3 档检索管线（纯稠密 / 混合RRF / 混合+重排）× 2 种切片策略（行级结构化 / 定长512）
MAIN_CONFIGS: dict[str, dict[str, Any]] = {
    "A1": {"label": "纯稠密 × 行级结构化", "retrieval": "dense_only", "retrieval_mode": "dense_only", "use_rerank": False, "chunking": "row_structured"},
    "A2": {"label": "纯稠密 × 定长512", "retrieval": "dense_only", "retrieval_mode": "dense_only", "use_rerank": False, "chunking": "fixed_length"},
    "B1": {"label": "混合(BM25+稠密+RRF) × 行级结构化", "retrieval": "hybrid_rrf", "retrieval_mode": "hybrid", "use_rerank": False, "chunking": "row_structured"},
    "B2": {"label": "混合(BM25+稠密+RRF) × 定长512", "retrieval": "hybrid_rrf", "retrieval_mode": "hybrid", "use_rerank": False, "chunking": "fixed_length"},
    "C1": {"label": "混合+重排 × 行级结构化(生产)", "retrieval": "hybrid_rerank", "retrieval_mode": "hybrid", "use_rerank": True, "chunking": "row_structured"},
    "C2": {"label": "混合+重排 × 定长512", "retrieval": "hybrid_rerank", "retrieval_mode": "hybrid", "use_rerank": True, "chunking": "fixed_length"},
}


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    """逐行读取 UTF-8 JSONL 文件（若位于测试集目录则同步校验并回填冻结证据主键）。"""
    rows = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if path.parent == TESTSET_DIR:
        with get_session_factory()() as db:
            errors = resolve_evidence(db, rows)
            if errors:
                raise ValueError("\n".join(errors))
    return rows


def _parse_sse_stream(events_raw: list[str]) -> tuple[str, dict[str, Any]]:
    """解析 ChatPipeline 输出的 SSE 事件序列，拼接 delta 正文并返回其余事件的最新字典映射。"""
    delta_buf: list[str] = []
    ev_map: dict[str, Any] = {}
    for raw in events_raw:
        for block in raw.strip().split("\n\n"):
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
                ev_map[ev_name] = ev_data
    return "".join(delta_buf).strip(), ev_map


async def run_preflight() -> bool:
    """运行外部依赖预检（绕过缓存强制探测 DeepSeek 生成、Embedding 与 Rerank 可达性）。"""
    settings = get_settings()
    llm = LLMProvider(settings)
    embed = EmbedProvider(settings)
    rerank = RerankProvider(settings)
    print(
        f"Preflight config: GEN_MODEL={settings.gen_model} "
        f"EMBED_MODEL={settings.embed_model} RERANK_MODEL={settings.rerank_model}"
    )
    res = await DepsHealthCache(ttl_seconds=0).check(llm, embed, rerank, force=True)
    print("Preflight result:", json.dumps(res, ensure_ascii=False, indent=2))
    ok = (
        bool(res.get("deepseek", {}).get("reachable"))
        and bool(res.get("embedding", {}).get("reachable"))
        and bool(res.get("rerank", {}).get("reachable"))
    )
    if not ok:
        print("ERROR: One or more external providers failed pre-flight check.", file=sys.stderr)
    return ok


def _seed_credit_fixtures(db, fixtures: dict[str, Any]) -> dict[str, str]:
    """将学分核算夹具以 _eval_ 前缀临时导入 DB，返回 fixture_id -> student_hash 映射。"""
    agg = CreditAggregator(get_settings())
    hash_map: dict[str, str] = {}
    for fid, fx in fixtures.items():
        shash = f"_eval_{fid}"
        rows = [PasteTranscriptRow(**r) for r in fx["rows"]]
        agg.import_transcript(
            db,
            student_hash=shash,
            major=fx["major"],
            grade=fx["grade"],
            rows=rows,
            source="paste",
            manual_overrides=fx.get("manual_overrides") or {},
        )
        hash_map[fid] = shash
    return hash_map


def _cleanup_credit_fixtures(db, hash_map: dict[str, str]) -> None:
    """清理评估期间临时写入 DB 的 _eval_* 学分夹具记录，避免污染正式数据。"""
    agg = CreditAggregator(get_settings())
    for shash in hash_map.values():
        agg.clear_transcript(db, student_hash=shash)


def _check_credit_deterministic(
    db, case: dict[str, Any], shash: str
) -> tuple[bool | None, bool | None]:
    """调用 CreditAggregator.summarize 对学分题执行确定性守恒与数值对账，返回 (一致通过, 基线缺失降级通过)。"""
    truth = case.get("expected_credit_truth")
    if not truth:
        return None, None
    agg = CreditAggregator(get_settings())
    summary = agg.summarize(
        db, shash, grade=case["grade"], major=case["major"]
    )
    if not summary.reconciliation.passed:
        return False, False if case.get("subtype") == "baseline_missing" else None

    mcode = truth.get("module_code")
    if mcode is None:
        ok = abs(summary.total_earned - float(truth["total_earned"])) < 0.01
        return ok, None

    mod = next((m for m in summary.modules if m.module_code == mcode), None)
    if mod is None:
        return False, False if case.get("subtype") == "baseline_missing" else None

    ok = abs(mod.earned_credit - float(truth["earned_credit"])) < 0.01
    if truth.get("required_credit") is not None:
        ok = ok and mod.required_credit is not None and abs(mod.required_credit - float(truth["required_credit"])) < 0.01
    if truth.get("gap") is None:
        ok = ok and mod.gap is None
    else:
        ok = ok and mod.gap is not None and abs(mod.gap - float(truth["gap"])) < 0.01

    if case.get("subtype") == "baseline_missing":
        bl_ok = mod.baseline_status == "missing" and mod.gap is None
        return ok, bl_ok
    return ok, None


async def _eval_single_case(
    case: dict[str, Any],
    *,
    pipe: ChatPipeline,
    llm_judge: LLMProvider | None,
    overrides: dict[str, Any],
    credit_hash_map: dict[str, str],
    do_judge: bool,
    sem: asyncio.Semaphore,
) -> dict[str, Any]:
    """在并发信号量控制下执行单题 SSE 问答、指标计算、可选 LLM 判分与 4 阶段失败归因。"""
    async with sem:
        db = get_session_factory()()
        try:
            shash = None
            cred_ok: bool | None = None
            bl_miss_ok: bool | None = None
            # 学分题先执行确定性汇总对账，并将对应夹具 student_hash 透传给对话管线
            if case["question_type"] == "credit" and case.get("fixture_id"):
                shash = credit_hash_map.get(case["fixture_id"])
                if shash:
                    cred_ok, bl_miss_ok = _check_credit_deterministic(db, case, shash)

            qreq = ChatQueryRequest(
                question=case["question"],
                major=case["major"],
                grade=case.get("grade"),
                options=ChatQueryOptions(
                    top_k=30,
                    student_hash=shash,
                ),
            )
            t0 = time.perf_counter()
            raw_events: list[str] = []
            async for ev in pipe.run_stream(db, qreq, eval_overrides=overrides):
                raw_events.append(ev)
            latency_ms = int((time.perf_counter() - t0) * 1000)

            answer_txt, ev_map = _parse_sse_stream(raw_events)
            done = ev_map.get("done") or {}
            status = done.get("status", "error")
            first_token_ms = done.get("first_token_ms")
            refusal_ev = ev_map.get("refusal") or {}
            refusal_code = refusal_ev.get("code") or (ev_map.get("meta") or {}).get("refusal_code")
            if status == "refused" and not answer_txt:
                answer_txt = str(refusal_ev.get("message") or "")
            citations = (ev_map.get("citations") or {}).get("citations") or []
            eval_trace = ev_map.get("eval_trace") or {}
            pre_chunks = eval_trace.get("pre_rerank_chunks") or []
            fin_chunks = eval_trace.get("final_chunks") or []
            ctx_text = eval_trace.get("context_text") or "\n".join(c.get("snippet") or "" for c in citations)

            # 检索对齐口径：recall 基于重排后 final_chunks；precision 基于实际 citations（补回对应切片正文）
            gold_spans = case.get("gold_spans_json") or []
            if case["question_type"] != "out_of_scope":
                recall, _ = match_gold_spans(fin_chunks, gold_spans)
                if citations:
                    fin_text_by_id = {
                        c.get("chunk_id"): c.get("text")
                        for c in fin_chunks
                        if c.get("chunk_id") is not None
                    }
                    cited_enriched = [
                        {
                            **cit,
                            "text": fin_text_by_id.get(cit.get("chunk_id"))
                            or cit.get("snippet")
                            or "",
                        }
                        for cit in citations
                    ]
                    _, precision = match_gold_spans(cited_enriched, gold_spans)
                elif status in ("answered", "degraded"):
                    precision = 0.0
                else:
                    precision = None
            else:
                recall, precision = None, None
            cite_hit = (
                compute_citation_hit(answer_txt, citations, gold_spans)
                if case["question_type"] != "out_of_scope" and status in ("answered", "degraded")
                else None
            )
            uncited_rate = compute_uncited_assertion_rate(
                answer_txt, is_refused=(status == "refused")
            )
            ke_hit = (
                compute_key_element_hit(answer_txt, case.get("key_elements") or [])
                if case["question_type"] != "out_of_scope"
                else None
            )

            faith: float | None = None
            relev: float | None = None
            if (
                do_judge
                and llm_judge is not None
                and case["question_type"] != "out_of_scope"
                and status in ("answered", "degraded")
                and answer_txt
                and ctx_text
            ):
                jres = await judge_answer_with_llm(
                    llm_judge,
                    question=case["question"],
                    answer=answer_txt,
                    evidence_text=ctx_text,
                )
                faith = jres.get("faithfulness")
                relev = jres.get("answer_relevancy")

            trace_for_attr = {
                "status": status,
                "refusal_code": refusal_code,
                "pre_rerank_chunks": pre_chunks,
                "final_chunks": fin_chunks,
                "answer": answer_txt,
                "faithfulness": faith,
            }
            failure = classify_failure_stage(case, trace_for_attr)

            return {
                "case_uid": case["case_uid"],
                "question_type": case["question_type"],
                "subtype": case.get("subtype"),
                "status": status,
                "refusal_code": refusal_code,
                "answer": answer_txt[:500],
                "citations_count": len(citations),
                "context_recall": recall,
                "context_precision": precision,
                "citation_hit": cite_hit,
                "uncited_assertion_rate": uncited_rate,
                "key_element_hit": ke_hit,
                "faithfulness": faith,
                "answer_relevancy": relev,
                "credit_consistent": cred_ok,
                "baseline_missing_ok": bl_miss_ok,
                "first_token_ms": first_token_ms,
                "latency_ms": latency_ms,
                "failure": failure,
            }
        except Exception as exc:
            return {
                "case_uid": case["case_uid"],
                "question_type": case["question_type"],
                "subtype": case.get("subtype"),
                "status": "error",
                "refusal_code": "EXCEPTION",
                "answer": str(exc)[:300],
                "citations_count": 0,
                "context_recall": 0.0 if case["question_type"] != "out_of_scope" else None,
                "context_precision": 0.0 if case["question_type"] != "out_of_scope" else None,
                "citation_hit": None,
                "uncited_assertion_rate": None,
                "key_element_hit": False if case["question_type"] != "out_of_scope" else None,
                "faithfulness": None,
                "answer_relevancy": None,
                "credit_consistent": None,
                "baseline_missing_ok": None,
                "first_token_ms": None,
                "latency_ms": 0,
                "failure": {
                    "case_uid": case["case_uid"],
                    "stage": "generation",
                    "reason": f"异常：{exc}",
                },
            }
        finally:
            db.close()


def _upsert_eval_run(
    db,
    *,
    run_code: str,
    cfg: dict[str, Any],
    corpus_hash: str,
    case_count: int,
    agg_result: dict[str, Any],
    started_at: str,
    result_path: str,
) -> int:
    """按 run_code 将实验配置、语料指纹、总体/分层指标及失败归因 upsert 写入 eval_runs 表。"""
    existing = db.query(EvalRun).filter(EvalRun.run_code == run_code).first()
    metrics_blob = dict(agg_result["overall"])
    metrics_blob["failures"] = agg_result["failures"]
    if existing is None:
        row = EvalRun(
            run_code=run_code,
            config_json=json.dumps(cfg, ensure_ascii=False),
            corpus_hash=corpus_hash,
            case_count=case_count,
            metrics_json=json.dumps(metrics_blob, ensure_ascii=False),
            per_type_json=json.dumps(agg_result["by_type"], ensure_ascii=False),
            result_path=result_path,
            started_at=started_at,
            finished_at=now_iso(),
            operator="eval_cli",
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return row.id
    existing.config_json = json.dumps(cfg, ensure_ascii=False)
    existing.corpus_hash = corpus_hash
    existing.case_count = case_count
    existing.metrics_json = json.dumps(metrics_blob, ensure_ascii=False)
    existing.per_type_json = json.dumps(agg_result["by_type"], ensure_ascii=False)
    existing.result_path = result_path
    existing.started_at = started_at
    existing.finished_at = now_iso()
    db.commit()
    return existing.id


async def run_config_experiment(
    *,
    run_code: str,
    cfg: dict[str, Any],
    cases: list[dict[str, Any]],
    fixtures: dict[str, Any],
    fixed_store: FixedLengthIndexStore | None,
    concurrency: int,
    do_judge: bool,
    save_db: bool,
    resume: bool,
) -> dict[str, Any]:
    """运行单组实验配置，支持 progress.jsonl 逐题落盘断点续跑、夹具生命周期管理与可选 DB 持久化。"""
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    progress_file = RUNS_DIR / f"{run_code}.progress.jsonl"
    done_map: dict[str, dict[str, Any]] = {}
    # 断点续跑：加载已完成的 case_uid 结果缓存，仅补跑剩余未完成题目
    if resume and progress_file.is_file():
        for row in _load_jsonl(progress_file):
            done_map[row["case_uid"]] = row
        print(f"[{run_code}] Resumed {len(done_map)}/{len(cases)} cached cases.")

    settings = get_settings()
    pipe = ChatPipeline(settings=settings, index_manager=get_index_manager())
    llm_judge = LLMProvider(settings) if do_judge else None
    overrides = {
        "retrieval_mode": cfg["retrieval_mode"],
        "use_rerank": cfg["use_rerank"],
        "chunking_strategy": cfg["chunking"],
        "fixed_index_store": fixed_store,
        "version_filter_enabled": cfg.get("version_filter_enabled", True),
        "verifier_enabled": cfg.get("verifier_enabled", True),
        "rewrite_enabled": cfg.get("rewrite_enabled", True),
    }

    started_at = now_iso()
    db_setup = get_session_factory()()
    try:
        chash = compute_corpus_hash(db_setup)
        credit_hash_map = _seed_credit_fixtures(db_setup, fixtures)
    finally:
        db_setup.close()

    try:
        # 逐题并发执行并在完成瞬间追加写入 progress.jsonl 且 flush，防止中途异常丢失进度
        pending = [c for c in cases if c["case_uid"] not in done_map]
        if pending:
            sem = asyncio.Semaphore(max(1, concurrency))
            t0 = time.perf_counter()
            print(f"[{run_code}] Running {len(pending)} pending cases (concurrency={concurrency}, judge={do_judge})...")
            tasks = [
                asyncio.create_task(
                    _eval_single_case(
                        c,
                        pipe=pipe,
                        llm_judge=llm_judge,
                        overrides=overrides,
                        credit_hash_map=credit_hash_map,
                        do_judge=do_judge,
                        sem=sem,
                    )
                )
                for c in pending
            ]
            completed = 0
            with progress_file.open("a", encoding="utf-8") as pf:
                for fut in asyncio.as_completed(tasks):
                    res = await fut
                    done_map[res["case_uid"]] = res
                    pf.write(json.dumps(res, ensure_ascii=False) + "\n")
                    pf.flush()
                    completed += 1
                    if completed % 10 == 0 or completed == len(pending):
                        elapsed = time.perf_counter() - t0
                        print(f"[{run_code}] Progress: {len(done_map)}/{len(cases)} ({elapsed:.1f}s elapsed)")
    finally:
        db_clean = get_session_factory()()
        try:
            _cleanup_credit_fixtures(db_clean, credit_hash_map)
        finally:
            db_clean.close()

    # 按原始题序整理结果并聚合写出 runs/<run_code>.json，可选同步 upsert 至 eval_runs 表
    ordered_results = [done_map[c["case_uid"]] for c in cases if c["case_uid"] in done_map]
    agg_result = aggregate_metrics(ordered_results)
    report_path = RUNS_DIR / f"{run_code}.json"
    full_blob = {
        "run_code": run_code,
        "corpus_hash": chash,
        "config": cfg,
        "case_count": len(ordered_results),
        "overall": agg_result["overall"],
        "by_type": agg_result["by_type"],
        "failures": agg_result["failures"],
    }
    report_path.write_text(json.dumps(full_blob, ensure_ascii=False, indent=2), encoding="utf-8")

    if save_db:
        db_save = get_session_factory()()
        try:
            rid = _upsert_eval_run(
                db_save,
                run_code=run_code,
                cfg=cfg,
                corpus_hash=chash,
                case_count=len(ordered_results),
                agg_result=agg_result,
                started_at=started_at,
                result_path=str(report_path.relative_to(REPO_ROOT)),
            )
            full_blob["run_id"] = rid
        finally:
            db_save.close()

    print(f"[{run_code}] Done -> {json.dumps(agg_result['overall'], ensure_ascii=False)}")
    return full_blob


async def run_ablation_e3(fixtures: dict[str, Any]) -> dict[str, Any]:
    """E3 消融：对比 CourseNormalizer 开启/关闭学分硬约束（credit 模式 vs qa 模式）在 40 条真实课程名上的表现。"""
    db = get_session_factory()()
    try:
        norm = CourseNormalizer(db=db, settings=get_settings())
        rows = fixtures["fx_se2020_real"]["rows"]
        # 选取真实成绩单前 40 条含课程名与学分的记录，对比歧义率与未覆盖率
        samples = [r for r in rows if r.get("course_name") and r.get("credit")][:40]

        def _eval_mode(use_credit: bool) -> dict[str, Any]:
            matched = 0
            ambig = 0
            missed = 0
            for r in samples:
                hits = norm.normalize(
                    r["course_name"],
                    2020,
                    major="软件工程",
                    mode="credit" if use_credit else "qa",
                    ctx_credit=float(r["credit"]) if use_credit else None,
                )
                if not hits or hits[0].method == "none":
                    missed += 1
                elif hits[0].ambiguous:
                    ambig += 1
                else:
                    matched += 1
            n = max(1, len(samples))
            return {
                "samples": len(samples),
                "matched": matched,
                "ambiguous": ambig,
                "missed": missed,
                "mismatch_or_ambig_rate": round((ambig + missed) / n, 4),
                "false_uncovered_rate": round(missed / n, 4),
            }

        return {
            "ablation": "E3_credit_constraint",
            "credit_constraint_on": _eval_mode(True),
            "credit_constraint_off": _eval_mode(False),
        }
    finally:
        db.close()


async def run_ablation_e4(concurrency: int = 4) -> dict[str, Any]:
    """E4 消融：对比版本硬过滤开启 vs 关闭（跨版混检）在 10 道跨版同名异学分题上的正确率。"""
    e4_cases = _load_jsonl(TESTSET_DIR / "ablation_e4_version.jsonl")
    settings = get_settings()
    pipe = ChatPipeline(settings=settings, index_manager=get_index_manager())
    sem = asyncio.Semaphore(max(1, concurrency))

    async def _run_variant(filter_on: bool) -> dict[str, Any]:
        async def _one(c: dict[str, Any]) -> dict[str, Any]:
            async with sem:
                db = get_session_factory()()
                try:
                    qreq = ChatQueryRequest(
                        question=c["question"],
                        major=c["major"],
                        grade=c["grade"],
                        options=ChatQueryOptions(top_k=20),
                    )
                    evs = [
                        e
                        async for e in pipe.run_stream(
                            db,
                            qreq,
                            eval_overrides={
                                "retrieval_mode": "hybrid",
                                "use_rerank": True,
                                "chunking_strategy": "row_structured",
                                "version_filter_enabled": filter_on,
                            },
                        )
                    ]
                    ans, emap = _parse_sse_stream(evs)
                    fin = (emap.get("eval_trace") or {}).get("final_chunks") or []
                    exp_s = c["expected_credit_str"]
                    wrong_s = c["wrong_version_credit_str"]
                    top_text = fin[0]["text"] if fin else ""
                    correct_grade_hit = bool(fin and int(fin[0]["grade"]) == int(c["grade"]))
                    has_exp = exp_s in ans or f"{float(exp_s):g}" in ans
                    has_wrong = wrong_s in ans and wrong_s != exp_s and not has_exp
                    return {
                        "case_uid": c["case_uid"],
                        "correct": bool(has_exp and not has_wrong),
                        "top_chunk_right_grade": correct_grade_hit,
                        "status": (emap.get("done") or {}).get("status"),
                        "answer_snippet": ans[:120],
                    }
                finally:
                    db.close()

        rows = await asyncio.gather(*[_one(c) for c in e4_cases])
        acc = round(sum(1 for r in rows if r["correct"]) / max(1, len(rows)), 4)
        top_g = round(sum(1 for r in rows if r["top_chunk_right_grade"]) / max(1, len(rows)), 4)
        return {"accuracy": acc, "top1_right_grade_rate": top_g, "total": len(rows), "details": rows}

    return {
        "ablation": "E4_version_filter",
        "version_filter_on": await _run_variant(True),
        "version_filter_off": await _run_variant(False),
    }


async def run_ablation_e5(
    all_cases: list[dict[str, Any]],
    fixtures: dict[str, Any],
    concurrency: int,
    do_judge: bool,
) -> dict[str, Any]:
    """E5 消融：在 40 题子集（全部 trap_* + 20 道 O- + 补足 D-）上以 C1 配置对比断言级支撑校验开/关。"""
    traps = [c for c in all_cases if str(c.get("subtype") or "").startswith("trap_")]
    oos = [c for c in all_cases if c["question_type"] == "out_of_scope"]
    direct_extra = [c for c in all_cases if c["question_type"] == "direct" and not str(c.get("subtype") or "").startswith("trap_")][: max(0, 40 - len(traps) - len(oos))]
    subset = traps + oos + direct_extra

    cfg_on = {**MAIN_CONFIGS["C1"], "verifier_enabled": True}
    cfg_off = {**MAIN_CONFIGS["C1"], "verifier_enabled": False}
    r_on = await run_config_experiment(
        run_code="E5-verifier-on",
        cfg=cfg_on,
        cases=subset,
        fixtures=fixtures,
        fixed_store=None,
        concurrency=concurrency,
        do_judge=do_judge,
        save_db=False,
        resume=True,
    )
    r_off = await run_config_experiment(
        run_code="E5-verifier-off",
        cfg=cfg_off,
        cases=subset,
        fixtures=fixtures,
        fixed_store=None,
        concurrency=concurrency,
        do_judge=do_judge,
        save_db=False,
        resume=True,
    )
    return {
        "ablation": "E5_assertion_verifier",
        "verifier_on": r_on["overall"],
        "verifier_off": r_off["overall"],
    }


async def run_ablation_e6(concurrency: int = 4) -> dict[str, Any]:
    """E6 消融：在 15 组双轮对话上对比多轮追问指代改写开启 vs 关闭的触发率及第二轮召回/精确率。"""
    e6_cases = _load_jsonl(TESTSET_DIR / "ablation_e6_rewrite.jsonl")
    settings = get_settings()
    pipe = ChatPipeline(settings=settings, index_manager=get_index_manager())
    sem = asyncio.Semaphore(max(1, concurrency))

    async def _run_variant(rewrite_on: bool) -> dict[str, Any]:
        async def _one(c: dict[str, Any]) -> dict[str, Any]:
            async with sem:
                db = get_session_factory()()
                try:
                    # 第 1 轮：建立包含目标课程名的会话上下文并获取 session_key
                    t1_evs = [
                        e
                        async for e in pipe.run_stream(
                            db,
                            ChatQueryRequest(
                                question=c["turn1_question"],
                                major=c["major"],
                                grade=c["grade"],
                            ),
                            eval_overrides={"rewrite_enabled": rewrite_on},
                        )
                    ]
                    _, t1_map = _parse_sse_stream(t1_evs)
                    skey = (t1_map.get("meta") or {}).get("session_key")

                    # 第 2 轮：使用代词指代追问，评估是否触发改写及 final_chunks 召回/精确率
                    t2_evs = [
                        e
                        async for e in pipe.run_stream(
                            db,
                            ChatQueryRequest(
                                session_key=skey,
                                question=c["turn2_question"],
                                major=c["major"],
                                grade=c["grade"],
                            ),
                            eval_overrides={"rewrite_enabled": rewrite_on},
                        )
                    ]
                    _, t2_map = _parse_sse_stream(t2_evs)
                    fin = (t2_map.get("eval_trace") or {}).get("final_chunks") or []
                    rec, prec = match_gold_spans(fin, c["gold_spans_json"])
                    return {
                        "case_uid": c["case_uid"],
                        "rewrite_applied": bool((t2_map.get("eval_trace") or {}).get("rewrite_applied")),
                        "context_recall": rec or 0.0,
                        "context_precision": prec or 0.0,
                    }
                finally:
                    db.close()

        rows = await asyncio.gather(*[_one(c) for c in e6_cases])
        n = max(1, len(rows))
        return {
            "total": len(rows),
            "rewrite_applied_rate": round(sum(1 for r in rows if r["rewrite_applied"]) / n, 4),
            "context_recall": round(sum(r["context_recall"] for r in rows) / n, 4),
            "context_precision": round(sum(r["context_precision"] for r in rows) / n, 4),
        }

    return {
        "ablation": "E6_coreference_rewrite",
        "rewrite_on": await _run_variant(True),
        "rewrite_off": await _run_variant(False),
    }


def _fmt_pct(v: Any) -> str:
    """将 [0, 1] 浮点指标格式化为一位小数百分比字符串，非数值返回 '-'。"""
    return f"{float(v) * 100:.1f}%" if isinstance(v, (int, float)) else "-"


def _fmt_ms(v: Any) -> str:
    """将延迟数值格式化为整数毫秒字符串，非数值返回 '-'。"""
    return f"{int(v)} ms" if isinstance(v, (int, float)) else "-"


def _write_summary_reports(
    main_results: dict[str, dict[str, Any]],
    ablations: dict[str, Any],
    corpus_hash: str,
) -> None:
    """渲染并写出 3×2 主实验汇总、E3-E6 消融报告及基于 C1 的 §8.5 14 项验收报告。"""
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    if main_results:
        (REPORTS_DIR / "summary_main_3x2.json").write_text(
            json.dumps(main_results, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        lines = [
            "# M3 主实验：检索配置 × 切片策略（3×2 全因子对照）",
            "",
            f"- 语料指纹：`corpus_hash = {corpus_hash}`",
            f"- 测试集：`eval/testset/testset_v1.jsonl`（120 题：D=60 / M=25 / C=15 / O=20）",
            f"- 生成时间：{now_iso()}",
            "",
            "| 配置 | 检索 × 切片 | 忠实度 | 相关性 | 精确率 | 召回率 | 关键要素命中 | 拒答准确率 | 误拒率 | 引用命中 | 无引用断言率 | TTFT P50/P95 | 完整延迟 P50/P95 |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for code in ("A1", "A2", "B1", "B2", "C1", "C2"):
            r = main_results.get(code)
            if not r:
                continue
            ov = r["overall"]
            lines.append(
                f"| **{code}** | {r['config']['label']} | {_fmt_pct(ov.get('faithfulness'))} | "
                f"{_fmt_pct(ov.get('answer_relevancy'))} | {_fmt_pct(ov.get('context_precision'))} | "
                f"{_fmt_pct(ov.get('context_recall'))} | {_fmt_pct(ov.get('key_element_hit_rate'))} | "
                f"{_fmt_pct(ov.get('refusal_accuracy'))} | {_fmt_pct(ov.get('false_refusal_rate'))} | "
                f"{_fmt_pct(ov.get('citation_hit_rate'))} | {_fmt_pct(ov.get('uncited_assertion_rate'))} | "
                f"{_fmt_ms(ov.get('ttft_p50_ms'))} / {_fmt_ms(ov.get('ttft_p95_ms'))} | "
                f"{_fmt_ms(ov.get('latency_p50_ms'))} / {_fmt_ms(ov.get('latency_p95_ms'))} |"
            )
        (REPORTS_DIR / "summary_main_3x2.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    if ablations:
        (REPORTS_DIR / "summary_ablations.json").write_text(
            json.dumps(ablations, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        alines = [
            "# M3 消融实验报告（E3–E6）",
            "",
            f"- 语料指纹：`corpus_hash = {corpus_hash}`",
            f"- 生成时间：{now_iso()}",
            "",
        ]
        if "E3" in ablations:
            e3 = ablations["E3"]
            alines += [
                "## E3：实体归一学分硬约束",
                "",
                "| 模式 | 样本数 | 精准匹配 | 歧义 | 未覆盖 | 歧义/未覆盖率 |",
                "|---|---|---|---|---|---|",
                f"| 开（credit 模式） | {e3['credit_constraint_on']['samples']} | {e3['credit_constraint_on']['matched']} | {e3['credit_constraint_on']['ambiguous']} | {e3['credit_constraint_on']['missed']} | {_fmt_pct(e3['credit_constraint_on']['mismatch_or_ambig_rate'])} |",
                f"| 关（qa 模式） | {e3['credit_constraint_off']['samples']} | {e3['credit_constraint_off']['matched']} | {e3['credit_constraint_off']['ambiguous']} | {e3['credit_constraint_off']['missed']} | {_fmt_pct(e3['credit_constraint_off']['mismatch_or_ambig_rate'])} |",
                "",
            ]
        if "E4" in ablations:
            e4 = ablations["E4"]
            alines += [
                "## E4：版本过滤（跨版同名异学分课程）",
                "",
                "| 模式 | 题数 | 答案学分正确率 | Top-1 命中正确版本率 |",
                "|---|---|---|---|",
                f"| 开（hard filter） | {e4['version_filter_on']['total']} | {_fmt_pct(e4['version_filter_on']['accuracy'])} | {_fmt_pct(e4['version_filter_on']['top1_right_grade_rate'])} |",
                f"| 关（跨版混检） | {e4['version_filter_off']['total']} | {_fmt_pct(e4['version_filter_off']['accuracy'])} | {_fmt_pct(e4['version_filter_off']['top1_right_grade_rate'])} |",
                "",
            ]
        if "E5" in ablations:
            e5 = ablations["E5"]
            alines += [
                "## E5：断言级支撑校验（40 题含陷阱子集）",
                "",
                "| 模式 | 拒答准确率 | 误拒率 | 忠实度 |",
                "|---|---|---|---|",
                f"| 开 | {_fmt_pct(e5['verifier_on'].get('refusal_accuracy'))} | {_fmt_pct(e5['verifier_on'].get('false_refusal_rate'))} | {_fmt_pct(e5['verifier_on'].get('faithfulness'))} |",
                f"| 关 | {_fmt_pct(e5['verifier_off'].get('refusal_accuracy'))} | {_fmt_pct(e5['verifier_off'].get('false_refusal_rate'))} | {_fmt_pct(e5['verifier_off'].get('faithfulness'))} |",
                "",
            ]
        if "E6" in ablations:
            e6 = ablations["E6"]
            alines += [
                "## E6：多轮追问指代改写（15 组双轮对话）",
                "",
                "| 模式 | 题数 | 触发改写率 | 第二轮召回率 | 第二轮精确率 |",
                "|---|---|---|---|---|",
                f"| 开 | {e6['rewrite_on']['total']} | {_fmt_pct(e6['rewrite_on']['rewrite_applied_rate'])} | {_fmt_pct(e6['rewrite_on']['context_recall'])} | {_fmt_pct(e6['rewrite_on']['context_precision'])} |",
                f"| 关 | {e6['rewrite_off']['total']} | {_fmt_pct(e6['rewrite_off']['rewrite_applied_rate'])} | {_fmt_pct(e6['rewrite_off']['context_recall'])} | {_fmt_pct(e6['rewrite_off']['context_precision'])} |",
                "",
            ]
        (REPORTS_DIR / "summary_ablations.md").write_text("\n".join(alines) + "\n", encoding="utf-8")

    # 若包含生产配置 C1，则生成对照详细设计文档 §8.5 的 14 项 M3 验收报告
    c1 = main_results.get("C1")
    if c1:
        ov = c1["overall"]
        e4_acc = ablations.get("E4", {}).get("version_filter_on", {}).get("accuracy")
        def _status(val: Any, cmp_fn) -> str:
            if val is None:
                return "待人工/后续阶段"
            return "通过" if cmp_fn(val) else "未达标（见失败归因）"

        acc_lines = [
            "# M3 验收报告（对照详细设计文档 §8.5 14 项指标）",
            "",
            f"- 生产配置：**C1**（混合检索 + 重排 × 行级结构化切片）",
            f"- 语料指纹：`corpus_hash = {corpus_hash}`",
            f"- 生成时间：{now_iso()}",
            "",
            "| # | 验收项 | 阈值 | C1 实测值 | 状态 | 备注 |",
            "|---|---|---|---|---|---|",
            f"| 1 | 表格字段抽取准确率 | ≥ 0.90 | 待人工抽样 | 待人工确认 | 12 份方案 `open_issues=0`，需人工抽 100 单元格/份复核 |",
            f"| 2 | 切片可回溯 | 100% | 100%（见 DB 统计） | 通过 | `page_no`/`path` 与 `table_no+row_no` 由入库单测核验 |",
            f"| 3 | 溯源覆盖（无引用断言率 / 引用命中率） | ≤ 0.02 / ≥ 0.98 | {_fmt_pct(ov.get('uncited_assertion_rate'))} / {_fmt_pct(ov.get('citation_hit_rate'))} | {_status(ov.get('citation_hit_rate'), lambda x: x >= 0.98 and (ov.get('uncited_assertion_rate') or 0) <= 0.02)} | 全量 120 题规则统计 |",
            f"| 4 | 拒答正确率（O- 类 20 题） | ≥ 0.80 | {_fmt_pct(ov.get('refusal_accuracy'))} | {_status(ov.get('refusal_accuracy'), lambda x: x >= 0.80)} | 含越界/规划/不存在课程/缺失版本 |",
            f"| 5 | 拒答文案合规 | 100% | {_fmt_pct(ov.get('refusal_wording_compliance'))} | {_status(ov.get('refusal_wording_compliance'), lambda x: x >= 0.999)} | 明确说明未找到依据/超出范围 |",
            f"| 6 | 忠实度 `faithfulness` | ≥ 0.80 | {_fmt_pct(ov.get('faithfulness'))} | {_status(ov.get('faithfulness'), lambda x: x >= 0.80)} | 附录 B-6 判分提示词 |",
            f"| 7 | 上下文精确率 `context_precision` | ≥ 0.75 | {_fmt_pct(ov.get('context_precision'))} | {_status(ov.get('context_precision'), lambda x: x >= 0.75)} | 跨切片 `page_no+key_terms` 口径 |",
            f"| 8 | 分层报告 | 4 类题型独立指标 | 4/4（含 failures） | 通过 | 见 `runs/C1-hybrid-rerank-row.json` |",
            f"| 9 | 可复现 | `corpus_hash` + 脚本 | `{corpus_hash}` | 通过 | `eval/scripts/run_eval.py` 支持 `--resume` 复跑 |",
            f"| 10 | 学分核算一致率 | = 1.00 | {_fmt_pct(ov.get('credit_consistency_rate'))} | {_status(ov.get('credit_consistency_rate'), lambda x: x >= 0.999)} | 含真实 65 行成绩单与重修/挂科夹具 |",
            f"| 11 | 基线缺失降级 | 100% (`gap=NULL`) | {_fmt_pct(ov.get('baseline_missing_degrade_rate'))} | {_status(ov.get('baseline_missing_degrade_rate'), lambda x: x >= 0.999)} | 4 道 `C-` 基线缺失题 |",
            f"| 12 | 版本区分（跨版题正确率 / E4） | ≥ 0.85 | {_fmt_pct(ov.get('cross_version_accuracy'))} / E4={_fmt_pct(e4_acc)} | {_status(ov.get('cross_version_accuracy'), lambda x: x >= 0.85)} | 见 `summary_ablations.md` E4 |",
            f"| 13 | 误拒率 | ≤ 0.10 | {_fmt_pct(ov.get('false_refusal_rate'))} | {_status(ov.get('false_refusal_rate'), lambda x: x <= 0.10)} | 100 道应答题统计 |",
            f"| 14 | 部署可用 | ≤ 15 分钟全绿 | 待 M4 执行 | 待 M4 | 2C2G Docker 部署阶段验收 |",
            "",
            f"## 附加参考指标（§8.4）",
            f"- 答案相关性 `answer_relevancy`：{_fmt_pct(ov.get('answer_relevancy'))}（参考 ≥ 75%）",
            f"- 上下文召回率 `context_recall`：{_fmt_pct(ov.get('context_recall'))}（参考 ≥ 70%）",
            f"- 首字延迟 TTFT P50 / P95：{_fmt_ms(ov.get('ttft_p50_ms'))} / {_fmt_ms(ov.get('ttft_p95_ms'))}",
            f"- 完整延迟 P50 / P95：{_fmt_ms(ov.get('latency_p50_ms'))} / {_fmt_ms(ov.get('latency_p95_ms'))}",
            f"- 失败归因总数：{len(c1.get('failures') or [])}（明细见 `eval/reports/runs/C1-hybrid-rerank-row.json`）",
        ]
        (REPORTS_DIR / "acceptance_report_v1.md").write_text("\n".join(acc_lines) + "\n", encoding="utf-8")


async def async_main(args: argparse.Namespace) -> None:
    """异步主流程：先执行外部依赖预检，再按 CLI 参数调度 smoke/主实验/定长索引构建/消融实验及报告生成。"""
    if args.preflight_only:
        ok = await run_preflight()
        sys.exit(0 if ok else 1)

    if not await run_preflight():
        sys.exit(1)

    all_cases = _load_jsonl(TESTSET_DIR / "testset_v1.jsonl")
    fixtures = json.loads((TESTSET_DIR / "credit_fixtures.json").read_text(encoding="utf-8"))
    settings = get_settings()
    db_h = get_session_factory()()
    try:
        chash = compute_corpus_hash(db_h)
    finally:
        db_h.close()

    main_results: dict[str, dict[str, Any]] = {}
    ablations: dict[str, Any] = {}

    if args.mode == "smoke":
        smoke_cases = [c for c in all_cases if c.get("in_smoke_40")]
        await run_config_experiment(
            run_code="SMOKE-40-C1",
            cfg=MAIN_CONFIGS["C1"],
            cases=smoke_cases,
            fixtures=fixtures,
            fixed_store=None,
            concurrency=args.concurrency,
            do_judge=args.judge,
            save_db=args.save_db,
            resume=args.resume,
        )
        return

    # 若本次运行包含定长 512 切片配置（A2/B2/C2），先确保本地缓存索引已构建就绪
    fixed_store: FixedLengthIndexStore | None = None
    target_configs = (
        [args.config]
        if args.config
        else (["A1", "A2", "B1", "B2", "C1", "C2"] if args.mode in ("main", "all") else [])
    )
    if any(MAIN_CONFIGS[c]["chunking"] == "fixed_length" for c in target_configs):
        print("[fixed_length] Ensuring cached 512-token index is built...")
        fixed_store = FixedLengthIndexStore(settings)
        db_fx = get_session_factory()()
        try:
            n_fx = await fixed_store.ensure_built(db_fx, EmbedProvider(settings))
            print(f"[fixed_length] Index ready: {n_fx} chunks.")
        finally:
            db_fx.close()

    for code in target_configs:
        cfg = MAIN_CONFIGS[code]
        run_code = f"{code}-{cfg['retrieval']}-{'row' if cfg['chunking'] == 'row_structured' else 'fixed512'}"
        res = await run_config_experiment(
            run_code=run_code,
            cfg=cfg,
            cases=all_cases,
            fixtures=fixtures,
            fixed_store=fixed_store if cfg["chunking"] == "fixed_length" else None,
            concurrency=args.concurrency,
            do_judge=args.judge,
            save_db=args.save_db,
            resume=args.resume,
        )
        main_results[code] = res

    target_ablations = (
        [args.ablation]
        if args.ablation
        else (["E3", "E4", "E5", "E6"] if args.mode in ("ablation", "all") else [])
    )
    for ab in target_ablations:
        if ab == "E3":
            ablations["E3"] = await run_ablation_e3(fixtures)
            print("[E3] Done ->", json.dumps(ablations["E3"], ensure_ascii=False))
        elif ab == "E4":
            ablations["E4"] = await run_ablation_e4(concurrency=args.concurrency)
            print("[E4] Done ->", json.dumps({k: {kk: vv for kk, vv in v.items() if kk != "details"} if isinstance(v, dict) else v for k, v in ablations["E4"].items()}, ensure_ascii=False))
        elif ab == "E5":
            ablations["E5"] = await run_ablation_e5(all_cases, fixtures, args.concurrency, args.judge)
            print("[E5] Done ->", json.dumps(ablations["E5"], ensure_ascii=False))
        elif ab == "E6":
            ablations["E6"] = await run_ablation_e6(concurrency=args.concurrency)
            print("[E6] Done ->", json.dumps(ablations["E6"], ensure_ascii=False))

    _write_summary_reports(main_results, ablations, chash)
    print(f"Reports written under {REPORTS_DIR}")


def main() -> None:
    """命令行入口：解析 mode/config/ablation/concurrency/judge/save-db/resume/preflight-only 参数并启动评估。"""
    parser = argparse.ArgumentParser(description="CurriculumRAG M3 evaluation runner")
    parser.add_argument("--mode", choices=["smoke", "main", "ablation", "all"], default="smoke")
    parser.add_argument("--config", choices=list(MAIN_CONFIGS.keys()), default=None)
    parser.add_argument("--ablation", choices=["E3", "E4", "E5", "E6"], default=None)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--judge", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--save-db", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--preflight-only", action="store_true")
    args = parser.parse_args()
    asyncio.run(async_main(args))


if __name__ == "__main__":
    main()
