"""双闸门：检索后判定是否拒答。

闸门 1a（前置短路）：纯内存判断 —— 无召回 / 最高分过低 / 版本缺失。
闸门 1b（重排后判定，MVP 简化为 1a 同一层）：
- 分数阈值
- 实体覆盖：若问题中含课程实体但检索未覆盖 → R_ENTITY_UNCOVERED
"""
from __future__ import annotations

from dataclasses import dataclass

from app.core.config import get_settings
from app.core.prompts import REFUSAL_MESSAGES
from app.modules.retriever import Hit
from app.modules.query.understanding import IntentResult, CourseNormalizer


@dataclass
class GateDecision:
    passed: bool
    refusal_code: str | None = None
    refusal_message: str | None = None
    reason: str = ""


class Gatekeeper:
    def __init__(self) -> None:
        self.settings = get_settings()

    def check(
        self,
        hits: list[Hit],
        intent: IntentResult,
        available_grades: list[int],
        normalizer: CourseNormalizer | None = None,
    ) -> GateDecision:
        # 版本缺失
        if intent.grade is not None and intent.grade not in available_grades:
            avail = "、".join(str(g) for g in sorted(available_grades)) or "暂无"
            return GateDecision(False, "R_VERSION_MISSING",
                REFUSAL_MESSAGES["R_VERSION_MISSING"].format(grade=intent.grade, available=avail))

        # 无召回
        if not hits:
            return GateDecision(False, "R_NO_RECALL",
                REFUSAL_MESSAGES["R_NO_RECALL"].format(
                    grade=intent.grade or "当前", topic=intent.topic or "您的问题", scope="全部已入库培养方案"))

        # 分数过低
        top = hits[0]
        if top.score < self.settings.gate1_min_score:
            return GateDecision(False, "R_LOW_SCORE", REFUSAL_MESSAGES["R_LOW_SCORE"])

        # 实体覆盖
        if normalizer and intent.entities:
            covered = {h.course_code for h in hits if h.course_code}
            for ent in intent.entities:
                if ent.method != "none" and ent.course_code and ent.course_code not in covered:
                    return GateDecision(False, "R_ENTITY_UNCOVERED",
                        REFUSAL_MESSAGES["R_ENTITY_UNCOVERED"].format(entity=ent.surface))

        return GateDecision(True)


def block_subtotal_as_answer(hits: list[Hit]) -> bool:
    """小计行不可作为要求学分依据 —— 由生成层 prompt 与校验层双重保障。"""
    return False
