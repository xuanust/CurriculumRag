"""End-to-end SSE QA orchestration pipeline (§2.5.2 + §5.3.1)."""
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
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _log_audit(
    db: DBSession,
    event_type: str,
    *,
    session_id: int | None = None,
    message_id: int | None = None,
    payload: dict[str, Any] | None = None,
    duration_ms: int | None = None,
) -> None:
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
    """Coordinates query understanding, retrieval, rerank, generation, verification, and gates."""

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

        # 2. Query understanding (pass transcript presence to protect personal queries)
        from app.db.models import StudentTranscript

        effective_hash_probe = (
            f"uid_{user_id}" if user_id is not None else req.options.student_hash
        )
        has_transcript = False
        if effective_hash_probe and req.options.student_hash:
            has_transcript = (
                db.query(StudentTranscript.id)
                .filter(
                    StudentTranscript.student_hash == effective_hash_probe,
                    StudentTranscript.major == major,
                )
                .first()
                is not None
            )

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

        # 3. Gate 1a pre-retrieval check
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

        # 4. Cross-version compare mode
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

        # 5. Personal academic profile injection (credit intent or personal self-reference with stored transcript)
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
                # Keep profile compact and untruncated for accurate personal analysis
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

        # 6. Hybrid retrieval + Rerank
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

        # 7. Gate 1b post-rerank check
        g1b = self.gatekeeper.gate1b(
            final_candidates,
            intent,
            version_ref,
            used_rerank=used_rerank_flag,
            allow_text_entity_match=allow_text_entity_match,
            has_credit_result=bool(credit_text),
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

        # 8. Build context and emit meta event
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
        max_cites = (
            min(6, len(final_candidates)) if intent.intent == "credit" else None
        )
        cards, cited_pairs = self.citation_builder.build_citations(
            final_candidates, full_answer, max_citations=max_cites
        )

        # 9. Assertion verification & Gate 2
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
        yield _sse("citations", {"citations": cards})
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
        """Run isolated retrieval + generation per compared grade without mixing citations."""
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
        available = {
            v["grade"]
            for v in self.versions.available_versions(
                db, version_ref.major, include_unanswerable=True
            )
        }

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
                intent.rewritten, g, major=version_ref.major
            )
            codes_g = [e.course_code for e in ents_g if e.course_code]
            try:
                ret = await self.retriever.retrieve(
                    db,
                    intent.rewritten,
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
                yield _sse("delta", {"text": part})
                continue
            all_pre.extend(_ct(c) for c in ret.candidates)
            if use_rerank:
                rr = await self.reranker.rerank(
                    intent.rewritten,
                    ret.candidates,
                    top_n=4,
                    required_course_codes=codes_g,
                )
                cands_g = rr.candidates
            else:
                cands_g = ret.candidates[:4]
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
            topic_q = re.sub(
                r"^(?:请)?(?:对比|比较)[^，,《]*?(?:培养方案|版本|版)[，,、\s]*",
                "",
                intent.rewritten,
            ).strip()
            topic_q = re.sub(
                r"(?:有什么变化|有何变化|有哪些变化|变化是什么|有何不同|有什么不同|有什么区别|差异是什么)[？?]?$",
                "是多少？",
                topic_q,
            )
            per_ver_question = (
                f"在{version_ref.major}{g}版培养方案中，{topic_q or intent.rewritten}"
                f"（仅回答{g}版培养方案中的具体数值与事实，每句句号前标注 [1] 或 [2]。）"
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
            cards, pairs = self.citation_builder.build_citations(cands_g, ans, max_citations=4)
            if not ans:
                ans = "生成失败，请查阅对应版本引用卡片。"
                checks.append({"grade": g, "action": "refuse", "code": R_GENERATE_FAILED})
            elif ov.get("verifier_enabled", True):
                result = await self.verifier.verify(
                    db, ans, pairs, major=version_ref.major, grade=g,
                    normalizer=normalizer, context_candidates=cands_g,
                )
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
        action = "pass" if actions == {"pass"} else "refuse" if actions == {"refuse"} else "degrade"
        status = {"pass": "answered", "degrade": "degraded", "refuse": "refused"}[action]
        verify_payload = {
            "action": action,
            "versions": checks,
            "assertions": [
                {**item, "grade": check["grade"]}
                for check in checks for item in check.get("assertions", [])
            ],
            "weak_ratio": max(check.get("weak_ratio", 0.0) for check in checks),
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
        yield _sse(
            "done",
            {
                "message_id": msg.id,
                "status": status,
                "latency_ms": latency,
                "first_token_ms": first_token_ms,
            },
        )
