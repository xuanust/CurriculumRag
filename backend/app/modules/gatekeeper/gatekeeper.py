"""双闸门拒答决策与可溯源引用卡片构建模块（§4.10）。

输入：`QueryIntent`、`VersionRef`、重排候选 `Candidate` 列表、生成文本及 `VerifyResult`。
输出：`GateDecision`（放行/降级/拒答及原因）以及顺序重编号后的正文与引用卡片列表。
上下游：由 `ChatPipeline` 调用，串联检索前、重排后与核验后三道防线，并输出前端渲染所需的引用结构。
"""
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
    """单道闸门的放行/降级/拒答决策及前端展示文案。"""

    allowed: bool
    action: str = "pass"  # pass | degrade | refuse
    refusal_code: str | None = None
    message: str = ""
    suggestion: str = ""
    searched_scope: str = ""


class Gatekeeper:
    """双闸门控制器：Gate 1a（检索前）、Gate 1b（重排后）、Gate 2（核验后）。"""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def gate1a(self, intent: QueryIntent, version_ref: VersionRef) -> GateDecision:
        """检索前闸门：前置拦截范围外问题与未入库培养方案版本。"""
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
        """重排后闸门：校验召回非空、目标实体覆盖率与相关性得分阈值。"""
        scope = f"{version_ref.major}{version_ref.grade}版培养方案"
        # 已产出确定性学分归集结果时直接放行，避免纯个人成绩查询因方案切片得分低被误拒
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

        # 优先校验实体覆盖：提问显式指向某门课程时，须确保目标编码已被召回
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
                # 固定长度切块等无 course_code 元数据的场景下，允许回退检查候选原文是否包含编码/课名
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

        # 精确课程编码已覆盖时适当放宽最低相关度阈值（最高不超过 0.12），降低误拒
        min_score = (
            min(self.settings.gate1_min_score, 0.12)
            if exact_code_covered
            else self.settings.gate1_min_score
        )

        # 相关性阈值判断（严格禁止使用 max 缩放后的 BM25 分数以免噪声通过）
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
            # 无重排降级路径：稠密分达到阈值或原始 BM25 分达到下限任一满足即可放行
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
        """核验后闸门：依据 `VerifyResult` 决定最终放行、带横幅降级或拒答并提示原文页码。"""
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
    """构建可溯源引用卡片，并负责引用角标顺序重排与悬空引用清理（§4.10）。"""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def build_citations(
        self,
        candidates: list[Candidate],
        answer: str,
        *,
        max_citations: int | None = None,
    ) -> tuple[list[dict[str, Any]], list[tuple[int, Candidate]]]:
        """按答案中首次出现的 `[n]` 索引提取引用卡片（保持原始编号，不改写正文）。"""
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
        """将正文内联 `[n]` 顺序重排为 `[1..K]`，并剥离越界或超出上限的悬空引用角标。"""
        limit = max_citations or self.settings.citation_max
        referenced: list[int] = []
        for m in _CITE_REF_RE.finditer(answer):
            idx = int(m.group(1))
            if 1 <= idx <= len(candidates) and idx not in referenced:
                referenced.append(idx)

        # 若回答未含任何合法角标，兜底挂接首条候选为引用卡片，但不修改正文
        fallback_only = False
        if not referenced and candidates:
            referenced = [1]
            fallback_only = True

        selected_indices = referenced[:limit]
        idx_map = {old_idx: new_idx for new_idx, old_idx in enumerate(selected_indices, start=1)}
        # 仅剥离 1..max_marker 范围内的悬空角标，避免误删正文中大号方括号数字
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
