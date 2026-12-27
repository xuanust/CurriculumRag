"""端到端流式问答（SSE）编排管线（§2.5.2 + §5.3.1）。

职责：
- 串联会话解析、版本解析、意图理解与实体归一化、Gate 1a 前置拦截、跨版本对比模式、
  个人学分/成绩上下文注入、混合检索、Rerank、Gate 1b 拦截、上下文构建、LLM 流式生成、
  引用编号重排、断言核验与 Gate 2 后置拦截、审计日志与消息持久化。

输入/输出：
- 输入：SQLAlchemy `DBSession`、`ChatQueryRequest`、可选 `user_id` 及评测覆盖参数 `eval_overrides`；
- 输出：异步产出的 SSE 文本事件流（`meta` / `delta` / `verify` / `eval_trace` / `citations` / `refusal` / `done`）。

上下游调用关系：
- 上游：`app.api.routes_chat.chat_query`、`app.cli.cmd_ask` 与 `EvalService`；
- 下游：编排 `app.modules.*`（session/version/query/normalizer/retriever/reranker/generator/verifier/gatekeeper/credit）与 `app.providers.*`。
"""
from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

from sqlalchemy.orm import Session as DBSession

from app.core.config import Settings, get_settings, now_iso
from app.core.errors import (
    R_GENERATE_FAILED,
    R_RETRIEVE_UNAVAILABLE,
    format_refusal_message,
)
from app.core.logging import get_logger
from app.db.models import AuditLog
from app.modules.credit.aggregator import CreditAggregator
from app.modules.gatekeeper.gatekeeper import CitationBuilder, Gatekeeper
from app.modules.generator.context_builder import ContextBuilder
from app.modules.generator.generator import Generator
from app.modules.normalizer.normalizer import CourseNormalizer
from app.modules.query.understanding import QueryUnderstanding
from app.modules.reranker.reranker import Reranker
from app.modules.retriever.index import IndexManager, get_index_manager
from app.modules.retriever.retriever import HybridRetriever, RetrieveUnavailableError
from app.modules.session.manager import SessionManager
from app.modules.verifier.verifier import AssertionVerifier
from app.modules.version.resolver import VersionRef, VersionResolver
from app.providers.base import ProviderError
from app.providers.embed import EmbedProvider
from app.providers.llm import LLMProvider
from app.providers.rerank import RerankProvider
from app.schemas.chat import ChatQueryRequest

logger = get_logger(__name__)


def _sse(event: str, data: dict[str, Any]) -> str:
    """将事件名与字典载荷序列化为标准 SSE 消息帧。"""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _extract_compare_topic(question: str, major: str) -> str:
    """剥离跨版本对比套话与年份标签，避免把另一版本的年份泄露进单版本检索/生成提示词。"""
    q = (question or "").strip()
    q = re.sub(r"^(?:请)?(?:帮我)?(?:对比|比较)(?:一下)?\s*", "", q)
    if major:
        q = q.replace(f"{major}专业", "").replace(major, "")
    q = re.sub(
        r"(?:20\d{2}\s*[级版年]?\s*(?:和|与|跟|及|、|/|vs\.?)\s*)+20\d{2}\s*[级版年]?",
        "",
        q,
        flags=re.IGNORECASE,
    )
    q = re.sub(r"20\d{2}\s*[级版年]", "", q)
    q = re.sub(r"^(?:专业)?(?:的)?(?:培养方案|版本|方案)?(?:中|里|的|方面)?\s*", "", q)
    q = re.sub(r"(?:培养方案)(?:中|里|的)?", "", q)
    q = re.sub(
        r"(?:有什么变化|有何变化|有哪些变化|变化是什么|有何不同|有什么不同|有什么区别|差异是什么|有哪些区别|的区别|的差异|变化)[？?]?$",
        "是多少？",
        q,
    )
    q = re.sub(r"\s+", " ", q).strip(" ，,、；;")
    return q or (question or "").strip()


def _log_audit(
    db: DBSession,
    event_type: str,
    *,
    session_id: int | None = None,
    message_id: int | None = None,
    payload: dict[str, Any] | None = None,
    duration_ms: int | None = None,
) -> None:
    """向 `audit_log` 表写入一条问答/拒答/核验/异常审计事件并提交事务。"""
    rec = AuditLog(
        ts=now_iso(),
        event_type=event_type,
        session_id=session_id,
        message_id=message_id,
        payload_json=json.dumps(payload or {}, ensure_ascii=False),
        duration_ms=duration_ms,
    )
    db.add(rec)
    db.commit()


class ChatPipeline:
    """协调问句理解、混合检索、重排、生成、核验与双层门控的核心问答管线。"""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        llm_provider: LLMProvider | None = None,
        embed_provider: EmbedProvider | None = None,
        rerank_provider: RerankProvider | None = None,
        index_manager: IndexManager | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.llm = llm_provider or LLMProvider(self.settings)
        self.embed = embed_provider or EmbedProvider(self.settings)
        self.rerank_provider = rerank_provider or RerankProvider(self.settings)
        self.index_manager = index_manager or get_index_manager()

        self.sessions = SessionManager()
        self.versions = VersionResolver(self.settings)
        self.query_understanding = QueryUnderstanding(self.llm, self.settings)
        self.retriever = HybridRetriever(self.embed, self.index_manager, self.settings)
        self.reranker = Reranker(self.rerank_provider, self.settings)
        self.context_builder = ContextBuilder(self.settings)
        self.generator = Generator(self.llm, self.settings)
        self.verifier = AssertionVerifier(self.llm, self.settings)
        self.gatekeeper = Gatekeeper(self.settings)
        self.citation_builder = CitationBuilder(self.settings)
        self.credit_agg = CreditAggregator(self.settings)

    async def run_stream(
        self,
        db: DBSession,
        req: ChatQueryRequest,
        *,
        user_id: int | None = None,
        eval_overrides: dict[str, Any] | None = None,
    ) -> AsyncIterator[str]:
        """执行单轮问答并以异步生成器流式产出 SSE 事件；支持评测消融覆盖参数。"""
        t0 = time.perf_counter()
        trace_id = uuid.uuid4().hex[:12]
        ov = eval_overrides or {}
        retrieval_mode = str(ov.get("retrieval_mode") or "hybrid")
        use_rerank = bool(ov.get("use_rerank", True))
        chunking_strategy = str(ov.get("chunking_strategy") or "row_structured")
        fixed_store = ov.get("fixed_index_store") if chunking_strategy == "fixed_length" else None
        version_filter_enabled = bool(ov.get("version_filter_enabled", True))
        verifier_enabled = bool(ov.get("verifier_enabled", True))
        rewrite_enabled = bool(ov.get("rewrite_enabled", True)) and not req.options.include_evidence_only
        # 定长切片基线实验禁用父块扩展并放宽纯文本实体匹配，以公平对比行级结构化切片效果
        expand_parent = chunking_strategy != "fixed_length"
        allow_text_entity_match = chunking_strategy == "fixed_length"
        first_token_ms: int | None = None

        def _cand_trace(c: Any) -> dict[str, Any]:
            return {
                "chunk_id": c.chunk_id,
                "doc_code": c.doc_code,
                "major": c.major,
                "grade": c.grade,
                "page_no": c.page_no,
                "row_no": c.row_no,
                "chunk_type": c.chunk_type,
                "text": (c.text or "")[:400],
                "dense_score": round(float(c.dense_score), 4),
                "bm25_raw_score": round(float(c.bm25_raw_score), 4),
                "rrf_score": round(float(c.rrf_score), 4),
                "rerank_score": round(float(c.rerank_score), 4) if c.rerank_score is not None else None,
            }

        # 1. Resolve or auto-create session
        sess = (
            self.sessions.get_by_key(db, req.session_key)
            if req.session_key
            else None
        )
        major = req.major or (sess.major if sess else self.settings.default_major)
        enrollment_ym = req.enrollment_ym or (sess.enrollment_ym if sess else None)
        req_grade = req.grade

        version_ref = self.versions.resolve(
            db,
            major=major,
            question=req.question,
            enrollment_ym=enrollment_ym,
            request_grade=req_grade,
            session_grade=sess.grade if sess else None,
        )

        if sess is None:
            sess = self.sessions.create_session(
                db,
                major=major,
                enrollment_ym=enrollment_ym,
                grade=version_ref.grade,
                client_label="auto",
                user_id=user_id,
            )

        history = self.sessions.get_recent_history(db, sess.id, limit_turns=5)
        self.sessions.append_message(db, session=sess, role="user", content=req.question)

        # 2. 问句理解与课程实体归一化（传入成绩单存在性，防止个人学业问句被误判越界）
        from app.db.models import StudentTranscript

        effective_hash_probe = (
            f"uid_{user_id}" if user_id is not None else req.options.student_hash
        )
        user_has_stored_transcript = False
        if effective_hash_probe:
            user_has_stored_transcript = (
                db.query(StudentTranscript.id)
                .filter(
                    StudentTranscript.student_hash == effective_hash_probe,
                    StudentTranscript.major == major,
                )
                .first()
                is not None
            )
        # 仅当用户库中已有成绩单且前端勾选携带个人上下文开关时，才启用个人数据保护与注入
        has_transcript = user_has_stored_transcript and bool(req.options.student_hash)

        normalizer = CourseNormalizer(db=db, settings=self.settings)
        intent = await self.query_understanding.understand(
            db,
            req.question,
            history=history,
            major=major,
            grade=version_ref.grade,
            normalizer=normalizer,
            rewrite_enabled=rewrite_enabled,
            has_transcript=has_transcript,
        )
        degraded: list[str] = list(intent.degraded)

        # 3. Gate 1a 检索前门控（拦截越界问题或版本缺失）
        g1a = self.gatekeeper.gate1a(intent, version_ref)
        if not g1a.allowed:
            latency = int((time.perf_counter() - t0) * 1000)
            msg = self.sessions.append_message(
                db,
                session=sess,
                role="assistant",
                content=g1a.message,
                rewritten_query=intent.rewritten,
                intent=intent.intent,
                status="refused",
                refusal_code=g1a.refusal_code,
                latency_ms=latency,
            )
            _log_audit(
                db,
                "refusal",
                session_id=sess.id,
                message_id=msg.id,
                payload={"code": g1a.refusal_code, "stage": "gate1a", "trace_id": trace_id},
                duration_ms=latency,
            )
            yield _sse(
                "meta",
                {
                    "session_key": sess.session_key,
                    "intent": intent.intent,
                    "refusal_code": g1a.refusal_code,
                    "major": major,
                    "grade": version_ref.grade,
                    "searched_scope": g1a.searched_scope,
                    "trace_id": trace_id,
                },
            )
            yield _sse(
                "refusal",
                {
                    "code": g1a.refusal_code,
                    "message": g1a.message,
                    "suggestion": g1a.suggestion,
                    "searched_scope": g1a.searched_scope,
                },
            )
            yield _sse(
                "done",
                {"message_id": msg.id, "status": "refused", "latency_ms": latency},
            )
            return

        # 4. 跨版本对比模式（按版本隔离检索、生成与核验，杜绝引用串版）
        if version_filter_enabled and version_ref.is_compare and len(version_ref.compare_grades) >= 2:
            async for ev in self._run_compare_mode(
                db,
                sess,
                req,
                intent,
                version_ref,
                normalizer,
                trace_id,
                t0,
                eval_overrides=eval_overrides,
            ):
                yield ev
            return

        assert version_ref.grade is not None
        grade = version_ref.grade

        # 5. 个人学业档案注入（学分意图，或携带个人自指且已有成绩单的事实/条件问句）
        credit_text = ""
        credit_summary_compact = ""
        expected_credit_nums: list[float] | None = None
        has_personal_ref = bool(re.search(r"(?:我|我的|本人|自己)", intent.rewritten))
        if req.options.student_hash and (
            intent.intent == "credit"
            or (intent.intent in ("factual", "condition") and has_personal_ref)
        ):
            from app.db.models import StudentTranscript

            effective_hash = (
                f"uid_{user_id}" if user_id is not None else req.options.student_hash
            )
            has_records = (
                db.query(StudentTranscript.id)
                .filter(
                    StudentTranscript.student_hash == effective_hash,
                    StudentTranscript.major == major,
                )
                .first()
                is not None
            )
            if has_records or intent.intent == "credit":
                profile = self.credit_agg.build_chat_profile(
                    db,
                    effective_hash,
                    grade=grade,
                    major=major,
                    question=intent.rewritten,
                )
                intent.intent = "credit"
                # 保持确定性计算 JSON 紧凑且不截断，确保模型获取完整个人成绩与缺口数字
                credit_text = json.dumps(profile, ensure_ascii=False, separators=(",", ":"))
                compact_blob = {
                    "total_earned": profile.get("total_earned"),
                    "modules": [
                        {
                            k: m.get(k)
                            for k in (
                                "module_code",
                                "module_name",
                                "earned_credit",
                                "required_credit",
                                "gap",
                                "baseline_status",
                            )
                        }
                        for m in profile.get("modules", [])
                    ],
                    "gpa_summary": profile.get("gpa_summary"),
                    "failed_courses": profile.get("failed_courses"),
                    "gen_ed_breakdown": profile.get("gen_ed_breakdown"),
                    "gen_ed_analysis": profile.get("gen_ed_analysis"),
                    "warnings": profile.get("warnings"),
                    "reconciliation": profile.get("reconciliation"),
                }
                credit_summary_compact = json.dumps(compact_blob, ensure_ascii=False)
                expected_credit_nums = []

                def _collect_nums(obj: Any) -> None:
                    # 递归提取确定性档案中的数值及列表长度，作为后置数字核验器白名单
                    if isinstance(obj, bool):
                        return
                    if isinstance(obj, (int, float)):
                        expected_credit_nums.append(float(obj))
                    elif isinstance(obj, str):
                        if re.fullmatch(r"\d+(?:\.\d+)?", obj.strip()):
                            expected_credit_nums.append(float(obj.strip()))
                        else:
                            for m_num in re.findall(r"(\d+(?:\.\d+)?)\s*(?:学分|门|个)", obj):
                                expected_credit_nums.append(float(m_num))
                    elif isinstance(obj, dict):
                        for v in obj.values():
                            _collect_nums(v)
                    elif isinstance(obj, list):
                        expected_credit_nums.append(float(len(obj)))
                        for item in obj:
                            _collect_nums(item)

                _collect_nums(profile)

        # 6. 混合检索 + 重排（Rerank）
        entity_codes = (
            [e.course_code for e in intent.entities if e.course_code]
            if version_filter_enabled
            else []
        )
        retrieve_grade = grade if version_filter_enabled else None
        try:
            ret_res = await self.retriever.retrieve(
                db,
                intent.rewritten,
                major=major,
                grade=retrieve_grade,
                include_unanswerable=version_ref.include_unanswerable,
                retrieval_mode=retrieval_mode,
                top_k=req.options.top_k,
                entity_codes=entity_codes,
                index_manager_override=fixed_store,
            )
        except RetrieveUnavailableError as exc:
            latency = int((time.perf_counter() - t0) * 1000)
            ref_msg = format_refusal_message(R_RETRIEVE_UNAVAILABLE)
            msg = self.sessions.append_message(
                db,
                session=sess,
                role="assistant",
                content=ref_msg,
                rewritten_query=intent.rewritten,
                intent=intent.intent,
                status="error",
                refusal_code=R_RETRIEVE_UNAVAILABLE,
                latency_ms=latency,
            )
            _log_audit(
                db,
                "api_error",
                session_id=sess.id,
                message_id=msg.id,
                payload={"error": str(exc), "trace_id": trace_id},
                duration_ms=latency,
            )
            yield _sse(
                "meta",
                {
                    "session_key": sess.session_key,
                    "intent": intent.intent,
                    "refusal_code": R_RETRIEVE_UNAVAILABLE,
                    "grade": grade,
                    "trace_id": trace_id,
                },
            )
            yield _sse(
                "refusal",
                {
                    "code": R_RETRIEVE_UNAVAILABLE,
                    "message": ref_msg,
                    "suggestion": "请稍后重试。",
                    "searched_scope": f"{major}{grade}版培养方案",
                },
            )
            yield _sse(
                "done",
                {"message_id": msg.id, "status": "error", "latency_ms": latency},
            )
            return

        degraded.extend(ret_res.degraded)
        pre_rerank_cands = list(ret_res.candidates)
        if use_rerank:
            rr_res = await self.reranker.rerank(
                intent.rewritten,
                ret_res.candidates,
                top_n=self.settings.rerank_top_n,
                required_course_codes=entity_codes,
            )
            degraded.extend(rr_res.degraded)
            final_candidates = rr_res.candidates
            used_rerank_flag = rr_res.used_rerank
        else:
            final_candidates = ret_res.candidates[: self.settings.rerank_top_n]
            used_rerank_flag = False

        # 7. Gate 1b 重排后门控（依据相关性分数、实体覆盖与个人上下文开关决定是否放行）
        context_toggle_hint: str | None = None
        if intent.intent == "credit" and not req.options.student_hash:
            if user_has_stored_transcript:
                context_toggle_hint = (
                    "你已关联个人成绩单，但当前未开启「提问时携带个人学分与成绩上下文」。"
                    "请重新勾选左侧边栏该开关后再次提问，即可获取个人学分与成绩分析。"
                )
            else:
                context_toggle_hint = (
                    "当前账号尚未导入成绩单。请先前往「学分归集分析」页面导入成绩单并开启「提问时携带个人学分与成绩上下文」后再提问。"
                )

        g1b = self.gatekeeper.gate1b(
            final_candidates,
            intent,
            version_ref,
            used_rerank=used_rerank_flag,
            allow_text_entity_match=allow_text_entity_match,
            has_credit_result=bool(credit_text),
            context_toggle_hint=context_toggle_hint,
        )
        if not g1b.allowed:
            latency = int((time.perf_counter() - t0) * 1000)
            msg = self.sessions.append_message(
                db,
                session=sess,
                role="assistant",
                content=g1b.message,
                rewritten_query=intent.rewritten,
                intent=intent.intent,
                status="refused",
                refusal_code=g1b.refusal_code,
                latency_ms=latency,
            )
            _log_audit(
                db,
                "gate1_block",
                session_id=sess.id,
                message_id=msg.id,
                payload={
                    "code": g1b.refusal_code,
                    "candidates": len(final_candidates),
                    "trace_id": trace_id,
                },
                duration_ms=latency,
            )
            yield _sse(
                "meta",
                {
                    "session_key": sess.session_key,
                    "intent": intent.intent,
                    "refusal_code": g1b.refusal_code,
                    "major": major,
                    "grade": grade,
                    "searched_scope": g1b.searched_scope,
                    "trace_id": trace_id,
                },
            )
            yield _sse(
                "refusal",
                {
                    "code": g1b.refusal_code,
                    "message": g1b.message,
                    "suggestion": g1b.suggestion,
                    "searched_scope": g1b.searched_scope,
                },
            )
            if eval_overrides is not None:
                yield _sse(
                    "eval_trace",
                    {
                        "rewritten_query": intent.rewritten,
                        "rewrite_applied": intent.rewrite_applied,
                        "pre_rerank_chunks": [_cand_trace(c) for c in pre_rerank_cands],
                        "final_chunks": [_cand_trace(c) for c in final_candidates],
                        "context_text": "",
                    },
                )
            yield _sse(
                "done",
                {"message_id": msg.id, "status": "refused", "latency_ms": latency, "first_token_ms": None},
            )
            return

        # 8. 构建上下文（按需扩展父块）并推送 meta 事件
        built_ctx = self.context_builder.build(
            db, final_candidates, expand_parent=expand_parent
        )
        meta_payload: dict[str, Any] = {
            "session_key": sess.session_key,
            "intent": intent.intent,
            "major": major,
            "grade": grade,
            "rewrite_applied": intent.rewrite_applied,
            "retrieve_mode": (
                f"{ret_res.mode}+rerank" if used_rerank_flag else ret_res.mode
            ),
            "candidate_count": len(final_candidates),
            "trace_id": trace_id,
        }
        if req.options.debug:
            meta_payload["rewritten"] = intent.rewritten
        yield _sse("meta", meta_payload)

        # Evidence-only option or LLM streaming generation
        if req.options.include_evidence_only:
            refs = "".join(f"[{i}]" for i in range(1, len(final_candidates) + 1))
            cards, _ = self.citation_builder.build_citations(final_candidates, refs)
            latency = int((time.perf_counter() - t0) * 1000)
            msg = self.sessions.append_message(
                db,
                session=sess,
                role="assistant",
                content="已返回检索到的相关原文片段。",
                rewritten_query=intent.rewritten,
                intent=intent.intent,
                citations=cards,
                status="answered",
                latency_ms=latency,
            )
            yield _sse("citations", {"citations": cards})
            yield _sse(
                "done",
                {
                    "message_id": msg.id,
                    "status": "answered",
                    "latency_ms": latency,
                    "degraded": degraded or None,
                },
            )
            return

        usage_out: dict[str, int] = {"token_in": 0, "token_out": 0}
        chunks_buf: list[str] = []
        try:
            async for delta in self.generator.stream_answer(
                question=intent.rewritten,
                context=built_ctx,
                major=major,
                grade=grade,
                credit_result_text=credit_text,
                usage_out=usage_out,
            ):
                if first_token_ms is None:
                    first_token_ms = int((time.perf_counter() - t0) * 1000)
                chunks_buf.append(delta)
                yield _sse("delta", {"text": delta})
        except ProviderError as exc:
            degraded.append("llm_failed")
            latency = int((time.perf_counter() - t0) * 1000)
            cards, _ = self.citation_builder.build_citations(final_candidates, "[1]")
            cite_summary = "；".join(
                f"[{c['index']}] 第{c['page_no']}页 {c['snippet'][:60]}" for c in cards
            )
            fail_msg = format_refusal_message(R_GENERATE_FAILED, citations=cite_summary)
            msg = self.sessions.append_message(
                db,
                session=sess,
                role="assistant",
                content=fail_msg,
                rewritten_query=intent.rewritten,
                intent=intent.intent,
                citations=cards,
                status="degraded",
                refusal_code=R_GENERATE_FAILED,
                latency_ms=latency,
            )
            _log_audit(
                db,
                "api_error",
                session_id=sess.id,
                message_id=msg.id,
                payload={"provider": exc.provider, "error": exc.message, "trace_id": trace_id},
                duration_ms=latency,
            )
            yield _sse("citations", {"citations": cards})
            yield _sse(
                "refusal",
                {
                    "code": R_GENERATE_FAILED,
                    "message": fail_msg,
                    "suggestion": "可先查阅下方检索到的原文引用卡片。",
                    "searched_scope": f"{major}{grade}版培养方案",
                },
            )
            yield _sse(
                "done",
                {
                    "message_id": msg.id,
                    "status": "degraded",
                    "latency_ms": latency,
                    "degraded": degraded,
                },
            )
            return

        full_answer = "".join(chunks_buf).strip()
        raw_answer_before_renum = full_answer
        max_cites = (
            min(6, len(final_candidates)) if intent.intent == "credit" else None
        )
        full_answer, cards, cited_pairs = self.citation_builder.normalize_and_build_citations(
            final_candidates, full_answer, max_citations=max_cites
        )

        # 9. 断言核验（数字/实体/条件条款/小计误用）与 Gate 2 后置门控
        if verifier_enabled:
            verify_res = await self.verifier.verify(
                db,
                full_answer,
                cited_pairs,
                major=major,
                grade=grade,
                normalizer=normalizer,
                expected_credit_numbers=expected_credit_nums,
                context_candidates=final_candidates,
            )
            g2 = self.gatekeeper.gate2(verify_res, cards, version_ref)
            verify_payload = verify_res.to_dict()
        else:
            from app.modules.gatekeeper.gatekeeper import GateDecision
            from app.modules.verifier.verifier import VerifyResult

            verify_res = VerifyResult(action="pass", assertions=[], weak_ratio=0.0)
            g2 = GateDecision(allowed=True, action="pass", searched_scope=f"{major}{grade}版培养方案")
            verify_payload = verify_res.to_dict()

        verify_payload["retrieve_mode"] = meta_payload["retrieve_mode"]
        yield _sse("verify", verify_payload)

        if eval_overrides is not None:
            ctx_for_trace = (
                f"【系统计算结果】\n{credit_summary_compact}\n\n{built_ctx.prompt_text}"
                if credit_summary_compact
                else built_ctx.prompt_text
            )
            yield _sse(
                "eval_trace",
                {
                    "rewritten_query": intent.rewritten,
                    "rewrite_applied": intent.rewrite_applied,
                    "pre_rerank_chunks": [_cand_trace(c) for c in pre_rerank_cands],
                    "final_chunks": [_cand_trace(c) for c in final_candidates],
                    "context_text": ctx_for_trace[:5000],
                },
            )

        latency = int((time.perf_counter() - t0) * 1000)
        if not g2.allowed:
            msg = self.sessions.append_message(
                db,
                session=sess,
                role="assistant",
                content=g2.message,
                rewritten_query=intent.rewritten,
                intent=intent.intent,
                citations=cards,
                verify=verify_payload,
                status="refused",
                refusal_code=g2.refusal_code,
                latency_ms=latency,
                token_in=usage_out.get("token_in", 0),
                token_out=usage_out.get("token_out", 0),
            )
            _log_audit(
                db,
                "assertion_check",
                session_id=sess.id,
                message_id=msg.id,
                payload={
                    "action": "refuse",
                    "code": g2.refusal_code,
                    "subtotal_misuse": verify_res.subtotal_misuse,
                    "trace_id": trace_id,
                },
                duration_ms=latency,
            )
            yield _sse("citations", {"citations": cards})
            yield _sse(
                "refusal",
                {
                    "code": g2.refusal_code,
                    "message": g2.message,
                    "suggestion": g2.suggestion,
                    "searched_scope": g2.searched_scope,
                },
            )
            yield _sse(
                "done",
                {
                    "message_id": msg.id,
                    "status": "refused",
                    "latency_ms": latency,
                    "first_token_ms": first_token_ms,
                    "token_in": usage_out.get("token_in", 0),
                    "token_out": usage_out.get("token_out", 0),
                    "degraded": degraded or None,
                },
            )
            return

        final_status = "degraded" if g2.action == "degrade" else "answered"
        if g2.action == "degrade":
            degraded.append(g2.refusal_code or "weak_evidence")

        msg = self.sessions.append_message(
            db,
            session=sess,
            role="assistant",
            content=full_answer,
            rewritten_query=intent.rewritten,
            intent=intent.intent,
            citations=cards,
            verify=verify_payload,
            status=final_status,
            refusal_code=g2.refusal_code if final_status == "degraded" else None,
            latency_ms=latency,
            token_in=usage_out.get("token_in", 0),
            token_out=usage_out.get("token_out", 0),
        )
        _log_audit(
            db,
            "citation",
            session_id=sess.id,
            message_id=msg.id,
            payload={"count": len(cards), "status": final_status, "trace_id": trace_id},
            duration_ms=latency,
        )
        cites_event_payload: dict[str, Any] = {"citations": cards}
        if full_answer != raw_answer_before_renum:
            cites_event_payload["content"] = full_answer
        yield _sse("citations", cites_event_payload)
        yield _sse(
            "done",
            {
                "message_id": msg.id,
                "status": final_status,
                "latency_ms": latency,
                "first_token_ms": first_token_ms,
                "token_in": usage_out.get("token_in", 0),
                "token_out": usage_out.get("token_out", 0),
                "degraded": degraded or None,
            },
        )

    async def _run_compare_mode(
        self,
        db: DBSession,
        sess: Any,
        req: ChatQueryRequest,
        intent: Any,
        version_ref: VersionRef,
        normalizer: CourseNormalizer,
        trace_id: str,
        t0: float,
        *,
        eval_overrides: dict[str, Any] | None = None,
    ) -> AsyncIterator[str]:
        """跨版本对比模式：对每个待对比年级隔离执行检索、生成、引用构建与核验，防止跨版混引。"""
        ov = eval_overrides or {}
        retrieval_mode = str(ov.get("retrieval_mode") or "hybrid")
        use_rerank = bool(ov.get("use_rerank", True))
        chunking_strategy = str(ov.get("chunking_strategy") or "row_structured")
        fixed_store = ov.get("fixed_index_store") if chunking_strategy == "fixed_length" else None
        expand_parent = chunking_strategy != "fixed_length"
        first_token_ms: int | None = None
        all_pre: list[dict[str, Any]] = []
        all_fin: list[dict[str, Any]] = []
        all_ctx_texts: list[str] = []

        def _ct(c: Any) -> dict[str, Any]:
            return {
                "chunk_id": c.chunk_id,
                "doc_code": c.doc_code,
                "major": c.major,
                "grade": c.grade,
                "page_no": c.page_no,
                "row_no": c.row_no,
                "chunk_type": c.chunk_type,
                "text": (c.text or "")[:400],
                "dense_score": round(float(c.dense_score), 4),
                "bm25_raw_score": round(float(c.bm25_raw_score), 4),
                "rrf_score": round(float(c.rrf_score), 4),
                "rerank_score": round(float(c.rerank_score), 4) if c.rerank_score is not None else None,
            }

        yield _sse(
            "meta",
            {
                "session_key": sess.session_key,
                "intent": intent.intent,
                "major": version_ref.major,
                "compare_grades": version_ref.compare_grades,
                "rewrite_applied": intent.rewrite_applied,
                "retrieve_mode": "compare",
                "trace_id": trace_id,
            },
        )

        all_cards: list[dict[str, Any]] = []
        parts_text: list[str] = []
        checks: list[dict[str, Any]] = []
        cmp_uns_num = 0
        cmp_uns_ent = 0
        cmp_uns_cls = 0
        cmp_weak = 0
        cmp_subtotal_misuse = False
        available = {
            v["grade"]
            for v in self.versions.available_versions(
                db, version_ref.major, include_unanswerable=True
            )
        }

        topic_q = _extract_compare_topic(intent.rewritten, version_ref.major)
        search_q = f"{version_ref.major} {topic_q}".strip() if topic_q else intent.rewritten
        wants_total_credit = bool(
            re.search(r"(?:总学分|毕业(?:要求)?学分|最低(?:要求)?学分|总计学分)", topic_q)
        )

        for g in version_ref.compare_grades:
            if g not in available:
                checks.append({"grade": g, "action": "refuse", "code": "R_VERSION_MISSING"})
                part = f"【{g}版】该版本培养方案尚未入库。\n"
                parts_text.append(part)
                if first_token_ms is None:
                    first_token_ms = int((time.perf_counter() - t0) * 1000)
                yield _sse("delta", {"text": part})
                continue

            ents_g = normalizer.scan_known_entities(
                search_q, g, major=version_ref.major
            )
            codes_g = [e.course_code for e in ents_g if e.course_code]
            try:
                ret = await self.retriever.retrieve(
                    db,
                    search_q,
                    major=version_ref.major,
                    grade=g,
                    include_unanswerable=True,
                    retrieval_mode=retrieval_mode,
                    top_k=req.options.top_k,
                    entity_codes=codes_g,
                    index_manager_override=fixed_store,
                )
            except RetrieveUnavailableError:
                checks.append({"grade": g, "action": "refuse", "code": R_RETRIEVE_UNAVAILABLE})
                part = f"【{g}版】检索服务暂不可用，请稍后重试。\n"
                parts_text.append(part)
                if first_token_ms is None:
                    first_token_ms = int((time.perf_counter() - t0) * 1000)
                yield _sse("delta", {"text": part})
                continue
            all_pre.extend(_ct(c) for c in ret.candidates)
            if use_rerank:
                rr = await self.reranker.rerank(
                    search_q,
                    ret.candidates,
                    top_n=6,
                    required_course_codes=codes_g,
                )
                cands_g = list(rr.candidates)
            else:
                cands_g = list(ret.candidates[:6])

            if wants_total_credit:
                from sqlalchemy import or_
                from app.db.models import Block, Chunk, Document
                from app.modules.retriever.retriever import Candidate

                # 问及总学分/毕业要求学分时强制置顶「课程体系：总计/总学分要求」锚点切片，防止对比漏召回
                existing_cids = {c.chunk_id for c in cands_g}
                pinned_rows = (
                    db.query(Chunk, Block, Document)
                    .join(Block, Chunk.block_id == Block.id)
                    .join(Document, Chunk.document_id == Document.id)
                    .filter(
                        Chunk.major == version_ref.major,
                        Chunk.grade == g,
                        or_(
                            Chunk.text.contains("课程体系：总计"),
                            Chunk.text.contains("总学分要求"),
                        ),
                    )
                    .order_by(Chunk.id.asc())
                    .limit(2)
                    .all()
                )
                for chk, blk, doc in reversed(pinned_rows):
                    if chk.id in existing_cids:
                        continue
                    sj = None
                    if chk.structured_json:
                        try:
                            sj = json.loads(chk.structured_json)
                        except json.JSONDecodeError:
                            sj = None
                    cands_g.insert(
                        0,
                        Candidate(
                            chunk_id=chk.id,
                            block_id=chk.block_id,
                            chunk_type=chk.chunk_type,
                            text=chk.text,
                            structured_json=sj,
                            major=chk.major,
                            grade=chk.grade,
                            doc_code=chk.doc_code,
                            doc_title=doc.title,
                            page_no=chk.page_no,
                            row_no=chk.row_no,
                            table_no=chk.table_no,
                            course_code=chk.course_code,
                            module_code=chk.module_code,
                            has_inherited=chk.has_inherited,
                            is_subtotal=chk.is_subtotal,
                            path=blk.path,
                            heading=blk.heading or "",
                            char_start=None,
                            char_end=None,
                            rerank_score=1.0,
                            source="pinned",
                        ),
                    )
                    existing_cids.add(chk.id)
                cands_g = cands_g[:6]

            all_fin.extend(_ct(c) for c in cands_g)
            scoped_version = replace(version_ref, grade=g, is_compare=False)
            gate = self.gatekeeper.gate1b(
                cands_g, replace(intent, grade=g, entities=ents_g), scoped_version,
                used_rerank=use_rerank and rr.used_rerank,
                allow_text_entity_match=not expand_parent,
            )
            if not gate.allowed:
                checks.append({"grade": g, "action": "refuse", "code": gate.refusal_code})
                part = f"【{g}版培养方案】\n{gate.message}\n\n"
                parts_text.append(part)
                if first_token_ms is None:
                    first_token_ms = int((time.perf_counter() - t0) * 1000)
                yield _sse("delta", {"text": part})
                continue
            ctx = self.context_builder.build(db, cands_g, expand_parent=expand_parent)
            all_ctx_texts.append(ctx.prompt_text[:2500])
            header = f"【{g}版培养方案】\n"
            parts_text.append(header)
            if first_token_ms is None:
                first_token_ms = int((time.perf_counter() - t0) * 1000)
            yield _sse("delta", {"text": header})
            if req.options.include_evidence_only:
                refs = "".join(f"[{i}]" for i in range(1, len(cands_g) + 1))
                cards, _ = self.citation_builder.build_citations(cands_g, refs)
                all_cards.extend({**card, "version_group": g} for card in cards)
                checks.append({"grade": g, "action": "pass", "evidence_only": True})
                part = "已返回该版本原文片段。\n\n"
                parts_text.append(part)
                yield _sse("delta", {"text": part})
                continue
            per_ver_question = (
                f"在{version_ref.major}{g}版培养方案中，{topic_q}"
                f"（仅回答{g}版培养方案中的具体数值与事实，严禁提及或评价其他版本；每句句号前标注 [1] 或 [2]。）"
            )
            try:
                resp = await self.generator.generate_answer(
                    question=per_ver_question,
                    context=ctx,
                    major=version_ref.major,
                    grade=g,
                )
                ans = resp.content.strip()
            except ProviderError:
                ans = ""
            if not ans:
                ans = "生成失败，请查阅对应版本引用卡片。"
                cards = []
                checks.append({"grade": g, "action": "refuse", "code": R_GENERATE_FAILED})
            else:
                ans, cards, pairs = self.citation_builder.normalize_and_build_citations(
                    cands_g, ans, max_citations=5
                )
                if ov.get("verifier_enabled", True):
                    result = await self.verifier.verify(
                        db,
                        ans,
                        pairs,
                        major=version_ref.major,
                        grade=g,
                        normalizer=normalizer,
                        context_candidates=cands_g,
                    )
                    cmp_uns_num += result.unsupported_numeric
                    cmp_uns_ent += result.unsupported_entity
                    cmp_uns_cls += result.unsupported_clause
                    cmp_weak += result.weak_count
                    cmp_subtotal_misuse = cmp_subtotal_misuse or result.subtotal_misuse
                    checks.append({"grade": g, **result.to_dict()})
                    verdict = self.gatekeeper.gate2(result, cards, scoped_version)
                    if not verdict.allowed:
                        ans = verdict.message or "证据不足，请核对原文。"
                    elif verdict.action == "degrade":
                        ans = f"{verdict.message}\n{ans}"
                else:
                    checks.append({"grade": g, "action": "pass"})
            parts_text.append(ans + "\n\n")
            yield _sse("delta", {"text": ans + "\n\n"})
            for c in cards:
                c["version_group"] = g
                all_cards.append(c)

        actions = {check["action"] for check in checks}
        action = "refuse" if not actions or actions == {"refuse"} else "pass" if actions == {"pass"} else "degrade"
        status = {"pass": "answered", "degrade": "degraded", "refuse": "refused"}[action]
        refusal_code = (
            next((check.get("code") for check in checks if check.get("code")), "R_LOW_EVIDENCE")
            if action == "refuse"
            else None
        )
        verify_payload = {
            "action": action,
            "code": refusal_code,
            "banner": "部分对比陈述依据较弱，请核对对应版本引用卡片。" if action == "degrade" else None,
            "versions": checks,
            "assertions": [
                {**item, "grade": check["grade"]}
                for check in checks
                for item in check.get("assertions", [])
            ],
            "unsupported_numeric": cmp_uns_num,
            "unsupported_entity": cmp_uns_ent,
            "unsupported_clause": cmp_uns_cls,
            "weak_count": cmp_weak,
            "weak_ratio": round(max((check.get("weak_ratio", 0.0) for check in checks), default=0.0), 4),
            "subtotal_misuse": cmp_subtotal_misuse,
            "retrieve_mode": "compare",
        }
        full_text = "".join(parts_text).strip()
        latency = int((time.perf_counter() - t0) * 1000)
        msg = self.sessions.append_message(
            db,
            session=sess,
            role="assistant",
            content=full_text,
            rewritten_query=intent.rewritten,
            intent=intent.intent,
            citations=all_cards,
            verify=verify_payload,
            status=status,
            refusal_code=refusal_code,
            latency_ms=latency,
        )
        yield _sse("verify", verify_payload)
        if eval_overrides is not None:
            yield _sse(
                "eval_trace",
                {
                    "rewritten_query": intent.rewritten,
                    "rewrite_applied": intent.rewrite_applied,
                    "pre_rerank_chunks": all_pre,
                    "final_chunks": all_fin,
                    "context_text": "\n\n".join(all_ctx_texts)[:5000],
                },
            )
        yield _sse("citations", {"citations": all_cards})
        if action == "refuse":
            yield _sse(
                "refusal",
                {
                    "code": refusal_code,
                    "message": full_text or "各对比版本均未检索到足够依据，系统已拒答。",
                    "suggestion": "请核对课程名称或切换培养方案版本。",
                    "searched_scope": f"{version_ref.major}{' / '.join(f'{g}版' for g in version_ref.compare_grades)}培养方案",
                },
            )
        yield _sse(
            "done",
            {
                "message_id": msg.id,
                "status": status,
                "latency_ms": latency,
                "first_token_ms": first_token_ms,
            },
        )
