"""问答编排：查询理解 → 检索 → 闸门 → 生成 → 校验 → 落库。"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from app.core.prompts import REFUSAL_MESSAGES
from app.db.models import AuditLog, Document, Message, Session
from app.modules.gatekeeper.gatekeeper import Gatekeeper
from app.modules.generator.generator import Generator, GeneratedAnswer
from app.modules.query.understanding import CourseNormalizer, EntityMatch, IntentClassifier
from app.modules.retriever.retriever import HybridRetriever, max_score_norm, rrf_fuse
from app.modules.session.manager import get_session, recent_history
from app.modules.verifier.verifier import AssertionVerifier


@dataclass
class PipelineResult:
    status: str  # answered / refused / degraded / error
    text: str = ""
    citations: list = field(default_factory=list)
    refusal_code: str | None = None
    intent: str = ""
    grade: int | None = None
    degraded: list[str] = field(default_factory=list)


class QAPipeline:
    def __init__(self, db_session) -> None:
        self.s = db_session
        self.classifier = IntentClassifier()
        self.gatekeeper = Gatekeeper()
        self.generator = Generator()
        self.verifier = AssertionVerifier()

    def available_grades(self) -> list[int]:
        rows = self.s.query(Document.grade).distinct().all()
        return sorted({r[0] for r in rows})

    def answer(self, question: str, session_key: str | None = None, grade: int | None = None) -> PipelineResult:
        degraded: list[str] = []
        session = get_session(self.s, session_key, grade)
        effective_grade = grade or session.grade

        # 1. 查询理解
        intent = self.classifier.classify(question, effective_grade)

        # 范围外
        if intent.intent == "out_of_scope":
            msg = REFUSAL_MESSAGES["R_OUT_OF_SCOPE"].format(
                topic=intent.topic or "该问题",
                suggestion="可尝试询问具体课程的学分、开课学期、先修关系等培养方案内有明确依据的内容。")
            self._persist(session, question, None, intent.intent, "refused", "R_OUT_OF_SCOPE", [])
            return PipelineResult(status="refused", text=msg, refusal_code="R_OUT_OF_SCOPE",
                                 intent=intent.intent, grade=intent.grade)

        # 2. 检索（BM25 + RRF；向量缺失降级纯 BM25）
        retriever = HybridRetriever(self.s, effective_grade)
        hits = retriever.search(question, top_k=20)
        hits = max_score_norm(hits)
        # 向量通道留空（未配置嵌入时降级）
        degraded.append("dense_off")

        # 3. 实体归一（用于闸门实体覆盖）
        normalizer = CourseNormalizer(self.s)
        intent.entities = self._extract_entities(question, normalizer, effective_grade)

        # 4. 闸门
        gate = self.gatekeeper.check(hits, intent, self.available_grades(), normalizer)
        if not gate.passed:
            self._persist(session, question, None, intent.intent, "refused", gate.refusal_code, [])
            return PipelineResult(status="refused", text=gate.refusal_message or "",
                                 refusal_code=gate.refusal_code, intent=intent.intent, grade=intent.grade)

        # 5. 生成
        gen = self.generator.generate(question, hits[:6])
        ans = gen.text

        # 6. 断言校验
        verdict = self.verifier.back_check(ans, hits[:6])
        if not verdict.passed:
            page_hint = f"第{hits[0].page_no}页" if hits else "原文"
            msg = REFUSAL_MESSAGES["R_UNSUPPORTED_NUMBER"].format(page_hint=page_hint)
            refs = [c.__dict__ for c in gen.citations]
            self._persist(session, question, ans, intent.intent, "refused", "R_UNSUPPORTED_NUMBER", refs)
            return PipelineResult(status="refused", text=msg, refusal_code="R_UNSUPPORTED_NUMBER",
                                 intent=intent.intent, grade=intent.grade)

        # 7. 落库
        citations = [c.__dict__ for c in gen.citations]
        self._persist(session, question, ans, intent.intent, "answered", None, citations)
        return PipelineResult(status="answered", text=ans, citations=citations,
                              intent=intent.intent, grade=intent.grade, degraded=degraded)

    def _extract_entities(self, question: str, normalizer: CourseNormalizer, grade: int | None) -> list[EntityMatch]:
        # 简单实体发现：尝试匹配库中的课程名
        entities: list[EntityMatch] = []
        for surface in self._candidate_surfaces(question):
            m = normalizer.normalize(surface, grade)
            if m.method != "none":
                entities.append(m)
        return entities

    @staticmethod
    def _candidate_surfaces(question: str) -> list[str]:
        # MVP：按标点/空格切分，取 2—12 字的中文片段作为候选实体面
        import re

        out = []
        for seg in re.split(r"[，。；、？?！!：:\s]+", question):
            seg = seg.strip()
            if 2 <= len(seg) <= 12 and re.search(r"[\u4e00-\u9fff]", seg):
                out.append(seg)
        return out

    def _persist(self, session, question, answer, intent, status, refusal_code, citations):
        hist = recent_history(self.s, session, limit=6)
        # 记录用户消息
        um = Message(session_id=session.id, role="user", content=question, intent=intent, status=status)
        self.s.add(um)
        if answer is not None:
            am = Message(session_id=session.id, role="assistant", content=answer,
                         intent=intent, status=status, refusal_code=refusal_code,
                         citations_json=json.dumps(citations, ensure_ascii=False) if citations else None)
            self.s.add(am)
        session.turn_count = (session.turn_count or 0) + 1
        self._audit(session, um, refusal_code, status)
        self.s.commit()

    def _audit(self, session, msg, refusal_code, status):
        if refusal_code:
            log = AuditLog(event_type="refusal", session_id=session.id,
                           message_id=msg.id, payload_json=json.dumps({"code": refusal_code, "status": status}, ensure_ascii=False))
            self.s.add(log)
