"""Dual-gate refusal decision and citation card builder (§4.10)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.core.config import Settings, get_settings
from app.core.errors import (
    R_ENTITY_UNCOVERED,
    R_LOW_SCORE,
    R_NO_RECALL,
    R_OUT_OF_SCOPE,
    R_VERSION_MISSING,
    format_refusal_message,
)
from app.modules.query.understanding import QueryIntent
from app.modules.retriever.retriever import Candidate
from app.modules.verifier.verifier import VerifyResult
from app.modules.version.resolver import VersionRef

_CITE_REF_RE = re.compile(r"\[(\d+)\]")


@dataclass
class GateDecision:
    allowed: bool
    action: str = "pass"  # pass | degrade | refuse
    refusal_code: str | None = None
    message: str = ""
    suggestion: str = ""
    searched_scope: str = ""


class Gatekeeper:
    """Gate 1a (pre-retrieval), Gate 1b (post-rerank), Gate 2 (post-verify)."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def gate1a(self, intent: QueryIntent, version_ref: VersionRef) -> GateDecision:
        if intent.intent == "out_of_scope":
            return GateDecision(
                allowed=False,
                action="refuse",
                refusal_code=R_OUT_OF_SCOPE,
                message=format_refusal_message(
                    R_OUT_OF_SCOPE,
                    topic=intent.original[:40],
                    suggestion="如需选课规划、替代课审批或毕业资格认定，请咨询学院教务。",
                ),
                suggestion="请咨询学院教务。",
                searched_scope="未检索（范围外问题前置拦截）",
            )

        if version_ref.missing_reason or (
            version_ref.grade is None and not version_ref.is_compare
        ):
            avail = (
                "、".join(f"{g}版" for g in version_ref.available_grades)
                if version_ref.available_grades
                else "暂无可用版本"
            )
            return GateDecision(
                allowed=False,
                action="refuse",
                refusal_code=R_VERSION_MISSING,
                message=format_refusal_message(
                    R_VERSION_MISSING,
                    grade=version_ref.grade or "所选",
                    available=avail,
                ),
                suggestion=f"请选择已入库版本：{avail}",
                searched_scope=f"{version_ref.major}专业已入库版本：{avail}",
            )

        return GateDecision(allowed=True)

    def gate1b(
        self,
        candidates: list[Candidate],
        intent: QueryIntent,
        version_ref: VersionRef,
        *,
        used_rerank: bool,
        entity_strict: bool | None = None,
        allow_text_entity_match: bool = False,
        has_credit_result: bool = False,
        context_toggle_hint: str | None = None,
    ) -> GateDecision:
        scope = f"{version_ref.major}{version_ref.grade}版培养方案"
        if has_credit_result:
            return GateDecision(allowed=True, searched_scope=scope)
        if not candidates:
            if context_toggle_hint and intent.intent == "credit":
                return GateDecision(
                    allowed=False,
                    action="refuse",
                    refusal_code=R_LOW_SCORE,
                    message=context_toggle_hint,
                    suggestion=context_toggle_hint,
                    searched_scope=scope,
                )
            return GateDecision(
                allowed=False,
                action="refuse",
                refusal_code=R_NO_RECALL,
                message=format_refusal_message(
                    R_NO_RECALL,
                    grade=version_ref.grade,
                    topic=intent.rewritten[:30],
                    scope=scope,
                ),
                suggestion="请尝试更换课程名称或模块关键词。",
                searched_scope=scope,
            )

        # Entity coverage check first when question explicitly targets an entity
        strict_entity = (
            self.settings.gate1_entity_strict
            if entity_strict is None
            else entity_strict
        )
        known_codes = {e.course_code for e in intent.entities if e.course_code}
        exact_code_covered = False
        if strict_entity:
            if intent.unknown_entity:
                unknowns = [e.surface for e in intent.entities if e.method == "none"]
                ent_name = unknowns[0] if unknowns else "该课程"
                return GateDecision(
                    allowed=False,
                    action="refuse",
                    refusal_code=R_ENTITY_UNCOVERED,
                    message=format_refusal_message(
                        R_ENTITY_UNCOVERED, entity=ent_name
                    ),
                    suggestion="请确认课程名称或课程编码是否正确。",
                    searched_scope=scope,
                )

            if known_codes:
                recalled_codes = {c.course_code for c in candidates if c.course_code}
                missing = known_codes - recalled_codes
                if missing and allow_text_entity_match:
                    all_text = "\n".join(c.text for c in candidates)
                    missing = {
                        code
                        for code in missing
                        if code not in all_text
                        and not any(
                            e.course_code == code and e.surface and e.surface in all_text
                            for e in intent.entities
                        )
                    }
                if missing:
                    miss_match = next(
                        (e for e in intent.entities if e.course_code in missing), None
                    )
                    return GateDecision(
                        allowed=False,
                        action="refuse",
                        refusal_code=R_ENTITY_UNCOVERED,
                        message=format_refusal_message(
                            R_ENTITY_UNCOVERED,
                            entity=miss_match.surface if miss_match else next(iter(missing)),
                        ),
                        suggestion="请核对课程名称或切换培养方案版本。",
                        searched_scope=scope,
                    )
                exact_code_covered = True
        elif known_codes:
            recalled_codes = {c.course_code for c in candidates if c.course_code}
            exact_code_covered = known_codes.issubset(recalled_codes)

        min_score = (
            min(self.settings.gate1_min_score, 0.12)
            if exact_code_covered
            else self.settings.gate1_min_score
        )

        # Relevance score threshold (never use max-scaled BM25)
        if used_rerank:
            top_rerank = max(
                (c.rerank_score for c in candidates if c.rerank_score is not None),
                default=0.0,
            )
            if top_rerank < min_score:
                if context_toggle_hint and intent.intent == "credit":
                    return GateDecision(
                        allowed=False,
                        action="refuse",
                        refusal_code=R_LOW_SCORE,
                        message=context_toggle_hint,
                        suggestion=context_toggle_hint,
                        searched_scope=scope,
                    )
                return GateDecision(
                    allowed=False,
                    action="refuse",
                    refusal_code=R_LOW_SCORE,
                    message=format_refusal_message(R_LOW_SCORE),
                    suggestion="请指明具体课程名称、课程编码或模块名称。",
                    searched_scope=scope,
                )
        else:
            top_dense = max((c.dense_score for c in candidates), default=0.0)
            top_bm25 = max((c.bm25_raw_score for c in candidates), default=0.0)
            # In no_rerank fallback, accept if either dense >= min_score or raw BM25 >= bm25_min_raw_score
            if (
                top_dense < min_score
                and top_bm25 < self.settings.bm25_min_raw_score
            ):
                if context_toggle_hint and intent.intent == "credit":
                    return GateDecision(
                        allowed=False,
                        action="refuse",
                        refusal_code=R_LOW_SCORE,
                        message=context_toggle_hint,
                        suggestion=context_toggle_hint,
                        searched_scope=scope,
                    )
                return GateDecision(
                    allowed=False,
                    action="refuse",
                    refusal_code=R_LOW_SCORE,
                    message=format_refusal_message(R_LOW_SCORE),
                    suggestion="请指明具体课程名称、课程编码或模块名称。",
                    searched_scope=scope,
                )

        return GateDecision(allowed=True, searched_scope=scope)

    def gate2(
        self,
        verify_result: VerifyResult,
        citations: list[dict[str, Any]],
        version_ref: VersionRef,
    ) -> GateDecision:
        scope = f"{version_ref.major}{version_ref.grade}版培养方案"
        if verify_result.action == "refuse":
            page_hint = (
                f"第{citations[0]['page_no']}页（{citations[0]['path']}）"
                if citations
                else f"{version_ref.grade}版培养方案原文"
            )
            return GateDecision(
                allowed=False,
                action="refuse",
                refusal_code=verify_result.code,
                message=format_refusal_message(
                    verify_result.code or "R_UNSUPPORTED_NUMBER",
                    page_hint=page_hint,
                ),
                suggestion="建议直接查看右侧原文引用卡片确认数值。",
                searched_scope=scope,
            )

        if verify_result.action == "degrade":
            return GateDecision(
                allowed=True,
                action="degrade",
                refusal_code=verify_result.code,
                message=verify_result.banner or "部分内容依据不充分，请核对原文。",
                searched_scope=scope,
            )

        return GateDecision(allowed=True, action="pass", searched_scope=scope)


class CitationBuilder:
    """Builds traceable citation cards matching §4.10."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def build_citations(
        self,
        candidates: list[Candidate],
        answer: str,
        *,
        max_citations: int | None = None,
    ) -> tuple[list[dict[str, Any]], list[tuple[int, Candidate]]]:
        limit = max_citations or self.settings.citation_max
        referenced: list[int] = []
        for m in _CITE_REF_RE.finditer(answer):
            idx = int(m.group(1))
            if 1 <= idx <= len(candidates) and idx not in referenced:
                referenced.append(idx)

        if not referenced and candidates:
            referenced = [1]

        selected_indices = referenced[:limit]
        cards: list[dict[str, Any]] = []
        cited_pairs: list[tuple[int, Candidate]] = []

        for idx in selected_indices:
            c = candidates[idx - 1]
            cited_pairs.append((idx, c))
            cards.append(
                {
                    "index": idx,
                    "chunk_id": c.chunk_id,
                    "doc_code": c.doc_code,
                    "doc_title": c.doc_title,
                    "major": c.major,
                    "grade": c.grade,
                    "chunk_type": c.chunk_type,
                    "page_no": c.page_no,
                    "path": c.path,
                    "table_no": c.table_no,
                    "row_no": c.row_no,
                    "snippet": c.text[:240],
                    "highlight": (
                        {"char_start": c.char_start, "char_end": c.char_end}
                        if c.char_start is not None
                        else None
                    ),
                    "is_subtotal": bool(c.is_subtotal),
                }
            )
        return cards, cited_pairs

    def normalize_and_build_citations(
        self,
        candidates: list[Candidate],
        answer: str,
        *,
        max_citations: int | None = None,
    ) -> tuple[str, list[dict[str, Any]], list[tuple[int, Candidate]]]:
        """Renumber inline [n] citations sequentially to [1..K] and strip dangling refs."""
        limit = max_citations or self.settings.citation_max
        referenced: list[int] = []
        for m in _CITE_REF_RE.finditer(answer):
            idx = int(m.group(1))
            if 1 <= idx <= len(candidates) and idx not in referenced:
                referenced.append(idx)

        fallback_only = False
        if not referenced and candidates:
            referenced = [1]
            fallback_only = True

        selected_indices = referenced[:limit]
        idx_map = {old_idx: new_idx for new_idx, old_idx in enumerate(selected_indices, start=1)}
        max_marker = max(len(candidates), 30)

        if fallback_only:
            normalized_answer = answer
        else:
            def _repl(match: re.Match[str]) -> str:
                num = int(match.group(1))
                if num in idx_map:
                    return f"[{idx_map[num]}]"
                if 1 <= num <= max_marker:
                    return ""
                return match.group(0)

            normalized_answer = _CITE_REF_RE.sub(_repl, answer)

        cards: list[dict[str, Any]] = []
        cited_pairs: list[tuple[int, Candidate]] = []
        for old_idx in selected_indices:
            new_idx = idx_map[old_idx]
            c = candidates[old_idx - 1]
            cited_pairs.append((new_idx, c))
            cards.append(
                {
                    "index": new_idx,
                    "chunk_id": c.chunk_id,
                    "doc_code": c.doc_code,
                    "doc_title": c.doc_title,
                    "major": c.major,
                    "grade": c.grade,
                    "chunk_type": c.chunk_type,
                    "page_no": c.page_no,
                    "path": c.path,
                    "table_no": c.table_no,
                    "row_no": c.row_no,
                    "snippet": c.text[:240],
                    "highlight": (
                        {"char_start": c.char_start, "char_end": c.char_end}
                        if c.char_start is not None
                        else None
                    ),
                    "is_subtotal": bool(c.is_subtotal),
                }
            )
        return normalized_answer, cards, cited_pairs
