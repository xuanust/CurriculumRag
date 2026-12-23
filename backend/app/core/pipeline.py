"""End-to-end SSE QA orchestration pipeline (§2.5.2 + §5.3.1)."""
from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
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
    ) -> AsyncIterator[str]:
        t0 = time.perf_counter()
        trace_id = uuid.uuid4().hex[:12]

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

        # 2. Query understanding
        normalizer = CourseNormalizer(db=db, settings=self.settings)
        intent = await self.query_understanding.understand(
            db,
            req.question,
            history=history,
            major=major,
            grade=version_ref.grade,
            normalizer=normalizer,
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
        if version_ref.is_compare and len(version_ref.compare_grades) >= 2:
            async for ev in self._run_compare_mode(
                db, sess, req, intent, version_ref, normalizer, trace_id, t0
            ):
                yield ev
            return

        assert version_ref.grade is not None
        grade = version_ref.grade

        # 5. Credit intent shortcut if student_hash is provided
        credit_text = ""
        expected_credit_nums: list[float] | None = None
        if intent.intent == "credit" and req.options.student_hash:
            effective_hash = (
                f"uid_{user_id}" if user_id is not None else req.options.student_hash
            )
            summary_obj = self.credit_agg.summarize(
                db, effective_hash, grade=grade, major=major
            )
            summary = (
                summary_obj.model_dump()
                if hasattr(summary_obj, "model_dump")
                else summary_obj
            )
            credit_text = json.dumps(summary, ensure_ascii=False)
            expected_credit_nums = [float(summary["total_earned"])]
            for m in summary.get("modules", []):
                expected_credit_nums.append(float(m["earned_credit"]))
                if m.get("required_credit") is not None:
                    expected_credit_nums.append(float(m["required_credit"]))
                if m.get("gap") is not None:
                    expected_credit_nums.append(float(m["gap"]))

        # 6. Hybrid retrieval + Rerank
        entity_codes = [e.course_code for e in intent.entities if e.course_code]
        try:
            ret_res = await self.retriever.retrieve(
                db,
                intent.rewritten,
                major=major,
                grade=grade,
                include_unanswerable=version_ref.include_unanswerable,
                top_k=req.options.top_k,
                entity_codes=entity_codes,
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
        rr_res = await self.reranker.rerank(
            intent.rewritten, ret_res.candidates, top_n=self.settings.rerank_top_n
        )
        degraded.extend(rr_res.degraded)
        final_candidates = rr_res.candidates

        # 7. Gate 1b post-rerank check
        g1b = self.gatekeeper.gate1b(
            final_candidates, intent, version_ref, used_rerank=rr_res.used_rerank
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
            yield _sse(
                "done",
                {"message_id": msg.id, "status": "refused", "latency_ms": latency},
            )
            return

        # 8. Build context and emit meta event
        built_ctx = self.context_builder.build(db, final_candidates)
        meta_payload: dict[str, Any] = {
            "session_key": sess.session_key,
            "intent": intent.intent,
            "major": major,
            "grade": grade,
            "rewrite_applied": intent.rewrite_applied,
            "retrieve_mode": (
                f"{ret_res.mode}+rerank" if rr_res.used_rerank else ret_res.mode
            ),
            "candidate_count": len(final_candidates),
            "trace_id": trace_id,
        }
        if req.options.debug:
            meta_payload["rewritten"] = intent.rewritten
        yield _sse("meta", meta_payload)

        # Evidence-only option or LLM streaming generation
        if req.options.include_evidence_only:
            cards, _ = self.citation_builder.build_citations(final_candidates, "[1]")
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
        cards, cited_pairs = self.citation_builder.build_citations(
            final_candidates, full_answer
        )

        # 9. Assertion verification & Gate 2
        verify_res = await self.verifier.verify(
            db,
            full_answer,
            cited_pairs,
            major=major,
            grade=grade,
            normalizer=normalizer,
            expected_credit_numbers=expected_credit_nums,
        )
        g2 = self.gatekeeper.gate2(verify_res, cards, version_ref)

        yield _sse("verify", verify_res.to_dict())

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
                verify=verify_res.to_dict(),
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
            verify=verify_res.to_dict(),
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
    ) -> AsyncIterator[str]:
        """Run isolated retrieval + generation per compared grade without mixing citations."""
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
        available = {
            v["grade"]
            for v in self.versions.available_versions(
                db, version_ref.major, include_unanswerable=True
            )
        }

        for g in version_ref.compare_grades:
            if g not in available:
                part = f"【{g}版】该版本培养方案尚未入库。\n"
                parts_text.append(part)
                yield _sse("delta", {"text": part})
                continue

            ret = await self.retriever.retrieve(
                db,
                intent.rewritten,
                major=version_ref.major,
                grade=g,
                include_unanswerable=True,
                top_k=req.options.top_k,
            )
            rr = await self.reranker.rerank(intent.rewritten, ret.candidates, top_n=4)
            ctx = self.context_builder.build(db, rr.candidates)
            header = f"【{g}版培养方案】\n"
            parts_text.append(header)
            yield _sse("delta", {"text": header})
            try:
                resp = await self.generator.generate_answer(
                    question=intent.rewritten,
                    context=ctx,
                    major=version_ref.major,
                    grade=g,
                )
                ans = resp.content.strip()
            except ProviderError:
                ans = "生成失败，请查阅对应版本引用卡片。"
            parts_text.append(ans + "\n\n")
            yield _sse("delta", {"text": ans + "\n\n"})
            cards, _ = self.citation_builder.build_citations(rr.candidates, ans, max_citations=2)
            for c in cards:
                c["version_group"] = g
                all_cards.append(c)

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
            status="answered",
            latency_ms=latency,
        )
        yield _sse("verify", {"action": "pass", "assertions": [], "weak_ratio": 0.0})
        yield _sse("citations", {"citations": all_cards})
        yield _sse(
            "done",
            {"message_id": msg.id, "status": "answered", "latency_ms": latency},
        )
